"""Trash metadata and mutation safety. Never contact the desktop Trash service."""

import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from gi.repository import Gio, GLib

import miller_trash as trash


class TrashTests(unittest.TestCase):
    def setUp(self):
        self.cancel = Gio.Cancellable()
        self.original = Path('/fixture/a.txt')
        self.info = Gio.FileInfo()
        self.info.set_display_name('a.txt')
        self.info.set_file_type(Gio.FileType.REGULAR)
        self.info.set_size(42)
        self.info.set_attribute_byte_string('trash::orig-path', str(self.original))
        self.info.set_attribute_string('trash::deletion-date', '2026-12-27T13:02:45')
        self.info.set_attribute_string('id::file', 'fixture:42')
        self.root = Mock()
        self.source = Mock()
        self.source.get_uri.return_value = 'trash:///a.txt'
        self.source.query_info.return_value = self.info
        self.source.get_parent.return_value = self.root
        self.root.equal.side_effect = lambda other: other is self.root
        self.item = trash._item(self.source, self.info)
        files = patch.object(trash.Gio, 'File')
        self.files = files.start()
        self.addCleanup(files.stop)
        self.files.new_for_uri.side_effect = lambda uri: self.root if uri == 'trash:///' else self.source

    def test_same_name_path_and_second_keep_separate_uris_and_repeatable_order(self):
        other = Mock()
        other.get_uri.return_value = 'trash:///a.2.txt'
        entries = self.root.enumerate_children.return_value
        entries.next_file.side_effect = [self.info, self.info, None] * 2
        entries.get_child.side_effect = [self.source, other, other, self.source]
        items = trash.list_trash(self.cancel)
        self.assertEqual(items, trash.list_trash(self.cancel))
        self.assertEqual(len(set(items)), 2)
        self.assertEqual({i.uri for i in items}, {'trash:///a.txt', 'trash:///a.2.txt'})
        for item in items:
            self.assertEqual((item.original, item.deleted, item.size),
                             (self.original, '2026-12-27 13:02:45', 42))

    def test_incomplete_listing_is_not_available_for_emptying(self):
        entries = self.root.enumerate_children.return_value
        entries.next_file.side_effect = [self.info, OSError('backend disconnected')]
        entries.get_child.return_value = self.source
        with self.assertRaises(OSError):
            trash.list_trash(self.cancel)
        entries.close.assert_called_once_with(None)

    def test_restore_uses_exact_path_and_no_overwrite_or_copy_delete_fallback(self):
        result = trash.restore_items((self.item,), self.cancel)
        self.assertEqual(result.succeeded, (self.item,))
        self.files.new_for_path.assert_called_once_with(str(self.original))
        flags = Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.NO_FALLBACK_FOR_MOVE
        self.source.move.assert_called_once_with(self.files.new_for_path.return_value,
                                                 flags, self.cancel, None)
        self.source.delete.assert_not_called()

    def test_restore_refuses_unavailable_or_relative_destination(self):
        for value in ('', 'relative', '/', '/fixture/../unsafe'):
            self.info.set_attribute_byte_string('trash::orig-path', value)
            item = trash._item(self.source, self.info)
            self.assertIsNone(item.original)
            self.assertEqual(len(trash.restore_items((item,), self.cancel).failures), 1)
        self.source.move.assert_not_called()

    def test_conflict_leaves_entry_in_trash(self):
        self.source.move.side_effect = GLib.Error.new_literal(
            Gio.io_error_quark(), 'exists', Gio.IOErrorEnum.EXISTS)
        result = trash.restore_items((self.item,), self.cancel)
        self.assertFalse(result.succeeded)
        self.assertIn('already exists', result.failures[0][1])
        self.source.delete.assert_not_called()

    def test_empty_rejects_replaced_or_unverifiable_entries(self):
        stale = (replace(self.item, file_id='old'), replace(self.item, file_id=None),
                 replace(self.item, version=('old', 0, 0)))
        result = trash.empty_trash(stale, self.cancel)
        self.assertEqual(len(result.failures), len(stale))
        self.source.delete.assert_not_called()

    def test_empty_rejects_non_top_level_entries(self):
        for uri in ('file:///fixture/a.txt', 'trash:///folder/a.txt', 'trash:///'):
            fake = Mock()
            fake.get_uri.return_value = uri
            fake.get_parent.return_value.equal.return_value = False
            self.files.new_for_uri.side_effect = [self.root, fake]
            item = replace(self.item, uri=uri)
            self.assertEqual(len(trash.empty_trash((item,), self.cancel).failures), 1)
            fake.delete.assert_not_called()

    def test_empty_uses_only_snapshot_and_respects_cancellation(self):
        self.source.delete.return_value = True
        result = trash.empty_trash((self.item,), self.cancel)
        self.assertEqual(result.succeeded, (self.item,))
        self.root.enumerate_children.assert_not_called()
        self.cancel.cancel()
        self.assertFalse(trash.empty_trash((self.item,), self.cancel).succeeded)
        self.source.delete.assert_called_once_with(self.cancel)
