"""Directory entries, sort order and a single GTK navigation column."""

import mimetypes
import os
import threading
from functools import lru_cache
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GObject, GLib, Gtk, Pango

from miller_files import (
    path_exists, resolve_drag_paths, resolve_operation_destination,
    resolve_operation_paths, resolve_refreshed_active_path,
)
from miller_sizes import calculate_directory_size


SORT_NAME = "name"
SORT_MODIFIED_NEWEST = "modified-newest"
SORT_SIZE_LARGEST = "size-largest"
SORT_MODES = (SORT_NAME, SORT_MODIFIED_NEWEST, SORT_SIZE_LARGEST)


def sort_file_items(items, sort_mode=SORT_NAME, size_by_path=None):
    """Sort FileItems by name, modification time, or measured size."""
    if sort_mode not in SORT_MODES:
        sort_mode = SORT_NAME

    def key(item):
        name_key = item.name.casefold()
        if sort_mode == SORT_NAME:
            return (not item.is_dir, name_key)
        if sort_mode == SORT_SIZE_LARGEST:
            size = (size_by_path or {}).get(item.path)
            if size is None:
                return (1, 0, name_key)
            return (0, -size, name_key)
        try:
            modified = item.modified if item.modified is not None else item.path.stat().st_mtime
        except OSError:
            modified = float("-inf")
        return (not item.is_dir, -modified, name_key)

    return sorted(items, key=key)


def next_sort_mode(sort_mode):
    """Return the next mode in the Tab cycle."""
    try:
        index = SORT_MODES.index(sort_mode)
    except ValueError:
        index = 0
    return SORT_MODES[(index + 1) % len(SORT_MODES)]


@lru_cache(maxsize=256)
def _icon(theme, name, size):
    return theme.load_icon(name, size, Gtk.IconLookupFlags.FORCE_SIZE)


class FileItem:
    """Represents a file or directory"""

    def __init__(self, path):
        self.path = Path(path)
        self.name = self.path.name or str(self.path)
        entry = path if isinstance(path, os.DirEntry) else self.path
        self.is_dir = entry.is_dir()
        self.is_symlink = entry.is_symlink()
        self.size = None
        self.modified = None
        try:
            metadata = entry.stat(follow_symlinks=not self.is_symlink)
            if not self.is_dir:
                self.size = metadata.st_size
            if not self.is_symlink:
                self.modified = metadata.st_mtime
        except OSError:
            pass

    def get_icon(self, icon_theme, size=24):
        """Gets the appropriate icon for the file"""
        try:
            if self.is_dir:
                icon_name = "folder"
            else:
                mime_type, _ = mimetypes.guess_type(str(self.path))
                if mime_type:
                    # Convert MIME type to icon name
                    icon_name = mime_type.replace('/', '-')
                    if not icon_theme.has_icon(icon_name):
                        # Try with generic category
                        icon_name = mime_type.split('/')[0] + "-x-generic"
                        if not icon_theme.has_icon(icon_name):
                            icon_name = "text-x-generic"
                else:
                    icon_name = "text-x-generic"

            if icon_theme.has_icon(icon_name):
                return _icon(icon_theme, icon_name, size)
            else:
                return _icon(icon_theme, "text-x-generic", size)
        except Exception:
            # Fallback to generic icon
            try:
                return _icon(icon_theme, "text-x-generic", size)
            except Exception:
                return None


class ColumnView(Gtk.Box):
    """A single column in the Miller view"""

    __gsignals__ = {'summary-changed': (GObject.SignalFlags.RUN_LAST, None, ())}
    MIN_WIDTH = 112

    def __init__(self, path, on_item_selected, on_item_activated,
                 on_files_dropped, on_drag_finished,
                 sort_mode=SORT_NAME, show_hidden=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.path = Path(path)
        self.on_item_selected = on_item_selected
        self.on_item_activated = on_item_activated
        self.on_files_dropped = on_files_dropped
        self.on_drag_finished = on_drag_finished
        self.sort_mode = sort_mode
        self.show_hidden = show_hidden
        self.icon_theme = Gtk.IconTheme.get_default()
        self.active_item_path = None
        self.marked_paths = set()
        self.mark_anchor_path = None
        self._extend_marks_on_next_selection = False
        self._suppress_navigation_callback = False
        self._pressed_path = None
        self._pending_plain_click_path = None
        self._drag_paths = ()
        self._working = False
        self._items = []
        self._size_by_path = {}
        self._size_sort_request_id = 0
        self._size_sort_cancel_event = None
        self.connect("destroy", self._on_destroy)

        # Set minimum width
        self.set_hexpand(False)
        self.set_size_request(self.MIN_WIDTH, -1)

        # ScrolledWindow for the list
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)

        # ListBox for items
        self.listbox = Gtk.ListBox()
        self._reveal_after_sort = None
        self.listbox.connect_after('size-allocate', self._reveal_sorted_row)
        self.listbox.set_can_focus(True)
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_activate_on_single_click(False)
        self.listbox.connect("row-selected", self._on_row_selected)
        self.listbox.connect("row-activated", self._on_row_activated)
        self.listbox.connect("button-press-event", self._on_button_press)
        self.listbox.connect("button-release-event", self._on_button_release)
        self.listbox.drag_source_set(
            Gdk.ModifierType.BUTTON1_MASK,
            [],
            Gdk.DragAction.COPY | Gdk.DragAction.MOVE,
        )
        self.listbox.drag_source_add_uri_targets()
        self.listbox.connect("drag-begin", self._on_drag_begin)
        self.listbox.connect("drag-data-get", self._on_drag_data_get)
        self.listbox.connect("drag-end", self._on_drag_end)
        self.listbox.drag_dest_set(
            Gtk.DestDefaults.ALL,
            [],
            Gdk.DragAction.COPY | Gdk.DragAction.MOVE,
        )
        self.listbox.drag_dest_add_uri_targets()
        self.listbox.connect("drag-data-received", self._on_drag_data_received)
        self.listbox.get_style_context().add_class("miller-column")

        scroll.add(self.listbox)
        self.pack_start(scroll, True, True, 0)

        self.populate()

    def populate(self):
        """Populates the column with directory contents"""
        self._cancel_size_sort()
        self.listbox.set_sort_func(None)
        items = []

        try:
            with os.scandir(self.path) as entries:
                for entry in entries:
                    try:
                        if self.show_hidden or not entry.name.startswith('.'):
                            items.append(FileItem(entry))
                    except OSError:
                        continue

        except PermissionError:
            label = Gtk.Label(label="Permission denied")
            label.set_margin_top(20)
            label.set_margin_bottom(20)
            self._render_rows_with_message(label)
            return
        except Exception as e:
            label = Gtk.Label(label=f"Error: {str(e)}")
            label.set_margin_top(20)
            self._render_rows_with_message(label)
            return

        self._items = items
        self._size_by_path = {item.path: item.size for item in items if item.size is not None}
        self._render_item_rows(sort_file_items(items, self.sort_mode, self._size_by_path))
        if self.sort_mode == SORT_SIZE_LARGEST and items:
            self._start_size_sort()

    def _render_rows_with_message(self, label):
        self._items = []
        self._size_by_path = {}
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_tooltip_text(label.get_text())
        for child in self.listbox.get_children():
            self.listbox.remove(child)
        self.listbox.add(label)
        self.listbox.show_all()

    def _render_item_rows(self, items):
        for child in self.listbox.get_children():
            self.listbox.remove(child)
        for item in items:
            self.listbox.add(self._create_row(item))
        self.listbox.show_all()

    def _cancel_size_sort(self):
        if self._size_sort_cancel_event is not None:
            self._size_sort_cancel_event.set()
        self._size_sort_cancel_event = None
        self._size_sort_request_id += 1

    def _start_size_sort(self):
        cancel_event = threading.Event()
        self._size_sort_cancel_event = cancel_event
        request_id = self._size_sort_request_id
        items = tuple(self._items)

        def calculate_sizes():
            sizes = {}
            for item in items:
                if cancel_event.is_set():
                    return
                if item.is_dir:
                    result = calculate_directory_size(
                        item.path, cancel_event
                    )
                    if result.cancelled:
                        return
                    sizes[item.path] = result.size
                else:
                    sizes[item.path] = item.size if item.size is not None else -1

            if not cancel_event.is_set():
                GLib.idle_add(self._apply_size_sort, request_id, sizes)

        threading.Thread(target=calculate_sizes, daemon=True).start()

    def _apply_size_sort(self, request_id, sizes):
        if (request_id != self._size_sort_request_id or
                self.sort_mode != SORT_SIZE_LARGEST):
            return False

        self._size_sort_cancel_event = None
        self._reorder(sizes, preserve_index=False)
        return False

    def _reorder(self, sizes, preserve_index):
        # Only synchronous Tab follows the index. GTK keeps the selected
        # row itself when sorting the existing rows in place.
        previous_active_path = self.active_item_path
        active_index = None
        if preserve_index:
            selected = self.listbox.get_selected_row()
            if selected is not None:
                active_index = selected.get_index()
        self._size_by_path = sizes
        sorted_items = sort_file_items(self._items, self.sort_mode, sizes)

        self._suppress_navigation_callback = True
        try:
            order = {item.path: index for index, item in enumerate(sorted_items)}
            for row in self.listbox.get_children():
                if hasattr(row, 'item'):
                    row.order = order[row.item.path]
                    self._update_row_size(row)
            if order:
                self.listbox.set_sort_func(lambda a, b: a.order - b.order)
                if active_index is not None:
                    self.listbox.select_row(self.listbox.get_row_at_index(active_index))
                self._reveal_after_sort = self.listbox.get_selected_row()
        finally:
            self._suppress_navigation_callback = False
        self.emit('summary-changed')
        return self.active_item_path != previous_active_path

    def _reveal_sorted_row(self, listbox, allocation):
        # Tab can focus a row while it still has its pre-sort coordinates.
        # Correct the scroll once, without stealing focus or changing selection.
        row = self._reveal_after_sort
        self._reveal_after_sort = None
        if row is not None and row is listbox.get_selected_row() and row.is_focus():
            bounds = row.get_allocation()
            listbox.get_adjustment().clamp_page(bounds.y, bounds.y + bounds.height)

    def _on_destroy(self, widget):
        self._cancel_size_sort()

    def _create_row(self, item):
        """Creates a row for an item"""
        row = Gtk.ListBoxRow()
        row.item = item

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hbox.set_margin_start(8)
        hbox.set_margin_end(8)
        hbox.set_margin_top(4)
        hbox.set_margin_bottom(4)

        # Icon
        icon = item.get_icon(self.icon_theme, 20)
        if icon:
            image = Gtk.Image.new_from_pixbuf(icon)
        else:
            image = Gtk.Image.new_from_icon_name("text-x-generic", Gtk.IconSize.LARGE_TOOLBAR)
        hbox.pack_start(image, False, False, 0)

        # File name
        label = Gtk.Label(label=item.name)
        label.set_xalign(0)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_hexpand(True)
        hbox.pack_start(label, True, True, 0)

        # Arrow for directories
        if item.is_dir:
            arrow = Gtk.Image.new_from_icon_name("go-next-symbolic", Gtk.IconSize.MENU)
            arrow.set_opacity(0.5)
            hbox.pack_end(arrow, False, False, 0)

        row.size_label = Gtk.Label()
        row.size_label.get_style_context().add_class('size')
        row.size_label.set_no_show_all(True)
        hbox.pack_end(row.size_label, False, False, 0)
        self._update_row_size(row)
        row.set_tooltip_text(item.name)
        row.add(hbox)
        return row

    def set_working(self, working):
        if self._working != working:
            self._working = working
            style = self.get_style_context()
            if working:
                style.add_class('working')
            else:
                style.remove_class('working')
            for row in self.listbox.get_children():
                if hasattr(row, 'item'):
                    self._update_row_size(row)

    def _update_row_size(self, row):
        size = self._size_by_path.get(row.item.path, -1)
        row.size_label.set_visible(self._working and size >= 0)
        if self._working and size >= 0:
            row.size_label.set_text(GLib.format_size(size))

    def summary(self):
        parts = [f'{len(self._items)} items']
        if self.marked_paths:
            paths = [item.path for item in self._items if item.path in self.marked_paths]
            if paths:
                parts.append(f'{len(paths)} marked')
                sizes = [self._size_by_path.get(path, -1) for path in paths]
                if min(sizes) >= 0:
                    parts.append(GLib.format_size(sum(sizes)))
        return '  ·  '.join(parts)

    def _on_row_selected(self, listbox, row):
        """Handles row selection"""
        if row and hasattr(row, 'item'):
            self.active_item_path = row.item.path
            if self._extend_marks_on_next_selection:
                self._mark_range_to(row.item.path)
            if not self._suppress_navigation_callback:
                self.on_item_selected(self, row.item)
        elif row is None:
            self.active_item_path = None

    def _on_row_activated(self, listbox, row):
        """Handles row activation (double-click)"""
        if row and hasattr(row, 'item'):
            self.on_item_activated(row.item)

    def select_path(self, path, notify_navigation=True):
        """Select a path, optionally as visual-only path reconstruction."""
        path = Path(path)
        for row in self.listbox.get_children():
            if hasattr(row, 'item') and row.item.path == path:
                old_suppression = self._suppress_navigation_callback
                if not notify_navigation:
                    self._suppress_navigation_callback = True
                try:
                    self.listbox.select_row(row)
                finally:
                    self._suppress_navigation_callback = old_suppression
                return True
        return False

    def get_active_item(self):
        """Returns the single row that drives navigation and preview."""
        row = self.listbox.get_selected_row()
        if row is not None and hasattr(row, 'item'):
            return row.item
        return None

    def clear_active_item(self):
        """Clear the navigation cursor without changing operation marks."""
        self._suppress_navigation_callback = True
        try:
            self.listbox.unselect_all()
        finally:
            self._suppress_navigation_callback = False
        self.active_item_path = None

    def grab_navigation_focus(self, select_first=False):
        """Focus ACTIVE, optionally establishing the first row as ACTIVE."""
        row = self.listbox.get_selected_row()
        if row is None and select_first:
            row = self.listbox.get_row_at_index(0)
            if row is not None:
                # This changes ACTIVE only; MARKED paths remain independent.
                self.listbox.select_row(row)
        if row is not None:
            row.grab_focus()
        else:
            self.listbox.grab_focus()

    def select_boundary_item(self, first):
        """Establish ACTIVE when a focused column does not have one yet."""
        if first:
            row = self.listbox.get_row_at_index(0)
        else:
            rows = [
                child for child in self.listbox.get_children()
                if isinstance(child, Gtk.ListBoxRow) and hasattr(child, 'item')
            ]
            row = rows[-1] if rows else None
        if row is None or not hasattr(row, 'item'):
            return False
        self.listbox.select_row(row)
        row.grab_focus()
        return True

    def get_operation_destination(self):
        """Resolve paste/new-folder destination from this column's ACTIVE."""
        active_item = self.get_active_item()
        return resolve_operation_destination(
            self.path,
            active_item.path if active_item is not None else None,
            active_item.is_dir if active_item is not None else False,
        )

    def _on_button_press(self, listbox, event):
        """Updates marks for a mouse gesture while GTK controls the active row."""
        self._pressed_path = None
        self._pending_plain_click_path = None
        if event.button != 1 or event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        if event.state & (
                Gdk.ModifierType.MOD1_MASK |
                Gdk.ModifierType.MOD4_MASK |
                Gdk.ModifierType.SUPER_MASK):
            return False

        row = self.listbox.get_row_at_y(int(event.y))
        if row is None or not hasattr(row, 'item'):
            return False

        path = row.item.path
        self._pressed_path = path
        if event.state & Gdk.ModifierType.SHIFT_MASK:
            if self.mark_anchor_path is None:
                self.mark_anchor_path = self.active_item_path or path
            self._mark_range_to(path)
        elif event.state & Gdk.ModifierType.CONTROL_MASK:
            self._toggle_mark(path)
        else:
            if path in self.marked_paths:
                # Keep the full marked set long enough for GTK's drag
                # threshold to be crossed. A click without a drag collapses
                # it normally in _on_button_release().
                self._pending_plain_click_path = path
            else:
                self._apply_plain_click_marks(row.item)

        # SINGLE mode may natively deselect a Ctrl-clicked active row. Restore
        # that clicked row after GTK processes the event so it remains active.
        if event.state & (
                Gdk.ModifierType.CONTROL_MASK |
                Gdk.ModifierType.SHIFT_MASK):
            GLib.idle_add(self._ensure_mouse_active, row)
        return False

    def _on_button_release(self, listbox, event):
        """Complete a plain click only if it did not become a drag."""
        if event.button != 1:
            return False
        pending_path = self._pending_plain_click_path
        self._pending_plain_click_path = None
        self._pressed_path = None
        if pending_path is None:
            return False
        row = self._row_for_path(pending_path)
        if row is not None:
            self._apply_plain_click_marks(row.item)
        return False

    def _apply_plain_click_marks(self, item):
        """Apply the existing plain-click operation-selection semantics."""
        self.marked_paths = set() if item.is_dir else {item.path}
        self.mark_anchor_path = item.path
        self._refresh_mark_styles()

    def _row_for_path(self, path):
        path = Path(path)
        for row in self.listbox.get_children():
            if hasattr(row, 'item') and row.item.path == path:
                return row
        return None

    def _on_drag_begin(self, listbox, context):
        """Snapshot drag targets before mouse release can alter marks."""
        self._drag_paths = resolve_drag_paths(
            (item.path for item in self.get_marked_items()),
            self._pressed_path,
        )
        self._pending_plain_click_path = None
        if self._drag_paths:
            Gtk.drag_set_icon_name(context, "text-x-generic", 0, 0)

    def _on_drag_data_get(self, listbox, context, selection_data, info, time_):
        """Publish every dragged local path using the standard URI target."""
        if self._drag_paths:
            selection_data.set_uris([
                path.resolve().as_uri() for path in self._drag_paths
            ])

    def _on_drag_end(self, listbox, context):
        drag_paths = self._drag_paths
        action = context.get_selected_action()
        self._pressed_path = None
        self._pending_plain_click_path = None
        self._drag_paths = ()
        if drag_paths and action & Gdk.DragAction.MOVE:
            self.on_drag_finished(drag_paths)

    def _on_drag_data_received(self, listbox, context, x, y,
                               selection_data, info, time_):
        """Resolve the drop row and delegate filesystem semantics upward."""
        row = self.listbox.get_row_at_y(int(y))
        item = row.item if row is not None and hasattr(row, 'item') else None
        destination_directory = resolve_operation_destination(
            self.path,
            item.path if item is not None else None,
            item.is_dir if item is not None else False,
        )
        self.on_files_dropped(
            selection_data.get_uris() or (),
            destination_directory,
            context.get_selected_action(),
            context,
            time_,
        )

    def _ensure_mouse_active(self, row):
        """Keeps a modifier-clicked row active without opening it."""
        if row.get_parent() is self.listbox:
            self.listbox.select_row(row)
        return False

    def _ordered_item_paths(self):
        return [
            row.item.path for row in self.listbox.get_children()
            if hasattr(row, 'item')
        ]

    def _toggle_mark(self, path):
        if path in self.marked_paths:
            self.marked_paths.remove(path)
        else:
            self.marked_paths.add(path)
        if self.mark_anchor_path is None:
            self.mark_anchor_path = path
        self._refresh_mark_styles()

    def _mark_range_to(self, path):
        ordered_paths = self._ordered_item_paths()
        try:
            anchor_index = ordered_paths.index(self.mark_anchor_path)
            path_index = ordered_paths.index(path)
        except ValueError:
            self.mark_anchor_path = path
            self.marked_paths = {path}
        else:
            start, end = sorted((anchor_index, path_index))
            self.marked_paths = set(ordered_paths[start:end + 1])
        self._refresh_mark_styles()

    def _refresh_mark_styles(self):
        for row in self.listbox.get_children():
            if not hasattr(row, 'item'):
                continue
            style = row.get_style_context()
            if row.item.path in self.marked_paths:
                style.add_class("marked-item")
            else:
                style.remove_class("marked-item")
        self.emit('summary-changed')

    def prepare_keyboard_range_extension(self):
        """Lets native Shift+Up/Down move active, then marks its range."""
        if self.mark_anchor_path is None:
            self.mark_anchor_path = self.active_item_path
        self._extend_marks_on_next_selection = True
        GLib.idle_add(self._finish_keyboard_range_extension)

    def _finish_keyboard_range_extension(self):
        self._extend_marks_on_next_selection = False
        return False

    def toggle_active_mark(self):
        """Toggles the active item without changing active selection."""
        if self.active_item_path is None:
            return False
        self._toggle_mark(self.active_item_path)
        return True

    def mark_all(self):
        """Marks every selectable item without navigation side effects."""
        self.marked_paths = set(self._ordered_item_paths())
        self._refresh_mark_styles()

    def clear_marks(self):
        """Clears operation marks and anchor without changing active item."""
        had_marks = bool(self.marked_paths)
        self.marked_paths.clear()
        self.mark_anchor_path = None
        self._extend_marks_on_next_selection = False
        self._refresh_mark_styles()
        return had_marks

    def get_marked_items(self):
        """Returns marked items in visible row order for file operations."""
        return [
            row.item for row in self.listbox.get_children()
            if hasattr(row, 'item') and row.item.path in self.marked_paths
        ]

    def get_operation_paths(self):
        """Returns marked paths, or the active path as an implicit target."""
        return resolve_operation_paths(
            (item.path for item in self.get_marked_items()),
            self.active_item_path,
        )

    def refresh(self, replacements=None, preserve_active_index=False,
                preserve_hidden_marks=False):
        """Repopulate while preserving surviving active/marked paths."""
        previous_paths = self._ordered_item_paths()
        previous_active_path = self.active_item_path
        previous_active_index = None
        if preserve_active_index and previous_active_path is not None:
            try:
                previous_active_index = previous_paths.index(
                    previous_active_path
                )
            except ValueError:
                pass
        replacements = {
            Path(source): Path(destination)
            for source, destination in (replacements or {}).items()
        }
        active_path = replacements.get(
            self.active_item_path, self.active_item_path
        )
        marked_paths = {
            replacements.get(path, path) for path in self.marked_paths
        }
        anchor_path = replacements.get(
            self.mark_anchor_path, self.mark_anchor_path
        )

        self._extend_marks_on_next_selection = False
        self._suppress_navigation_callback = True
        try:
            self.populate()
            refreshed_paths = self._ordered_item_paths()
            visible_paths = set(refreshed_paths)
            if (previous_active_index is not None and refreshed_paths):
                selected_active_path = refreshed_paths[
                    min(previous_active_index, len(refreshed_paths) - 1)
                ]
            else:
                selected_active_path = resolve_refreshed_active_path(
                    previous_paths,
                    refreshed_paths,
                    previous_active_path,
                    active_path,
                )
            if preserve_hidden_marks:
                self.marked_paths = {
                    path for path in marked_paths if path_exists(path)
                }
                self.mark_anchor_path = (
                    anchor_path
                    if anchor_path is not None and path_exists(anchor_path)
                    else None
                )
            else:
                self.marked_paths = marked_paths & visible_paths
                self.mark_anchor_path = (
                    anchor_path if anchor_path in visible_paths else None
                )
            self.active_item_path = None
            if selected_active_path is not None:
                self.select_path(selected_active_path)
            else:
                self.listbox.unselect_all()
        finally:
            self._suppress_navigation_callback = False

        self._refresh_mark_styles()
        return selected_active_path != previous_active_path

    def set_sort_mode(self, sort_mode, preserve_active_index=False):
        if self.sort_mode == sort_mode:
            return False
        self.sort_mode = sort_mode
        self._cancel_size_sort()
        changed = self._reorder(self._size_by_path, preserve_active_index)
        if self.sort_mode == SORT_SIZE_LARGEST and self._items:
            self._start_size_sort()
        return changed

    def set_show_hidden(self, show_hidden):
        if self.show_hidden == show_hidden:
            return False
        self.show_hidden = show_hidden
        return self.refresh(preserve_hidden_marks=not show_hidden)

    def contains_focus(self, focused_widget):
        """Returns whether GTK focus is within this column's listbox."""
        while focused_widget is not None:
            if focused_widget is self.listbox:
                return True
            focused_widget = focused_widget.get_parent()
        return False
