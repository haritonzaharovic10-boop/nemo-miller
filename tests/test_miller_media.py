"""Headless widget tests: no display, GStreamer initialization or playback."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import miller_media as media


class MediaTests(unittest.TestCase):
    def test_only_local_regular_files_and_no_adaptive_streams(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test #1.mp4"
            path.touch()
            self.assertEqual(media._local_uri(path), path.as_uri())
            playlist = path.with_suffix(".M3U8")
            playlist.touch()
            for invalid in (path.parent, playlist, path.with_suffix(".missing")):
                with self.assertRaises(ValueError):
                    media._local_uri(invalid)
        caps = Mock()
        for name in ("application/x-hls", "application/dash+xml",
                     "application/sdp"):
            caps.get_structure.return_value.get_name.return_value = name
            self.assertFalse(media._allow_stream(None, None, caps))


class PreviewTests(unittest.TestCase):
    def setUp(self):
        # Exercise the actual callbacks but never construct even a Gtk.Box.
        for replacement in (
            patch.object(media.Gtk.Box, "__init__", return_value=None),
            patch.object(media.MediaPreview, "pack_start"),
            patch.object(media.MediaPreview, "connect"),
            patch.object(media.MediaPreview, "get_mapped", return_value=True),
            patch.object(media, "Gtk"), patch.object(media, "GLib"),
            patch.object(media, "Gio"),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        media.Gtk.Window = Mock
        self.gst, self.player, self.sink = Mock(), Mock(), Mock()

    def load(self, preview):
        preview._begin_load()
        self.gst.ElementFactory.make.side_effect = [self.player, self.sink]
        task = Mock()
        task.get_cancellable.return_value = preview._loading
        task.propagate_value.return_value = True, (self.gst, "file:///test")
        preview._ready(None, task)

    def test_video_debounces_starts_muted_and_stays_paused_after_remap(self):
        preview = media.MediaPreview(Path("test.mp4"))
        preview._mapped()
        media.GLib.timeout_add.assert_called_once_with(media._LOAD_DELAY_MS,
                                                       preview._begin_load)
        media.Gio.Task.new.assert_not_called()
        self.load(preview)
        self.player.set_property.assert_any_call("video-sink", self.sink)
        self.player.set_property.assert_any_call("mute", True)
        preview._screen.add_overlay.assert_called_once_with(preview._video)
        self.player.set_state.assert_called_once_with(self.gst.State.PLAYING)
        preview._toggle_mute()
        self.player.set_property.assert_called_with("mute", False)
        preview._pause()
        preview._mapped()
        self.player.set_state.assert_called_with(self.gst.State.PAUSED)
        preview._destroy()
        self.player.set_state.assert_called_with(self.gst.State.NULL)
        self.player.get_bus.return_value.remove_signal_watch.assert_called_once()

    def test_audio_waits_for_play_and_can_restart_after_end_or_error(self):
        preview = media.MediaPreview(Path("test.mp3"), audio=True)
        preview._mapped()
        media.GLib.timeout_add.assert_not_called()
        for kind in (self.gst.MessageType.EOS, self.gst.MessageType.ERROR):
            preview._toggle()
            self.load(preview)
            self.gst.ElementFactory.make.assert_called_with("fakesink", None)
            self.player.set_property.assert_any_call("mute", False)
            self.player.set_state.assert_called_with(self.gst.State.PLAYING)
            message = Mock(type=kind)
            message.parse_error.return_value = (Mock(message="test"), None)
            preview._message(preview._bus, message)
            self.player.set_state.assert_called_with(self.gst.State.NULL)
            self.assertIsNone(preview._player)

    def test_destroy_invalidates_pending_load(self):
        preview = media.MediaPreview(Path("test.mp4"))
        preview._mapped()
        timer = preview._timer
        preview._pause()
        media.GLib.source_remove.assert_called_once_with(timer)
        preview._toggle()
        preview._begin_load()
        task = Mock()
        task.get_cancellable.return_value = preview._loading
        preview._destroy()
        preview._ready(None, task)
        task.get_cancellable.return_value.cancel.assert_called_once()
        task.propagate_value.assert_not_called()

    def test_seek_coalesces_drag_events_and_uses_nanoseconds(self):
        preview = media.MediaPreview(Path("test.mp3"), audio=True)
        preview._toggle()
        self.load(preview)
        self.gst.SECOND, self.gst.CLOCK_TIME_NONE = 10**9, 2**64 - 1
        self.gst.SeekFlags.FLUSH, self.gst.SeekFlags.ACCURATE = 1, 2
        self.player.query_duration.return_value = True, 3661 * 10**9
        self.player.query_position.return_value = True, 65 * 10**9
        preview._refresh()
        preview._time.set_text.assert_called_with("1:05 / 1:01:01")
        media.GLib.timeout_add.reset_mock()
        preview._seek()
        preview._seek()
        media.GLib.timeout_add.assert_called_once()
        preview._scale.get_value.return_value = 10.5
        preview._apply_seek()
        self.player.seek_simple.assert_called_once_with(
            self.gst.Format.TIME, 3, 10_500_000_000
        )
        preview._pause()
        preview._seek()
        preview._pause()  # Stack hidden with a seek pending while paused.
        self.assertIsNone(preview._seek_timer)

    def test_missing_gtksink_never_starts_a_default_sink(self):
        preview = media.MediaPreview(Path("test.mp4"))
        self.sink = None
        preview._mapped()
        self.load(preview)
        self.player.set_state.assert_not_called()
        self.assertFalse(preview._playing)
