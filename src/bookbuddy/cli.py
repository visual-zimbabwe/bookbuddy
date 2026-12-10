"""CLI entry point for BookBuddy."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bookbuddy import __version__
from bookbuddy.config import GLOBAL_CONFIG_PATH, ensure_global_config, load_config
from bookbuddy.epub_parser import parse_epub
from bookbuddy.library_tui import BookLibraryApp
from bookbuddy.store import BookStore
from bookbuddy.tui import BookBuddyApp


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bookbuddy",
        description="Split-screen terminal EPUB reader powered by agy with rolling book memory and Markdown notes.",
    )
    parser.add_argument(
        "epub",
        nargs="?",
        help="Path to the .epub book file to read (omit to open the BookBuddy Library)",
    )
    parser.add_argument("-m", "--model", help="Override agy model (default: gemini-4-neon-medium)")
    parser.add_argument("--notes-dir", help="Override root directory for saved Markdown notes")
    parser.add_argument("--no-prefetch", action="store_true", help="Disable background prefetching of the next paragraph")
    parser.add_argument("--show-config", action="store_true", help="Print the global config file path and exit")
    parser.add_argument("-v", "--version", action="version", version=f"bookbuddy {__version__}")
    return parser


def _open_epub_in_reader(epub_path: Path, cli_overrides: dict) -> tuple[int, str | None]:
    """Parse an EPUB, ensure its local copy in notes_dir, and run the split-screen reader."""
    if not epub_path.exists():
        print(f"Error: EPUB file not found: {epub_path}", file=sys.stderr)
        return 1, None
    if epub_path.suffix.lower() != ".epub":
        print(f"Error: BookBuddy v1 supports .epub files only (got: {epub_path.name})", file=sys.stderr)
        return 1, None

    try:
        book = parse_epub(epub_path)
    except Exception as exc:
        print(f"Error parsing EPUB: {exc}", file=sys.stderr)
        return 1, None

    base_cfg = load_config(cli_overrides=cli_overrides)
    book_notes_dir = base_cfg.notes_dir / book.slug
    config = load_config(book_notes_dir=book_notes_dir, cli_overrides=cli_overrides)

    store = BookStore(book, config.notes_dir)
    store.ensure_local_epub()
    app = BookBuddyApp(book, store, config)
    nav = app.run()
    return 0, nav


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.show_config:
        cfg_path = ensure_global_config(GLOBAL_CONFIG_PATH)
        print(cfg_path)
        return 0

    cli_overrides: dict = {}
    if args.model:
        cli_overrides["model"] = args.model
    if args.notes_dir:
        cli_overrides["notes_dir"] = args.notes_dir
    if args.no_prefetch:
        cli_overrides["prefetch_count"] = 0

    next_epub: Path | None = Path(args.epub).expanduser() if args.epub else None

    while True:
        if next_epub is None:
            base_cfg = load_config(cli_overrides=cli_overrides)
            library_app = BookLibraryApp(base_cfg)
            selected = library_app.run()
            if selected is None:
                return 0
            next_epub = selected

        exit_code, nav = _open_epub_in_reader(next_epub, cli_overrides)
        if exit_code != 0:
            return exit_code
        if nav == "library":
            next_epub = None
            continue
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
