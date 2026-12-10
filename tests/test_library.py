"""Tests for BookBuddy Library discovery, EPUB copying, and Library TUI."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from bookbuddy.config import BookBuddyConfig
from bookbuddy.epub_parser import Book, Chapter, Paragraph
from bookbuddy.library_tui import (
    BookLibraryApp,
    filter_books,
    group_books_by_month,
    render_book_preview_markdown,
)
from bookbuddy.store import (
    BookStore,
    list_library_books,
    list_recent_epubs,
    load_library_state,
)
from bookbuddy.tui import BookBuddyApp


def _make_book(tmp_path: Path, slug: str, title: str, author: str, epub_name: str) -> Book:
    epub_path = tmp_path / epub_name
    epub_path.write_bytes(b"fake-epub-bytes-" + slug.encode())
    ch = Chapter(
        index=0,
        title="Chapter 1",
        slug="chapter-1",
        paragraphs=[Paragraph(0, "First paragraph."), Paragraph(1, "Second paragraph.")],
    )
    return Book(
        title=title,
        author=author,
        slug=slug,
        path=epub_path,
        chapters=[ch],
    )


def test_ensure_local_epub_and_started_at_preservation(tmp_path: Path) -> None:
    notes_root = tmp_path / "notes"
    book = _make_book(tmp_path, "deficit-myth", "The Deficit Myth", "Stephanie Kelton", "deficit.epub")
    store = BookStore(book, notes_root)

    local_epub = store.ensure_local_epub()
    assert local_epub == store.book_dir / "book.epub"
    assert local_epub.exists()
    assert local_epub.read_bytes() == book.path.read_bytes()

    # Delete original download; local copy should still work
    book.path.unlink()

    store.save_state(0, 0)
    first_state = store.load_state()
    assert first_state.started_at != ""
    started = first_state.started_at

    # Second save must preserve started_at
    store.save_state(0, 1)
    second_state = store.load_state()
    assert second_state.started_at == started
    assert second_state.paragraph_index == 1
    assert second_state.total_chapters == 1

    # Library discovery prefers local book.epub
    books = list_library_books(notes_root)
    assert len(books) == 1
    assert books[0].slug == "deficit-myth"
    assert books[0].epub_path == local_epub
    assert books[0].epub_exists is True
    assert books[0].started_at == started


def test_list_library_books_legacy_backfill_and_grouping(tmp_path: Path) -> None:
    notes_root = tmp_path / "notes"

    # Legacy book without started_at
    d1 = notes_root / "older-book"
    d1.mkdir(parents=True)
    e1 = tmp_path / "older.epub"
    e1.write_bytes(b"epub1")
    (d1 / "state.json").write_text(
        json.dumps(
            {
                "book_title": "Older Book",
                "author": "Alice",
                "epub_path": str(e1),
                "chapter_index": 2,
                "paragraph_index": 5,
                "updated_at": "2026-10-12T10:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    # Newer book with explicit started_at
    d2 = notes_root / "newer-book"
    d2.mkdir(parents=True)
    e2 = tmp_path / "newer.epub"
    e2.write_bytes(b"epub2")
    (d2 / "state.json").write_text(
        json.dumps(
            {
                "book_title": "Newer Book",
                "author": "Bob",
                "epub_path": str(e2),
                "chapter_index": 0,
                "paragraph_index": 1,
                "total_chapters": 10,
                "started_at": "2026-12-07T08:00:00+00:00",
                "updated_at": "2026-12-10T08:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    books = list_library_books(notes_root)
    assert [b.slug for b in books] == ["newer-book", "older-book"]
    assert books[1].started_date == "2026-10-12"
    assert books[0].started_date == "2026-12-07"

    grouped = group_books_by_month(books)
    assert 2026 in grouped
    assert list(sorted(grouped[2026].keys(), reverse=True)) == [12, 10]
    assert grouped[2026][12][0].slug == "newer-book"
    assert grouped[2026][10][0].slug == "older-book"

    assert [b.slug for b in filter_books(books, "bob")] == ["newer-book"]
    assert [b.slug for b in filter_books(books, "older alice")] == ["older-book"]
    assert len(filter_books(books, "")) == 2

    preview = render_book_preview_markdown(books[0], "Key takeaway here.")
    assert "Newer Book" in preview
    assert "Ch 1/10" in preview
    assert "Key takeaway here." in preview


def test_list_recent_epubs(tmp_path: Path) -> None:
    dl = tmp_path / "Downloads"
    bk = tmp_path / "Books"
    dl.mkdir()
    bk.mkdir()

    f1 = dl / "first.epub"
    f1.write_bytes(b"1")
    f2 = bk / "second.epub"
    f2.write_bytes(b"2")
    ignored = dl / "readme.pdf"
    ignored.write_bytes(b"pdf")

    os.utime(f1, (1000, 1000))
    os.utime(f2, (2000, 2000))

    recent = list_recent_epubs([dl, bk])
    assert recent == [f2, f1]


async def test_library_tui_toggle_filter_and_open(tmp_path: Path) -> None:
    notes_root = tmp_path / "notes"
    b1 = _make_book(tmp_path, "book-one", "The Deficit Myth", "Stephanie Kelton", "one.epub")
    s1 = BookStore(b1, notes_root)
    s1.ensure_local_epub()
    s1.save_state(0, 1)
    s1.save_summary("MMT core summary.")

    b2 = _make_book(tmp_path, "book-two", "Thinking Fast and Slow", "Daniel Kahneman", "two.epub")
    s2 = BookStore(b2, notes_root)
    s2.ensure_local_epub()
    s2.save_state(0, 0)

    cfg = BookBuddyConfig(notes_dir=notes_root)
    app = BookLibraryApp(cfg, search_dirs=[tmp_path])

    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.view_mode == "tree"
        assert len(app.all_books) == 2

        # Toggle to flat view and verify persistence
        await pilot.press("v")
        await pilot.pause()
        assert app.view_mode == "flat"
        assert load_library_state(notes_root).view_mode == "flat"

        # Open filter modal and filter to Kelton
        await pilot.press("f")
        await pilot.pause()
        app.screen.query_one("#filter-input").value = "kelton"
        await pilot.press("enter")
        await pilot.pause()
        assert len(app.visible_books) == 1
        assert app.visible_books[0].slug == "book-one"

        # Select the filtered book in flat list -> exits with its local epub path
        await pilot.press("enter")
        await pilot.pause()

    assert app.return_value == s1.local_epub_path


async def test_library_tui_new_book_modal(tmp_path: Path) -> None:
    notes_root = tmp_path / "notes"
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    fresh_epub = downloads / "brand-new.epub"
    fresh_epub.write_bytes(b"fresh")

    cfg = BookBuddyConfig(notes_dir=notes_root)
    app = BookLibraryApp(cfg, search_dirs=[downloads])

    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        # First option in recent list is focused; pressing Enter selects it
        await pilot.press("enter")
        await pilot.pause()

    assert app.return_value == fresh_epub


async def test_reader_b_key_returns_to_library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from bookbuddy import tui as tui_module

    async def fake_stream_agy(*args, **kwargs) -> str:
        return "Simple explanation."

    monkeypatch.setattr(tui_module, "stream_agy", fake_stream_agy)

    book = _make_book(tmp_path, "test-book", "Test Book", "Author", "test.epub")
    cfg = BookBuddyConfig(notes_dir=tmp_path / "notes", debounce_seconds=5.0, prefetch_count=0)
    store = BookStore(book, cfg.notes_dir)
    app = BookBuddyApp(book, store, cfg)

    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("b")
        await pilot.pause()

    assert app.return_value == "library"
