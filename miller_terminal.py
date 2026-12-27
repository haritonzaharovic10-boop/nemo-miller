"""Miller's GTK terminal action and optional Cinnamon F1 command.

Call install_service(app) once, after Gtk.Application.do_startup. The CLI
queries that application without starting it. Only --enable and --disable
access Cinnamon settings; run both from the same deployed copy of this file.
"""

import argparse
import re
import shlex
import subprocess
import sys
from pathlib import Path

from gi.repository import Gio, GLib


_APP_ID = "org.nemo.miller-columns"
_OBJECT = "/org/nemo/miller_columns/Terminal"
_INTERFACE = "org.nemo.MillerColumns.Terminal"
_METHOD = "GetActiveDirectory"
_TIMEOUT_MS = 200


def _focused_directory(app):
    # get_active_window() alone returns the *last* focused application window.
    window = app.get_active_window()
    if (window is None or not window.is_active() or not window.has_toplevel_focus()
            or window.get_transient_for() is not None
            or not callable(getattr(window, "terminal_directory", None))):
        return ""

    # Gtk.Dialog(transient_for=...) need not be in app.get_windows(). Check
    # Gtk.Window.list_toplevels() without requiring GTK in the command process.
    for other in window.list_toplevels():
        if other != window and (other.is_active() or other.has_toplevel_focus()):
            return ""

    directory = window.terminal_directory()
    if not isinstance(directory, Path) or not directory.is_absolute():
        return ""
    return str(directory)


def install_service(app):
    """Export a read-only query on the application's own bus; return availability."""
    if getattr(app, "_miller_terminal_registration", None):
        return True
    if app.get_application_id() != _APP_ID:
        return False
    connection = app.get_dbus_connection()
    if connection is None:
        return False

    def on_call(connection, sender, path, interface, method, parameters, invocation):
        try:
            reply = GLib.Variant("(s)", (_focused_directory(app),))
        except (GLib.Error, OSError, RuntimeError, ValueError):
            # A disappearing folder or a non-UTF-8 filename must not strand F1.
            reply = GLib.Variant("(s)", ("",))
        invocation.return_value(reply)

    info = Gio.DBusNodeInfo.new_for_xml(f"""
        <node><interface name="{_INTERFACE}">
          <method name="{_METHOD}"><arg type="s" direction="out"/></method>
        </interface></node>""")
    try:
        registration = connection.register_object(
            _OBJECT, info.interfaces[0], on_call, None, None
        )
    except GLib.Error:
        return False
    if not registration:
        return False

    def unregister(app):
        connection.unregister_object(registration)
        app._miller_terminal_registration = None
        app.disconnect(handler)

    app._miller_terminal_registration = registration
    handler = app.connect("shutdown", unregister)
    return True


def _query_directory():
    """Only the standalone command waits for D-Bus, never the GTK thread."""
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            _APP_ID, _OBJECT, _INTERFACE, _METHOD, None,
            GLib.VariantType.new("(s)"), Gio.DBusCallFlags.NO_AUTO_START,
            _TIMEOUT_MS, None,
        )
        directory = Path(reply.unpack()[0])
        if directory.is_absolute() and directory.is_dir():
            return directory
    except (GLib.Error, OSError, ValueError):
        pass
    return None


def open_terminal(directory=None):
    """Spawn GNOME Terminal once. Return Popen; callers handle launch OSError."""
    command = ["/usr/bin/gnome-terminal"]
    if directory is not None:
        command.append(f"--working-directory={directory}")
    return subprocess.Popen(command)


_KEYBINDINGS = "org.cinnamon.desktop.keybindings"
_CUSTOM_PATH = "/org/cinnamon/desktop/keybindings/custom-keybindings/"
_NAME = "Miller Columns: contextual terminal (F1)"


class ShortcutError(Exception):
    """The requested Cinnamon change could not be made safely."""


def _schema(suffix, keys):
    name = _KEYBINDINGS + suffix
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup(name, True) if source else None
    # new_full() needs a fixed path for parent and media settings, but a
    # relocatable schema for custom records. Avoid fatal GLib diagnostics.
    relocatable = suffix == ".custom-keybinding"
    if not schema or (schema.get_path() is None) != relocatable:
        raise ShortcutError(f"Missing or incompatible Cinnamon schema: {name}")
    for key in keys:
        kind = "s" if key in ("name", "command") else "as"
        if (not schema.has_key(key)
                or schema.get_key(key).get_default_value().get_type_string() != kind):
            raise ShortcutError(f"Missing or incompatible Cinnamon key: {name} {key}")
    return schema


def _user_values(settings, keys):
    # None means unset, distinct from an explicitly stored [] or empty string.
    values = {}
    for key in keys:
        value = settings.get_user_value(key)
        values[key] = None if value is None else value.unpack()
    return values


def _write(settings, values):
    # Publish a custom record as a unit. Cinnamon reloads on custom-list, not
    # on edits to a record, so flush each stage before changing the next one.
    settings.delay()
    try:
        for key, value in values.items():
            if value is None:
                settings.reset(key)
                continue
            variant = GLib.Variant("s" if isinstance(value, str) else "as", value)
            if not settings.set_value(key, variant):
                raise ShortcutError(f"Could not set {key}")
        settings.apply()
    finally:
        settings.revert()
    Gio.Settings.sync()
    if _user_values(settings, values) != values:
        raise ShortcutError(f"Could not verify {', '.join(values)}")


def _apply(changes):
    """GSettings has no transaction across schemas. Guard writes and undo in reverse."""
    for settings, before, after in changes:
        for key in after:
            if not settings.is_writable(key):
                raise ShortcutError(f"Cinnamon setting is locked: {key}")

    def check_state(completed):
        # Do not publish a record someone edited while F1 was being released.
        for index, (settings, before, after) in enumerate(changes):
            expected = after if index < completed else before
            if _user_values(settings, expected) != expected:
                raise ShortcutError("Shortcuts changed during update")

    attempted = []
    check_state(0)
    try:
        for settings, before, after in changes:
            attempted.append((settings, before, after))
            _write(settings, after)
            check_state(len(attempted))
    except (Exception, KeyboardInterrupt) as error:
        failed = []
        for settings, before, after in reversed(attempted):
            try:
                current = _user_values(settings, before)
                if current == before:
                    continue
                if current != after:  # Never overwrite a later edit.
                    failed.extend(before)
                    continue
                _write(settings, before)
            except Exception:
                failed.extend(before)
        if failed:
            raise ShortcutError(f"{error}; check rollback of {', '.join(failed)}") from error
        raise


def _set_enabled(enabled, backend=None):
    """Change only Miller's exact record, its list membership and terminal F1."""
    expected = {
        "name": _NAME,
        "command": shlex.join(["/usr/bin/python3", str(Path(__file__).absolute()), "--launch"]),
        "binding": ["F1"],
    }
    parent = Gio.Settings.new_full(_schema("", ["custom-list"]), backend, None)
    media = Gio.Settings.new_full(_schema(".media-keys", ["terminal"]), backend, None)
    schema = _schema(".custom-keybinding", expected)

    def record(identifier):
        return Gio.Settings.new_full(schema, backend, f"{_CUSTOM_PATH}{identifier}/")

    listing = _user_values(parent, ["custom-list"])
    terminal = _user_values(media, ["terminal"])
    ids = parent.get_strv("custom-list")
    owner = None
    conflict = False
    for identifier in ids:
        if identifier == "__dummy__":
            continue
        if not identifier or "/" in identifier:
            raise ShortcutError("Invalid Cinnamon custom shortcut ID")
        settings = record(identifier)
        values = _user_values(settings, expected)
        if values["name"] == _NAME or values["command"] == expected["command"]:
            if (owner or not re.fullmatch(r"custom[0-9]+", identifier)
                    or values != expected):
                raise ShortcutError("Miller shortcut modified or ambiguous; check Cinnamon")
            owner = identifier
        elif any(key.strip().upper() == "F1" for key in settings.get_strv("binding")):
            conflict = True

    if not enabled and not owner:
        return
    if conflict and (enabled or terminal["terminal"] == []):
        raise ShortcutError("Another custom shortcut uses F1")
    if enabled and owner:
        if terminal["terminal"] != []:
            raise ShortcutError("Terminal shortcut changed since enabling Miller")
        return

    unused = dict.fromkeys(expected)
    if enabled:
        if media.get_strv("terminal") != ["F1"]:
            raise ShortcutError("Cinnamon terminal shortcut must be exactly ['F1']")
        listed = set(ids)
        for number in range(10000):
            identifier = f"custom{number}"
            if identifier in listed:
                continue
            settings = record(identifier)
            # An unlisted ID can still contain data from a previous shortcut.
            if (_user_values(settings, expected) == unused
                    and not any(settings.get_value(key).unpack() for key in expected)):
                break
        else:
            raise ShortcutError("No unused Cinnamon custom shortcut slot")
        _apply([
            (settings, unused, expected),
            (media, terminal, {"terminal": []}),
            (parent, listing, {"custom-list": [*ids, identifier]}),
        ])
    else:
        remaining = [identifier for identifier in ids if identifier != owner]
        if remaining == parent.get_default_value("custom-list").unpack():
            remaining = None
        changes = [(parent, listing, {"custom-list": remaining})]
        # Preserve a replacement terminal shortcut chosen after --enable.
        if terminal["terminal"] == []:
            changes.append((media, terminal, {"terminal": ["F1"]}))
        changes.append((record(owner), expected, unused))
        _apply(changes)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--launch", action="store_true", help="Open a terminal (default)")
    group.add_argument("--enable", action="store_true", help="Replace Cinnamon's terminal F1")
    group.add_argument("--disable", action="store_true", help="Remove Miller's F1 binding")
    args = parser.parse_args(argv)
    try:
        if args.enable or args.disable:
            _set_enabled(args.enable)
        else:
            open_terminal(_query_directory())
    except (ShortcutError, GLib.Error, OSError) as error:
        print(f"Miller terminal: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
