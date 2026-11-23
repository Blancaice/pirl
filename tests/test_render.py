"""Terminal rendering: markdown formatting and role styling."""

import io

from pirl.render import (
    MarkdownRenderer,
    paint,
    result_line,
    supports_color,
    tool_line,
)


def test_plain_mode_passes_text_through(tmp_path):
    out = io.StringIO()
    renderer = MarkdownRenderer(out, color=False)
    renderer.feed("# Title\n- item with `code`\n")
    renderer.feed("tail")
    renderer.flush()
    assert out.getvalue() == "# Title\n- item with `code`\ntail"


def test_markdown_renders_headings_bullets_and_code():
    out = io.StringIO()
    renderer = MarkdownRenderer(out, color=True)
    renderer.feed("# Title\n- item with `code` and **bold**\n")
    renderer.feed("```python\nprint(1)\n```\n")
    renderer.flush()
    text = out.getvalue()
    assert "Title" in text and "# Title" not in text
    assert "•" in text and "item with" in text
    assert "code" in text and "bold" in text
    assert "print(1)" in text and "│" in text
    assert "\x1b[" in text


def test_tool_and_result_lines_carry_the_role():
    assert "bash" in tool_line("bash", "ls -la", enabled=False)
    assert "1 failed" in result_line(False, "1 failed", enabled=False)
    assert "✓" in result_line(True, "4 passed", enabled=False)
    assert "\x1b[" in tool_line("bash", "ls", enabled=True)
    assert paint("x", "red", enabled=False) == "x"


def test_supports_color_respects_no_color(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    assert supports_color() is False
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert supports_color() is True
