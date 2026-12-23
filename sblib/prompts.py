"""Asking the user things: questionary menus on a terminal, plain input() otherwise."""

from __future__ import annotations

import getpass
import sys

from . import ui
from .modules import Question

try:
    import questionary
except ImportError:  # the plain prompts below cover everything
    questionary = None


class Prompter:
    def __init__(self, interactive: bool):
        self.interactive = interactive and sys.stdin.isatty()
        self._q = questionary if self.interactive else None

    @staticmethod
    def _answered(value):
        if value is None:  # questionary returns None on Ctrl-C
            raise KeyboardInterrupt
        return value

    def confirm(self, message: str, default: bool = True) -> bool:
        if self._q:
            return self._answered(self._q.confirm(message, default=default).ask())
        reply = input(f"? {message} [{'Y/n' if default else 'y/N'}] ").strip().lower()
        return default if not reply else reply in {"y", "yes"}

    def text(self, message: str, default: str = "", validate=None) -> str:
        if self._q:
            return self._answered(
                self._q.text(message, default=default, validate=validate or (lambda _t: True)).ask()
            ).strip()
        while True:
            shown = f" [{default}]" if default else ""
            reply = input(f"? {message}{shown}: ").strip() or default
            verdict = validate(reply) if validate else True
            if verdict is True:
                return reply
            ui.line("warn", str(verdict))

    def password(self, message: str) -> str:
        if self._q:
            return self._answered(self._q.password(message).ask())
        return getpass.getpass(f"? {message}: ")

    def select(self, message: str, choices: list[tuple[str, object]], default=None):
        if self._q:
            options = [self._q.Choice(title=label, value=value) for label, value in choices]
            preset = next((o for o in options if o.value == default), None)
            return self._answered(self._q.select(message, choices=options, default=preset).ask())
        print(f"? {message}")
        for number, (label, value) in enumerate(choices, 1):
            marker = "*" if value == default else " "
            print(f"   {marker}{number}) {label}")
        while True:
            reply = input("  number (enter keeps *): ").strip()
            if not reply and default is not None:
                return default
            if reply.isdigit() and 1 <= int(reply) <= len(choices):
                return choices[int(reply) - 1][1]

    def checkbox(self, message: str, choices: list[tuple[str, object, bool]]) -> list:
        if self._q:
            options = [
                self._q.Choice(title=label, value=value, checked=checked)
                for label, value, checked in choices
            ]
            return self._answered(self._q.checkbox(message, choices=options).ask())
        state = [checked for _, _, checked in choices]
        while True:
            print(f"? {message}")
            for number, (label, _, _) in enumerate(choices, 1):
                print(f"   [{'x' if state[number - 1] else ' '}] {number}) {label}")
            reply = input("  numbers to toggle, enter to accept: ").split()
            if not reply:
                return [value for (_, value, _), on in zip(choices, state) if on]
            for token in reply:
                if token.isdigit() and 1 <= int(token) <= len(choices):
                    state[int(token) - 1] = not state[int(token) - 1]

    def ask(self, question: Question, default):
        """Ask one module question and return a value of the question's type."""
        if question.help:
            ui.note(question.help)
        label = question.prompt
        if question.type == "bool":
            return self.confirm(label, bool(default))
        if question.type == "choice":
            options = [(c.get("label", str(c["value"])), c["value"]) for c in question.choices]
            return self.select(label, options, default)
        if question.type == "password":
            suffix = " (enter keeps the saved one)" if default else ""
            while True:
                value = self.password(label + suffix)
                if value:
                    return value
                if default or not question.required:
                    return default or ""
                ui.line("warn", "a value is required")
        if question.type == "int":
            def whole(text: str):
                return text.strip().isdigit() or "enter a whole number"
            return int(self.text(label, "" if default is None else str(default), whole))
        def usable(text: str):
            return question.problem(question.coerce(text)) or True
        while True:
            value = question.coerce(self.text(label, "" if default is None else str(default), usable))
            if value or not question.required:
                return value
            ui.line("warn", "a value is required")
