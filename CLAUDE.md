# system-bootstrapper

Personal tool that configures the owner's Debian 13 (trixie) machines. README.md has
the user-facing description; this file is what to know before changing the code.

## Rules

- Commit after every coherent change and push to `origin` (github.com/0xc0c0/system-bootstrapper).
- The repository is public. Never commit machine-specific or private data: hostnames,
  e-mail addresses, monitor serials, internal URLs, passwords. Those belong in the
  machine's answers file, `~/.config/system-bootstrapper/host.yml`.
- Debian 13 only. Do not add branches for other distributions.
- Prefer an Ansible module that converges over a shell command. When only a command
  will do, guard it (`creates:`, a prior read-only probe) and add a check in `module.yml`.

## Shape

- `bootstrap.sh`: bash, stage 0. Installs prerequisites with apt, hands over to `sb`.
- `sb` + `sblib/`: Python standard library, PyYAML, and questionary when present
  (every prompt has a plain `input()` fallback). No other dependencies.
- `site.yml` + `tasks/module.yml`: loops over the chosen modules; a failed module is
  recorded and the rest still run.
- `roles/<name>/`: one module. `module.yml` is read by `sb` only; Ansible ignores it.
  `roles/common/` has shared task files and no `module.yml`, so it is not a module.
- `plugins/callback/sb_report.py`: writes task results to a file `sb` reads.
- `plugins/callback/sb_stdout.py`: Ansible's default output minus the playbook's own
  bookkeeping, with a MODULE banner per module and a status line for the running task.
- Handlers run at the end of their own module (`tasks/module.yml` flushes them), also
  when the module failed, so a changed file is never left without its follow-up.
- To tell the user something from a role, use `ansible.builtin.debug`. `sb` lists
  those messages as notes under the results, where they are not lost in the stream.
- A handler that makes i3 read its config again runs `{{ sb_i3_reload }}` (defined in
  `site.yml`). It finds i3 by its socket, so it also works when the run comes in over
  SSH, where the environment names no desktop and `DISPLAY` is not the desktop's.

## Conventions the tests enforce

- Every task is named and uses a fully qualified module name.
- `apt`, `systemd_service`, `user`, `alternatives`, and any `command`/`shell` with
  `become` need `when: sb_live`.
- A literal system path in `path:`/`dest:` starts with `{{ sb_root }}` unless the task
  is guarded by `sb_live`.
- Question variables are named `<module>_...` and have a default in `defaults/main.yml`.
  A question with `match` (a rule for its answer) also has `match_help`, and its
  default passes the rule.
  Other role defaults use the same prefix: `sb` passes a `<module>_...` value found in
  host.yml on to Ansible when that module is in the run, which is how a machine
  overrides a default nobody is asked about.
- `when:` conditions must evaluate to real booleans (ansible-core 2.19 rejects
  strings): write `x | bool`, `x | length > 0`, never a bare string variable.
- A dry run (`sb plan`) must not fail on a fresh machine. A task that needs what an
  earlier task of the same run creates (a directory, or a package's service unit, group
  or binary) is skipped while that is still pending: register the earlier task and add
  `not (ansible_check_mode and <it> is changed)`.
- User paths use `{{ sb_home }}`, never `~`, because `~` means root's home under `become`.

## Testing

```sh
python3 -m unittest discover -s tests                 # static; no Ansible needed
python3 -m unittest discover -s roles/displays/tests  # sb-displays with stand-in commands (40 s)
python3 -m unittest discover -s roles/windows_vm/tests  # sb-winvm with stand-in commands
python3 -m unittest discover -s roles/entra_rdp/tests   # rdp-entra with stand-in commands
tests/scratch-run.sh        # dry run, apply, apply again, and a failing module, in a scratch tree;
                            # also the Windows VM definition (libvirt's test driver) and its
                            # build against stand-in virsh and virt-install (tests/stand-ins)
./sb plan --no-sudo         # dry run against the real machine without sudo
./sb check                  # read-only checks
```

When trying `sb` out, set `SB_CONFIG_DIR` to a scratch directory. Otherwise the run
saves an answers file for the real machine, and the owner's next run skips its questions.
The run's log goes there too; without it, an apply writes `apply.log` and a dry run
`plan.log` in `~/.local/state/system-bootstrapper/`.

Real root tasks (packages, services, GRUB, libvirt) can only be exercised by the
owner running `./sb` with their sudo password. Say so plainly when a change touches
them and has not been run for real.
