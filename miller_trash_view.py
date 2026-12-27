"""Modal GTK 3 view of a single, newest-first system Trash snapshot."""

import threading
from collections import Counter

import gi

gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

import miller_trash as trash


_ITEM, _NAME, _LOCATION, _SIZE, _DATE, _TIP = range(6)
_ENTER = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter)


def _display(value):
    # Keep undecodable filename bytes out of GTK, never out of the operation.
    return str(value).encode('utf-8', 'backslashreplace').decode('utf-8')


def _count(n):
    return '1 item' if n == 1 else f'{n} items'


def _change(restore, items, cancellable):
    operation = trash.restore_items if restore else trash.empty_trash
    result = operation(items, cancellable)
    verb = 'Restored' if restore else 'Permanently deleted'
    lines = [f'{verb} {_count(len(result.succeeded))}.']
    if result.failures:
        lines[0] += f' {len(result.failures)} failed.'
        for item, reason in result.failures[:8]:
            lines.append(f'{_display(item.original or item.name)}: {_display(reason)}')
        if len(result.failures) > 8:
            lines.append(f'…and {len(result.failures) - 8} more')
    parents = {item.original.parent for item in result.succeeded
               if restore and item.original is not None}
    return '\n'.join(lines), parents


class TrashDialog(Gtk.Dialog):
    """Call present() to load. Only successful restores notify the parent."""

    def __init__(self, parent, on_restored):
        super().__init__(title='Trash', transient_for=parent, modal=True,
                         destroy_with_parent=True)
        self.set_default_size(880, 440)
        self.get_style_context().add_class('miller')
        self._on_restored = on_restored
        self._closed = False
        self._cancellable = None
        self.confirmation = None
        self.items = ()
        self.marked = set()
        self.connect('destroy', self._on_destroy)
        self.connect('response', lambda *_: self.destroy())
        self.connect('key-press-event', self._on_key_press)

        box = self.get_content_area()
        bar = Gtk.Box(spacing=8)
        bar.get_style_context().add_class('topbar')
        self.spinner = Gtk.Spinner()
        self.status = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.mark_button = Gtk.Button(label='Mark All')
        self.mark_button.set_focus_on_click(False)
        self.mark_button.connect('clicked', self._mark_clicked)
        self.refresh_button = Gtk.Button(label='Refresh')
        self.refresh_button.set_tooltip_text('Refresh Trash (F5)')
        self.refresh_button.connect('clicked', self.refresh)
        bar.pack_start(self.spinner, False, False, 0)
        bar.pack_start(self.status, True, True, 4)
        bar.pack_start(self.mark_button, False, False, 0)
        bar.pack_start(self.refresh_button, False, False, 0)
        box.pack_start(bar, False, False, 0)

        self.stack = Gtk.Stack()
        self.placeholder = Gtk.Label(wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                     justify=Gtk.Justification.CENTER, max_width_chars=65)
        self.placeholder.get_style_context().add_class('dim-label')
        self.stack.add_named(self.placeholder, 'placeholder')
        scroll = Gtk.ScrolledWindow()
        self.tree = self._build_tree()
        scroll.add(self.tree)
        self.stack.add_named(scroll, 'list')
        box.pack_start(self.stack, True, True, 0)

        # Keep the action report independent of loading, empty and error states.
        self.message = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                 selectable=True, max_width_chars=80, margin=8)
        self.report = Gtk.ScrolledWindow(propagate_natural_height=True, max_content_height=96)
        self.report.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.report.add(self.message)
        box.pack_start(self.report, False, False, 0)

        actions = Gtk.Box(spacing=8, border_width=8)
        self.empty_button = Gtk.Button(label='Empty Trash…')
        self.empty_button.set_tooltip_text('Permanently delete every item in the list')
        self.empty_button.connect('clicked', self._confirm_empty)
        self.restore_button = Gtk.Button(label='Restore')
        self.restore_button.get_style_context().add_class('suggested-action')
        self.restore_button.set_tooltip_text('Restore marked items or, if none, the active item')
        self.restore_button.connect('clicked', self._restore)
        self.close_button = Gtk.Button(label='Close')
        self.close_button.connect('clicked', lambda *_: self.destroy())
        actions.pack_start(self.empty_button, False, False, 0)
        actions.pack_end(self.restore_button, False, False, 0)
        actions.pack_end(self.close_button, False, False, 0)
        box.pack_end(actions, False, False, 0)
        box.show_all()
        self.report.hide()
        self._sync()

    def _build_tree(self):
        self.model = Gtk.ListStore(object, str, str, str, str, str)
        tree = Gtk.TreeView(model=self.model, enable_search=False)
        tree.get_selection().set_mode(Gtk.SelectionMode.BROWSE)
        self.toggle = Gtk.CellRendererToggle()
        self.toggle.connect('toggled', self._on_toggled)
        check = Gtk.TreeViewColumn('', self.toggle)
        check.set_cell_data_func(self.toggle, self._draw_mark)
        check.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        check.set_fixed_width(36)
        tree.append_column(check)
        for title, index, width in [('Name', _NAME, 190), ('Original Location', _LOCATION, 280),
                                    ('Size', _SIZE, 96), ('Date Deleted', _DATE, 180)]:
            cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.MIDDLE,
                                        single_paragraph_mode=True, ypad=4)
            column = Gtk.TreeViewColumn(title, cell, text=index)
            column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            column.set_fixed_width(width)
            column.set_expand(index in (_NAME, _LOCATION))
            column.set_resizable(True)
            tree.append_column(column)
        tree.set_fixed_height_mode(True)
        tree.set_tooltip_column(_TIP)  # GtkTreeView expects markup here, not raw paths.
        return tree

    @property
    def busy(self):
        return self._cancellable is not None

    def _ready(self):
        return not self._closed and not self.busy and self.confirmation is None

    def present(self):
        if self._closed:
            return
        if self.confirmation is not None:
            self.confirmation.present()
            return
        super().present()
        self.refresh()

    def _on_destroy(self, *_):
        self._closed = True
        if self.busy:
            self._cancellable.cancel()

    def _sync(self):
        enabled = bool(self.items) and not self.busy
        self.tree.set_sensitive(enabled)
        self.mark_button.set_sensitive(enabled)
        self.restore_button.set_sensitive(enabled)
        self.empty_button.set_sensitive(enabled)
        self.refresh_button.set_sensitive(not self.busy)
        self.spinner.set_visible(self.busy)
        if self.busy:
            self.spinner.start()
            return
        self.spinner.stop()
        self.tree.queue_draw()
        n = len(self.marked)
        hint = f'{n} marked' if n else 'Space to mark  ·  Ctrl+A to mark all'
        self.status.set_text(f'{_count(len(self.items))}  ·  {hint}' if self.items else 'Trash')
        self.mark_button.set_label('Clear Marks' if n else 'Mark All')
        self.restore_button.set_label(f'Restore ({n})' if n else 'Restore')

    def _run(self, caption, operation, done, *args):
        token = self._cancellable = Gio.Cancellable()
        self.status.set_text(caption)
        self._sync()

        def work():
            try:
                value = operation(*args, token)
            except Exception as exc:
                GLib.idle_add(done, None, _display(exc) or type(exc).__name__)
            else:
                GLib.idle_add(done, value, None)

        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError as exc:
            done(None, _display(exc))

    def refresh(self, *_, message=''):
        if not self._ready():
            return
        self.message.set_text(message)
        self.report.set_visible(bool(message))
        self.placeholder.set_text('Loading Trash…')
        self.stack.set_visible_child_name('placeholder')
        self.items = ()
        self.marked.clear()
        self.tree.set_model(None)
        self.model.clear()
        self._run('Loading…', trash.list_trash, self._listed)

    def _listed(self, items, error):
        if self._closed:
            return False
        if error:
            self.placeholder.set_text(f'Could not load Trash. Press F5 to retry.\n{error}')
        elif not items:
            self.placeholder.set_text('Trash is empty.')
        else:
            # Yield between batches. Do not expose a partial snapshot to actions.
            start = len(self.model)
            if start == 0:
                self._counts = Counter(item.name for item in items)
                self._seen = Counter()
            for item in items[start:start + 256]:
                # Display numbers are local to this snapshot, not restore names.
                name = item.name
                if self._counts[name] > 1:
                    self._seen[name] += 1
                    name = f'{name}  ·  {self._seen[name]}/{self._counts[name]}'
                path = _display(item.original) if item.original is not None else 'Unknown'
                size = 'Folder' if item.is_dir else '—'
                if not item.is_dir and item.size is not None:
                    size = GLib.format_size(item.size)
                self.model.append((item, name, path, size, item.deleted or '—',
                                   GLib.markup_escape_text(path)))
            if len(self.model) < len(items):
                return True
            self.items = items
        self.tree.set_model(self.model)
        if self.items:
            self.tree.set_cursor(Gtk.TreePath.new_first())
            self.stack.set_visible_child_name('list')
        self._cancellable = None
        self._sync()
        (self.tree if self.items else self.refresh_button).grab_focus()
        return False

    def _draw_mark(self, column, cell, model, row, *_):
        cell.set_property('active', model.get_value(row, _ITEM) in self.marked)

    def _on_toggled(self, cell, path):
        if self._ready() and self.items:
            self._toggle_mark(self.model[path][_ITEM])

    def _toggle_mark(self, item):
        self.marked.symmetric_difference_update((item,))
        self._sync()

    def _mark_clicked(self, button):
        if self._ready():
            self.marked = set() if self.marked else set(self.items)
            self._sync()

    def _active(self):
        if not self.items:
            return None
        model, row = self.tree.get_selection().get_selected()
        return model.get_value(row, _ITEM) if row is not None else None

    def restore_targets(self):
        """Marked items in display order, falling back to the single active row."""
        if self.marked:
            return tuple(item for item in self.items if item in self.marked)
        item = self._active()
        return (item,) if item is not None else ()

    def _on_key_press(self, widget, event):
        key = event.keyval
        if self.confirmation is not None:
            return True
        if key == Gdk.KEY_Escape:
            self.destroy()
            return True
        if not self._ready():
            return True
        mods = event.state & Gtk.accelerator_get_default_mod_mask()
        if key == Gdk.KEY_F5 and not mods:
            self.refresh()
        elif (mods == Gdk.ModifierType.CONTROL_MASK and
              self.get_transient_for()._shortcut_keyval(key, event.hardware_keycode) == Gdk.KEY_a):
            self.marked = set(self.items)
            self._sync()
        elif key == Gdk.KEY_space and not mods and self.get_focus() is self.tree:
            item = self._active()
            if item is not None:
                self._toggle_mark(item)
        elif key in _ENTER and self.get_focus() is self.empty_button:
            return True
        else:
            return False
        return True

    def _restore(self, *_):
        if self._ready():
            items = self.restore_targets()
            if items:
                self._run('Restoring…', _change, self._changed, True, items)

    def _confirm_empty(self, *_):
        if not self._ready() or not self.items:
            return
        prompt = self.confirmation = Gtk.MessageDialog(
            transient_for=self, modal=True, destroy_with_parent=True,
            message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.NONE,
            text=f'Permanently delete {_count(len(self.items))} from Trash?')
        prompt.get_style_context().add_class('miller')
        prompt.format_secondary_text(
            'Every listed item and all folder contents will be deleted, '
            'regardless of marks.\n\nThis cannot be undone.')
        cancel = prompt.add_button('Cancel', Gtk.ResponseType.CANCEL)
        delete = prompt.add_button('Empty Trash', Gtk.ResponseType.ACCEPT)
        delete.set_receives_default(False)
        delete.get_style_context().add_class('destructive-action')
        prompt.set_default_response(Gtk.ResponseType.CANCEL)
        prompt.connect('key-press-event', self._confirmation_key)
        prompt.connect('response', self._empty_response, self.items)
        prompt.connect('destroy', self._confirmation_closed)
        prompt.show_all()
        cancel.grab_focus()

    def _confirmation_key(self, prompt, event):
        if event.keyval in _ENTER or event.keyval == Gdk.KEY_Escape:
            prompt.response(Gtk.ResponseType.CANCEL)
            return True
        return False

    def _confirmation_closed(self, prompt):
        if self.confirmation is prompt:
            self.confirmation = None

    def _empty_response(self, prompt, response, snapshot):
        if self.confirmation is not prompt:
            return
        prompt.destroy()
        if response == Gtk.ResponseType.ACCEPT and self._ready() and self.items is snapshot:
            self._run('Emptying Trash…', _change, self._changed, False, snapshot)

    def _changed(self, result, error):
        message, parents = (f'Trash operation failed: {error}', set()) if error else result
        self._cancellable = None
        self.refresh(message=message)
        # A cancelled batch may already have restored files. Only the parent
        # should receive that result if the dialog has been closed.
        if parents:
            self._on_restored(parents)
        return False
