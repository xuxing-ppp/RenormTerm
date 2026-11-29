# Installation

[Back to README](../README.md)

Install from a Git checkout on the machine that will run the workspace.
The installer shows the tools it found, their compatibility and proposed
changes. Add `--dry-run` to review the plan before applying it.

## Ubuntu

RenormTerm targets Ubuntu 26.04 on x86-64. Workspaces require a user systemd
manager and cgroup v2. The user manager must survive the last SSH logout
for disconnected jobs to keep running. Check these conditions with
`renorm doctor`.

```bash
./bin/renorm install --shared
```

APT changes require sudo authorization. The installer adds a Bash startup
hook. Open a new Bash shell, or load the hook in the current shell with:

```bash
source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash"
```

Reloading removes the old `y` function if it came from RenormTerm. Use
`./bin/renorm install --pilot` to leave Bash startup unchanged. RenormTerm
shells still provide `rb`.

## macOS

Use Apple Silicon with Python 3.12 or later. If the launcher cannot find
a compatible interpreter, set `RENORM_PYTHON` to its absolute path.

```zsh
./bin/renorm install --private --dry-run
./bin/renorm install --private
```

RenormTerm keeps Zellij private and uses Homebrew for missing tmux or
utf8proc in this install mode. It uses your existing zsh configuration.
Add the following line to `~/.zshrc` and open a new shell to enable
`renorm` and `rb`. To enable them immediately, run the line in the
current zsh session.

```zsh
[[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh" ]] && source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh"
```

## Dependency choices

| Install option | How the installer handles missing tools |
| --- | --- |
| `--shared` | Preferred interactive mode. On Ubuntu, uses APT or publishes an official release through `~/.local/bin`. |
| `--private` | Installs supported portable tools in the private runtime. System tools such as tmux and timg on Ubuntu still use APT. |
| `--manual` | Prints installation instructions. Rerun the installer after providing the tools. |

Compatible user-installed tools and suitable existing private copies can
be reused. Use `--dep NAME=shared|private|manual` to override the strategy
for an individual tool. Repeat the option for multiple tools. For example,
`./bin/renorm install --dep lazygit=shared` requests a shared Lazygit.
Unattended installs that need to add dependencies require an explicit mode
or a previously saved strategy.

The [compatibility manifest](../deps/compatibility.json) lists required
interfaces and minimum versions. The [release manifest](../deps/tools.json)
records recommended downloads and SHA-256 digests. Pass `--archives DIR`
to reuse matching release archives with the same checksum verification.
Use `--local` with a pre-provisioned runtime for offline migration checks.

Pandoc powers document conversion for DOCX, PPTX, ODT, EPUB, XLSX and
Pandoc-readable text formats. The installer uses the pinned 3.14 release
(compatible with 3.8.3 or newer) rather than an older distribution package.
It adds about 162 MiB on Ubuntu and 188 MiB on macOS, plus the usual checksum
verification and license notice.

Neovim plugins, parsers, Mason language tools and the bundled Zellij popup
stay private. Manage project environments, repositories and GPU tools
separately.

## Local settings

With the default XDG paths, add the following to
`~/.config/renormterm/local.lua` to update Typst previews on save.

```lua
vim.g.renorm_typst_save_only = true
```

If you set `XDG_CONFIG_HOME`, use its `renormterm` directory instead.
Dialogs use a dark palette by default. Set `RENORM_MENU_THEME=light` or
put `light` in `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/menu-theme`
for a light palette.

## Update, move and roll back

`renorm update` requires a clean checkout. It uses the current Git revision,
retains compatible dependency selections and saved strategies, and verifies
the private runtime before swapping it in. Manage Git revisions separately.
Use `renorm install` to repair shared dependencies or change a strategy.

Configuration links in `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm` point
into the checkout. If you move it, rerun the installer there. To roll back,
save local changes, check out the intended revision, then run the installer.
The installer protects unowned paths and rejects RenormTerm XDG directories
that are themselves symlinks.

Migration reuses existing managed terminals and task scopes. Legacy outer
shell panes remain live. Save work and exit those shells when safe before
closing the last project client. Old editor recovery files remain available
for manual recovery when they cannot be imported as layout data.

## Uninstall

Save work, stop projects and review `renorm uninstall --dry-run`. Then
run `renorm uninstall`. It asks before deleting saved recovery records.
For scripts, `--confirm-remove-recovery` approves that deletion while
retaining checks for live sessions and tasks.

Default uninstall keeps the checkout, local overrides, shared software
and its ownership records. Shared releases remain directly runnable.
Uninstall removes an unchanged Bash hook recorded by the installer.
Remove any manually added shell integration yourself, including the zsh
line above. Review shell startup files for older installs without a hook record.

Preview removal of recorded shared additions with
`renorm uninstall --dry-run --remove-shared NAME`. Repeat `--remove-shared`
for multiple tools. APT removals are simulated and checked for reverse
dependencies. Scripts use `--confirm-remove-shared` to approve these
removals. Recorded Homebrew additions stay installed and can be inspected
with Homebrew.
