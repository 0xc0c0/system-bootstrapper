"""Steps that need the user at the keyboard (logins), which Ansible cannot drive."""

from __future__ import annotations

import subprocess

from . import ui
from .modules import Module
from .prompts import Prompter
from .util import first_line, matches, render, sh, tool_env


def run_steps(modules: list[Module], values: dict, prompter: Prompter) -> int:
    """Offers each step that is not already done. Returns how many failed."""
    failures = 0
    for module in modules:
        for step in module.steps:
            if not matches(step.when, values):
                continue
            items = str(values.get(step.foreach) or "").split() if step.foreach else [""]
            for item in items:
                local = {**values, "item": item}
                name = render(step.name, local)
                if step.unless and sh(render(step.unless, local))[0] == 0:
                    ui.line("ok", name, "already done")
                    continue
                if not prompter.interactive:
                    ui.line("skip", name, "needs a terminal; run sb without --yes")
                    continue
                if not prompter.confirm(f"{name} now?", True):
                    ui.line("skip", name, "sb will offer it again next time")
                    continue
                code = subprocess.call(["bash", "-c", render(step.command, local)], env=tool_env())
                detail = ""
                if code == 0 and step.after:
                    code, out, err = sh(render(step.after, local))
                    detail = first_line(err or out) if code else ""
                if code == 0:
                    ui.line("ok", name)
                else:
                    ui.line("fail", name, detail or f"exit code {code}")
                    failures += 1
    return failures
