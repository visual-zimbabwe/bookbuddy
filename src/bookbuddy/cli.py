"""CLI entry point for BookBuddy."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bookbuddy import __version__
from bookbuddy.config import GLOBAL_CONFIG_PATH, ensure_global_config, load_config
from bookbuddy.epub_parser import parse_epub
from bookbuddy.store import BookStore
from bookbuddy.tui import BookBuddyApp


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bookbuddy",
        description="Split-screen terminal EPUB reader powered by agy with rolling book memory and Markdown notes.",
    )
    parser.add_argument("epub", nargs="?", help="Path to the .epub book file to read")
    parser.add_argument("-m", "--model", help="Override agy model (default: gemini-4-neon-medium)")
    parser.add_argument("--notes-dir", help="Override root directory for saved Markdown notes")
    parser.add_argument("--no-prefetch", action="store_true", help="Disable background prefetching of the next paragraph")
    parser.add_argument("--show-config", action="store_true", help="Print the global config file path and exit")
    parser.add_argument("-v", "--version", action="version", version=f"bookbuddy {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.show_config:
        cfg_path = ensure_global_config(GLOBAL_CONFIG_PATH)
        print(cfg_path)
        return 0

    if not args.epub:
        parser.print_help()
        return 1

    epub_path = Path(args.epub).expanduser()
    if not epub_path.exists():
        print(f"Error: EPUB file not found: {epub_path}", file=sys.stderr)
        return 1
    if epub_path.suffix.lower() != ".epub":
        print(f"Error: BookBuddy v1 supports .epub files only (got: {epub_path.name})", file=sys.stderr)
        return 1

    try:
        book = parse_epub(epub_path)
    except Exception as exc:
        print(f"Error parsing EPUB: {exc}", file=sys.stderr)
        return 1

    # Load base config first to determine notes_dir, then reload with per-book overrides
    cli_overrides: dict = {}
    if args.model:
        cli_overrides["model"] = args.model
    if args.notes_dir:
        cli_overrides["notes_dir"] = args.notes_dir
    if args.no_prefetch:
        cli_overrides["prefetch_count"] = 0

    base_cfg = load_config(cli_overrides=cli_overrides)
    book_notes_dir = base_cfg.notes_dir / book.slug
    config = load_config(book_notes_dir=book_notes_dir, cli_overrides=cli_overrides)

    store = BookStore(book, config.notes_dir)
    app = BookBuddyApp(book, store, config)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
