"""Explicit integration gate for a private Broadway display and temporary HOME."""

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from nemo_miller_columns import Gdk, GLib, Gtk, MillerColumnsApp, MillerColumnsWindow
from miller_columns import SORT_SIZE_LARGEST
from miller_sizes import DirectorySizeData
from miller_trash import TrashItem, TrashResult
from miller_trash_view import TrashDialog


def wait_for(test, timeout=1.5):
    end = GLib.get_monotonic_time() + int(timeout * 1_000_000)
    while not test() and GLib.get_monotonic_time() < end:
        loop = GLib.MainLoop()
        GLib.timeout_add(15, loop.quit)
        loop.run()
    if not test():
        raise AssertionError('Timed out waiting for GTK')


@unittest.skipUnless(os.environ.get('GDK_BACKEND') == 'broadway' and
                     os.environ.get('GSETTINGS_BACKEND') == 'memory',
                     'Run on an isolated Broadway display and private session bus')
class GtkIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = MillerColumnsApp()
        cls.app.register(None)
        if cls.app.get_is_remote():
            raise AssertionError('Use a private session bus')
        cls.failures = []
        cls.addClassCleanup(setattr, sys, 'excepthook', sys.excepthook)
        sys.excepthook = lambda kind, error, trace: cls.failures.append(error)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / 'a folder'
        self.folder.mkdir()
        self.files = [self.root / name for name in ('b.py', 'c.csv', 'd.txt')]
        for path, content in zip(self.files, ('print(42)', 'x,y\n1,2', 'test')):
            path.write_text(content)
        self.w = MillerColumnsWindow(self.app, str(self.root))
        self.addCleanup(self.w.destroy)
        self.w.present()
        self.view = self.w.columns_container
        self.col = self.view.working_column
        wait_for(lambda: self.w.is_active() and self.col.get_allocated_width() > 200)
        self.col.grab_navigation_focus()

    def tearDown(self):
        if self.failures:
            raise self.failures.pop(0)

    def key(self, keyval, shift=False):
        mods = Gdk.ModifierType.SHIFT_MASK if shift else Gdk.ModifierType(0)
        self.assertTrue(self.w._on_miller_navigation_key_pressed(None, keyval, 0, mods))

    def test_window_matches_desktop_id_and_has_panel_icons(self):
        self.assertEqual(GLib.get_prgname(), 'miller-columns')
        self.assertEqual(Gdk.get_program_class(), 'miller-columns')
        icons = Gtk.Window.get_default_icon_list()
        self.assertEqual([(i.get_width(), i.get_height()) for i in icons],
                         [(24, 24), (48, 48), (128, 128)])

    def test_quick_look_survives_pending_search_and_keeps_marks(self):
        self.col.select_path(self.files[0])
        self.col.toggle_active_mark()
        preview = self.view.file_preview
        wait_for(lambda: preview.preview_kind == 'text')
        self.w.search_entry.set_text('pending')
        self.w._on_search_changed(self.w.search_entry)
        self.key(Gdk.KEY_space, shift=True)
        self.assertIsNone(self.w.search_timeout_id)
        self.w._start_search('late')
        self.assertFalse(self.w.search_mode)
        wait_for(lambda: preview.get_allocated_width() == self.w.get_size().width)
        self.assertIs(self.view.file_preview, preview)
        self.key(Gdk.KEY_Right)
        wait_for(lambda: self.view.file_preview.preview_kind == 'text')
        self.assertEqual(self.view.file_preview.path, self.files[1])
        self.key(Gdk.KEY_Escape)
        self.assertFalse(self.view.quick_look)
        self.assertIs(self.w._get_focused_column(), self.col)
        self.assertEqual(self.col.marked_paths, {self.files[0]})

    @contextmanager
    def pending_size_sort(self):
        release = threading.Event()
        entered = threading.Event()

        def scan(*args):
            entered.set()
            release.wait(2)
            return DirectorySizeData(10000, 1, 0, 0)

        self.col.select_path(self.folder)
        self.key(Gdk.KEY_Tab)  # Modified, still on the first row.
        with patch('miller_columns.calculate_directory_size', side_effect=scan):
            self.key(Gdk.KEY_Tab)
            self.assertEqual(self.w.sort_mode, SORT_SIZE_LARGEST)
            try:
                wait_for(entered.is_set)
                yield
            finally:
                release.set()
                wait_for(lambda: self.col._size_sort_cancel_event is None)

    def test_finishing_size_sort_keeps_the_visible_file_without_more_input(self):
        with self.pending_size_sort():
            row = self.col.listbox.get_selected_row()
            preview = self.view.file_preview
            self.assertEqual(preview.path, self.files[0])
            self.assertEqual(row.get_index(), 0)
        self.assertEqual(row.get_index(), 1)  # The measured folder moved ahead.
        self.assertIs(self.col.listbox.get_selected_row(), row)
        self.assertIs(self.w.get_focus(), row)
        self.assertIs(self.view.file_preview, preview)
        self.assertEqual(self.col.get_operation_paths(), (self.files[0],))

    def test_sorted_file_stays_visible_when_it_moves_more_than_a_page(self):
        for number in range(40):
            (self.root / f'folder-{number}').mkdir()
        self.col.refresh()
        adjustment = self.col.listbox.get_adjustment()
        wait_for(lambda: adjustment.get_upper() > adjustment.get_page_size())

        def visible():
            bounds = row.get_allocation()
            top = bounds.y - adjustment.get_value()
            return 0 <= top and top + bounds.height <= adjustment.get_page_size()

        with self.pending_size_sort():
            row = self.col.listbox.get_selected_row()
            wait_for(lambda: row.get_allocation().y < adjustment.get_page_size() and visible())
        wait_for(lambda: row.get_allocation().y > adjustment.get_page_size() and visible())
        self.assertIs(self.col.listbox.get_selected_row(), row)

    def test_user_selection_wins_against_late_sort_result(self):
        with self.pending_size_sort():
            self.col.select_path(self.files[2])
            self.col.grab_navigation_focus()
        self.assertEqual(self.col.active_item_path, self.files[2])
        self.assertEqual(self.view.file_preview.path, self.files[2])

    def toggle_root(self):
        self.key(Gdk.KEY_Cyrillic_io)
        wait_for(lambda: self.w.path_focus_source_id is None)

    def enter_home_from_outside(self):
        # Put the test home below the current directory, both in the fixture.
        home = patch.object(Path, 'home', return_value=self.folder)
        home.start()
        self.addCleanup(home.stop)
        self.toggle_root()  # Show the filesystem root at self.root.
        self.toggle_root()  # Temporarily switch from self.root to self.folder.
        self.assertEqual(self.view.working_column.path, self.folder)

    def test_immediate_root_toggle_restores_outside_directory(self):
        (self.folder / 'note.txt').touch()
        self.enter_home_from_outside()
        self.toggle_root()
        self.assertEqual(self.view.working_column.path, self.root)

    def test_home_selection_supersedes_outside_directory(self):
        nested = self.folder / 'nested'
        nested.mkdir()
        self.enter_home_from_outside()
        self.assertTrue(self.view.working_column.select_path(nested))
        self.toggle_root()
        self.assertEqual(self.view.working_column.path, nested)

    def test_selecting_a_file_directly_in_home_cancels_return(self):
        file = self.folder / 'note.txt'
        file.touch()
        self.enter_home_from_outside()
        self.assertTrue(self.view.working_column.select_path(file))
        self.toggle_root()
        self.assertEqual(self.view.working_column.path, self.folder)

    def test_explicit_navigation_in_home_cancels_return(self):
        nested = self.folder / 'nested'
        nested.mkdir()
        self.enter_home_from_outside()
        self.assertTrue(self.w._navigate_to(nested))
        wait_for(lambda: self.w.path_focus_source_id is None)
        self.toggle_root()
        self.assertEqual(self.view.working_column.path, nested)

    def test_hiding_dot_folder_reassigns_working_column(self):
        hidden = self.root / '.hidden'
        hidden.mkdir()
        self.w._toggle_hidden_files()
        self.col.select_path(hidden)
        self.key(Gdk.KEY_Right)
        wait_for(lambda: self.view.working_column.path == hidden)
        self.w._toggle_hidden_files()
        wait_for(lambda: self.w._get_focused_column() is self.col)
        self.assertIs(self.view.working_column, self.col)
        self.assertEqual(self.w.terminal_directory(), self.folder)

    def test_neighbor_mutation_does_not_replace_current_preview(self):
        self.col.select_path(self.files[1])
        self.col.grab_navigation_focus()
        original = self.view.file_preview
        (self.root / 'neighbor').mkdir()
        self.w._refresh_after_mutation([self.root])
        self.assertIs(original, self.view.file_preview)

    def _open_trash(self):
        # Never pass live entries to a mutation, even when testing confirmation.
        items = tuple(TrashItem(f'trash:///report.{n}', 'report', self.root / 'report',
                                '2026-12-27 12:00:00', False, 7, f'id-{n}', ())
                      for n in range(3))

        def mock_operation(name, result):
            op = patch('miller_trash.' + name, return_value=result)
            self.addCleanup(op.stop)
            return op.start()

        self.trash_list = mock_operation('list_trash', items)
        self.restore = mock_operation('restore_items', TrashResult((), ()))
        self.empty = mock_operation('empty_trash', TrashResult((), ()))
        ctrl = Gdk.ModifierType.CONTROL_MASK
        self.assertTrue(self.w._on_miller_navigation_key_pressed(None, Gdk.KEY_t, Gdk.KEY_t, ctrl))
        dialog = next(w for w in Gtk.Window.list_toplevels()
                      if isinstance(w, TrashDialog) and w.get_transient_for() is self.w)
        self.addCleanup(dialog.destroy)
        wait_for(lambda: dialog.is_active() and not dialog.busy)
        self.assertEqual(dialog.items, items)
        return dialog

    def test_trash_marks_distinguish_identical_entries(self):
        d = self._open_trash()
        first, second, third = d.items
        self.assertEqual(d.restore_targets(), (first,))
        self.assertEqual(len({row[1] for row in d.model}), 3)
        d.toggle.emit('toggled', '1')
        self.assertEqual(d.restore_targets(), (second,))
        d.tree.set_cursor(Gtk.TreePath.new_from_string('2'))
        d._on_key_press(d, SimpleNamespace(keyval=Gdk.KEY_space, state=0))
        self.assertEqual(d.restore_targets(), (second, third))
        self.restore.return_value = TrashResult((second,), ((third, 'Already exists'),))
        self.trash_list.return_value = (first, third)
        d.restore_button.clicked()
        wait_for(lambda: not d.busy)
        self.assertEqual(self.restore.call_args.args[0], (second, third))
        self.assertEqual(d.items, (first, third))
        self.assertIn('Already exists', d.message.get_text())
        self.assertFalse(d.marked)

    def test_trash_requires_confirmation_and_only_empties_shown_snapshot(self):
        d = self._open_trash()
        snapshot = d.items
        d.toggle.emit('toggled', '1')
        d.empty_button.clicked()
        prompt = d.confirmation
        self.assertEqual(prompt.get_response_for_widget(prompt.get_default_widget()),
                         Gtk.ResponseType.CANCEL)
        d._confirmation_key(prompt, SimpleNamespace(keyval=Gdk.KEY_Return))
        self.assertIsNone(d.confirmation)
        self.empty.assert_not_called()
        d.empty_button.clicked()
        self.trash_list.return_value = ()
        d.confirmation.response(Gtk.ResponseType.ACCEPT)
        wait_for(lambda: not d.busy)
        self.assertEqual(self.empty.call_count, 1)
        self.assertIs(self.empty.call_args.args[0], snapshot)
        self.assertFalse(d.empty_button.get_sensitive())
        self.assertFalse(d.restore_button.get_sensitive())

    def test_trash_close_keeps_successes_of_cancelled_batch_visible(self):
        self.col.select_path(self.folder)
        self.key(Gdk.KEY_Right)
        wait_for(lambda: not self.w.pending_focus_column)
        self.key(Gdk.KEY_Left)
        wait_for(lambda: not self.w.pending_focus_column)
        self.assertEqual(self.w.terminal_directory(), self.root)
        d = self._open_trash()
        ready = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def partial(items, token):
            items[0].original.touch()  # Only this test's temporary directory.
            ready.set()
            release.wait(2)
            return TrashResult(items[:1], ())

        self.restore.side_effect = partial
        d.mark_button.clicked()
        d.restore_button.clicked()
        wait_for(ready.is_set)
        d.destroy()
        self.assertTrue(self.restore.call_args.args[1].is_cancelled())
        release.set()
        wait_for(lambda: self.root / 'report' in {item.path for item in self.col._items})
        self.assertEqual(self.w.terminal_directory(), self.root)

    def test_context_terminal_real_bus_without_opening_terminal(self):
        def query():
            child = subprocess.Popen([sys.executable, '-B', '-c',
                                      'from miller_terminal import _query_directory; '
                                      'print(_query_directory())'],
                                     stdout=subprocess.PIPE, text=True)
            wait_for(lambda: child.poll() is not None)
            return child.communicate()[0].strip()

        def check_directory(expected):
            self.assertEqual(self.w.path_bar.get_children()[-1].path, expected)
            self.assertEqual(query(), str(expected))
            with patch('nemo_miller_columns.open_terminal') as launch:
                self.w._on_open_terminal(None)
                launch.assert_called_once_with(expected)

        nested = self.folder / 'подпапка'
        nested.mkdir()
        self.col.select_path(self.folder)
        check_directory(self.folder)
        self.key(Gdk.KEY_Right)
        wait_for(lambda: self.w.pending_focus_column is None)
        self.assertEqual(self.view.working_column.get_operation_destination(), nested)
        check_directory(self.folder)  # Not the auto-selected first subfolder.
        self.key(Gdk.KEY_Left)
        wait_for(lambda: self.w.pending_focus_column is None)
        self.assertEqual(self.col.active_item_path, self.folder)
        check_directory(self.root)  # Not the folder we just left.
        self.col.select_path(self.files[0])
        check_directory(self.root)
        other = Gtk.Window()
        self.addCleanup(other.destroy)
        other.show_all()
        other.present()
        wait_for(lambda: not self.w.is_active())
        self.assertEqual(query(), 'None')


if __name__ == '__main__':
    unittest.main()
