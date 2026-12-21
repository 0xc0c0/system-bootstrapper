#!/usr/bin/env bash
# Stage 0 of system-bootstrapper.
#
# Gets a Debian 13 machine to the point where the real tool can run (git, Ansible,
# a prompt library), then hands over to ./sb. Safe to run again at any time.
#
#   ./bootstrap.sh               configure this machine (same as ./sb)
#   ./bootstrap.sh plan          any sb command and its options pass straight through
#   ./bootstrap.sh --deps-only   install the prerequisites and stop
#
# On a machine that does not have the repository yet:
#   bash -c "$(wget -qO- https://raw.githubusercontent.com/0xc0c0/system-bootstrapper/main/bootstrap.sh)"
set -euo pipefail

REPO_URL="${SB_REPO_URL:-https://github.com/0xc0c0/system-bootstrapper.git}"
CLONE_DIR="${SB_DIR:-$HOME/work/system-bootstrapper}"
PACKAGES=(git ansible python3-yaml python3-questionary python3-apt)

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  bold=$'\033[1m'; dim=$'\033[2m'; red=$'\033[31m'; green=$'\033[32m'
  yellow=$'\033[33m'; cyan=$'\033[36m'; off=$'\033[0m'
else
  bold=""; dim=""; red=""; green=""; yellow=""; cyan=""; off=""
fi
say()  { printf '  %s▸%s %s\n' "$cyan" "$off" "$*"; }
ok()   { printf '  %s✓%s %s\n' "$green" "$off" "$*"; }
warn() { printf '  %s!%s %s\n' "$yellow" "$off" "$*"; }
die()  { printf '  %s✗%s %s\n' "$red" "$off" "$*" >&2; exit 1; }

# A Debian install that set a root password leaves the first user without sudo.
ensure_sudo() {
  if command -v sudo >/dev/null 2>&1 && sudo -v; then
    return 0
  fi
  warn "sudo is not set up for $USER."
  say "Enter the root password to install sudo and add $USER to the sudo group."
  su - -c "apt-get update && apt-get install -y sudo && adduser '$USER' sudo" \
    || die "Could not set up sudo."
  sudo -v || die "sudo still does not work for $USER. Log out and back in, then run this again."
}

deps_only=0
if [ "${1:-}" = "--deps-only" ]; then
  deps_only=1
  shift
fi

printf '\n%s▌ system-bootstrapper%s\n  %sstage 0: prerequisites%s\n\n' "$bold$cyan" "$off" "$dim" "$off"

[ "$(id -u)" -ne 0 ] || die "Run this as your normal user, not root. sudo is used where it is needed."

# shellcheck disable=SC1091
. /etc/os-release 2>/dev/null || die "Cannot read /etc/os-release."
if [ "${ID:-}" = debian ] && [ "${VERSION_CODENAME:-}" = trixie ]; then
  ok "${PRETTY_NAME}"
elif [ -n "${SB_FORCE:-}" ]; then
  warn "${PRETTY_NAME:-This system} is not Debian 13; continuing because SB_FORCE is set."
else
  die "${PRETTY_NAME:-This system} is not Debian 13 (trixie). Set SB_FORCE=1 to try anyway."
fi

missing=()
for package in "${PACKAGES[@]}"; do
  state="$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)"
  [ "$state" = installed ] || missing+=("$package")
done
if [ "${#missing[@]}" -gt 0 ]; then
  say "Installing prerequisites: ${missing[*]}"
  ensure_sudo
  sudo apt-get update
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "${missing[@]}"
  ok "Prerequisites installed."
else
  ok "Prerequisites are installed."
fi

# Run from a checkout when there is one; otherwise fetch the repository first.
script="${BASH_SOURCE[0]:-}"
if [ -n "$script" ] && [ -x "$(dirname "$script")/sb" ]; then
  repo="$(cd "$(dirname "$script")" && pwd)"
else
  repo="$CLONE_DIR"
  if [ -d "$repo/.git" ]; then
    say "Updating $repo"
    git -C "$repo" pull --ff-only || warn "Could not update $repo; using it as it is."
  else
    say "Cloning $REPO_URL into $repo"
    mkdir -p "$(dirname "$repo")"
    git clone "$REPO_URL" "$repo"
  fi
fi
ok "Repository: $repo"

if [ "$deps_only" -eq 1 ]; then
  ok "Done. Next: $repo/sb"
  exit 0
fi

# When this script arrived through a pipe, give the prompts a real terminal.
if [ ! -t 0 ] && [ -r /dev/tty ]; then
  exec "$repo/sb" "$@" </dev/tty
fi
exec "$repo/sb" "$@"
