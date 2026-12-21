"""Static checks on the repository: run with `python3 -m unittest discover tests`.

They need only Python and PyYAML, so they work before Ansible is installed.
"""

import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from sblib.answers import Answers  # noqa: E402
from sblib.cli import resolve_questions  # noqa: E402
from sblib.modules import discover, resolve  # noqa: E402
from sblib.prompts import Prompter  # noqa: E402
from sblib.util import UserError, matches, render  # noqa: E402

# Modules that only make sense against the real system.
LIVE_ONLY = {
    "ansible.builtin.apt", "ansible.builtin.systemd_service", "ansible.builtin.user",
    "ansible.builtin.debconf", "community.general.alternatives",
}
COMMANDS = {"ansible.builtin.command", "ansible.builtin.shell", "ansible.builtin.script"}
TASK_KEYWORDS = {
    "name", "when", "become", "register", "loop", "loop_control", "notify", "vars",
    "changed_when", "failed_when", "check_mode", "environment", "no_log", "diff",
    "block", "rescue", "always", "tags", "listen", "delegate_to",
}


def walk(tasks, inherited=""):
    """Yield (task, text of every `when` that applies to it), descending into blocks."""
    for task in tasks or []:
        conditions = inherited + " " + str(task.get("when", ""))
        if "block" in task:
            for section in ("block", "rescue", "always"):
                yield from walk(task.get(section), conditions)
        else:
            yield task, conditions


def role_tasks():
    for path in sorted(REPO.glob("roles/*/tasks/*.yml")) + sorted(REPO.glob("roles/*/handlers/*.yml")):
        for task, conditions in walk(yaml.safe_load(path.read_text())):
            yield path.relative_to(REPO), task, conditions


class YamlFiles(unittest.TestCase):
    def test_every_yaml_file_parses(self):
        for path in [*REPO.glob("*.yml"), *REPO.glob("tasks/*.yml"), *REPO.glob("roles/**/*.yml")]:
            with self.subTest(path=str(path.relative_to(REPO))):
                yaml.safe_load(path.read_text())


class Modules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = discover(REPO)

    def test_modules_are_found_in_run_order(self):
        names = [m.name for m in self.modules]
        self.assertIn("base", names)
        self.assertEqual(names[0], "base")
        self.assertEqual([m.order for m in self.modules], sorted(m.order for m in self.modules))

    def test_requirements_resolve(self):
        for module in self.modules:
            with self.subTest(module=module.name):
                resolve(self.modules, [module.name])
        chosen = [m.name for m in resolve(self.modules, ["windows_vm"])]
        self.assertEqual(chosen, ["base", "virtualization", "windows_vm"])

    def test_unknown_requirement_is_reported(self):
        with self.assertRaises(UserError):
            resolve(self.modules, ["no_such_module"])

    def test_every_question_has_a_role_default(self):
        for module in self.modules:
            defaults_file = module.path / "defaults" / "main.yml"
            defaults = yaml.safe_load(defaults_file.read_text()) if defaults_file.is_file() else {}
            for question in module.questions:
                with self.subTest(module=module.name, var=question.var):
                    self.assertIn(question.var, defaults or {})
                    self.assertTrue(question.var.startswith(module.name + "_"))

    def test_question_defaults_are_valid(self):
        for module in self.modules:
            for question in module.questions:
                with self.subTest(module=module.name, var=question.var):
                    question.coerce(question.default)


class RoleConventions(unittest.TestCase):
    def test_tasks_are_named_and_use_full_module_names(self):
        for path, task, _ in role_tasks():
            with self.subTest(path=str(path), task=task.get("name")):
                self.assertTrue(task.get("name"))
                actions = set(task) - TASK_KEYWORDS
                self.assertEqual(len(actions), 1, f"expected exactly one module, got {actions}")
                self.assertIn(".", next(iter(actions)))

    def test_system_only_tasks_are_guarded(self):
        for path, task, conditions in role_tasks():
            action = next(iter(set(task) - TASK_KEYWORDS))
            needs_guard = action in LIVE_ONLY or (action in COMMANDS and task.get("become"))
            if needs_guard:
                with self.subTest(path=str(path), task=task["name"]):
                    self.assertIn("sb_live", conditions)

    def test_system_paths_honour_the_scratch_root(self):
        for path, task, conditions in role_tasks():
            action = next(iter(set(task) - TASK_KEYWORDS))
            args = task[action]
            if not isinstance(args, dict) or "sb_live" in conditions:
                continue
            for key in ("path", "dest"):
                value = args.get(key)
                if isinstance(value, str) and value.startswith("/"):
                    with self.subTest(path=str(path), task=task["name"]):
                        self.fail(f"{key}: {value} should start with '{{{{ sb_root }}}}' or be guarded by sb_live")


class Helpers(unittest.TestCase):
    def test_render(self):
        values = {"name": "win 11", "on": True, "n": 3}
        self.assertEqual(render("vm {{ name }} {{on}} {{ n }}", values), "vm win 11 true 3")
        self.assertEqual(render("test -n {{ name|q }}", values), "test -n 'win 11'")
        self.assertEqual(render("x{{ missing }}y {{ missing|q }}", values), "xy ''")

    def test_matches(self):
        values = {"mode": "blank", "block": True}
        self.assertTrue(matches(None, values))
        self.assertTrue(matches({"mode": ["blank", "blank-lock"], "block": True}, values))
        self.assertFalse(matches({"mode": "always-on"}, values))
        self.assertFalse(matches({"absent": True}, values))

    def test_answers_round_trip_and_question_resolution(self):
        modules = resolve(discover(REPO), ["power", "claude"])
        with tempfile.TemporaryDirectory() as scratch:
            answers = Answers(Path(scratch) / "host.yml")
            answers.vars["power_idle_policy"] = "always-on"
            values = resolve_questions(modules, answers, Prompter(False), False)
            self.assertEqual(values["power_idle_policy"], "always-on")
            self.assertNotIn("power_idle_minutes", values)  # only asked when the screens blank
            self.assertTrue(values["power_block_sleep"])
            self.assertEqual(values["claude_workspace_dir"], str(Path.home() / "work"))
            answers.save()
            self.assertEqual(oct(answers.path.stat().st_mode & 0o777), "0o600")
            again = Answers.load(answers.path)
            self.assertEqual(again.vars["power_idle_policy"], "always-on")

    def test_missing_required_answer_stops_a_quiet_run(self):
        modules = resolve(discover(REPO), ["git"])
        with tempfile.TemporaryDirectory() as scratch:
            answers = Answers(Path(scratch) / "host.yml")
            git = next(m for m in modules if m.name == "git")
            for question in git.questions:
                question.default_cmd = None
            with self.assertRaises(UserError):
                resolve_questions(modules, answers, Prompter(False), False)


if __name__ == "__main__":
    unittest.main()
