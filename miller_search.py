"""Local name and content search and its results list."""

import mimetypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Generator

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Pango


@dataclass
class SearchResult:
    """Represents a search result"""
    path: Path
    name: str
    is_dir: bool
    match_type: str  # "name" or "content"


class SearchEngine:
    """Handles file searching with name and content matching"""

    MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB limit for content search

    def __init__(self):
        self.cancelled = False

    def cancel(self):
        """Cancels the current search"""
        self.cancelled = True

    def search(self, root_path: Path, query: str) -> Generator[SearchResult, None, None]:
        """
        Searches for files matching the query.
        Yields SearchResult objects as they are found.
        """
        query_lower = query.lower()

        for dirpath, dirnames, filenames in os.walk(root_path):
            if self.cancelled:
                return

            # Skip hidden directories
            dirnames[:] = [d for d in dirnames if not d.startswith('.')]

            current_dir = Path(dirpath)

            # Search in directory names
            for dirname in dirnames:
                if self.cancelled:
                    return
                if query_lower in dirname.lower():
                    yield SearchResult(
                        path=current_dir / dirname,
                        name=dirname,
                        is_dir=True,
                        match_type="name"
                    )

            # Search in file names and contents
            for filename in filenames:
                if self.cancelled:
                    return

                # Skip hidden files
                if filename.startswith('.'):
                    continue

                file_path = current_dir / filename

                # Check if name matches
                name_match = query_lower in filename.lower()
                if name_match:
                    yield SearchResult(
                        path=file_path,
                        name=filename,
                        is_dir=False,
                        match_type="name"
                    )
                    continue  # Don't search content if name already matches

                # Search in file content
                if self._search_in_content(file_path, query_lower):
                    yield SearchResult(
                        path=file_path,
                        name=filename,
                        is_dir=False,
                        match_type="content"
                    )

    def _search_in_content(self, file_path: Path, query: str) -> bool:
        """Searches for query in file content. Returns True if found."""
        try:
            # Check file size
            if file_path.stat().st_size > self.MAX_FILE_SIZE:
                return False

            # Check if it's a text file
            mime_type, _ = mimetypes.guess_type(str(file_path))
            if not mime_type:
                return False

            # Only search text-like files
            text_types = ('text/', 'application/json', 'application/xml',
                         'application/javascript', 'application/x-python',
                         'application/x-sh', 'application/x-perl')
            if not any(mime_type.startswith(t) for t in text_types):
                return False

            # Read and search
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                return query in content.lower()

        except (PermissionError, OSError, UnicodeDecodeError):
            return False


class SearchResultsView(Gtk.Box):
    """View for displaying search results"""

    def __init__(self, on_result_activated):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.on_result_activated = on_result_activated
        self.icon_theme = Gtk.IconTheme.get_default()

        # Header with result count and close button
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.set_margin_start(12)
        header.set_margin_end(12)
        header.set_margin_top(8)
        header.set_margin_bottom(8)

        self.status_label = Gtk.Label(label="Searching...")
        self.status_label.set_xalign(0)
        header.pack_start(self.status_label, True, True, 0)

        # Spinner for loading
        self.spinner = Gtk.Spinner()
        header.pack_start(self.spinner, False, False, 0)

        self.pack_start(header, False, False, 0)

        # Scrolled window for results
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        # ListBox for results
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-activated", self._on_row_activated)
        self.listbox.get_style_context().add_class("search-results")

        scroll.add(self.listbox)
        self.pack_start(scroll, True, True, 0)

        self.result_count = 0

    def clear(self):
        """Clears all results"""
        for child in self.listbox.get_children():
            self.listbox.remove(child)
        self.result_count = 0
        self.status_label.set_text("Searching...")

    def start_search(self):
        """Called when search starts"""
        self.clear()
        self.spinner.start()

    def stop_search(self):
        """Called when search completes"""
        self.spinner.stop()
        if self.result_count == 0:
            self.status_label.set_text("No results found")
        else:
            self.status_label.set_text(f"{self.result_count} results")

    def add_result(self, result: SearchResult):
        """Adds a search result to the list"""
        self.result_count += 1

        row = Gtk.ListBoxRow()
        row.result = result

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hbox.set_margin_start(12)
        hbox.set_margin_end(12)
        hbox.set_margin_top(6)
        hbox.set_margin_bottom(6)

        # Icon
        if result.is_dir:
            icon_name = "folder"
        else:
            mime_type, _ = mimetypes.guess_type(str(result.path))
            if mime_type:
                icon_name = mime_type.replace('/', '-')
                if not self.icon_theme.has_icon(icon_name):
                    icon_name = "text-x-generic"
            else:
                icon_name = "text-x-generic"

        try:
            icon = self.icon_theme.load_icon(icon_name, 24, Gtk.IconLookupFlags.FORCE_SIZE)
            image = Gtk.Image.new_from_pixbuf(icon)
        except Exception:
            image = Gtk.Image.new_from_icon_name("text-x-generic", Gtk.IconSize.LARGE_TOOLBAR)
        hbox.pack_start(image, False, False, 0)

        # Text container
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        # File name with match type indicator
        name_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_label = Gtk.Label(label=result.name)
        name_label.set_xalign(0)
        name_label.set_ellipsize(Pango.EllipsizeMode.END)
        name_box.pack_start(name_label, False, False, 0)

        # Match type badge
        if result.match_type == "content":
            badge = Gtk.Label(label="content")
            badge.get_style_context().add_class("dim-label")
            badge.set_markup("<small><i>in content</i></small>")
            name_box.pack_start(badge, False, False, 0)

        text_box.pack_start(name_box, False, False, 0)

        # Path
        path_label = Gtk.Label(label=str(result.path.parent))
        path_label.set_xalign(0)
        path_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        path_label.get_style_context().add_class("dim-label")
        text_box.pack_start(path_label, False, False, 0)

        hbox.pack_start(text_box, True, True, 0)

        # Arrow
        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic", Gtk.IconSize.MENU)
        arrow.set_opacity(0.5)
        hbox.pack_end(arrow, False, False, 0)

        row.add(hbox)
        self.listbox.add(row)
        row.show_all()

        # Update status
        self.status_label.set_text(f"{self.result_count} results...")

    def _on_row_activated(self, listbox, row):
        """Handles result activation"""
        if row and hasattr(row, 'result'):
            self.on_result_activated(row.result)
