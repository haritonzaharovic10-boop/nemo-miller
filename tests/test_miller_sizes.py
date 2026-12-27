"""Display-free size-service tests. All filesystem mutations use private fixtures."""

import os
import stat
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import miller_sizes as sizes
from miller_sizes import (
    DirectorySizeData, cached_size, calculate_directory_size, invalidate_sizes,
)


class SizeTests(unittest.TestCase):
    def setUp(self):
        lab = tempfile.TemporaryDirectory(prefix='miller-sizes-', dir='/tmp')
        self.addCleanup(lab.cleanup)
        self.root = Path(lab.name) / 'tree'
        self.root.mkdir()
        self.service = sizes._SizeService()
        service = patch.object(sizes, '_service', self.service)
        service.start()
        self.addCleanup(service.stop)
        cache = patch.dict(os.environ, {'XDG_CACHE_HOME': lab.name})
        cache.start()
        self.addCleanup(cache.stop)

    def check_walk(self):
        nested = self.root / os.fsdecode(b'dir-\xff')
        nested.mkdir()
        empty = nested / 'empty'
        empty.mkdir()
        first = nested / os.fsdecode(b'line\n\xfe')
        first.write_bytes(b'123')
        os.link(first, self.root / 'second')
        (nested / 'cycle').symlink_to('..')
        dangling = self.root / 'broken'
        dangling.symlink_to('missing')
        link = self.root / 'link'
        link.symlink_to(nested.name)
        link_size = link.lstat().st_size

        total = calculate_directory_size(self.root)
        self.assertEqual(total, DirectorySizeData(15 + link_size, 5, 2, 0))
        self.assertEqual(cached_size(self.root), total)
        self.assertEqual(cached_size(os.fsencode(nested)), DirectorySizeData(5, 2, 1, 0))
        self.assertEqual(cached_size(empty), DirectorySizeData(0, 0, 0, 0))
        self.assertEqual(calculate_directory_size(os.fsencode(nested)).size, 5)
        self.assertEqual(calculate_directory_size(link), DirectorySizeData(link_size, 1, 0, 0))
        self.assertEqual(calculate_directory_size(dangling), DirectorySizeData(7, 1, 0, 0))
        for path in (first, self.root / 'missing'):
            self.assertEqual(calculate_directory_size(path), DirectorySizeData(0, 0, 0, 1))
            self.assertIsNone(cached_size(path))

    def test_native_walk(self):
        if sizes._native() is None:
            self.skipTest('build size_core --release to check the native ABI')
        with patch.object(sizes, '_scan_python', side_effect=AssertionError):
            self.check_walk()

    def test_python_fallback_walk(self):
        with (patch.object(sizes.ctypes, 'CDLL', side_effect=OSError),
              patch.object(sizes, '_native', sizes._native.__wrapped__)):
            self.check_walk()

    def test_native_cancel_at_slice_boundary_closes_cursor_and_discards_results(self):
        lib = sizes._native()
        if lib is None:
            self.skipTest('build size_core --release to check native cancellation')
        child = self.root / 'child'
        child.mkdir()
        cancel = threading.Event()
        advance = lib.miller_advance_v1

        def cancel_on_return(*args):
            done = advance(*args)
            cancel.set()
            return done

        with (patch.object(lib, 'miller_advance_v1', cancel_on_return),
              patch.object(lib, 'miller_close_v1', wraps=lib.miller_close_v1) as close):
            self.assertTrue(calculate_directory_size(self.root, cancel).cancelled)
            close.assert_called_once()
        self.assertIsNone(cached_size(child))
        self.assertIsNone(cached_size(self.root))

    def test_hint_never_skips_recheck_even_if_directory_mtime_is_unchanged(self):
        child = self.root / 'sub'
        child.mkdir()
        path = child / 'file'
        path.write_bytes(b'a')
        first = calculate_directory_size(self.root)
        mtime = self.root.stat().st_mtime_ns
        path.write_bytes(b'changed')
        self.assertEqual(mtime, self.root.stat().st_mtime_ns)
        with (patch('os.stat', side_effect=AssertionError),
              patch('os.lstat', side_effect=AssertionError)):
            self.assertEqual(cached_size(self.root), first)
        self.assertEqual(calculate_directory_size(self.root).size, 7)
        self.assertEqual(cached_size(child).size, 7)
        path.write_bytes(b'changed again')
        self.assertEqual(calculate_directory_size(child).size, 13)
        self.assertIsNone(cached_size(self.root))
        child.rename(self.root / 'renamed')
        calculate_directory_size(self.root)
        self.assertIsNone(cached_size(child))

    def test_invalidate_path_parents_and_descendants_not_prefix_siblings(self):
        changed = self.root / 'a'
        child = changed / 'child'
        child.mkdir(parents=True)
        sibling = self.root / 'ab'
        sibling.mkdir()
        calculate_directory_size(self.root)
        invalidate_sizes([changed])
        for path in (self.root, changed, child):
            self.assertIsNone(cached_size(path))
        self.assertIsNotNone(cached_size(sibling))
        invalidate_sizes(sibling / 'file')
        self.assertIsNone(cached_size(sibling))

    def test_cache_is_bounded_and_keeps_the_requested_root(self):
        for i in range(6):
            (self.root / str(i)).mkdir()
        with patch.object(sizes, '_MAX_SIZES', 3):
            result = calculate_directory_size(self.root)
            self.assertEqual(len(self.service.cache), 3)
            self.assertEqual(cached_size(self.root), result)
            self.assertEqual(result.directory_count, 6)

    def test_partial_walk_does_not_publish_any_hints(self):
        readable = self.root / 'readable'
        readable.mkdir()
        blocked = self.root / 'blocked'
        blocked.mkdir()
        calculate_directory_size(self.root)
        scandir = os.scandir

        def restricted(path):
            if path == os.fsencode(blocked):
                raise PermissionError
            return scandir(path)

        with (patch.object(sizes, '_native', return_value=None),
              patch('os.scandir', restricted)):
            self.assertEqual(calculate_directory_size(self.root),
                             DirectorySizeData(0, 0, 2, 1))
        self.assertIsNone(cached_size(self.root))
        self.assertIsNone(cached_size(readable))

    def test_pre_cancelled_does_not_start_a_scan(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(sizes, '_scan', side_effect=AssertionError):
            self.assertEqual(calculate_directory_size(self.root, cancel),
                             DirectorySizeData(0, 0, 0, 0, True))

    def test_invalidation_cannot_be_undone_by_an_inflight_scan(self):
        started = threading.Event()
        resume = threading.Event()

        def late_answer(key, stop):
            started.set()
            self.assertTrue(resume.wait(2))
            self.assertTrue(stop())
            return DirectorySizeData(99, 1, 0, 0), {}

        with patch.object(sizes, '_scan', late_answer), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(calculate_directory_size, self.root)
            self.assertTrue(started.wait(2))
            invalidate_sizes([self.root / 'new'])
            resume.set()
            self.assertTrue(pending.result(2).cancelled)
        self.assertIsNone(cached_size(self.root))
        self.assertEqual(calculate_directory_size(self.root).size, 0)

    def test_same_root_and_subtree_share_walk_despite_first_caller_cancelling(self):
        child = self.root / 'child'
        child.mkdir()
        (child / 'file').write_bytes(b'123')
        cancel = threading.Event()
        started = threading.Event()
        resume = threading.Event()
        scan = sizes._scan
        join = self.service._join

        def paused_scan(key, stop):
            started.set()
            self.assertTrue(resume.wait(2))
            return scan(key, stop)

        joined = []

        def observe_join(*args):
            # _join runs with the condition held; observe both subscribers.
            joined.append(True)
            self.service.changed.notify_all()
            return join(*args)

        with (patch.object(sizes, '_scan', side_effect=paused_scan) as call,
              patch.object(self.service, '_join', observe_join),
              ThreadPoolExecutor(3) as pool):
            owner = pool.submit(calculate_directory_size, self.root, cancel)
            self.assertTrue(started.wait(2))
            same = pool.submit(calculate_directory_size, self.root)
            nested = pool.submit(calculate_directory_size, child)
            with self.service.changed:
                self.assertTrue(self.service.changed.wait_for(lambda: len(joined) == 2, 2))
            cancel.set()
            resume.set()
            self.assertTrue(owner.result(2).cancelled)
            self.assertEqual(same.result(2), DirectorySizeData(3, 1, 1, 0))
            self.assertEqual(nested.result(2), DirectorySizeData(3, 1, 0, 0))
            self.assertEqual(call.call_count, 1)

    def test_live_subscriber_retries_after_another_window_invalidates(self):
        original = sizes._scan
        calls = []

        def invalidate_first(key, stop):
            calls.append(key)
            if len(calls) == 1:
                invalidate_sizes([self.root])
                (self.root / 'file').write_bytes(b'123')
            return original(key, stop)

        with patch.object(sizes, '_scan', side_effect=invalidate_first):
            result = calculate_directory_size(self.root, threading.Event())
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, DirectorySizeData(3, 1, 0, 0))

    def test_queued_requests_can_cancel_without_an_extra_scan(self):
        ready = threading.Barrier(sizes._MAX_SCANS + 1)
        release = threading.Event()

        def occupied(key, stop):
            ready.wait(2)
            self.assertTrue(release.wait(2))
            return DirectorySizeData(1, 1, 0, 0), {}

        with (patch.object(sizes, '_scan', side_effect=occupied) as call,
              ThreadPoolExecutor(sizes._MAX_SCANS + 1) as pool):
            running = [pool.submit(calculate_directory_size, self.root / str(i))
                       for i in range(sizes._MAX_SCANS)]
            ready.wait(2)
            cancel = threading.Event()
            waiting = pool.submit(calculate_directory_size, self.root / 'other', cancel)
            cancel.set()
            self.assertTrue(waiting.result(2).cancelled)
            release.set()
            self.assertTrue(all(not task.result(2).cancelled for task in running))
            self.assertEqual(call.call_count, sizes._MAX_SCANS)

    def test_private_disk_hints_are_stale_and_not_loaded_after_invalidation(self):
        path = sizes._hint_file()
        key = os.fsencode(self.root)
        stale = DirectorySizeData(19, 1, 0, 0)
        sizes._write_hints(path, [(key, stale)])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        with patch.object(self.service.dirty, 'wait', return_value=False):
            self.service._sync_hints()
            self.assertEqual(cached_size(self.root), stale)
            self.assertEqual(calculate_directory_size(self.root).size, 0)
            invalidate_sizes(self.root)
            self.service._sync_hints()
            self.assertIsNone(cached_size(self.root))
        path.write_bytes(b'broken')
        self.assertFalse(sizes._read_hints(path))


if __name__ == '__main__':
    unittest.main()
