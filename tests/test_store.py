"""Tests for Markdown-only persistence layer (BookStore)."""

from pathlib import Path

from bookbuddy.epub_parser import Book, Chapter, Paragraph
from bookbuddy.store import BookStore, ParagraphNote


def _make_book(tmp_path: Path) -> Book:
    ch = Chapter(
        index=0,
        title="Introduction",
        slug="introduction",
        paragraphs=[
            Paragraph(0, "Governments that issue their own currency cannot run out of money."),
            Paragraph(1, "Inflation is the real constraint, not a balanced budget."),
        ],
    )
    return Book(
        title="The Deficit Myth",
        author="Stephanie Kelton",
        slug="the-deficit-myth",
        path=tmp_path / "book.epub",
        chapters=[ch],
    )


def test_markdown_roundtrip_with_qas_and_summary(tmp_path: Path) -> None:
    book = _make_book(tmp_path)
    store = BookStore(book, tmp_path / "notes")
    ch = book.chapters[0]

    note = ParagraphNote(
        paragraph_index=0,
        original_text=ch.paragraphs[0].text,
        explanation="### Line-by-Line Breakdown\nSimple terms.\n\n### Key Takeaway\nCurrency issuers differ from households.",
        model="gemini-4-neon-medium",
    )
    path = store.save_paragraph_note(ch, note)
    assert path.exists()

    # Add two follow-up Q&As
    store.add_qa(ch, 0, ch.paragraphs[0].text, "What about Greece?", "Greece uses the Euro, so it is a currency user.")
    store.add_qa(ch, 0, ch.paragraphs[0].text, "And the US?", "The US issues the dollar.")

    # Reload from Markdown and verify exact fidelity
    reloaded = store.load_chapter_notes(ch)
    assert 0 in reloaded
    assert reloaded[0].model == "gemini-4-neon-medium"
    assert "Currency issuers differ" in reloaded[0].explanation
    assert len(reloaded[0].qa_pairs) == 2
    assert reloaded[0].qa_pairs[0].question == "What about Greece?"
    assert "currency user" in reloaded[0].qa_pairs[0].answer
    assert reloaded[0].qa_pairs[1].question == "And the US?"

    # Summary persistence
    store.save_summary("- **Book Arc So Far**: Currency issuers vs users.")
    assert "Currency issuers vs users." in store.load_summary()

    # State persistence + bounds clamping
    store.save_state(0, 1)
    state = store.load_state()
    assert state.chapter_index == 0
    assert state.paragraph_index == 1
