"""Async agy CLI streaming client, prompt builders, and rolling-summary splitter."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Callable

from bookbuddy.config import BookBuddyConfig
from bookbuddy.store import QAPair

SUMMARY_DELIMITER = "---ROLLING_SUMMARY---"
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class AgyError(RuntimeError):
    """Raised when an agy subprocess fails or times out."""


def visible_stream_text(accumulated: str) -> str:
    """Return the portion of streamed text before the hidden rolling summary delimiter.

    Also strips any partial prefix of SUMMARY_DELIMITER at the very end so the
    delimiter never flickers in the UI while streaming.
    """
    idx = accumulated.find(SUMMARY_DELIMITER)
    if idx != -1:
        return accumulated[:idx].rstrip()

    # Check if the tail is a partial prefix of SUMMARY_DELIMITER (e.g. "---ROLL")
    max_check = min(len(accumulated), len(SUMMARY_DELIMITER) - 1)
    for prefix_len in range(max_check, 0, -1):
        if accumulated.endswith(SUMMARY_DELIMITER[:prefix_len]):
            return accumulated[:-prefix_len].rstrip()
    return accumulated


def split_explanation_and_summary(raw_text: str) -> tuple[str, str | None]:
    """Split raw LLM output into (visible_text, rolling_summary_or_None)."""
    if SUMMARY_DELIMITER not in raw_text:
        return raw_text.strip(), None
    visible, summary = raw_text.split(SUMMARY_DELIMITER, 1)
    return visible.strip(), (summary.strip() or None)


def build_explain_prompt(
    *,
    config: BookBuddyConfig,
    book_title: str,
    author: str,
    chapter_title: str,
    paragraph_index: int,
    total_paragraphs: int,
    paragraph_text: str,
    rolling_summary: str,
    previous_paragraph: str | None = None,
) -> str:
    """Construct the full prompt for explaining a paragraph and updating rolling memory."""
    parts = [config.explain_prompt.strip(), ""]
    parts.append(f"Book: {book_title} by {author}")
    parts.append(f"Chapter: {chapter_title}")
    parts.append(f"Position: Paragraph {paragraph_index + 1} of {total_paragraphs}")
    parts.append("")

    if rolling_summary.strip():
        parts.append("=== ROLLING BOOK SUMMARY SO FAR ===")
        parts.append(rolling_summary.strip())
        parts.append("")
    else:
        parts.append("=== ROLLING BOOK SUMMARY SO FAR ===")
        parts.append("(Beginning of book — no prior summary yet.)")
        parts.append("")

    if previous_paragraph:
        parts.append("=== IMMEDIATELY PRECEDING PARAGRAPH (for flow only, do NOT re-explain) ===")
        parts.append(previous_paragraph.strip())
        parts.append("")

    parts.append("=== CURRENT PARAGRAPH TO EXPLAIN ===")
    parts.append(paragraph_text.strip())
    return "\n".join(parts)


def build_qa_prompt(
    *,
    config: BookBuddyConfig,
    book_title: str,
    author: str,
    chapter_title: str,
    paragraph_text: str,
    explanation: str,
    rolling_summary: str,
    prior_qas: list[QAPair],
    question: str,
) -> str:
    """Construct the full prompt for answering a follow-up question on a paragraph."""
    parts = [config.qa_prompt.strip(), ""]
    parts.append(f"Book: {book_title} by {author}")
    parts.append(f"Chapter: {chapter_title}")
    parts.append("")

    if rolling_summary.strip():
        parts.append("=== ROLLING BOOK SUMMARY SO FAR ===")
        parts.append(rolling_summary.strip())
        parts.append("")

    parts.append("=== PARAGRAPH ===")
    parts.append(paragraph_text.strip())
    parts.append("")

    if explanation.strip():
        parts.append("=== EXPLANATION ALREADY SHOWN TO READER ===")
        parts.append(explanation.strip())
        parts.append("")

    if prior_qas:
        parts.append("=== PRIOR FOLLOW-UP Q&A ON THIS PARAGRAPH ===")
        for qa in prior_qas:
            parts.append(f"Q: {qa.question}")
            parts.append(f"A: {qa.answer}")
            parts.append("")

    parts.append("=== READER'S NEW QUESTION / COMMENT ===")
    parts.append(question.strip())
    return "\n".join(parts)


async def stream_agy(
    prompt: str,
    *,
    model: str,
    timeout_seconds: int = 90,
    on_delta: Callable[[str], None] | None = None,
) -> str:
    """Invoke `agy` in print stream-json mode and stream agent_response text deltas."""
    cmd = [
        "agy",
        "--model",
        model,
        "--disable-slash-commands",
        "--output-format",
        "stream-json",
        "-p",
        prompt,
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=10 * 1024 * 1024,  # 10 MB line buffer
    )

    chunks: list[str] = []
    final_response: str | None = None
    error_message: str | None = None

    async def _read_stdout() -> None:
        nonlocal final_response, error_message
        assert proc.stdout is not None
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue

            ev_type = event.get("event")
            if ev_type == "step_update":
                su = event.get("step_update") or {}
                if su.get("step_type") == "agent_response":
                    delta = su.get("text_delta")
                    if delta:
                        chunks.append(delta)
                        if on_delta is not None:
                            on_delta(delta)
            elif ev_type == "result":
                res = event.get("result") or {}
                status = res.get("status")
                if status == "SUCCESS":
                    resp = res.get("response")
                    if isinstance(resp, str) and resp:
                        final_response = resp
                else:
                    error_message = str(res.get("error") or res.get("response") or f"agy status: {status}")

    try:
        await asyncio.wait_for(_read_stdout(), timeout=timeout_seconds)
        await asyncio.wait_for(proc.wait(), timeout=10)
    except asyncio.TimeoutError as exc:
        _terminate_process(proc)
        raise AgyError(f"agy timed out after {timeout_seconds}s (model={model})") from exc
    except asyncio.CancelledError:
        _terminate_process(proc)
        raise

    if error_message:
        raise AgyError(error_message)

    if proc.returncode != 0:
        stderr_text = ""
        if proc.stderr is not None:
            stderr_text = (await proc.stderr.read()).decode("utf-8", errors="replace").strip()
        raise AgyError(stderr_text or f"agy exited with status {proc.returncode}")

    result = final_response if final_response is not None else "".join(chunks)
    if not result.strip():
        raise AgyError("agy returned an empty response.")
    return result


def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass


def parse_agy_models_output(output: str) -> list[tuple[str, str]]:
    """Parse `agy models` stdout into [(model_id, display_name), ...]."""
    models: list[tuple[str, str]] = []
    cleaned = ANSI_ESCAPE_RE.sub("", output)
    for raw_line in cleaned.splitlines():
        # Strip carriage-return spinner fragments if present
        line = raw_line.split("\r")[-1].strip()
        if not line or line.startswith("Fetching") or " " not in line:
            continue
        parts = re.split(r"\s{2,}", line, maxsplit=1)
        if len(parts) == 2:
            model_id, display_name = parts[0].strip(), parts[1].strip()
            if model_id and re.match(r"^[a-z0-9][a-z0-9._-]*$", model_id):
                models.append((model_id, display_name))
    return models


async def list_agy_models(timeout_seconds: int = 15) -> list[tuple[str, str]]:
    """Query `agy models` and return available (model_id, display_name) pairs."""
    proc = await asyncio.create_subprocess_exec(
        "agy",
        "models",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except asyncio.TimeoutError:
        _terminate_process(proc)
        return []
    return parse_agy_models_output(stdout.decode("utf-8", errors="replace"))
