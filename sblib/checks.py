"""Read-only checks that each module declares, printed as a report."""

from __future__ import annotations

from . import ui
from .modules import Module
from .util import first_line, matches, render, sh


def run_checks(modules: list[Module], values: dict, use_sudo: bool) -> dict[str, int]:
    """Runs every applicable check and prints the result. Returns counts by outcome."""
    counts = {"ok": 0, "fail": 0, "warn": 0, "skip": 0}
    for module in modules:
        applicable = [c for c in module.checks if matches(c.when, values)]
        if not applicable:
            continue
        ui.plain("  " + ui.style(module.name, "bold"))
        for check in applicable:
            name = render(check.name, values)
            if check.only_if and sh(render(check.only_if, values))[0] != 0:
                ui.line("skip", name, "not applicable right now")
                counts["skip"] += 1
                continue
            if check.sudo and not use_sudo:
                ui.line("skip", name, "needs sudo: sb check --sudo")
                counts["skip"] += 1
                continue
            code, out, err = sh(render(check.command, values), sudo=check.sudo)
            if code == 0:
                ui.line("ok", name, first_line(out) if check.show else "")
                counts["ok"] += 1
                continue
            kind = "warn" if check.warn else "fail"
            ui.line(kind, name, first_line(out or err) if check.show else "")
            if check.hint:
                ui.note(render(check.hint, values))
            counts[kind] += 1
    return counts


def print_totals(counts: dict[str, int]) -> None:
    parts = [ui.style(f"{counts['ok']} passed", "green")]
    if counts["fail"]:
        parts.append(ui.style(f"{counts['fail']} failed", "red"))
    if counts["warn"]:
        parts.append(ui.style(f"{counts['warn']} warnings", "yellow"))
    if counts["skip"]:
        parts.append(ui.style(f"{counts['skip']} skipped", "dim"))
    print()
    ui.plain("  " + " · ".join(parts))
