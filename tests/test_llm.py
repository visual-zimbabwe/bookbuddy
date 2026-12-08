"""Tests for LLM helpers: rolling summary splitting, stream hiding, and model parsing."""

from bookbuddy.llm import (
    SUMMARY_DELIMITER,
    parse_agy_models_output,
    split_explanation_and_summary,
    visible_stream_text,
)


def test_split_explanation_and_summary() -> None:
    raw = f"### Line-by-Line Breakdown\nHello.\n\n{SUMMARY_DELIMITER}\n- **Book Arc**: Start."
    expl, summary = split_explanation_and_summary(raw)
    assert expl == "### Line-by-Line Breakdown\nHello."
    assert summary == "- **Book Arc**: Start."

    expl2, summary2 = split_explanation_and_summary("Just an answer without summary.")
    assert expl2 == "Just an answer without summary."
    assert summary2 is None


def test_visible_stream_text_hides_delimiter_and_partial_prefix() -> None:
    assert visible_stream_text("Hello world\n---ROLLING") == "Hello world"
    assert visible_stream_text(f"Hello world\n{SUMMARY_DELIMITER}\nSecret summary") == "Hello world"
    assert visible_stream_text("Hello world") == "Hello world"


def test_parse_agy_models_output() -> None:
    sample = (
        "\r⠋ Fetching available models...\r"
        "gemini-4-neon-medium           Gemini 4 Neon (Medium)\n"
        "gemini-4-neon-high             Gemini 4 Neon (High)\n"
        "claude-sonnet-5-5-medium       Claude Sonnet 5.5 (Medium)\n"
    )
    models = parse_agy_models_output(sample)
    assert models == [
        ("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
        ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
        ("claude-sonnet-5-5-medium", "Claude Sonnet 5.5 (Medium)"),
    ]
