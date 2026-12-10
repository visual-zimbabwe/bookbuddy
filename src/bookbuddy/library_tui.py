"""Split-screen Textual Library TUI for BookBuddy."""

from __future__ import annotations

import calendar
import subprocess
from collections import defaultdict
from datetime import date
from pathlib import Path

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    Markdown,
    OptionList,
    Static,
    Tree,
)
from textual.widgets.option_list import Option

from bookbuddy.config import BookBuddyConfig
from bookbuddy.store import (
    LibraryBook,
    list_library_books,
    list_recent_epubs,
    load_book_summary,
    load_library_state,
    save_library_state,
)


def parse_book_date(date_str: str) -> date:
    """Parse YYYY-MM-DD safely, falling back to today."""
    try:
        parts = [int(p) for p in date_str[:10].split("-")]
        if len(parts) == 3:
            return date(parts[0], parts[1], parts[2])
    except ValueError:
        pass
    return date.today()


def group_books_by_month(
    books: list[LibraryBook],
) -> dict[int, dict[int, list[LibraryBook]]]:
    """Group books into Year -> Month -> [LibraryBook] by started_date, preserving order."""
    grouped: dict[int, dict[int, list[LibraryBook]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for book in books:
        d = parse_book_date(book.started_date)
        grouped[d.year][d.month].append(book)
    return grouped


def filter_books(books: list[LibraryBook], query: str) -> list[LibraryBook]:
    """Filter books by case-insensitive substring tokens across title, author, slug, and dates."""
    q = query.strip().lower()
    if not q:
        return list(books)
    tokens = q.split()
    matched: list[LibraryBook] = []
    for b in books:
        haystack = " ".join(
            [
                b.book_title,
                b.author,
                b.slug,
                b.started_date,
                b.updated_date,
            ]
        ).lower()
        if all(tok in haystack for tok in tokens):
            matched.append(b)
    return matched


def render_book_preview_markdown(book: LibraryBook | None, summary_md: str = "") -> str:
    """Build the Markdown preview shown in the right-hand library pane."""
    if book is None:
        return (
            "### Your Library is Empty\n\n"
            "Press **`n`** to open an `.epub` from `~/Downloads` or `~/Books`, "
            "or run `bookbuddy /path/to/book.epub` from the terminal."
        )

    lines: list[str] = [
        f"# {book.book_title}",
        f"*{book.author}*",
        "",
        " | ".join(
            [
                f"**Started**: {book.started_date}",
                f"**Last Read**: {book.updated_date}",
                f"**Progress**: {book.progress_label}",
            ]
        ),
    ]

    if book.epub_exists:
        lines.append(f"**EPUB**: `{book.epub_path}`")
    else:
        lines.append(
            f"> **Warning:** EPUB file not found at `{book.epub_path}`. "
            "Press **`n`** to open a fresh copy."
        )

    lines.append("")
    lines.append("---")
    lines.append("")

    if summary_md.strip():
        lines.append(summary_md.strip())
    else:
        lines.append(
            "_No rolling summary yet. Press **Enter** or click the book to continue reading._"
        )

    return "\n".join(lines)


class BookListItem(ListItem):
    """A single book row in the flat recently-read list."""

    def __init__(self, book: LibraryBook) -> None:
        super().__init__()
        self.book = book
        if book.has_summary:
            self.add_class("has-summary")

    def compose(self) -> ComposeResult:
        badge = "📖 " if self.book.epub_exists else "⚠ "
        yield Static(
            f"{badge}[bold]{self.book.book_title}[/bold]\n"
            f"   [dim]{self.book.author} • {self.book.progress_label} • read {self.book.updated_date}[/dim]",
            classes="book-row",
        )


class FilterBooksModal(ModalScreen[str | None]):
    """Modal to filter library books by title, author, or date."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, current_filter: str) -> None:
        super().__init__()
        self.current_filter = current_filter

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box compact-modal"):
            yield Label(
                "Filter Books (Enter to apply, blank to clear, Esc to cancel)",
                classes="modal-title",
            )
            yield Input(
                value=self.current_filter,
                placeholder="Title, author, or year/month...",
                id="filter-input",
            )

    def on_mount(self) -> None:
        inp = self.query_one("#filter-input", Input)
        inp.focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted, "#filter-input")
    def _on_submit(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip())


class NewBookModal(ModalScreen[Path | None]):
    """Modal to pick a recent .epub from ~/Downloads or ~/Books, or type a path."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, search_dirs: list[Path] | None = None) -> None:
        super().__init__()
        self._recent = list_recent_epubs(search_dirs=search_dirs)

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box new-book-modal"):
            yield Label(
                "Open New Book (click a recent .epub or enter a path, Esc to cancel)",
                classes="modal-title",
            )
            yield Static("", id="new-book-error", classes="error-text")
            yield Label("EPUB Path:", classes="field-label")
            yield Input(placeholder="/path/to/book.epub", id="nb-path")
            if self._recent:
                yield Label(
                    f"Recent .epub files ({len(self._recent)}) — Enter or click to open:",
                    classes="field-label",
                )
                options = [
                    Option(f"{p.name}  ({p.parent})", id=str(p))
                    for p in self._recent
                ]
                yield OptionList(*options, id="nb-recent")
            else:
                yield Static(
                    "No .epub files found in ~/Downloads or ~/Books.",
                    classes="field-label",
                )
            with Horizontal(classes="modal-buttons"):
                yield Button("Open Path", variant="primary", id="nb-open")
                yield Button("Cancel (Esc)", id="nb-cancel")

    def on_mount(self) -> None:
        if self._recent:
            self.query_one("#nb-recent", OptionList).focus()
        else:
            self.query_one("#nb-path", Input).focus()

    def _validate_and_dismiss(self, raw_path: str) -> None:
        cleaned = raw_path.strip().strip('"').strip("'")
        err = self.query_one("#new-book-error", Static)
        if not cleaned:
            err.update("Enter an .epub path or select one from the list below.")
            return
        p = Path(cleaned).expanduser()
        if not p.exists() or not p.is_file():
            err.update(f"File not found: {p}")
            return
        if p.suffix.lower() != ".epub":
            err.update(f"BookBuddy supports .epub files only (got: {p.name})")
            return
        self.dismiss(p)

    @on(OptionList.OptionSelected, "#nb-recent")
    def _on_recent_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self._validate_and_dismiss(event.option.id)

    @on(Input.Submitted, "#nb-path")
    def _on_path_submitted(self, event: Input.Submitted) -> None:
        self._validate_and_dismiss(event.value)

    @on(Button.Pressed, "#nb-open")
    def _on_open_clicked(self) -> None:
        raw = self.query_one("#nb-path", Input).value
        self._validate_and_dismiss(raw)

    @on(Button.Pressed, "#nb-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class BookLibraryApp(App[Path | None]):
    """Split-screen BookBuddy Library browser. Exits with the selected EPUB Path or None."""

    CSS = """
    Screen {
        layout: vertical;
    }

    #main-split {
        height: 1fr;
    }

    #left-pane {
        width: 44%;
        border-right: solid $primary-darken-2;
        padding: 0 1;
    }

    #right-pane {
        width: 1fr;
        padding: 0 1;
    }

    .pane-header {
        height: 1;
        background: $surface-lighten-1;
        color: $text;
        padding: 0 1;
        text-style: bold;
    }

    #filter-banner {
        height: 1;
        background: $warning-darken-2;
        color: $text;
        padding: 0 1;
        display: none;
    }

    #filter-banner.visible {
        display: block;
    }

    #book-tree, #book-flat-list {
        height: 1fr;
        background: $background;
    }

    BookListItem {
        padding: 0 1;
        margin: 0 0 1 0;
        border-left: thick $surface-lighten-1;
        height: auto;
    }

    BookListItem.has-summary {
        border-left: thick $success-darken-1;
    }

    BookListItem.--highlight {
        background: $primary-darken-3;
        border-left: thick $accent;
    }

    #status-bar {
        height: 1;
        color: $text-muted;
        padding: 0 1;
    }

    #preview-scroll {
        height: 1fr;
        padding: 1 1;
    }

    .modal-box {
        width: 82%;
        height: 82%;
        background: $surface;
        border: thick $primary;
        padding: 1 2;
        margin: 2 4;
    }

    .compact-modal {
        height: 10;
    }

    .modal-title {
        text-style: bold;
        color: $accent;
        padding-bottom: 1;
    }

    .field-label {
        padding-top: 1;
        color: $text-muted;
    }

    .error-text {
        color: $error;
        height: auto;
    }

    #nb-recent {
        height: 1fr;
        min-height: 6;
        margin-top: 1;
    }

    .modal-buttons {
        height: auto;
        padding-top: 1;
    }
    """

    BINDINGS = [
        Binding("n", "new_book", "New Book"),
        Binding("v", "toggle_view", "Tree/Flat"),
        Binding("f", "open_filter", "Filter"),
        Binding("slash", "open_filter", "Filter", show=False),
        Binding("o", "open_notes", "VS Code"),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
        Binding("ctrl+d", "scroll_right_down", "Scroll Down", show=False),
        Binding("ctrl+u", "scroll_right_up", "Scroll Up", show=False),
        Binding("q", "quit_library", "Quit"),
    ]

    def __init__(
        self,
        config: BookBuddyConfig,
        *,
        search_dirs: list[Path] | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self.search_dirs = search_dirs
        self.notes_root = config.notes_dir

        lib_state = load_library_state(self.notes_root)
        self.view_mode: str = lib_state.view_mode
        self.selected_slug: str = lib_state.last_book_slug
        self.filter_query: str = ""

        self.all_books: list[LibraryBook] = list_library_books(self.notes_root)
        self.visible_books: list[LibraryBook] = list(self.all_books)
        self._books_by_slug: dict[str, LibraryBook] = {b.slug: b for b in self.all_books}

        if self.selected_slug not in self._books_by_slug and self.all_books:
            self.selected_slug = self.all_books[0].slug

    @property
    def current_book(self) -> LibraryBook | None:
        return self._books_by_slug.get(self.selected_slug)

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="main-split"):
            with Vertical(id="left-pane"):
                yield Static("", id="left-header", classes="pane-header")
                yield Static("", id="filter-banner")
                yield Tree("Library", id="book-tree")
                yield ListView(id="book-flat-list")
            with Vertical(id="right-pane"):
                yield Static("📖 Book Details & Summary", id="right-header", classes="pane-header")
                yield Static("", id="status-bar")
                with VerticalScroll(id="preview-scroll"):
                    yield Markdown("", id="preview-md")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "BookBuddy — Library"
        self._rebuild_left_pane()
        self._render_preview()

    def _update_headers(self) -> None:
        mode_label = "Tree • Started" if self.view_mode == "tree" else "Flat • Last Read"
        self.query_one("#left-header", Static).update(
            f"📚 Books ({len(self.visible_books)}) [{mode_label}]"
        )
        book = self.current_book
        if book:
            self.sub_title = f"{book.book_title} ({book.progress_label})"
        else:
            self.sub_title = f"{len(self.all_books)} books"

    def _set_status(self, text: str) -> None:
        self.query_one("#status-bar", Static).update(text)

    def _rebuild_left_pane(self) -> None:
        self.visible_books = filter_books(self.all_books, self.filter_query)
        banner = self.query_one("#filter-banner", Static)
        if self.filter_query:
            banner.update(f"Filter: '{self.filter_query}' (press 'f' to edit/clear)")
            banner.add_class("visible")
        else:
            banner.remove_class("visible")

        tree = self.query_one("#book-tree", Tree)
        lv = self.query_one("#book-flat-list", ListView)

        tree.display = self.view_mode == "tree"
        lv.display = self.view_mode == "flat"

        # Populate Tree: Year -> Month -> Book (grouped by started_at, newest first)
        tree.clear()
        tree.show_root = False
        grouped = group_books_by_month(self.visible_books)
        target_node = None
        for year in sorted(grouped.keys(), reverse=True):
            year_node = tree.root.add(f"{year}", expand=True)
            for month in sorted(grouped[year].keys(), reverse=True):
                month_name = calendar.month_name[month]
                month_books = grouped[year][month]
                month_node = year_node.add(
                    f"{year}-{month:02d} ({month_name}) [{len(month_books)}]",
                    expand=True,
                )
                for book in month_books:
                    badge = "📖 " if book.epub_exists else "⚠ "
                    leaf = month_node.add_leaf(
                        f"{badge}{book.list_label}",
                        data=book.slug,
                    )
                    if book.slug == self.selected_slug:
                        target_node = leaf

        # Populate Flat ListView: sorted by updated_at (last read) newest-first
        flat_books = sorted(
            self.visible_books,
            key=lambda b: (b.updated_at, b.started_at, b.slug),
            reverse=True,
        )
        lv.clear()
        selected_idx = 0
        for idx, book in enumerate(flat_books):
            lv.append(BookListItem(book))
            if book.slug == self.selected_slug:
                selected_idx = idx

        if self.view_mode == "flat":
            if flat_books:
                lv.index = selected_idx
            lv.focus()
        else:
            if target_node is not None:
                self.call_after_refresh(lambda: tree.move_cursor(target_node))
            tree.focus()

        self._update_headers()

    def _select_book_for_preview(self, slug: str) -> None:
        if slug not in self._books_by_slug:
            return
        self.selected_slug = slug
        save_library_state(self.notes_root, self.view_mode, self.selected_slug)
        self.query_one("#preview-scroll", VerticalScroll).scroll_home(animate=False)
        self._render_preview()

    def _render_preview(self) -> None:
        self._update_headers()
        book = self.current_book
        if book is None:
            self._set_status("Press 'n' to open an .epub book, or 'q' to quit")
            self.query_one("#preview-md", Markdown).update(render_book_preview_markdown(None))
            return

        summary_md = load_book_summary(book.book_dir)
        self.query_one("#preview-md", Markdown).update(
            render_book_preview_markdown(book, summary_md)
        )
        if book.epub_exists:
            self._set_status("Press Enter or click to continue reading • 'n' new book • 'v' tree/flat")
        else:
            self._set_status("⚠ EPUB missing — press 'n' to open a fresh copy of this book")

    def _open_book(self, book: LibraryBook) -> None:
        if not book.epub_exists:
            self._set_status(
                f"✗ EPUB not found at {book.epub_path} — press 'n' to locate a copy"
            )
            return
        save_library_state(self.notes_root, self.view_mode, book.slug)
        self.exit(book.epub_path)

    # --- Widget Events ---

    @on(Tree.NodeHighlighted, "#book-tree")
    def _on_tree_highlighted(self, event: Tree.NodeHighlighted) -> None:
        slug = event.node.data
        if isinstance(slug, str):
            self._select_book_for_preview(slug)

    @on(Tree.NodeSelected, "#book-tree")
    def _on_tree_selected(self, event: Tree.NodeSelected) -> None:
        slug = event.node.data
        if isinstance(slug, str) and slug in self._books_by_slug:
            self._open_book(self._books_by_slug[slug])

    @on(ListView.Highlighted, "#book-flat-list")
    def _on_flat_highlighted(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, BookListItem):
            self._select_book_for_preview(event.item.book.slug)

    @on(ListView.Selected, "#book-flat-list")
    def _on_flat_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, BookListItem):
            self._open_book(event.item.book)

    # --- Actions ---

    def action_toggle_view(self) -> None:
        self.view_mode = "flat" if self.view_mode == "tree" else "tree"
        save_library_state(self.notes_root, self.view_mode, self.selected_slug)
        self._rebuild_left_pane()

    def action_open_filter(self) -> None:
        def _after_filter(query: str | None) -> None:
            if query is not None:
                self.filter_query = query
                self._rebuild_left_pane()
                self._render_preview()

        self.push_screen(FilterBooksModal(self.filter_query), _after_filter)

    def action_new_book(self) -> None:
        def _after_new(path: Path | None) -> None:
            if path is not None:
                save_library_state(self.notes_root, self.view_mode, self.selected_slug)
                self.exit(path)

        self.push_screen(NewBookModal(search_dirs=self.search_dirs), _after_new)

    def action_open_notes(self) -> None:
        book = self.current_book
        target = book.book_dir if book else self.notes_root
        try:
            subprocess.Popen(
                ["code", str(target)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._set_status(f"✓ Opened {target} in VS Code")
        except FileNotFoundError:
            self._set_status(f"Notes saved at: {target}")

    def action_cursor_down(self) -> None:
        if self.view_mode == "flat":
            lv = self.query_one("#book-flat-list", ListView)
            if lv.index is not None and lv.index + 1 < len(lv.children):
                lv.index += 1
        else:
            self.query_one("#book-tree", Tree).action_cursor_down()

    def action_cursor_up(self) -> None:
        if self.view_mode == "flat":
            lv = self.query_one("#book-flat-list", ListView)
            if lv.index is not None and lv.index > 0:
                lv.index -= 1
        else:
            self.query_one("#book-tree", Tree).action_cursor_up()

    def action_scroll_right_down(self) -> None:
        self.query_one("#preview-scroll", VerticalScroll).scroll_page_down()

    def action_scroll_right_up(self) -> None:
        self.query_one("#preview-scroll", VerticalScroll).scroll_page_up()

    def action_quit_library(self) -> None:
        save_library_state(self.notes_root, self.view_mode, self.selected_slug)
        self.exit(None)
