"""This machine's answers: which modules are on and what was chosen for each question.

Kept outside the repository because the repository is public and answers can be
machine-specific or private (hostnames, e-mail addresses, a VM's first password).
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from .util import UserError

_HEADER = (
    "# system-bootstrapper answers for this machine. Written by `sb`; safe to edit.\n"
    "# Delete a line to be asked again. This file is local and never committed.\n"
)


def config_dir() -> Path:
    override = os.environ.get("SB_CONFIG_DIR")
    if override:
        return Path(override)
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "system-bootstrapper"


class Answers:
    def __init__(self, path: Path | None = None):
        self.path = path or config_dir() / "host.yml"
        self.modules: dict[str, bool] = {}
        self.vars: dict[str, object] = {}
        self.existed = False

    @classmethod
    def load(cls, path: Path | None = None) -> "Answers":
        answers = cls(path)
        if answers.path.is_file():
            try:
                data = yaml.safe_load(answers.path.read_text()) or {}
            except yaml.YAMLError as exc:
                raise UserError(f"{answers.path}: {exc}") from None
            if not isinstance(data, dict):
                raise UserError(f"{answers.path}: expected a mapping at the top level")
            for key in ("modules", "vars"):
                if not isinstance(data.get(key) or {}, dict):
                    raise UserError(f"{answers.path}: '{key}' has to be a mapping, as `sb` writes it")
            answers.modules = dict(data.get("modules") or {})
            answers.vars = dict(data.get("vars") or {})
            answers.existed = True
        return answers

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        body = yaml.safe_dump(
            {"modules": self.modules, "vars": self.vars},
            sort_keys=True, default_flow_style=False, allow_unicode=True,
        )
        temp = self.path.with_suffix(".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(_HEADER + body)
        os.replace(temp, self.path)
