"""EPUB parser that extracts clean chapters and paragraphs."""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote

import ebooklib
from bs4 import BeautifulSoup, Tag
from ebooklib import epub


@dataclass(frozen=True)
class Paragraph:
    index: int
    text: str
    kind: str = "p"  # "heading", "quote", "p"


@dataclass(frozen=True)
class Chapter:
    index: int
    title: str
    slug: str
    paragraphs: list[Paragraph]


@dataclass(frozen=True)
class Book:
    title: str
    author: str
    slug: str
    path: Path
    chapters: list[Chapter]


def slugify(value: str, fallback: str = "untitled") -> str:
    """Convert text to a filesystem-safe lowercase slug."""
    cleaned = re.sub(r"[^\w\s-]", "", value.lower())
    cleaned = re.sub(r"[-\s]+", "-", cleaned).strip("-_")
    return cleaned[:80] or fallback


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _flatten_toc(toc_items: Iterable) -> dict[str, str]:
    """Map normalized href (without fragment) -> chapter title from EPUB TOC."""
    mapping: dict[str, str] = {}

    def walk(items: Iterable) -> None:
        for item in items:
            if isinstance(item, epub.Link):
                href = unquote(item.href.split("#", 1)[0]).lstrip("./")
                title = _normalize_whitespace(item.title or "")
                if href and title and href not in mapping:
                    mapping[href] = title
            elif isinstance(item, tuple) and len(item) == 2:
                section, children = item
                if isinstance(section, epub.Section):
                    href = unquote((section.href or "").split("#", 1)[0]).lstrip("./")
                    title = _normalize_whitespace(section.title or "")
                    if href and title and href not in mapping:
                        mapping[href] = title
                elif isinstance(section, epub.Link):
                    href = unquote(section.href.split("#", 1)[0]).lstrip("./")
                    title = _normalize_whitespace(section.title or "")
                    if href and title and href not in mapping:
                        mapping[href] = title
                if isinstance(children, (list, tuple)):
                    walk(children)

    walk(toc_items)
    return mapping


def _extract_paragraphs(html_bytes: bytes) -> tuple[str | None, list[Paragraph]]:
    """Extract readable paragraphs and optional heading title from an XHTML chapter."""
    soup = BeautifulSoup(html_bytes, "html.parser")

    # Remove non-content elements
    for tag in soup(["script", "style", "nav", "aside"]):
        tag.decompose()

    body = soup.body or soup
    detected_title: str | None = None
    raw_items: list[tuple[str, str]] = []

    block_tags = {"h1", "h2", "h3", "h4", "p", "blockquote", "li"}

    for el in body.find_all(block_tags):
        if not isinstance(el, Tag):
            continue
        # Skip blocks nested inside another block we already capture (e.g. <p> inside <blockquote> or <li>)
        if el.name == "p" and el.find_parent(["blockquote", "li"]) is not None:
            continue
        if el.name == "blockquote" and el.find_parent("blockquote") is not None:
            continue

        text = _normalize_whitespace(el.get_text(" ", strip=True))
        if not text:
            continue

        if el.name in {"h1", "h2", "h3", "h4"}:
            if detected_title is None:
                detected_title = text
            raw_items.append(("heading", text))
        elif el.name == "blockquote":
            raw_items.append(("quote", text))
        else:
            raw_items.append(("p", text))

    # Deduplicate consecutive identical lines (occasionally occurs in malformed EPUBs)
    paragraphs: list[Paragraph] = []
    for kind, text in raw_items:
        if paragraphs and paragraphs[-1].text == text:
            continue
        paragraphs.append(Paragraph(index=len(paragraphs), text=text, kind=kind))

    return detected_title, paragraphs


def parse_epub(epub_path: Path | str) -> Book:
    """Parse an EPUB file into a structured Book with Chapters and Paragraphs."""
    path = Path(epub_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"EPUB file not found: {path}")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ebook = epub.read_epub(str(path), options={"ignore_ncx": False})

    # Extract title and author metadata
    title_meta = ebook.get_metadata("DC", "title")
    title = _normalize_whitespace(title_meta[0][0]) if title_meta and title_meta[0] else path.stem
    author_meta = ebook.get_metadata("DC", "creator")
    author = _normalize_whitespace(author_meta[0][0]) if author_meta and author_meta[0] else "Unknown Author"

    toc_map = _flatten_toc(ebook.toc or [])

    # Follow spine reading order
    chapters: list[Chapter] = []
    items_by_id = {item.get_id(): item for item in ebook.get_items_of_type(ebooklib.ITEM_DOCUMENT)}

    spine_items = []
    for idref, _linear in ebook.spine:
        item = items_by_id.get(idref)
        if item is not None:
            spine_items.append(item)

    if not spine_items:
        spine_items = list(ebook.get_items_of_type(ebooklib.ITEM_DOCUMENT))

    for item in spine_items:
        detected_title, paragraphs = _extract_paragraphs(item.get_content())
        if not paragraphs:
            continue

        item_name = unquote(item.get_name()).lstrip("./")
        toc_title = toc_map.get(item_name)
        if toc_title is None:
            # Try matching by basename if EPUB stores relative paths in TOC
            base = Path(item_name).name
            for href, t in toc_map.items():
                if Path(href).name == base:
                    toc_title = t
                    break

        chap_idx = len(chapters)
        chap_title = toc_title or detected_title or f"Section {chap_idx + 1}"
        chap_slug = slugify(chap_title, fallback=f"chapter-{chap_idx + 1}")
        chapters.append(
            Chapter(
                index=chap_idx,
                title=chap_title,
                slug=chap_slug,
                paragraphs=paragraphs,
            )
        )

    if not chapters:
        raise ValueError(f"No readable chapters or paragraphs found in EPUB: {path}")

    return Book(
        title=title,
        author=author,
        slug=slugify(title, fallback=slugify(path.stem, "book")),
        path=path,
        chapters=chapters,
    )
