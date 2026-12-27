"""Embedded, selection-scoped media playback for a GTK 3 preview column."""

from functools import partial
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gio, GLib, GObject, Gtk, Pango


_LOAD_DELAY_MS = 220
_PLAYLISTS = frozenset({
    ".asx", ".f4m", ".ism", ".ismc", ".m3u", ".m3u8", ".mpd", ".pls", ".ram",
    ".sdp", ".smil", ".strm", ".wax", ".wpl", ".wvx", ".xspf",
})
# GstPlayFlags is private to the playback plugin, not in the Gst typelib.
_VIDEO, _AUDIO, _SOFT_VOLUME, _DEINTERLACE = 1, 2, 16, 512


def _local_uri(path):
    if path.suffix.lower() in _PLAYLISTS or not path.is_file():
        raise ValueError("Select a local media file, not a playlist")
    return path.absolute().as_uri()


def _prepare(path, task, *_args):
    """Keep file metadata and first-use plugin discovery off the GTK thread."""
    if task.return_error_if_cancelled():
        return
    try:
        uri = _local_uri(path)
        if task.return_error_if_cancelled():
            return
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init(None)
        result = Gst, uri
    except Exception as error:
        result = None, str(error)
    task.return_value(GObject.Value(GObject.TYPE_PYOBJECT, result))


def _allow_stream(_decoder, _pad, caps):
    # A renamed HLS/DASH/Smooth Streaming manifest is still not local media.
    # Do not let decodebin autoplug an adaptive demuxer that fetches segments.
    name = caps.get_structure(0).get_name()
    return name.startswith(("audio/", "video/", "image/")) or name in {
        "application/ogg", "application/x-id3", "application/x-apetag",
    }


def _element_setup(_player, element):
    factory = element.get_factory()
    if factory and factory.get_name() in ("uridecodebin", "decodebin"):
        element.connect("autoplug-continue", _allow_stream)


def _source_setup(_player, source, gst):
    # Do not follow a media redirect into a non-file source.
    factory = source.get_factory()
    if not factory or factory.get_name() != "filesrc":
        source.set_locked_state(True)
        source.message_full(
            gst.MessageType.ERROR, gst.ResourceError.quark(),
            gst.ResourceError.NOT_AUTHORIZED, "Only local files can be previewed",
            None, __file__, "_source_setup", 0,
        )


def _new_player(gst, uri, audio, muted):
    player = gst.ElementFactory.make("playbin", None)
    sink = gst.ElementFactory.make("fakesink" if audio else "gtksink", None)
    if player is None or sink is None:
        raise RuntimeError("Required GStreamer playback plugin unavailable")
    widget = None
    flags = _AUDIO | _SOFT_VOLUME
    if not audio:
        flags |= _VIDEO | _DEINTERLACE
        sink.set_property("force-aspect-ratio", True)
        widget = sink.get_property("widget")
        if widget is None:
            raise RuntimeError("Embedded video unavailable")
    # Never leave video sink selection to playbin, even for audio with artwork.
    player.set_property("video-sink", sink)
    player.set_property("flags", flags)
    player.set_property("mute", muted)
    player.connect("element-setup", _element_setup)
    player.connect("source-setup", _source_setup, gst)
    player.set_property("uri", uri)
    return player, widget


def _clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02}:{seconds:02}"
    return f"{minutes}:{seconds:02}"


def _label():
    label = Gtk.Label()
    label.set_ellipsize(Pango.EllipsizeMode.END)
    label.set_max_width_chars(1)
    label.get_style_context().add_class("dim-label")
    return label


def _icon(button, name, title):
    button.set_image(Gtk.Image.new_from_icon_name(name, Gtk.IconSize.MENU))
    button.set_tooltip_text(title)


class MediaPreview(Gtk.Box):
    """Autoplay muted video once; audio and all subsequent starts are explicit."""

    def __init__(self, path: Path, *, audio=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._path = Path(path)
        self._audio = audio
        self._autoplay = self._muted = not audio
        self._playing = self._destroyed = False
        self._timer = self._seek_timer = self._loading = None
        self._player = self._bus = self._video = None
        self._duration = 0

        # Overlay children do not contribute the video's native width to the
        # column's size request. The sink fits its picture to the allocation.
        self._screen = Gtk.Overlay()
        self._status = _label()
        self._screen.add(self._status)
        self.pack_start(self._screen, True, True, 0)
        self._scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0, 1, 0.1
        )
        self._scale.set_draw_value(False)
        self._scale.connect("change-value", self._seek)
        self.pack_start(self._scale, False, True, 0)

        controls = Gtk.Box(spacing=2)
        self._play_button = Gtk.Button()
        self._mute_button = Gtk.Button()
        self._time = _label()
        controls.pack_start(self._play_button, False, False, 0)
        controls.pack_start(self._time, True, True, 0)
        controls.pack_start(self._mute_button, False, False, 0)
        self.pack_start(controls, False, True, 0)
        for control in (self._scale, self._play_button, self._mute_button):
            control.set_can_focus(False)
            control.set_focus_on_click(False)
        self._play_button.connect("clicked", self._toggle)
        self._mute_button.connect("clicked", self._toggle_mute)
        self._update_mute_icon()
        self._reset("Audio" if audio else "Video")
        self.connect("map", self._mapped)
        self.connect("unmap", self._pause)
        self.connect("destroy", self._destroy)

    def _mapped(self, *_args):
        if self._autoplay:
            self._autoplay = False
            self._toggle()

    def _toggle(self, *_args):
        if self._playing:
            self._pause()
        elif not self._destroyed and self.get_mapped():
            self._playing = True
            _icon(self._play_button, "media-playback-pause-symbolic", "Pause")
            if self._player is None:
                self._status.set_text("Loading…")
                self._status.set_tooltip_text(None)
                self._timer = GLib.timeout_add(_LOAD_DELAY_MS, self._begin_load)
            else:
                self._start()

    def _begin_load(self):
        self._timer = None
        if not self._playing or self._destroyed:
            return False
        self._loading = Gio.Cancellable()
        task = Gio.Task.new(None, self._loading, self._ready)
        task.run_in_thread(partial(_prepare, self._path))
        return False

    def _ready(self, _source, task, *_args):
        if task.get_cancellable() is not self._loading or self._destroyed:
            return
        self._loading = None
        if not self.get_mapped():
            self._pause()
            return
        try:
            _, (self._gst, uri) = task.propagate_value()
            if self._gst is None:
                raise RuntimeError(uri)
            self._player, self._video = _new_player(
                self._gst, uri, self._audio, self._muted
            )
            if self._video is not None:
                # gtksink otherwise creates a toplevel during NULL -> READY.
                self._video.set_can_focus(False)
                self._screen.add_overlay(self._video)
                self._screen.set_overlay_pass_through(self._video, True)
                self._video.show()
                if not isinstance(self._video.get_toplevel(), Gtk.Window):
                    raise RuntimeError("No window for embedded video")
            bus = self._player.get_bus()
            self._bus_handler = bus.connect("message", self._message)
            bus.add_signal_watch()
            self._bus = bus
            self._mute_button.set_sensitive(True)
            self._start()
        except Exception as error:
            self._reset("Preview unavailable", str(error))

    def _start(self):
        self._status.set_text("Playing")
        if self._change_state(self._gst.State.PLAYING):
            self._timer = GLib.timeout_add(300, self._refresh)

    def _change_state(self, state):
        if self._player.set_state(state) == self._gst.StateChangeReturn.FAILURE:
            self._reset("Playback failed")
            return False
        return True

    def _cancel(self):
        for timer in (self._timer, self._seek_timer):
            if timer is not None:
                GLib.source_remove(timer)
        self._timer = self._seek_timer = None
        if self._loading is not None:
            loading, self._loading = self._loading, None
            loading.cancel()
        self._playing = False
        if not self._destroyed:
            _icon(self._play_button, "media-playback-start-symbolic", "Play")

    def _pause(self, *_args):
        if self._playing or self._seek_timer is not None:
            self._cancel()
            self._status.set_text("Paused")
            if self._player is not None:
                self._change_state(self._gst.State.PAUSED)

    def _destroy(self, *_args):
        self._destroyed = True
        self._reset("")

    def _reset(self, status, detail=None):
        self._cancel()
        if self._bus is not None:
            self._bus.disconnect(self._bus_handler)
            self._bus.remove_signal_watch()
            self._bus = None
        if self._player is not None:
            self._player.set_state(self._gst.State.NULL)
            self._player = None
        if self._video is not None:
            self._video.destroy()
            self._video = None
        if not self._destroyed:
            self._duration = 0
            self._scale.set_value(0)
            self._scale.set_sensitive(False)
            self._mute_button.set_sensitive(False)
            self._time.set_text("0:00 / –:––")
            self._time.set_tooltip_text(None)
            self._status.set_text(status)
            self._status.set_tooltip_text(detail or status)

    def _message(self, bus, message):
        if bus is not self._bus:
            return
        types = self._gst.MessageType
        if message.type == types.ERROR:
            error, _debug = message.parse_error()
            self._reset("Playback failed", error.message)
        elif message.type == types.EOS:
            self._reset("Finished")
        elif message.type == types.DURATION_CHANGED:
            self._duration = 0
            self._scale.set_sensitive(False)
        elif message.type == types.ASYNC_DONE:
            self._refresh()

    def _toggle_mute(self, *_args):
        if self._player is not None:
            self._muted = not self._muted
            self._player.set_property("mute", self._muted)
            self._update_mute_icon()

    def _update_mute_icon(self):
        if self._muted:
            _icon(self._mute_button, "audio-volume-muted-symbolic", "Unmute")
        else:
            _icon(self._mute_button, "audio-volume-high-symbolic", "Mute")

    def _refresh(self):
        if self._seek_timer is not None or not self.get_mapped():
            return True
        gst = self._gst
        if not self._duration:
            ok, duration = self._player.query_duration(gst.Format.TIME)
            if ok and 0 < duration < gst.CLOCK_TIME_NONE:
                self._duration = duration / gst.SECOND
                self._scale.set_range(0, self._duration)
                self._scale.set_sensitive(True)
        ok, position = self._player.query_position(gst.Format.TIME)
        if ok and 0 <= position < gst.CLOCK_TIME_NONE:
            seconds = position / gst.SECOND
            self._scale.set_value(seconds)
            total = _clock(self._duration) if self._duration else "–:––"
            text = f"{_clock(seconds)} / {total}"
            self._time.set_text(text)
            self._time.set_tooltip_text(text)
        return True

    def _seek(self, *_args):
        # Only user changes emit change-value. Coalesce drag events and let
        # GtkRange apply its bounds before reading the destination.
        if self._player is not None and self._duration and self._seek_timer is None:
            self._seek_timer = GLib.timeout_add(100, self._apply_seek)
        return False

    def _apply_seek(self):
        self._seek_timer = None
        gst = self._gst
        flags = gst.SeekFlags.FLUSH | gst.SeekFlags.ACCURATE
        target = int(self._scale.get_value() * gst.SECOND)
        if not self._player.seek_simple(gst.Format.TIME, flags, target):
            self._refresh()
        return False
