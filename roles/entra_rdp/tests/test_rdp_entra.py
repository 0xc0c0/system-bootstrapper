"""rdp-entra against stand-ins: run with `python3 -m unittest discover -s roles/entra_rdp/tests`.

xfreerdp3, xrdb, i3-msg and the browser are small scripts in a scratch directory that log
how they were called. The Windows computer is a thread that answers like an Entra-joined
one as far as the TLS handshake, with certificates made by the openssl command. So no
display, no FreeRDP and no network is needed.
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "files" / "rdp-entra"
sys.dont_write_bytecode = True   # keeps a __pycache__ out of files/, which the role installs from
loader = importlib.machinery.SourceFileLoader("rdp_entra", str(SCRIPT))
rdp_entra = importlib.util.module_from_spec(importlib.util.spec_from_loader("rdp_entra", loader))
sys.modules["rdp_entra"] = rdp_entra        # dataclasses look their module up there
loader.exec_module(rdp_entra)

DEVICE = "0f0e0d0c-1111-2222-3333-444455556666"
URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize?x=1&y=2"

# Without $SB_FAKE/xfreerdp.says the session simply works. Each line of .status is one start.
XFREERDP = r"""#!/bin/sh
if [ "$1" = /version ]; then echo "This is FreeRDP version $(cat "$SB_FAKE/version") (n/a)"; exit 0; fi
echo start >> "$SB_FAKE/xfreerdp.starts"
printf '%s\n' "$@" > "$SB_FAKE/xfreerdp.options"
echo "$FREERDP_AAD_BROWSER $RDP_ENTRA_BROWSER" > "$SB_FAKE/xfreerdp.browser"
cat "$SB_FAKE/xfreerdp.says" 2>/dev/null
status=$(sed -n "$(grep -c . "$SB_FAKE/xfreerdp.starts")p" "$SB_FAKE/xfreerdp.status" 2>/dev/null)
exit "${status:-0}"
"""

LOGGER = """#!/bin/sh
echo "$*$FREERDP_AAD_BROWSER$RDP_ENTRA_BROWSER" >> "$SB_FAKE/{name}.log"
"""


class Computer(threading.Thread):
    """A Windows computer up to the point where its certificate is known."""

    ENTRA = bytes.fromhex("030000130ed000001234000200080010000000")     # offered, and chosen
    NOT_JOINED = bytes.fromhex("030000130ed000001234000300080001000000")    # what a real Windows 11 said

    def __init__(self, certificate: Path):
        super().__init__(daemon=True)
        self.certificate, self.reply = certificate, self.ENTRA
        self.hang_up = 0            # so many handshakes fail before one is answered
        self.asked, self.ciphers = [], []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.start()

    def run(self):
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:         # closed: the test is over
                return
            with sock, contextlib.suppress(OSError):
                sock.settimeout(5)
                self.asked.append(sock.recv(64))
                sock.sendall(self.reply)
                if self.reply != self.ENTRA:
                    continue
                if self.hang_up:
                    self.hang_up -= 1
                    sock.recv(1)
                    continue
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.set_ciphers("DEFAULT:AES256-GCM-SHA384")
                context.load_cert_chain(self.certificate, self.certificate.with_suffix(".key"))
                with context.wrap_socket(sock, server_side=True) as secured:
                    self.ciphers.append(secured.cipher()[0])
                    secured.recv(1)


class Launcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.certificates = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))

        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=cls.certificates, check=True, capture_output=True)

        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem",
                "-subj", "/CN=MS-Organization-P2P-Access [2026]")
        for name in ("host", "other"):
            openssl("genrsa", "-out", f"{name}.key", "2048")
        (cls.certificates / "renewed.key").write_text((cls.certificates / "host.key").read_text())
        openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "own.key", "-out", "own.pem", "-subj", "/CN=PC-1")
        for name in ("host", "renewed", "other"):       # `renewed` is the next day's, for the same key
            openssl("req", "-x509", "-CA", "ca.pem", "-CAkey", "ca.key", "-key", f"{name}.key", "-out", f"{name}.pem",
                    "-days", "1", "-subj", f"/DC=tenant/CN={DEVICE}", "-addext", "subjectAltName=DNS:PC-1,DNS:PC-1.lan")

    def setUp(self):
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        commands = {"xfreerdp3": XFREERDP, "xrdb": '#!/bin/sh\nprintf "Xft.dpi:\\t166\\n*color0: #000\\n"\n'}
        commands.update({name: LOGGER.format(name=name) for name in ("i3-msg", "firefox-esr", "notify-send")})
        for name, text in commands.items():
            path = self.scratch / "bin" / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
            path.chmod(0o755)
        self.write("version", "3.34.1\n")
        self.enterContext(mock.patch.dict(os.environ, {
            "PATH": f"{self.scratch / 'bin'}:/usr/bin:/bin",
            "SB_FAKE": str(self.scratch),
            "XDG_CONFIG_HOME": str(self.scratch / "config"),
            "XDG_STATE_HOME": str(self.scratch / "state"),
            "XDG_RUNTIME_DIR": str(self.scratch),
        }))
        self.enterContext(mock.patch.object(rdp_entra, "HELPER", self.scratch / "xfreerdp.options"))
        self.write("xfreerdp.options", "")
        self.said = []
        self.enterContext(mock.patch.object(rdp_entra, "say", self.said.append))
        self.computer = Computer(self.certificates / "host.pem")
        self.addCleanup(self.computer.listener.close)
        self.place = f"127.0.0.1:{self.computer.port}"
        self.settings = {"hosts": [{"name": "PC-1", "address": self.place, "user": "someone@example.org"}]}

    def write(self, name, text):
        (self.scratch / name).write_text(text)

    def read(self, name):
        path = self.scratch / name
        return path.read_text() if path.exists() else ""

    def run_launcher(self, *argv):
        path = self.scratch / "config" / "rdp-entra" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.settings))
        self.said.clear()
        self.printed = io.StringIO()
        with contextlib.redirect_stdout(self.printed):
            return rdp_entra.main(list(argv))

    def options(self):
        return self.read("xfreerdp.options").splitlines()

    def starts(self):
        return len(self.read("xfreerdp.starts").splitlines())

    # --- What FreeRDP is told -------------------------------------------------------------

    def test_the_sign_in_is_for_the_name_and_the_connection_goes_to_the_address(self):
        self.assertEqual(self.run_launcher(), 0)
        options = self.options()
        self.assertEqual(options[:3], [f"/v:{self.place}", "/sec:aad", "/server-name:PC-1"])
        for wanted in ("/u:someone@example.org", f"/azure:auth-helper:{rdp_entra.HELPER}", "+clipboard",
                       "+dynamic-resolution", "/scale-desktop:175", "/scale:180", "/sound", "-grab-keyboard",
                       "/wm-class:rdp-entra", "/t:PC-1"):
            self.assertIn(wanted, options)
        self.assertEqual(self.computer.asked, [rdp_entra.OFFER])

    def test_only_the_certificate_that_was_seen_is_accepted(self):
        # `ignore` and `tofu` would make FreeRDP accept any certificate from Microsoft's sign-in, too.
        self.run_launcher()
        done = subprocess.run(["openssl", "x509", "-in", self.certificates / "host.pem", "-noout", "-fingerprint", "-sha256"],
                              capture_output=True, text=True, check=True)
        fingerprint = done.stdout.strip().split("=")[1].replace(":", "").lower()
        self.assertEqual([option for option in self.options() if option.startswith("/cert")],
                         [f"/cert:deny,fingerprint:sha256:{fingerprint}"])

    def test_settings_and_the_command_line_shape_the_options(self):
        self.settings.update(grab_keyboard=True, sound=False, scale=150, share="/srv/share", args=["/multimon"])
        self.assertEqual(self.run_launcher("PC-1", "--user", "other@example.org", "--", "/f"), 0)
        options = self.options()
        self.assertEqual(options[-2:], ["/multimon", "/f"])
        for wanted in ("/u:other@example.org", "/scale-desktop:150", "/scale:140", "/drive:host,/srv/share"):
            self.assertIn(wanted, options)
        for unwanted in ("-grab-keyboard", "/sound", "/microphone"):
            self.assertNotIn(unwanted, options)

    def test_a_computer_whose_handshake_openssl_refuses_gets_one_without_a_signature(self):
        self.computer.hang_up = 1
        self.assertEqual(self.run_launcher(), 0)
        self.assertEqual(self.computer.ciphers, ["AES256-GCM-SHA384"])
        self.assertIn("/tls:enforce:1.2,ciphers:AES256-GCM-SHA384", self.options())
        self.computer.hang_up = 2
        self.assertEqual(self.run_launcher(), 1)
        self.assertIn("no secure connection comes about", self.said[-1])

    # --- Which computer -------------------------------------------------------------------

    def chosen(self, *asked):
        target = rdp_entra.choose({**rdp_entra.DEFAULTS, **self.settings}, *asked)
        return target.name, target.place, target.user

    def test_saved_computers_are_found_and_others_are_taken_as_they_are(self):
        self.settings = {"user": "me@example.org", "hosts": [
            {"name": "PC-1", "address": "10.0.0.5"},
            {"name": "PC-2", "address": "[fd00::2]:3390", "user": "two@example.org"},
            {"name": "PC-3"}]}
        for asked, wanted in (
            (("", "", ""), ("PC-1", "10.0.0.5", "me@example.org")),
            (("pc-2", "", ""), ("PC-2", "[fd00::2]:3390", "two@example.org")),
            (("PC-3", "", ""), ("PC-3", "PC-3", "me@example.org")),
            (("PC-3:3390", "", ""), ("PC-3", "PC-3:3390", "me@example.org")),
            (("PC-1", "localhost:3390", "x@example.org"), ("PC-1", "localhost:3390", "x@example.org")),
            (("new.example.org", "", ""), ("new.example.org", "new.example.org", "me@example.org")),
        ):
            with self.subTest(asked=asked):
                self.assertEqual(self.chosen(*asked), wanted)
        self.settings["hosts"] = []
        with self.assertRaisesRegex(rdp_entra.Trouble, "Which computer"):
            self.chosen("", "", "")

    def test_a_name_entra_cannot_know_is_refused_with_the_command_that_works(self):
        for name in (self.place, f"localhost:{self.computer.port}"):
            with self.subTest(name=name):
                self.assertEqual(self.run_launcher(name), 1)
                self.assertIn(f"rdp-entra PC-1 --address {name}", self.said[-1])
        self.assertEqual(self.starts(), 0)
        for name, known in (("PC-1", True), ("pc_1.example.org", True), ("localhost.localdomain", False),
                            ("10.0.0.5", False), ("::1", False), ("a b", False), ("", False), ("x" * 64, False)):
            with self.subTest(name=name):
                self.assertEqual(rdp_entra.names_a_computer(name), known)

    def test_what_answers_is_not_what_was_meant(self):
        for reply, wanted in ((Computer.NOT_JOINED, "does not offer Entra sign-in"),
                              (b"SSH-2.0-OpenSSH_10.0\r\n", "does not speak Remote Desktop"),
                              (b"", "does not speak Remote Desktop")):
            with self.subTest(wanted=wanted, reply=reply):
                self.computer.reply = reply
                self.assertEqual(self.run_launcher(), 1)
                self.assertIn(wanted, self.said[-1])
        self.computer.listener.close()
        with socket.create_server(("127.0.0.1", 0)) as free:
            nobody = "127.0.0.1:%d" % free.getsockname()[1]
        self.assertEqual(self.run_launcher("PC-1", "--address", nobody), 1)
        self.assertIn("connection refused", self.said[-1])
        self.assertEqual(self.starts(), 0)

    # --- Is it still the same computer ----------------------------------------------------

    def test_a_computer_is_recognised_by_its_key_and_not_by_its_certificate(self):
        self.assertEqual(self.run_launcher(), 0)
        self.assertRegex(self.said[0], r"^PC-1 is new here. From now on it is recognised by its key, SHA256:\S{43}\.$")
        self.computer.certificate = self.certificates / "renewed.pem"
        self.assertEqual(self.run_launcher(), 0)
        self.assertEqual(self.said, [])
        self.computer.certificate = self.certificates / "other.pem"
        self.assertEqual(self.run_launcher(), 1)
        self.assertIn("does not have the key that PC-1 had", self.said[-1])
        self.assertIn("same device id as before", self.said[-1])
        self.assertIn("rdp-entra --forget PC-1", self.said[-1])
        self.assertEqual(self.starts(), 2)
        self.assertEqual(self.run_launcher("--check"), 1)
        self.assertIn("NOT the one it had", self.printed.getvalue())
        self.assertEqual(self.run_launcher("--forget"), 0)
        self.assertEqual(self.run_launcher(), 0)
        self.assertEqual(self.starts(), 3)

    def test_a_new_certificate_of_windows_own_is_told_from_a_new_one_of_entras(self):
        self.run_launcher()
        for name, wanted in (("other", "joined to Entra anew"), ("own", "as it does twice a year")):
            with self.subTest(name=name):
                self.computer.certificate = self.certificates / f"{name}.pem"
                self.assertEqual(self.run_launcher(), 1)
                self.assertIn(wanted, self.said[-1])

    def test_the_check_of_the_key_can_be_switched_off(self):
        self.settings["check_key"] = False
        for name in ("host", "other"):
            self.computer.certificate = self.certificates / f"{name}.pem"
            self.assertEqual(self.run_launcher(), 0)
            self.assertEqual(self.said, [])

    def test_check_tells_what_the_computer_shows(self):
        self.assertEqual(self.run_launcher("--check"), 0)
        told = self.printed.getvalue()
        self.assertTrue(told.startswith(f"PC-1 answers at {self.place} and offers Entra sign-in\n"), told)
        for wanted in ("MS-Organization-P2P-Access [2026]", DEVICE, "PC-1, PC-1.lan", "not seen before"):
            self.assertIn(wanted, told)
        self.assertEqual(self.read("state/rdp-entra/known-computers.json"), "")      # looking is not connecting
        self.assertEqual(self.starts(), 0)

    # --- The browser ----------------------------------------------------------------------

    def test_freerdp_gets_rdp_entra_itself_as_the_browser_and_that_opens_the_real_one(self):
        self.run_launcher()
        self.assertEqual(self.read("xfreerdp.browser"), f"{rdp_entra.MYSELF} firefox-esr\n")
        ours = {rdp_entra.HELPER_BROWSER: "rdp-entra", rdp_entra.BROWSER: "firefox-esr"}
        with mock.patch.dict(os.environ, ours), warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)        # it is left running on purpose
            self.assertEqual(rdp_entra.main([URL]), 0)
        for _ in range(100):        # it is not waited for, because it stays open
            if self.read("firefox-esr.log"):
                break
            time.sleep(0.05)
        self.assertEqual(self.read("firefox-esr.log"), URL + "\n")

    def test_a_browser_that_is_not_there(self):
        self.settings["browser"] = "nosuchbrowser"
        self.assertEqual(self.run_launcher(), 1)
        self.assertIn("nosuchbrowser", self.said[-1])
        self.assertEqual(self.computer.asked, [])

    # --- What goes wrong ------------------------------------------------------------------

    def test_a_freerdp_that_cannot_do_it(self):
        self.write("version", "3.15.0\n")
        self.assertEqual(self.run_launcher(), 1)
        self.assertIn("FreeRDP 3.15.0 cannot sign in through the browser by itself", self.said[-1])
        self.write("version", "3.34.1\n")
        with mock.patch.object(rdp_entra, "HELPER", self.scratch / "nowhere"):
            self.assertEqual(self.run_launcher(), 1)
        self.assertIn("nowhere is missing", self.said[-1])
        (self.scratch / "bin" / "xfreerdp3").unlink()
        with mock.patch.dict(os.environ, {"PATH": str(self.scratch / "bin")}):
            self.assertEqual(self.run_launcher(), 1)
        self.assertIn("FreeRDP is not installed", self.said[-1])
        self.assertEqual(self.computer.asked, [])

    def test_failures_are_explained(self):
        invalid = "[ERROR] Authentication result: SEC_E_INVALID_TOKEN (0x80090308)\n"
        for version, status, says, wanted in (
            ("3.34.1", 155, invalid, "entra_rdp_build: true"),
            ("3.35.1", 155, invalid, "did not accept the sign-in: SEC_E_INVALID_TOKEN (0x80090308)"),
            ("3.34.1", 9, "", r'/add "AzureAD\someone@example.org"'),
            ("3.34.1", 155, 'x "error_description": "AADSTS53000: Your device is not compliant."\n',
             "Microsoft refused the sign-in. AADSTS53000: Your device is not compliant."),
            ("3.34.1", 155, "navigate failed: timeout\n", "within three minutes"),
            ("3.34.1", 147, "", "The connection to PC-1 broke."),
            ("3.34.1", 131, "", "FreeRDP ended with status 131."),
        ):
            with self.subTest(wanted=wanted):
                self.write("version", f"{version}\n")
                self.write("xfreerdp.starts", "")
                self.write("xfreerdp.status", f"{status}\n")
                self.write("xfreerdp.says", says)
                self.assertEqual(self.run_launcher(), 1)
                self.assertIn(wanted, self.said[-1])
                self.assertIn(str(self.scratch / "state" / "rdp-entra" / "pc-1.log"), self.said[-1])
                self.assertEqual(self.starts(), 1)
                self.assertEqual(self.read("state/rdp-entra/pc-1.log"), says)

    def test_a_computer_that_hung_up_while_the_browser_waited(self):
        target = rdp_entra.Target("PC-1", "10.0.0.5")
        opened = "[INFO] navigate: opening https://login.microsoftonline.com/\n"
        self.assertIn("about two minutes", rdp_entra.explain(147, opened, target, (3, 34, 1), 121))
        self.assertEqual(rdp_entra.explain(147, opened, target, (3, 34, 1), 12), "The connection to PC-1 broke.")

    def test_an_answer_of_microsofts_that_came_in_pieces_is_asked_for_once_more(self):
        self.write("xfreerdp.says", "[ERROR] could not read response\n")
        self.write("xfreerdp.status", "155\n0\n")
        self.assertEqual(self.run_launcher(), 0)
        self.assertEqual(self.starts(), 2)
        self.write("xfreerdp.starts", "")
        self.write("xfreerdp.status", "155\n155\n")
        self.assertEqual(self.run_launcher(), 1)
        self.assertEqual(self.starts(), 2)
        self.assertIn("twice in a row", self.said[-1])

    def test_sessions_that_end_in_windows_are_no_failures(self):
        for status in (0, 1, 2, 3, 5, 11, 12):
            with self.subTest(status=status):
                self.write("xfreerdp.starts", "")
                self.write("xfreerdp.status", f"{status}\n")
                self.assertEqual(self.run_launcher(), 0)

    def test_a_second_start_shows_the_window_that_is_open(self):
        with rdp_entra.only_one(rdp_entra.Target("PC-1.example.org", "10.0.0.5")):
            self.assertEqual(self.run_launcher(), 0)
        self.assertEqual(self.said, ["PC-1 is open already."])
        self.assertEqual(self.read("i3-msg.log"), '[class="^rdp-entra$" title="^PC-1$"] focus\n')
        self.assertEqual(self.starts(), 0)
        self.assertEqual(self.run_launcher(), 0)        # and once that one is closed, it opens again
        self.assertEqual(self.starts(), 1)


class Saying(unittest.TestCase):
    def test_started_from_a_menu_it_shows_a_notification(self):
        with tempfile.TemporaryDirectory() as scratch:
            command = Path(scratch) / "notify-send"
            command.write_text(LOGGER.format(name="notify-send"))
            command.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{scratch}:/usr/bin:/bin", "SB_FAKE": scratch}), \
                    contextlib.redirect_stderr(io.StringIO()) as printed:
                rdp_entra.say("Hello.")
            self.assertEqual(printed.getvalue(), "rdp-entra: Hello.\n")
            self.assertTrue((Path(scratch) / "notify-send.log").read_text().endswith("Remote Desktop Hello.\n"))


if __name__ == "__main__":
    unittest.main()
