# Miller Columns

A keyboard-friendly GTK 3 file manager built around the Miller columns layout.
It runs as a standalone application and can optionally become the current
user's default directory handler on Linux desktops.

This project began as a fork of
[linux-nemo-miller-columns](https://github.com/davemin/linux-nemo-miller-columns).

*[Leggi in Italiano](README_IT.md)*

## Features

- Pure black GTK surfaces with a system selection accent. Wide working column,
  compact neighboring folders, adjustable dividers and a 236 px inspector.
- Native Up/Down navigation and explicit Left/Right column navigation.
- Tab cycles through alphabetical, newest-modified-first and largest-first sorting.
- Optional home-folder navigation root and hidden-file visibility toggle.
- Separate active item and marked-item states for multi-file operations.
- Space toggles marks; Shift extends a range; Ctrl+A marks a whole column.
- Copy, cut, paste, rename, empty-file, new-folder and Trash operations.
- GNOME/Nemo file clipboard interoperability.
- Multi-file drag and drop both into and out of the application.
- Text and image previews in the next column, with bounded file reads.
- Metadata inspector with cancellable background folder-size calculation.
- Recursive search, breadcrumbs and terminal/Nemo actions.
- Restore from the system Trash without overwriting existing files. Only
  **Empty Trash…** can permanently delete entries, after confirmation.

## Requirements

- Python 3.10 or newer.
- GTK 3 and PyGObject (`python3-gi` on Debian-family distributions).
- GTK/GdkPixbuf/Gio introspection data. The Trash view uses the system
  GIO `trash:///` backend (GVfs on Linux Mint).
- `xdg-utils` only when using `install.sh --default`.
- Nemo and `nemo-python` are optional and needed only for the legacy context
  menu extension.

Dependencies are deliberately not installed automatically. Use your Linux
distribution's package manager when one is missing.

### Optional native scanning and previews

Build the Rust folder scanner **before** running or installing. It uses only
Rust's standard library. If the library is missing, Python is the fallback.

```bash
cargo build --offline --release --manifest-path size_core/Cargo.toml
```

GTK, navigation and cache coordination remain in Python. At most two scans run
at once. The inspector shows `≈` for last-known results while it rechecks them.
The private cache (`$XDG_CACHE_HOME/miller-columns/sizes-v1.json`, normally
`~/.cache/miller-columns/`) holds up to 512 paths and aggregate counts. Only
complete walks populate it. To discard saved paths, close Miller and remove
that cache file. This is not a continuous filesystem watcher.

For video/audio use GStreamer 1.0 introspection, `playbin`, `gtksink` and
appropriate codecs. Video starts muted after a short delay, audio only on Play.
Use the slider, play/pause and mute buttons. Quick Look uses the same player.
PDF first-page rendering needs `pdftoppm`; syntax coloring needs GtkSourceView 4.
Text and CSV previews are bounded; CSV shows at most 24 columns.

## Run from source

```bash
python3 nemo_miller_columns.py
python3 nemo_miller_columns.py /path/to/directory
```

Running without a path opens the current user's home directory.
When the launch location is inside the home directory, `$HOME` is the initial
Miller root. Use the `~` toolbar toggle or `Ctrl+Alt+H` to show its parent path.

## User installation

Install the standalone application and menu launcher without changing the
default file manager:

```bash
./install.sh
```

To explicitly make Miller Columns the current user's default handler for
directories:

```bash
./install.sh --default
```

The installer:

- never uses `sudo`;
- never installs files into `/usr`;
- never installs or restarts the Nemo extension;
- records the previous directory handler before changing it;
- installs only below `${XDG_DATA_HOME:-~/.local/share}`.

Uninstall with:

```bash
./uninstall.sh
```

If `--default` recorded a previous directory handler, the uninstaller restores
it. Stock Nemo is never removed or modified.

## Optional contextual F1 on Cinnamon

If Cinnamon already assigns **only F1** to the terminal, opt in after installing.
Use the same installed copy to restore the previous shortcut. Neither source
launch nor installation automatically changes your shortcuts.

```bash
helper="${XDG_DATA_HOME:-$HOME/.local/share}/miller-columns/miller_terminal.py"
/usr/bin/python3 "$helper" --enable
# Undo:
/usr/bin/python3 "$helper" --disable
```

F1 queries the focused Miller window over session D-Bus without starting Miller.
Both F1 and the terminal button open the directory shown in the path bar.
After Left or Right, a folder highlighted automatically is not another navigation
step. Outside Miller the normal GNOME Terminal opens. The helper does not replace
other custom shortcuts or modify Nemo.

## System Trash

Open the toolbar Trash button or press `Ctrl+T`. Miller shares `trash:///`
with Nemo. Each entry has its own row, original path, file size and deletion
time. Numbers like `1/3` distinguish same-name entries in the current list;
they are not part of the filename or a version history. `F5` reloads the list
and clears marks. `Esc` closes the window.

- **Restore** acts on the current row unless there are marks (`Space`, checkboxes,
  or `Ctrl+A`). If several entries share one destination, the first successful
  restore wins. Other copies stay in Trash. A missing parent, an existing file
  or unverifiable metadata causes an error, not an overwrite or fallback copy.
- **Empty Trash…** permanently deletes **all listed entries and their contents**,
  regardless of marks. Cancel is the default. The confirmed list is not expanded
  to include later entries. The app rechecks each entry before acting; a batch
  is not atomic. Refresh after external changes. `Delete` in the columns still
  only moves items to Trash.

## Keyboard and mouse controls

| Input | Action |
|---|---|
| `Up` / `Down` | Move the active item within the focused column |
| `Left` | Move to the previous Miller column |
| `Right` / `Enter` | Enter an active directory, or open an active file |
| `Tab` | Cycle name, newest modification and largest size sorting |
| `Backspace` | Navigate to the filesystem parent |
| `Shift+Space` | Toggle Quick Look for a file; arrows browse files; Esc returns without clearing marks |
| `F1` | Open GNOME Terminal here (see Cinnamon setup above) |
| `Space` | Toggle the active item's marked state |
| `Shift+Up/Down` | Extend marked range |
| `Ctrl+A` | Mark every item in the focused column |
| `Ctrl+C` / `Ctrl+X` / `Ctrl+V` | Copy, cut and paste |
| `Ctrl+Shift+C` | Copy the active item's absolute path as text |
| `Ctrl+N` | Create an empty file in the active destination |
| `F2` | Rename one active/marked item |
| `Delete` | Move active/marked items to Trash |
| `Ctrl+T` | Open system Trash |
| `Ctrl+Shift+N` | Create a folder in the active destination |
| `Ctrl+F` | Focus search |
| `Ctrl+H` | Toggle hidden files |
| `Ctrl+Alt+H` or `Ё`/backtick key | Toggle `$HOME` as navigation root |
| `Esc` | Exit search, clear marks, then close |
| Click | Make an item active; a file becomes the sole mark |
| `Ctrl+Click` | Toggle a mark |
| `Shift+Click` | Mark a range |
| Double-click | Enter a directory or open a file |

The toolbar also has adjacent buttons for creating an empty file and a folder.

The active item drives preview and Miller navigation. Marked items are only
operation targets, so marking several directories never creates competing
child columns.

## File-operation behavior

- A marked set is used first; otherwise the active item is the implicit target.
- Paste/new-folder targets the active directory, or the focused column's
  directory when the active item is a file or absent.
- Directories copy recursively and symlinks are preserved where practical.
- Existing destinations are rejected rather than overwritten.
- Copying/moving a directory into itself or its descendants is rejected.
- `Delete` uses Gio Trash and never falls back to permanent deletion.
- Partial cut failures retain failed paths in the clipboard.

## Known limitations

- Undo/redo is not implemented yet.
- There is no general filesystem monitor; built-in operations refresh affected
  visible columns, but external changes may need navigation to become visible.
- Recursive copy/move and some preview work can still block the GTK main thread.
- Clipboard and drag/drop accept local `file://` paths only.
- Search cancellation and stale-result delivery need further hardening.
- Desktop environments that call a file manager through a private D-Bus API
  may bypass the standard `inode/directory` association.

## Development

Run the display-free test suite:

```bash
GSETTINGS_BACKEND=memory python3 -B -m unittest discover -s tests -v
cargo test --offline --manifest-path size_core/Cargo.toml
```

Validate syntax without writing bytecode into the repository:

```bash
PYTHONPYCACHEPREFIX=/tmp/miller-columns-pycache \
python3 -m py_compile nemo_miller_columns.py \
  miller_*.py nemo-miller-columns-extension.py tests/*.py
```

Filesystem tests use dedicated temporary directories under `/tmp`. Do not test
mutating operations on personal data.

For GTK tests, use a temporary home, private `dbus-run-session`, and a separate
`broadwayd` display with `GDK_BACKEND=broadway` and `GSETTINGS_BACKEND=memory`.
Run `PYTHONPATH=. python3 -B tests/gtk_integration.py` in that environment.

## Repository layout

```text
assets/                            Preview fallback artwork
nemo_miller_columns.py             Standalone GTK application
miller_*.py                        GTK views, local services and F1 helper
size_core/                         Optional Rust directory scanner
nemo-miller-columns-extension.py   Optional legacy Nemo context-menu source
tests/                              Standard-library tests
install.sh                          Safe per-user standalone installer
uninstall.sh                        Per-user uninstaller
```

The fallback preview artwork was generated specifically for this project and
is distributed under the repository's MIT license.

## License

[MIT](LICENSE). The original copyright notice is preserved.
