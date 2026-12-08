"""Configuration management for BookBuddy (global + per-book overrides)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w

DEFAULT_MODEL = "gemini-4-neon-medium"
DEFAULT_NOTES_DIR = Path.home() / "Books" / "notes"
GLOBAL_CONFIG_PATH = Path.home() / ".config" / "bookbuddy" / "config.toml"
DEFAULT_DEBOUNCE_SECONDS = 0.4
DEFAULT_PREFETCH_COUNT = 1
DEFAULT_TIMEOUT_SECONDS = 90

DEFAULT_EXPLAIN_PROMPT = """\
You are BookBuddy, a warm, crystal-clear reading companion helping the user read a book paragraph by paragraph.
IMPORTANT: Do NOT call any tools, do NOT read or write files, and do NOT run commands. Respond with Markdown text only.

Your job for the current paragraph:
1. Write `### Line-by-Line Breakdown`: Explain EVERY sentence in the paragraph in plain, everyday 8th-grade layman terms. Keep it engaging, concrete, and jargon-free.
2. Write `### Real-World Example`: Give ONE vivid, memorable real-world example or story in the style of Robert Greene's *The 48 Laws of Power* (historical, modern politics/business, or everyday human dynamics) that illustrates the exact idea in this paragraph so it sticks.
3. Write `### Key Takeaway`: One punchy, memorable sentence summarizing the paragraph.

After the Key Takeaway, output a line containing ONLY:
---ROLLING_SUMMARY---
Then write an updated, concise rolling summary of the book so far (target 250-400 words max) using these short sections:
- **Book Arc So Far**: Core thesis and major ideas covered up to this point.
- **Current Chapter Progress**: What this chapter is arguing and where we are in it.
- **Key Concepts & Reader Notes**: Important terms, examples, or insights from any reader Q&As.
- **Last Paragraph Lead-in**: 1-2 sentences capturing what this paragraph just established so the next paragraph connects smoothly.
"""

DEFAULT_QA_PROMPT = """\
You are BookBuddy, a warm, crystal-clear reading companion answering the reader's follow-up question about a paragraph they are reading.
IMPORTANT: Do NOT call any tools, do NOT read or write files, and do NOT run commands. Respond with Markdown text only.

Answer the reader's question directly in clear 8th-grade layman terms, using a concrete real-world example or analogy if it helps clarify. Keep it focused and conversational.

If (and only if) this question or answer introduces an important insight, clarification, or reader note worth remembering for future paragraphs, end your response with a line containing ONLY:
---ROLLING_SUMMARY---
followed by the updated concise rolling summary (250-400 words max) incorporating that insight. Otherwise, do NOT include that marker.
"""


@dataclass
class BookBuddyConfig:
    model: str = DEFAULT_MODEL
    notes_dir: Path = field(default_factory=lambda: DEFAULT_NOTES_DIR)
    debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS
    prefetch_count: int = DEFAULT_PREFETCH_COUNT
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    explain_prompt: str = DEFAULT_EXPLAIN_PROMPT
    qa_prompt: str = DEFAULT_QA_PROMPT

    def to_toml_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "notes_dir": str(self.notes_dir),
            "debounce_seconds": self.debounce_seconds,
            "prefetch_count": self.prefetch_count,
            "timeout_seconds": self.timeout_seconds,
            "explain_prompt": self.explain_prompt,
            "qa_prompt": self.qa_prompt,
        }


def ensure_global_config(config_path: Path = GLOBAL_CONFIG_PATH) -> Path:
    """Create the global config file with defaults if it does not exist."""
    if not config_path.exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        defaults = BookBuddyConfig()
        data = {
            "model": defaults.model,
            "notes_dir": str(defaults.notes_dir),
            "debounce_seconds": defaults.debounce_seconds,
            "prefetch_count": defaults.prefetch_count,
            "timeout_seconds": defaults.timeout_seconds,
        }
        header = (
            "# BookBuddy global configuration\n"
            "# Optional keys you can also customize here or per-book in\n"
            "# ~/Books/notes/<book-slug>/config.toml:\n"
            "#   explain_prompt = \"\"\"...\"\"\"\n"
            "#   qa_prompt = \"\"\"...\"\"\"\n\n"
        )
        config_path.write_text(header + tomli_w.dumps(data), encoding="utf-8")
    return config_path


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def _apply_dict(cfg: BookBuddyConfig, data: dict[str, Any]) -> None:
    if "model" in data and data["model"]:
        cfg.model = str(data["model"])
    if "notes_dir" in data and data["notes_dir"]:
        cfg.notes_dir = Path(str(data["notes_dir"])).expanduser()
    if "debounce_seconds" in data and data["debounce_seconds"] is not None:
        cfg.debounce_seconds = float(data["debounce_seconds"])
    if "prefetch_count" in data and data["prefetch_count"] is not None:
        cfg.prefetch_count = max(0, int(data["prefetch_count"]))
    if "timeout_seconds" in data and data["timeout_seconds"] is not None:
        cfg.timeout_seconds = max(10, int(data["timeout_seconds"]))
    if "explain_prompt" in data and data["explain_prompt"]:
        cfg.explain_prompt = str(data["explain_prompt"])
    if "qa_prompt" in data and data["qa_prompt"]:
        cfg.qa_prompt = str(data["qa_prompt"])


def load_config(
    *,
    global_config_path: Path = GLOBAL_CONFIG_PATH,
    book_notes_dir: Path | None = None,
    cli_overrides: dict[str, Any] | None = None,
    create_if_missing: bool = True,
) -> BookBuddyConfig:
    """Load merged config: defaults -> global -> per-book -> CLI overrides."""
    if create_if_missing:
        ensure_global_config(global_config_path)

    cfg = BookBuddyConfig()
    _apply_dict(cfg, _read_toml(global_config_path))

    if book_notes_dir is not None:
        book_cfg_path = book_notes_dir / "config.toml"
        _apply_dict(cfg, _read_toml(book_cfg_path))

    if cli_overrides:
        _apply_dict(cfg, cli_overrides)

    return cfg
