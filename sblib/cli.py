"""The `sb` command: choose modules, ask questions, run Ansible, report."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import socket
import subprocess
import sys
import textwrap
from pathlib import Path

from . import ui
from .answers import Answers
from .checks import print_totals, run_checks
from .modules import Module, discover, resolve
from .prompts import Prompter
from .runner import log_path, print_summary, run_playbook, summarize
from .steps import run_steps
from .util import REPO, UserError, matches, passwordless_sudo, render, sudo_ready

COMMANDS = ("apply", "plan", "check", "list", "config", "new-module", "update")

EXAMPLES = """\
examples:
  sb                      configure this machine (asks what it needs to know)
  sb plan                 dry run: show what apply would change
  sb check                read-only health report, no sudo
  sb apply -m windows_vm  apply one module and whatever it requires
  sb apply --reconfigure  go through every question again
  sb list                 modules and whether they are on for this machine
"""

MODULE_YML = """\
title: {title}
description: One line about what this module configures.
kind: optional        # core modules always run; optional ones are offered in the menu
order: 500            # lower runs earlier
root: true            # false when no task needs sudo
# default: false      # preselect in the menu
# detect:             # suggest the module when this command succeeds
#   command: lsusb | grep -qi vendor
#   reason: Vendor device attached
# requires: [base]
questions: []
#  - var: {name}_option
#    prompt: Question shown to the user?
#    type: bool        # text | bool | int | choice | path | password
#    default: true
checks: []
#  - name: Something is true
#    command: test -e /some/path
#    hint: How to fix it.
"""

TASKS_YML = """\
---
# Tasks run as your user. Use `become: true` for root. Prefix system paths with
# "{{{{ sb_root }}}}" and guard anything that cannot run against a scratch root
# (packages, services, users, live-session commands) with `when: sb_live`.
- name: Say hello from {name}
  ansible.builtin.debug:
    msg: "{name} module ran"
"""


def _os_name() -> str:
    try:
        for raw in Path("/etc/os-release").read_text().splitlines():
            if raw.startswith("PRETTY_NAME="):
                return raw.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "unknown OS"


def header(mode: str) -> None:
    ui.banner(
        "system-bootstrapper",
        f"{socket.gethostname()} · {_os_name()} · {getpass.getuser()} · {mode}",
    )


def enabled_names(all_modules: list[Module], answers: Answers) -> list[str]:
    """Modules that are on for this machine according to the saved answers."""
    names = []
    for module in all_modules:
        if module.kind == "core":
            if answers.modules.get(module.name, True):
                names.append(module.name)
        elif answers.modules.get(module.name, False):
            names.append(module.name)
    return names


def choose_modules(all_modules, answers, prompter, args, reconfigure) -> list[Module]:
    known = {m.name for m in all_modules}
    for name in [*args.module, *args.skip]:
        if name not in known:
            raise UserError(f"unknown module: {name} (see `sb list`)")

    if args.module:
        wanted = list(args.module)
    else:
        optional = [m for m in all_modules if m.kind == "optional"]
        unseen = [m for m in optional if m.name not in answers.modules]
        ask = prompter.interactive and bool(optional) and (reconfigure or bool(unseen))
        reasons = {m.name: m.detected() for m in (optional if ask else unseen)}
        picked = {
            m.name: bool(answers.modules[m.name]) if m.name in answers.modules
            else (m.default or bool(reasons.get(m.name)))
            for m in optional
        }
        if ask:
            core = [m.name for m in all_modules if m.kind == "core" and answers.modules.get(m.name, True)]
            ui.section("Modules")
            for chunk in textwrap.wrap("always applied: " + " · ".join(core), ui.width() - 4):
                ui.plain("  " + ui.style(chunk, "dim"))
            choices = []
            for module in optional:
                label = f"{module.name:<16} {module.title}"
                if reasons.get(module.name):
                    label += f"  ({reasons[module.name]})"
                choices.append((label, module.name, picked[module.name]))
            chosen = set(prompter.checkbox("Optional modules for this machine", choices))
            picked = {m.name: m.name in chosen for m in optional}
            answers.modules.update(picked)
        wanted = [m.name for m in all_modules if m.kind == "core" and answers.modules.get(m.name, True)]
        wanted += [name for name, on in picked.items() if on]

    selected = [m for m in resolve(all_modules, wanted) if m.name not in args.skip]
    for module in selected:
        if module.kind == "optional":
            answers.modules[module.name] = True  # applied here, so it belongs to this machine
    return selected


def resolve_questions(modules, answers, prompter, reconfigure, strict=True, ask_all=True) -> dict:
    """A value for every question that applies: saved answer, the user's reply, or the default.

    With ask_all off, only a question without a usable default is asked: one that
    declares no default at all, or a required one whose default is empty.
    """
    values: dict[str, object] = {}
    announced_section = False
    for module in modules:
        announced_module = False
        for question in module.questions:
            if not matches(question.when, values):
                continue
            saved = None
            if question.var in answers.vars:
                try:
                    saved = question.coerce(answers.vars[question.var])
                except (ValueError, TypeError):
                    saved = None
            # A saved answer that the question no longer accepts is asked again.
            rejected = question.problem(saved)
            if rejected:
                if not prompter.interactive and strict:
                    raise UserError(
                        f"{module.name}: the saved value for '{question.var}' ({question.prompt}) "
                        f"cannot be used: {rejected}. Run sb without --yes, or change it in {answers.path}"
                    )
                ui.line("warn", f"{module.name}: the saved answer for \"{question.prompt}\" cannot be used: {rejected}")
                saved = None
            if saved is not None and not reconfigure:
                value = saved
            else:
                default = saved if saved is not None else question.initial()
                unanswered = default is None or (question.required and default == "")
                if prompter.interactive and (ask_all or unanswered or rejected):
                    if not announced_section:
                        ui.section("Questions")
                        announced_section = True
                    if not announced_module:
                        ui.plain("\n  " + ui.style(module.name, "bold") + ui.style(f"  {module.title}", "dim"))
                        announced_module = True
                    value = prompter.ask(question, default)
                else:
                    value = None if question.problem(default) else default
            if value in (None, ""):
                if question.required and strict:
                    raise UserError(
                        f"{module.name}: no value for '{question.var}' ({question.prompt}). "
                        "Run sb without --yes, or set it in " + str(answers.path)
                    )
                if value is None:
                    continue
            values[question.var] = value
            answers.vars[question.var] = value
    return values


def host_overrides(selected: list[Module], all_modules: list[Module], answers: Answers) -> dict:
    """Settings in host.yml that no question asks for.

    Every role default can be changed for one machine by adding it under `vars:` in
    host.yml by hand. Only the settings of the modules in this run are passed on.
    """
    asked = {question.var for module in all_modules for question in module.questions}
    prefixes = tuple(module.name + "_" for module in selected)
    return {
        var: value for var, value in answers.vars.items()
        if var not in asked and var.startswith(prefixes)
    }


def _shown(var: str, value: object, secret: bool = False) -> str:
    if secret or any(word in var for word in ("password", "secret", "token")):
        return "(hidden)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (list, dict)):
        text = json.dumps(value, ensure_ascii=False)
        return text if len(text) <= 60 else f"{text[:57]}..."
    return str(value) if value != "" else ui.style("(none)", "dim")


def show_settings(selected: list[Module], values: dict, overrides: dict | None = None) -> None:
    overrides = overrides or {}
    rows = []
    for module in selected:
        label = module.name
        prefix = module.name + "_"
        for question in module.questions:
            if question.var not in values:
                continue
            shown = _shown(question.var, values[question.var], secret=question.type == "password")
            rows.append([ui.style(label, "bold"), question.var.removeprefix(prefix), shown])
            label = ""
        for var, value in overrides.items():
            # A longer module name may share this prefix (git_ and git_lfs_): the longest wins.
            owner = max((m.name for m in selected if var.startswith(m.name + "_")), key=len)
            if owner != module.name:
                continue
            shown = _shown(var, value) + ui.style("  set by hand in host.yml", "dim")
            rows.append([ui.style(label, "bold"), var.removeprefix(prefix), shown])
            label = ""
    if rows:
        ui.section("Settings")
        ui.table(rows)


def show_plan(selected: list[Module], dry: bool, sudo_note: str) -> None:
    ui.section("Plan")
    chain = textwrap.wrap(" → ".join(m.name for m in selected), max(30, ui.width() - 14))
    rows = [[ui.style("modules", "dim"), chain[0]]] + [["", more] for more in chain[1:]]
    rows.append([
        ui.style("mode", "dim"),
        "dry run, nothing is changed" if dry else "apply, this machine is changed to match",
    ])
    rows.append([ui.style("sudo", "dim"), sudo_note])
    ui.table(rows)


def cmd_run(args, dry: bool) -> int:
    all_modules = discover(REPO)
    answers = Answers.load()
    prompter = Prompter(interactive=not args.yes)
    header("dry run" if dry else "apply")

    reconfigure = args.reconfigure
    if answers.existed and prompter.interactive and not reconfigure and not args.module:
        ui.section("Saved answers")
        ui.plain("  " + ui.style(str(answers.path), "dim"))
        pick = prompter.select(
            "This machine has been configured before. What now?",
            [("Use the saved answers", "use"), ("Review every answer", "review"), ("Cancel", "cancel")],
            "use",
        )
        if pick == "cancel":
            return 130
        reconfigure = pick == "review"

    selected = choose_modules(all_modules, answers, prompter, args, reconfigure)
    if not selected:
        raise UserError("nothing to do: no modules selected")
    ask_all = True
    if prompter.interactive and not answers.existed and not reconfigure:
        ask_all = prompter.select(
            "How much do you want to be asked?",
            [("Every setting, with its default filled in", True),
             ("Only settings that have no default", False)],
            True,
        )
    values = resolve_questions(selected, answers, prompter, reconfigure, ask_all=ask_all)
    answers.save()
    overrides = host_overrides(selected, all_modules, answers)
    show_settings(selected, values, overrides)

    needs_root = any(m.root for m in selected)
    no_sudo = bool(getattr(args, "no_sudo", False))
    if no_sudo:
        sudo_note = "not used; tasks that must read root-only files may fail"
    elif not needs_root:
        sudo_note = "not needed"
    elif passwordless_sudo():
        sudo_note = "available without a password"
    else:
        sudo_note = "needed, you will be asked for your password"
    show_plan(selected, dry, sudo_note)
    if prompter.interactive and not prompter.confirm("Proceed?", True):
        return 130

    ui.section("Ansible")
    code, report = run_playbook(
        [m.name for m in selected], {**overrides, **values},
        check=dry, diff=dry or args.diff, needs_root=needs_root,
        no_sudo=no_sudo, verbosity=args.verbose,
    )
    ui.section("Dry-run results" if dry else "Results")
    summary = summarize(report)
    print_summary(summary, dry)
    if code != 0 and not any(m.name in summary for m in selected):
        # For example a mistyped sudo password: no module was reached.
        print()
        ui.line("fail", "Ansible stopped before the first module, so nothing was changed.",
                f"full log: {log_path(dry)}")
        return 2

    # One module failing must not hold back the others' sign-ins and notes. A module
    # counts as applied when Ansible reached it and none of its tasks failed.
    applied = [m for m in selected if m.name in summary and not summary[m.name]["failed"]]

    step_failures = 0
    if not dry and any(m.steps for m in applied):
        ui.section("Hands-on steps")
        step_failures = run_steps(applied, values, prompter)

    ui.section("Checks")
    counts = run_checks(selected, values, use_sudo=sudo_ready())
    print_totals(counts)

    notes = [render(m.message, values).strip() for m in applied if m.message]
    if notes and not dry:
        ui.section("Next steps")
        for text in notes:
            for number, raw in enumerate(text.splitlines()):
                ui.plain(("  • " if number == 0 else "    ") + raw)

    print()
    if code != 0:
        outcome = (
            "The dry run hit failures; nothing was changed." if dry
            else "Ansible reported failures; the rest was still applied."
        )
        ui.line("fail", outcome, f"full log: {log_path(dry)}")
        return 2
    if dry:
        ui.line("ok", "Dry run finished. Nothing was changed.")
        return 0
    if counts["fail"] or step_failures:
        ui.line("warn", "Applied, but some checks or steps still need attention (see above).")
        return 1
    ui.line("ok", "This machine matches its configuration.")
    return 0


def cmd_check(args) -> int:
    all_modules = discover(REPO)
    answers = Answers.load()
    header("check")
    names = args.module or enabled_names(all_modules, answers)
    selected = resolve(all_modules, names)
    if not answers.existed:
        ui.line("info", "No saved answers yet, so defaults are assumed. Run `sb` to configure this machine.")
    values = resolve_questions(selected, answers, Prompter(False), False, strict=False)
    use_sudo = sudo_ready()
    if args.sudo and not use_sudo:
        use_sudo = subprocess.call(["sudo", "-v"]) == 0
    ui.section("Checks")
    counts = run_checks(selected, values, use_sudo)
    print_totals(counts)
    return 1 if counts["fail"] else 0


def cmd_list(_args) -> int:
    all_modules = discover(REPO)
    answers = Answers.load()
    rows = []
    for module in all_modules:
        if module.kind == "core":
            on = answers.modules.get(module.name, True)
            state = ui.style("core", "cyan") if on else ui.style("core, off", "yellow")
        elif answers.modules.get(module.name):
            state = ui.style("on", "green")
        elif module.name in answers.modules:
            state = ui.style("off", "dim")
        else:
            reason = module.detected()
            state = ui.style("suggested", "yellow") if (reason or module.default) else ui.style("off", "dim")
        rows.append([module.name, state, module.title])
    print()
    ui.table(rows, headers=["module", "state", "what it does"])
    print()
    return 0


def cmd_config(args) -> int:
    answers = Answers.load()
    if args.path:
        print(answers.path)
        return 0
    if args.edit:
        if not answers.existed:
            answers.save()
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        return subprocess.call([*editor.split(), str(answers.path)])
    if not answers.existed:
        ui.line("info", f"No answers saved yet ({answers.path}). Run `sb` to create them.")
        return 0
    ui.plain(ui.style(f"# {answers.path}", "dim"))
    secret = re.compile(r"^(\s*\w*(password|secret|token)\w*:\s*).+$", re.IGNORECASE)
    for raw in answers.path.read_text().splitlines():
        if not raw.startswith("#"):
            print(secret.sub(r"\1(hidden)", raw))
    return 0


def cmd_new_module(args) -> int:
    name = args.name
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise UserError("module names are lowercase letters, digits and underscores")
    role = REPO / "roles" / name
    if role.exists():
        raise UserError(f"{role} already exists")
    (role / "tasks").mkdir(parents=True)
    (role / "defaults").mkdir()
    (role / "module.yml").write_text(MODULE_YML.format(name=name, title=name.replace("_", " ").capitalize()))
    (role / "tasks" / "main.yml").write_text(TASKS_YML.format(name=name))
    (role / "defaults" / "main.yml").write_text("---\n# Defaults for every variable the tasks use.\n")
    ui.line("ok", f"Created roles/{name}/", "edit module.yml and tasks/main.yml, then: sb apply -m " + name)
    return 0


def cmd_update(_args) -> int:
    return subprocess.call(["git", "-C", str(REPO), "pull", "--ff-only"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sb",
        description="Configure this Debian 13 machine from the modules in this repository.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="command")

    def run_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("-m", "--module", action="append", default=[], metavar="NAME",
                       help="only this module and what it requires (repeatable)")
        p.add_argument("--skip", action="append", default=[], metavar="NAME",
                       help="leave this module out (repeatable)")
        p.add_argument("-y", "--yes", action="store_true",
                       help="ask nothing: use saved answers and defaults")
        p.add_argument("--reconfigure", action="store_true", help="ask every question again")
        p.add_argument("-v", "--verbose", action="count", default=0, help="more Ansible output")

    apply_p = sub.add_parser("apply", help="configure this machine (the default command)")
    run_options(apply_p)
    apply_p.add_argument("--diff", action="store_true", help="show file changes as they are made")

    plan_p = sub.add_parser("plan", help="dry run: show what apply would change")
    run_options(plan_p)
    plan_p.add_argument("--no-sudo", action="store_true",
                        help="do not escalate; good for a quick look, some root-only reads may fail")
    plan_p.set_defaults(diff=True)

    check_p = sub.add_parser("check", help="read-only health report")
    check_p.add_argument("-m", "--module", action="append", default=[], metavar="NAME")
    check_p.add_argument("--sudo", action="store_true", help="also run the checks that need root")

    sub.add_parser("list", help="modules and their state on this machine")

    config_p = sub.add_parser("config", help="show this machine's saved answers")
    config_p.add_argument("--edit", action="store_true", help="open them in $EDITOR")
    config_p.add_argument("--path", action="store_true", help="print the file path only")

    new_p = sub.add_parser("new-module", help="create the skeleton of a new module")
    new_p.add_argument("name")

    sub.add_parser("update", help="pull the latest version of this repository")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Ansible and the sign-in commands write to the same terminal or pipe. Flushing each
    # line keeps sb's own output in order with theirs when it is piped into a file.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    if "--no-color" in argv:
        argv.remove("--no-color")
        ui.set_color(False)
    if os.geteuid() == 0:
        ui.error("run sb as your normal user; it uses sudo where it needs root")
        return 1
    wants_help = bool({"-h", "--help"} & set(argv))
    if not any(arg in COMMANDS for arg in argv) and not wants_help:
        argv.insert(0, "apply")
    args = build_parser().parse_args(argv)

    handlers = {
        "apply": lambda: cmd_run(args, dry=False),
        "plan": lambda: cmd_run(args, dry=True),
        "check": lambda: cmd_check(args),
        "list": lambda: cmd_list(args),
        "config": lambda: cmd_config(args),
        "new-module": lambda: cmd_new_module(args),
        "update": lambda: cmd_update(args),
    }
    try:
        return handlers[args.command]()
    except UserError as exc:
        ui.error(str(exc))
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        ui.line("warn", "Stopped. Nothing further was changed.")
        return 130
