# BookBuddy

BookBuddy is a split-screen terminal EPUB reader built with Textual and powered by the `agy` CLI. As you move through a book paragraph by paragraph, it streams plain-language explanations, real-world examples, and key takeaways alongside the original text while maintaining a rolling summary of the book and saving all notes as plain Markdown.

## Technical Nuggets to Know Before Installing

- **Requires `agy` CLI on `PATH`**: BookBuddy does not call LLM APIs directly or manage API keys. It invokes `agy --model <model> --disable-slash-commands --output-format stream-json -p <prompt>` for streaming explanations and `agy models` for the interactive model picker. Ensure `agy` is installed and authenticated before running BookBuddy.
- **DRM-free `.epub` files only**: Version 1 supports `.epub` files exclusively. Chapters are extracted in EPUB spine order using `ebooklib` and `BeautifulSoup` (`h1`-`h4`, `p`, `blockquote`, `li`), stripping `script`, `style`, `nav`, and `aside` tags.
- **Markdown-only local storage (no database)**: Reading state, rolling memory, and chapter notes are stored as human-readable files under `~/Books/notes/<book-slug>/` using atomic file writes. Chapter notes use embedded HTML comment markers (`<!-- bookbuddy:paragraph:N -->`, `<!-- bookbuddy:explanation:start -->`, `<!-- bookbuddy:qa:start -->`) so BookBuddy can reload saved notes and Q&A threads cleanly. Avoid deleting those comment markers if you edit chapter Markdown files manually.
- **Rolling book memory**: Each explanation prompt asks the model to append an updated 250-400 word rolling summary after a `---ROLLING_SUMMARY---` delimiter. BookBuddy strips this delimiter and everything after it from the live stream so it never appears in the UI, then writes the updated summary to `summary.md` to feed context into subsequent paragraphs and follow-up Q&A.
- **Debouncing and background prefetching**: Moving between paragraphs waits `0.4s` (`debounce_seconds`) before invoking `agy` so rapid scrolling does not trigger wasted calls. Once a paragraph finishes and updates `summary.md`, BookBuddy prefetches the next paragraph in the background (`prefetch_count = 1`) so advancing feels instant. Pass `--no-prefetch` or set `prefetch_count = 0` to disable prefetching.
- **Layered configuration**: Settings resolve in order: built-in defaults -> global `~/.config/bookbuddy/config.toml` -> per-book `~/Books/notes/<book-slug>/config.toml` -> CLI flags. Both `explain_prompt` and `qa_prompt` can be customized globally or per book.
- **Default model and timeouts**: Defaults to `gemini-4-neon-medium` with a `90s` subprocess timeout (`timeout_seconds`, minimum `10s`). You can switch models live inside the TUI with `m`.
- **Optional VS Code integration**: Pressing `o` opens the current chapter's Markdown note file (or book notes directory) via `code <path>`. If `code` is not on `PATH`, BookBuddy falls back to showing the file path in the status bar.

## Prerequisites

- Python `>=3.11`
- [`uv`](https://docs.astral.sh/uv/) (recommended for dependency management and global CLI installation)
- `agy` CLI installed, authenticated, and available on `PATH`

## Setup on a New Machine

1. Clone the repository:

```bash
git clone https://github.com/visual-zimbabwe/bookbuddy.git
cd bookbuddy
```

2. Install `bookbuddy` globally on your `PATH` using `uv`:

```bash
# Editable install (picks up local source changes immediately)
uv tool install -e .

# Or standard install
uv tool install .
```

Make sure `~/.local/bin` is on your `PATH`, then verify the installation:

```bash
bookbuddy --version
bookbuddy --show-config
```

Alternatively, run without a global tool install:

```bash
uv sync
uv run bookbuddy /path/to/book.epub
```

## Usage Examples

Open an EPUB book (resumes automatically at your last saved chapter and paragraph):

```bash
bookbuddy ~/Books/the-deficit-myth.epub
```

Override the `agy` model for a session:

```bash
bookbuddy ~/Books/the-deficit-myth.epub -m claude-sonnet-5-5-medium
```

Store notes in a custom directory and disable background prefetching:

```bash
bookbuddy ~/Books/the-deficit-myth.epub --notes-dir ~/Documents/reading-notes --no-prefetch
```

Create (if missing) and print the global configuration file path:

```bash
bookbuddy --show-config
```

## Keyboard Shortcuts

| Key | Action |
| --- | --- |
| `j` / `Down` | Next paragraph |
| `k` / `Up` | Previous paragraph |
| `[` / `]` | Previous / next chapter |
| `t` | Open Table of Contents modal |
| `a` or `/` | Ask a follow-up question about the current paragraph (`Enter` to send, `Esc` to cancel) |
| `Ctrl+d` / `Ctrl+u` | Scroll the explanation pane down / up |
| `r` | Regenerate explanation for the current paragraph |
| `m` | Open live model picker (populated from `agy models`) |
| `s` | View the rolling book summary (`summary.md`) |
| `o` | Open current chapter notes in VS Code (`code`) |
| `q` | Quit |

## Configuration

Running `bookbuddy` (or `bookbuddy --show-config`) creates `~/.config/bookbuddy/config.toml` if it does not exist:

```toml
model = "gemini-4-neon-medium"
notes_dir = "/home/<user>/Books/notes"
debounce_seconds = 0.4
prefetch_count = 1
timeout_seconds = 90
```

You can also set `explain_prompt` and `qa_prompt` in the global config or create a per-book override file at `~/Books/notes/<book-slug>/config.toml`.

## Saved Notes Layout

For each book, BookBuddy creates:

```text
~/Books/notes/<book-slug>/
├── state.json                  # Last chapter/paragraph index and metadata
├── summary.md                  # Live rolling book memory
├── config.toml                 # Optional per-book config overrides
└── chapters/
    ├── 001-introduction.md     # Original paragraphs, explanations, and Q&A
    └── 002-chapter-one.md
```

## Development and Testing

Install development dependencies and run the test suite:

```bash
uv sync --extra dev
uv run pytest
```
