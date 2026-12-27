"""Cancellable directory measurements shared by the inspector and size sort.

Only calculate_directory_size does filesystem work and belongs on a worker.
A cached size is a *hint*, even just after a scan: editing file contents need
not touch the directory's mtime. Never use a hint to skip a requested scan.
"""

import ctypes
import json
import os
import stat
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path


__all__ = ('DirectorySizeData', 'calculate_directory_size', 'cached_size',
           'invalidate_sizes', 'load_size_hints')

_MAX_SCANS = 2
_MAX_SIZES = 512
_CANCEL_INTERVAL = 0.05


@dataclass(frozen=True)
class DirectorySizeData:
    """Apparent bytes and item counts, excluding the directory itself."""

    size: int
    file_count: int
    directory_count: int
    error_count: int
    cancelled: bool = False


_CANCELLED = DirectorySizeData(0, 0, 0, 0, cancelled=True)


def _key(path):
    # Keep '..' (its parent may be a symlink); never resolve links or stat on GTK.
    raw = os.fsencode(Path(os.fsdecode(path)).absolute())
    if b'\0' in raw:
        raise ValueError('embedded null byte')
    return b'/' + raw.lstrip(b'/')


def _contains(parent, path):
    return parent == path or path.startswith(parent.rstrip(b'/') + b'/')


class _Counts(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        'size', 'files', 'directories', 'errors')]

    def data(self, cancelled=False):
        return DirectorySizeData(self.size, self.files, self.directories,
                                 self.errors, cancelled)


@lru_cache(maxsize=1)
def _native():
    # Only load from the application or its own release build, never from PATH.
    directory = Path(__file__).resolve().parent
    for base in (directory, directory / 'size_core' / 'target' / 'release'):
        try:
            lib = ctypes.CDLL(str(base / 'libmiller_sizes.so'))
            handle = ctypes.c_void_p
            counts = ctypes.POINTER(_Counts)
            lib.miller_open_v1.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
            lib.miller_open_v1.restype = handle
            lib.miller_advance_v1.argtypes = [handle, counts]
            lib.miller_advance_v1.restype = ctypes.c_bool
            lib.miller_subtree_v1.argtypes = [handle, ctypes.c_size_t, counts]
            lib.miller_subtree_v1.restype = ctypes.c_char_p
            lib.miller_close_v1.argtypes = [handle]
            lib.miller_close_v1.restype = None
            return lib
        except (OSError, AttributeError):
            continue
    return None


def _scan(root, cancelled):
    lib = _native()
    if lib is None:
        return _scan_python(root, cancelled)
    if cancelled():
        return _CANCELLED, {}

    # CDLL releases the GIL during each slice. The cursor owns all descriptors
    # and path storage. Copy at most one cache's worth of directory summaries.
    counts = _Counts()
    cursor = lib.miller_open_v1(root, _MAX_SIZES - 1)
    try:
        done = False
        while not done and not cancelled():
            done = lib.miller_advance_v1(cursor, ctypes.byref(counts))
        if not done or cancelled():
            return counts.data(cancelled=True), {}
        result = counts.data()
        subtrees = {}
        if not result.error_count:
            for index in range(_MAX_SIZES - 1):
                name = lib.miller_subtree_v1(cursor, index, ctypes.byref(counts))
                if name is None:
                    break
                subtrees[name] = counts.data()
        return result, subtrees
    finally:
        lib.miller_close_v1(cursor)


def _scan_python(root, cancelled):
    """Iterative depth-first fallback, with the same postorder summaries."""
    size = files = directories = errors = 0
    subtrees = OrderedDict()
    stack = []
    if cancelled():
        return _CANCELLED, {}
    try:
        info = os.lstat(root)
        if stat.S_ISLNK(info.st_mode):
            return DirectorySizeData(info.st_size, 1, 0, 0), {}
        stack.append((root, os.scandir(root), 0, 0, 0))
    except OSError:
        return DirectorySizeData(0, 0, 0, 1), {}

    try:
        while stack:
            if cancelled():
                return DirectorySizeData(size, files, directories, errors, True), {}
            path, entries, before_size, before_files, before_dirs = stack[-1]
            try:
                entry = next(entries, None)
            except OSError:
                errors += 1
                entry = None
            if entry is None:
                stack.pop()
                entries.close()
                if stack and not errors:
                    subtrees[path] = DirectorySizeData(
                        size - before_size, files - before_files,
                        directories - before_dirs, 0)
                    if len(subtrees) >= _MAX_SIZES:
                        subtrees.popitem(last=False)
                continue
            try:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    directories += 1
                    stack.append((entry.path, os.scandir(entry.path),
                                  size, files, directories))
                else:
                    size += info.st_size
                    files += 1
            except OSError:
                errors += 1
    finally:
        for _, entries, *_ in stack:
            entries.close()
    return DirectorySizeData(size, files, directories, errors), subtrees


# Optional cold-start hints. Only the cache worker ever accesses this file.
_MAX_HINT_BYTES = 1024 * 1024


def _hint_file():
    base = os.environ.get('XDG_CACHE_HOME', '')
    if not os.path.isabs(base):
        base = os.path.expanduser('~/.cache')
    if not os.path.isabs(base):
        raise OSError('no absolute cache directory')
    directory = Path(base) / 'miller-columns'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077):
        raise PermissionError('size cache directory is not private')
    return directory / 'sizes-v1.json'


def _read_hints(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                return OrderedDict()
            raw = stream.read(_MAX_HINT_BYTES + 1)
        if len(raw) > _MAX_HINT_BYTES:
            return OrderedDict()
        rows = json.loads(raw)
        if not isinstance(rows, list) or len(rows) > _MAX_SIZES:
            return OrderedDict()
        hints = OrderedDict()
        for path, size, files, dirs in rows:
            if (isinstance(path, str) and path.startswith('/') and '\0' not in path
                    and all(type(n) is int and 0 <= n < 2**64
                            for n in (size, files, dirs))):
                hints[os.fsencode(path)] = DirectorySizeData(size, files, dirs, 0)
        return hints
    except (OSError, ValueError, TypeError, RecursionError):
        return OrderedDict()


def _write_hints(path, items):
    rows = [(os.fsdecode(key), data.size, data.file_count, data.directory_count)
            for key, data in items]
    raw = json.dumps(rows, separators=(',', ':')).encode('ascii')
    while len(raw) > _MAX_HINT_BYTES:
        del rows[:max(1, len(rows) // 2)]  # Favor the most recent entries.
        raw = json.dumps(rows, separators=(',', ':')).encode('ascii')
    # mkstemp uses 0600. A crash cannot leave a half-written snapshot in place.
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.sizes-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@dataclass
class _Flight:
    followers: set = field(default_factory=set)
    invalid: bool = False
    revision: int = 0
    answers: dict = field(default_factory=dict)


class _SizeService:
    """Coordinate caller-owned worker threads. Never hold the lock over I/O."""

    def __init__(self, persist=False):
        self.changed = threading.Condition()
        self.active = {}
        self.cache = OrderedDict()
        self.revision = 0
        self.start_disk = persist
        self.dirty = threading.Event()

    def _sync_hints(self):
        try:
            path = _hint_file()
        except OSError:
            return
        hints = _read_hints(path)
        with self.changed:
            # Discard the load if a mutation or failed refresh raced it. RAM
            # always wins over disk, even if a scan finished before the load.
            if not self.revision:
                memory, self.cache = self.cache, hints
                self._remember(memory)
                del memory
        del hints
        while self.dirty.wait():
            time.sleep(0.5)  # Coalesce a whole column's measurements.
            with self.changed:
                self.dirty.clear()
                items = list(self.cache.items())
            try:
                _write_hints(path, items)
            except OSError:
                pass  # A full or read-only cache must not break measurements.

    def _remember(self, answers):
        for key, answer in answers.items():
            self.cache[key] = answer
            self.cache.move_to_end(key)
        while len(self.cache) > _MAX_SIZES:
            self.cache.popitem(last=False)

    def cached(self, key):
        with self.changed:
            answer = self.cache.get(key)
            if answer is not None:
                self.cache.move_to_end(key)
            return answer

    def invalidate(self, keys, *, running=True):
        ancestors = set()
        prefixes = []
        for key in keys:
            prefixes.append(key.rstrip(b'/') + b'/')
            while key not in ancestors:
                ancestors.add(key)
                key = os.path.dirname(key)
        if not ancestors:
            return
        prefixes = tuple(prefixes)
        with self.changed:
            self.revision += 1
            for key in list(self.cache):
                if key in ancestors or key.startswith(prefixes):
                    del self.cache[key]
            if running:
                for key, flight in self.active.items():
                    if key in ancestors or key.startswith(prefixes):
                        flight.invalid = True
            self.dirty.set()
            self.changed.notify_all()

    def _publish(self, key, flight, result, subtrees):
        # Called with the condition held, only after the final cancellation
        # check. A changed subtree makes older parent totals unreliable too.
        previous = self.cache.get(key)
        if result.error_count or (previous is not None and previous != result):
            self.invalidate([key], running=False)
        else:
            # Even a rename can leave the root's counts exactly the same.
            prefix = key.rstrip(b'/') + b'/'
            for old in list(self.cache):
                if old.startswith(prefix) and old not in subtrees:
                    del self.cache[old]
        if not result.error_count:
            flight.answers.update(subtrees)
        flight.answers[key] = result
        flight.revision = self.revision
        if not result.error_count:
            self._remember(flight.answers)
            self.dirty.set()

    def _join(self, root, key, flight, cancelled):
        # Only an exact follower should keep an abandoned large scan alive.
        if root == key:
            flight.followers.add(cancelled)
        try:
            while (self.active.get(root) is flight and not flight.invalid
                   and not cancelled()):
                self.changed.wait(_CANCEL_INTERVAL)
            if cancelled() or flight.invalid:
                return _CANCELLED
            if flight.revision == self.revision:
                return flight.answers.get(key)
            return None  # Invalidated between publication and wakeup; rescan.
        finally:
            flight.followers.discard(cancelled)

    def calculate(self, key, cancel_event):
        def cancelled():
            return cancel_event is not None and cancel_event.is_set()

        with self.changed:
            while not cancelled():
                covering = next(((root, task) for root, task in self.active.items()
                                 if _contains(root, key)), None)
                if covering and not covering[1].invalid:
                    answer = self._join(covering[0], key, covering[1], cancelled)
                    if answer is not None:
                        return answer
                    continue
                if (len(self.active) < _MAX_SCANS and not covering and
                        not any(_contains(key, root) for root in self.active)):
                    flight = self.active[key] = _Flight()
                    break
                self.changed.wait(_CANCEL_INTERVAL)
            else:
                return _CANCELLED

        def stop():
            if flight.invalid:
                return True
            if not cancelled():
                return False
            with self.changed:
                return all(check() for check in flight.followers)

        try:
            result, subtrees = _scan(key, stop)
        except BaseException:
            with self.changed:
                del self.active[key]
                self.changed.notify_all()
            raise

        with self.changed:
            try:
                if flight.invalid:
                    return _CANCELLED
                if stop() or result.cancelled:
                    return replace(result, cancelled=True)
                self._publish(key, flight, result, subtrees)
                return replace(result, cancelled=True) if cancelled() else result
            finally:
                del self.active[key]
                self.changed.notify_all()


_service = _SizeService(persist=True)


def load_size_hints():
    """Start the single disk worker before the first inspector selection."""
    with _service.changed:
        if not _service.start_disk:
            return
        _service.start_disk = False
    try:
        threading.Thread(target=_service._sync_hints, daemon=True).start()
    except RuntimeError:
        pass  # A cache miss is preferable to a failed scan.


def calculate_directory_size(path, cancel_event=None):
    """Measure in a background thread, sharing concurrent scans, not old hints."""
    key = _key(path)
    while True:
        result = _service.calculate(key, cancel_event)
        if not result.cancelled or cancel_event is None or cancel_event.is_set():
            return result
        # A mutation in another window invalidated this scan, but our GTK
        # consumer is still waiting. Rejoin or start a fresh measurement.



def cached_size(path):
    """RAM only. Return a possibly stale complete result, or None; still refresh."""
    return _service.cached(_key(path))


def invalidate_sizes(paths):
    """Expire changed paths, their descendants, ancestors and overlapping scans.

    Pass both old and new names for moves/renames. This performs no disk I/O.
    """
    if isinstance(paths, (str, bytes, os.PathLike)):
        paths = (paths,)
    _service.invalidate(_key(path) for path in paths)
