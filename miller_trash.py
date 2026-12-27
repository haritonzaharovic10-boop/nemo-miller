"""System Trash via GIO. All calls that access GVfs run off the GTK thread."""

from dataclasses import dataclass
from pathlib import Path

from gi.repository import Gio, GLib


_ATTRIBUTES = (
    'standard::name,standard::display-name,standard::type,standard::size,trash::orig-path,'
    'trash::deletion-date,id::file,etag::value,time::changed,time::changed-usec'
)
_QUERY = Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS
_MOVE = Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE


@dataclass(frozen=True)
class TrashItem:
    # The backend may assign distinct URIs to identically named entries.
    uri: str
    name: str
    original: Path | None
    deleted: str
    is_dir: bool
    size: int | None
    file_id: str | None
    version: tuple


@dataclass(frozen=True)
class TrashResult:
    succeeded: tuple[TrashItem, ...]
    failures: tuple[tuple[TrashItem, str], ...]


def _original_path(info):
    try:
        raw = info.get_attribute_byte_string(Gio.FILE_ATTRIBUTE_TRASH_ORIG_PATH)
    except UnicodeDecodeError:
        # Never construct a restore destination from a lossy display string.
        return None
    if raw:
        path = Path(raw)
        if path.is_absolute() and path.name and '..' not in path.parts:
            return path
    return None


def _item(file, info):
    deleted = info.get_attribute_string(Gio.FILE_ATTRIBUTE_TRASH_DELETION_DATE)
    return TrashItem(
        uri=file.get_uri(), name=info.get_display_name(), original=_original_path(info),
        deleted=deleted.replace('T', ' ', 1) if deleted else '',
        is_dir=info.get_file_type() == Gio.FileType.DIRECTORY,
        size=info.get_size() if info.has_attribute(Gio.FILE_ATTRIBUTE_STANDARD_SIZE) else None,
        file_id=info.get_attribute_string(Gio.FILE_ATTRIBUTE_ID_FILE),
        version=(info.get_attribute_string(Gio.FILE_ATTRIBUTE_ETAG_VALUE),
                 info.get_attribute_uint64('time::changed'),
                 info.get_attribute_uint32('time::changed-usec')),
    )


def list_trash(cancellable):
    """Snapshot top-level trash entries only. Never return an incomplete listing."""
    root = Gio.File.new_for_uri('trash:///')
    entries = root.enumerate_children(_ATTRIBUTES, _QUERY, cancellable)
    items = []
    try:
        while (info := entries.next_file(cancellable)) is not None:
            items.append(_item(entries.get_child(info), info))
    finally:
        entries.close(None)
    cancellable.set_error_if_cancelled()
    # GVfs dates have second precision. Keep tie ordering reproducible on F5.
    return tuple(sorted(items, key=lambda item: (item.deleted, item.uri), reverse=True))


def _checked_source(root, item, cancellable):
    # A URI can be reused between the user's confirmation and the operation.
    # Do not follow links or operate on a local path, the root or a descendant.
    source = Gio.File.new_for_uri(item.uri)
    parent = source.get_parent()
    if not parent or not parent.equal(root) or source.get_uri() != item.uri:
        raise ValueError('Not a top-level Trash entry')
    if not item.file_id:
        raise ValueError('Cannot verify the identity of this Trash entry')
    info = source.query_info(_ATTRIBUTES, _QUERY, cancellable)
    if _item(source, info) != item:
        raise ValueError('Trash entry changed; refresh and try again')
    return source


def _restore(source, item, cancellable):
    if item.original is None:
        raise ValueError('Original path is unavailable')
    destination = Gio.File.new_for_path(str(item.original))
    # A backend move only: no overwrite or copy-and-delete fallback, and no
    # reconstruction of missing parents or traversal of a trashed directory.
    return source.move(destination, _MOVE, cancellable, None)


def _apply(items, operation, cancellable):
    root = Gio.File.new_for_uri('trash:///')
    succeeded, failures = [], []
    for item in items:
        if cancellable.is_cancelled():
            break
        try:
            source = _checked_source(root, item, cancellable)
            if not operation(source, item, cancellable):
                raise ValueError('Operation not supported by this Trash backend')
            succeeded.append(item)
        except GLib.Error as error:
            if error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
                failures.append((item, 'Destination already exists. Nothing was overwritten.'))
            else:
                failures.append((item, error.message))
        except (OSError, ValueError) as error:
            failures.append((item, str(error)))
    return TrashResult(tuple(succeeded), tuple(failures))


def restore_items(items, cancellable):
    return _apply(items, _restore, cancellable)


def empty_trash(items, cancellable):
    """Only expunge the confirmed snapshot, never re-enumerate to find targets."""
    return _apply(items, lambda source, item, cancel: source.delete(cancel), cancellable)
