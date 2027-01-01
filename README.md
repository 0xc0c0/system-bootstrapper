# system-bootstrapper

Cold-configures my Debian 13 (trixie) machines, and checks later that they still
match. One command takes a fresh install to a working desktop: i3 with every monitor
placed and scaled, KDE Plasma 6, no surprise sleep, zsh and dotfiles, Terminator, git
with `gh` and `glab`, Claude Code with `cmm`, and whichever optional modules the
machine needs.

It is personal tooling: the defaults are mine. It is Debian 13 only, on purpose.

## Start

On a machine that does not have this repository yet:

```sh
bash -c "$(wget -qO- https://raw.githubusercontent.com/0xc0c0/system-bootstrapper/main/bootstrap.sh)"
```

From a checkout:

```sh
./bootstrap.sh          # first time: installs prerequisites, then configures the machine
./sb                    # any time after that
```

Run it as your normal user. It asks for your sudo password when it reaches the
tasks that need root. Running it again is always safe.

## How it works

| Stage | What | Why it is separate |
|---|---|---|
| `bootstrap.sh` | Checks for Debian 13, installs `git`, `ansible` and a prompt library with apt, clones the repo if needed | Has to run on a bare system, so it is plain bash |
| `sb` | Picks modules, asks questions, saves the answers, runs Ansible, runs sign-ins, prints checks | Python, standard library plus PyYAML and questionary |
| `site.yml` + `roles/` | Does the actual configuration, one Ansible role per module | Ansible converges: a second run changes nothing |

Three kinds of work, each handled the way that fits it:

- **State Ansible can converge** (packages, files, services, settings) is an ordinary
  idempotent task.
- **One-time installers** (dotfiles checkout, Claude Code, a VM) run only when their
  result is absent, and are never repeated over something that exists.
- **Things only you can do** (`gh auth login`, `glab auth login`) are offered as
  hands-on steps after Ansible finishes, and skipped once they are done.

Everything else is covered by **checks**: read-only commands each module declares,
printed as a pass/fail report at the end of every run and on demand.

A module that fails does not stop the others: the rest still run, its own handlers
still run for what it had already changed, and the summary names what failed.

`sb` can be run over SSH. What it changes for i3 reaches the i3 that is running on the
machine all the same: i3 is found by its socket and told to read its config again.

## Commands

| Command | What it does |
|---|---|
| `sb` or `sb apply` | Configure this machine. Asks only what it does not know yet |
| `sb plan` | Dry run: show what `apply` would change, with file diffs. `--no-sudo` skips the password for a quick look |
| `sb check` | Read-only health report. No sudo. Exit code 1 if a check fails |
| `sb check --sudo` | The same, including checks that read root-only data |
| `sb list` | Modules and whether each is on for this machine |
| `sb config` | Show this machine's saved answers (`--edit` opens them) |
| `sb new-module NAME` | Create the skeleton of a new module |
| `sb update` | Pull the latest version of this repository |

Useful options for `apply` and `plan`: `-m NAME` runs one module and what it
requires, `--skip NAME` leaves one out, `--reconfigure` asks every question again,
`--yes` asks nothing, `-v` shows more Ansible output.

## Modules

Core modules always run. Optional modules are offered in a menu, preselected when
the machine looks like it needs them.

| Module | Kind | What it configures |
|---|---|---|
| `base` | core | apt components (contrib, non-free, non-free-firmware), upgrades, everyday tools, optional apt IPv4-only workaround |
| `network` | core | Turns IPv6 off completely if you ask for it, and back on if you change your mind |
| `shell` | core | zsh, oh-my-zsh, powerlevel10k, zsh-syntax-highlighting, `~/.local/bin` on PATH |
| `dotfiles` | core | Clones the dotfiles repo to `~/.dotfiles` and checks it out over `$HOME`, backing up files that differ |
| `desktop_i3` | core | i3 and session tools; adds one `include` line so fragments in `~/.config/i3/config.d/` load |
| `displays` | core | `sb-displays`: places the monitors as they stand on the desk and scales them so text is the same size on each, at every i3 login |
| `desktop_kde` | core | KDE Plasma 6 and SDDM when not already installed |
| `power` | core | Masks suspend and hibernate, and sets the idle policy for displays in i3 and Plasma |
| `terminator` | core | Terminator as the default terminal, config seeded once |
| `git` | core | git identity, `gh` and `glab` installed and signed in |
| `claude` | core | Claude Code, `cmm`, and cmm's maintenance timer |
| `firefox` | optional | Firefox ESR policy that installs Bitwarden |
| `thunderbird` | optional | Thunderbird, and mail links and saved messages that open in it |
| `openvpn` | optional | OpenVPN whose own domain is looked up inside the VPN and nothing else is; `sb-vpn` connects |
| `nvidia` | optional | Proprietary NVIDIA driver, `nvidia-drm.modeset=1` |
| `kernel_params` | optional | Extra kernel parameters through GRUB (suggests `processor.max_cstate=1` on AMD Zen) |
| `hardware_health` | optional | rasdaemon, smartmontools, lm-sensors, nvme-cli, memtest86+ |
| `logitech` | optional | Solaar and/or OpenLogi |
| `virtualization` | optional | QEMU/KVM, libvirt, virt-manager, OVMF, swtpm |
| `windows_vm` | optional | A Windows 11 VM with Secure Boot and TPM 2.0, installed unattended or attended; `sb-winvm` opens it in a window |
| `entra_rdp` | optional | Remote Desktop to Windows computers joined to Microsoft Entra ID; `rdp-entra` signs in through the browser |
| `yubikey` | optional | Smart-card tooling and gpg-agent as the SSH agent |

## Answers

Answers for a machine live in `~/.config/system-bootstrapper/host.yml`, outside this
repository, because the repository is public and answers can be private (hostnames,
e-mail addresses, a VM's first password). The file is readable only by you. Delete a
line to be asked again, or run `sb apply --reconfigure`.

Only a few settings are asked about. Every other one is a default in a module's
`defaults/main.yml`, and can be changed for one machine by adding it under `vars:` in
that file by hand (`sb config --edit`). `sb` passes those on to the module they belong
to and lists them under Settings as "set by hand in host.yml":

```yaml
vars:
  windows_vm_disk_bus: sata
  displays_monitors:
    - {name: left, serial: ABC123, x: 0, y: 0}
```

## Notes on some modules

**network.** Turning IPv6 off takes two settings. `ipv6.disable=1` on the kernel command
line removes it from the machine after a reboot. The resolver option `no-aaaa`, set
through NetworkManager and active at once, stops programs from asking DNS for IPv6
addresses, which many do even on a machine without IPv6. That question is what hurts on
some networks: the answer gets lost, and every newly started program waits 5 seconds for
it. Try `RES_OPTIONS=no-aaaa getent ahosts github.com` against the same command without
it to see whether yours is one of them.

**openvpn.** For a VPN whose internal sites also have names in public DNS. OpenVPN does
not set up DNS on Linux, so those names keep leading to the public server, which refuses
you (a 403 from Cloudflare, say) or makes Firefox hang. While the VPN is up, this module
has `systemd-resolved` ask the VPN's DNS server for the names in one domain, and only for
those. A small `dnsmasq` in between (`sb-vpn-dns.service`) drops what the VPN's DNS server
merely passes on from public DNS for them, HTTPS records and IPv6 addresses. Firefox is
told not to look them up over DNS over HTTPS.

Copy the `.ovpn` file and the credentials file it names to the machine yourself, for
instance with `scp`. They hold a private key and a login: `sb` makes both readable by you
alone, leaves them where they are, and never prints them. It asks for the path of the
`.ovpn` file, the domain, and the address of the DNS server inside the VPN; with the
files still missing it sets up the rest and says so. Have the domain and the address at
hand: they are private, so this repository does not know them. An `.ovpn` file up to two
folders deep in your home directory preselects the module and, when it is the only one,
fills in its path.

`sb` lists the steps for the first connection at the end of every run:

```sh
sb-vpn                          # connects; Ctrl-C disconnects
sb check -m openvpn             # while connected: is the domain looked up inside the VPN?
resolvectl query NAME           # shows the address, and "link: tun0" for a name in the VPN
```

Then open a site in the domain in Firefox and sign in to it. Before your next login the
command is `~/.local/bin/sb-vpn`. To try only this module on a throwaway Debian 13 machine:

```sh
bash -c "$(wget -qO- https://raw.githubusercontent.com/0xc0c0/system-bootstrapper/main/bootstrap.sh)" bootstrap apply -m openvpn
```

Connect with `sb-vpn`, not with `openvpn` itself: the DNS setup is in the options it
passes. It also passes `--data-ciphers AES-256-CBC`, for servers that know nothing newer;
`openvpn_data_ciphers` in the answers file changes that. When another connection has the
same domain as its search domain, about half the lookups miss the VPN; `sb-vpn` and `sb
check` warn about it. To undo the module, switch it off in the answers file, then:

```sh
sudo systemctl disable --now sb-vpn-dns.service
sudo rm /etc/systemd/system/sb-vpn-dns.service /etc/openvpn/sb-* /etc/firefox-esr/sb-openvpn.js
rm ~/.local/bin/sb-vpn
sudo apt purge systemd-resolved && sudo systemctl restart NetworkManager
```

**thunderbird.** Only the program is set up. Mail accounts are added in Thunderbird
itself and stay in its own profile. Signed and encrypted mail (S/MIME) is built in: a
signed message needs nothing, and a key that comes as a `.p12` file is imported under
Account Settings, End-To-End Encryption. A key on a smart card needs OpenSC as well,
which this module does not set up. A no to its question takes Thunderbird out of
`~/.config/mimeapps.list` again and leaves entries for other programs alone.

**power.** Suspend and hibernate are blocked at the systemd level, so no desktop can
trigger them. The idle policy is one of `blank-lock`, `blank` or `always-on`. In i3 it
is applied by `~/.local/bin/sb-i3-power`, which i3 runs at start; in Plasma it is
written to `powerdevilrc` and `kscreenlockerrc`.

**desktop_i3.** Your own `~/.config/i3/config` stays yours (it comes from the
dotfiles). The only edit is one appended line, `include ~/.config/i3/config.d/*.conf`.
Commit that line to your dotfiles so new machines get it from there.

**displays.** X11 has one DPI for the whole desktop. `sb-displays` sets it for the
densest monitor and has the others draw a larger picture that the GPU shrinks, so
everything is the same physical size on every screen. It runs from `~/.xsessionrc`
just before i3 starts, and i3 keeps `sb-displays watch` running for monitors that
come back without their settings. Describe where each monitor stands in
`~/.config/sb-displays/config.toml` (`sb-displays --help` shows how), or as
`displays_monitors` in the answers file; without either, monitors keep their order
and get a scale from their pixel density. `sb-displays preview` tries a layout and
undoes it unless you keep it. Monitor serial numbers stay out of this repository.

**nvidia.** With Secure Boot on, the driver's kernel module has to be signed with a
machine owner key before it will load. That enrollment needs you at the firmware
prompt, so it is not automated; `sb check` tells you when it is the problem.

**windows_vm.** Download the Windows 11 ISO yourself first; Microsoft offers no
scriptable download. The VM is created once and never modified after that, with two
exceptions. The first is a VM on which Windows was never installed. Once it is switched
off (`virsh --connect qemu:///system destroy NAME`) and its disk is still empty, the
next `sb apply` builds it again if you asked for an unattended install, which then
starts over. It does the same if you asked for an attended install and the VM still has
the answer disc of an unattended one, because Windows Setup follows that disc as soon
as it finds it. `sb check` tells whether Windows is on the disk.

The second exception is the discs that Windows was installed from: the Windows DVD, the
driver CD, and the answer disc, which holds the first password. Once Windows is
installed, the next `sb apply` ejects them, as long as the VM is running and the guest
agent in Windows answers. The unattended install brings that agent along. After an
attended one, run `virtio-win-guest-tools.exe` from the driver CD; it also installs the
remaining drivers. A disc that you put in yourself stays in.

The unattended install uses a generic installation key to select the edition, which does
not activate Windows, and creates a local account: a name of up to 20 characters, not
an e-mail address. A Microsoft, work or school account can be added in Windows later.
If Setup cannot see the disk, set `windows_vm_disk_bus: sata` in your answers file,
switch the VM off, and apply again. A VM started by hand before Windows is installed
needs a key pressed in its window at "Press any key to boot from CD or DVD", within
five seconds; `sb` does that itself.

`sb-winvm` opens the VM. It starts it when it is off, waits for Windows, and opens it
over Remote Desktop (FreeRDP 3) in a window that tiles like any other: Windows follows
the size of the window and the DPI of the X session, and i3's own keys keep working
while the window has the focus. Under i3 the desktop takes the size of its tile about
two seconds after the window opens; for that, `sb-winvm` makes the window's border a
pixel wider for a moment, because Windows ignores the size FreeRDP asks for at the
very start of a session. The clipboard, sound and the microphone are shared with
Windows. Closing the window leaves Windows running and signed in; `sb-winvm
--stop` shuts it down. Start it from a terminal, from dmenu, from the application
menu, or with the i3 key you are asked for. The key goes into a file of its own in
`~/.config/i3/config.d`, and only if i3 has no objection: a key that your config binds
already is not set up, and `sb` says so.

`sb-winvm --console` opens the VM's own screen instead. `sb-winvm` does that by itself
while Windows is not installed, and after two minutes without an answer from Remote
Desktop. There is none during the install, none on Windows 11 Home, and none after an
attended install until you switch it on in Windows (Settings, System, Remote Desktop).
The unattended install switches it on. A VM that is off, and whose unattended install
never finished, `sb-winvm` does not start at all: it tells you to run
`sb apply -m windows_vm`, which starts that install over.

`sb-winvm` signs in with the account and password from the answers file. They are
written to `~/.config/sb-winvm/config.json`, which only you can read, and reach
FreeRDP through a pipe, not on its command line. When you change the password in
Windows, answer the question again (`sb apply --reconfigure -m windows_vm`). More can
be set by hand in the answers file, for example:

```yaml
vars:
  windows_vm_rdp_share: ~/Shared          # Windows sees it as \\tsclient\host
  windows_vm_rdp_scale: 150               # percent; the default follows Xft.dpi
  windows_vm_rdp_sound: false             # no sound and no microphone
  windows_vm_rdp_grab_keyboard: true      # every key goes to Windows, i3's too; Right Ctrl lets go
  windows_vm_rdp_args: ["/f"]             # any other FreeRDP option; here: full screen
```

**entra_rdp.** For Windows computers that are joined to Microsoft Entra ID and want
Microsoft's web sign-in for Remote Desktop.

```sh
rdp-entra                                     # the computer you saved
rdp-entra PC-0815                             # another one, by its device name in Entra
rdp-entra PC-0815 --address localhost:3390    # when that name does not lead there
rdp-entra --check PC-0815                     # does it answer, and does it offer that sign-in?
```

Microsoft's page opens in Firefox. Once you are signed in, Firefox hands the answer to
FreeRDP and the window opens; nothing is copied and pasted. While Firefox stays signed in,
the page only flashes by. Each sign-in leaves a tab that you can close. A computer waits
about two minutes for you; when it takes longer, FreeRDP starts over by itself. Without
Firefox the page opens in the default browser, which may ask before it hands over.

Entra signs you in to one computer, by its name (on it: Settings, System, About). That is
why connecting to `localhost` through a tunnel, or to an address, ends in `AADSTS293004`.
`rdp-entra` keeps the two apart: the name is for Entra, `--address` for the network.

What else it takes care of:

- FreeRDP 3.34 from Debian's backports. The one in Debian 13 (3.15) can only sign in by copy
  and paste. An apt pin takes FreeRDP from there and nothing else; `sb-winvm` uses it, too.
- The computer's certificate. It is issued anew every day, and no authority that Debian
  trusts vouches for it. `rdp-entra` remembers the key inside it instead and refuses a
  computer that comes with another one (`rdp-entra --forget NAME` after a new install). With
  the usual `/cert:ignore`, FreeRDP would also stop checking Microsoft's own certificate
  while it fetches the sign-in. That the key stays is an assumption, not something
  Microsoft documents. If it does change by itself, set `entra_rdp_check_key: false`.
- Computers whose TLS handshake OpenSSL refuses
  ([FreeRDP #14650](https://github.com/FreeRDP/FreeRDP/issues/14650)): it notices and has
  FreeRDP use a cipher that works.

What it cannot take care of:

- The account needs the right to sign in there. Whoever joined the computer to Entra has
  it; for others, an administrator runs `net localgroup "Remote Desktop Users" /add
  "AzureAD\someone@example.org"` on the computer.
- Windows cannot unlock such a session. Locking it ends it; start `rdp-entra` again.
- A pointer that vanishes. Windows hides it while you type, until you move it; its mouse
  settings have a switch for that ("Hide pointer while typing"). Apart from that it stayed
  visible in tests, also with a Windows 11 VM that has no mouse. FreeRDP has no option for
  it (there is no `-server-side-cursor`).
- Text copied before the window opened. FreeRDP does not offer it to Windows, so copy it
  again. The same goes for `sb-winvm`.
- An organisation that lets in only registered devices. For that there is Microsoft's
  identity broker, which `sb` installs if you answer yes. FreeRDP asks it before it opens
  the browser. It registers this machine with the organisation, and Microsoft makes it for
  Ubuntu and does not support it on Debian. `sb` cannot enrol an account in it.

Right Ctrl, pressed and released on its own, lets go of the mouse and the keyboard. i3's
own keys keep working while the window has the focus. Closing the window leaves the
session on the computer open. More can be set by hand in the answers file, for example:

```yaml
vars:
  entra_rdp_more_hosts:                   # besides the one you are asked for
    - {name: PC-0816, address: "10.0.0.6", user: someone@example.org}
  entra_rdp_browser: chromium             # any program that opens the page it is given
  entra_rdp_share: ~/Shared               # Windows sees it as \\tsclient\host
  entra_rdp_scale: 150                    # percent; the default follows Xft.dpi
  entra_rdp_grab_keyboard: true           # every key goes to Windows, i3's too; Right Ctrl lets go
  entra_rdp_args: ["/f"]                  # any other FreeRDP option; here: full screen
  entra_rdp_build: true                   # builds FreeRDP 3.35.1, see below
```

The last one is only for computers that answer a sign-in with `0x80090308`; `rdp-entra`
tells you when yours is one. They want the sign-in to be for their device id, which FreeRDP
does from 3.35.1 on, and backports has 3.34.1. `sb` then builds Debian's own source of the
newer version, once, in a few minutes. Only the build tool (sbuild) is installed for it: the
hundreds of packages that FreeRDP itself needs stay in a small Debian 13 that is deleted
afterwards. When backports catches up, `apt` replaces the package by itself.

To undo the module, answer no to the broker first and apply. Then switch the module off
in the answers file, and:

```sh
rm -r ~/.local/bin/rdp-entra ~/.local/lib/freerdp-aad ~/.config/rdp-entra ~/.local/state/rdp-entra
rm -f ~/.local/share/applications/{freerdp-aad-handler,rdp-entra}.desktop
sed -i '/ms-appx-web/d' ~/.config/mimeapps.list
sudo rm /etc/apt/sources.list.d/sb-backports.sources /etc/apt/preferences.d/sb-freerdp /etc/firefox-esr/sb-entra-rdp.js
sudo apt update && sudo apt purge freerdp3-x11 'libfreerdp*3-3' 'libwinpr3-3'
```

The last line also takes FreeRDP away from `sb-winvm`; `sb apply -m windows_vm` brings
Debian 13's own version back.

## Adding a module

```sh
./sb new-module my_thing
```

A module is an Ansible role with a `module.yml` beside it:

```
roles/my_thing/
  module.yml          what sb needs: title, kind, questions, checks, hands-on steps
  tasks/main.yml      the Ansible tasks
  defaults/main.yml   a default for every variable, including every question
```

`module.yml` keys: `title`, `description`, `kind` (`core` or `optional`), `order`
(lower runs first), `root` (does it need sudo), `default` and `detect` (preselection
for optional modules), `requires` (other modules), `questions`, `steps`, `checks`,
`message` (printed after an apply). The existing modules are the reference. A
question can carry `match`, a regular expression its answer has to match in full, and
`match_help`, the same rule in words; `sb` then refuses other answers as they are typed.
`when` on a question, a check or a step maps answers to the values they need to have
for it to apply (`{windows_vm_install: unattended}`; a list of values means any of
them), and a list of such mappings applies when one of them holds.

Conventions the tests enforce:

- Tasks run as your user; add `become: true` for root.
- Prefix system paths with `{{ sb_root }}`, and guard anything that cannot run against
  a scratch root (packages, services, users, live-session commands) with
  `when: sb_live`. That is what makes the scratch test below possible.
- Question variables start with the module's name and have a role default.

## Testing

```sh
python3 -m unittest discover -s tests                   # static checks; Python and PyYAML only
python3 -m unittest discover -s roles/displays/tests    # sb-displays, against stand-in commands
python3 -m unittest discover -s roles/windows_vm/tests  # sb-winvm, against stand-in commands
python3 -m unittest discover -s roles/entra_rdp/tests   # rdp-entra, against stand-in commands
tests/scratch-run.sh                                    # the real playbook on a scratch root and home
./sb plan --no-sudo                                     # dry run against this machine, no password
```

The scratch run needs Ansible but no sudo, and touches nothing real. It does a dry
run that must write nothing, applies every module, applies again to prove nothing
changes, and then checks that a failing module stops neither the modules after it nor
the handlers.

## Layout

```
bootstrap.sh            stage 0
sb, sblib/              the command-line tool
site.yml, tasks/        the playbook
roles/<module>/         one module each; roles/common/ holds shared task files
plugins/callback/       reports task results back to sb
tests/                  static tests and the scratch run
```
