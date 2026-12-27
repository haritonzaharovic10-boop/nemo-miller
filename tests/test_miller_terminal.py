"""No windows, application activation, external commands or live user settings."""

import io
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gi.repository import Gio, GLib

import miller_terminal as terminal


def mock_attribute(test, target, name):
    patcher = patch.object(target, name)
    result = patcher.start()
    test.addCleanup(patcher.stop)
    return result


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock(_miller_terminal_registration=None)
        self.app.get_application_id.return_value = "org.nemo.miller-columns"
        self.bus = self.app.get_dbus_connection.return_value
        self.bus.register_object.return_value = 42
        self.window = self.app.get_active_window.return_value
        self.window.is_active.return_value = True
        self.window.has_toplevel_focus.return_value = True
        self.window.get_transient_for.return_value = None
        self.window.list_toplevels.return_value = [self.window]
        self.window.terminal_directory.return_value = Path("/one folder/тест")

    def query(self):
        path, info, callback, _, _ = self.bus.register_object.call_args.args
        invocation = Mock()
        callback(self.bus, ":1.14", path, info.name, info.methods[0].name, None, invocation)
        invocation.return_value.assert_called_once()
        reply, = invocation.return_value.call_args.args
        self.assertEqual(reply.get_type_string(), "(s)")
        return reply.unpack()[0]

    def test_registered_once_on_existing_connection_and_cleaned_up(self):
        self.assertTrue(terminal.install_service(self.app))
        self.assertTrue(terminal.install_service(self.app))
        self.bus.register_object.assert_called_once()
        path, info, *_ = self.bus.register_object.call_args.args
        self.assertEqual(path, terminal._OBJECT)
        self.assertEqual(info.name, terminal._INTERFACE)
        self.assertEqual([m.name for m in info.methods], [terminal._METHOD])
        self.app.connect.assert_called_once()
        signal, shutdown = self.app.connect.call_args.args
        self.assertEqual(signal, "shutdown")
        shutdown(self.app)
        self.bus.unregister_object.assert_called_once_with(42)
        self.assertIsNone(self.app._miller_terminal_registration)

    def test_unavailable_bus_or_failed_registration_does_not_break_startup(self):
        self.bus.register_object.side_effect = GLib.Error("unavailable")
        self.assertFalse(terminal.install_service(self.app))
        self.app.get_dbus_connection.return_value = None
        self.assertFalse(terminal.install_service(self.app))
        self.app.connect.assert_not_called()

    def test_focus_and_directory_are_rechecked_for_every_request(self):
        terminal.install_service(self.app)
        self.assertEqual(self.query(), "/one folder/тест")
        self.window.is_active.return_value = False
        self.assertEqual(self.query(), "")
        self.window.is_active.return_value = True
        self.window.has_toplevel_focus.return_value = False
        self.assertEqual(self.query(), "")
        self.window.terminal_directory.assert_called_once()
        self.window.has_toplevel_focus.return_value = True
        self.window.terminal_directory.return_value = Path("/new")
        self.assertEqual(self.query(), "/new")
        self.app.get_active_window.return_value = None
        self.assertEqual(self.query(), "")

    def test_transient_dialog_need_not_be_registered_with_the_app(self):
        terminal.install_service(self.app)
        dialog = Mock()
        dialog.get_transient_for.return_value = self.window
        dialog.is_active.return_value = True
        self.window.list_toplevels.return_value = [self.window, dialog]
        self.assertEqual(self.query(), "")
        self.app.get_active_window.return_value = dialog
        self.assertEqual(self.query(), "")
        self.window.terminal_directory.assert_not_called()
        dialog.terminal_directory.assert_not_called()

    def test_non_miller_window_and_unusable_paths_return_empty(self):
        terminal.install_service(self.app)
        self.window.terminal_directory.return_value = Path("relative")
        self.assertEqual(self.query(), "")
        self.window.terminal_directory.side_effect = FileNotFoundError()
        self.assertEqual(self.query(), "")
        del self.window.terminal_directory
        self.assertEqual(self.query(), "")


class LaunchTests(unittest.TestCase):
    def setUp(self):
        self.spawn = mock_attribute(self, terminal.subprocess, "Popen")
        self.connect = mock_attribute(self, Gio, "bus_get_sync")
        self.query = self.connect.return_value.call_sync
        self.configure = mock_attribute(self, terminal, "_set_enabled")

    def test_toolbar_uses_one_literal_argument_without_dbus(self):
        path = Path("/some folder/$(no); 'тест'")
        result = terminal.open_terminal(path)
        self.assertIs(result, self.spawn.return_value)
        self.spawn.assert_called_once_with([
            "/usr/bin/gnome-terminal", f"--working-directory={path}",
        ])
        self.connect.assert_not_called()

    def test_default_command_queries_once_without_activating_miller(self):
        self.query.return_value = GLib.Variant("(s)", (str(Path.cwd()),))
        self.assertEqual(terminal.main([]), 0)
        self.connect.assert_called_once_with(Gio.BusType.SESSION, None)
        self.query.assert_called_once()
        args = self.query.call_args.args
        self.assertEqual(args[:5], ("org.nemo.miller-columns", terminal._OBJECT,
                                   terminal._INTERFACE, terminal._METHOD, None))
        self.assertEqual(args[6], Gio.DBusCallFlags.NO_AUTO_START)
        self.assertTrue(0 < args[7] <= 500)
        self.spawn.assert_called_once_with([
            "/usr/bin/gnome-terminal", f"--working-directory={Path.cwd()}",
        ])
        self.configure.assert_not_called()

    def test_launch_falls_back_once_for_empty_invalid_or_stale_directory(self):
        for path in ("", "relative", __file__, __file__ + "/missing"):
            with self.subTest(path=path):
                self.query.return_value = GLib.Variant("(s)", (path,))
                self.assertEqual(terminal.main(["--launch"]), 0)
                self.spawn.assert_called_once_with(["/usr/bin/gnome-terminal"])
                self.spawn.reset_mock()
        self.configure.assert_not_called()

    def test_missing_service_timeout_and_missing_bus_fall_back_once(self):
        for call in (self.query, self.connect):
            with self.subTest(call=call):
                call.side_effect = GLib.Error("not available")
                self.assertEqual(terminal.main(["--launch"]), 0)
                self.spawn.assert_called_once_with(["/usr/bin/gnome-terminal"])
                self.spawn.reset_mock()

    def test_failed_spawn_reports_error_without_retry(self):
        self.query.return_value = GLib.Variant("(s)", ("/",))
        self.spawn.side_effect = FileNotFoundError("terminal missing")
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(terminal.main([]), 1)
            self.assertIn("terminal missing", stderr.getvalue())
        self.spawn.assert_called_once()

    def test_configuration_requires_explicit_exclusive_flags_and_never_launches(self):
        for option in ("--enable", "--disable"):
            self.assertEqual(terminal.main([option]), 0)
            self.configure.assert_called_once_with(option == "--enable")
            self.configure.reset_mock()
        with patch("sys.stderr", new_callable=io.StringIO):
            for options in (["--en"], ["--enable", "--launch"], ["--enable", "--disable"]):
                with self.assertRaises(SystemExit):
                    terminal.main(options)
        self.configure.assert_not_called()
        self.connect.assert_not_called()
        self.spawn.assert_not_called()


    def test_refused_enable_returns_error_without_launching(self):
        self.configure.side_effect = terminal.ShortcutError("F1 is in use")
        with patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(terminal.main(["--enable"]), 1)
            self.assertIn("F1 is in use", stderr.getvalue())
        self.connect.assert_not_called()
        self.spawn.assert_not_called()


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        source = Gio.SettingsSchemaSource.get_default()
        name = "org.cinnamon.desktop.keybindings"
        suffixes = ("", ".media-keys", ".custom-keybinding")
        if source is None or not all(source.lookup(name + s, True) for s in suffixes):
            self.skipTest("Cinnamon schemas unavailable")
        self.backend = Gio.memory_settings_backend_new()
        self.parent = Gio.Settings.new_full(source.lookup(name, True), self.backend, None)
        self.media = Gio.Settings.new_full(
            source.lookup(name + ".media-keys", True), self.backend, None
        )
        self.custom_schema = source.lookup(name + ".custom-keybinding", True)
        self.media.set_strv("terminal", ["F1"])
        mock_attribute(self, Gio.Settings, "sync")

    def record(self, number):
        path = f"/org/cinnamon/desktop/keybindings/custom-keybindings/custom{number}/"
        return Gio.Settings.new_full(self.custom_schema, self.backend, path)

    def configure(self, enabled):
        terminal._set_enabled(enabled, backend=self.backend)

    def assert_unused(self, number):
        for key in ("name", "command", "binding"):
            self.assertIsNone(self.record(number).get_user_value(key))

    def test_append_unused_record_and_preserve_every_other_shortcut(self):
        ids = ["custom0", "__dummy__", "custom4"]
        self.parent.set_strv("custom-list", ids)
        self.record(0).set_strv("binding", ["<Primary>F1"])
        self.record(1).set_string("command", "unlisted")
        self.record(2).set_strv("binding", [])  # Explicitly set, not free.
        script = "/opt/Miller's app/$x/miller_terminal.py"
        with patch.object(terminal, "__file__", script):
            self.configure(True)
            self.configure(True)
            self.assertEqual(self.parent.get_strv("custom-list"), [*ids, "custom3"])
            self.assertEqual(self.media.get_strv("terminal"), [])
            self.assertEqual(self.record(3).get_strv("binding"), ["F1"])
            ok, command = GLib.shell_parse_argv(self.record(3).get_string("command"))
            self.assertTrue(ok)
            self.assertEqual(command, ["/usr/bin/python3", script, "--launch"])
            self.configure(False)
            self.configure(False)
        self.assertEqual(self.parent.get_strv("custom-list"), ids)
        self.assertEqual(self.media.get_strv("terminal"), ["F1"])
        self.assertEqual(self.record(0).get_strv("binding"), ["<Primary>F1"])
        self.assertEqual(self.record(1).get_string("command"), "unlisted")
        self.assertIsNotNone(self.record(2).get_user_value("binding"))
        self.assert_unused(3)
        self.assert_unused(4)

    def test_refuse_to_replace_other_terminal_combinations(self):
        for keys in ([], ["F2"], ["F1", "F2"]):
            with self.subTest(keys=keys):
                self.media.set_strv("terminal", keys)
                with self.assertRaises(terminal.ShortcutError):
                    self.configure(True)
                self.configure(False)
                self.assertEqual(self.media.get_strv("terminal"), keys)
                self.assertIsNone(self.parent.get_user_value("custom-list"))
                self.assert_unused(0)

    def test_existing_custom_f1_is_not_taken_over(self):
        self.parent.set_strv("custom-list", ["custom0"])
        self.record(0).set_strv("binding", ["F1"])
        with self.assertRaises(terminal.ShortcutError):
            self.configure(True)
        self.assertEqual(self.media.get_strv("terminal"), ["F1"])
        self.assertEqual(self.parent.get_strv("custom-list"), ["custom0"])
        self.assert_unused(1)

    def test_disable_keeps_later_user_shortcuts_and_order(self):
        self.configure(True)
        self.parent.set_strv("custom-list", ["custom6", "custom0", "custom1"])
        self.record(6).set_string("command", "other-command")
        self.media.set_strv("terminal", ["<Super>t"])
        with self.assertRaises(terminal.ShortcutError):
            self.configure(True)
        self.configure(False)
        self.assertEqual(self.media.get_strv("terminal"), ["<Super>t"])
        self.assertEqual(self.parent.get_strv("custom-list"), ["custom6", "custom1"])
        self.assertEqual(self.record(6).get_string("command"), "other-command")
        self.assert_unused(0)

    def test_edited_or_duplicated_miller_record_is_never_deleted(self):
        self.configure(True)
        record = self.record(0)
        self.parent.set_strv("custom-list", ["custom0", "custom0"])
        with self.assertRaises(terminal.ShortcutError):
            self.configure(False)
        self.parent.set_strv("custom-list", ["custom0"])
        for key in ("name", "command", "binding"):
            original = record.get_value(key)
            changed = (GLib.Variant("as", ["F2"]) if key == "binding"
                       else GLib.Variant("s", "edited"))
            record.set_value(key, changed)
            for enabled in (False, True):
                with self.assertRaises(terminal.ShortcutError):
                    self.configure(enabled)
                self.assertEqual(record.get_value(key), changed)
                self.assertEqual(self.media.get_strv("terminal"), [])
                self.assertEqual(self.parent.get_strv("custom-list"), ["custom0"])
            record.set_value(key, original)

    def test_missing_schema_and_locked_key_fail_before_any_write(self):
        with patch.object(terminal, "_write") as write:
            with patch.object(Gio.SettingsSchemaSource, "get_default", return_value=None):
                with self.assertRaisesRegex(terminal.ShortcutError, "schema"):
                    self.configure(True)
            with patch.object(Gio.Settings, "is_writable", return_value=False):
                with self.assertRaisesRegex(terminal.ShortcutError, "locked"):
                    self.configure(True)
            write.assert_not_called()

    def test_rejected_record_field_or_silent_backend_failure_leaves_f1_intact(self):
        set_value = Gio.Settings.set_value

        def reject_command(settings, key, value):
            return key != "command" and set_value(settings, key, value)

        with patch.object(Gio.Settings, "set_value", reject_command):
            with self.assertRaisesRegex(terminal.ShortcutError, "set command"):
                self.configure(True)
        with patch.object(Gio.Settings, "apply", return_value=None):
            with self.assertRaisesRegex(terminal.ShortcutError, "verify"):
                self.configure(True)
        self.assertEqual(self.media.get_strv("terminal"), ["F1"])
        self.assertIsNone(self.parent.get_user_value("custom-list"))
        self.assert_unused(0)

    def test_do_not_publish_a_record_edited_before_list_update(self):
        write = terminal._write

        def replace_command(settings, values):
            write(settings, values)
            if values == {"terminal": []}:
                self.record(0).set_string("command", "changed")

        with patch.object(terminal, "_write", side_effect=replace_command):
            with self.assertRaisesRegex(terminal.ShortcutError, "changed during update"):
                self.configure(True)
        self.assertEqual(self.media.get_strv("terminal"), ["F1"])
        self.assertIsNone(self.parent.get_user_value("custom-list"))
        self.assertEqual(self.record(0).get_string("command"), "changed")

    def test_failed_write_at_each_stage_rolls_back_both_directions(self):
        write = terminal._write
        for enable in (True, False):
            self.configure(not enable)
            for stage in range(3):
                with self.subTest(enable=enable, stage=stage):
                    completed = []

                    def fail_after_write(settings, values):
                        write(settings, values)
                        completed.append(set(values))
                        if len(completed) == stage + 1:
                            raise terminal.ShortcutError("injected failure")

                    with patch.object(terminal, "_write", side_effect=fail_after_write):
                        with self.assertRaisesRegex(terminal.ShortcutError, "injected failure"):
                            self.configure(enable)
                    order = [{"name", "binding", "command"}, {"terminal"}, {"custom-list"}]
                    if not enable:
                        order.reverse()
                    self.assertEqual(completed[:stage + 1], order[:stage + 1])
                    if enable:
                        self.assertIsNone(self.parent.get_user_value("custom-list"))
                        self.assertEqual(self.media.get_strv("terminal"), ["F1"])
                        self.assert_unused(0)
                    else:
                        self.assertEqual(self.parent.get_strv("custom-list"), ["custom0"])
                        self.assertEqual(self.media.get_strv("terminal"), [])
                        self.assertEqual(self.record(0).get_strv("binding"), ["F1"])
                        self.configure(True)  # Still recognized as the original record.

    def test_intervening_edit_is_not_overwritten_on_failure(self):
        write = terminal._write

        def change_during_write(settings, values):
            write(settings, values)
            if "terminal" in values:
                self.media.set_strv("terminal", ["F6"])
                raise terminal.ShortcutError("other writer")

        with patch.object(terminal, "_write", side_effect=change_during_write):
            with self.assertRaisesRegex(terminal.ShortcutError, "check rollback"):
                self.configure(True)
        self.assertEqual(self.media.get_strv("terminal"), ["F6"])
        self.assertIsNone(self.parent.get_user_value("custom-list"))
        self.assert_unused(0)


if __name__ == "__main__":
    unittest.main()
