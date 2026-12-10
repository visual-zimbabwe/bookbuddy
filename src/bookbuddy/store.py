"""Markdown-only persistence layer for BookBuddy notes, rolling summary, and reading state."""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from bookbuddy.epub_parser import Book, Chapter

PARA_MARKER_RE = re.compile(r"<!--\s*bookbuddy:paragraph:(\d+)\s*-->")
EXPL_RE = re.compile(
    r"<!--\s*bookbuddy:explanation:start(?:\s+model=([^\s>]+))?\s*-->(.*?)<!--\s*bookbuddy:explanation:end\s*-->",
    re.DOTALL,
)
QA_RE = re.compile(
    r"<!--\s*bookbuddy:qa:start\s*-->\s*####\s*Q:\s*(.*?)\n(.*?)<!--\s*bookbuddy:qa:end\s*-->",
    re.DOTALL,
)


@dataclass
class QAPair:
    question: str
    answer: str


@dataclass
class ParagraphNote:
    paragraph_index: int
    original_text: str
    explanation: str
    model: str | None = None
    qa_pairs: list[QAPair] = field(default_factory=list)


@dataclass
class ReadingState:
    book_title: str
    author: str
    epub_path: str
    chapter_index: int = 0
    paragraph_index: int = 0
    started_at: str = ""
    updated_at: str = ""
    total_chapters: int = 0


@dataclass
class LibraryBook:
    slug: str
    book_dir: Path
    book_title: str
    author: str
    epub_path: Path
    chapter_index: int = 0
    paragraph_index: int = 0
    total_chapters: int = 0
    started_at: str = ""
    updated_at: str = ""
    has_summary: bool = False

    @property
    def epub_exists(self) -> bool:
        return self.epub_path.exists() and self.epub_path.is_file()

    @property
    def started_date(self) -> str:
        if len(self.started_at) >= 10:
            return self.started_at[:10]
        if len(self.updated_at) >= 10:
            return self.updated_at[:10]
        return datetime.now().strftime("%Y-%m-%d")

    @property
    def updated_date(self) -> str:
        if len(self.updated_at) >= 10:
            return self.updated_at[:10]
        return self.started_date

    @property
    def progress_label(self) -> str:
        ch_part = (
            f"Ch {self.chapter_index + 1}/{self.total_chapters}"
            if self.total_chapters > 0
            else f"Ch {self.chapter_index + 1}"
        )
        return f"{ch_part} • ¶{self.paragraph_index + 1}"

    @property
    def list_label(self) -> str:
        author_bit = f" — {self.author}" if self.author and self.author != "Unknown Author" else ""
        missing_bit = " [missing EPUB]" if not self.epub_exists else ""
        return f"{self.book_title}{author_bit}  ({self.progress_label}){missing_bit}"


@dataclass
class LibraryState:
    view_mode: str = "tree"  # "tree" or "flat"
    last_book_slug: str = ""
    updated_at: str = ""


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


class BookStore:
    """Manages Markdown notes, rolling summary, and JSON state for a single Book."""

    def __init__(self, book: Book, notes_root: Path) -> None:
        self.book = book
        self.book_dir = notes_root / book.slug
        self.chapters_dir = self.book_dir / "chapters"
        self.state_path = self.book_dir / "state.json"
        self.summary_path = self.book_dir / "summary.md"
        self.local_epub_path = self.book_dir / "book.epub"
        self.book_dir.mkdir(parents=True, exist_ok=True)
        self.chapters_dir.mkdir(parents=True, exist_ok=True)
        self._started_at: str = ""

    def ensure_local_epub(self) -> Path:
        """Copy the source EPUB into the book's notes directory if not already copied."""
        if self.local_epub_path.exists() and self.local_epub_path.is_file():
            return self.local_epub_path
        src = self.book.path
        if src.exists() and src.is_file():
            try:
                if src.resolve() != self.local_epub_path.resolve():
                    tmp_path = self.local_epub_path.with_suffix(".epub.tmp")
                    shutil.copy2(src, tmp_path)
                    os.replace(tmp_path, self.local_epub_path)
                return self.local_epub_path
            except OSError:
                return src
        return src

    def chapter_file(self, chapter: Chapter) -> Path:
        return self.chapters_dir / f"{chapter.index + 1:03d}-{chapter.slug}.md"

    # --- Reading State (state.json) ---

    def _infer_started_at(self, data: dict | None = None) -> str:
        if data and data.get("started_at"):
            return str(data["started_at"])
        candidates: list[float] = []
        if self.chapters_dir.exists():
            for child in self.chapters_dir.iterdir():
                try:
                    candidates.append(child.stat().st_mtime)
                except OSError:
                    pass
        if self.summary_path.exists():
            try:
                candidates.append(self.summary_path.stat().st_mtime)
            except OSError:
                pass
        if candidates:
            return datetime.fromtimestamp(min(candidates), tz=timezone.utc).isoformat()
        if data and data.get("updated_at"):
            return str(data["updated_at"])
        return datetime.now(timezone.utc).isoformat()

    def load_state(self) -> ReadingState:
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                chap_idx = int(data.get("chapter_index", 0))
                para_idx = int(data.get("paragraph_index", 0))
                # Clamp within valid bounds
                chap_idx = max(0, min(chap_idx, len(self.book.chapters) - 1))
                max_para = len(self.book.chapters[chap_idx].paragraphs) - 1
                para_idx = max(0, min(para_idx, max_para))
                started_at = self._infer_started_at(data)
                self._started_at = started_at
                return ReadingState(
                    book_title=self.book.title,
                    author=self.book.author,
                    epub_path=str(self.book.path),
                    chapter_index=chap_idx,
                    paragraph_index=para_idx,
                    started_at=started_at,
                    updated_at=str(data.get("updated_at", "")),
                    total_chapters=len(self.book.chapters),
                )
            except (ValueError, KeyError, json.JSONDecodeError):
                pass
        if not self._started_at:
            self._started_at = datetime.now(timezone.utc).isoformat()
        return ReadingState(
            book_title=self.book.title,
            author=self.book.author,
            epub_path=str(self.book.path),
            started_at=self._started_at,
            total_chapters=len(self.book.chapters),
        )

    def save_state(self, chapter_index: int, paragraph_index: int) -> None:
        if not self._started_at:
            if self.state_path.exists():
                try:
                    existing = json.loads(self.state_path.read_text(encoding="utf-8"))
                    self._started_at = self._infer_started_at(existing)
                except (ValueError, json.JSONDecodeError):
                    self._started_at = datetime.now(timezone.utc).isoformat()
            else:
                self._started_at = datetime.now(timezone.utc).isoformat()

        now_iso = datetime.now(timezone.utc).isoformat()
        stored_epub = (
            str(self.local_epub_path)
            if self.local_epub_path.exists()
            else str(self.book.path)
        )
        state = {
            "book_title": self.book.title,
            "author": self.book.author,
            "epub_path": stored_epub,
            "chapter_index": chapter_index,
            "paragraph_index": paragraph_index,
            "total_chapters": len(self.book.chapters),
            "started_at": self._started_at,
            "updated_at": now_iso,
        }
        _atomic_write(self.state_path, json.dumps(state, indent=2) + "\n")

    # --- Rolling Summary (summary.md) ---

    def load_summary(self) -> str:
        if self.summary_path.exists():
            return self.summary_path.read_text(encoding="utf-8").strip()
        return ""

    def save_summary(self, summary_text: str) -> None:
        cleaned = summary_text.strip()
        if not cleaned:
            return
        header = f"# Rolling Summary — {self.book.title}\n\n"
        if cleaned.startswith("# "):
            content = cleaned + "\n"
        else:
            content = header + cleaned + "\n"
        _atomic_write(self.summary_path, content)

    # --- Chapter Markdown Notes ---

    def load_chapter_notes(self, chapter: Chapter) -> dict[int, ParagraphNote]:
        path = self.chapter_file(chapter)
        if not path.exists():
            return {}
        raw = path.read_text(encoding="utf-8")
        return parse_chapter_markdown(raw, chapter)

    def save_paragraph_note(self, chapter: Chapter, note: ParagraphNote) -> Path:
        notes = self.load_chapter_notes(chapter)
        notes[note.paragraph_index] = note
        rendered = render_chapter_markdown(chapter, notes)
        path = self.chapter_file(chapter)
        _atomic_write(path, rendered)
        return path

    def add_qa(
        self,
        chapter: Chapter,
        paragraph_index: int,
        original_text: str,
        question: str,
        answer: str,
        default_explanation: str = "",
    ) -> ParagraphNote:
        notes = self.load_chapter_notes(chapter)
        existing = notes.get(paragraph_index)
        if existing is None:
            existing = ParagraphNote(
                paragraph_index=paragraph_index,
                original_text=original_text,
                explanation=default_explanation,
            )
        existing.qa_pairs.append(QAPair(question=question.strip(), answer=answer.strip()))
        self.save_paragraph_note(chapter, existing)
        return existing


def render_chapter_markdown(chapter: Chapter, notes: dict[int, ParagraphNote]) -> str:
    """Render all saved paragraph notes for a chapter into clean Markdown."""
    lines: list[str] = [f"# {chapter.title}", ""]

    for idx in sorted(notes.keys()):
        note = notes[idx]
        lines.append(f"<!-- bookbuddy:paragraph:{idx} -->")
        lines.append(f"## Paragraph {idx + 1}")
        lines.append("")
        quoted = "\n".join(f"> {line}" for line in note.original_text.splitlines())
        lines.append(quoted)
        lines.append("")

        model_attr = f" model={note.model}" if note.model else ""
        lines.append(f"<!-- bookbuddy:explanation:start{model_attr} -->")
        lines.append(note.explanation.strip())
        lines.append("<!-- bookbuddy:explanation:end -->")
        lines.append("")

        for qa in note.qa_pairs:
            q_single = " ".join(qa.question.splitlines()).strip()
            lines.append("<!-- bookbuddy:qa:start -->")
            lines.append(f"#### Q: {q_single}")
            lines.append("")
            lines.append(qa.answer.strip())
            lines.append("<!-- bookbuddy:qa:end -->")
            lines.append("")

        lines.append("---")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def parse_chapter_markdown(raw: str, chapter: Chapter) -> dict[int, ParagraphNote]:
    """Parse a chapter Markdown note file back into ParagraphNote objects."""
    matches = list(PARA_MARKER_RE.finditer(raw))
    if not matches:
        return {}

    notes: dict[int, ParagraphNote] = {}
    for i, match in enumerate(matches):
        para_idx = int(match.group(1))
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        section = raw[start:end]

        expl_match = EXPL_RE.search(section)
        if not expl_match:
            continue
        model = expl_match.group(1)
        explanation = expl_match.group(2).strip()

        qa_pairs = [
            QAPair(question=m.group(1).strip(), answer=m.group(2).strip())
            for m in QA_RE.finditer(section)
        ]

        original_text = (
            chapter.paragraphs[para_idx].text
            if 0 <= para_idx < len(chapter.paragraphs)
            else ""
        )
        notes[para_idx] = ParagraphNote(
            paragraph_index=para_idx,
            original_text=original_text,
            explanation=explanation,
            model=model,
            qa_pairs=qa_pairs,
        )

    return notes


# --- Library Discovery & State Helpers ---


def _infer_dir_started_at(book_dir: Path, data: dict) -> str:
    if data.get("started_at"):
        return str(data["started_at"])
    candidates: list[float] = []
    chapters_dir = book_dir / "chapters"
    if chapters_dir.exists():
        for child in chapters_dir.iterdir():
            try:
                candidates.append(child.stat().st_mtime)
            except OSError:
                pass
    summary_path = book_dir / "summary.md"
    if summary_path.exists():
        try:
            candidates.append(summary_path.stat().st_mtime)
        except OSError:
            pass
    if candidates:
        return datetime.fromtimestamp(min(candidates), tz=timezone.utc).isoformat()
    if data.get("updated_at"):
        return str(data["updated_at"])
    try:
        return datetime.fromtimestamp(book_dir.stat().st_mtime, tz=timezone.utc).isoformat()
    except OSError:
        return ""


def list_library_books(notes_root: Path) -> list[LibraryBook]:
    """Scan notes_root/<slug>/state.json and return all books in the library."""
    root = notes_root.expanduser()
    if not root.exists() or not root.is_dir():
        return []

    books: list[LibraryBook] = []
    for child in root.iterdir():
        if not child.is_dir():
            continue
        state_path = child / "state.json"
        if not state_path.exists():
            continue
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            continue

        local_epub = child / "book.epub"
        raw_epub = str(data.get("epub_path") or "")
        if local_epub.exists() and local_epub.is_file():
            epub_path = local_epub
        else:
            epub_path = Path(raw_epub).expanduser() if raw_epub else local_epub

        started_at = _infer_dir_started_at(child, data)
        updated_at = str(data.get("updated_at") or started_at)
        summary_path = child / "summary.md"
        has_summary = summary_path.exists() and summary_path.stat().st_size > 0

        books.append(
            LibraryBook(
                slug=child.name,
                book_dir=child,
                book_title=str(data.get("book_title") or child.name.replace("-", " ").title()),
                author=str(data.get("author") or "Unknown Author"),
                epub_path=epub_path,
                chapter_index=int(data.get("chapter_index", 0) or 0),
                paragraph_index=int(data.get("paragraph_index", 0) or 0),
                total_chapters=int(data.get("total_chapters", 0) or 0),
                started_at=started_at,
                updated_at=updated_at,
                has_summary=has_summary,
            )
        )

    books.sort(key=lambda b: (b.started_at, b.updated_at, b.slug), reverse=True)
    return books


def load_book_summary(book_dir: Path) -> str:
    """Read summary.md for a book directory if present."""
    summary_path = book_dir / "summary.md"
    if summary_path.exists():
        try:
            return summary_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return ""


def load_library_state(notes_root: Path) -> LibraryState:
    """Load persisted library UI preferences (view_mode, last_book_slug)."""
    path = notes_root.expanduser() / "library_state.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            view_mode = str(data.get("view_mode", "tree"))
            if view_mode not in ("tree", "flat"):
                view_mode = "tree"
            return LibraryState(
                view_mode=view_mode,
                last_book_slug=str(data.get("last_book_slug", "")),
                updated_at=str(data.get("updated_at", "")),
            )
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return LibraryState()


def save_library_state(notes_root: Path, view_mode: str = "tree", last_book_slug: str = "") -> None:
    """Persist library UI preferences atomically."""
    path = notes_root.expanduser() / "library_state.json"
    state = {
        "view_mode": view_mode if view_mode in ("tree", "flat") else "tree",
        "last_book_slug": last_book_slug,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write(path, json.dumps(state, indent=2) + "\n")


def list_recent_epubs(search_dirs: list[Path] | None = None, limit: int = 25) -> list[Path]:
    """Return the most recently modified .epub files across search_dirs."""
    if search_dirs is None:
        search_dirs = [Path.home() / "Downloads", Path.home() / "Books"]

    seen: set[Path] = set()
    found: list[Path] = []
    for directory in search_dirs:
        d = directory.expanduser()
        if not d.exists() or not d.is_dir():
            continue
        try:
            for child in d.iterdir():
                if child.is_file() and child.suffix.lower() == ".epub":
                    resolved = child.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        found.append(child)
        except OSError:
            continue

    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found[:limit]
