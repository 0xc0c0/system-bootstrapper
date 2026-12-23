"""Small helpers shared by the CLI pieces."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*(\|\s*q\s*)?\}\}")


class UserError(Exception):
    """A problem to show the user as one line, without a traceback."""


def tool_env() -> dict[str, str]:
    """Environment for helper commands: the user's own, with ~/.local/bin first on PATH."""
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local/bin")
    parts = env.get("PATH", "/usr/local/bin:/usr/bin:/bin").split(":")
    if local_bin not in parts:
        env["PATH"] = ":".join([local_bin, *parts])
    return env


def sh(command: str, timeout: float = 30, sudo: bool = False) -> tuple[int, str, str]:
    """Run a shell snippet quietly. Returns (exit code, stdout, stderr); 124 on timeout."""
    argv = ["bash", "-c", command]
    if sudo:
        argv = ["sudo", "-n", *argv]
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
            env=tool_env(), stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:g}s"
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def render(text: str, values: dict) -> str:
    """Fill {{ var }} placeholders. `{{ var|q }}` shell-quotes the value."""

    def sub(match: re.Match) -> str:
        value = values.get(match.group(1), "")
        if isinstance(value, bool):
            value = "true" if value else "false"
        value = "" if value is None else str(value)
        return shlex.quote(value) if match.group(2) else value

    return _PLACEHOLDER.sub(sub, text)


def matches(when: dict | list | None, values: dict) -> bool:
    """`when` maps variable names to a wanted value or a list of acceptable values.

    A list of such mappings matches when any one of them does.
    """
    if not when:
        return True
    if isinstance(when, list):
        return any(matches(alternative, values) for alternative in when)
    for var, wanted in when.items():
        actual = values.get(var)
        if isinstance(wanted, list):
            if actual not in wanted:
                return False
        elif actual != wanted:
            return False
    return True


def first_line(text: str, limit: int = 72) -> str:
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped:
            return stripped if len(stripped) <= limit else stripped[: limit - 1] + "…"
    return ""


def _sudo_works(*options: str) -> bool:
    try:
        return subprocess.run(
            ["sudo", *options, "-n", "true"], capture_output=True, stdin=subprocess.DEVNULL
        ).returncode == 0
    except FileNotFoundError:
        return False


def sudo_ready() -> bool:
    """sudo works right now in this terminal, perhaps because it still remembers a password."""
    return _sudo_works()


def passwordless_sudo() -> bool:
    """sudo never asks this user for a password.

    A password that sudo remembers does not count: it is remembered for one terminal,
    and Ansible runs sudo outside of any terminal. `-k` leaves it out of the answer
    and does not make sudo forget it.
    """
    return _sudo_works("-k")
