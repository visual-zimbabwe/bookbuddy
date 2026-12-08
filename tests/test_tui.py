"""Headless Textual TUI integration tests with mocked agy streaming."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from bookbuddy import tui as tui_module
from bookbuddy.config import BookBuddyConfig
from bookbuddy.epub_parser import Book, Chapter, Paragraph
from bookbuddy.llm import SUMMARY_DELIMITER
from bookbuddy.store import BookStore
from bookbuddy.tui import BookBuddyApp


def _sample_book(tmp_path: Path) -> Book:
    ch = Chapter(
        index=0,
        title="Chapter 1",
        slug="chapter-1",
        paragraphs=[
            Paragraph(0, "Paragraph one text."),
            Paragraph(1, "Paragraph two text."),
            Paragraph(2, "Paragraph three text."),
        ],
    )
    return Book(
        title="Test Book",
        author="Test Author",
        slug="test-book",
        path=tmp_path / "test.epub",
        chapters=[ch],
    )


async def test_tui_navigation_caching_prefetch_and_qa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def fake_stream_agy(prompt: str, *, model: str, timeout_seconds: int = 90, on_delta=None) -> str:
        calls.append(prompt)
        current_section = prompt.split("=== CURRENT PARAGRAPH TO EXPLAIN ===")[-1]
        if "READER'S NEW QUESTION" in prompt:
            text = f"Great question! Here is the simple answer.\n{SUMMARY_DELIMITER}\nUpdated summary after Q&A."
        elif "Paragraph one text." in current_section:
            text = f"### Line-by-Line Breakdown\nExplaining para 1.\n{SUMMARY_DELIMITER}\nSummary after para 1."
        elif "Paragraph two text." in current_section:
            text = f"### Line-by-Line Breakdown\nExplaining para 2.\n{SUMMARY_DELIMITER}\nSummary after para 2."
        else:
            text = f"### Line-by-Line Breakdown\nExplaining para 3.\n{SUMMARY_DELIMITER}\nSummary after para 3."
        if on_delta:
            on_delta(text)
        return text

    monkeypatch.setattr(tui_module, "stream_agy", fake_stream_agy)

    book = _sample_book(tmp_path)
    cfg = BookBuddyConfig(
        model="gemini-4-neon-medium",
        notes_dir=tmp_path / "notes",
        debounce_seconds=0.05,
        prefetch_count=1,
    )
    store = BookStore(book, cfg.notes_dir)
    app = BookBuddyApp(book, store, cfg)

    async with app.run_test() as pilot:
        # Wait for debounce + para 0 explain + para 1 prefetch
        await asyncio.sleep(0.25)
        await pilot.pause()

        notes = store.load_chapter_notes(book.chapters[0])
        assert 0 in notes
        assert "Explaining para 1." in notes[0].explanation
        # Para 1 should have been prefetched with para 0's rolling summary
        assert 1 in notes
        assert "Summary after para 1." in calls[1]
        assert "Summary after para 2." in store.load_summary()

        # Move down to para 1 (already prefetched -> no new call for para 1, triggers prefetch for para 2)
        calls_before_down = len(calls)
        await pilot.press("down")
        await asyncio.sleep(0.15)
        await pilot.pause()
        assert app.paragraph_index == 1
        assert 2 in store.load_chapter_notes(book.chapters[0])

        # Move back up to para 0 -> repopulates from disk with zero new LLM calls
        calls_before_up = len(calls)
        await pilot.press("up")
        await asyncio.sleep(0.15)
        await pilot.pause()
        assert app.paragraph_index == 0
        assert len(calls) == calls_before_up

        # Ask a follow-up question on revisited para 0
        await pilot.press("a")
        await pilot.pause()
        qa_input = app.query_one("#qa-input")
        qa_input.value = "Can you clarify?"
        await pilot.press("enter")
        await asyncio.sleep(0.15)
        await pilot.pause()

        reloaded = store.load_chapter_notes(book.chapters[0])
        assert len(reloaded[0].qa_pairs) == 1
        assert reloaded[0].qa_pairs[0].question == "Can you clarify?"
        assert "simple answer" in reloaded[0].qa_pairs[0].answer
        assert "Updated summary after Q&A." in store.load_summary()
