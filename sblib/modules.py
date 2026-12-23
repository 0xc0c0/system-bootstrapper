"""Module discovery. A module is an Ansible role with a module.yml beside its tasks."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .util import UserError, sh

QUESTION_TYPES = {"text", "bool", "int", "choice", "path", "password"}
_MODULE_KEYS = {
    "title", "description", "kind", "order", "root", "default", "detect",
    "requires", "questions", "steps", "checks", "message",
}
_QUESTION_KEYS = {
    "var", "prompt", "type", "default", "default_cmd", "choices", "when", "required", "help",
    "match", "match_help",
}
_CHECK_KEYS = {"name", "command", "hint", "when", "only_if", "warn", "show", "sudo"}
_STEP_KEYS = {"name", "command", "unless", "when", "foreach", "after"}


@dataclass
class Question:
    var: str
    prompt: str
    type: str = "text"
    default: object = None
    default_cmd: str | None = None
    choices: list[dict] = field(default_factory=list)
    when: dict | list | None = None
    required: bool = False
    help: str | None = None
    match: str | None = None        # a regular expression the whole answer must match
    match_help: str | None = None   # says in words what `match` allows

    def problem(self, value: object) -> str | None:
        """Why this value cannot be used, or None when it can. Empty values are `required`'s business."""
        if self.match and value not in (None, "") and not re.fullmatch(self.match, str(value)):
            return self.match_help or f"it has to match {self.match}"
        return None

    def initial(self) -> object:
        """The value offered before the user has answered anything."""
        if self.default_cmd:
            rc, out, _ = sh(self.default_cmd, timeout=10)
            if rc == 0 and out:
                return self.coerce(out.splitlines()[0])
        return self.coerce(self.default)

    def coerce(self, value: object) -> object:
        if value is None:
            return None
        if self.type == "bool":
            if isinstance(value, str):
                return value.strip().lower() in {"1", "true", "yes", "y", "on"}
            return bool(value)
        if self.type == "int":
            return int(value)
        if self.type == "path":
            text = str(value).strip()
            return str(Path(text).expanduser()) if text else ""
        if self.type == "choice":
            allowed = [c["value"] for c in self.choices]
            if value not in allowed:
                raise ValueError(f"{value!r} is not one of {allowed}")
            return value
        return str(value)


@dataclass
class Check:
    name: str
    command: str
    hint: str | None = None
    when: dict | list | None = None
    only_if: str | None = None
    warn: bool = False
    show: bool = False
    sudo: bool = False


@dataclass
class Step:
    name: str
    command: str
    unless: str | None = None
    when: dict | list | None = None
    foreach: str | None = None
    after: str | None = None


@dataclass
class Module:
    name: str
    path: Path
    title: str
    description: str = ""
    kind: str = "optional"
    order: int = 500
    root: bool = True
    default: bool = False
    detect: dict | None = None
    requires: list[str] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    message: str | None = None

    def detected(self) -> str | None:
        """The reason this optional module looks relevant on this machine, if any."""
        if not self.detect:
            return None
        rc, _, _ = sh(self.detect["command"], timeout=10)
        return self.detect.get("reason", "detected") if rc == 0 else None


def _reject_unknown(what: str, given: dict, allowed: set[str], source: Path) -> None:
    unknown = sorted(set(given) - allowed)
    if unknown:
        raise UserError(f"{source}: unknown {what} key(s): {', '.join(unknown)}")


def _check_when(what: str, item: dict, source: Path) -> None:
    when = item.get("when")
    alternatives = when if isinstance(when, list) else [when]
    if when is not None and not all(isinstance(alternative, dict) for alternative in alternatives):
        raise UserError(
            f"{source}: {what}: 'when' has to map variables to the values wanted, "
            "or be a list of such mappings of which one has to hold"
        )


def _load(role_dir: Path) -> Module:
    source = role_dir / "module.yml"
    try:
        raw = yaml.safe_load(source.read_text()) or {}
    except yaml.YAMLError as exc:
        raise UserError(f"{source}: {exc}") from None
    if not isinstance(raw, dict):
        raise UserError(f"{source}: expected a mapping at the top level")
    _reject_unknown("module", raw, _MODULE_KEYS, source)
    if "title" not in raw:
        raise UserError(f"{source}: 'title' is required")
    if raw.get("kind", "optional") not in {"core", "optional"}:
        raise UserError(f"{source}: kind must be 'core' or 'optional'")
    if not (role_dir / "tasks" / "main.yml").is_file():
        raise UserError(f"{role_dir}: module.yml is present but tasks/main.yml is missing")

    questions = []
    for item in raw.get("questions") or []:
        _reject_unknown("question", item, _QUESTION_KEYS, source)
        if "var" not in item or "prompt" not in item:
            raise UserError(f"{source}: every question needs 'var' and 'prompt'")
        _check_when(f"question {item['var']}", item, source)
        question = Question(**item)
        if question.type not in QUESTION_TYPES:
            raise UserError(f"{source}: question {question.var}: unknown type {question.type!r}")
        if question.type == "choice" and not question.choices:
            raise UserError(f"{source}: question {question.var}: 'choices' is required")
        if question.match:
            try:
                re.compile(question.match)
            except re.error as error:
                raise UserError(f"{source}: question {question.var}: 'match' is not a regular expression: {error}")
        questions.append(question)

    checks = []
    for item in raw.get("checks") or []:
        _reject_unknown("check", item, _CHECK_KEYS, source)
        if "name" not in item or "command" not in item:
            raise UserError(f"{source}: every check needs 'name' and 'command'")
        _check_when(f"check '{item['name']}'", item, source)
        checks.append(Check(**item))

    steps = []
    for item in raw.get("steps") or []:
        _reject_unknown("step", item, _STEP_KEYS, source)
        if "name" not in item or "command" not in item:
            raise UserError(f"{source}: every step needs 'name' and 'command'")
        _check_when(f"step '{item['name']}'", item, source)
        steps.append(Step(**item))

    return Module(
        name=role_dir.name,
        path=role_dir,
        title=raw["title"],
        description=raw.get("description", ""),
        kind=raw.get("kind", "optional"),
        order=int(raw.get("order", 500)),
        root=bool(raw.get("root", True)),
        default=bool(raw.get("default", False)),
        detect=raw.get("detect"),
        requires=list(raw.get("requires") or []),
        questions=questions,
        steps=steps,
        checks=checks,
        message=raw.get("message"),
    )


def discover(repo: Path) -> list[Module]:
    """Every role that carries a module.yml, in run order."""
    found = [_load(p.parent) for p in sorted((repo / "roles").glob("*/module.yml"))]
    return sorted(found, key=lambda m: (m.order, m.name))


def resolve(all_modules: list[Module], wanted: list[str]) -> list[Module]:
    """The wanted modules plus everything they require, in run order."""
    by_name = {m.name: m for m in all_modules}
    chosen: dict[str, Module] = {}

    def add(name: str, needed_by: str | None) -> None:
        if name in chosen:
            return
        if name not in by_name:
            who = f" (required by {needed_by})" if needed_by else ""
            raise UserError(f"unknown module: {name}{who}")
        chosen[name] = by_name[name]
        for dep in by_name[name].requires:
            add(dep, name)

    for name in wanted:
        add(name, None)
    return sorted(chosen.values(), key=lambda m: (m.order, m.name))
