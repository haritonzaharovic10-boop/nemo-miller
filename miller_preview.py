"""Bounded file previews and the compact metadata inspector."""

import csv
import io
import mimetypes
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GObject, GLib, Gtk, Pango
from gi.repository import GdkPixbuf

from miller_media import MediaPreview
from miller_sizes import cached_size, calculate_directory_size


_LOADERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix='preview')
MAX_PREVIEW_BYTES = 256 * 1024
MAX_PREVIEW_LINES = 200
UNSUPPORTED_PREVIEW_IMAGE = (
    Path(__file__).resolve().parent /
    "assets" / "unsupported-preview-original.png"
)


@dataclass(frozen=True)
class FilePreviewData:
    kind: str
    text: str = ""
    truncated: bool = False
    message: str = ""


def load_file_preview(path):
    """Load bounded plain text metadata or classify an image/unsupported file."""
    path = Path(path)
    if not path.is_file():
        return FilePreviewData(kind='unsupported', message='Not a regular file')
    mime_type, _encoding = mimetypes.guess_type(str(path))
    if mime_type == 'application/pdf':
        return FilePreviewData(kind='pdf')
    if mime_type and mime_type.startswith(('video/', 'audio/')):
        return FilePreviewData(kind=mime_type.split('/')[0])
    if mime_type and mime_type.startswith("image/"):
        return FilePreviewData(kind="image")

    text_mime = (
        mime_type is None or
        mime_type.startswith("text/") or
        mime_type in {
            "application/json",
            "application/xml",
            "application/javascript",
            "application/x-python",
            "application/x-sh",
            "application/x-perl",
        }
    )
    if not text_mime:
        return FilePreviewData(
            kind="unsupported", message=mime_type or "Unsupported file"
        )

    try:
        with open(path, "rb") as file_handle:
            content = file_handle.read(MAX_PREVIEW_BYTES + 1)
    except OSError as error:
        return FilePreviewData(kind="unsupported", message=str(error))

    if b"\x00" in content:
        return FilePreviewData(kind="unsupported", message="Binary file")

    byte_truncated = len(content) > MAX_PREVIEW_BYTES
    content = content[:MAX_PREVIEW_BYTES]
    text = content.decode("utf-8", errors="replace")
    lines = text.splitlines()
    line_truncated = len(lines) > MAX_PREVIEW_LINES
    visible_text = "\n".join(lines[:MAX_PREVIEW_LINES])
    return FilePreviewData(
        kind="text",
        text=visible_text,
        truncated=byte_truncated or line_truncated,
    )


class FilePreviewColumn(Gtk.Box):
    """One renderer, shared by the inline view and expanded Quick Look."""

    __gsignals__ = {'zoom': (GObject.SignalFlags.RUN_LAST, None, ())}

    def __init__(self, path):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.path = Path(path)
        self._destroyed = False
        self._pixbuf = None
        self.preview_kind = "loading"
        self.set_hexpand(False)
        self.set_size_request(1, -1)
        self.get_style_context().add_class("file-preview-column")
        self.connect("destroy", self._on_destroy)

        header = Gtk.Box(spacing=4)
        title = Gtk.Label(label=self.path.name)
        title.set_xalign(0)
        title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        title.set_margin_start(8)
        title.set_margin_end(8)
        header.pack_start(title, True, True, 0)
        self.expand_button = Gtk.Button()
        self.expand_button.set_can_focus(False)
        self.expand_button.connect('clicked', lambda *_: self.emit('zoom'))
        self.set_expanded(False)
        header.pack_end(self.expand_button, False, False, 0)
        self.pack_start(header, False, False, 0)

        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        loading = Gtk.Label(label="Loading preview…")
        loading.get_style_context().add_class("dim-label")
        self.content.pack_start(loading, True, True, 12)
        self.pack_start(self.content, True, True, 0)
        self.show_all()

        self._future = None
        self._delay = GLib.timeout_add(45, self._start_load)

    def set_expanded(self, expanded):
        icon = 'view-restore-symbolic' if expanded else 'view-fullscreen-symbolic'
        self.expand_button.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU))
        self.expand_button.set_tooltip_text('Close Quick Look (Esc)' if expanded
                                            else 'Quick Look (Shift+Space)')

    def _start_load(self):
        self._delay = None
        self._future = _LOADERS.submit(self._load_preview)
        return False

    def _on_destroy(self, widget):
        self._destroyed = True
        if self._delay is not None:
            GLib.source_remove(self._delay)
        if self._future is not None:
            self._future.cancel()

    def _load_preview(self):
        data = load_file_preview(self.path)
        pixbuf = None
        if data.kind == 'pdf':
            # Render only the first page at a bounded scale, never in the GTK loop.
            try:
                image = subprocess.run(
                    ['pdftoppm', '-f', '1', '-l', '1', '-scale-to', '1600',
                     '-singlefile', '-png', str(self.path.absolute())],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=5, check=True,
                )
                loader = GdkPixbuf.PixbufLoader.new_with_type('png')
                loader.write(image.stdout)
                loader.close()
                pixbuf = loader.get_pixbuf()
            except (OSError, GLib.Error, subprocess.SubprocessError):
                data = FilePreviewData('unsupported', message='PDF preview unavailable')
        if data.kind == "image":
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(self.path), 1920, 1920, True
                )
            except Exception as error:
                data = FilePreviewData(
                    kind="unsupported", message=f"Image error: {error}"
                )

        if data.kind == "unsupported" and UNSUPPORTED_PREVIEW_IMAGE.exists():
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(UNSUPPORTED_PREVIEW_IMAGE), 512, 512, True
                )
            except Exception:
                pixbuf = None

        GLib.idle_add(self._apply_preview, data, pixbuf)

    def _apply_preview(self, data, pixbuf):
        if self._destroyed:
            return False
        self.preview_kind = data.kind
        for child in self.content.get_children():
            self.content.remove(child)

        if data.kind in ('video', 'audio'):
            player = MediaPreview(self.path, audio=data.kind == 'audio')
            self.content.pack_start(player, True, True, 0)
        elif data.kind == 'text':
            self._show_text(data)
        else:
            self._show_image_or_fallback(data, pixbuf)
        self.content.show_all()
        return False

    def _show_text(self, data):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        if self.path.suffix.lower() == '.csv' and self._show_csv(scroll, data):
            return
        text_view = self._text_view()
        text_view.set_can_focus(False)
        text_view.set_editable(False)
        text_view.set_cursor_visible(False)
        text_view.set_monospace(True)
        text_view.set_wrap_mode(Gtk.WrapMode.NONE)
        text_view.set_left_margin(8)
        text_view.set_right_margin(8)
        text_view.set_top_margin(8)
        text_view.set_bottom_margin(8)
        text_view.get_buffer().set_text(data.text)
        scroll.add(text_view)
        self.content.pack_start(scroll, True, True, 0)

        if data.truncated:
            status = Gtk.Label(label="Preview truncated")
            status.get_style_context().add_class("dim-label")
            self.content.pack_start(status, False, False, 6)

    def _text_view(self):
        try:
            gi.require_version('GtkSource', '4')
            from gi.repository import GtkSource
            language = GtkSource.LanguageManager.get_default().guess_language(str(self.path), None)
            if language:
                buffer = GtkSource.Buffer.new_with_language(language)
                scheme = GtkSource.StyleSchemeManager.get_default().get_scheme('oblivion')
                if scheme:
                    buffer.set_style_scheme(scheme)
                return GtkSource.View.new_with_buffer(buffer)
        except (ValueError, ImportError):
            pass
        return Gtk.TextView()

    def _show_csv(self, scroll, data):
        try:
            reader = csv.reader(io.StringIO(data.text))
            rows = [row[:24] for row in reader]
        except csv.Error:
            return False
        count = max(map(len, rows), default=0)
        if not count:
            return False
        model = Gtk.ListStore(*([str] * count))
        for row in rows:
            model.append(row + [''] * (count - len(row)))
        table = Gtk.TreeView(model=model)
        table.set_can_focus(False)
        table.set_headers_visible(False)
        table.set_enable_search(False)
        for index in range(count):
            cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
            column = Gtk.TreeViewColumn(str(index + 1), cell, text=index)
            column.set_max_width(320)
            table.append_column(column)
        scroll.add(table)
        self.content.pack_start(scroll, True, True, 0)
        if data.truncated or count == 24:
            self.content.pack_start(Gtk.Label(label='Preview: up to 200 lines × 24 columns'),
                                    False, False, 6)
        return True

    def _show_image_or_fallback(self, data, pixbuf):
        self._pixbuf = pixbuf
        if pixbuf is not None:
            drawing = Gtk.DrawingArea()
            drawing.set_size_request(1, 1)
            drawing.set_vexpand(True)
            drawing.connect("draw", self._draw_pixbuf)
            self.content.pack_start(drawing, True, True, 0)
        else:
            icon = Gtk.Image.new_from_icon_name(
                "dialog-question-symbolic", Gtk.IconSize.DIALOG
            )
            self.content.pack_start(icon, True, True, 12)

        if data.kind == "unsupported":
            message = Gtk.Label(label=data.message or "Preview unavailable")
            message.set_ellipsize(Pango.EllipsizeMode.END)
            message.set_max_width_chars(1)
            message.set_tooltip_text(data.message or "Preview unavailable")
            message.set_margin_start(8)
            message.set_margin_end(8)
            message.set_margin_bottom(8)
            message.get_style_context().add_class("dim-label")
            self.content.pack_start(message, False, False, 0)

    def _draw_pixbuf(self, widget, context):
        if self._pixbuf is None:
            return False
        allocation = widget.get_allocation()
        pixbuf_width = self._pixbuf.get_width()
        pixbuf_height = self._pixbuf.get_height()
        scale = min(
            allocation.width / pixbuf_width,
            allocation.height / pixbuf_height,
        )
        x = (allocation.width - pixbuf_width * scale) / 2
        y = (allocation.height - pixbuf_height * scale) / 2
        context.save()
        context.translate(x, y)
        context.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(context, self._pixbuf, 0, 0)
        context.paint()
        context.restore()
        return False


class PreviewPanel(Gtk.Box):
    """Metadata inspector for the active file or directory."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.get_style_context().add_class('inspector')
        self.set_size_request(236, -1)
        self._size_timer = None

        self.icon_theme = Gtk.IconTheme.get_default()
        self._directory_size_request_id = 0
        self._directory_size_cancel_event = None
        self._current_item_path = None
        self.connect("destroy", self._on_destroy)

        # Large icon
        self.icon_image = Gtk.Image()
        self.pack_start(self.icon_image, False, False, 0)

        # File name
        self.name_label = Gtk.Label()
        self.name_label.set_line_wrap(True)
        self.name_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.name_label.set_max_width_chars(18)
        self.name_label.set_lines(3)
        self.name_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.name_label.get_style_context().add_class("preview-title")
        self.pack_start(self.name_label, False, False, 0)

        # Separator
        separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        self.pack_start(separator, False, False, 10)

        # Information grid
        self.info_grid = Gtk.Grid()
        self.info_grid.set_column_spacing(8)
        self.info_grid.set_row_spacing(6)
        self.pack_start(self.info_grid, False, False, 0)

        self.show_all()

    def update(self, item, reuse=False):
        """Updates the preview with item information"""
        if reuse and item and self._current_item_path == item.path:
            return
        request_id = self._cancel_directory_size_request()
        if item is None:
            self._clear_widgets()
            return
        self._current_item_path = item.path

        icon = item.get_icon(self.icon_theme, 48)
        if icon:
            self.icon_image.set_from_pixbuf(icon)

        self.name_label.set_tooltip_text(item.name)
        self.name_label.set_markup(f"<b>{GLib.markup_escape_text(item.name)}</b>")

        # Clear previous info
        for child in self.info_grid.get_children():
            self.info_grid.remove(child)

        row = 0

        # Type
        if item.is_dir:
            file_type = "Folder"
        else:
            mime_type, _ = mimetypes.guess_type(str(item.path))
            file_type = mime_type or "File"
        self._add_info_row("Type:", file_type, row)
        row += 1

        size_value = None
        contents_value = None
        if item.is_dir:
            size_value = self._add_info_row("Size:", "Calculating…", row)
            row += 1
            contents_value = self._add_info_row(
                "Contents:", "Calculating…", row
            )
            row += 1
        else:
            try:
                size = item.size if item.size is not None else item.path.stat().st_size
                self._add_info_row("Size:", GLib.format_size(size), row)
                row += 1
            except (PermissionError, OSError):
                pass

        # Modified date
        try:
            mtime = item.modified if item.modified is not None else item.path.stat().st_mtime
            from datetime import datetime
            mtime_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
            self._add_info_row("Modified:", mtime_str, row)
            row += 1
        except (PermissionError, OSError):
            pass

        # Path
        self._add_info_row("Path:", str(item.path.parent), row)

        self.info_grid.show_all()
        if item.is_dir:
            hint = cached_size(item.path)
            if hint is not None:
                size_value.set_text('≈ ' + GLib.format_size(hint.size))
                contents_value.set_text(f'≈ {hint.file_count + hint.directory_count} items')
            self._size_timer = GLib.timeout_add(
                110, self._start_directory_size_request,
                request_id, item.path, size_value, contents_value,
            )

    def _add_info_row(self, label_text, value_text, row):
        """Adds an information row"""
        label = Gtk.Label(label=label_text)
        label.set_xalign(1)
        label.get_style_context().add_class("dim-label")
        self.info_grid.attach(label, 0, row, 1, 1)

        value = Gtk.Label(label=value_text)
        value.set_xalign(0)
        value.set_line_wrap(True)
        value.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        value.set_max_width_chars(13)
        value.set_hexpand(True)
        value.set_lines(4)
        value.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        value.set_tooltip_text(value_text)
        value.set_selectable(True)
        value.set_can_focus(False)
        self.info_grid.attach(value, 1, row, 1, 1)
        return value

    def _cancel_directory_size_request(self):
        """Cancel an obsolete scan and return a fresh request identity."""
        if self._size_timer is not None:
            GLib.source_remove(self._size_timer)
            self._size_timer = None
        if self._directory_size_cancel_event is not None:
            self._directory_size_cancel_event.set()
        self._directory_size_cancel_event = None
        self._directory_size_request_id += 1
        return self._directory_size_request_id

    def _start_directory_size_request(self, request_id, path,
                                      size_value, contents_value):
        self._size_timer = None
        cancel_event = threading.Event()
        self._directory_size_cancel_event = cancel_event

        def calculate():
            result = calculate_directory_size(path, cancel_event)
            GLib.idle_add(
                self._apply_directory_size,
                request_id,
                Path(path),
                size_value,
                contents_value,
                result,
            )

        threading.Thread(target=calculate, daemon=True).start()

    def _apply_directory_size(self, request_id, path, size_value,
                              contents_value, result):
        """Apply a scan result only while its directory remains active."""
        if (result.cancelled or
                request_id != self._directory_size_request_id or
                path != self._current_item_path):
            return False

        size_text = GLib.format_size(result.size)
        if result.error_count:
            size_text += " (partial)"
        size_value.set_text(size_text)
        size_value.set_tooltip_text(size_text)

        item_count = result.file_count + result.directory_count
        contents_text = "Empty" if item_count == 0 else f"{item_count} items"
        if result.error_count:
            contents_text += f" · {result.error_count} unreadable"
        contents_value.set_text(contents_text)
        contents_value.set_tooltip_text(contents_text)
        self._directory_size_cancel_event = None
        return False

    def clear(self):
        """Clears the metadata inspector."""
        self._cancel_directory_size_request()
        self._clear_widgets()

    def _clear_widgets(self):
        self._current_item_path = None
        self.icon_image.clear()
        self.name_label.set_text("")
        for child in self.info_grid.get_children():
            self.info_grid.remove(child)

    def _on_destroy(self, widget):
        self._cancel_directory_size_request()
