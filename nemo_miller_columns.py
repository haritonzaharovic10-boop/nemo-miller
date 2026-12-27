#!/usr/bin/env python3
"""Miller Columns standalone GTK application and navigation controller."""

import subprocess
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk

from miller_columns import SORT_NAME, next_sort_mode
from miller_files import (
    CLIPBOARD_COPY, CLIPBOARD_CUT, FileActions,
    GNOME_COPIED_FILES_INFO, GNOME_COPIED_FILES_NAME, URI_LIST_INFO, URI_LIST_NAME,
    resolve_startup_target,
)
from miller_layout import MillerColumnsContainer
from miller_preview import PreviewPanel
from miller_search import SearchEngine, SearchResult, SearchResultsView
from miller_sizes import load_size_hints
from miller_terminal import install_service, open_terminal
from miller_trash_view import TrashDialog
from miller_theme import install_style, StatusBar, build_toolbar

DESKTOP_ID = "miller-columns"
HOME_ROOT_KEYVALS = frozenset(
    Gdk.keyval_from_name(name)
    for name in (
            "grave", "asciitilde", "dead_grave", "dead_tilde",
            "Cyrillic_io")
    if Gdk.keyval_from_name(name)
)


class MillerColumnsWindow(Gtk.ApplicationWindow, FileActions):
    """Main window with Miller Columns view"""

    def __init__(self, app, start_path=None):
        super().__init__(application=app, title="Nemo Miller Columns")

        self.set_default_size(1200, 700)
        self.current_path, self.startup_selection_path = resolve_startup_target(
            start_path
        )
        self.sort_mode = SORT_NAME
        self.show_hidden_files = False
        home_path = Path.home().resolve()
        self.hide_home_root = (
            self.current_path == home_path or
            home_path in self.current_path.parents
        )
        self._path_before_home_root = None

        # Search state
        self.search_mode = False
        self.search_engine = SearchEngine()
        self.search_timeout_id = None

        # Application-owned file clipboard with GNOME/Nemo interoperability.
        self.clipboard_mode = None
        self.clipboard_paths = ()
        self.clipboard_selection = Gdk.SELECTION_CLIPBOARD
        self.gnome_copied_files_target = Gdk.Atom.intern(
            GNOME_COPIED_FILES_NAME, False
        )
        self.uri_list_target = Gdk.Atom.intern(URI_LIST_NAME, False)
        self.clipboard_owner = Gtk.Invisible()
        self.clipboard_owner.connect(
            "selection-get", self._on_clipboard_selection_get
        )
        self.clipboard_owner.connect(
            "selection-clear-event", self._on_clipboard_selection_clear
        )
        Gtk.selection_add_target(
            self.clipboard_owner,
            self.clipboard_selection,
            self.gnome_copied_files_target,
            GNOME_COPIED_FILES_INFO,
        )
        Gtk.selection_add_target(
            self.clipboard_owner,
            self.clipboard_selection,
            self.uri_list_target,
            URI_LIST_INFO,
        )

        # GTK may undo focus changes made during key-press CAPTURE. Hold one
        # replaceable target until key release, with one idle fallback for
        # keyboard/driver paths where that release is not delivered here.
        self.pending_focus_column = None
        self.pending_focus_keyval = None
        self.pending_focus_source_id = None
        self.pending_focus_select_first = False
        self.path_focus_source_id = None

        self.get_style_context().add_class('miller')
        self.connect('destroy', self._cancel_work)

        # Main layout
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(main_box)

        # Toolbar
        self.toolbar = build_toolbar(self)
        main_box.pack_start(self.toolbar, False, False, 0)

        # Main area
        self.main_paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        main_box.pack_start(self.main_paned, True, True, 0)

        # Stack for switching between columns and search results
        self.content_stack = Gtk.Stack()
        self.content_stack.set_hhomogeneous(False)

        # Columns container
        self.columns_container = MillerColumnsContainer(
            self._on_item_selected,
            self._on_item_activated,
            self._on_files_dropped,
            self._on_drag_finished,
            self.sort_mode,
            self.show_hidden_files,
        )
        self.content_stack.add_named(self.columns_container.viewport, 'columns')
        self.search_results_view = SearchResultsView(self._on_search_result_activated)
        self.content_stack.add_named(self.search_results_view, 'search')
        self.main_paned.pack1(self.content_stack, True, False)
        self.preview_panel = PreviewPanel()
        self.main_paned.pack2(self.preview_panel, False, False)
        self.status = StatusBar()
        main_box.pack_end(self.status, False, False, 0)

        # Navigate to initial path
        self._navigate_to(self.current_path)
        if self.startup_selection_path is not None:
            self.columns_container.columns[-1].select_path(
                self.startup_selection_path
            )

        self.connect("key-press-event", self._on_key_press)
        self.miller_key_controller = Gtk.EventControllerKey.new(self)
        self.miller_key_controller.set_propagation_phase(
            Gtk.PropagationPhase.CAPTURE
        )
        self.miller_key_controller.connect(
            "key-pressed", self._on_miller_navigation_key_pressed
        )
        self.miller_key_controller.connect(
            "key-released", self._on_miller_navigation_key_released
        )
        self.show_all()

    def _cancel_work(self, *_):
        self.search_engine.cancel()
        for source in (self.search_timeout_id, self.pending_focus_source_id, self.path_focus_source_id):
            if source is not None:
                GLib.source_remove(source)
        self.clipboard_owner.destroy()

    def _update_path_bar(self):
        """Updates the path bar"""
        for child in self.path_bar.get_children():
            self.path_bar.remove(child)

        if self.hide_home_root:
            home = Path.home().resolve()
            try:
                relative_parts = self.current_path.relative_to(home).parts
            except ValueError:
                relative_parts = ()
            entries = [(home, "~")]
            path = home
            for part in relative_parts:
                path = path / part
                entries.append((path, part))
        else:
            parts = self.current_path.parts
            entries = [
                (Path(*parts[:index + 1]), part or "/")
                for index, part in enumerate(parts)
            ]

        for index, (path, label) in enumerate(entries):
            if index > 0:
                sep = Gtk.Label(label="/")
                sep.set_opacity(0.5)
                self.path_bar.pack_start(sep, False, False, 0)

            btn = Gtk.Button(label=label)
            btn.get_style_context().add_class("path-button")
            btn.get_style_context().add_class("flat")
            btn.path = path
            btn.connect("clicked", self._on_path_button_clicked)
            self.path_bar.pack_start(btn, False, False, 0)

        self.path_bar.show_all()

    def _navigate_to(self, path):
        """Navigates to a specific path"""
        try:
            path = Path(path).resolve()
        except (OSError, RuntimeError):
            return False

        if not path.is_dir():
            return False

        if self.hide_home_root:
            home = Path.home().resolve()
            if path != home and home not in path.parents:
                path = home

        self.columns_container.clear()
        self.preview_panel.clear()

        if self.hide_home_root:
            current = Path.home().resolve()
            parts = path.relative_to(current).parts
        else:
            parts = path.parts
            current = Path(parts[0])

        self.columns_container.add_column(current)

        path_parts = parts if self.hide_home_root else parts[1:]
        for part in path_parts:
            next_path = current / part
            if next_path.is_dir():
                if self.columns_container.columns:
                    # This selection only renders the ancestry cursor. Its
                    # normal callback would add the child here, and the next
                    # line would then add the same semantic column again.
                    self.columns_container.columns[-1].select_path(
                        next_path, notify_navigation=False
                    )
                self.columns_container.add_column(next_path)
                current = next_path

        if self.columns_container.columns:
            self.columns_container.reserve_child_slot(
                self.columns_container.columns[-1]
            )

        self._path_before_home_root = None
        self.current_path = path
        self._update_path_bar()
        self._schedule_path_focus()
        return True

    def _schedule_path_focus(self):
        """Focus the deepest rebuilt column after GTK finishes layout."""
        if self.path_focus_source_id is not None:
            GLib.source_remove(self.path_focus_source_id)
        self.path_focus_source_id = GLib.idle_add(
            self._apply_path_focus,
            priority=GLib.PRIORITY_HIGH_IDLE,
        )

    def _apply_path_focus(self):
        self.path_focus_source_id = None
        if (self.search_mode or
                not self.columns_container.columns):
            return False
        column = self.columns_container.working_column
        column.grab_navigation_focus(select_first=False)
        self.columns_container.reserve_child_slot(column)
        self._synchronize_column_context(column)
        return False

    def _on_sort_changed(self, combo):
        sort_mode = combo.get_active_id()
        if sort_mode:
            focused_column = self._get_focused_column()
            active_before = (
                focused_column.get_active_item()
                if focused_column is not None else None
            )
            self.sort_mode = sort_mode
            self.columns_container.set_sort_mode(
                sort_mode,
                preserve_active_index_column=focused_column,
            )
            active_after = (
                focused_column.get_active_item()
                if focused_column in self.columns_container.columns else None
            )
            if (focused_column is not None and
                    (active_before.path if active_before else None) !=
                    (active_after.path if active_after else None) and
                    active_after is not None):
                self._on_item_selected(focused_column, active_after)
            if focused_column in self.columns_container.columns:
                focused_column.grab_navigation_focus()

    def _on_item_selected(self, column, item):
        # A file directly in home is a new choice even though the path bar
        # still says home. Only an untouched home view can toggle back.
        self._path_before_home_root = None
        self.columns_container.reserve_child_slot(column)
        self.columns_container.remove_columns_after(column)

        if item.is_dir:
            self.columns_container.add_column(item.path)
            self.current_path = item.path
        else:
            self.current_path = item.path.parent
            self.columns_container.show_file_preview(column, item.path)

        self._update_path_bar()
        self.preview_panel.update(item)

    def _on_item_activated(self, item):
        """Handles item activation (double-click)"""
        if item.is_dir:
            focused_column = self._get_focused_column()
            if focused_column is not None:
                self._enter_active_item(focused_column)
            return

        try:
            subprocess.Popen(['xdg-open', str(item.path)])
        except Exception as e:
            dialog = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text=f"Cannot open file: {e}"
            )
            dialog.run()
            dialog.destroy()

    def _on_go_back(self, button):
        """Goes to parent directory"""
        if self.hide_home_root and self.current_path == Path.home().resolve():
            return
        if self.current_path.parent != self.current_path:
            self._navigate_to(self.current_path.parent)

    def _on_go_home(self, button):
        """Goes to home directory"""
        self._navigate_to(Path.home())

    def _on_path_button_clicked(self, button):
        """Handles path button click"""
        self._navigate_to(button.path)

    def _on_home_root_toggled(self, button):
        """Switch between filesystem-root and home-root navigation."""
        enabled = button.get_active()
        if enabled == self.hide_home_root:
            return

        home = Path.home().resolve()
        current = self.current_path
        previous = self._path_before_home_root
        self.hide_home_root = enabled
        if enabled and current != home and home not in current.parents:
            if self._navigate_to(home):
                self._path_before_home_root = current
        elif not enabled and previous is not None and previous.is_dir():
            self._navigate_to(previous)
        else:
            self._navigate_to(current)

    def _toggle_hidden_files(self):
        """Toggle dotfile visibility in the focused Miller column chain."""
        focused_column = self._get_focused_column()
        if focused_column is None:
            return False

        self.show_hidden_files = not self.show_hidden_files
        active_changes = self.columns_container.set_show_hidden(
            self.show_hidden_files
        )
        changed_columns = [
            column for column, changed in active_changes.items() if changed
        ]

        if changed_columns:
            # The earliest changed cursor defines the Miller chain. Rebuild
            # its child side so hiding a selected dot-directory cannot leave
            # unrelated columns visible to its right.
            column = min(
                changed_columns,
                key=self.columns_container.columns.index,
            )
            active_item = column.get_active_item()
            if active_item is not None:
                self._on_item_selected(column, active_item)
            else:
                self.columns_container.remove_columns_after(column)
                self.columns_container.reserve_child_slot(column)
                self.current_path = column.path
                self._update_path_bar()
                self.preview_panel.clear()

        focus_column = (
            focused_column
            if focused_column in self.columns_container.columns
            else (changed_columns[0] if changed_columns else None)
        )
        if focus_column is not None:
            focus_column.grab_navigation_focus()
        return True

    def _on_open_trash(self, button=None):
        TrashDialog(self, self._on_trash_restored).present()

    def _on_trash_restored(self, parents):
        if self.get_application() is None:  # Parent closed during the batch.
            return
        # Restoring is additive. A visible child to the right of the cursor
        # does not mean the user navigated into it (including for F1).
        path = self.current_path
        self._refresh_after_mutation(parents)
        if self.current_path != path and any(
                column.path == path for column in self.columns_container.columns):
            self.current_path = path
            self._update_path_bar()

    def _on_open_in_nemo(self, button):
        """Opens current folder in Nemo"""
        try:
            subprocess.Popen(['nemo', str(self.current_path)])
        except Exception as e:
            print(f"Error opening Nemo: {e}")

    def terminal_directory(self):
        """Follow the breadcrumb, not a row highlighted by Left or Right."""
        return self.current_path

    def _on_open_terminal(self, button):
        try:
            open_terminal(self.terminal_directory())
        except OSError as error:
            self._show_error('Could not open terminal', str(error))

    def _toggle_quick_look(self, *_):
        columns = self.columns_container
        expanded = not columns.quick_look
        if expanded and (self.search_mode or columns.file_preview is None):
            return
        if expanded and (self.search_timeout_id or self.search_entry.get_text()):
            self._exit_search_mode()
        columns.set_quick_look(expanded)
        columns.file_preview.set_expanded(expanded)
        self.preview_panel.set_visible(not expanded)
        self.toolbar.set_visible(not expanded)
        self.status.set_visible(not expanded)
        if not expanded:
            columns.file_preview_source.grab_navigation_focus()

    def _step_preview(self, step):
        column = self.columns_container.file_preview_source
        if not column:
            return
        selected = column.listbox.get_selected_row()
        if selected is None:
            return
        index = selected.get_index() + step
        while index >= 0:
            row = column.listbox.get_row_at_index(index)
            if row is None:
                return
            if hasattr(row, 'item') and not row.item.is_dir:
                column.listbox.select_row(row)
                return
            index += step

    def _on_search_changed(self, search_entry):
        """Handles search text changes with debounce"""
        # Cancel any pending search timeout
        if self.search_timeout_id:
            GLib.source_remove(self.search_timeout_id)
            self.search_timeout_id = None

        query = search_entry.get_text().strip()

        if not query:
            # Clear search and return to columns view
            self._exit_search_mode()
            return

        # Debounce: wait 300ms before starting search
        self.search_timeout_id = GLib.timeout_add(300, self._start_search, query)

    def _on_search_stopped(self, search_entry):
        """Handles search stop (Escape in search entry)"""
        self._exit_search_mode()

    def _start_search(self, query):
        """Starts the actual search in a background thread"""
        self.search_timeout_id = None

        if self.columns_container.quick_look:
            return False
        self.search_engine.cancel()
        self.search_engine = SearchEngine()

        # Enter search mode
        self.search_mode = True
        self.content_stack.set_visible_child_name("search")
        self.search_results_view.start_search()

        # Start new search thread
        threading.Thread(
            target=self._search_thread_func,
            args=(self.search_engine, self.current_path, query),
            daemon=True
        ).start()

        return False  # Don't repeat timeout

    def _search_thread_func(self, engine, root_path, query):
        def deliver(result):
            if not engine.cancelled:
                if result is None:
                    self.search_results_view.stop_search()
                else:
                    self.search_results_view.add_result(result)
            return False

        try:
            for result in engine.search(root_path, query):
                if engine.cancelled:
                    return
                GLib.idle_add(deliver, result)
        finally:
            GLib.idle_add(deliver, None)

    def _exit_search_mode(self):
        """Exits search mode and returns to columns view"""
        # Cancel any running search
        self.search_engine.cancel()
        if self.search_timeout_id is not None:
            GLib.source_remove(self.search_timeout_id)
            self.search_timeout_id = None

        self.search_mode = False
        self.content_stack.set_visible_child_name("columns")
        self.search_entry.set_text("")
        self.search_results_view.clear()

    def _on_search_result_activated(self, result: SearchResult):
        """Handles activation of a search result"""
        # Navigate to the file's parent directory
        if result.is_dir:
            target_path = result.path
        else:
            target_path = result.path.parent

        # Exit search mode and navigate
        self._exit_search_mode()
        self._navigate_to(target_path)

        # If it's a file, open it
        if not result.is_dir:
            try:
                subprocess.Popen(['xdg-open', str(result.path)])
            except Exception as e:
                print(f"Error opening file: {e}")

    def _on_key_press(self, widget, event):
        """Handles keyboard shortcuts"""
        if self.columns_container.quick_look:
            return False
        focused_column = self._get_focused_column()
        shortcut_keyval = self._shortcut_keyval(
            event.keyval, event.hardware_keycode
        )

        # Ctrl+A: mark all items in the focused Miller column.
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            has_shift = bool(event.state & Gdk.ModifierType.SHIFT_MASK)
            has_alt = bool(event.state & Gdk.ModifierType.MOD1_MASK)
            has_super = bool(
                event.state & (
                    Gdk.ModifierType.MOD4_MASK |
                    Gdk.ModifierType.SUPER_MASK
                )
            )

            if (shortcut_keyval == Gdk.KEY_h and focused_column is not None and
                    not has_shift and not has_super):
                if has_alt:
                    self.home_root_button.set_active(
                        not self.home_root_button.get_active()
                    )
                    return True
                self._toggle_hidden_files()
                return True

            if (shortcut_keyval == Gdk.KEY_a and
                    not event.state & (
                        Gdk.ModifierType.SHIFT_MASK |
                        Gdk.ModifierType.MOD1_MASK |
                        Gdk.ModifierType.MOD4_MASK |
                        Gdk.ModifierType.SUPER_MASK
                    ) and focused_column is not None):
                focused_column.mark_all()
                return True

            # Ctrl+F: Focus search entry
            if shortcut_keyval == Gdk.KEY_f:
                self.search_entry.grab_focus()
                return True

        # Space toggles only the active item's operation mark.
        if (event.keyval == Gdk.KEY_space and
                not event.state & (
                    Gdk.ModifierType.SHIFT_MASK |
                    Gdk.ModifierType.CONTROL_MASK |
                    Gdk.ModifierType.MOD1_MASK |
                    Gdk.ModifierType.MOD4_MASK |
                    Gdk.ModifierType.SUPER_MASK
                ) and focused_column is not None):
            focused_column.toggle_active_mark()
            return True

        # Native Gtk.ListBox still moves the active row. This flag only makes
        # Shift+Up/Down extend operation marks when that selection callback runs.
        if (event.state & Gdk.ModifierType.SHIFT_MASK and
                not event.state & (
                    Gdk.ModifierType.CONTROL_MASK |
                    Gdk.ModifierType.MOD1_MASK |
                    Gdk.ModifierType.MOD4_MASK |
                    Gdk.ModifierType.SUPER_MASK
                ) and event.keyval in (Gdk.KEY_Up, Gdk.KEY_Down) and
                focused_column is not None):
            focused_column.prepare_keyboard_range_extension()
            return False

        # Escape: Exit search mode or close window
        if event.keyval == Gdk.KEY_Escape:
            if self.search_mode:
                self._exit_search_mode()
                return True
            elif self._clear_all_marks():
                return True
            else:
                self.close()
                return True

        # Backspace: Go back (only if not in search entry)
        if event.keyval == Gdk.KEY_BackSpace:
            # Don't intercept if focus is on search entry
            if not self.search_entry.has_focus():
                self._on_go_back(None)
                return True

        return False

    def _get_focused_column(self):
        """Returns the Miller column containing the current GTK focus."""
        focused_widget = self.get_focus()
        if isinstance(focused_widget, Gtk.Editable):
            return None
        for column in self.columns_container.columns:
            if column.contains_focus(focused_widget):
                return column
        return None

    def _on_miller_navigation_key_pressed(self, controller, keyval,
                                          keycode, state):
        """Captures file hotkeys and Miller keys in a focused column."""
        modifiers = state & Gtk.accelerator_get_default_mod_mask()
        if (modifiers == Gdk.ModifierType.CONTROL_MASK and
                self._shortcut_keyval(keyval, keycode) == Gdk.KEY_t):
            self._on_open_trash()
            return True
        if keyval == Gdk.KEY_F1 and not modifiers:
            self._on_open_terminal(None)
            return True
        if (keyval == Gdk.KEY_space and modifiers == Gdk.ModifierType.SHIFT_MASK
                and not self.search_entry.has_focus()):
            self._toggle_quick_look()
            return True
        if self.columns_container.quick_look:
            if keyval == Gdk.KEY_Escape:
                self._toggle_quick_look()
            elif keyval in (Gdk.KEY_Left, Gdk.KEY_Up, Gdk.KEY_KP_Left, Gdk.KEY_KP_Up):
                self._step_preview(-1)
            elif keyval in (Gdk.KEY_Right, Gdk.KEY_Down, Gdk.KEY_KP_Right, Gdk.KEY_KP_Down):
                self._step_preview(1)
            else:
                return keyval in (Gdk.KEY_BackSpace, Gdk.KEY_Tab, Gdk.KEY_Return)
            return True
        column = self.pending_focus_column or self._get_focused_column()
        if column is None:
            return False

        if not state & (
                Gdk.ModifierType.CONTROL_MASK |
                Gdk.ModifierType.MOD1_MASK |
                Gdk.ModifierType.MOD4_MASK |
                Gdk.ModifierType.SUPER_MASK):
            translated_keyval = self._shortcut_keyval(keyval, keycode)
            if (Gdk.keyval_to_lower(keyval) in HOME_ROOT_KEYVALS or
                    translated_keyval in HOME_ROOT_KEYVALS):
                self.home_root_button.set_active(
                    not self.home_root_button.get_active()
                )
                return True

        if state & (
                Gdk.ModifierType.MOD1_MASK |
                Gdk.ModifierType.MOD4_MASK |
                Gdk.ModifierType.SUPER_MASK):
            return False

        control = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        lower_keyval = self._shortcut_keyval(keyval, keycode)

        if control and not shift:
            if lower_keyval == Gdk.KEY_n:
                self._create_new_file(column)
                return True
            if lower_keyval == Gdk.KEY_c:
                self._stage_clipboard(CLIPBOARD_COPY, column)
                return True
            if lower_keyval == Gdk.KEY_x:
                self._stage_clipboard(CLIPBOARD_CUT, column)
                return True
            if lower_keyval == Gdk.KEY_v:
                self._paste_clipboard(column)
                return True

        if control and shift and lower_keyval == Gdk.KEY_n:
            self._create_new_folder(column)
            return True

        if control and shift and lower_keyval == Gdk.KEY_c:
            self._copy_active_path(column)
            return True

        if not control and not shift:
            if (keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up,
                           Gdk.KEY_Down, Gdk.KEY_KP_Down) and
                    column.get_active_item() is None):
                return column.select_boundary_item(
                    keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down)
                )
            if keyval == Gdk.KEY_Tab:
                self.sort_combo.set_active_id(next_sort_mode(self.sort_mode))
                return True
            if keyval == Gdk.KEY_F2:
                self._rename_operation_target(column)
                return True
            if keyval == Gdk.KEY_Delete:
                self._trash_operation_targets(column)
                return True
            if keyval == Gdk.KEY_Left:
                self._focus_previous_column(column, keyval)
                return True
            if keyval in (Gdk.KEY_Right, Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                self._enter_active_item(column, keyval)
                return True
        return False

    def _shortcut_keyval(self, keyval, hardware_keycode):
        """Resolve letter shortcuts from physical keys, independent of layout."""
        keymap = Gdk.Keymap.get_for_display(self.get_display())
        translated, base_keyval, _group, _level, _consumed = (
            keymap.translate_keyboard_state(
                hardware_keycode, Gdk.ModifierType(0), 0
            )
        )
        if translated:
            return Gdk.keyval_to_lower(base_keyval)
        return Gdk.keyval_to_lower(keyval)

    def _on_miller_navigation_key_released(self, controller, keyval,
                                           keycode, state):
        """Apply a captured column transition before the next key press."""
        if keyval != self.pending_focus_keyval:
            return
        self._apply_pending_column_focus()

    def _clear_all_marks(self):
        """Clears marks in every live column without changing navigation."""
        had_marks = False
        for column in self.columns_container.columns:
            had_marks = column.clear_marks() or had_marks
        return had_marks

    def _focus_previous_column(self, column, keyval):
        """Moves left and clears the old directory-row highlight."""
        try:
            index = self.columns_container.columns.index(column)
        except ValueError:
            return
        if index > 0:
            # Keep the source column as the parent's immediate child. Move
            # ACTIVE to that directory's row in the parent and clear the
            # cursor inside the column being left.
            self.columns_container.remove_columns_after(column)
            target = self.columns_container.columns[index - 1]
            column.clear_active_item()
            target.select_path(column.path, notify_navigation=False)
            self._request_column_focus(target, keyval, select_first=False)

    def _request_column_focus(self, column, keyval, select_first):
        """Replace the one focus target awaiting its matching key release."""
        if self.pending_focus_source_id is not None:
            GLib.source_remove(self.pending_focus_source_id)
        self.pending_focus_column = column
        self.pending_focus_keyval = keyval
        self.pending_focus_select_first = select_first
        self.pending_focus_source_id = GLib.idle_add(
            self._apply_pending_column_focus,
            True,
            priority=GLib.PRIORITY_HIGH,
        )

    def _apply_pending_column_focus(self, from_idle=False):
        """Apply and clear the sole pending focus transition."""
        source_id = self.pending_focus_source_id
        if source_id is not None and not from_idle:
            GLib.source_remove(source_id)
        column = self.pending_focus_column
        select_first = self.pending_focus_select_first
        self.pending_focus_column = None
        self.pending_focus_keyval = None
        self.pending_focus_source_id = None
        self.pending_focus_select_first = False
        if column in self.columns_container.columns:
            self.columns_container.reserve_child_slot(column)
            column.grab_navigation_focus(select_first=select_first)
            if select_first:
                self._restore_active_child_column(column)
            self._synchronize_column_context(column)
        return False

    def _restore_active_child_column(self, column):
        """Restore the lookahead for an unchanged ACTIVE directory."""
        item = column.get_active_item()
        if item is None or not item.is_dir:
            return
        try:
            index = self.columns_container.columns.index(column)
        except ValueError:
            return

        child_index = index + 1
        if child_index < len(self.columns_container.columns):
            child = self.columns_container.columns[child_index]
            if child.path == item.path:
                return
        self.columns_container.remove_columns_after(column)
        self.columns_container.add_column(item.path)

    def _synchronize_column_context(self, column):
        """Make the focused column immediately drive path and preview context."""
        if column not in self.columns_container.columns:
            return
        self.current_path = column.path
        self._update_path_bar()
        self.preview_panel.update(column.get_active_item(), reuse=True)

    def _enter_active_item(self, column, keyval=None):
        """Focuses a directory child or opens a file through existing behavior."""
        item = column.get_active_item()
        if item is None:
            # Left clears the parent cursor, but leaves its visible child
            # column in place. Right can still return to that child directly.
            try:
                index = self.columns_container.columns.index(column)
            except ValueError:
                return
            child_index = index + 1
            if child_index < len(self.columns_container.columns):
                child = self.columns_container.columns[child_index]
                if child.path.parent == column.path:
                    if keyval is None:
                        self.columns_container.reserve_child_slot(child)
                        child.grab_navigation_focus(select_first=True)
                        self._restore_active_child_column(child)
                        self._synchronize_column_context(child)
                    else:
                        self._request_column_focus(
                            child, keyval, select_first=True
                        )
            return
        if not item.is_dir:
            self._on_item_activated(item)
            return

        try:
            index = self.columns_container.columns.index(column)
        except ValueError:
            return
        child_index = index + 1
        if child_index < len(self.columns_container.columns):
            child = self.columns_container.columns[child_index]
            if child.path == item.path:
                if keyval is None:
                    self.columns_container.reserve_child_slot(child)
                    child.grab_navigation_focus(select_first=True)
                    self._restore_active_child_column(child)
                    self._synchronize_column_context(child)
                else:
                    self._request_column_focus(
                        child, keyval, select_first=True
                    )
                return


class MillerColumnsApp(Gtk.Application):
    """Main application"""

    def __init__(self, start_path=None):
        super().__init__(
            application_id="org.nemo.miller-columns",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        )
        self.start_path = start_path

    def do_startup(self):
        # Cinnamon groups X11 windows by WM_CLASS, not the Python script name.
        GLib.set_prgname(DESKTOP_ID)
        Gdk.set_program_class(DESKTOP_ID)
        Gtk.Application.do_startup(self)

        # Provide actual _NET_WM_ICON pixels even without a themed icon. The
        # full 256px SVG rendering alone can exceed an X11 property request.
        icon = Path(__file__).resolve().parent / "assets" / f"{DESKTOP_ID}.svg"
        try:
            Gtk.Window.set_default_icon_list([
                GdkPixbuf.Pixbuf.new_from_file_at_scale(str(icon), size, size, True)
                for size in (24, 48, 128)
            ])
        except GLib.Error:
            Gtk.Window.set_default_icon_name(DESKTOP_ID)
        load_size_hints()
        install_style()
        install_service(self)

    def do_activate(self):
        """Activates the application"""
        win = MillerColumnsWindow(self, self.start_path)
        win.maximize()
        win.present()

    def do_command_line(self, command_line):
        """Handles command line arguments"""
        args = command_line.get_arguments()

        if len(args) > 1:
            self.start_path = args[1]
        else:
            # Every launcher invocation without a path starts in the user's
            # home directory, rather than reusing an earlier invocation's
            # command-line path from this long-lived Gtk.Application.
            self.start_path = None

        self.activate()
        return 0


def main():
    """Entry point"""
    start_path = None

    if len(sys.argv) > 1:
        start_path = sys.argv[1]

    app = MillerColumnsApp(start_path)
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
