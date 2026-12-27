"""Miller column geometry, manual sizing and shared preview slot."""

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from miller_columns import ColumnView, SORT_NAME, SORT_MODES
from miller_preview import FilePreviewColumn


RESIZE_HANDLE_WIDTH = 6


INACTIVE_WIDTH = 156
MIN_WORKING_WIDTH = 296
MIN_PREVIEW_WIDTH = 340


def column_widths(available, count, active, with_preview=False, overrides=None):
    """Keep old folders compact; scroll instead of squeezing the working pair.

    Return widths for real directories only, plus the optional file preview.
    A folder lookahead, unlike a file preview, is another inactive column.
    """
    if not 0 <= active < count:
        raise ValueError('The working column must exist')
    widths = list(overrides or [-1] * count)
    for i, width in enumerate(widths):
        if i != active and width < 0:
            widths[i] = INACTIVE_WIDTH
    rest = (available - RESIZE_HANDLE_WIDTH * (count - 1)
            - sum(width for i, width in enumerate(widths) if i != active))
    preview = 0
    if widths[active] < 0:
        auto_width = min(round(rest * 0.46), rest - MIN_PREVIEW_WIDTH) if with_preview else rest
        widths[active] = max(MIN_WORKING_WIDTH, auto_width)
    if with_preview:
        preview = max(MIN_PREVIEW_WIDTH, rest - widths[active])
    return widths, preview


class ResizeHandle(Gtk.EventBox):
    """Handle for resizing columns"""

    def __init__(self, on_drag):
        super().__init__()
        self.on_drag = on_drag
        self.dragging = False
        self.start_x = 0

        # Visual separator
        separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        separator.set_halign(Gtk.Align.CENTER)
        self.add(separator)

        # Style
        self.get_style_context().add_class("resize-handle")
        self.set_size_request(RESIZE_HANDLE_WIDTH, -1)

        # Events
        self.set_events(Gdk.EventMask.BUTTON_PRESS_MASK |
                       Gdk.EventMask.BUTTON_RELEASE_MASK |
                       Gdk.EventMask.POINTER_MOTION_MASK)

        self.connect("button-press-event", self._on_button_press)
        self.connect("button-release-event", self._on_button_release)
        self.connect("motion-notify-event", self._on_motion)
        self.connect("enter-notify-event", self._on_enter)
        self.connect("leave-notify-event", self._on_leave)

    def _on_button_press(self, widget, event):
        """Handles mouse button press"""
        if event.button == 1:
            self.dragging = True
            self.start_x = event.x_root
            return True
        return False

    def _on_button_release(self, widget, event):
        """Handles mouse button release"""
        self.dragging = False
        return True

    def _on_motion(self, widget, event):
        """Handles mouse motion during drag"""
        if self.dragging:
            delta = event.x_root - self.start_x
            self.start_x = event.x_root
            self.on_drag(self, delta)
            return True
        return False

    def _on_enter(self, widget, event):
        """Handles mouse enter - changes cursor"""
        window = self.get_window()
        if window:
            window.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), "col-resize"))

    def _on_leave(self, widget, event):
        """Handles mouse leave - resets cursor"""
        if not self.dragging:
            window = self.get_window()
            if window:
                window.set_cursor(None)


class MillerColumnsContainer(Gtk.Box):
    """Container for Miller columns with resizing support"""

    def __init__(self, on_item_selected, on_item_activated,
                 on_files_dropped, on_drag_finished,
                 sort_mode=SORT_NAME, show_hidden=False):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL)
        self.set_hexpand(True)
        self.set_halign(Gtk.Align.FILL)
        self.set_size_request(1, -1)
        self.on_item_selected_callback = on_item_selected
        self.on_item_activated_callback = on_item_activated
        self.on_files_dropped_callback = on_files_dropped
        self.on_drag_finished_callback = on_drag_finished
        self.sort_mode = sort_mode
        self.show_hidden = show_hidden
        self.viewport = Gtk.ScrolledWindow()
        self.viewport.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.viewport.add(self)
        self.viewport.connect('size-allocate', self._on_size_allocate)
        self.viewport.get_hadjustment().connect('changed', self._scroll_to_working)
        self._geometry = None
        self._reveal = True
        self.quick_look = False
        self.connect('destroy', self._destroy)
        self._width_distribution_source_id = None

        self.columns = []  # List of ColumnView
        self.handles = []  # List of ResizeHandle
        self.column_widths = []  # Column widths (-1 = auto)
        self.reserved_child_column_index = 0
        self.file_preview = None
        self.file_preview_source = None

        self.get_style_context().add_class("miller-columns-container")

    def add_column(self, path):
        """Adds a new column"""
        self.clear_file_preview()
        column = ColumnView(
            path,
            self._on_item_selected,
            self.on_item_activated_callback,
            self.on_files_dropped_callback,
            self.on_drag_finished_callback,
            self.sort_mode,
            self.show_hidden,
        )
        # Do not let a newly-created column raise the window's natural
        # width before the container has had a chance to distribute space.
        column.set_size_request(1, -1)

        # If there are existing columns, add a resize handle
        if self.columns:
            handle = ResizeHandle(self._on_handle_drag)
            handle.column_index = len(self.columns) - 1
            self.handles.append(handle)
            self.pack_start(handle, False, False, 0)
            handle.show_all()

        column.connect('summary-changed', self._column_changed)
        self.columns.append(column)
        self.column_widths.append(-1)  # -1 means "auto"

        self.pack_start(column, False, True, 0)
        column.show_all()

        # Recalculate widths
        self._schedule_width_distribution()

        return column

    def remove_columns_after(self, column):
        """Removes all columns after the specified one"""
        if column not in self.columns:
            return

        self.clear_file_preview()

        idx = self.columns.index(column)

        # Remove columns and handles
        while len(self.columns) > idx + 1:
            col = self.columns.pop()
            self.remove(col)
            col.destroy()
            self.column_widths.pop()

            if self.handles:
                handle = self.handles.pop()
                self.remove(handle)
                handle.destroy()

        # Recalculate widths
        self._schedule_width_distribution()

    def clear(self):
        """Removes all columns"""
        self.clear_file_preview()
        for col in self.columns:
            self.remove(col)
            col.destroy()
        for handle in self.handles:
            self.remove(handle)
            handle.destroy()
        self.columns.clear()
        self.handles.clear()
        self.column_widths.clear()
        self.reserved_child_column_index = 0

    def show_file_preview(self, column, path):
        """Fill the reserved child slot with a non-navigation file preview."""
        if column not in self.columns:
            return
        if (self.file_preview_source is column and self.file_preview is not None
                and self.file_preview.path == path):
            return  # A sibling changed; retain the decoder and playback position.
        self.clear_file_preview()
        preview = FilePreviewColumn(path)
        preview.connect('zoom', self.get_toplevel()._toggle_quick_look)
        preview.set_expanded(self.quick_look)
        self.file_preview_source = column
        self.file_preview = preview
        self.pack_start(preview, False, True, 0)
        preview.show_all()
        if self.quick_look:
            preview.get_style_context().add_class('quick-look')
        self._reveal = True
        self._schedule_width_distribution()

    def set_quick_look(self, enabled):
        """Expand the live preview, without unmapping its decoder."""
        self.quick_look = enabled
        for widget in self.columns + self.handles:
            widget.set_visible(not enabled)
        if self.file_preview:
            style = self.file_preview.get_style_context()
            if enabled:
                style.add_class('quick-look')
            else:
                style.remove_class('quick-look')
        self._reveal = True
        self._schedule_width_distribution()

    @property
    def working_column(self):
        if self.columns:
            return self.columns[min(self.reserved_child_column_index, len(self.columns) - 1)]
        return None

    def _column_changed(self, column):
        if column is self.working_column:
            self.get_toplevel().status.update(column)

    def clear_file_preview(self):
        """Remove the transient preview slot without changing directories."""
        if self.file_preview is not None:
            self.remove(self.file_preview)
            self.file_preview.destroy()
        self.file_preview = None
        self.file_preview_source = None

    def _on_item_selected(self, column, item):
        """Handles selection and recalculates widths"""
        self.on_item_selected_callback(column, item)

    def reserve_child_slot(self, column):
        """Choose which column receives focus styling and spare width."""
        if column not in self.columns:
            return
        index = self.columns.index(column)
        if self.reserved_child_column_index != index:
            # Manual divider positions are local to the current working column.
            self.column_widths = [-1] * len(self.columns)
        self.reserved_child_column_index = index
        self._column_changed(column)
        self._reveal = True
        self._schedule_width_distribution()

    def set_sort_mode(self, sort_mode, preserve_active_index_column=None):
        if sort_mode not in SORT_MODES:
            return False
        self.sort_mode = sort_mode
        active_changed = False
        for column in self.columns:
            active_changed = column.set_sort_mode(
                sort_mode,
                preserve_active_index=column is preserve_active_index_column,
            ) or active_changed
        return active_changed

    def set_show_hidden(self, show_hidden):
        if self.show_hidden == show_hidden:
            return {}
        self.show_hidden = show_hidden
        active_changed = {}
        for column in self.columns:
            active_changed[column] = column.set_show_hidden(show_hidden)
        return active_changed

    def _destroy(self, *args):
        if self._width_distribution_source_id is not None:
            GLib.source_remove(self._width_distribution_source_id)
        self._width_distribution_source_id = None

    def _on_size_allocate(self, widget, allocation):
        if self._geometry != allocation.width:
            self._geometry = allocation.width
            self._reveal = True
            self._schedule_width_distribution()

    def _schedule_width_distribution(self):
        if self._width_distribution_source_id is None:
            self._width_distribution_source_id = GLib.idle_add(
                self._distribute_widths, priority=GLib.PRIORITY_HIGH_IDLE,
            )

    def _distribute_widths(self):
        self._width_distribution_source_id = None
        width = self.viewport.get_allocated_width()
        if not self.columns or width <= 1:
            return False
        if self.quick_look and self.file_preview:
            self.file_preview.set_size_request(width, -1)
            return False
        active = self.columns.index(self.working_column)
        widths, preview = column_widths(width, len(self.columns), active,
                                        bool(self.file_preview), self.column_widths)
        for i, (column, requested) in enumerate(zip(self.columns, widths)):
            column.set_working(i == active)
            column.set_size_request(requested, -1)
        if self.file_preview is not None:
            self.file_preview.set_size_request(preview, -1)
        self._scroll_to_working(self.viewport.get_hadjustment())
        return False

    def _scroll_to_working(self, adjustment):
        if not self._reveal or self.quick_look or not self.columns:
            return
        # When deep, scroll just far enough to reveal the active column and
        # its preview; if the pair itself won't fit, prefer the working folder.
        pos = sum(max(0, c.get_size_request().width) + RESIZE_HANDLE_WIDTH
                  for c in self.columns[:self.reserved_child_column_index])
        right = adjustment.get_upper() - adjustment.get_page_size()
        adjustment.set_value(min(pos, max(0, right)))
        if right >= pos or right == 0 and pos == 0:
            self._reveal = False

    def _on_handle_drag(self, handle, delta):
        i = handle.column_index
        if i + 1 >= len(self.columns):
            return
        left, right = self.columns[i:i+2]
        left_width, right_width = left.get_allocated_width(), right.get_allocated_width()
        limits = [MIN_WORKING_WIDTH if column is self.working_column else ColumnView.MIN_WIDTH
                  for column in (left, right)]
        delta = max(limits[0] - left_width, min(int(delta), right_width - limits[1]))
        self.column_widths[i:i+2] = [left_width + delta, right_width - delta]
        self._schedule_width_distribution()
