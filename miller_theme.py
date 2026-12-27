"""App-local black surfaces, system accent, toolbar and selection status."""

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

from miller_columns import SORT_MODIFIED_NEWEST, SORT_NAME, SORT_SIZE_LARGEST


STYLE = b"""
.miller, .miller viewport, .miller list, .miller row, .miller stack,
.miller scrolledwindow, .miller textview, .miller textview text,
.miller .file-preview-column, .miller .inspector, .miller .topbar,
.miller .statusbar, .miller treeview.view, .miller .resize-handle {
    background-image: none; background-color: #000; color: #e5e5e5;
}
.miller .dim-label, .miller .size, .miller .statusbar label {
    color: #a4a4a4; opacity: 1;
}
.miller .topbar { padding: 5px 8px; border-bottom: 1px solid #252525; }
.miller .statusbar { padding: 4px 12px; border-top: 1px solid #252525; font-size: 90%; }
.miller .inspector { padding: 14px; }
.miller .preview-title { font-weight: bold; }
.miller .file-preview-column { border-left: 1px solid #272727; }
.miller .quick-look { border: 0; }
.miller .file-preview-column text { background-color: #000; }
.miller .topbar button, .miller .file-preview-column button, .miller treeview header button {
    min-height: 24px; min-width: 20px; padding: 3px 6px; border: 0;
    background-image: none; background-color: transparent; color: #e5e5e5;
    box-shadow: none; text-shadow: none; border-radius: 5px;
}
.miller .topbar .path-button { padding: 3px 5px; }
.miller .topbar .path-button:last-child { font-weight: bold; }
.miller .topbar entry, .miller .topbar combobox button {
    background-image: none; background-color: #101010; color: #e5e5e5;
    border: 1px solid #282828; border-radius: 6px; box-shadow: none;
}
.miller .topbar entry:focus { border-color: @theme_selected_bg_color; }
.miller .topbar button:hover, .miller .file-preview-column button:hover,
.miller .resize-handle:hover, .miller row:hover { background-color: #222; }
.miller .topbar button:checked { background-color: alpha(@theme_selected_bg_color, 0.46); }
.miller separator, .miller paned > separator {
    background-image: none; background-color: #282828; min-width: 1px; min-height: 1px;
}
.miller .resize-handle separator { background-color: #292929; }
.miller .resize-handle:hover separator { background-color: @theme_selected_bg_color; }
.miller .miller-column { padding: 4px 2px; }
.miller .miller-column row { padding: 0; border-radius: 5px; margin: 1px 2px; }
.miller .miller-column row:selected { background-color: #242424; color: #ddd; }
.miller .working .miller-column row:selected, .miller treeview.view:selected,
.miller list:not(.miller-column) row:selected {
    background-color: @theme_selected_bg_color; color: @theme_selected_fg_color;
}
.miller .working row:selected label.size { color: @theme_selected_fg_color; }
.miller .miller-column row.marked-item {
    background-color: alpha(@theme_selected_bg_color, 0.30);
    box-shadow: inset 3px 0 @theme_selected_bg_color;
}
.miller .miller-column row.marked-item:selected {
    box-shadow: inset 3px 0 #fff, inset 0 0 0 1px @theme_selected_bg_color;
}
.miller .working { box-shadow: inset 0 2px @theme_selected_bg_color; }
"""


def install_style():
    provider = Gtk.CssProvider()
    provider.load_from_data(STYLE)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def build_toolbar(window):
    bar = Gtk.Box(spacing=4)
    bar.get_style_context().add_class('topbar')

    def button(icon, hint, action):
        btn = Gtk.Button.new_from_icon_name(icon + '-symbolic', Gtk.IconSize.BUTTON)
        btn.set_tooltip_text(hint)
        btn.set_focus_on_click(False)
        btn.connect('clicked', action)
        bar.pack_start(btn, False, False, 0)

    button('go-previous', 'Parent folder (Backspace)', window._on_go_back)
    button('go-home', 'Home', window._on_go_home)
    root = window.home_root_button = Gtk.ToggleButton.new_with_label('~')
    root.set_active(window.hide_home_root)
    root.set_focus_on_click(False)
    root.set_tooltip_text('Use home as root (Ctrl+Alt+H or Ё / backtick)')
    root.connect('toggled', window._on_home_root_toggled)
    bar.pack_start(root, False, False, 0)
    button('document-new', 'New file (Ctrl+N)', window._on_new_file_button)
    button('folder-new', 'New folder (Ctrl+Shift+N)', window._on_new_folder_button)

    window.path_bar = Gtk.Box(spacing=1)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
    scroll.add(window.path_bar)
    bar.pack_start(scroll, True, True, 0)
    adjustment = scroll.get_hadjustment()
    adjustment.connect('changed', lambda adj: adj.set_value(adj.get_upper() - adj.get_page_size()))

    search = window.search_entry = Gtk.SearchEntry()
    search.set_placeholder_text('Search (Ctrl+F)')
    search.set_width_chars(17)
    search.connect('search-changed', window._on_search_changed)
    search.connect('stop-search', window._on_search_stopped)
    bar.pack_start(search, False, False, 0)
    combo = window.sort_combo = Gtk.ComboBoxText()
    combo.append(SORT_NAME, 'Name  ↑')
    combo.append(SORT_MODIFIED_NEWEST, 'Modified  ↓')
    combo.append(SORT_SIZE_LARGEST, 'Size  ↓')
    combo.set_active_id(window.sort_mode)
    combo.set_tooltip_text('Change sort order (Tab)')
    combo.connect('changed', window._on_sort_changed)
    bar.pack_start(combo, False, False, 0)
    button('user-trash', 'Open Trash (Ctrl+T)', window._on_open_trash)
    button('utilities-terminal', 'Open terminal here (F1)', window._on_open_terminal)
    button('folder-open', 'Open in Nemo', window._on_open_in_nemo)
    return bar


class StatusBar(Gtk.Box):
    """Summary of the working directory. Filesystem queries never block GTK."""

    def __init__(self):
        super().__init__(spacing=16)
        self.get_style_context().add_class('statusbar')
        self.items = Gtk.Label(xalign=0)
        self.items.set_ellipsize(Pango.EllipsizeMode.END)
        self.space = Gtk.Label()
        self.pack_start(self.items, True, True, 0)
        self.pack_end(self.space, False, False, 0)
        self._query = None
        self._path = None
        self.connect('destroy', self._cancel)

    def _cancel(self, *args):
        if self._query:
            self._query.cancel()
            self._query = None

    def update(self, column):
        self.items.set_text(column.summary())
        if column.path == self._path:
            return
        self._path = column.path
        self._cancel()
        self.space.set_text('')
        self._query = Gio.Cancellable()
        file = Gio.File.new_for_path(str(column.path))
        file.query_filesystem_info_async('filesystem::free', GLib.PRIORITY_LOW,
                                         self._query, self._free_space, self._query)

    def _free_space(self, file, result, query):
        try:
            info = file.query_filesystem_info_finish(result)
        except GLib.Error:
            return
        if self._query is query and info.has_attribute('filesystem::free'):
            size = info.get_attribute_uint64('filesystem::free')
            self.space.set_text(f'{GLib.format_size(size)} free')
