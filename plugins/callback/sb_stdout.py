"""Ansible's default screen output, tidied for sb: no bookkeeping, a banner per module,
and the name of the running task on a status line."""

from __future__ import annotations

import shutil
import sys

from ansible import constants as C
from ansible.playbook.task_include import TaskInclude
from ansible.plugins.callback.default import CallbackModule as Default

DOCUMENTATION = """
    name: sb_stdout
    type: stdout
    short_description: default output without sb's bookkeeping, with a status line
    description:
      - The default callback with three differences.
      - Tasks that belong to the playbook and not to a module (set_fact, include,
        assert, fact gathering) are shown only when they fail, and each module
        starts with a MODULE banner.
      - The default callback prints a task's name only when its result arrives, so a
        long package install looks like a hang. On a terminal, the name of the task
        that is running is shown on a status line, which is erased when the result
        arrives. Nothing extra is written when the output is not a terminal.
      - Set ANSIBLE_STDOUT_CALLBACK=default to get Ansible's own output back.
    extends_documentation_fragment:
      - default_callback
      - result_format_callback
"""


class CallbackModule(Default):
    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "stdout"
    CALLBACK_NAME = "sb_stdout"

    def __init__(self):
        super().__init__()
        self._live = sys.stdout.isatty()
        self._status_shown = False

    # --- the status line -----------------------------------------------------------

    def _show_status(self, text):
        if not self._live:
            return
        room = max(20, shutil.get_terminal_size((100, 24)).columns - 6)
        sys.stdout.write(f"\r\033[2K\033[2m  … {text[:room]}\033[0m")
        sys.stdout.flush()
        self._status_shown = True

    def _clear_status(self):
        if self._status_shown:
            sys.stdout.write("\r\033[2K")
            sys.stdout.flush()
            self._status_shown = False

    # --- which results to show -------------------------------------------------------

    @staticmethod
    def _parts(result):
        task = getattr(result, "task", None) or result._task
        body = getattr(result, "result", None)
        if not isinstance(body, dict):
            body = result._result
        return task, body

    def v2_runner_on_start(self, host, task):
        self._show_status(task.get_name().strip())
        super().v2_runner_on_start(host, task)

    def v2_runner_on_ok(self, result):
        self._clear_status()
        task, body = self._parts(result)
        if isinstance(task, TaskInclude):
            return  # the tasks it brings in speak for themselves
        if getattr(task, "_role", None) is None:
            facts = body.get("ansible_facts") or {}
            if facts.get("sb_current_module"):
                self._display.banner(f"MODULE [{facts['sb_current_module']}]")
            elif "sb_failed_modules" in facts:
                self._display.display(
                    f"module {facts['sb_failed_modules'][-1]} did not finish; carrying on with the next one",
                    color=C.COLOR_ERROR,
                )
            return
        super().v2_runner_on_ok(result)

    def v2_playbook_on_include(self, included_file):
        self._clear_status()

    def v2_runner_on_failed(self, result, ignore_errors=False):
        self._clear_status()
        task, body = self._parts(result)
        if (getattr(task, "vars", None) or {}).get("sb_report") is False:
            # site.yml's closing task: it only sets the exit code, and every failure it
            # names was shown in full where it happened.
            self._display.display(str(body.get("msg", "")), color=C.COLOR_ERROR)
            return
        super().v2_runner_on_failed(result, ignore_errors=ignore_errors)

    def v2_runner_on_skipped(self, result):
        self._clear_status()
        super().v2_runner_on_skipped(result)

    def v2_runner_on_unreachable(self, result):
        self._clear_status()
        super().v2_runner_on_unreachable(result)

    def v2_runner_item_on_ok(self, result):
        self._clear_status()
        super().v2_runner_item_on_ok(result)

    def v2_runner_item_on_failed(self, result):
        self._clear_status()
        super().v2_runner_item_on_failed(result)

    def v2_runner_item_on_skipped(self, result):
        self._clear_status()
        super().v2_runner_item_on_skipped(result)

    def v2_on_file_diff(self, result):
        self._clear_status()
        super().v2_on_file_diff(result)

    def v2_playbook_on_stats(self, stats):
        self._clear_status()
        super().v2_playbook_on_stats(stats)
