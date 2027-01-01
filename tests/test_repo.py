"""Static checks on the repository: run with `python3 -m unittest discover tests`.

They need only Python and PyYAML, so they work before Ansible is installed.
"""

import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from sblib.answers import Answers  # noqa: E402
from sblib.cli import host_overrides, resolve_questions  # noqa: E402
from sblib.modules import Question, discover, resolve  # noqa: E402
from sblib.prompts import Prompter  # noqa: E402
from sblib.runner import log_path  # noqa: E402
from sblib.util import UserError, matches, passwordless_sudo, render, sudo_ready  # noqa: E402

# Modules that only make sense against the real system.
LIVE_ONLY = {
    "ansible.builtin.apt", "ansible.builtin.systemd_service", "ansible.builtin.user",
    "ansible.builtin.debconf", "community.general.alternatives",
}
COMMANDS = {"ansible.builtin.command", "ansible.builtin.shell", "ansible.builtin.script"}
TASK_KEYWORDS = {
    "name", "when", "become", "register", "loop", "loop_control", "notify", "vars",
    "changed_when", "failed_when", "check_mode", "environment", "no_log", "diff",
    "until", "retries", "delay",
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

    def test_conditions_name_answers_that_exist(self):
        """`when` on a question, check or step is silently false for a name nobody is asked."""
        asked = {question.var for module in self.modules for question in module.questions}
        for module in self.modules:
            for item in [*module.questions, *module.checks, *module.steps]:
                alternatives = item.when if isinstance(item.when, list) else [item.when or {}]
                for name in [name for alternative in alternatives for name in alternative]:
                    with self.subTest(module=module.name, item=getattr(item, "var", None) or item.name):
                        self.assertIn(name, asked)

    def test_a_condition_of_the_wrong_shape_is_reported(self):
        for when in ("windows_vm_rdp", [{"some_answer": True}, "another_answer"]):
            with self.subTest(when=when), tempfile.TemporaryDirectory() as scratch:
                role = Path(scratch) / "roles" / "thing"
                (role / "tasks").mkdir(parents=True)
                (role / "tasks" / "main.yml").write_text("---\n")
                (role / "module.yml").write_text(yaml.safe_dump({
                    "title": "Thing", "checks": [{"name": "It holds", "command": "true", "when": when}],
                }))
                with self.assertRaises(UserError) as stopped:
                    discover(Path(scratch))
                self.assertIn("check 'It holds': 'when'", str(stopped.exception))

    def test_question_defaults_are_valid(self):
        for module in self.modules:
            for question in module.questions:
                with self.subTest(module=module.name, var=question.var):
                    self.assertIsNone(question.problem(question.coerce(question.default)))
                    if question.match:
                        self.assertTrue(question.match_help, "a rule needs its wording in match_help")

    def test_windows_account_rule_is_the_same_for_sb_and_for_the_role(self):
        """sb refuses a bad name as it is typed; the role refuses one written into host.yml."""
        module = next(m for m in self.modules if m.name == "windows_vm")
        question = next(q for q in module.questions if q.var == "windows_vm_user")
        role = yaml.safe_load((module.path / "vars" / "main.yml").read_text())
        self.assertEqual(role["windows_vm_user_pattern"], "^" + question.match + "$")
        self.assertEqual(" ".join(role["windows_vm_user_rule"].split()), " ".join(question.match_help.split()))
        for name in ("coco", "Ben Smith", "a", "x" * 20, "a-b_c.d"):
            self.assertIsNone(question.problem(name), name)
        for name in ("someone@example.org", "Administrator", "guest", "x" * 21, "ends.", " lead", "o'brien"):
            self.assertIsNotNone(question.problem(name), name)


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

    def test_dry_runs_skip_what_a_pending_install_provides(self):
        """A dry run only simulates package installs, so a service unit, a group or a
        binary that comes with a package is not there yet for the tasks that follow."""
        for path in sorted(REPO.glob("roles/*/tasks/main.yml")):
            installs_packages = False
            for task, conditions in walk(yaml.safe_load(path.read_text())):
                action = next(iter(set(task) - TASK_KEYWORDS))
                args = task[action] if isinstance(task[action], dict) else {}
                if action == "ansible.builtin.apt":
                    installs_packages = True
                    continue
                needs_package = (
                    action in ("ansible.builtin.systemd_service", "community.general.alternatives")
                    or (action == "ansible.builtin.user" and "groups" in args)
                )
                if installs_packages and needs_package:
                    with self.subTest(path=str(path.relative_to(REPO)), task=task["name"]):
                        self.assertIn("ansible_check_mode", conditions)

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


class SessionReload(unittest.TestCase):
    """How a handler reaches the i3 of the desktop session, also from an SSH login."""

    def setUp(self):
        self.snippet = yaml.safe_load((REPO / "site.yml").read_text())[0]["vars"]["sb_i3_reload"]

    def reload(self, runtime_dir):
        """Run the snippet with a stand-in i3-msg; return its exit status and the calls made."""
        with tempfile.TemporaryDirectory() as scratch:
            stand_in = Path(scratch) / "i3-msg"
            stand_in.write_text(f'#!/bin/sh\necho "$*" >> "{scratch}/calls"\n')
            stand_in.chmod(0o755)
            env = {"PATH": f"{scratch}:/usr/bin:/bin", "XDG_RUNTIME_DIR": str(runtime_dir)}
            done = subprocess.run(["sh", "-c", self.snippet], env=env, capture_output=True, text=True, check=False)
            calls = Path(scratch, "calls")
            return done.returncode, calls.read_text().splitlines() if calls.exists() else []

    def test_every_i3_of_the_user_is_reloaded_through_its_socket(self):
        with tempfile.TemporaryDirectory() as runtime:
            folder = Path(runtime) / "i3"
            folder.mkdir()
            listeners = []
            for name in ("ipc-socket.1726", "ipc-socket.99"):
                listener = socket.socket(socket.AF_UNIX)
                listener.bind(str(folder / name))
                listeners.append(listener)
            (folder / "ipc-socket.7").write_text("what a crashed i3 left behind, were it a file")
            (folder / "errorlog.1726").write_text("")
            code, calls = self.reload(runtime)
            for listener in listeners:
                listener.close()
        self.assertEqual(code, 0)
        self.assertEqual(sorted(calls), [f"-s {folder}/ipc-socket.1726 reload", f"-s {folder}/ipc-socket.99 reload"])

    def test_without_a_running_i3_nothing_is_called(self):
        with tempfile.TemporaryDirectory() as runtime:
            self.assertEqual(self.reload(runtime), (0, []))
            (Path(runtime) / "i3").mkdir()
            self.assertEqual(self.reload(runtime), (0, []))

    def test_no_role_looks_for_i3_in_its_own_environment(self):
        # A run over SSH has no DISPLAY of the desktop and names no desktop.
        for path in sorted(REPO.glob("roles/*/tasks/*.yml")) + sorted(REPO.glob("roles/*/handlers/*.yml")):
            text = path.read_text()
            self.assertNotRegex(text, r"i3-msg\s+reload", f"{path.relative_to(REPO)}: use sb_i3_reload")
            for line in text.splitlines():
                if "XDG_CURRENT_DESKTOP" in line and "ansible_facts" in line:
                    self.assertNotIn("'i3'", line, f"{path.relative_to(REPO)}: use sb_i3_reload")


class EditRules(unittest.TestCase):
    """The in-place edits of system files, exercised the way Ansible applies them."""

    COMPONENTS = "main contrib non-free non-free-firmware"

    def rule(self, role_file, name_end, module):
        tasks = yaml.safe_load((REPO / role_file).read_text())
        return next(t for t in tasks if t["name"].endswith(name_end))[module]

    def apply(self, rule, text):
        replacement = rule["replace"].replace("{{ base_apt_components }}", self.COMPONENTS)
        return re.sub(rule["regexp"], replacement, text, flags=re.MULTILINE)

    def test_sources_list_gets_all_components_once(self):
        rule = self.rule("roles/base/tasks/main.yml", "in sources.list", "ansible.builtin.replace")
        before = (
            "#deb cdrom:[Debian 13 _Trixie_ NETINST]/ trixie main non-free-firmware\n"
            "deb http://deb.debian.org/debian/ trixie main non-free-firmware\n"
            "deb-src http://deb.debian.org/debian/ trixie main\n"
            "deb http://security.debian.org/debian-security trixie-security main contrib\n"
            "deb [signed-by=/usr/share/keyrings/x.gpg] https://example.org/apt stable main\n"
        )
        after = self.apply(rule, before)
        self.assertEqual(after.count(self.COMPONENTS), 3)
        self.assertIn("#deb cdrom:[Debian 13 _Trixie_ NETINST]/ trixie main non-free-firmware\n", after)
        self.assertIn("https://example.org/apt stable main\n", after)  # third-party line untouched
        self.assertEqual(self.apply(rule, after), after)

    def test_deb822_sources_get_all_components_once(self):
        rule = self.rule("roles/base/tasks/main.yml", "in debian.sources", "ansible.builtin.replace")
        before = "Types: deb\nSuites: trixie\nComponents: main non-free-firmware\n\nComponents: main\n"
        after = self.apply(rule, before)
        self.assertEqual(after.count("Components: " + self.COMPONENTS), 2)
        self.assertEqual(self.apply(rule, after), after)

    def test_grub_parameter_is_added_once(self):
        rule = self.rule("roles/common/tasks/grub_param.yml", "to the GRUB defaults", "ansible.builtin.lineinfile")
        tidy = self.rule("roles/common/tasks/grub_param.yml", "parameter list", "ansible.builtin.replace")

        def add(line, param):
            regexp = rule["regexp"].replace("{{ grub_param | regex_escape }}", re.escape(param))
            match = re.search(regexp, line)
            if match:
                line = match.expand(rule["line"].replace("{{ grub_param }}", param))
            return re.sub(tidy["regexp"], tidy["replace"], line)

        key = 'GRUB_CMDLINE_LINUX_DEFAULT="%s"'
        self.assertEqual(add(key % "quiet", "a.b=1"), key % "quiet a.b=1")
        self.assertEqual(add(key % "", "a.b=1"), key % "a.b=1")
        self.assertEqual(add(key % "quiet a.b=1 splash", "a.b=1"), key % "quiet a.b=1 splash")
        self.assertEqual(add(key % "quiet xa.b=1", "a.b=1"), key % "quiet xa.b=1 a.b=1")
        self.assertEqual(add('GRUB_CMDLINE_LINUX=""', "a.b=1"), 'GRUB_CMDLINE_LINUX=""')

    def test_grub_parameter_is_removed(self):
        role_file = "roles/common/tasks/grub_param_absent.yml"
        rule = self.rule(role_file, "from the GRUB defaults", "ansible.builtin.replace")
        tidy = self.rule(role_file, "after the removal", "ansible.builtin.replace")

        def remove(line, param):
            regexp = rule["regexp"].replace("{{ grub_param | regex_escape }}", re.escape(param))
            line = re.sub(regexp, rule["replace"], line, flags=re.MULTILINE)
            return re.sub(tidy["regexp"], tidy["replace"], line, flags=re.MULTILINE)

        key = 'GRUB_CMDLINE_LINUX_DEFAULT="%s"'
        self.assertEqual(remove(key % "quiet a.b=1", "a.b=1"), key % "quiet")
        self.assertEqual(remove(key % "a.b=1 quiet", "a.b=1"), key % "quiet")
        self.assertEqual(remove(key % "quiet a.b=1 splash", "a.b=1"), key % "quiet splash")
        self.assertEqual(remove(key % "a.b=1", "a.b=1"), key % "")
        for untouched in ("quiet", "", "quiet xa.b=1", "quiet a.b=10", "quiet axb=1"):
            self.assertEqual(remove(key % untouched, "a.b=1"), key % untouched)
        self.assertEqual(remove('GRUB_CMDLINE_LINUX="a.b=1"', "a.b=1"), 'GRUB_CMDLINE_LINUX="a.b=1"')


class Helpers(unittest.TestCase):
    def test_render(self):
        values = {"name": "win 11", "on": True, "n": 3}
        self.assertEqual(render("vm {{ name }} {{on}} {{ n }}", values), "vm win 11 true 3")
        self.assertEqual(render("test -n {{ name|q }}", values), "test -n 'win 11'")
        self.assertEqual(render("x{{ missing }}y {{ missing|q }}", values), "xy ''")

    def test_a_remembered_sudo_password_is_not_passwordless_sudo(self):
        """sudo remembers a password per terminal, and Ansible's sudo has no terminal."""
        def answers(script):
            with tempfile.TemporaryDirectory() as folder:
                stand_in = Path(folder) / "sudo"
                stand_in.write_text("#!/bin/sh\n" + script)
                stand_in.chmod(0o755)
                with mock.patch.dict(os.environ, PATH=f"{folder}:{os.environ['PATH']}"):
                    return sudo_ready(), passwordless_sudo()

        remembered = 'for a in "$@"; do [ "$a" = -k ] && exit 1; done; exit 0\n'
        self.assertEqual(answers(remembered), (True, False))
        self.assertEqual(answers("exit 0\n"), (True, True))     # NOPASSWD in sudoers
        self.assertEqual(answers("exit 1\n"), (False, False))

    def test_matches(self):
        values = {"mode": "blank", "block": True}
        self.assertTrue(matches(None, values))
        self.assertTrue(matches({"mode": ["blank", "blank-lock"], "block": True}, values))
        self.assertFalse(matches({"mode": "always-on"}, values))
        self.assertFalse(matches({"absent": True}, values))
        self.assertTrue(matches([{"mode": "always-on"}, {"block": True}], values))     # any one of them
        self.assertFalse(matches([{"mode": "always-on"}, {"block": False}], values))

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

    def test_hand_written_settings_reach_only_their_own_modules(self):
        modules = discover(REPO)
        selected = resolve(modules, ["windows_vm"])
        with tempfile.TemporaryDirectory() as folder:
            answers = Answers.load(Path(folder) / "host.yml")
            answers.vars.update({
                "windows_vm_timezone": "UTC",          # a role default no question asks for
                "windows_vm_name": "win11",            # a question: resolve_questions owns it
                "yubikey_packages": ["gnupg"],         # belongs to a module that is not in this run
                "sb_root": "/elsewhere",               # not a module setting at all
            })
            self.assertEqual(host_overrides(selected, modules, answers), {"windows_vm_timezone": "UTC"})

    def test_a_saved_answer_that_breaks_its_rule_is_not_used(self):
        modules = resolve(discover(REPO), ["windows_vm"])
        with tempfile.TemporaryDirectory() as scratch:
            answers = Answers(Path(scratch) / "host.yml")
            answers.vars["windows_vm_user"] = "someone@example.org"
            with self.assertRaises(UserError) as stopped:        # a quiet run says what is wrong
                resolve_questions(modules, answers, Prompter(False), False)
            self.assertIn("windows_vm_user", str(stopped.exception))
            with mock.patch("sblib.cli.ui.line"):                # the checks go on with the default
                values = resolve_questions(modules, answers, Prompter(False), False, strict=False)
            self.assertNotEqual(values.get("windows_vm_user"), "someone@example.org")

    def test_an_answer_that_breaks_its_rule_is_asked_again(self):
        question = Question(var="x_name", prompt="Name", match="[a-z]+", match_help="lower-case letters only")
        self.assertEqual(question.problem("Not This"), "lower-case letters only")
        self.assertIsNone(question.problem(""))                  # an empty answer is `required`'s business
        replies = iter(["Not This", "valid"])
        with mock.patch("builtins.input", lambda _prompt: next(replies)), mock.patch("sblib.prompts.ui.line") as said:
            self.assertEqual(Prompter(False).ask(question, ""), "valid")
        said.assert_called_once_with("warn", "lower-case letters only")

    def test_an_answers_file_of_the_wrong_shape_is_reported(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "host.yml"
            path.write_text("modules: [base, git]\n")
            with self.assertRaises(UserError):
                Answers.load(path)

    def test_a_dry_run_and_a_trial_leave_the_last_apply_log_alone(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "/state"}):
            os.environ.pop("SB_CONFIG_DIR", None)
            self.assertEqual(log_path(dry=False), Path("/state/system-bootstrapper/apply.log"))
            self.assertEqual(log_path(dry=True), Path("/state/system-bootstrapper/plan.log"))
            with mock.patch.dict(os.environ, {"SB_CONFIG_DIR": "/trial"}):
                self.assertEqual(log_path(dry=False), Path("/trial/apply.log"))

    def test_the_only_ovpn_file_in_the_home_directory_is_offered(self):
        openvpn = next(m for m in discover(REPO) if m.name == "openvpn")
        config = next(q for q in openvpn.questions if q.var == "openvpn_config")
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"HOME": home}):
            self.assertIn(config.initial(), (None, ""))
            folder = Path(home) / "my vpn"
            folder.mkdir()
            (folder / "one.ovpn").touch()
            self.assertEqual(config.initial(), str(folder / "one.ovpn"))
            self.assertTrue(openvpn.detected())
            (folder / "two.ovpn").touch()                        # which one is for the user to say
            self.assertIn(config.initial(), (None, ""))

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
