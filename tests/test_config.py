"""Tests for global and per-book configuration loading."""

from pathlib import Path

from bookbuddy.config import DEFAULT_MODEL, load_config


def test_default_config_creation_and_precedence(tmp_path: Path) -> None:
    global_cfg = tmp_path / "global" / "config.toml"
    book_dir = tmp_path / "notes" / "my-book"
    book_dir.mkdir(parents=True)

    # First load creates global config with gemini-4-neon-medium
    cfg = load_config(global_config_path=global_cfg)
    assert global_cfg.exists()
    assert cfg.model == DEFAULT_MODEL == "gemini-4-neon-medium"
    assert cfg.debounce_seconds == 0.4
    assert cfg.prefetch_count == 1

    # Per-book config overrides global
    (book_dir / "config.toml").write_text(
        'model = "claude-sonnet-5-5-medium"\nprefetch_count = 0\n',
        encoding="utf-8",
    )
    cfg2 = load_config(global_config_path=global_cfg, book_notes_dir=book_dir)
    assert cfg2.model == "claude-sonnet-5-5-medium"
    assert cfg2.prefetch_count == 0

    # CLI override wins over per-book
    cfg3 = load_config(
        global_config_path=global_cfg,
        book_notes_dir=book_dir,
        cli_overrides={"model": "gemini-4-neon-high"},
    )
    assert cfg3.model == "gemini-4-neon-high"
