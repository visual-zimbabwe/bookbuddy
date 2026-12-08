"""Tests for EPUB parsing (synthetic and real target EPUB)."""

from pathlib import Path

import pytest
from ebooklib import epub

from bookbuddy.epub_parser import parse_epub

REAL_EPUB = Path(
    "/home/juwimana/Downloads/The Deficit Myth Modern Monetary Theory and the Birth of the Peoples Economy (Stephanie Kelton).epub"
)


def _create_sample_epub(path: Path) -> Path:
    book = epub.EpubBook()
    book.set_identifier("id123")
    book.set_title("Sample Economics")
    book.set_language("en")
    book.add_author("Jane Doe")

    c1 = epub.EpubHtml(title="Chapter One", file_name="chap_01.xhtml", lang="en")
    c1.content = (
        "<html><body>"
        "<h1>Chapter One: Money</h1>"
        "<p>First paragraph about how money works.</p>"
        "<blockquote>A famous quote about taxes.</blockquote>"
        "<p>Second paragraph with more details.</p>"
        "</body></html>"
    )
    book.add_item(c1)
    book.toc = (epub.Link("chap_01.xhtml", "Chapter One: Money", "c1"),)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = [c1]
    epub.write_epub(str(path), book)
    return path


def test_parse_synthetic_epub(tmp_path: Path) -> None:
    epub_path = _create_sample_epub(tmp_path / "sample.epub")
    book = parse_epub(epub_path)

    assert book.title == "Sample Economics"
    assert book.author == "Jane Doe"
    assert len(book.chapters) == 1
    ch = book.chapters[0]
    assert ch.title == "Chapter One: Money"
    assert len(ch.paragraphs) == 4
    assert ch.paragraphs[0].kind == "heading"
    assert ch.paragraphs[1].text == "First paragraph about how money works."
    assert ch.paragraphs[2].kind == "quote"
    assert ch.paragraphs[3].text == "Second paragraph with more details."


@pytest.mark.skipif(not REAL_EPUB.exists(), reason="Target EPUB not present")
def test_parse_real_deficit_myth_epub() -> None:
    book = parse_epub(REAL_EPUB)
    assert "deficit" in book.title.lower()
    assert len(book.chapters) >= 5
    total_paragraphs = sum(len(c.paragraphs) for c in book.chapters)
    assert total_paragraphs > 200
