"""Terminal output: plain ANSI and Unicode marks, no third-party packages."""

from __future__ import annotations

import os
import re
import shutil
import sys

_CODES = {
    "bold": "1", "dim": "2", "red": "31", "green": "32",
    "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36",
}
_MARKS = {
    "ok": ("✓", "green"),
    "fail": ("✗", "red"),
    "warn": ("!", "yellow"),
    "skip": ("–", "dim"),
    "info": ("·", "blue"),
    "run": ("▸", "cyan"),
}
_ANSI = re.compile(r"\033\[[0-9;]*m")

_color = sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def set_color(enabled: bool) -> None:
    global _color
    _color = enabled


def color_enabled() -> bool:
    return _color


def style(text: str, *names: str) -> str:
    if not _color or not names:
        return text
    return "\033[" + ";".join(_CODES[n] for n in names) + "m" + text + "\033[0m"


def width() -> int:
    return min(shutil.get_terminal_size((100, 24)).columns, 100)


def banner(title: str, subtitle: str) -> None:
    print()
    print(style("▌ " + title, "bold", "cyan"))
    print("  " + style(subtitle, "dim"))


def section(title: str) -> None:
    rule = "─" * max(4, width() - len(title) - 4)
    print()
    print(style(f"── {title} ", "bold") + style(rule, "dim"))


def line(kind: str, text: str, detail: str = "") -> None:
    mark, color = _MARKS[kind]
    out = f"  {style(mark, color)} {text}"
    if detail:
        out += "  " + style(detail, "dim")
    print(out)


def note(text: str) -> None:
    print("    " + style(text, "dim"))


def plain(text: str = "") -> None:
    print(text)


def error(text: str) -> None:
    print(style("error: ", "red", "bold") + text, file=sys.stderr)


def table(rows: list[list[str]], headers: list[str] | None = None, indent: int = 2) -> None:
    """Print aligned columns. Cells may already contain colour codes."""
    all_rows = ([headers] if headers else []) + rows
    if not all_rows:
        return
    widths = [0] * max(len(r) for r in all_rows)
    for row in all_rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(_ANSI.sub("", cell)))
    pad = " " * indent
    for n, row in enumerate(all_rows):
        cells = []
        for i, cell in enumerate(row):
            fill = " " * (widths[i] - len(_ANSI.sub("", cell)))
            cells.append(cell + fill)
        text = "  ".join(cells).rstrip()
        if headers and n == 0:
            text = style(_ANSI.sub("", text), "dim")
        print(pad + text)
