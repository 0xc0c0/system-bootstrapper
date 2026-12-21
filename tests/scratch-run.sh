#!/usr/bin/env bash
# Integration test: apply every module to a scratch root and a scratch home, twice.
# The second pass must change nothing, which is what "idempotent" means here.
# Needs Ansible. Uses no sudo and touches nothing outside the scratch directory
# (package installs, services and other real-system tasks are skipped).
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
: > "$work/windows.iso"

cd "$repo"
python3 - "$work" "$root" <<'PY'
import json, sys
from sblib.modules import discover
from sblib.util import REPO
work, root = sys.argv[1:3]
json.dump({
    "sb_modules": [m.name for m in discover(REPO)],
    "sb_root": root,
    "git_user_name": "Scratch Test",
    "git_user_email": "scratch@example.invalid",
    "kernel_params_extra": "processor.max_cstate=1 scratch.test=1",
    "windows_vm_iso": f"{work}/windows.iso",
    "windows_vm_password": "scratch & <test>",
    "base_apt_force_ipv4": True,
}, open(f"{work}/vars.json", "w"))
PY

run() {
  HOME="$home" ANSIBLE_CONFIG="$repo/ansible.cfg" ANSIBLE_CALLBACKS_ENABLED=sb_report \
    SB_REPORT_FILE="$work/report-$1.jsonl" \
    ansible-playbook site.yml --extra-vars "@$work/vars.json" --extra-vars ansible_become=false
}

echo "== pass 1: apply to $work"
run 1
echo "== pass 2: must change nothing"
run 2

python3 - "$work" <<'PY'
import json, sys
work = sys.argv[1]
def load(n):
    return [json.loads(line) for line in open(f"{work}/report-{n}.jsonl")]
first, second = load(1), load(2)
failed = [r for r in first + second if r["status"] == "failed"]
drift = [r for r in second if r["status"] == "changed"]
print(f"pass 1: {sum(r['status'] == 'changed' for r in first)} changed, "
      f"{sum(r['status'] == 'ok' for r in first)} ok, {sum(r['status'] == 'skipped' for r in first)} skipped")
for r in failed:
    print(f"FAILED   {r['module']}: {r['task']}: {r['msg']}")
for r in drift:
    print(f"NOT IDEMPOTENT   {r['module']}: {r['task']}")
if failed or drift:
    sys.exit(1)
print("pass 2: nothing changed. Scratch tree left in", work)
PY
