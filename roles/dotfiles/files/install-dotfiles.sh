#!/usr/bin/env bash
# Clone a dotfiles repository so that ~/.dotfiles is its git directory and $HOME its
# work tree (used through: git --git-dir=$HOME/.dotfiles --work-tree=$HOME ...).
# Files already in $HOME that differ from the repository are moved to a backup first.
set -euo pipefail

repo="$1"
git_dir="$HOME/.dotfiles"
backup="$HOME/.dotfiles-backup/$(date +%Y%m%d-%H%M%S)"

dot() { git --git-dir="$git_dir" --work-tree="$HOME" "$@"; }

cd "$HOME"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

git clone --quiet --no-checkout --separate-git-dir="$git_dir" "$repo" "$scratch/checkout"
dot config --unset core.worktree 2>/dev/null || true
dot config status.showUntrackedFiles no

# Fill the index from HEAD without touching the work tree, then see what differs.
dot reset --quiet
dot status --porcelain --untracked-files=no | while IFS= read -r entry; do
  state="${entry:0:2}"
  path="${entry:3}"
  if [ "$state" = " M" ] && [ -e "$HOME/$path" ]; then
    mkdir -p "$backup/$(dirname "$path")"
    mv "$HOME/$path" "$backup/$path"
    echo "kept your existing $path in $backup"
  fi
done

dot checkout --quiet -- .
if ! dot submodule --quiet update --init --recursive; then
  echo "warning: could not fetch the dotfiles submodules; run 'dotfiles submodule update --init' later"
fi
echo "dotfiles checked out from $repo"
