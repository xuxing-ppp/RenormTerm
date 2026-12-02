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

Use Apple Silicon with Python 3.11 or later, including `tarfile` extraction
filters (Python 3.11.4+). The launcher discovers system, PATH, Homebrew, uv and
Conda/Miniforge interpreters. Auto reuses a stable compatible interpreter and
avoids project virtual environments. Set `RENORM_PYTHON` to an absolute path
for a one-run override, or choose a persistent interpreter with:

```zsh
renorm python
renorm python --set auto
renorm python --set /absolute/path/to/python3
```

Changing the selection validates the target first and keeps the previous
configuration if validation or writing fails. RenormTerm never installs or
removes Python, uv, Homebrew or Conda environments.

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

Shared policy prefers an existing compatible tool, then a supported system
package manager, then a checksum-verified official release. Homebrew or APT is
used only when it is already available and its version satisfies the
compatibility manifest. RenormTerm does not install Homebrew for you.
Auto still prefers an existing shared tool and otherwise installs private
releases when one is available.

For C/C++ support, Auto can reuse an existing clangd 21 or newer after checking
it against C and C++ compilation databases. This includes Xcode or Homebrew
LLVM on macOS and versioned system executables on Ubuntu. Use **Switch
Provider** in Manager Packages to review any removal of a RenormTerm-managed
Mason copy. An explicit Private choice keeps clangd on the Mason backend.

Official shared releases are installed under `~/.local/opt/<tool>/` and linked
from `~/.local/bin/<tool>`. They do not depend on the RenormTerm checkout or
private runtime, so they keep working when uninstall keeps shared tools. Older
`~/.local/opt/renormterm/<tool>/` installations remain usable. Verify and
reinstall one at the new path with `renorm deps --relocate-shared NAME`;
relocation refuses changed
ownership, occupied targets or failed verification.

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

Live Typst preview uses Tinymist and TermPDF. The standalone Typst CLI is
required for Extended Document Preview, which uses it to compile converted PDF
documents.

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
for a light palette. The same setting pins the native Zellij pane-frame
palette so focused and inactive borders match the rest of RenormTerm.
Reopen an existing workspace after changing it.

## Update, move and roll back

Run `renorm manage` for a reviewed interface over the same update, migration,
cleanup and uninstall operations. Inside a RenormTerm workspace the Manager
opens in a floating Zellij pane; `Space m` and `Ctrl-r m` are equivalent
entries. `renorm manage --direct` keeps the curses interface in the current
terminal. The Manager stages configuration changes, shows the real dry-run
install plan, and applies it only if the configuration snapshot and plan still
match. It does not bypass the CLI safety checks. Features configure language
and document integrations, Packages handles individual installs, removals,
retention and provider changes, and Maintenance owns environment-wide update,
diagnostic, duplicate, relocation, cleanup and self-uninstall operations.
`renorm update --only NAME` and `renorm clean --select PATH` expose the
reviewed subsets from a script.

`renorm update` requires a clean checkout. It refreshes only enabled
components that are already installed, reuses the saved dependency strategy,
and verifies the private runtime before swapping it in. It does not install a
missing optional tool; the output names it and points to `renorm install`.
Mason tools, plugin locks, parsers and private/shared release bundles are
updated only when they are selected. System, APT and Homebrew tools are left
to their own package managers. Manage Git revisions separately.

`renorm deps` reports shared/private sources, ownership and duplicates.
When both copies exist, review the verified target and migrate explicitly:

```bash
renorm deps --migrate typst=shared --dry-run
renorm deps --migrate typst=shared
```

The policy changes only after the target is verified. The old private copy is
removed by the same runtime transaction. A RenormTerm-owned shared copy is
removed only when its recorded identity is unchanged. User-owned shared tools
and tools with unknown ownership are retained.

Configuration links in `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm` point
into the checkout. If you move it, rerun the installer there. To roll back,
save local changes, check out the intended revision, then run the installer.
The installer protects unowned paths and rejects RenormTerm XDG directories
that are themselves symlinks.

Migration reuses existing managed terminals and task scopes. Legacy outer
shell panes remain live. Save work and exit those shells when safe before
closing the last project client. Old editor recovery files remain available
for manual recovery when they cannot be imported as layout data.

## Cleanup

Review disposable items and their sizes with `renorm clean --dry-run`. Clean
removes private release tools that no enabled feature uses, Mason packages
whose ownership record matches an unchanged receipt, incomplete runtime
swaps, rebuildable caches and rotated logs. `renorm clean --select PATH`
removes only items from a reviewed plan. Manual or unverified Mason
packages, shared tools and user data are retained. Live Zellij sessions,
persistent terminals, private backends and previews block private and Mason
removal. Interrupted clean transactions are recovered on the next run.
Manual or unverified Mason packages can be inspected but are never removed by
the general clean pass. Remove one explicitly after reviewing it with
`renorm clean --remove-mason NAME --dry-run`; the normal command asks for
confirmation, or use `--yes` in a reviewed script. A package required by an
enabled feature is refused until that feature is disabled.

## Uninstall

Save work, stop projects and review `renorm uninstall --dry-run`. Then run
`renorm uninstall`. Default uninstall removes deployment links, the private
runtime, caches and transient state. It keeps saved project/terminal recovery
data, user configuration and shared dependency ownership records. Add
`--remove recovery`, `--remove config` or `--remove ownership` to remove
those categories explicitly. `--keep runtime`, `--keep cache` and
`--keep state` retain individual categories. Scripts can use
`--confirm-remove-recovery` instead of `--remove recovery`. Manual Mason
packages block runtime removal until `--remove manual-mason` confirms that
they may be deleted with the private runtime.

Remove any manually added shell integration yourself, including the zsh line
above. Uninstall removes an unchanged Bash hook recorded by the installer.
Review shell startup files for older installs without a hook record.

Before uninstalling, private releases can be migrated to verified shared
copies in the same safe transaction:

```bash
renorm uninstall --dry-run --migrate typst=shared
renorm uninstall --migrate typst=shared
```

Preview removal of recorded shared additions with
`renorm uninstall --dry-run --remove-shared NAME`. Repeat `--remove-shared`
for multiple tools. APT removals are simulated and checked for reverse
dependencies. Scripts use `--confirm-remove-shared` to approve these
removals. Recorded Homebrew additions stay installed and can be inspected
with Homebrew. Uninstall never removes the checkout, project files, manual
Mason packages or shared tools with unknown ownership.
