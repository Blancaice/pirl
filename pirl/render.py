"""Dependency-free terminal rendering: light markdown plus role styling.

Only used when stdout is a TTY (or ``FORCE_COLOR`` is set); otherwise every
helper degrades to plain text so logs and pipes stay byte-stable.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Optional, TextIO

RESET = "\x1b[0m"
CODES = {
    "bold": "1",
    "dim": "2",
    "italic": "3",
    "underline": "4",
    "gray": "90",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
}

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_QUOTE = re.compile(r"^>\s?(.*)$")
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")


def supports_color(stream: Optional[TextIO] = None) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    stream = stream if stream is not None else sys.stdout
    return bool(getattr(stream, "isatty", lambda: False)())


def paint(text: str, *styles: str, enabled: bool = True) -> str:
    if not enabled:
        return text
    prefix = "".join(f"\x1b[{CODES[style]}m" for style in styles if style in CODES)
    return f"{prefix}{text}{RESET}" if prefix else text


def _inline(text: str, enabled: bool) -> str:
    pieces = re.split(r"(`[^`]+`)", text)
    out = []
    for piece in pieces:
        if len(piece) >= 2 and piece.startswith("`") and piece.endswith("`"):
            out.append(paint(piece[1:-1], "yellow", enabled=enabled))
            continue
        piece = re.sub(
            r"\*\*(.+?)\*\*", lambda m: paint(m.group(1), "bold", enabled=enabled), piece
        )
        piece = re.sub(
            r"(?<!\*)\*([^*\n]+)\*(?!\*)",
            lambda m: paint(m.group(1), "italic", enabled=enabled),
            piece,
        )
        piece = re.sub(
            r"\[([^\]]+)\]\(([^)]+)\)",
            lambda m: f"{m.group(1)} {paint(m.group(2), 'gray', enabled=enabled)}",
            piece,
        )
        out.append(piece)
    return "".join(out)


class MarkdownRenderer:
    """Line-buffered markdown for streamed model output."""

    def __init__(self, out: Optional[TextIO] = None, *, color: Optional[bool] = None) -> None:
        self.out = out if out is not None else sys.stdout
        self.color = supports_color(self.out) if color is None else color
        self._buffer = ""
        self._fence = False

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self._write(self._format(line) + "\n")

    def flush(self) -> None:
        if self._buffer:
            self._write(self._format(self._buffer))
            self._buffer = ""
        self.out.flush()

    # -- internals ----------------------------------------------------

    def _write(self, text: str) -> None:
        self.out.write(text)

    def _format(self, line: str) -> str:
        if not self.color:
            return line
        if line.strip().startswith("```"):
            opening = not self._fence
            self._fence = not self._fence
            label = line.strip()[3:].strip()
            glyph = "╭─" if opening else "╰─"
            return paint(f"  {glyph} {label}".rstrip(), "gray")
        if self._fence:
            return paint(f"  │ {line}", "gray")

        heading = _HEADING.match(line)
        if heading:
            return paint("▌ ", "gray") + paint(heading.group(2), "bold", "cyan")
        bullet = _BULLET.match(line)
        if bullet:
            return f"{bullet.group(1)}{paint('•', 'cyan')} {_inline(bullet.group(2), True)}"
        quote = _QUOTE.match(line)
        if quote:
            return paint("│ ", "gray") + paint(_inline(quote.group(1), True), "dim")
        if _RULE.match(line):
            return paint("─" * 40, "gray")
        return _inline(line, True)


def thinking_prefix(*, enabled: bool = True) -> str:
    return paint("  ⋯ ", "gray", enabled=enabled)


def thinking_text(text: str, *, enabled: bool = True) -> str:
    return paint(text, "gray", "italic", enabled=enabled)


def tool_line(name: str, arguments: str, *, enabled: bool = True) -> str:
    args = " ".join(arguments.split())
    if len(args) > 120:
        args = args[:117] + "..."
    return (
        f"  {paint('⏺', 'cyan', 'bold', enabled=enabled)} "
        f"{paint(name, 'cyan', 'bold', enabled=enabled)} "
        f"{paint(args, 'gray', enabled=enabled)}"
    )


def result_line(ok: bool, preview: str, *, enabled: bool = True) -> str:
    mark = paint("✓", "green", enabled=enabled) if ok else paint("✗", "red", enabled=enabled)
    return f"  {paint('⎿', 'gray', enabled=enabled)} {mark} {paint(preview, 'gray', enabled=enabled)}"


def finish_line(arguments: str, *, enabled: bool = True) -> str:
    return f"  {paint('⏺', 'cyan', 'bold', enabled=enabled)} {paint('finish', 'cyan', 'bold', enabled=enabled)} {paint(arguments, 'gray', enabled=enabled)}"


def status_line(text: str, *, enabled: bool = True) -> str:
    return paint(text, "dim", enabled=enabled)
