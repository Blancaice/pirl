"""Small deterministic policy helpers."""

from pirl.agent_policy import result_preview
from pirl.tools import ToolResult


def test_result_preview_empty_result_is_empty():
    assert result_preview(ToolResult("", "")) == ""


def test_result_preview_ignores_exit_only_output():
    assert result_preview(ToolResult("", "[exit 1]")) == ""


def test_result_preview_keeps_last_content_line():
    assert result_preview(ToolResult("first\nsecond", "")) == "second"
