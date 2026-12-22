#!/usr/bin/env bash
# Integration test: run the real playbook against a scratch root and a scratch home.
#
#   1. A dry run on the empty tree must succeed and must write nothing.
#   2. Applying every module must succeed.
#   3. Applying again must change nothing, which is what "idempotent" means here.
#   4. A module that fails must not stop later modules, and handlers must still run.
#
# Needs Ansible and network access to GitHub (oh-my-zsh, the dotfiles and cmm are
# cloned). Uses no sudo and touches nothing outside the scratch directory: package
# installs, services and other real-system tasks are skipped when sb_root is set.
#
#   tests/scratch-run.sh [scratch-dir]
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
work="${1:-$(mktemp -d -t sb-scratch.XXXXXX)}"
root="$work/root"
home="$work/home"
mkdir -p "$root/etc/default" "$root/etc/apt/sources.list.d" "$root/etc/apt/apt.conf.d" "$root/etc/systemd" "$home"

# Start from this machine's real files where the modules edit in place.
cp /etc/default/grub "$root/etc/default/grub"
[ -f /etc/apt/sources.list ] && cp /etc/apt/sources.list "$root/etc/apt/sources.list"
[ -f /etc/apt/sources.list.d/debian.sources ] && cp /etc/apt/sources.list.d/debian.sources "$root/etc/apt/sources.list.d/"
[ -L /etc/localtime ] && ln -s "$(readlink -f /etc/localtime)" "$root/etc/localtime"
: > "$work/windows.iso"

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
    "base_apt_force_ipv4": True,
}, open(f"{work}/vars.json", "w"))
json.dump({**common, "sb_modules": ["t_change_then_fail", "t_after"]},
          open(f"{work}/vars-keep-going.json", "w"))
PY

# Every per-user location is pointed into the scratch home, so nothing that honours
# XDG_* or GNUPGHOME can reach the real one.
#   play <report-name> <vars-file> [ansible-playbook options...]
play() {
  local name="$1" vars="$2"
  shift 2
  HOME="$home" XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" \
    XDG_STATE_HOME="$home/.local/state" XDG_CACHE_HOME="$home/.cache" GNUPGHOME="$home/.gnupg" \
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

echo "== 4. a failing module: later modules and handlers must still run"
set +e
play keep-going vars-keep-going.json
keep_going_rc=$?
set -e

python3 - "$work" "$root" "$keep_going_rc" <<'PY'
import json, os, sys
import xml.etree.ElementTree as ET
work, root, keep_going_rc = sys.argv[1], sys.argv[2], int(sys.argv[3])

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
    keys = [key for key, _ in drivers]
    if len(drivers) != 3 or len(set(keys)) != 3 or ("2", "E:\\vioscsi\\w11\\amd64") not in drivers:
        problems.append(f"ANSWER FILE   driver paths came out as {drivers}")
    commands = [(node.findtext("u:Order", namespaces=ns), node.findtext("u:Path", namespaces=ns))
                for node in tree.iterfind(".//u:settings[@pass='windowsPE']//u:RunSynchronousCommand", ns)]
    expected = ('cmd.exe /c "(for %d in (D E F G H) do if exist %d:\\viostor\\w11\\amd64\\viostor.inf '
                'drvload %d:\\viostor\\w11\\amd64\\viostor.inf) & exit /b 0"')
    if [order for order, _ in commands] != ["1", "2"] or commands[0][1] != expected \
            or any(len(path) > 259 for _, path in commands):   # Setup's limit for a command
        problems.append(f"ANSWER FILE   driver search commands came out as {commands}")
    zones = [node.text for node in tree.iterfind(".//u:TimeZone", ns)]
    zone_file = os.path.realpath("/etc/localtime").split("/zoneinfo/")[-1]
    print(f"answer file: well-formed, password intact, time zone {zones[0] if zones else 'left to Setup'} (host: {zone_file})")
except (OSError, ET.ParseError) as error:
    problems.append(f"ANSWER FILE   {answer_file}: {error}")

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

for problem in problems:
    print(problem)
if problems:
    sys.exit(1)
print("keep-going: the failure was reported, later modules and all handlers ran")
print("All stages passed. Scratch tree left in", work)
PY
