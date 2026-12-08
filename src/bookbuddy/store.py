"""Markdown-only persistence layer for BookBuddy notes, rolling summary, and reading state."""

from __future__ import annotations

import json
import os
import re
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
        self.book_dir.mkdir(parents=True, exist_ok=True)
        self.chapters_dir.mkdir(parents=True, exist_ok=True)

    def chapter_file(self, chapter: Chapter) -> Path:
        return self.chapters_dir / f"{chapter.index + 1:03d}-{chapter.slug}.md"

    # --- Reading State (state.json) ---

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
                return ReadingState(
                    book_title=self.book.title,
                    author=self.book.author,
                    epub_path=str(self.book.path),
                    chapter_index=chap_idx,
                    paragraph_index=para_idx,
                    updated_at=str(data.get("updated_at", "")),
                )
            except (ValueError, KeyError, json.JSONDecodeError):
                pass
        return ReadingState(
            book_title=self.book.title,
            author=self.book.author,
            epub_path=str(self.book.path),
        )

    def save_state(self, chapter_index: int, paragraph_index: int) -> None:
        state = {
            "book_title": self.book.title,
            "author": self.book.author,
            "epub_path": str(self.book.path),
            "chapter_index": chapter_index,
            "paragraph_index": paragraph_index,
            "updated_at": datetime.now(timezone.utc).isoformat(),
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
