#!/usr/bin/env bash
# Integration test: run the real playbook against a scratch root and a scratch home.
#
#   1. A dry run on the empty tree must succeed and must write nothing.
#   2. Applying every module must succeed.
#   3. Applying again must change nothing, which is what "idempotent" means here.
#   4. A module that fails must not stop later modules, and handlers must still run.
#   5. Where virt-install and xorriso are installed: the Windows answer file packs into
#      an ISO, and the VM definition comes out as designed on libvirt's test driver.
#   6. Where xorriso and qemu-img are installed: the Windows VM is built for real, but
#      against stand-in virsh and virt-install commands (tests/stand-ins). A VM that
#      does not start, or does not boot from the DVD, must fail the module and leave
#      nothing behind, and so must an account name that Windows would refuse. The
#      next run must build the VM and stop pressing Enter as soon as the DVD boots.
#      A VM that runs is left alone; one that is off and still empty is built again,
#      but only if this module defined it; one that holds Windows is never built again.
#      Asking for an attended install then builds the empty VM again without its
#      answer disc, once, and asking for an unattended one brings the disc back.
#      The install discs are ejected once Windows' guest agent answers, not before,
#      and never from a VM that this module did not define; other discs stay in.
#   7. Answering no to "Turn IPv6 off" after a yes must undo it, and only once.
#   8. Where i3 is installed: an i3 key for the Windows VM that the user's config binds
#      already, here in a file it includes, must not be set up, on a second run either.
#      A free one must, and answering with no key must take it away again.
#   9. Answering no to "Open mail links in Thunderbird" after a yes must take Thunderbird
#      out of the default applications, once, and leave every other entry alone.
#  10. The VPN's configuration and login must become private and stay as they were, with
#      nothing of them in the output, and `sb-vpn` must hand OpenVPN the right options.
#      While either file is missing the module must say so and still finish.
#  11. apt must be able to read the sources and pins of the Entra sign-in module, and
#      what its browser hands a sign-in to must be what FreeRDP's helper would set up
#      itself. With another file that has Debian's backports, and every answer a no, it
#      must take its own things away again, once.
#
# Needs Ansible and network access to GitHub (oh-my-zsh, the dotfiles and cmm are cloned)
# and to Microsoft's package server (the key of its packages). Uses no sudo and touches nothing outside the scratch directory: package
# installs, services and other real-system tasks are skipped when sb_root is set.
#
#   tests/scratch-run.sh [scratch-dir]
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
work="${1:-$(mktemp -d -t sb-scratch.XXXXXX)}"
root="$work/root"
home="$work/home"
mkdir -p "$root/etc/default" "$root/etc/apt/sources.list.d" "$root/etc/apt/apt.conf.d" \
  "$root/etc/apt/preferences.d" "$root/etc/systemd/system" "$home"
mkdir -m 700 "$work/run"

# Start from this machine's real files where the modules edit in place.
cp /etc/default/grub "$root/etc/default/grub"
[ -f /etc/apt/sources.list ] && cp /etc/apt/sources.list "$root/etc/apt/sources.list"
[ -f /etc/apt/sources.list.d/debian.sources ] && cp /etc/apt/sources.list.d/debian.sources "$root/etc/apt/sources.list.d/"
[ -L /etc/localtime ] && ln -s "$(readlink -f /etc/localtime)" "$root/etc/localtime"
: > "$work/windows.iso"

# A VPN configuration as it may arrive on a new machine: readable by all, in a directory
# with a space in its name, and with its credentials file beside it.
mkdir -p "$home/vpn files"
printf 'client\nauth-user-pass .login # beside this file\n<key>\nSCRATCH-KEY\n</key>\n' > "$home/vpn files/corp.ovpn"
printf 'someone\nSCRATCH-PASSWORD\n' > "$home/vpn files/.login"
chmod 644 "$home/vpn files/corp.ovpn" "$home/vpn files/.login"
(cd "$home/vpn files" && sha256sum corp.ovpn .login) > "$work/vpn-files.sha256"

cd "$repo"
python3 - "$work" "$root" <<'PY'
import json, sys
from sblib.modules import discover
from sblib.util import REPO
work, root = sys.argv[1:3]
common = {"sb_root": root}
json.dump({
    **common,
    "sb_modules": [m.name for m in discover(REPO)],
    "git_user_name": "Scratch Test",
    "git_user_email": "scratch@example.invalid",
    "kernel_params_extra": "processor.max_cstate=1 scratch.test=1",
    "windows_vm_iso": f"{work}/windows.iso",
    "windows_vm_password": "scratch & <test>",
    "openvpn_config": f"{work}/home/vpn files/corp.ovpn",
    "openvpn_domain": "corp.example",
    "openvpn_dns": "192.0.2.1",
    "entra_rdp_host": "PC-1",
    "entra_rdp_address": "localhost:3390",
    "entra_rdp_user": "someone@example.org",
    "entra_rdp_broker": True,
    "base_apt_force_ipv4": True,
    "network_disable_ipv6": True,
}, open(f"{work}/vars.json", "w"))
json.dump({**common, "sb_modules": ["network"], "network_disable_ipv6": False},
          open(f"{work}/vars-ipv6-on.json", "w"))
json.dump({**common, "sb_modules": ["t_change_then_fail", "t_after"]},
          open(f"{work}/vars-keep-going.json", "w"))
json.dump({**common, "sb_modules": ["thunderbird"], "thunderbird_default_mail": False},
          open(f"{work}/vars-mail-off.json", "w"))
json.dump({**common, "sb_modules": ["entra_rdp"]}, open(f"{work}/vars-entra-none.json", "w"))
vpn = {**common, "sb_modules": ["openvpn"], "openvpn_domain": "corp.example", "openvpn_dns": "192.0.2.1"}
json.dump({**vpn, "openvpn_config": f"{work}/home/vpn files/corp.ovpn"}, open(f"{work}/vars-vpn.json", "w"))
json.dump({**vpn, "openvpn_config": f"{work}/home/nowhere/corp.ovpn"}, open(f"{work}/vars-vpn-none.json", "w"))
json.dump({**common, "sb_modules": ["windows_vm"], "windows_vm_iso": f"{work}/windows.iso",
           "windows_vm_password": "scratch & <test>"}, open(f"{work}/vars-vm-key.json", "w"))
# Stage 6 runs the module as on a real system (no sb_root), so every path it uses is
# given here, inside the scratch tree. The connection address is the harmless test
# driver in case a real virsh is ever reached.
vm_build = {
    "sb_modules": ["windows_vm"],
    "sb_needs_root": False,
    "windows_vm_connect": "test:///default",
    "windows_vm_packages": [],           # apt needs root; the stage needs xorriso installed
    "windows_vm_rdp_packages": [],
    "windows_vm_images": f"{work}/vm-build/images",
    "windows_vm_work_dir": f"{work}/vm-build/work",
    "windows_vm_iso": f"{work}/windows.iso",
    "windows_vm_virtio_url": f"file://{work}/vm-build/virtio-src.iso",
    "windows_vm_user": "tester",
    "windows_vm_password": "scratch & <test>",
    "windows_vm_boot_key_seconds": 3,
    "windows_vm_disk_gb": 1,
    "windows_vm_empty_disk_mib": 1,      # so that 2 MiB on the disk can stand for Windows
}
json.dump(vm_build, open(f"{work}/vars-vm-build.json", "w"))
json.dump({**vm_build, "windows_vm_user": "someone@example.org"}, open(f"{work}/vars-vm-badname.json", "w"))
json.dump({**vm_build, "windows_vm_disk_gb": 2}, open(f"{work}/vars-vm-rebuild.json", "w"))
json.dump({**vm_build, "windows_vm_install": "attended"}, open(f"{work}/vars-vm-attended.json", "w"))
PY

# Every per-user location is pointed into the scratch home, so nothing that honours
# XDG_* or GNUPGHOME can reach the real one. The runtime directory is a scratch one
# and no desktop is named, so no handler finds the session this is started from.
#   play <report-name> <vars-file> [ansible-playbook options...]
play() {
  local name="$1" vars="$2"
  shift 2
  HOME="$home" XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" \
    XDG_STATE_HOME="$home/.local/state" XDG_CACHE_HOME="$home/.cache" GNUPGHOME="$home/.gnupg" \
    XDG_CURRENT_DESKTOP= XDG_RUNTIME_DIR="$work/run" \
    ANSIBLE_CONFIG="$repo/ansible.cfg" ANSIBLE_CALLBACKS_ENABLED=sb_report \
    ANSIBLE_ROLES_PATH="$repo/roles:$repo/tests/roles" \
    ANSIBLE_LOCAL_TEMP="$work/ansible-tmp" ANSIBLE_REMOTE_TEMP="$work/ansible-tmp" \
    SB_REPORT_FILE="$work/report-$name.jsonl" \
    ansible-playbook site.yml --extra-vars "@$work/$vars" --extra-vars ansible_become=false "$@"
}

snapshot() {
  (cd "$work" && find root home -type f -exec sha256sum {} + | sort -k2)
}

echo "== 1. dry run on the empty tree: must succeed and write nothing"
snapshot > "$work/before-dry-run.txt"
play dry vars.json --check
snapshot > "$work/after-dry-run.txt"
if ! diff -u "$work/before-dry-run.txt" "$work/after-dry-run.txt"; then
  echo "FAILED: the dry run changed files (listed above)"
  exit 1
fi

echo "== 2. apply to $work"
play 1 vars.json
echo "== 3. apply again: must change nothing"
play 2 vars.json
cp "$home/.config/mimeapps.list" "$work/mimeapps-applied"

echo "== 4. a failing module: later modules and handlers must still run"
set +e
play keep-going vars-keep-going.json
keep_going_rc=$?
set -e

vm_stage=skipped
if command -v virt-install >/dev/null && command -v xorriso >/dev/null; then
  echo "== 5. Windows VM: answer ISO and VM definition"
  vm_stage=run
  mkdir -p "$work/vm"
  : > "$work/vm/sb-win11-windows.iso"
  : > "$work/vm/virtio-win.iso"
  : > "$work/vm/win11.qcow2"
  # The same options the module passes to xorriso.
  xorriso -as mkisofs -quiet -J -r -V SBUNATTEND -o "$work/vm/sb-win11-unattend.iso" \
    "$root/var/lib/libvirt/sb/win11/autounattend.xml" 2>/dev/null
  ANSIBLE_CONFIG="$repo/ansible.cfg" ANSIBLE_STDOUT_CALLBACK=default \
    ansible-playbook tests/vm-definition.yml --extra-vars "out=$work/vm/argv.json" >/dev/null
else
  echo "== 5. skipped: virt-install or xorriso is not installed"
fi

build_stage=skipped
vm_fail_rc=0
vm_noboot_rc=0
vm_badname_rc=0
if command -v xorriso >/dev/null && command -v qemu-img >/dev/null; then
  echo "== 6. Windows VM build against stand-in virsh and virt-install"
  build_stage=run
  state="$work/vm-build/state"
  mkdir -p "$work/vm-build/images" "$state"
  echo "not a real driver CD" > "$work/vm-build/virtio-src.iso"
  #   build <report-name> [vars-file]: one run of the module; the stand-ins' call log
  #   is kept per run
  build() {
    local rc=0
    PATH="$repo/tests/stand-ins:$PATH" SB_FAKE_LIBVIRT="$state" play "$1" "${2:-vars-vm-build.json}" || rc=$?
    mv "$state/calls" "$work/vm-build/calls-$1"
    return "$rc"
  }
  # An account name that Windows would refuse, at the end of Setup: nothing is made.
  set +e
  build vm-badname vars-vm-badname.json
  vm_badname_rc=$?
  set -e
  ls -A "$work/vm-build/images" > "$work/vm-build/made-for-badname"
  [ -e "$work/vm-build/work" ] && echo work >> "$work/vm-build/made-for-badname"
  # A VM that cannot be started, then one that never boots from the DVD.
  touch "$state/fail-start"
  set +e
  build vm-fail
  vm_fail_rc=$?
  set -e
  [ -e "$state/defined" ] && touch "$work/vm-build/left-behind"
  rm "$state/fail-start"
  touch "$state/no-dvd-boot"
  set +e
  build vm-noboot
  vm_noboot_rc=$?
  set -e
  { [ -e "$state/defined" ] || [ -e "$state/running" ]; } && touch "$work/vm-build/left-behind-noboot"
  rm "$state/no-dvd-boot"
  # The build, and a second run while "Windows Setup" is still at work.
  build vm-1
  build vm-2
  # Off and still empty, but without the definition this module saves: not its VM.
  rm "$state/running"
  mv "$work/vm-build/work/domain.xml" "$work/vm-build/domain.xml.aside"
  build vm-foreign
  mv "$work/vm-build/domain.xml.aside" "$work/vm-build/work/domain.xml"
  # Off and still empty, as after a Setup that failed: built again, with a disk of the
  # size wanted now, and from the ISO copy, because the download is gone.
  mv "$work/windows.iso" "$work/windows.iso.aside"
  build vm-3 vars-vm-rebuild.json
  mv "$work/windows.iso.aside" "$work/windows.iso"
  qemu-img info --output=json "$work/vm-build/images/win11.qcow2" > "$work/vm-build/disk-after-rebuild.json"
  # An attended install is wanted after all. While the VM runs, with its answer disc,
  # the user is told; once it is off, it is built again without the disc and not started.
  build vm-attended-running vars-vm-attended.json
  rm "$state/running"
  build vm-attended-1 vars-vm-attended.json
  cp "$state/disks" "$work/vm-build/disks-attended"
  [ -e "$state/running" ] && touch "$work/vm-build/attended-started"
  ls "$work/vm-build/images" "$work/vm-build/work" > "$work/vm-build/files-attended"
  # Asked for again, nothing happens: an attended VM waits for its owner.
  build vm-attended-2 vars-vm-attended.json
  # An unattended install after all: built again with the disc, and started.
  build vm-unattended-again
  cp "$state/disks" "$work/vm-build/disks-unattended-again"
  # Windows is on the disk. While the VM is off, and while Windows is still at its first
  # logon, which needs the driver CD, the discs stay in.
  qemu-io -f qcow2 -c "write 0 2M" "$work/vm-build/images/win11.qcow2" >/dev/null
  rm "$state/running"
  build vm-4
  touch "$state/running"
  build vm-5
  # Windows answers. Another disc is in a drive too, and the VM first counts as someone
  # else's, then as this module's own. A run after that has nothing left to do.
  touch "$state/agent"
  echo " sdd      $work/vm-build/images/office.iso" >> "$state/disks"
  cp "$state/disks" "$work/vm-build/disks-before-eject"
  mv "$work/vm-build/work/domain.xml" "$work/vm-build/domain.xml.aside"
  build vm-eject-foreign
  cp "$state/disks" "$work/vm-build/disks-foreign"
  mv "$work/vm-build/domain.xml.aside" "$work/vm-build/work/domain.xml"
  build vm-eject
  cp "$state/disks" "$work/vm-build/disks-after-eject"
  build vm-6
else
  echo "== 6. skipped: xorriso or qemu-img is not installed"
fi

echo "== 7. IPv6 off, then on again"
cp "$root/etc/default/grub" "$work/grub-ipv6-off"
[ -e "$root/etc/NetworkManager/conf.d/50-sb-network.conf" ] && touch "$work/ipv6-was-off"
play ipv6-on-1 vars-ipv6-on.json
play ipv6-on-2 vars-ipv6-on.json

key_stage=skipped
key_file="$home/.config/i3/config.d/30-windows-vm.conf"
if command -v i3 >/dev/null && [ -f "$home/.config/i3/config" ]; then
  echo "== 8. An i3 key for the Windows VM that is taken, then one that is free, then none"
  key_stage=run
  rm -f "$key_file"
  cp "$home/.config/i3/config" "$work/i3-config.orig"
  # What takes the key is in a file that the config includes by a relative path, which
  # i3 reads from the config's own directory.
  echo 'bindsym $mod+Shift+w exec true' > "$home/.config/i3/sb-test-taken.conf"
  echo 'include sb-test-taken.conf' >> "$home/.config/i3/config"
  play key-taken-1 vars-vm-key.json
  play key-taken-2 vars-vm-key.json
  [ -e "$key_file" ] && touch "$work/key-left-behind"
  cp "$work/i3-config.orig" "$home/.config/i3/config"
  rm -f "$home/.config/i3/sb-test-taken.conf"
  play key-free vars-vm-key.json
  [ -e "$key_file" ] && touch "$work/key-set-up"
  grep -qxF 'bindsym $mod+Shift+w exec --no-startup-id ~/.local/bin/sb-winvm' "$key_file" 2>/dev/null && touch "$work/key-file-bound"
  # The copy of the config that i3 was asked about must be gone again.
  [ -n "$(find "$home/.config/i3" -maxdepth 1 -name 'config.*' ! -name config.d)" ] && touch "$work/key-probe-left"
  play key-none vars-vm-key.json --extra-vars windows_vm_i3_key=
  [ -e "$key_file" ] && touch "$work/key-not-removed"
else
  echo "== 8. skipped: i3 is not installed"
fi

echo "== 9. Mail links no longer open in Thunderbird"
# Two entries of other programs: one for a kind of file that Thunderbird had, one beside.
sed -i 's|^message/rfc822=.*|message/rfc822=another-mail-program.desktop|' "$home/.config/mimeapps.list"
echo 'x-scheme-handler/https=a-browser.desktop' >> "$home/.config/mimeapps.list"
play mail-off-1 vars-mail-off.json
play mail-off-2 vars-mail-off.json

echo "== 10. The VPN's files: private and unread, then missing"
(cd "$home/vpn files" && sha256sum --quiet -c "$work/vpn-files.sha256") || touch "$work/vpn-files-changed"
stat -c %a "$home/vpn files/corp.ovpn" "$home/vpn files/.login" > "$work/vpn-modes"
chmod 644 "$home/vpn files/corp.ovpn" "$home/vpn files/.login"
play vpn vars-vpn.json --diff -vv > "$work/vpn-output"
mkdir -p "$work/vpn-bin"
printf '#!/bin/sh\nprintf "%%s\\n" "$@"\n' > "$work/vpn-bin/sudo"
chmod 755 "$work/vpn-bin/sudo"
PATH="$work/vpn-bin:$PATH" "$home/.local/bin/sb-vpn" --verb 4 > "$work/vpn-argv"
# The hook, against a stand-in resolvectl: first with the domain on the tunnel alone,
# then with a Wi-Fi connection that has it too.
cat > "$work/vpn-bin/resolvectl" <<'SH'
#!/bin/sh
echo "$*" >> "$VPN_CALLS"
[ "$*" = domain ] && printf 'Global:\nLink 2 (wlan0):%s\nLink 5 (tun0): ~corp.example\n' "$VPN_CLAIM"
exit 0
SH
chmod 755 "$work/vpn-bin/resolvectl"
hook() { dev=tun0 VPN_CALLS="$work/vpn-resolvectl" PATH="$work/vpn-bin:$PATH" "$root/etc/openvpn/sb-split-dns" 2>&1; }
VPN_CLAIM=' x.corp.example' hook > "$work/vpn-hook-alone"
VPN_CLAIM=' home.example corp.example' hook > "$work/vpn-hook-claimed"
mv "$home/vpn files/.login" "$home/vpn files/.login.aside"
play vpn-no-login vars-vpn.json
play vpn-none vars-vpn-none.json

echo "== 11. Remote Desktop with Entra sign-in: what apt and the browser make of it, then all answers no"
mkdir -p "$work/apt/lists/partial" "$work/apt/cache/archives/partial"
apt_options=(-o "Dir::Etc=$root/etc/apt" -o "Dir::State::Lists=$work/apt/lists" -o "Dir::Cache=$work/apt/cache")
# Only names what an update would fetch. A file that apt cannot read is an error or a warning.
{ apt-cache "${apt_options[@]}" policy && apt-get "${apt_options[@]}" --print-uris update; } > "$work/entra-apt" 2>&1 || true
stat -c %a "$home/.config/rdp-entra" "$home/.config/rdp-entra/config.json" > "$work/entra-modes"
cp "$home/.config/rdp-entra/config.json" "$work/entra-config.json"
[ -e "$home/.local/share/applications/rdp-entra.desktop" ] && touch "$work/entra-had-menu"
echo 'deb http://deb.debian.org/debian trixie-backports main' > "$root/etc/apt/sources.list.d/another.list"
play entra-none-1 vars-entra-none.json
play entra-none-2 vars-entra-none.json

python3 - "$work" "$root" "$keep_going_rc" "$vm_stage" "$build_stage" "$vm_fail_rc" "$vm_noboot_rc" "$vm_badname_rc" "$key_stage" <<'PY'
import importlib.machinery, importlib.util, json, os, stat, subprocess, sys
import xml.etree.ElementTree as ET
work, root, keep_going_rc, vm_stage = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
build_stage = sys.argv[5]
vm_fail_rc, vm_noboot_rc, vm_badname_rc = (int(value) for value in sys.argv[6:9])
key_stage = sys.argv[9]
home = f"{work}/home"

def load(name):
    with open(f"{work}/report-{name}.jsonl") as handle:
        return [json.loads(line) for line in handle]

def count(rows, status):
    return sum(row["status"] == status for row in rows)

problems = []
dry, first, second, keep = load("dry"), load(1), load(2), load("keep-going")
print(f"dry run: {count(dry, 'changed')} would change, {count(dry, 'ok')} ok, {count(dry, 'skipped')} skipped")
print(f"pass 1:  {count(first, 'changed')} changed, {count(first, 'ok')} ok, {count(first, 'skipped')} skipped")
print(f"pass 2:  {count(second, 'changed')} changed, {count(second, 'ok')} ok, {count(second, 'skipped')} skipped")

for name, rows in (("dry run", dry), ("pass 1", first), ("pass 2", second)):
    for row in rows:
        if row["status"] == "failed":
            problems.append(f"FAILED in {name}   {row['module']}: {row['task']}: {row['msg']}")
for row in second:
    if row["status"] == "changed":
        problems.append(f"NOT IDEMPOTENT   {row['module']}: {row['task']}")

# The Windows answer file must be XML that carries the password unharmed, although
# the test password holds characters that mean something in XML.
answer_file = f"{root}/var/lib/libvirt/sb/win11/autounattend.xml"
try:
    tree = ET.parse(answer_file)
    ns = {"u": "urn:schemas-microsoft-com:unattend"}
    passwords = {node.text for node in tree.iterfind(".//u:Password/u:Value", ns)}
    if passwords != {"scratch & <test>"}:
        problems.append(f"ANSWER FILE   passwords read back as {sorted(map(str, passwords))}")
    wcm = "{http://schemas.microsoft.com/WMIConfig/2002/State}keyValue"
    drivers = [(node.get(wcm), node.findtext("u:Path", namespaces=ns))
               for node in tree.iterfind(".//u:DriverPaths/u:PathAndCredentials", ns)]
    if drivers != [("1", "E:\\viostor\\w11\\amd64")]:
        problems.append(f"ANSWER FILE   driver paths came out as {drivers}")
    # Setup must be the only one to load the disk driver. A command that loaded it first
    # made Setup's own driver step fail with 0x80070103, which ended a real install.
    with open(answer_file) as handle:
        if "drvload" in handle.read() or tree.find(".//u:settings[@pass='windowsPE']//u:RunSynchronous", ns) is not None:
            problems.append("ANSWER FILE   a command runs before Setup's driver step; it must not load drivers")
    # At the first logon: the guest tools, then Remote Desktop. Windows cuts a command
    # off after 1024 characters.
    logon = [(node.findtext("u:Order", namespaces=ns), node.findtext("u:CommandLine", namespaces=ns))
             for node in tree.iterfind(".//u:FirstLogonCommands/u:SynchronousCommand", ns)]
    if ([order for order, _ in logon] != ["1", "2", "3"] or "virtio-win-guest-tools.exe" not in logon[0][1]
            or "fDenyTSConnections /t REG_DWORD /d 0" not in logon[1][1]
            or 'group="@FirewallAPI.dll,-28752" new enable=Yes' not in logon[2][1]
            or any(len(command) > 1024 for _, command in logon)):
        problems.append(f"ANSWER FILE   first-logon commands came out as {logon}")
    zones = [node.text for node in tree.iterfind(".//u:TimeZone", ns)]
    zone_file = os.path.realpath("/etc/localtime").split("/zoneinfo/")[-1]
    print(f"answer file: well-formed, password intact, time zone {zones[0] if zones else 'left to Setup'} (host: {zone_file})")
except (OSError, ET.ParseError) as error:
    problems.append(f"ANSWER FILE   {answer_file}: {error}")

# What opens the VM from the desktop: the launcher, its settings (private, and with the
# password unharmed), the menu entry and, where there is an i3 config, the key.
try:
    settings_file = f"{home}/.config/sb-winvm/config.json"
    with open(settings_file) as handle:
        settings = json.load(handle)
    wanted = {"name": "win11", "connect": "qemu:///system", "rdp": True, "password": "scratch & <test>",
              "scale": "auto", "grab_keyboard": False, "sound": True, "share": "", "args": [], "wait_seconds": 120}
    wrong = {key: settings.get(key) for key, value in wanted.items() if settings.get(key) != value}
    if wrong or not settings.get("user"):
        problems.append(f"SB-WINVM   settings came out wrong: {wrong or 'no user'}")
    modes = [stat.S_IMODE(os.stat(path).st_mode) for path in (settings_file, os.path.dirname(settings_file))]
    if modes != [0o600, 0o700]:
        problems.append(f"SB-WINVM   the settings can be read by others: modes {[oct(mode) for mode in modes]}")
    if not os.access(f"{home}/.local/bin/sb-winvm", os.X_OK):
        problems.append("SB-WINVM   the launcher is not executable")
    with open(f"{home}/.local/share/applications/sb-winvm.desktop") as handle:
        if f"Exec={home}/.local/bin/sb-winvm\n" not in handle.read():
            problems.append("SB-WINVM   the menu entry does not start the launcher")
    done = subprocess.run([f"{home}/.local/bin/sb-winvm", "--help"], capture_output=True, text=True)
    if done.returncode != 0 or "--console" not in done.stdout:
        problems.append(f"SB-WINVM   the launcher does not run: {done.stderr.strip()[-200:]}")
    print("sb-winvm: installed, with private settings and a menu entry")
except (OSError, ValueError) as error:
    problems.append(f"SB-WINVM   {error}")

# Stage 4: the playbook must report the failure, and everything else must have happened.
if keep_going_rc == 0:
    problems.append("KEEP-GOING   the playbook exited 0 although a module failed")
for marker, meaning in (
    ("t_change_then_fail.handler", "the failed module's handler did not run"),
    ("t_after", "the module after the failed one did not run"),
    ("t_after.handler", "the later module's handler did not run"),
):
    if not os.path.exists(f"{root}/{marker}"):
        problems.append(f"KEEP-GOING   {meaning}")
failed_in = {row["module"] for row in keep if row["status"] == "failed"}
if failed_in != {"t_change_then_fail"}:
    problems.append(f"KEEP-GOING   failures were recorded against {sorted(map(str, failed_in))}")
handler_owner = {row["task"]: row["module"] for row in keep if "handler ran" in row["task"]}
expected = {
    "Record that the failed module's handler ran": "t_change_then_fail",
    "Record that the later module's handler ran": "t_after",
}
if handler_owner != expected:
    problems.append(f"KEEP-GOING   handlers were recorded as {handler_owner}")

# Stage 5: the answer ISO must hold the file under the name Windows looks for, and the
# VM definition must have the devices in the designed order. libvirt's test driver
# does not model the q35 machine type or UEFI, so those two options are left out here.
if vm_stage == "run":
    with open(f"{work}/vm/sb-win11-unattend.iso", "rb") as handle:
        if "autounattend.xml".encode("utf-16-be") not in handle.read():   # the Joliet name
            problems.append("VM   the answer ISO does not hold autounattend.xml under that name")
    with open(f"{work}/vm/argv.json") as handle:
        argv = json.load(handle)
    command = [arg.replace("/var/lib/libvirt/images/", f"{work}/vm/")
                  .replace("--connect=qemu:///system", "--connect=test:///default")
               for arg in argv if not arg.startswith(("--machine=", "--boot="))]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode != 0:
        problems.append(f"VM   virt-install refused the options: {done.stderr.strip().splitlines()[-1]}")
    else:
        domain = ET.fromstring(done.stdout)
        disks = [(d.find("target").get("dev"), d.find("target").get("bus"), d.get("device"),
                  d.find("source").get("file").rsplit("/", 1)[-1],
                  d.find("boot").get("order") if d.find("boot") is not None else None)
                 for d in domain.iterfind("devices/disk")]
        wanted = [
            ("vda", "virtio", "disk", "win11.qcow2", "1"),
            ("sda", "sata", "cdrom", "sb-win11-windows.iso", "2"),     # D: in Windows Setup
            ("sdb", "sata", "cdrom", "virtio-win.iso", None),          # E:, named in the answer file
            ("sdc", "sata", "cdrom", "sb-win11-unattend.iso", None),
        ]
        if disks != wanted:
            problems.append(f"VM   the drives came out as {disks}")
        tpm = domain.find("devices/tpm")
        if tpm is None or tpm.get("model") != "tpm-crb" or tpm.find("backend").get("version") != "2.0":
            problems.append("VM   no TPM 2.0 device in the definition")
        if domain.find("devices/interface/model").get("type") != "virtio":
            problems.append("VM   the network card is not virtio")
        if domain.findtext("memory") != str(16 * 1024 * 1024):
            problems.append(f"VM   memory came out as {domain.findtext('memory')} KiB")

# Stage 6: the build against the stand-ins.
if build_stage == "run":
    build = f"{work}/vm-build"

    def calls(name):
        with open(f"{build}/calls-{name}") as handle:
            return [line.split()[3] if line.startswith("virsh --connect") else line.split()[0]
                    for line in handle]

    def failures(name):
        return [(row["task"], row["msg"]) for row in load(name) if row["status"] == "failed"]

    def notes(name):
        return [row["task"] for row in load(name) if row["status"] == "ok" and row["action"].endswith("debug")]

    def expect(name, wanted, what):
        if calls(name) != wanted:
            problems.append(f"VM BUILD   {what}: the calls were {calls(name)}")

    built = ["virt-install", "define", "start", "domblklist", "domblkstat", "send-key", "domblkstat"]

    # An account name Windows would refuse: reported before anything is made.
    failed = failures("vm-badname")
    if (vm_badname_rc == 0 or len(failed) != 1 or failed[0][0] != "Check the Windows account name"
            or "cannot be the name of a local Windows account" not in failed[0][1]):
        problems.append(f"VM BUILD   an account name Windows refuses was reported as {failed}")
    expect("vm-badname", ["dominfo"], "an account name Windows refuses")
    with open(f"{build}/made-for-badname") as handle:
        if handle.read().strip():
            problems.append("VM BUILD   files were made for a VM whose account name Windows refuses")

    # A start that fails, and a VM that never boots from the DVD: reported, and undone.
    failed = failures("vm-fail")
    if vm_fail_rc == 0 or not failed or failed[0] != (
            "Start the unattended Windows install", "error: stand-in: the start was refused on purpose"):
        problems.append(f"VM BUILD   a VM that did not start was reported as {failed}")
    expect("vm-fail", ["dominfo", "virt-install", "define", "start", "destroy", "undefine"], "a failed start")
    if os.path.exists(f"{build}/left-behind"):
        problems.append("VM BUILD   the VM that did not start was left defined")
    failed = failures("vm-noboot")
    if vm_noboot_rc == 0 or not failed or failed[0] != (
            "Press Enter at the DVD's boot prompt", "The VM did not boot from the Windows DVD within 3 seconds."):
        problems.append(f"VM BUILD   a VM that did not boot from the DVD was reported as {failed}")
    expect("vm-noboot", ["dominfo", "virt-install", "define", "start", "domblklist"]
           + ["domblkstat", "send-key"] * 3 + ["destroy", "undefine"], "a DVD that did not boot")
    if os.path.exists(f"{build}/left-behind-noboot"):
        problems.append("VM BUILD   the VM that did not boot from the DVD was left behind")

    for name in ("vm-1", "vm-2", "vm-foreign", "vm-3", "vm-attended-running", "vm-attended-1",
                 "vm-attended-2", "vm-unattended-again", "vm-4", "vm-5", "vm-eject-foreign",
                 "vm-eject", "vm-6"):
        for task, message in failures(name):
            problems.append(f"VM BUILD   {name}: {task}: {message}")

    # The build: Enter is pressed once, and not again after the DVD is being read.
    expect("vm-1", ["dominfo"] + built, "the build")
    for name in ("images/sb-win11-windows.iso", "images/virtio-win.iso", "images/win11.qcow2",
                 "images/sb-win11-unattend.iso", "work/autounattend.xml", "work/domain.xml"):
        if not os.path.exists(f"{build}/{name}"):
            problems.append(f"VM BUILD   {name} was not made")
    for name in ("images/win11.qcow2", "images/sb-win11-unattend.iso", "work/autounattend.xml", "work/domain.xml"):
        if os.path.exists(f"{build}/{name}") and stat.S_IMODE(os.stat(f"{build}/{name}").st_mode) != 0o600:
            problems.append(f"VM BUILD   {name} can be read by others")

    # While it runs with an empty disk, the VM is left alone and the user is told.
    looks = ["dominfo", "domstate", "domblklist"]
    expect("vm-2", looks, "a second run during the install")
    if notes("vm-2") != ["Explain that the running VM holds no Windows"]:
        problems.append(f"VM BUILD   a running, empty VM led to these notes: {notes('vm-2')}")

    # Off and empty, but not defined by this module: not touched.
    expect("vm-foreign", looks, "an empty VM that this module did not define")
    again = [row["task"] for row in load("vm-foreign") if row["status"] == "changed"]
    if again or notes("vm-foreign"):
        problems.append(f"VM BUILD   a VM this module did not define was touched: {again} {notes('vm-foreign')}")

    # Off and still empty: built again, the old definition going first, with a new disk.
    expect("vm-3", looks + ["undefine"] + built, "the rebuild of a VM that was never installed")
    if notes("vm-3") != ["Explain that the VM is built again"]:
        problems.append(f"VM BUILD   the rebuild led to these notes: {notes('vm-3')}")
    with open(f"{build}/disk-after-rebuild.json") as handle:
        if json.load(handle)["virtual-size"] != 2 * 1024 ** 3:
            problems.append("VM BUILD   the VM that was built again kept its old disk")

    # An attended install is asked for, and the empty VM carries an answer disc. While it
    # runs the user is told what that disc means; once it is off it is built again
    # without the disc, its answers are removed, and it is left for its owner to start.
    def said(name):
        return " ".join(row["msg"] for row in load(name) if row["status"] == "ok" and row["action"].endswith("debug"))

    expect("vm-attended-running", looks, "asking for an attended install while the VM runs")
    if (notes("vm-attended-running") != ["Explain that the running VM holds no Windows"]
            or "answer disc of an unattended install" not in said("vm-attended-running")):
        problems.append(f"VM BUILD   a running VM with an answer disc led to: {said('vm-attended-running')!r}")
    expect("vm-attended-1", looks + ["undefine", "virt-install", "define"],
           "the rebuild for an attended install")
    if (notes("vm-attended-1") != ["Explain that the VM is built again"]
            or "without the answer disc" not in said("vm-attended-1")):
        problems.append(f"VM BUILD   the rebuild for an attended install led to: {said('vm-attended-1')!r}")
    with open(f"{build}/disks-attended") as handle:
        drives = handle.read()
    if "unattend" in drives or "sb-win11-windows.iso" not in drives:
        problems.append(f"VM BUILD   the attended VM got these drives: {drives.split()}")
    if os.path.exists(f"{build}/attended-started"):
        problems.append("VM BUILD   the attended VM was started")
    with open(f"{build}/files-attended") as handle:
        left = [name for name in handle.read().split() if name in ("sb-win11-unattend.iso", "autounattend.xml")]
    if left:
        problems.append(f"VM BUILD   the attended build left the answers of the unattended one: {left}")

    # Asked for again, the attended VM is as it should be.
    expect("vm-attended-2", looks, "a second run for an attended install")
    again = [row["task"] for row in load("vm-attended-2") if row["status"] == "changed"]
    if again or notes("vm-attended-2"):
        problems.append(f"VM BUILD   an attended VM was touched again: {again} {notes('vm-attended-2')}")

    # And back: an unattended install builds the empty VM again, with its answer disc.
    expect("vm-unattended-again", looks + ["undefine"] + built, "the rebuild for an unattended install")
    with open(f"{build}/disks-unattended-again") as handle:
        if "sb-win11-unattend.iso" not in handle.read():
            problems.append("VM BUILD   the VM built again for an unattended install has no answer disc")

    # Windows is installed: nothing is touched while the VM is off or Windows is not up
    # yet, and nothing of a VM that this module did not define.
    def drive_table(name):
        with open(f"{build}/{name}") as handle:
            return [tuple(line.split()) for line in handle]

    for name, wanted, what in (("vm-4", looks, "a run after Windows was installed"),
                               ("vm-5", looks + ["guestinfo"], "a run during the first logon"),
                               ("vm-eject-foreign", looks, "an installed VM that this module did not define"),
                               ("vm-6", looks, "a run after the discs were ejected")):
        expect(name, wanted, what)
        again = [row["task"] for row in load(name) if row["status"] == "changed"]
        if again or notes(name):
            problems.append(f"VM BUILD   {what} changed or said something: {again} {notes(name)}")
    if drive_table("disks-foreign") != drive_table("disks-before-eject"):
        problems.append("VM BUILD   the discs of a VM that this module did not define were ejected")

    # Windows is up: its three install discs go, the disk and the other disc stay.
    expect("vm-eject", looks + ["guestinfo"] + ["change-media"] * 3, "ejecting the install discs")
    changed = [row["task"] for row in load("vm-eject") if row["status"] == "changed"]
    if changed != ["Eject the install discs"] or notes("vm-eject") != ["Explain that the install discs are ejected"]:
        problems.append(f"VM BUILD   ejecting the install discs changed {changed} and said {notes('vm-eject')}")
    wanted = [(drive, "-" if drive in ("sda", "sdb", "sdc") else file) for drive, file in drive_table("disks-before-eject")]
    if drive_table("disks-after-eject") != wanted or len(wanted) != 5:
        problems.append(f"VM BUILD   after ejecting, the drives hold {drive_table('disks-after-eject')}")
    if not os.path.exists(f"{build}/state/defined"):
        problems.append("VM BUILD   an installed VM was taken away")

# Stage 7: the first run takes out exactly what turning IPv6 off had added.
def grub_params(path):
    with open(path) as handle:
        line = next(line for line in handle if line.startswith("GRUB_CMDLINE_LINUX_DEFAULT="))
    return line.split('"')[1].split()

off, on = grub_params(f"{work}/grub-ipv6-off"), grub_params(f"{root}/etc/default/grub")
if "ipv6.disable=1" not in off or not os.path.exists(f"{work}/ipv6-was-off"):
    problems.append("IPV6   turning it off did not set both the kernel parameter and the resolver option")
if on != [param for param in off if param != "ipv6.disable=1"]:
    problems.append(f"IPV6   turning it back on left these kernel parameters: {on}")
if os.path.exists(f"{root}/etc/NetworkManager/conf.d/50-sb-network.conf"):
    problems.append("IPV6   turning it back on left the resolver option in place")
for row in load("ipv6-on-1") + load("ipv6-on-2"):
    if row["status"] == "failed":
        problems.append(f"IPV6   {row['task']}: {row['msg']}")
again = [row["task"] for row in load("ipv6-on-2") if row["status"] == "changed"]
if again:
    problems.append(f"IPV6   a second run changed things again: {again}")

# Stage 8: the key for i3.
if key_stage == "run":
    for name in ("key-taken-1", "key-taken-2", "key-free", "key-none"):
        for row in load(name):
            if row["status"] == "failed":
                problems.append(f"I3 KEY   {name}: {row['task']}: {row['msg']}")
    told = [row["task"] for row in load("key-taken-2") if row["status"] == "ok" and row["action"].endswith("debug")]
    if os.path.exists(f"{work}/key-left-behind") or "Explain that the key was not set up" not in told:
        problems.append(f"I3 KEY   a key that is taken already was set up, or nothing was said: {told}")
    again = [row["task"] for row in load("key-taken-2") if row["status"] == "changed"]
    if again:
        problems.append(f"I3 KEY   with the key taken, a second run still changed: {again}")
    told = [row["task"] for row in load("key-free") if row["status"] == "ok" and row["action"].endswith("debug")]
    if not os.path.exists(f"{work}/key-set-up") or "Explain that the key was not set up" in told:
        problems.append(f"I3 KEY   a free key was not set up: {told}")
    if os.path.exists(f"{work}/key-not-removed"):
        problems.append("I3 KEY   with no key wanted any more, the key file stayed")
    if os.path.exists(f"{work}/key-probe-left"):
        problems.append("I3 KEY   the copy of the i3 config that i3 was asked about was left behind")
    if not os.path.exists(f"{work}/key-file-bound"):
        problems.append("I3 KEY   the key file does not bind the launcher")

# Stage 9, and what stage 2 did before it: Thunderbird as the program for mail.
def entries(path):
    with open(path) as handle:
        return [line.strip() for line in handle if "=" in line]

applied = entries(f"{work}/mimeapps-applied")
wanted = [f"{kind}=thunderbird.desktop" for kind in ("x-scheme-handler/mailto", "x-scheme-handler/mid", "message/rfc822")]
if [entry for entry in wanted if entry not in applied]:
    problems.append(f"MAIL   Thunderbird was not made the program for mail: {applied}")
for name in ("mail-off-1", "mail-off-2"):
    for row in load(name):
        if row["status"] == "failed":
            problems.append(f"MAIL   {name}: {row['task']}: {row['msg']}")
left = entries(f"{home}/.config/mimeapps.list")
if any("thunderbird" in entry for entry in left):
    problems.append(f"MAIL   after a no, Thunderbird is still a default application: {left}")
for other in ("message/rfc822=another-mail-program.desktop", "x-scheme-handler/https=a-browser.desktop"):
    if other not in left:
        problems.append(f"MAIL   after a no, an entry of another program is gone: {other}")
again = [row["task"] for row in load("mail-off-2") if row["status"] == "changed"]
if again:
    problems.append(f"MAIL   a second run changed things again: {again}")

# Stage 10: the VPN.
def text(path):
    with open(path) as handle:
        return handle.read()

def told(name):
    return [row["msg"] for row in load(name) if row["status"] == "ok" and row["action"].endswith("debug")]

if os.path.exists(f"{work}/vpn-files-changed"):
    problems.append("VPN   the configuration or the login was changed")
if text(f"{work}/vpn-modes").split() != ["600", "600"]:
    problems.append(f"VPN   the files got these modes: {text(f'{work}/vpn-modes').split()}")
if "SCRATCH-" in text(f"{work}/vpn-output") + text(f"{work}/report-vpn.jsonl") + text(f"{work}/report-1.jsonl"):
    problems.append("VPN   the key or the password is in the output")
wanted = ["openvpn", "--cd", f"{home}/vpn files", "--data-ciphers", "AES-256-CBC",
          "--config", f"{home}/vpn files/corp.ovpn", "--script-security", "2",
          "--up", "/etc/openvpn/sb-split-dns", "--verb", "4"]
if text(f"{work}/vpn-argv").splitlines() != wanted:
    problems.append(f"VPN   sb-vpn runs sudo with {text(f'{work}/vpn-argv').splitlines()}")
if "server=192.0.2.1\n" not in text(f"{root}/etc/openvpn/sb-dns-filter.conf"):
    problems.append("VPN   the filter does not ask the VPN's DNS server")
if text(f"{work}/vpn-resolvectl").splitlines() != ["dns tun0 127.0.0.153", "domain tun0 ~corp.example", "domain"] * 2:
    problems.append(f"VPN   the hook made these calls: {text(f'{work}/vpn-resolvectl').splitlines()}")
if text(f"{work}/vpn-hook-alone") or "another connection claims corp.example" not in text(f"{work}/vpn-hook-claimed"):
    problems.append("VPN   the hook does not warn about another connection with the domain, or does so without one")
for name in ("vpn", "vpn-no-login", "vpn-none"):
    for row in load(name):
        if row["status"] == "failed":
            problems.append(f"VPN   {name}: {row['task']}: {row['msg']}")
if told("vpn") or len(told("vpn-no-login")) != 1 or ".login' is not there yet" not in told("vpn-no-login")[0]:
    problems.append(f"VPN   a missing login led to these notes: {told('vpn')} {told('vpn-no-login')}")
if len(told("vpn-none")) != 1 or "nowhere/corp.ovpn' is not there yet" not in told("vpn-none")[0]:
    problems.append(f"VPN   a missing configuration led to these notes: {told('vpn-none')}")

# Stage 11: Remote Desktop with Entra sign-in.
apt = text(f"{work}/entra-apt")
fetched = {line.split("'")[1] for line in apt.splitlines() if line.startswith("'")}
wanted = {"http://deb.debian.org/debian/dists/trixie-backports/InRelease",
          "https://packages.microsoft.com/ubuntu/24.04/prod/dists/noble/InRelease"}
refused = [line for line in apt.splitlines() if line.startswith(("E:", "W:"))]
if not wanted <= fetched or refused:
    problems.append(f"ENTRA   apt does not take the module's files: {refused or sorted(fetched)}")
settings = json.loads(text(f"{work}/entra-config.json"))
if settings != {"hosts": [{"name": "PC-1", "address": "localhost:3390", "user": "someone@example.org"}],
                "user": "someone@example.org", "browser": "auto", "check_key": True, "scale": "auto",
                "grab_keyboard": False, "sound": True, "share": "", "args": []}:
    problems.append(f"ENTRA   the settings came out as {settings}")
if text(f"{work}/entra-modes").split() != ["700", "600"]:
    problems.append(f"ENTRA   the settings got these modes: {text(f'{work}/entra-modes').split()}")
# FreeRDP's helper writes this file itself when it finds another one, so the two must agree.
sys.dont_write_bytecode = True
loader = importlib.machinery.SourceFileLoader("helper", f"{home}/.local/lib/freerdp-aad/freerdp-xdg-aad-helper")
helper = importlib.util.module_from_spec(importlib.util.spec_from_loader("helper", loader))
loader.exec_module(helper)
if text(f"{home}/.local/share/applications/freerdp-aad-handler.desktop").encode() != \
        helper.build_desktop_entry(helper.locate_handler_path()):
    problems.append("ENTRA   FreeRDP's helper would write another file for what the browser hands over")
if "x-scheme-handler/ms-appx-web=freerdp-aad-handler.desktop" not in applied:
    problems.append(f"ENTRA   the browser would not hand a sign-in to FreeRDP: {applied}")
if not os.path.exists(f"{work}/entra-had-menu"):
    problems.append("ENTRA   the computer has no menu entry")
for name in ("entra-none-1", "entra-none-2"):
    for row in load(name):
        if row["status"] == "failed":
            problems.append(f"ENTRA   {name}: {row['task']}: {row['msg']}")
left = [path for path in ("sources.list.d/sb-backports.sources", "sources.list.d/sb-microsoft.sources",
                          "preferences.d/sb-microsoft", "keyrings/sb-microsoft.asc")
        if os.path.exists(f"{root}/etc/apt/{path}")]
if left or os.path.exists(f"{home}/.local/share/applications/rdp-entra.desktop"):
    problems.append(f"ENTRA   after a no to everything, this is still there: {left or 'the menu entry'}")
again = [row["task"] for row in load("entra-none-2") if row["status"] == "changed"]
if again:
    problems.append(f"ENTRA   a second run changed things again: {again}")
done = subprocess.run([f"{home}/.local/bin/rdp-entra"], capture_output=True, text=True,
                      env={**os.environ, "HOME": home, "XDG_CONFIG_HOME": f"{home}/.config"})
if done.returncode != 1 or "Which computer?" not in done.stderr:
    problems.append(f"ENTRA   rdp-entra without a saved computer said: {done.stderr.strip()[-300:]}")

for problem in problems:
    print(problem)
if problems:
    sys.exit(1)
print("keep-going: the failure was reported, later modules and all handlers ran")
if vm_stage == "run":
    print("windows vm: the answer ISO and the VM definition are as designed (q35 and UEFI not covered)")
if build_stage == "run":
    print("windows vm: a wrong account name and failed starts are reported and leave nothing behind, "
          "Enter stops once the DVD boots,\n            an empty VM of sb's own that is off is built again, "
          "also for the other way of installing,\n            "
          "any other is left alone, and the install discs go once Windows answers (stand-in libvirt)")
print("ipv6: turned off in both places, and turned back on without a trace")
if key_stage == "run":
    print("i3 key: a key that is taken is not set up and the run says so; a free key is, and no key takes it away")
print("mail: Thunderbird became the program for mail, and a no took only that back")
print("vpn: its files became private and were not read, and a missing one is reported")
print("entra sign-in: apt and FreeRDP's helper take what the module wrote, and a no to everything takes it away")
print("All stages passed. Scratch tree left in", work)
PY
