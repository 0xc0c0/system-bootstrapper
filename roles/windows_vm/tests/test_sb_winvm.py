"""sb-winvm against stand-in commands: run with `python3 -m unittest discover -s roles/windows_vm/tests`.

virsh, xfreerdp3, virt-viewer, xrdb, xprop and i3-msg are small scripts in a scratch
directory that log how they were called, so no VM, no display and no network is needed.
"""

import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "files" / "sb-winvm"
sys.dont_write_bytecode = True   # keeps a __pycache__ out of files/, which the role installs from
loader = importlib.machinery.SourceFileLoader("sb_winvm", str(SCRIPT))
sb_winvm = importlib.util.module_from_spec(importlib.util.spec_from_loader("sb_winvm", loader))
loader.exec_module(sb_winvm)

PASSWORD = 'pass word & <x> "q" \\b #h'

VIRSH = r"""#!/bin/sh
# Stand-in virsh: the VM's state is the content of $SB_FAKE/state.
echo "$*" >> "$SB_FAKE/virsh.log"
shift 2    # --connect URI
case "$1" in
  domstate) cat "$SB_FAKE/state" ;;
  start|resume|dompmwakeup) echo running > "$SB_FAKE/state" ;;
  shutdown) echo "Domain is being shutdown" ;;
  domblklist)
    printf ' Type   Device   Target   Source\n----\n file   cdrom    sda      /images/windows.iso\n file   disk     vda      /images/win11.qcow2\n'
    if [ -e "$SB_FAKE/answer-disc" ]; then printf ' file   cdrom    sdc      /images/sb-win11-unattend.iso\n'; fi ;;
  domblkinfo) printf 'Capacity:       137438953472\nAllocation:     %s\nPhysical:       0\n' "$(cat "$SB_FAKE/allocation" 2>/dev/null || echo 11811160064)" ;;
  domifaddr)
    case "$4" in
      lease) printf ' Name       MAC address          Protocol     Address\n----\n vnet1      52:54:00:00:00:01    ipv4         192.168.122.50/24\n' ;;
      agent) printf ' Name       MAC address          Protocol     Address\n----\n Loopback Pseudo-Interface 1 N/A ipv4 127.0.0.1/8\n Ethernet   52:54:00:00:00:01    ipv4         192.168.122.50/24\n Ethernet   52:54:00:00:00:01    ipv6         fe80::1/64\n' ;;
      arp) echo "error: stand-in: no ARP table" >&2; exit 1 ;;
    esac ;;
  *) echo "stand-in virsh: unexpected: $*" >&2; exit 2 ;;
esac
"""

# The real client reads its options, one per line, from the file descriptor it is given.
XFREERDP = r"""#!/bin/sh
echo "$*" > "$SB_FAKE/xfreerdp.argv"
fd=${1#/args-from:fd:}
cat <&"$fd" > "$SB_FAKE/xfreerdp.options"
exit "$(cat "$SB_FAKE/xfreerdp.status" 2>/dev/null || echo 0)"
"""

LOGGER = """#!/bin/sh
echo "$*" >> "$SB_FAKE/{name}.log"
"""

# Stand-in i3-msg. Without $SB_FAKE/i3.json there is no i3 to talk to. With it, that file
# is the one window i3 manages: its border as i3 reports it, and whether i3 hides the
# border at the screen's edge. Like i3, it takes border widths in pixels of a 96 dpi
# screen and scales them up.
I3_MSG = r"""#!/usr/bin/env python3
import json, math, os, re, sys
fake = os.environ["SB_FAKE"]
args = sys.argv[1:]
with open(f"{fake}/i3-msg.log", "a") as log:
    log.write(" ".join(args) + "\n")
try:
    state = json.load(open(f"{fake}/i3.json"))
except FileNotFoundError:
    sys.exit(1)
if args == ["-t", "get_version"]:
    print("{}")
elif args == ["-t", "get_tree"]:
    drawn = state["default"] if state["width"] < 0 else state["width"]
    edge = 0 if state["hidden"] or state["border"] == "none" else drawn
    width, height = (2560, 1440) if state["fullscreen"] else (1280 - 2 * edge, 1440 - 2 * edge)
    if state.get("floating"):
        width, height = 1024, 768
    window = {"id": 7, "window": 4194306, "name": state["title"], "nodes": [], "floating_nodes": [],
              "window_properties": {"class": "sb-winvm", "title": state["title"]},
              "border": state["border"], "current_border_width": state["width"],
              "fullscreen_mode": state["fullscreen"], "window_rect": {"x": edge, "y": edge, "width": width, "height": height}}
    print(json.dumps({"id": 1, "nodes": [{"id": 2, "nodes": [window] if state["mapped"] else [], "floating_nodes": []}]}))
else:
    command = re.fullmatch(r"\[con_id=7\] (border|fullscreen) (\w+)(?: (\d+))?", args[0])
    if not command:
        sys.exit(1)
    what, how, number = command.groups()
    if what == "fullscreen":
        state["fullscreen"] = int(how == "enable")
    else:
        scale = state["dpi"] / 96
        scaled = lambda logical: logical if scale < 1.25 else math.ceil(scale * logical)
        state["border"] = how
        state["width"] = 0 if how == "none" else scaled(int(number)) if number else -1
    json.dump(state, open(f"{fake}/i3.json", "w"))
"""

# Stand-in xprop: the window's size hints say that the session resizes once it was asked
# as often as $SB_FAKE/resizable-after says, and never without that file.
XPROP = r"""#!/bin/sh
echo "$*" >> "$SB_FAKE/xprop.log"
asked=$(grep -c . "$SB_FAKE/xprop.log")
if [ -e "$SB_FAKE/resizable-after" ] && [ "$asked" -ge "$(cat "$SB_FAKE/resizable-after")" ]; then
  printf 'WM_NORMAL_HINTS(WM_SIZE_HINTS):\n\t\tprogram specified minimum size: 320 by 320\n'
else
  printf 'WM_NORMAL_HINTS(WM_SIZE_HINTS):\n\t\tprogram specified minimum size: 1 by 1\n'
fi
"""


class Launcher(unittest.TestCase):
    def setUp(self):
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        commands = {"virsh": VIRSH, "xfreerdp3": XFREERDP, "i3-msg": I3_MSG, "xprop": XPROP,
                    "xrdb": '#!/bin/sh\nprintf "Xft.dpi:\\t166\\n*color0: #000\\n"\n'}
        commands.update({name: LOGGER.format(name=name) for name in ("virt-viewer", "notify-send")})
        for name, text in commands.items():
            path = self.scratch / "bin" / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
            path.chmod(0o755)
        (self.scratch / "state").write_text("running\n")
        self.settings = {"name": "win11", "user": "coco", "password": PASSWORD, "wait_seconds": 0}
        self.enterContext(mock.patch.dict(os.environ, {
            "PATH": f"{self.scratch / 'bin'}:/usr/bin:/bin",
            "SB_FAKE": str(self.scratch),
            "SB_WINVM_CONFIG": str(self.scratch / "config.json"),
            "XDG_RUNTIME_DIR": str(self.scratch),
        }))
        # Whether Remote Desktop "answers", and what the launcher said.
        self.answers = True
        self.enterContext(mock.patch.object(sb_winvm.socket, "create_connection", self.connect))
        self.said = []
        self.enterContext(mock.patch.object(sb_winvm, "say", self.said.append))
        self.enterContext(mock.patch.object(sb_winvm.time, "sleep", lambda _seconds: None))
        self.enterContext(mock.patch.object(sb_winvm.sys.stdin, "isatty", lambda: False))
        self.replaced_by = None
        self.enterContext(mock.patch.object(sb_winvm.os, "execvp", self.replace))

    def connect(self, address, timeout=None):
        if not self.answers:
            raise OSError("stand-in: nobody listens")
        self.asked = address
        return mock.Mock()

    def replace(self, program, argv):
        self.replaced_by = argv
        return 0

    def run_launcher(self, *argv):
        (self.scratch / "config.json").write_text(json.dumps(self.settings))
        with mock.patch.object(sb_winvm.sys, "argv", ["sb-winvm", *argv]):
            return sb_winvm.main()

    def read(self, name):
        path = self.scratch / name
        return path.read_text() if path.exists() else ""

    def options(self):
        return self.read("xfreerdp.options").splitlines()

    def test_a_running_vm_is_opened_over_remote_desktop(self):
        self.assertEqual(self.run_launcher(), 0)
        self.assertEqual(self.asked, ("192.168.122.50", 3389))
        options = self.options()
        self.assertEqual(options[0], "/v:192.168.122.50")
        for wanted in ("/u:coco", "/d:", f"/p:{PASSWORD}", "/cert:ignore", "+dynamic-resolution", "-grab-keyboard",
                       "/scale-desktop:175", "/scale:180", "+clipboard", "/sound", "/wm-class:sb-winvm",
                       "/t:Windows (win11)"):
            self.assertIn(wanted, options)
        # The password travels through the pipe only, never on a command line.
        self.assertRegex(self.read("xfreerdp.argv"), r"^/args-from:fd:\d+\n$")
        self.assertNotIn("start", self.read("virsh.log"))
        self.assertEqual(self.said, [])

    def test_a_vm_that_is_off_is_started_first(self):
        (self.scratch / "state").write_text("shut off\n")
        self.assertEqual(self.run_launcher(), 0)
        self.assertIn("--connect qemu:///system start win11\n", self.read("virsh.log"))
        self.assertEqual(self.said, ["Starting win11."])
        self.assertTrue(self.options())

    def test_settings_shape_the_options(self):
        self.settings.update(grab_keyboard=True, sound=False, scale=150, share="/srv/share",
                             args=["/multimon"], port=3390)
        self.assertEqual(self.run_launcher("--", "/f"), 0)
        options = self.options()
        self.assertEqual(options[0], "/v:192.168.122.50:3390")
        self.assertEqual(options[-2:], ["/multimon", "/f"])
        self.assertIn("/scale-desktop:150", options)
        self.assertIn("/scale:140", options)
        self.assertIn("/drive:host,/srv/share", options)
        for unwanted in ("-grab-keyboard", "/sound", "/microphone"):
            self.assertNotIn(unwanted, options)

    def test_scaling_follows_the_dpi_of_the_session(self):
        self.assertEqual(sb_winvm.scale_percent("auto"), 175)       # the stand-in xrdb says 166 dpi
        self.assertEqual(sb_winvm.scale_percent(40), 100)
        self.assertEqual(sb_winvm.scale_percent("900"), 500)
        with mock.patch.dict(os.environ, {"PATH": str(self.scratch / "empty")}):    # no xrdb at all
            self.assertEqual(sb_winvm.scale_percent("auto"), 100)

    def test_the_guest_own_loopback_is_not_an_address(self):
        machine = sb_winvm.Machine({**sb_winvm.DEFAULTS, **self.settings})
        self.assertEqual(machine.addresses(), ["192.168.122.50"])

    def test_without_remote_desktop_the_own_screen_is_opened(self):
        self.answers = False
        self.run_launcher()
        self.assertEqual(self.replaced_by, ["virt-viewer", "--connect", "qemu:///system", "--", "win11"])
        self.assertEqual(self.options(), [])
        self.assertIn("did not answer", self.said[-1])
        # The lock is gone, or the next start would only say "open already".
        self.replaced_by = None
        self.answers = True
        self.assertEqual(self.run_launcher(), 0)
        self.assertTrue(self.options())

    def test_a_vm_without_windows_shows_its_own_screen(self):
        (self.scratch / "allocation").write_text("196608\n")     # an empty qcow2 file
        self.run_launcher()
        self.assertEqual(self.replaced_by[0], "virt-viewer")
        self.assertEqual(self.options(), [])
        self.assertEqual(self.said, ["Windows is not installed on win11 yet. Opening the VM's own screen."])
        # Started by hand, it goes past the installer DVD unless a key is pressed.
        self.said.clear()
        (self.scratch / "state").write_text("shut off\n")
        self.run_launcher("--console")
        self.assertIn("start win11\n", self.read("virsh.log"))
        self.assertIn('press a key in its window at "Press any key to boot from CD or DVD"', self.said[-1])
        # A disk that libvirt tells nothing about is no reason to keep Remote Desktop shut.
        (self.scratch / "allocation").write_text("-\n")
        self.replaced_by = None
        self.assertEqual(self.run_launcher(), 0)
        self.assertIsNone(self.replaced_by)
        self.assertTrue(self.options())

    def test_an_unattended_install_that_never_finished_is_not_started(self):
        (self.scratch / "allocation").write_text("196608\n")
        (self.scratch / "answer-disc").write_text("")
        (self.scratch / "state").write_text("shut off\n")
        for argv in ((), ("--console",)):
            with self.subTest(argv=argv):
                self.said.clear()
                self.assertEqual(self.run_launcher(*argv), 4)
                self.assertNotIn("start win11\n", self.read("virsh.log"))
                self.assertIsNone(self.replaced_by)
                self.assertEqual(self.said, ["Windows is not installed on win11: its unattended install did not "
                                             "finish. To start it over, run: sb apply -m windows_vm"])
        # While it runs, its own screen shows how far Windows Setup got.
        self.said.clear()
        (self.scratch / "state").write_text("running\n")
        self.run_launcher()
        self.assertEqual(self.replaced_by[0], "virt-viewer")
        self.assertEqual(self.said, ["Windows is not installed on win11 yet. Opening the VM's own screen."])
        # With Windows on the disk, the answer disc that is still in the drive means nothing.
        (self.scratch / "allocation").write_text("11811160064\n")
        (self.scratch / "state").write_text("shut off\n")
        self.replaced_by = None
        self.assertEqual(self.run_launcher(), 0)
        self.assertIn("start win11\n", self.read("virsh.log"))
        self.assertTrue(self.options())

    def test_console_mode_and_a_vm_without_remote_desktop(self):
        self.run_launcher("--console")
        self.assertEqual(self.replaced_by[0], "virt-viewer")
        self.replaced_by = None
        self.settings["rdp"] = False
        self.run_launcher()
        self.assertEqual(self.replaced_by[0], "virt-viewer")
        self.assertEqual(self.options(), [])

    # --- Under i3: the window is made to change size once Windows takes size changes ---

    def i3_manages(self, **window):
        state = {"title": "Windows (win11)", "mapped": True, "border": "normal", "width": 4, "default": 4,
                 "dpi": 166, "hidden": False, "fullscreen": 0, **window}
        (self.scratch / "i3.json").write_text(json.dumps(state))
        (self.scratch / "resizable-after").write_text("3\n")

    def settle(self):
        sb_winvm.settle_size(mock.Mock(poll=lambda: None), "Windows (win11)")
        asked = self.read("i3-msg.log").splitlines()
        state = json.loads(self.read("i3.json"))
        return [line for line in asked if not line.startswith("-t ")], (state["border"], state["width"], state["fullscreen"])

    def test_under_i3_the_border_is_widened_and_put_back(self):
        self.i3_manages()                       # a title bar and a border of 2, drawn 4 wide at 166 dpi
        commands, left = self.settle()
        # The width it has (which changes nothing), one more, and back.
        self.assertEqual(commands, ["[con_id=7] border normal 2", "[con_id=7] border normal 3",
                                    "[con_id=7] border normal 2"])
        self.assertEqual(left, ("normal", 4, 0))
        # Put back only once the session takes size changes, which the third look showed.
        self.assertEqual(len(self.read("xprop.log").splitlines()), 3)
        self.assertIn("-id 4194306 WM_NORMAL_HINTS", self.read("xprop.log"))

    def test_other_border_styles_are_put_back_as_they_were(self):
        for window, wanted in (
            ({"border": "pixel", "width": 7}, ["border pixel 4", "border pixel 5", "border pixel 4"]),
            ({"border": "none", "width": 0}, ["border pixel 1", "border none"]),
            ({"border": "pixel", "width": -1}, ["border pixel 3", "border pixel"]),     # i3's default width
        ):
            with self.subTest(window=window):
                (self.scratch / "i3-msg.log").unlink(missing_ok=True)
                (self.scratch / "xprop.log").unlink(missing_ok=True)
                self.i3_manages(**window)
                commands, left = self.settle()
                self.assertEqual(commands, [f"[con_id=7] {command}" for command in wanted])
                self.assertEqual(left, (window["border"], window["width"], 0))

    def test_a_border_that_i3_hides_gives_way_to_full_screen(self):
        self.i3_manages(hidden=True)
        commands, left = self.settle()
        self.assertEqual(commands, ["[con_id=7] border normal 2", "[con_id=7] border normal 3",
                                    "[con_id=7] border normal 2",
                                    "[con_id=7] fullscreen enable", "[con_id=7] fullscreen disable"])
        self.assertEqual(left, ("normal", 4, 0))

    def test_a_border_drawn_at_another_dpi_is_still_put_back(self):
        self.i3_manages(dpi=96, width=2)        # i3 started at 96 dpi; the session says 166 by now
        commands, left = self.settle()
        # 166 dpi suggests a width of 1; i3 shows that to be wrong before anything is changed for good.
        self.assertEqual(commands, ["[con_id=7] border normal 1", "[con_id=7] border normal 2",
                                    "[con_id=7] border normal 3", "[con_id=7] border normal 2"])
        self.assertEqual(left, ("normal", 2, 0))

    def test_the_border_is_put_back_when_resizing_is_never_seen(self):
        self.i3_manages()
        (self.scratch / "resizable-after").unlink()
        commands, left = self.settle()
        self.assertEqual(left, ("normal", 4, 0))
        self.assertEqual(commands[-1], "[con_id=7] border normal 2")

    def test_a_window_that_needs_no_new_size_is_left_alone(self):
        for window in ({"fullscreen": 1}, {"floating": True}):
            with self.subTest(window=window):
                self.i3_manages(**window)
                self.assertEqual(self.settle()[0], [])
        self.assertEqual(self.read("xprop.log"), "")

    def test_without_i3_nothing_is_asked_of_it(self):
        sb_winvm.settle_size(mock.Mock(poll=lambda: None), "Windows (win11)")
        self.assertEqual(self.read("i3-msg.log"), "-t get_version\n")
        # A client that ends before its window shows up ends the wait for it.
        self.i3_manages(mapped=False)
        sb_winvm.settle_size(mock.Mock(poll=lambda: 134), "Windows (win11)")
        self.assertNotIn("border", self.read("i3-msg.log"))

    def test_a_refused_password_is_explained(self):
        (self.scratch / "xfreerdp.status").write_text("134\n")
        self.assertEqual(self.run_launcher(), 1)
        self.assertIn("did not accept the saved user name or password", self.said[-1])
        (self.scratch / "xfreerdp.status").write_text("138\n")
        self.assertEqual(self.run_launcher(), 1)
        self.assertIn("status 138", self.said[-1])

    def test_no_saved_password_and_no_terminal(self):
        self.settings["password"] = ""
        self.assertEqual(self.run_launcher(), 1)
        self.assertIn("No Windows password is saved", self.said[-1])
        self.assertEqual(self.options(), [])

    def test_a_second_start_shows_the_first_window(self):
        with open(self.scratch / "sb-winvm-win11.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.assertRaises(SystemExit) as left:
                self.run_launcher()
        self.assertEqual(left.exception.code, 0)
        self.assertEqual(self.read("i3-msg.log"), '[class="^sb-winvm$"] focus\n')
        self.assertEqual(self.said, ["win11 is open already."])
        self.assertEqual(self.options(), [])

    def test_status(self):
        def status():
            shown = io.StringIO()
            with contextlib.redirect_stdout(shown):
                code = self.run_launcher("--status")
            return code, shown.getvalue()

        self.assertEqual(status(), (0, "VM win11: running\naddress: 192.168.122.50\n"
                                       "Remote Desktop: answers on 192.168.122.50\n"))
        self.answers = False
        self.assertEqual(status()[0], 3)
        (self.scratch / "state").write_text("shut off\n")
        self.assertEqual(status(), (4, "VM win11: shut off\n"))

    def test_stop_asks_windows_to_shut_down(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_launcher("--stop"), 0)
        self.assertIn("shutdown win11\n", self.read("virsh.log"))

    def test_missing_settings_are_reported(self):
        with mock.patch.object(sb_winvm.sys, "argv", ["sb-winvm"]), self.assertRaises(SystemExit) as left:
            sb_winvm.main()
        self.assertIn("sb apply -m windows_vm", str(left.exception.code))

    def test_the_script_is_executable(self):
        self.assertTrue(SCRIPT.stat().st_mode & stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
