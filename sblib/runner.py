"""Run the Ansible playbook and turn what it did into a per-module summary."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

from . import ui
from .util import REPO, UserError, first_line, passwordless_sudo, tool_env


def state_dir() -> Path:
    """Where the logs go. A trial with SB_CONFIG_DIR keeps them with its answers."""
    trial = os.environ.get("SB_CONFIG_DIR")
    if trial:
        return Path(trial)
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(base) / "system-bootstrapper"


def log_path(dry: bool) -> Path:
    """A dry run has its own log, so it never replaces the record of what an apply did."""
    return state_dir() / ("plan.log" if dry else "apply.log")


def run_playbook(
    module_names: list[str],
    values: dict,
    *,
    check: bool = False,
    diff: bool = False,
    needs_root: bool = True,
    no_sudo: bool = False,
    verbosity: int = 0,
) -> tuple[int, list[dict]]:
    """Returns ansible-playbook's exit code and one record per task result."""
    env = tool_env()
    if shutil.which("ansible-playbook", path=env["PATH"]) is None:
        raise UserError("ansible-playbook is not installed; run ./bootstrap.sh first")

    runtime = os.environ.get("XDG_RUNTIME_DIR")
    scratch = runtime if runtime and os.access(runtime, os.W_OK) else None
    run_dir = Path(tempfile.mkdtemp(prefix="sb-", dir=scratch))
    try:
        # Answers can hold a password, so they travel in a private file, not on the command line.
        vars_file = run_dir / "vars.json"
        fd = os.open(vars_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump({**values, "sb_modules": module_names, "sb_needs_root": needs_root}, handle)
        report_file = run_dir / "report.jsonl"

        command = ["ansible-playbook", "site.yml", "--extra-vars", f"@{vars_file}"]
        if check:
            command.append("--check")
        if diff:
            command.append("--diff")
        if no_sudo:
            command += ["--extra-vars", "ansible_become=false"]
        elif needs_root and not passwordless_sudo():
            command.append("--ask-become-pass")
            ui.line("info", "Ansible asks for your sudo password next (BECOME password).")
        if verbosity:
            command.append("-" + "v" * verbosity)

        log = log_path(check)
        log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.close(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        env.update(
            ANSIBLE_CONFIG=str(REPO / "ansible.cfg"),
            ANSIBLE_CALLBACKS_ENABLED="sb_report",
            ANSIBLE_LOG_PATH=str(log),
            SB_REPORT_FILE=str(report_file),
        )
        if ui.color_enabled():
            env["ANSIBLE_FORCE_COLOR"] = "1"

        code = subprocess.call(command, cwd=REPO, env=env)
        report = []
        if report_file.is_file():
            for raw in report_file.read_text().splitlines():
                try:
                    report.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue
        return code, report
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def summarize(report: list[dict]) -> dict[str, dict]:
    """Per module: counts, the tasks that changed something, failures, and notes.

    A note is the message of a debug task: what a module wants you to know, such as
    a missing installer ISO, or a step that a dry run could not preview.
    """
    summary: dict[str, dict] = {}
    for record in report:
        module = record.get("module") or "(playbook)"
        row = summary.setdefault(module, {
            "ok": 0, "changed": 0, "failed": 0, "skipped": 0,
            "changes": [], "failures": [], "notes": [],
        })
        status = record.get("status")
        if status not in ("ok", "changed", "failed", "skipped"):
            continue
        row[status] += 1
        if status == "changed":
            row["changes"].append(record.get("task", "?"))
        elif status == "failed":
            row["failures"].append((record.get("task", "?"), record.get("msg", "")))
        elif status == "ok" and str(record.get("action", "")).endswith("debug"):
            text = str(record.get("msg", "")).strip()
            if text:
                row["notes"].append(text)
    return summary


def print_summary(summary: dict[str, dict], dry_run: bool) -> None:
    rows = []
    for module, row in summary.items():
        if module == "(playbook)" and not (row["changed"] or row["failed"]):
            continue
        if row["failed"]:
            mark = ui.style("✗", "red")
        elif row["changed"]:
            mark = ui.style("▸", "cyan")
        elif row["notes"]:
            mark = ui.style("·", "blue")
        else:
            mark = ui.style("✓", "green")
        rows.append([f"{mark} {module}", str(row["ok"]), str(row["changed"]), str(row["failed"])])
    ui.table(rows, headers=["  module", "ok", "would change" if dry_run else "changed", "failed"])

    changed = [(m, task) for m, row in summary.items() for task in row["changes"]]
    if changed:
        print()
        ui.plain("  " + ui.style("Would change:" if dry_run else "Changed:", "bold"))
        for module, task in changed:
            ui.line("run", f"{module}: {task}")
    failed = [(m, task, msg) for m, row in summary.items() for task, msg in row["failures"]]
    if failed:
        print()
        ui.plain("  " + ui.style("Failed:", "bold"))
        for module, task, message in failed:
            ui.line("fail", f"{module}: {task}", first_line(message, 100))
    notes = [(m, text) for m, row in summary.items() for text in row["notes"]]
    if notes:
        print()
        ui.plain("  " + ui.style("Notes:", "bold"))
        for module, text in notes:
            paragraphs = text.splitlines()
            paragraphs[0] = f"{module}: {paragraphs[0]}"
            lines = []
            for paragraph in paragraphs:
                lines += textwrap.wrap(paragraph, max(40, ui.width() - 6)) or [""]
            ui.line("info", lines[0])
            for more in lines[1:]:
                ui.plain("    " + more)
