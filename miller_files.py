"""Local file operations, clipboard formats and operation target selection."""

import os
import shutil
import urllib.parse
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, Gtk

from miller_sizes import invalidate_sizes


CLIPBOARD_COPY = "copy"
CLIPBOARD_CUT = "cut"

GNOME_COPIED_FILES_NAME = "x-special/gnome-copied-files"
URI_LIST_NAME = "text/uri-list"
GNOME_COPIED_FILES_INFO = 1
URI_LIST_INFO = 2


class FileOperationError(Exception):
    """A user-facing file operation failure."""


def path_exists(path):
    path = Path(path)
    return path.exists() or path.is_symlink()


def resolve_operation_paths(marked_paths, active_path):
    """Use ordered marked paths, otherwise one active path if available."""
    marked = tuple(Path(path) for path in marked_paths)
    if marked:
        return marked
    if active_path is None:
        return ()
    return (Path(active_path),)


def resolve_drag_paths(ordered_marked_paths, pressed_path):
    """Drag the complete marked set only when the gesture starts on it."""
    marked = tuple(Path(path) for path in ordered_marked_paths)
    if pressed_path is None:
        return ()
    pressed_path = Path(pressed_path)
    if pressed_path in marked:
        return marked
    return (pressed_path,)


def decode_local_path(value):
    """Decode a local file URI or ordinary path argument."""
    value = str(value)
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme == "file":
        if parsed.netloc not in ("", "localhost"):
            raise ValueError(f"Unsupported file URI host: {parsed.netloc}")
        return Path(urllib.parse.unquote(parsed.path))
    return Path(value)


def resolve_startup_target(value, home=None):
    """Return an existing start directory and optional file to select."""
    fallback = Path(home or Path.home()).expanduser()
    try:
        fallback = fallback.resolve(strict=True)
    except (OSError, RuntimeError):
        fallback = Path.home()

    if value is None:
        return fallback, None
    try:
        target = decode_local_path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return fallback, None
    if target.is_dir():
        return target, None
    if target.is_file():
        return target.parent, target
    return fallback, None


def resolve_refreshed_active_path(previous_paths, refreshed_paths,
                                  previous_active_path,
                                  preferred_active_path=None):
    """Preserve ACTIVE or choose its next/previous neighbor after refresh."""
    previous_paths = tuple(Path(path) for path in previous_paths)
    refreshed_paths = tuple(Path(path) for path in refreshed_paths)
    previous_active_path = (
        Path(previous_active_path)
        if previous_active_path is not None else None
    )
    preferred_active_path = (
        Path(preferred_active_path)
        if preferred_active_path is not None else previous_active_path
    )

    if preferred_active_path in refreshed_paths:
        return preferred_active_path
    if previous_active_path is None or not refreshed_paths:
        return None
    try:
        previous_index = previous_paths.index(previous_active_path)
    except ValueError:
        return None
    return refreshed_paths[min(previous_index, len(refreshed_paths) - 1)]


def serialize_gnome_file_clipboard(mode, paths):
    """Serialize paths using the GNOME/Nemo copied-files convention."""
    if mode not in (CLIPBOARD_COPY, CLIPBOARD_CUT):
        raise ValueError(f"Unsupported clipboard mode: {mode}")
    lines = [mode]
    lines.extend(Path(path).resolve().as_uri() for path in paths)
    # Nemo splits every line after mode into a URI, including a trailing empty
    # line. Never append a final newline: it would become an invalid "" path.
    return "\n".join(lines).encode("utf-8")


def parse_file_uri_list(text):
    """Parse local file URIs from clipboard text in visible order."""
    paths = []
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        uri = raw_line.strip()
        if not uri or uri.startswith("#"):
            continue
        parsed = urllib.parse.urlsplit(uri)
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise FileOperationError(f"Unsupported clipboard URI: {uri}")
        paths.append(Path(urllib.parse.unquote(parsed.path)))
    return tuple(paths)


def parse_gnome_file_clipboard(data):
    """Return mode and ordered local paths from GNOME copied-files data."""
    if isinstance(data, bytes):
        text = data.rstrip(b"\x00").decode("utf-8", errors="strict")
    else:
        text = str(data)
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() not in (CLIPBOARD_COPY, CLIPBOARD_CUT):
        raise FileOperationError("Clipboard does not contain a valid file operation")
    mode = lines[0].strip()
    paths = parse_file_uri_list("\n".join(lines[1:]))
    if not paths:
        raise FileOperationError("Clipboard file list is empty")
    return mode, paths


def resolve_operation_destination(column_path, active_path, active_is_directory):
    """Use an active directory as destination, otherwise the column path."""
    if active_path is not None and active_is_directory:
        return Path(active_path)
    return Path(column_path)


def validate_name(name):
    """Validate one basename used by rename/new-folder operations."""
    if not name or name in ('.', '..') or '/' in name:
        raise FileOperationError(
            "Name must be non-empty, not '.' or '..', and contain no '/'"
        )
    return name


def _require_source(source):
    source = Path(source)
    if not path_exists(source):
        raise FileOperationError(f"Source does not exist: {source}")
    return source


def _require_destination_directory(destination_directory):
    destination_directory = Path(destination_directory)
    if not destination_directory.is_dir():
        raise FileOperationError(
            f"Destination is not a directory: {destination_directory}"
        )
    return destination_directory


def _available_destination(source, destination_directory):
    destination = destination_directory / source.name
    if path_exists(destination):
        raise FileOperationError(f"Destination already exists: {destination}")
    return destination


def _reject_recursive_destination(source, destination):
    if source.is_symlink() or not source.is_dir():
        return
    try:
        source_resolved = source.resolve(strict=True)
        destination_resolved = destination.resolve(strict=False)
    except (OSError, RuntimeError) as error:
        raise FileOperationError(f"Cannot validate destination: {error}") from error
    if (destination_resolved == source_resolved or
            source_resolved in destination_resolved.parents):
        raise FileOperationError(
            f"Cannot copy or move a directory into itself: {source}"
        )


def copy_path(source, destination_directory):
    """Copy one path without overwriting and return its destination."""
    source = _require_source(source)
    destination_directory = _require_destination_directory(destination_directory)
    destination = _available_destination(source, destination_directory)
    _reject_recursive_destination(source, destination)

    try:
        if source.is_symlink():
            os.symlink(os.readlink(source), destination)
        elif source.is_dir():
            shutil.copytree(source, destination, symlinks=True)
        else:
            shutil.copy2(source, destination, follow_symlinks=False)
    except (OSError, shutil.Error) as error:
        raise FileOperationError(str(error)) from error
    return destination


def move_path(source, destination_directory):
    """Move one path without overwriting and return its destination."""
    source = _require_source(source)
    destination_directory = _require_destination_directory(destination_directory)
    destination = _available_destination(source, destination_directory)
    _reject_recursive_destination(source, destination)

    try:
        shutil.move(str(source), str(destination))
    except (OSError, shutil.Error) as error:
        raise FileOperationError(str(error)) from error
    return destination


def rename_path(source, new_name):
    """Rename one path within its parent without overwriting."""
    source = _require_source(source)
    validate_name(new_name)
    destination = source.parent / new_name
    if destination == source:
        return source
    if path_exists(destination):
        raise FileOperationError(f"Destination already exists: {destination}")
    try:
        source.rename(destination)
    except OSError as error:
        raise FileOperationError(str(error)) from error
    return destination


def create_folder(destination_directory, name):
    """Create one folder without overwriting and return its path."""
    destination_directory = _require_destination_directory(destination_directory)
    validate_name(name)
    destination = destination_directory / name
    if path_exists(destination):
        raise FileOperationError(f"Destination already exists: {destination}")
    try:
        destination.mkdir()
    except OSError as error:
        raise FileOperationError(str(error)) from error
    return destination


def create_empty_file(destination_directory, name):
    """Create one empty file without replacing an existing entry."""
    destination_directory = _require_destination_directory(destination_directory)
    validate_name(name)
    destination = destination_directory / name
    if path_exists(destination):
        raise FileOperationError(f"Destination already exists: {destination}")
    try:
        with destination.open("x", encoding="utf-8"):
            pass
    except OSError as error:
        raise FileOperationError(str(error)) from error
    return destination


def trash_path(path):
    """Move one path to the desktop trash; never permanently delete it."""
    path = _require_source(path)
    try:
        trashed = Gio.File.new_for_path(str(path)).trash(None)
    except Exception as error:
        raise FileOperationError(str(error)) from error
    if not trashed:
        raise FileOperationError(f"Trash operation was not supported for: {path}")


class FileActions:
    """Window handlers for clipboard, drag-and-drop and filesystem changes."""

    def _stage_clipboard(self, mode, column):
        """Snapshot focused-column targets without changing their marks."""
        paths = column.get_operation_paths()
        if paths:
            self._publish_file_clipboard(mode, paths)

    def _copy_active_path(self, column):
        """Copy the absolute path of the focused column's ACTIVE item."""
        item = column.get_active_item()
        if item is None:
            return
        Gtk.Clipboard.get(self.clipboard_selection).set_text(
            str(item.path), -1
        )

    def _publish_file_clipboard(self, mode, paths):
        """Own the X11 clipboard and advertise GNOME/Nemo file targets."""
        paths = tuple(Path(path) for path in paths)
        owned = Gtk.selection_owner_set(
            self.clipboard_owner,
            self.clipboard_selection,
            Gdk.CURRENT_TIME,
        )
        self.clipboard_mode = mode
        self.clipboard_paths = paths
        if not owned:
            self._show_error(
                "Clipboard unavailable",
                "Could not publish files to the desktop clipboard."
            )

    def _on_clipboard_selection_get(self, widget, selection_data, info, time_):
        """Provide advertised file data when another application requests it."""
        if not self.clipboard_paths or self.clipboard_mode is None:
            return
        if info == GNOME_COPIED_FILES_INFO:
            payload = serialize_gnome_file_clipboard(
                self.clipboard_mode, self.clipboard_paths
            )
            selection_data.set(
                self.gnome_copied_files_target, 8, payload
            )
        elif info == URI_LIST_INFO:
            selection_data.set_uris([
                path.resolve().as_uri() for path in self.clipboard_paths
            ])

    def _on_clipboard_selection_clear(self, widget, event):
        """Drop stale internal state when another owner replaces clipboard."""
        self.clipboard_mode = None
        self.clipboard_paths = ()
        return False

    def _paste_clipboard(self, column):
        """Request external file targets, falling back to in-app state."""
        destination_directory = column.get_operation_destination()
        clipboard = Gtk.Clipboard.get(self.clipboard_selection)
        clipboard.request_targets(
            self._on_clipboard_targets_received,
            destination_directory,
        )

    def _on_clipboard_targets_received(self, clipboard, targets, n_targets,
                                       destination_directory):
        """Choose the richest supported external file clipboard format."""
        targets = tuple((targets or ())[:n_targets])
        if self.gnome_copied_files_target in targets:
            clipboard.request_contents(
                self.gnome_copied_files_target,
                self._on_clipboard_contents_received,
                (destination_directory, GNOME_COPIED_FILES_INFO),
            )
            return
        if self.uri_list_target in targets:
            clipboard.request_contents(
                self.uri_list_target,
                self._on_clipboard_contents_received,
                (destination_directory, URI_LIST_INFO),
            )
            return
        if (self.clipboard_mode in (CLIPBOARD_COPY, CLIPBOARD_CUT) and
                self.clipboard_paths):
            self._execute_paste(
                self.clipboard_mode,
                self.clipboard_paths,
                destination_directory,
            )

    def _on_clipboard_contents_received(self, clipboard, selection_data,
                                        context):
        """Parse external file targets and execute the existing paste path."""
        destination_directory, target_info = context
        try:
            if target_info == GNOME_COPIED_FILES_INFO:
                mode, paths = parse_gnome_file_clipboard(
                    selection_data.get_data()
                )
            else:
                uris = selection_data.get_uris() or ()
                mode = CLIPBOARD_COPY
                paths = parse_file_uri_list("\n".join(uris))
                if not paths:
                    raise FileOperationError("Clipboard file list is empty")
        except (FileOperationError, UnicodeError) as error:
            self._show_error("Paste failed", str(error))
            return
        self._execute_paste(mode, paths, destination_directory)

    def _execute_paste(self, mode, clipboard_paths, destination_directory,
                       update_cut_clipboard=True, failure_title="Paste failed"):
        """Copy or move parsed clipboard paths into a resolved destination."""
        clipboard_paths = tuple(Path(path) for path in clipboard_paths)
        destination_directory = Path(destination_directory)
        failures = []
        succeeded = []
        affected_directories = {destination_directory}
        operation = copy_path if mode == CLIPBOARD_COPY else move_path

        for source in clipboard_paths:
            if mode == CLIPBOARD_CUT:
                affected_directories.add(source.parent)
            try:
                operation(source, destination_directory)
            except FileOperationError as error:
                failures.append((source, str(error)))
            else:
                succeeded.append(source)

        # Refresh even after failure because a recursive/cross-filesystem
        # operation may have created a partial destination before reporting it.
        self._refresh_after_mutation(affected_directories)

        if mode == CLIPBOARD_CUT and update_cut_clipboard:
            failed_paths = {path for path, _message in failures}
            remaining_paths = tuple(
                path for path in clipboard_paths if path in failed_paths
            )
            if remaining_paths:
                self._publish_file_clipboard(CLIPBOARD_CUT, remaining_paths)
            else:
                self.clipboard_mode = None
                self.clipboard_paths = ()
                Gtk.selection_owner_set(
                    None,
                    self.clipboard_selection,
                    Gdk.CURRENT_TIME,
                )

        self._show_operation_failures(failure_title, failures)
        return tuple(succeeded), tuple(failures)

    def _on_files_dropped(self, uris, destination_directory, action,
                          drag_context, time_):
        """Execute one external/internal URI drop through safe file ops."""
        try:
            paths = parse_file_uri_list("\n".join(uris))
            if not paths:
                raise FileOperationError("Dropped file list is empty")
        except (FileOperationError, UnicodeError) as error:
            Gtk.drag_finish(drag_context, False, False, time_)
            self._show_error("Drop failed", str(error))
            return

        mode = (
            CLIPBOARD_CUT
            if action & Gdk.DragAction.MOVE
            else CLIPBOARD_COPY
        )
        succeeded, _failures = self._execute_paste(
            mode,
            paths,
            destination_directory,
            update_cut_clipboard=False,
            failure_title="Drop failed",
        )
        # The receiver has already performed MOVE itself, so the source must
        # never delete files in response to drag completion.
        Gtk.drag_finish(drag_context, bool(succeeded), False, time_)

    def _on_drag_finished(self, paths):
        """Refresh sources after another application accepted a MOVE drag."""
        self._refresh_after_mutation({Path(path).parent for path in paths})

    def _rename_operation_target(self, column):
        """Prompt for and rename exactly one focused-column target."""
        targets = column.get_operation_paths()
        if not targets:
            return
        if len(targets) != 1:
            self._show_error(
                "Rename unavailable",
                "Select or mark exactly one item to rename."
            )
            return

        source = targets[0]
        new_name = self._prompt_for_name("Rename", source.name)
        if new_name is None:
            return
        try:
            destination = rename_path(source, new_name)
        except FileOperationError as error:
            self._show_operation_failures(
                "Rename failed", [(source, str(error))]
            )
            return

        self.clipboard_paths = tuple(
            destination if path == source else path
            for path in self.clipboard_paths
        )
        self._refresh_after_mutation(
            {source.parent}, replacements={source: destination}
        )

    def _trash_operation_targets(self, column):
        """Move focused-column targets to Trash without delete fallback."""
        targets = column.get_operation_paths()
        if not targets:
            return

        failures = []
        succeeded = []
        affected_directories = set()
        for target in targets:
            try:
                trash_path(target)
            except FileOperationError as error:
                failures.append((target, str(error)))
            else:
                succeeded.append(target)
                affected_directories.add(target.parent)

        if succeeded:
            succeeded_set = set(succeeded)
            self.clipboard_paths = tuple(
                path for path in self.clipboard_paths
                if path not in succeeded_set
            )
            if not self.clipboard_paths:
                self.clipboard_mode = None
            self._refresh_after_mutation(affected_directories)

        self._show_operation_failures("Move to Trash failed", failures)

    def _create_new_folder(self, column):
        """Prompt for and create a folder in the operation destination."""
        destination_directory = column.get_operation_destination()
        name = self._prompt_for_name("New Folder", "New Folder")
        if name is None:
            return
        try:
            create_folder(destination_directory, name)
        except FileOperationError as error:
            self._show_operation_failures(
                "Create folder failed", [(destination_directory, str(error))]
            )
            return
        self._refresh_after_mutation({destination_directory})

    def _create_new_file(self, column):
        """Prompt for and create an empty file in the operation destination."""
        destination_directory = column.get_operation_destination()
        name = self._prompt_for_name("New File", "New File")
        if name is None:
            return
        try:
            created = create_empty_file(destination_directory, name)
        except FileOperationError as error:
            self._show_operation_failures(
                "Create file failed",
                [(destination_directory / name, str(error))],
            )
            return

        self._refresh_after_mutation({destination_directory})
        destination_column = next(
            (candidate for candidate in self.columns_container.columns
             if candidate.path == destination_directory),
            None,
        )
        if destination_column is not None:
            destination_column.select_path(created)
            destination_column.grab_navigation_focus()

    def _toolbar_operation_column(self):
        """Resolve the column matching the current path-bar directory."""
        for column in self.columns_container.columns:
            if column.path == self.current_path:
                return column
        if self.columns_container.columns:
            return self.columns_container.columns[-1]
        return None

    def _on_new_file_button(self, button):
        column = self._toolbar_operation_column()
        if column is not None:
            self._create_new_file(column)

    def _on_new_folder_button(self, button):
        column = self._toolbar_operation_column()
        if column is not None:
            self._create_new_folder(column)

    def _prompt_for_name(self, title, initial_name):
        """Show a small modal basename prompt and return text or None."""
        dialog = Gtk.Dialog(
            title=title,
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OK, Gtk.ResponseType.OK,
        )
        dialog.set_default_response(Gtk.ResponseType.OK)

        entry = Gtk.Entry()
        entry.set_text(initial_name)
        entry.select_region(0, -1)
        entry.set_activates_default(True)
        entry.set_margin_start(12)
        entry.set_margin_end(12)
        entry.set_margin_top(12)
        entry.set_margin_bottom(12)
        dialog.get_content_area().pack_start(entry, False, False, 0)
        dialog.show_all()

        response = dialog.run()
        name = entry.get_text() if response == Gtk.ResponseType.OK else None
        dialog.destroy()
        return name

    def _show_operation_failures(self, title, failures):
        """Show at most one concise error dialog for a batch operation."""
        if not failures:
            return
        lines = [f"{path.name or path}: {message}" for path, message in failures[:8]]
        if len(failures) > 8:
            lines.append(f"...and {len(failures) - 8} more")
        self._show_error(title, "\n".join(lines))

    def _show_error(self, title, detail):
        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dialog.format_secondary_text(detail)
        dialog.run()
        dialog.destroy()

    def _refresh_after_mutation(self, directory_paths, replacements=None):
        """Refresh affected live columns and prune missing child branches."""
        directory_paths = {Path(path) for path in directory_paths}
        invalidate_sizes(directory_paths)
        replacements = replacements or {}
        focused_column = self._get_focused_column()
        focused_active_changed = False

        index = 0
        while index < len(self.columns_container.columns):
            column = self.columns_container.columns[index]
            if not column.path.is_dir():
                if index > 0:
                    self.columns_container.remove_columns_after(
                        self.columns_container.columns[index - 1]
                    )
                break
            if column.path in directory_paths or (
                    column.sort_mode == "size-largest" and any(
                        column.path in path.parents for path in directory_paths)):
                active_changed = column.refresh(replacements)
                if column is focused_column:
                    focused_active_changed = active_changed
            index += 1

        if (focused_active_changed and
                focused_column in self.columns_container.columns):
            active_item = focused_column.get_active_item()
            self.columns_container.remove_columns_after(focused_column)
            self.columns_container.reserve_child_slot(focused_column)
            if active_item is not None and active_item.is_dir:
                self.columns_container.add_column(active_item.path)

        if self.columns_container.columns:
            self.current_path = self.columns_container.columns[-1].path
            self._update_path_bar()

        if focused_column in self.columns_container.columns:
            active_item = focused_column.get_active_item()
            self.preview_panel.update(active_item)
            if active_item is not None and not active_item.is_dir:
                self.columns_container.show_file_preview(
                    focused_column, active_item.path
                )
            focused_column.grab_navigation_focus()
        else:
            self.preview_panel.clear()
