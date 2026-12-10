"""Split-screen Textual TUI for BookBuddy."""

from __future__ import annotations

import asyncio
import subprocess
import time
from pathlib import Path

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Footer, Header, Input, Label, ListItem, ListView, Markdown, OptionList, Static
from textual.widgets.option_list import Option

from bookbuddy.config import BookBuddyConfig
from bookbuddy.epub_parser import Book, Chapter, Paragraph
from bookbuddy.llm import (
    AgyError,
    build_explain_prompt,
    build_qa_prompt,
    list_agy_models,
    split_explanation_and_summary,
    stream_agy,
    visible_stream_text,
)
from bookbuddy.store import BookStore, ParagraphNote


class ParagraphItem(ListItem):
    """A single paragraph row in the left-hand book pane."""

    def __init__(self, paragraph: Paragraph, is_saved: bool = False) -> None:
        super().__init__()
        self.paragraph = paragraph
        self.is_saved = is_saved
        if is_saved:
            self.add_class("saved")
        if paragraph.kind == "heading":
            self.add_class("kind-heading")
        elif paragraph.kind == "quote":
            self.add_class("kind-quote")

    def compose(self) -> ComposeResult:
        badge = "✓ " if self.is_saved else "  "
        prefix = f"{badge}[dim]{self.paragraph.index + 1}.[/dim] "
        body = self.paragraph.text
        if self.paragraph.kind == "heading":
            yield Static(f"{prefix}[bold]{body}[/bold]", classes="para-text")
        elif self.paragraph.kind == "quote":
            yield Static(f"{prefix}[italic]{body}[/italic]", classes="para-text")
        else:
            yield Static(f"{prefix}{body}", classes="para-text")

    def mark_saved(self) -> None:
        if not self.is_saved:
            self.is_saved = True
            self.add_class("saved")
            static = self.query_one(".para-text", Static)
            prefix = f"✓ [dim]{self.paragraph.index + 1}.[/dim] "
            body = self.paragraph.text
            if self.paragraph.kind == "heading":
                static.update(f"{prefix}[bold]{body}[/bold]")
            elif self.paragraph.kind == "quote":
                static.update(f"{prefix}[italic]{body}[/italic]")
            else:
                static.update(f"{prefix}{body}")


class ChapterPickerModal(ModalScreen[int | None]):
    """Modal Table of Contents for jumping between chapters."""

    BINDINGS = [Binding("escape", "dismiss_none", "Close")]

    def __init__(self, book: Book, current_index: int) -> None:
        super().__init__()
        self.book = book
        self.current_index = current_index

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Label("Table of Contents (Enter to jump, Esc to close)", classes="modal-title")
            options = [
                Option(
                    f"{ch.index + 1:02d}. {ch.title} ({len(ch.paragraphs)} paragraphs)",
                    id=str(ch.index),
                )
                for ch in self.book.chapters
            ]
            yield OptionList(*options, id="toc-list")

    def on_mount(self) -> None:
        ol = self.query_one("#toc-list", OptionList)
        ol.highlighted = self.current_index
        ol.focus()

    def action_dismiss_none(self) -> None:
        self.dismiss(None)

    @on(OptionList.OptionSelected, "#toc-list")
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id is not None:
            self.dismiss(int(event.option.id))


class ModelPickerModal(ModalScreen[str | None]):
    """Modal model selector populated live from `agy models`."""

    BINDINGS = [Binding("escape", "dismiss_none", "Close")]

    def __init__(self, current_model: str) -> None:
        super().__init__()
        self.current_model = current_model
        self._models: list[tuple[str, str]] = []

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box"):
            yield Label(f"Select Model (current: {self.current_model})", classes="modal-title")
            yield Static("Loading models from agy...", id="model-status")
            yield OptionList(id="model-list")

    def on_mount(self) -> None:
        self.run_worker(self._load_models(), exclusive=True)

    async def _load_models(self) -> None:
        models = await list_agy_models()
        if not models:
            models = [
                ("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
                ("gemini-4-neon-low", "Gemini 4 Neon (Low)"),
                ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
                ("claude-sonnet-5-5-medium", "Claude Sonnet 5.5 (Medium)"),
                ("claude-opus-5-5-medium", "Claude Opus 5.5 (Medium)"),
            ]
        self._models = models
        status = self.query_one("#model-status", Static)
        status.display = False
        ol = self.query_one("#model-list", OptionList)
        ol.clear_options()
        highlight_idx = 0
        for idx, (mid, display) in enumerate(models):
            marker = "● " if mid == self.current_model else "  "
            ol.add_option(Option(f"{marker}{display}  [{mid}]", id=mid))
            if mid == self.current_model:
                highlight_idx = idx
        ol.highlighted = highlight_idx
        ol.focus()

    def action_dismiss_none(self) -> None:
        self.dismiss(None)

    @on(OptionList.OptionSelected, "#model-list")
    def _on_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)


class SummaryModal(ModalScreen[None]):
    """Modal viewer for the live rolling book summary (summary.md)."""

    BINDINGS = [
        Binding("escape", "close", "Close"),
        Binding("s", "close", "Close"),
        Binding("q", "close", "Close"),
    ]

    def __init__(self, summary_md: str, summary_path: Path) -> None:
        super().__init__()
        self.summary_md = summary_md
        self.summary_path = summary_path

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal-box summary-modal"):
            yield Label(f"Rolling Book Memory — {self.summary_path}", classes="modal-title")
            with VerticalScroll(classes="summary-scroll"):
                yield Markdown(
                    self.summary_md
                    or "_No rolling summary yet. Read the first paragraph to start building book memory._"
                )

    def action_close(self) -> None:
        self.dismiss(None)


def render_right_pane_markdown(
    note: ParagraphNote | None,
    *,
    streaming_explanation: str | None = None,
    pending_question: str | None = None,
    streaming_answer: str | None = None,
) -> str:
    """Build the Markdown string shown in the right-hand explanation pane."""
    sections: list[str] = []

    if streaming_explanation is not None:
        sections.append(streaming_explanation or "_Thinking..._")
    elif note is not None and note.explanation:
        sections.append(note.explanation)
    else:
        sections.append("_Select a paragraph to generate its explanation._")

    qas = note.qa_pairs if note is not None else []
    if qas or pending_question is not None:
        sections.append("\n---\n### Follow-up Q&A")
        for qa in qas:
            sections.append(f"**Q: {qa.question}**\n\n{qa.answer}")
        if pending_question is not None:
            ans_text = streaming_answer if streaming_answer else "_Thinking..._"
            sections.append(f"**Q: {pending_question}**\n\n{ans_text}")

    return "\n\n".join(sections)


class BookBuddyApp(App[str | None]):
    """Split-screen EPUB reader with live agy explanations and rolling book memory."""

    CSS = """
    Screen {
        layout: vertical;
    }

    #main-split {
        height: 1fr;
    }

    #left-pane {
        width: 1fr;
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

    #book-list {
        height: 1fr;
        background: $background;
    }

    ParagraphItem {
        padding: 1 1;
        margin: 0 0 1 0;
        border-left: thick $surface-lighten-1;
        height: auto;
    }

    ParagraphItem.saved {
        border-left: thick $success-darken-1;
    }

    ParagraphItem.--highlight {
        background: $primary-darken-3;
        border-left: thick $accent;
    }

    ParagraphItem.kind-heading {
        color: $accent-lighten-1;
    }

    #status-bar {
        height: 1;
        color: $text-muted;
        padding: 0 1;
    }

    #explanation-scroll {
        height: 1fr;
        padding: 1 1;
    }

    #qa-bar {
        height: auto;
        dock: bottom;
        display: none;
        padding: 1 0 0 0;
    }

    #qa-bar.visible {
        display: block;
    }

    .modal-box {
        width: 80%;
        height: 80%;
        background: $surface;
        border: thick $primary;
        padding: 1 2;
        margin: 2 4;
    }

    .modal-title {
        text-style: bold;
        color: $accent;
        padding-bottom: 1;
    }

    .summary-scroll {
        height: 1fr;
    }
    """

    BINDINGS = [
        Binding("j", "next_paragraph", "Next", show=False),
        Binding("k", "prev_paragraph", "Prev", show=False),
        Binding("a", "ask_question", "Ask"),
        Binding("slash", "ask_question", "Ask", show=False),
        Binding("t", "open_toc", "Chapters"),
        Binding("left_square_bracket", "prev_chapter", "Prev Ch", show=False),
        Binding("right_square_bracket", "next_chapter", "Next Ch", show=False),
        Binding("m", "open_models", "Model"),
        Binding("r", "regenerate", "Regen"),
        Binding("s", "open_summary", "Summary"),
        Binding("o", "open_notes", "Open Notes"),
        Binding("b", "open_library", "Books"),
        Binding("ctrl+d", "scroll_right_down", "Scroll Down", show=False),
        Binding("ctrl+u", "scroll_right_up", "Scroll Up", show=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, book: Book, store: BookStore, config: BookBuddyConfig) -> None:
        super().__init__()
        self.book = book
        self.store = store
        self.config = config

        state = self.store.load_state()
        self.chapter_index = state.chapter_index
        self.paragraph_index = state.paragraph_index
        self.chapter_notes: dict[int, ParagraphNote] = {}

        # Async task coordination
        self._debounce_task: asyncio.Task[None] | None = None
        self._active_gen_task: asyncio.Task[None] | None = None
        self._active_gen_key: tuple[int, int] | None = None
        self._prefetch_task: asyncio.Task[None] | None = None
        self._prefetch_key: tuple[int, int] | None = None
        self._qa_busy: bool = False

    @property
    def current_chapter(self) -> Chapter:
        return self.book.chapters[self.chapter_index]

    @property
    def current_paragraph(self) -> Paragraph:
        return self.current_chapter.paragraphs[self.paragraph_index]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="main-split"):
            with Vertical(id="left-pane"):
                yield Static("", id="left-header", classes="pane-header")
                yield ListView(id="book-list")
            with Vertical(id="right-pane"):
                yield Static("", id="right-header", classes="pane-header")
                yield Static("", id="status-bar")
                with VerticalScroll(id="explanation-scroll"):
                    yield Markdown("", id="explanation-md")
                with Vertical(id="qa-bar"):
                    yield Input(
                        placeholder="Ask a follow-up question about this paragraph (Enter to send, Esc to cancel)...",
                        id="qa-input",
                    )
        yield Footer()

    def on_mount(self) -> None:
        self.title = f"BookBuddy — {self.book.title}"
        self._load_chapter(self.chapter_index, self.paragraph_index)

    def _update_headers(self) -> None:
        ch = self.current_chapter
        self.sub_title = f"{ch.title} ({self.paragraph_index + 1}/{len(ch.paragraphs)}) • {self.config.model}"
        self.query_one("#left-header", Static).update(
            f"📖 {ch.title}  [{self.chapter_index + 1}/{len(self.book.chapters)}]"
        )
        self.query_one("#right-header", Static).update(
            f"💡 Explanation • {self.config.model}"
        )

    def _set_status(self, text: str) -> None:
        self.query_one("#status-bar", Static).update(text)

    def _set_right_markdown(self, md_text: str) -> None:
        self.query_one("#explanation-md", Markdown).update(md_text)

    def _cancel_debounce(self) -> None:
        if self._debounce_task and not self._debounce_task.done():
            self._debounce_task.cancel()
        self._debounce_task = None

    def _cancel_active_gen(self) -> None:
        if self._active_gen_task and not self._active_gen_task.done():
            self._active_gen_task.cancel()
        self._active_gen_task = None
        self._active_gen_key = None

    def _cancel_prefetch(self) -> None:
        if self._prefetch_task and not self._prefetch_task.done():
            self._prefetch_task.cancel()
        self._prefetch_task = None
        self._prefetch_key = None

    def _load_chapter(self, chapter_index: int, paragraph_index: int = 0) -> None:
        self._cancel_debounce()
        self._cancel_active_gen()
        self._cancel_prefetch()

        self.chapter_index = max(0, min(chapter_index, len(self.book.chapters) - 1))
        ch = self.current_chapter
        self.paragraph_index = max(0, min(paragraph_index, len(ch.paragraphs) - 1))
        self.chapter_notes = self.store.load_chapter_notes(ch)

        lv = self.query_one("#book-list", ListView)
        lv.clear()
        for para in ch.paragraphs:
            lv.append(ParagraphItem(para, is_saved=(para.index in self.chapter_notes)))

        # Highlight target paragraph after mount/update
        def _select_initial() -> None:
            lv.index = self.paragraph_index
            lv.focus()
            self._on_paragraph_focused(self.paragraph_index)

        self.call_after_refresh(_select_initial)

    @on(ListView.Highlighted, "#book-list")
    def _on_list_highlighted(self, event: ListView.Highlighted) -> None:
        if event.item is None or not isinstance(event.item, ParagraphItem):
            return
        idx = event.item.paragraph.index
        self._on_paragraph_focused(idx)

    def _on_paragraph_focused(self, idx: int) -> None:
        self.paragraph_index = idx
        self.store.save_state(self.chapter_index, self.paragraph_index)
        self._update_headers()
        self._cancel_debounce()

        key = (self.chapter_index, idx)
        note = self.chapter_notes.get(idx)

        # Scroll right pane back to top for the newly selected paragraph
        self.query_one("#explanation-scroll", VerticalScroll).scroll_home(animate=False)

        if note is not None:
            # Saved explanation exists -> instant repopulation!
            if self._active_gen_key != key:
                self._cancel_active_gen()
            model_info = f" ({note.model})" if note.model else ""
            qa_info = f" • {len(note.qa_pairs)} Q&A" if note.qa_pairs else ""
            self._set_status(f"✓ Saved explanation{model_info}{qa_info} — press 'a' to ask a question")
            self._set_right_markdown(render_right_pane_markdown(note))
            self._maybe_start_prefetch(idx + 1)
            return

        # If this exact paragraph is already being prefetched, wait on it seamlessly
        if self._prefetch_key == key and self._prefetch_task and not self._prefetch_task.done():
            self._set_status(f"⏳ Finishing prefetched explanation ({self.config.model})...")
            self._set_right_markdown("_Finishing prefetched explanation..._")
            return

        # Otherwise cancel any stale generation and debounce a fresh one
        if self._active_gen_key != key:
            self._cancel_active_gen()

        self._set_status(f"⏳ Waiting {self.config.debounce_seconds:.1f}s before explaining...")
        self._set_right_markdown("_Preparing explanation..._")
        self._debounce_task = asyncio.create_task(self._debounced_explain(self.chapter_index, idx))

    async def _debounced_explain(self, chap_idx: int, para_idx: int) -> None:
        try:
            await asyncio.sleep(self.config.debounce_seconds)
        except asyncio.CancelledError:
            return
        if (self.chapter_index, self.paragraph_index) != (chap_idx, para_idx):
            return
        self._start_explanation(chap_idx, para_idx, force=False)

    def _start_explanation(self, chap_idx: int, para_idx: int, *, force: bool = False) -> None:
        key = (chap_idx, para_idx)
        self._cancel_active_gen()
        self._active_gen_key = key
        self._active_gen_task = asyncio.create_task(self._run_explanation(chap_idx, para_idx, force=force))

    async def _run_explanation(self, chap_idx: int, para_idx: int, *, force: bool = False) -> None:
        ch = self.book.chapters[chap_idx]
        para = ch.paragraphs[para_idx]
        prev_para = ch.paragraphs[para_idx - 1].text if para_idx > 0 else None
        model = self.config.model

        prompt = build_explain_prompt(
            config=self.config,
            book_title=self.book.title,
            author=self.book.author,
            chapter_title=ch.title,
            paragraph_index=para_idx,
            total_paragraphs=len(ch.paragraphs),
            paragraph_text=para.text,
            rolling_summary=self.store.load_summary(),
            previous_paragraph=prev_para,
        )

        is_current = lambda: (self.chapter_index, self.paragraph_index) == (chap_idx, para_idx)
        if is_current():
            self._set_status(f"✨ Streaming explanation with {model}...")
            self._set_right_markdown("_Thinking..._")

        accumulated = ""
        last_render = 0.0

        def on_delta(delta: str) -> None:
            nonlocal accumulated, last_render
            accumulated += delta
            now = time.monotonic()
            if is_current() and (now - last_render >= 0.08):
                last_render = now
                visible = visible_stream_text(accumulated)
                existing_note = self.chapter_notes.get(para_idx)
                self._set_right_markdown(
                    render_right_pane_markdown(existing_note, streaming_explanation=visible)
                )

        try:
            raw = await stream_agy(
                prompt,
                model=model,
                timeout_seconds=self.config.timeout_seconds,
                on_delta=on_delta,
            )
        except asyncio.CancelledError:
            return
        except AgyError as exc:
            if is_current():
                self._set_status(f"✗ Error ({model}) — press 'r' to retry or 'm' to switch model")
                self._set_right_markdown(f"### Error generating explanation\n\n`{exc}`\n\nPress **`r`** to retry or **`m`** to switch models.")
            return

        explanation, new_summary = split_explanation_and_summary(raw)
        existing_qas = self.chapter_notes[para_idx].qa_pairs if para_idx in self.chapter_notes else []
        note = ParagraphNote(
            paragraph_index=para_idx,
            original_text=para.text,
            explanation=explanation,
            model=model,
            qa_pairs=existing_qas,
        )
        self.store.save_paragraph_note(ch, note)
        if new_summary:
            self.store.save_summary(new_summary)

        if self.chapter_index == chap_idx:
            self.chapter_notes[para_idx] = note
            self._mark_list_item_saved(para_idx)
            if is_current():
                self._set_status(f"✓ Saved explanation ({model}) — press 'a' to ask a question")
                self._set_right_markdown(render_right_pane_markdown(note))
                # Kick off background prefetch for next paragraph now that summary.md is updated!
                self._maybe_start_prefetch(para_idx + 1)

    def _maybe_start_prefetch(self, next_para_idx: int) -> None:
        if self.config.prefetch_count <= 0:
            return
        ch = self.current_chapter
        if next_para_idx < 0 or next_para_idx >= len(ch.paragraphs):
            return
        if next_para_idx in self.chapter_notes:
            return
        key = (self.chapter_index, next_para_idx)
        if self._prefetch_key == key and self._prefetch_task and not self._prefetch_task.done():
            return
        self._cancel_prefetch()
        self._prefetch_key = key
        self._prefetch_task = asyncio.create_task(self._run_prefetch(self.chapter_index, next_para_idx))

    async def _run_prefetch(self, chap_idx: int, para_idx: int) -> None:
        ch = self.book.chapters[chap_idx]
        para = ch.paragraphs[para_idx]
        prev_para = ch.paragraphs[para_idx - 1].text if para_idx > 0 else None
        model = self.config.model

        prompt = build_explain_prompt(
            config=self.config,
            book_title=self.book.title,
            author=self.book.author,
            chapter_title=ch.title,
            paragraph_index=para_idx,
            total_paragraphs=len(ch.paragraphs),
            paragraph_text=para.text,
            rolling_summary=self.store.load_summary(),
            previous_paragraph=prev_para,
        )

        try:
            raw = await stream_agy(
                prompt,
                model=model,
                timeout_seconds=self.config.timeout_seconds,
            )
        except (asyncio.CancelledError, AgyError):
            return

        explanation, new_summary = split_explanation_and_summary(raw)
        note = ParagraphNote(
            paragraph_index=para_idx,
            original_text=para.text,
            explanation=explanation,
            model=model,
        )
        self.store.save_paragraph_note(ch, note)
        if new_summary:
            self.store.save_summary(new_summary)

        if self.chapter_index == chap_idx:
            self.chapter_notes[para_idx] = note
            self._mark_list_item_saved(para_idx)
            # If the user already moved onto this paragraph while prefetch was finishing, render it immediately!
            if self.paragraph_index == para_idx:
                self._set_status(f"✓ Saved explanation ({model}) — press 'a' to ask a question")
                self._set_right_markdown(render_right_pane_markdown(note))
                self._maybe_start_prefetch(para_idx + 1)

    def _mark_list_item_saved(self, para_idx: int) -> None:
        lv = self.query_one("#book-list", ListView)
        if 0 <= para_idx < len(lv.children):
            child = lv.children[para_idx]
            if isinstance(child, ParagraphItem):
                child.mark_saved()

    # --- Keybinding Actions ---

    def action_next_paragraph(self) -> None:
        if self._is_qa_input_focused():
            return
        lv = self.query_one("#book-list", ListView)
        if lv.index is not None and lv.index + 1 < len(self.current_chapter.paragraphs):
            lv.index += 1

    def action_prev_paragraph(self) -> None:
        if self._is_qa_input_focused():
            return
        lv = self.query_one("#book-list", ListView)
        if lv.index is not None and lv.index > 0:
            lv.index -= 1

    def action_prev_chapter(self) -> None:
        if self._is_qa_input_focused():
            return
        if self.chapter_index > 0:
            self._load_chapter(self.chapter_index - 1, 0)

    def action_next_chapter(self) -> None:
        if self._is_qa_input_focused():
            return
        if self.chapter_index + 1 < len(self.book.chapters):
            self._load_chapter(self.chapter_index + 1, 0)

    def action_scroll_right_down(self) -> None:
        self.query_one("#explanation-scroll", VerticalScroll).scroll_page_down()

    def action_scroll_right_up(self) -> None:
        self.query_one("#explanation-scroll", VerticalScroll).scroll_page_up()

    def action_regenerate(self) -> None:
        if self._is_qa_input_focused():
            return
        self._cancel_debounce()
        self._start_explanation(self.chapter_index, self.paragraph_index, force=True)

    def action_open_toc(self) -> None:
        if self._is_qa_input_focused():
            return

        def _after_toc(selected: int | None) -> None:
            if selected is not None and selected != self.chapter_index:
                self._load_chapter(selected, 0)

        self.push_screen(ChapterPickerModal(self.book, self.chapter_index), _after_toc)

    def action_open_models(self) -> None:
        if self._is_qa_input_focused():
            return

        def _after_model(selected: str | None) -> None:
            if selected:
                self.config.model = selected
                self._update_headers()
                self._set_status(f"✓ Switched model to {selected}")

        self.push_screen(ModelPickerModal(self.config.model), _after_model)

    def action_open_summary(self) -> None:
        if self._is_qa_input_focused():
            return
        self.push_screen(SummaryModal(self.store.load_summary(), self.store.summary_path))

    def action_open_notes(self) -> None:
        if self._is_qa_input_focused():
            return
        chap_file = self.store.chapter_file(self.current_chapter)
        target = chap_file if chap_file.exists() else self.store.book_dir
        try:
            subprocess.Popen(
                ["code", str(target)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._set_status(f"✓ Opened {target} in VS Code")
        except FileNotFoundError:
            self._set_status(f"Notes saved at: {target}")

    def action_open_library(self) -> None:
        if self._is_qa_input_focused():
            return
        self._cancel_debounce()
        self._cancel_active_gen()
        self._cancel_prefetch()
        self.store.save_state(self.chapter_index, self.paragraph_index)
        self.exit("library")

    # --- Follow-up Q&A ---

    def _is_qa_input_focused(self) -> bool:
        inp = self.query_one("#qa-input", Input)
        return inp.has_focus

    def action_ask_question(self) -> None:
        if self._qa_busy:
            return
        qa_bar = self.query_one("#qa-bar", Vertical)
        qa_bar.add_class("visible")
        inp = self.query_one("#qa-input", Input)
        inp.value = ""
        inp.focus()

    def on_key(self, event) -> None:
        if event.key == "escape" and self._is_qa_input_focused():
            self._hide_qa_bar()
            event.stop()

    def _hide_qa_bar(self) -> None:
        qa_bar = self.query_one("#qa-bar", Vertical)
        qa_bar.remove_class("visible")
        self.query_one("#book-list", ListView).focus()

    @on(Input.Submitted, "#qa-input")
    def _on_qa_submitted(self, event: Input.Submitted) -> None:
        question = event.value.strip()
        self._hide_qa_bar()
        if not question or self._qa_busy:
            return
        asyncio.create_task(self._run_qa(self.chapter_index, self.paragraph_index, question))

    async def _run_qa(self, chap_idx: int, para_idx: int, question: str) -> None:
        self._qa_busy = True
        ch = self.book.chapters[chap_idx]
        para = ch.paragraphs[para_idx]
        existing_note = self.chapter_notes.get(para_idx)
        model = self.config.model

        prompt = build_qa_prompt(
            config=self.config,
            book_title=self.book.title,
            author=self.book.author,
            chapter_title=ch.title,
            paragraph_text=para.text,
            explanation=existing_note.explanation if existing_note else "",
            rolling_summary=self.store.load_summary(),
            prior_qas=existing_note.qa_pairs if existing_note else [],
            question=question,
        )

        is_current = lambda: (self.chapter_index, self.paragraph_index) == (chap_idx, para_idx)
        scroll = self.query_one("#explanation-scroll", VerticalScroll)

        if is_current():
            self._set_status(f"💬 Answering your question with {model}...")
            self._set_right_markdown(
                render_right_pane_markdown(existing_note, pending_question=question, streaming_answer="")
            )
            scroll.scroll_end(animate=False)

        accumulated = ""
        last_render = 0.0

        def on_delta(delta: str) -> None:
            nonlocal accumulated, last_render
            accumulated += delta
            now = time.monotonic()
            if is_current() and (now - last_render >= 0.08):
                last_render = now
                visible = visible_stream_text(accumulated)
                self._set_right_markdown(
                    render_right_pane_markdown(
                        existing_note,
                        pending_question=question,
                        streaming_answer=visible,
                    )
                )
                scroll.scroll_end(animate=False)

        try:
            raw = await stream_agy(
                prompt,
                model=model,
                timeout_seconds=self.config.timeout_seconds,
                on_delta=on_delta,
            )
        except AgyError as exc:
            if is_current():
                self._set_status(f"✗ Q&A failed ({model}): {exc}")
            self._qa_busy = False
            return
        finally:
            self._qa_busy = False

        answer, maybe_new_summary = split_explanation_and_summary(raw)
        updated_note = self.store.add_qa(
            ch,
            para_idx,
            para.text,
            question,
            answer,
            default_explanation=existing_note.explanation if existing_note else "",
        )
        if maybe_new_summary:
            self.store.save_summary(maybe_new_summary)

        if self.chapter_index == chap_idx:
            self.chapter_notes[para_idx] = updated_note
            self._mark_list_item_saved(para_idx)
            if is_current():
                self._set_status(f"✓ Saved Q&A ({model}) — press 'a' to ask another question")
                self._set_right_markdown(render_right_pane_markdown(updated_note))
                scroll.scroll_end(animate=False)
