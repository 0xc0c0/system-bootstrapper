"""Write one JSON line per task result so the sb CLI can summarise a run by module."""

from __future__ import annotations

import json
import os

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
    name: sb_report
    type: aggregate
    short_description: per-task results as JSON lines for the sb CLI
    description:
      - Appends one JSON object per finished role task to the file named by the
        SB_REPORT_FILE environment variable. Does nothing when it is unset.
      - The current module comes from the sb_current_module fact that
        tasks/module.yml sets before it includes each role.
      - Each line has the keys module, task, action, status (ok, changed, failed or
        skipped) and msg. sb shows the msg of a debug task as a note in its summary.
"""


class CallbackModule(CallbackBase):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "sb_report"
    CALLBACK_NEEDS_ENABLED = True

    def __init__(self):
        super().__init__()
        path = os.environ.get("SB_REPORT_FILE")
        self._out = open(path, "a", buffering=1, encoding="utf-8") if path else None
        self._module = None

    @staticmethod
    def _parts(result):
        # ansible-core 2.19 renamed the private attributes; support both spellings.
        task = getattr(result, "task", None) or result._task
        body = getattr(result, "result", None)
        if not isinstance(body, dict):
            body = result._result
        return task, body

    def _failure_text(self, body):
        """Why a task failed, in the failing program's own words where it said anything."""
        for item in body.get("results") or []:
            if isinstance(item, dict) and item.get("failed"):
                return self._failure_text(item)   # a loop: the first item that failed
        message = body.get("msg") or ""
        output = str(body.get("stderr") or body.get("module_stderr") or "").strip()
        if message == "non-zero return code":
            # All that command and shell say. The reason is what the program printed last.
            lines = [line.strip() for line in (output or str(body.get("stdout") or "")).splitlines()
                     if line.strip()]
            return lines[-1] if lines else "exit status %s" % body.get("rc")
        return message or output

    def _record(self, result, status):
        if self._out is None:
            return
        task, body = self._parts(result)
        facts = body.get("ansible_facts")
        if isinstance(facts, dict) and "sb_current_module" in facts:
            self._module = facts["sb_current_module"] or None
        role = getattr(task, "_role", None)
        if role is None and status != "failed":
            return  # playbook bookkeeping, not a module's work
        if (getattr(task, "vars", None) or {}).get("sb_report") is False:
            return  # the task asked to be left out (site.yml's closing exit-code task)
        # Handlers are flushed inside the module that asked for them (tasks/module.yml),
        # so the current module is right for them too, including shared `common` ones.
        module = self._module
        message = self._failure_text(body) if status == "failed" else (body.get("msg") or "")
        if isinstance(message, (list, tuple)):
            message = "\n".join(str(item) for item in message)
        self._out.write(json.dumps({
            "module": module,
            "task": task.name or task.action,
            "action": str(getattr(task, "resolved_action", None) or task.action or ""),
            "status": status,
            "msg": str(message)[:2000],
        }) + "\n")

    def v2_runner_on_ok(self, result):
        _, body = self._parts(result)
        self._record(result, "changed" if body.get("changed") else "ok")

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self._record(result, "ok" if ignore_errors else "failed")

    def v2_runner_on_skipped(self, result):
        self._record(result, "skipped")

    def v2_runner_on_unreachable(self, result):
        self._record(result, "failed")
