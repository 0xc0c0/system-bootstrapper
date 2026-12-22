"""Tests for sb-displays, with made-up monitors and a stand-in for every command it
runs, so nothing here touches the real desktop.

    python3 -m unittest discover -s roles/displays/tests
"""

import importlib.machinery
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parent.parent / "files" / "sb-displays"

sys.dont_write_bytecode = True   # keeps a __pycache__ out of files/
_loader = importlib.machinery.SourceFileLoader("sb_displays", str(TOOL))
tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("sb_displays", _loader))
sys.modules["sb_displays"] = tool   # dataclasses look their module up
_loader.exec_module(tool)

# Two monitors of the same model, one above the other, to the right of an ultrawide.
# output: serial, native width and height, width and height in mm, id of the native mode
MONITORS = {
    "DP-0": ("LOWER4K", 3840, 2160, 607, 345, "0x21d"),
    "DP-2": ("UPPER4K", 3840, 2160, 607, 345, "0x21d"),
    "DP-4": ("WIDE34", 3440, 1440, 800, 335, "0x238"),
}
CONFIG = """
cursor_size = 42
cursor_theme = "breeze_cursors"

[[monitor]]
name = "ultrawide"
serial = "WIDE34"
x = 0
y = 250
scale = 1.15

[[monitor]]
name = "upper"
serial = "UPPER4K"
x = 800
y = 0
scale = 1.725

[[monitor]]
name = "lower"
serial = "LOWER4K"
x = 800
y = 345
scale = 1.725
primary = true
"""
ROW = {"DP-0": "3840x2160+0+0", "DP-2": "3840x2160+3840+0", "DP-4": "3440x1440+7680+0"}          # as X starts
DESK = {"DP-0": "3840x2160+5160+2160", "DP-2": "3840x2160+5160+0", "DP-4": "5160x2160+0+1592"}   # as configured


def edid(serial, width_mm, height_mm):
    """The parts of a monitor's data block that the tool reads."""
    data = bytearray(128)
    data[54:56] = b"\x01\x01"
    data[66], data[67] = width_mm & 0xFF, height_mm & 0xFF
    data[68] = (width_mm >> 4 & 0xF0) | height_mm >> 8
    data[72:90] = b"\0\0\0\xff\0" + (serial + "\n").ljust(13).encode()
    return bytes(data)


def xrandr(places, gone=(), monitors=MONITORS):
    """What `xrandr --verbose` prints. A place of None means connected but blank; a
    monitor in `gone` is disconnected, though X may still keep a place for it."""
    text = "Screen 0: minimum 8 x 8, current 11120 x 2160, maximum 32767 x 32767\n"
    for name in ("DP-0", "DP-1", "DP-2", "DP-3", "DP-4"):
        connected, place = name in places and name not in gone, places.get(name)
        serial, width, height, width_mm, height_mm, mode = monitors.get(name, ("", 0, 0, 0, 0, ""))
        text += f"{name} {'connected' if connected else 'disconnected'}{' primary' if name == 'DP-0' else ''}"
        text += f" {place} ({mode}) normal" if place else ""
        text += " (normal left inverted right x axis y axis)"
        text += f" {width_mm}mm x {height_mm}mm\n" if place else "\n"
        text += ("\tIdentifier: 0x21c\n\tTransform:  1.000000 0.000000 0.000000\n"
                 "\t            0.000000 1.000000 0.000000\n\t            0.000000 0.000000 1.000000\n"
                 "\t           filter: \n")
        if connected:
            block = edid(serial, width_mm, height_mm).hex()
            text += "\tEDID: \n" + "".join(f"\t\t{block[i:i + 32]}\n" for i in range(0, 256, 32))
            for (w, h, number, hertz, flags) in (
                    (width, height, mode, "60.00", " +preferred"), (width, height, "0x30a", "30.00", ""),
                    (1920, 1080, "0x30b", "60.00", "")):
                text += (f"  {w}x{h} ({number}) 533.250MHz +HSync -VSync{flags}\n"
                         f"        h: width  {w} start 3888 end 3920 total 4000 skew    0 clock 133.31KHz\n"
                         f"        v: height {h} start 2163 end 2168 total 2222           clock  {hertz}Hz\n")
    return text


def outputs(places, gone=(), monitors=MONITORS):
    with mock.patch.object(tool, "run", return_value=xrandr(places, gone, monitors)):
        return tool.read_outputs()


def config(text=CONFIG):
    return tool.tomllib.loads(text)


def planned(outs, settings):
    scale, placed, main = tool.plan(outs, settings)
    return scale, {p.name: f"{p.w}x{p.h}+{p.x}+{p.y}" for p in placed}, main.name


def without(name, places=ROW):
    return {other: place for other, place in places.items() if other != name}


class Planning(unittest.TestCase):
    desk = (1.725, {"ultrawide": DESK["DP-4"], "upper": DESK["DP-2"], "lower": DESK["DP-0"]}, "lower")

    def test_the_configured_desk(self):
        self.assertEqual(planned(outputs(ROW), config()), self.desk)

    def test_a_blank_monitor_does_not_change_the_plan(self):
        for name in ROW:
            with self.subTest(blank=name):
                self.assertEqual(planned(outputs({**ROW, name: None}), config()), self.desk)

    def test_swapped_cables_do_not_swap_the_monitors(self):
        swapped = {**MONITORS, "DP-0": MONITORS["DP-2"], "DP-2": MONITORS["DP-0"]}
        self.assertEqual(planned(outputs(ROW, monitors=swapped), config()), self.desk)

    def test_the_scale_stays_when_a_monitor_is_missing(self):
        for name, main in (("DP-0", None), ("DP-2", "lower"), ("DP-4", "lower")):
            with self.subTest(missing=name):
                scale, _, now_main = planned(outputs(without(name)), config())
                self.assertEqual(scale, 1.725)
                self.assertIn(now_main, [main] if main else ["ultrawide", "upper"])

    def test_a_missing_monitor_leaves_no_gap(self):
        self.assertEqual(planned(outputs(without("DP-4")), config())[1],
                         {"upper": "3840x2160+0+0", "lower": "3840x2160+0+2160"})
        row = "".join(f'[[monitor]]\noutput = "{name}"\nx = {x}\ny = 0\nscale = {scale}\n'
                      for name, x, scale in (("DP-0", 0, 1.65), ("DP-2", 607, 1.65), ("DP-4", 1214, 1.1)))
        self.assertEqual(planned(outputs(without("DP-2")), config(row))[1]["DP-4"], "5160x2160+3840+0")

    def test_other_scales_still_touch(self):
        places = planned(outputs(ROW), config(CONFIG.replace("1.15", "1.3")))[1]
        self.assertEqual(places["ultrawide"].split("x")[0], places["upper"].split("+")[1])

    def test_without_a_config_the_order_is_kept(self):
        scale, places, _ = planned(outputs(ROW), {})
        self.assertAlmostEqual(scale, 1.65)
        self.assertEqual((places["DP-0"], places["DP-2"]), ("3840x2160+0+0", "3840x2160+3840+0"))
        self.assertTrue(places["DP-4"].endswith("+7680+0"), places)

    def test_an_unknown_monitor_goes_on_the_right(self):
        settings = config()
        settings["monitor"] = settings["monitor"][1:]
        self.assertTrue(planned(outputs(ROW), settings)[1]["DP-4"].endswith("+3840+0"))

    def test_mistakes_in_the_config_are_explained(self):
        overlap = '[[monitor]]\noutput = "DP-0"\nx = 0\ny = 0\n[[monitor]]\noutput = "DP-2"\nx = 100\ny = 0\n'
        with self.assertRaisesRegex(tool.DisplayError, "on top of each other"):
            planned(outputs(without("DP-4")), config(overlap))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            for text, message in (("[[monitor]]\nx = 1\ny = 1\n", "needs a serial"),
                                  ('[[monitor]]\noutput = "a"\nx = 1\n', "needs y"), ("[[mon", "config.toml")):
                path.write_text(text)
                with self.subTest(text=text), self.assertRaisesRegex(tool.DisplayError, message):
                    tool.load_config(path)

    def test_the_nvidia_filter_only_goes_on_a_shrunk_monitor(self):
        lower = "DPY-0: nvidia-auto-select @3840x2160 +5160+2160 {ViewPortIn=3840x2160, ViewPortOut=3840x2160+0+0}"
        wide = "DPY-4: nvidia-auto-select @5160x2160 +0+1592 {ViewPortIn=5160x2160, ViewPortOut=3440x1440+0+0"
        placed = tool.plan(outputs(ROW), config())[1]
        with mock.patch.object(tool, "run", return_value=f"id=50, source=RandR :: {lower}, {wide}}}") as run:
            tool.set_nvidia_filter(placed, "BicubicTriangular")
        self.assertEqual(run.call_args.args[-1],
                         f"CurrentMetaMode={lower}, {wide}, ResamplingMethod=BicubicTriangular}}")


# Stand-ins. $T is the test's own folder: xrandr holds what the monitors show, log what was done.
STAND_INS = {
    "xrandr": """
        case "$1" in
          --verbose) exec cat "$T/xrandr" ;;
          --dpi) echo "xrandr $*" >> "$T/log"
                 [ "$BREAK" = xrandr ] && { echo "Configure crtc 2 failed" >&2; exit 1; }
                 cp "$T/xrandr" "$T/xrandr.previous"; cp "$T/xrandr.applied" "$T/xrandr" ;;
          *)     echo "xrandr $*" >> "$T/log"
                 [ ! -e "$T/xrandr.previous" ] || cp "$T/xrandr.previous" "$T/xrandr" ;;
        esac
        [ ! -p "$T/events" ] || echo '{"change":"unspecified"}' > "$T/events" """,
    "xrdb": """
        case "$*" in
          -query) exec cat "$T/xrdb" ;;
          *-merge*) { grep -v -e ^Xft -e ^Xcursor "$T/xrdb"; cat; } > "$T/xrdb.new"; mv "$T/xrdb.new" "$T/xrdb" ;;
          *-load*) cat > "$T/xrdb" ;;
        esac""",
    "xdpyinfo": 'echo "  dimensions:    11120x2160 pixels (1776x${HEIGHT_MM:-352} millimeters)"',
    "nvidia-settings": 'echo "id=50 :: DPY-0: x +0+0 {ViewPortIn=1x1}"',
    "xsettingsd": 'trap : HUP; echo "xsettingsd starts" >> "$T/log"; while :; do sleep 0.2; done',
    "xset": 'cat "$T/xset"',
    "i3-msg": """
        case "$*" in *get_version*|*get_tree*|*subscribe*) ;; *) echo "i3-msg $*" >> "$T/log" ;; esac
        [ -e "$T/no-i3" ] && exit 1
        if [ -e "$T/restarting" ]; then
          [ $(( $(date +%s%N) - $(cat "$T/restarting") )) -lt 800000000 ] && exit 1
          rm -f "$T/restarting"
        fi
        case "$*" in
          restart) date +%s%N > "$T/restarting"; exit 1 ;;
          *get_tree*) exec cat "$T/tree" ;;
          *subscribe*) echo subscribed >> "$T/log"; exec cat "$T/events" ;;
        esac""",
    "i3-sensible-terminal": """
        n=$(( $(cat "$T/opened") + 1 )); echo $n > "$T/opened"; echo "sample opens" >> "$T/log"
        new=$(seq -f '{"window":%g}' -s, 101 $((100 + n)))
        bar="{\\"type\\":\\"dockarea\\",\\"nodes\\":[{\\"window\\":5$n}]}"
        echo "{\\"nodes\\":[{\\"window\\":7,\\"focused\\":true},$bar,$new]}" > "$T/tree"
        while [ -e "$XDG_RUNTIME_DIR/sb-displays/samples" ]; do sleep 0.1; done
        echo "sample closes" >> "$T/log" """,
    "i3-nagbar": """
        echo "bar $*" >> "$T/log"
        while [ $# -gt 0 ]; do
          [ "$1" = -B ] && [ "$2" = "$CLICK" ] && { sleep 0.3; sh -c "$3"; }
          shift
        done
        exec sleep 30""",
}


class Desktop(unittest.TestCase):
    """A pretend X session with i3, showing the monitors in a row."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="sb-displays-test-"))
        for name in ("bin", "run", "config/sb-displays"):
            (self.folder / name).mkdir(parents=True)
        for name, body in STAND_INS.items():
            self.write(f"bin/{name}", "#!/bin/sh\n" + body + "\n").chmod(0o755)
        source = TOOL.read_text()
        self.assertIn("SETTLE_SECONDS = 2 ", source)
        self.write("bin/sb-displays", source.replace("SETTLE_SECONDS = 2 ", "SETTLE_SECONDS = 0.3 ")).chmod(0o755)
        self.config = self.write("config/sb-displays/config.toml", CONFIG)
        self.write("xrandr", xrandr(ROW))
        self.write("xrandr.applied", xrandr(DESK))
        self.write("xrdb", "*customization:\t-color\n")
        self.write("xset", "  DPMS is Enabled\n  Monitor is On\n")
        self.write("tree", '{"nodes":[{"window":7,"focused":true}]}')
        self.write("opened", "0")
        self.write("log", "")
        # No DISPLAY here, so even a missing stand-in could not reach a real desktop.
        self.env = {"PATH": f"{self.folder}/bin:/usr/bin:/bin", "T": str(self.folder), "HOME": str(self.folder),
                    "XDG_RUNTIME_DIR": f"{self.folder}/run", "XDG_CONFIG_HOME": f"{self.folder}/config",
                    "XDG_SESSION_TYPE": "x11"}

    def tearDown(self):
        subprocess.run(["pkill", "-f", str(self.folder)])
        shutil.rmtree(self.folder, ignore_errors=True)

    def write(self, name, text):
        path = self.folder / name
        path.write_text(text)
        return path

    def start(self, *args, **env):
        return subprocess.Popen([str(self.folder / "bin/sb-displays"), *args], env={**self.env, **env},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def finish(self, *args, **env):
        process = self.start(*args, **env)
        out, err = process.communicate(timeout=20)
        return process.returncode, out, err

    def log(self):
        return (self.folder / "log").read_text()

    def applied(self):
        return self.log().count("xrandr --dpi")

    def wait_for(self, condition, what, seconds=10):
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline, f"still waiting for {what}\n{self.log()}")
            time.sleep(0.05)

    def assertUndone(self):
        last = [line for line in self.log().splitlines() if line.startswith("xrandr")][-1]
        for part in ("--fbmm 1776x352", "DP-0 --mode 0x21d --rotate normal --pos 0x0 --transform none --primary",
                     "DP-2 --mode 0x21d --rotate normal --pos 3840x0 --transform none",
                     "DP-4 --mode 0x238 --rotate normal --pos 7680x0 --transform none"):
            self.assertIn(part, last)
        self.assertEqual((self.folder / "xrdb").read_text(), "*customization:\t-color\n")
        self.assertFalse((self.folder / "run/sb-displays/xsettingsd.conf").exists())


class Applying(Desktop):
    def test_apply(self):
        self.assertEqual(self.finish("apply"), (0, "", ""))
        self.assertIn("--output DP-4 --mode 0x238 --rotate normal --pos 0x1592 --scale-from 5160x2160", self.log())
        self.assertEqual((self.folder / "xrdb").read_text(), "*customization:\t-color\n"
                         "Xft.dpi: 166\nXcursor.size: 72\nXcursor.theme: breeze_cursors\n")
        settings = (self.folder / "run/sb-displays/xsettingsd.conf").read_text()
        self.assertIn("Xft/DPI 169984\n", settings)
        self.assertNotIn("restart", self.log())   # 156 to 166 DPI hardly shows in the bar
        status = self.finish("status")[1]
        self.assertIn("in use now", status)
        self.assertRegex(status, r"ultrawide +DP-4 .* serial WIDE34\n")

    def test_a_second_apply_does_nothing(self):
        self.finish("apply")
        before = self.log()
        self.assertEqual(self.finish("apply"), (0, "", ""))
        self.assertEqual(self.log(), before)

    def test_apply_at_login_before_i3_runs(self):
        (self.folder / "no-i3").touch()
        started = time.monotonic()
        self.assertEqual(self.finish("apply", HEIGHT_MM="572"), (0, "", ""))   # 96 DPI: i3 would be restarted
        self.assertLess(time.monotonic() - started, 3)                         # nor does it wait for i3
        self.assertEqual(self.applied(), 1)
        self.assertNotIn("i3-msg", self.log())
        self.assertIn("xsettingsd starts", self.log())

    def test_apply_gives_up_the_space_of_an_unplugged_monitor(self):
        self.config.write_text("".join(
            f'[[monitor]]\noutput = "{name}"\nx = {x}\ny = 0\nscale = 1.65\n'
            for name, x in (("DP-0", 0), ("DP-2", 607), ("DP-4", 1214))))
        row = {**ROW, "DP-4": "3440x1440+7680+0"}
        self.write("xrandr.applied", xrandr(row))
        self.finish("apply")
        self.write("xrandr", xrandr(row, gone=["DP-4"]))   # the other two are where they belong
        self.finish("apply")
        self.assertEqual(self.applied(), 2)
        self.assertIn("--output DP-4 --off", self.log())

    def test_wayland_is_refused(self):
        code, _, err = self.finish("apply", XDG_SESSION_TYPE="wayland")
        self.assertEqual((code, self.log()), (1, ""))
        self.assertIn("Wayland", err)


class Previewing(Desktop):
    def test_keep(self):
        code, out, err = self.finish("preview", "--seconds", "20", CLICK="Keep it")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Kept. Reopen any terminals", out)
        self.assertNotIn("--fbmm", self.log())
        self.wait_for(lambda: self.log().count("sample closes") == 3, "the samples to close")
        self.assertEqual((self.log().count("sample opens"), self.log().count("floating enable")), (3, 3))
        self.assertNotRegex(self.log(), r"\[id=5\d\]")                      # a bar is not a sample
        self.assertEqual(self.log().count("i3-msg [id=7] focus"), 2)        # after the layout and after the samples

    def test_undo(self):
        code, out, _ = self.finish("preview", "--seconds", "20", CLICK="Undo now")
        self.assertEqual(code, 0)
        self.assertIn("Undone.", out)
        self.assertIn("config.toml still has the settings you just tried", out)
        self.assertUndone()

    def test_no_answer_undoes_it(self):
        self.assertIn("Undone.", self.finish("preview", "--seconds", "1")[1])
        self.assertUndone()

    def test_once_set_up_open_terminals_follow_along(self):
        self.finish("apply")
        _, out, _ = self.finish("preview", "--seconds", "20", CLICK="Undo now")
        self.assertNotIn("stay small", self.log())
        self.assertNotIn("still has the settings", out)   # they were in use already
        self.assertIn("Xft/DPI 169984\n", (self.folder / "run/sb-displays/xsettingsd.conf").read_text())

    def test_i3_is_waited_for_when_it_restarts(self):
        code, out, err = self.finish("preview", "--seconds", "20", CLICK="Undo now", HEIGHT_MM="572")   # 96 DPI
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Undone.", out)
        self.assertEqual((self.log().count("i3-msg restart"), self.log().count("sample opens")), (2, 3))

    def test_closing_the_terminal_does_not_stop_the_undo(self):
        process = self.start("preview", "--seconds", "2")
        self.wait_for(lambda: "bar " in self.log(), "the preview")
        process.kill()
        process.communicate()
        self.assertNotIn("--fbmm", self.log())
        self.wait_for(lambda: "--fbmm" in self.log() and "xsettingsd.conf" not in os.listdir(
            self.folder / "run/sb-displays"), "the undo")
        self.assertUndone()

    def test_stopping_the_worker_undoes_it(self):
        process = self.start("preview", "--seconds", "20")
        self.wait_for(lambda: "bar " in self.log(), "the preview")
        worker = subprocess.run(["pgrep", "-P", str(process.pid)], capture_output=True, text=True).stdout.split()[0]
        os.kill(int(worker), signal.SIGTERM)
        self.assertIn("was undone", process.communicate(timeout=15)[1])
        self.assertUndone()

    def test_a_refused_layout_is_undone(self):
        code, _, err = self.finish("preview", "--seconds", "20", BREAK="xrandr")
        self.assertEqual(code, 1)
        self.assertIn("Configure crtc 2 failed", err)
        self.assertUndone()

    def test_without_a_way_to_answer_it_is_undone(self):
        (self.folder / "bin/i3-nagbar").unlink()
        self.env["PATH"] = f"{self.folder}/bin"
        for name in ("sh", "cat", "cp", "mv", "grep", "date", "rm", "python3", "sleep", "env", "seq"):
            (self.folder / "bin" / name).symlink_to(shutil.which(name))
        self.assertEqual(self.finish("preview", "--seconds", "20")[0], 1)
        self.assertUndone()


class Watched(Desktop):
    """The watcher has started and applied the layout once."""
    at_first, once_applied = ROW, DESK

    def setUp(self):
        super().setUp()
        self.write("xrandr", xrandr(self.at_first))
        self.write("xrandr.applied", xrandr(self.once_applied))
        os.mkfifo(self.folder / "events")
        self.events = os.open(self.folder / "events", os.O_RDWR)   # keeps the stream open
        self.watcher = self.watch()
        self.wait_for(lambda: self.applied() == 1, "the first apply")
        time.sleep(1)

    def tearDown(self):
        self.watcher.kill()
        self.watcher.wait()
        os.close(self.events)
        super().tearDown()

    def watch(self):
        with open(self.folder / "log", "a") as log:
            return subprocess.Popen([str(self.folder / "bin/sb-displays"), "watch"], env=self.env,
                                    stdout=log, stderr=log)

    def change(self, places, gone=()):
        """The monitors change, and i3 says so."""
        self.write("xrandr.next", xrandr(places, gone)).rename(self.folder / "xrandr")
        os.write(self.events, b'{"change":"unspecified"}\n')

    def assertLeftAlone(self, times=1):
        time.sleep(1.2)
        self.assertEqual(self.applied(), times, self.log())
        self.assertIsNone(self.watcher.poll(), "the watcher stopped")


class Watching(Watched):
    def test_its_own_change_is_left_alone(self):
        self.assertLeftAlone()

    def test_monitors_that_sleep_and_return_are_left_alone(self):
        self.change(DESK, gone=["DP-4"])
        self.assertLeftAlone()
        self.change(DESK, gone=["DP-0", "DP-2", "DP-4"])
        self.assertLeftAlone()
        self.change(DESK)
        self.assertLeftAlone()

    def test_a_monitor_that_returns_blank_is_put_back(self):
        self.change(DESK, gone=["DP-2"])
        self.assertLeftAlone()
        self.change({**DESK, "DP-2": None})
        self.wait_for(lambda: self.applied() == 2, "the layout to be applied again")
        self.assertLeftAlone(2)

    def test_a_brief_dropout_is_noticed(self):
        self.change(DESK, gone=["DP-2"])
        time.sleep(0.15)
        self.change({**DESK, "DP-2": None})
        self.wait_for(lambda: self.applied() == 2, "the layout to be applied again")

    def test_it_waits_for_sleeping_monitors_to_wake(self):
        self.write("xset", "  DPMS is Enabled\n  Monitor is Off\n")
        self.change(DESK, gone=["DP-2"])
        time.sleep(1)
        self.change({**DESK, "DP-2": None})
        self.assertLeftAlone()
        self.write("xset", "  DPMS is Enabled\n  Monitor is On\n")
        self.wait_for(lambda: self.applied() == 2, "the layout to be applied again")

    def test_a_monitor_switched_off_by_hand_stays_off(self):
        by_hand = {**DESK, "DP-4": None}
        self.change(by_hand)
        self.assertLeftAlone()
        self.change(by_hand, gone=["DP-4"])   # with no picture it goes to sleep
        self.assertLeftAlone()
        self.change(by_hand)
        self.assertLeftAlone()

    def test_an_undone_preview_is_left_alone(self):
        self.config.write_text(CONFIG.replace("1.15", "1.3"))
        self.write("xrandr.applied", xrandr({**DESK, "DP-4": "4565x1911+0+1500"}))
        self.assertIn("Undone.", self.finish("preview", "--seconds", "20", CLICK="Undo now")[1])
        self.assertLeftAlone(2)   # once at the start, once by the preview
        self.change(DESK, gone=["DP-4"])
        self.assertLeftAlone(2)
        self.change(DESK)
        self.assertLeftAlone(2)

    def test_it_leaves_with_i3_and_the_next_login_takes_over(self):
        follower = self.watch()
        time.sleep(1)
        self.assertEqual(self.log().count("subscribed"), 1)   # never two at once
        self.watcher.terminate()
        self.wait_for(lambda: self.log().count("subscribed") == 2, "the second watcher")
        self.assertIsNone(follower.poll())
        follower.kill()
        follower.wait()


class WatchingFromTwoMonitors(Watched):
    at_first, once_applied = without("DP-2"), without("DP-2", DESK)

    def test_a_monitor_switched_on_after_login_is_added(self):
        self.write("xrandr.applied", xrandr(DESK))
        self.change({**DESK, "DP-2": None})
        self.wait_for(lambda: self.applied() == 2, "the layout to be applied again")
        self.assertIn("--output DP-2 --mode 0x21d --rotate normal --pos 5160x0", self.log())
        self.assertLeftAlone(2)


if __name__ == "__main__":
    unittest.main()
