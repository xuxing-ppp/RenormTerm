# Installation

[Back to README](../README.md)

Install on the machine that will run the workspace. The installer shows
the tools it found, their compatibility and proposed changes.
Add `--dry-run` to review the plan before applying it.

The launcher requires Python 3.11 or later with `tarfile` extraction filters
(Python 3.11.4+).

## Managed release

When GitHub Release assets are available, run the POSIX bootstrap from a
trusted checkout of the script or pipe the published script to `sh -s --`.
The bootstrap requires an existing Python and uses curl for remote downloads.

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh | sh -s -- --dry-run
sh install.sh --version 0.1.0 --preset minimal --yes
sh install.sh --archive /path/to/renormterm-0.1.0.tar.gz --dry-run
```

Without `--version`, the bootstrap resolves the latest stable release.
The versioned download uses tag `vVERSION` and the assets
`renormterm-VERSION.tar.gz` and `renormterm-VERSION.tar.gz.sha256`.
Keep the checksum sidecar beside a local archive. The bootstrap opens the
controlling terminal for confirmation, including when the script arrives on
stdin. Use `--yes` or `--non-interactive` for unattended installation.

Managed application files live under
`${XDG_DATA_HOME:-$HOME/.local/share}/renormterm-app/versions/<artifact-id>/`.
The existing `deployment.json` records the active application. An installation
made directly from a manually extracted archive leaves those application
files under the user's ownership.

For a registered checkout, run the bootstrap after closing workspaces and
letting persistent tasks finish. Migration requires a compatible runtime and
preserves the existing configuration and dependencies. If activation is
interrupted, rerun the bootstrap with the same archive to recover before
retrying. Managed installs also record the private runtime and user-file changes
before activating them. Recovery uses the manifest to decide whether to complete
the operation or restore the previous state. Shared package-manager operations
remain separate.

For an active managed installation, review and apply application switches
from outside RenormTerm workspaces:

```sh
renorm --version
renorm manage upgrade --dry-run
renorm manage upgrade --archive /path/to/renormterm.tar.gz --dry-run
renorm manage rollback --dry-run
```

Use `--version VERSION` with `upgrade` to choose a release, or omit it to
use the latest stable release. Remove `--dry-run` to apply the reviewed
change, with `--yes` for unattended runs. To upgrade an installation from
before these commands were bundled, use `sh install.sh --upgrade`. The
`update` command still updates runtime dependencies.

Application switching reuses the current runtime when compatible. Changed
pins and locks can stage required Private runtime changes in the same
transaction. Prepare any incompatible Shared dependency separately before
upgrading. Rollback checks the current configuration and runtime against the
previous application. Successful switches retain the active and previous
versions. Uninstall from an external terminal to remove verified managed
versions, or use `--keep application` to retain them. If the deployment link
is already gone after an interrupted uninstall, run `manage clean` from a
trusted checkout or another RenormTerm copy with the same HOME and XDG paths
to recover the pending cleanup. If the owned application directory is still
present, invoke its `bin/renorm manage uninstall` to retry the final removal.

The checkout installation commands below remain available for development.

## Ubuntu

RenormTerm targets Ubuntu 26.04 on x86-64. Workspaces require a user systemd
manager and cgroup v2. The user manager must survive the last SSH logout
for disconnected jobs to keep running. Check these conditions with
`renorm manage doctor`.

```bash
./bin/renorm manage install
```

APT changes require sudo authorization. The installer adds a Bash startup
hook. Open a new Bash shell, or load the hook in the current shell with:

```bash
source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash"
```

Reloading removes the old `y` function if it came from RenormTerm. Use
`./bin/renorm manage install --pilot` to leave Bash startup unchanged. RenormTerm
shells still provide `rp` and `rb`. The integration reloads idempotently. It
keeps an existing conflicting `renorm` alias or function, and an existing
`rp` or `rb` alias, function or external command, instead of overwriting it;
it warns when a shortcut was not installed.

## macOS

Use Apple Silicon with the Xcode Command Line Tools for native builds.
The launcher discovers system, PATH, Homebrew, uv and
Conda/Miniforge interpreters. Auto reuses a stable compatible interpreter and
avoids project virtual environments. Set `RENORM_PYTHON` to an absolute path
for a one-run override, or choose a persistent interpreter with:

```zsh
renorm manage python
renorm manage python --set auto
renorm manage python --set /absolute/path/to/python3
```

Changing the selection validates the target first and keeps the previous
configuration if validation or writing fails. RenormTerm never installs or
removes Python, uv, Homebrew or Conda environments.

```zsh
./bin/renorm manage install --dry-run
./bin/renorm manage install
```

RenormTerm keeps Zellij private. With Auto, it can use Homebrew for missing
tmux or utf8proc. It uses your existing zsh configuration.
Add the following line to `~/.zshrc` and open a new shell to enable
`renorm`, `rp` and `rb`. To enable them immediately, run the line in the
current zsh session.

```zsh
[[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh" ]] && source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh"
```

## Install strategies

```bash
# Automatic selection (default for fresh installations)
./bin/renorm manage install

# Prefer shared dependencies
./bin/renorm manage install --shared

# Use private dependencies
./bin/renorm manage install --private
```

Auto is the default for a fresh installation. It reuses compatible shared
tools where allowed, then prefers a private release or Mason; an ordinary
tool without a private release can use a supported system package manager.
Available providers depend on the platform and each tool's compatibility.
Existing saved policies are retained, and Manager Packages can set a Policy
for an individual tool.

## Dependency choices

### Presets

| Preset | Optional features and language components |
| --- | --- |
| Minimal | Core workspace, file operations, persistent terminals and Markdown preview. Default for a fresh install. |
| Recommended | Adds PDF and image previews and the Lazygit panel. |
| Full | Enables all catalog features and language components. The host and available providers determine which tools can be installed. |
| Custom | Records individually selected features and language roles, or selections inferred from an older installation. |

Pass `--preset minimal`, `--preset recommended` or `--preset full` to replace
feature and language selections. Omit `--preset` to keep existing selections.
For Custom, use Manager Features or pass individual overrides.

```bash
./bin/renorm manage install --feature typst_preview=on --component python:lsp=on --dry-run
```

Use `--language NAME=on|off` to toggle all roles for a language. The user
configuration lives at `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/config.json`.

### Install policies

| Policy | How the installer handles dependencies |
| --- | --- |
| Auto | Fresh configuration default. Reuses compatible shared tools where allowed, then prefers a private release or Mason. An ordinary tool without a private release can use a supported system package manager. |
| Shared | Reuses a compatible external tool, or installs through APT, Homebrew or a checksum-verified shared release where supported. |
| Private | Uses a compatible private release or Mason package. APT and Homebrew are shared backends. |
| Manual | Prints instructions for missing tools. Provide the tools, then rerun the installer. |

Use `--shared`, `--private` or `--manual` to set the default and request it
for the current install. Use `--dep NAME=auto|shared|private|manual` to override
individual tools. Without a mode flag, a saved Shared or Private default
falls back to Auto where unsupported. Per-tool overrides remain explicit.
Use Auto for mixed system and private tools. For example,
`./bin/renorm manage install --dep lazygit=shared` requests a shared Lazygit.
For an unattended install that adds dependencies, pass an explicit preset,
mode or selection override.

Shared policy prefers an existing compatible tool, then a supported system
package manager, then a checksum-verified official release. Homebrew or APT is
used when available and the candidate meets the compatibility requirements.
Install Homebrew separately if you want to use its formulas.

For C/C++ support, Auto can reuse an existing clangd 21 or newer after checking
it against C and C++ compilation databases. This includes Xcode or Homebrew
LLVM on macOS and versioned system executables on Ubuntu. Use **Migrate**
in Manager Packages to review a provider switch when available. An explicit
Private choice keeps clangd on the Mason backend.

Official shared releases are installed under `~/.local/opt/<tool>/` and linked
from `~/.local/bin/<tool>`. They do not depend on the RenormTerm checkout or
private runtime, so they keep working when uninstall keeps shared tools. Older
`~/.local/opt/renormterm/<tool>/` installations remain usable. Use
`renorm manage deps --relocate-shared NAME --dry-run` to review relocation to the
new path. Relocation requires unchanged ownership, available destinations
and a verified replacement.

The [compatibility manifest](../deps/compatibility.json) lists required
interfaces and minimum versions. The [release manifest](../deps/tools.json)
records recommended downloads and SHA-256 digests. Pass `--archives DIR`
to reuse matching private release archives with the same checksum verification.
`--local` checks a pre-provisioned runtime without fetching missing dependencies.

### Disk usage

Installed size depends on the selected components, providers and tools
already available on the host. Compatible shared tools can avoid a second
private copy. Features can share dependencies, including TermPDF, and
several language tools share Node.js and npm. Plugins, parsers and the
bundled Zellij popup remain private. Manager Overview reports the storage
it measures for the runtime, caches and shared releases. Each total describes
the current installation. Install plans report reused tools and proposed
additions and include APT's simulation when applicable. Release, Homebrew
and Mason additions have no size estimate in the install plan.

Pandoc powers document conversion for DOCX, PPTX, ODT, EPUB, XLSX and
Pandoc-readable text formats. The installer uses the pinned 3.14 release
when the plan needs a release. An existing installation can be reused if it
is at least 3.8.3 and exposes the required conversion interfaces. A fresh
copy of the pinned Pandoc binary uses about 162 MiB on Ubuntu and 188 MiB
on macOS.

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
entries. `renorm manage --direct` keeps the interface in the current
terminal. The Manager stages configuration changes, shows the real dry-run
install plan, and applies it only if the configuration snapshot and plan still
match. It does not bypass the CLI safety checks. Features configure language
and document integrations, Packages handles individual installs, removals,
retention and provider changes, and Maintenance owns environment-wide update,
diagnostic, duplicate, relocation, cleanup and self-uninstall operations.
`renorm manage update --only NAME` and `renorm manage clean --select PATH` expose the
reviewed subsets from a script.

To upgrade an older deployment, save your work, stop running workspaces and
update the checkout to the intended revision. Review the plan with
`./bin/renorm manage install --dry-run`, then run `./bin/renorm manage install` from that
checkout. With no saved configuration, the installer infers a Custom
selection from the old deployment and tool evidence. Leave `--preset` unset
to use those selections. Reopen workspaces after changing features or
language components.

Older top-level maintenance commands such as `renorm install` and
`renorm la` are transitional. They forward to `renorm manage install` and
`renorm ls -a`, print a migration hint on stderr (suppressed for `--json`),
and remain for one release cycle so an older updater can finish upgrading.
They are not part of the public command set. New scripts and documentation
must use the `manage` namespace; the forwarding entries will be removed once
direct upgrades from pre-`manage` releases are no longer supported.

`renorm manage update` requires a clean checkout. It refreshes only enabled
components that are already installed, reuses the saved dependency strategy,
and verifies the private runtime before swapping it in. It does not install a
missing optional tool; the output names it and points to `renorm manage install`.
Mason tools, plugin locks, parsers and private/shared release bundles are
updated only when they are selected. System, APT and Homebrew tools are left
to their own package managers. Manage Git revisions separately.

`renorm manage deps` reports shared/private sources, ownership and duplicates.
When both copies exist, review the verified target and migrate explicitly:

```bash
renorm manage deps --migrate typst=shared --dry-run
renorm manage deps --migrate typst=shared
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

Review disposable items and their sizes with `renorm manage clean --dry-run`. Clean
removes unused private release tools and unused Mason packages whose
ownership record matches an unchanged receipt, along with incomplete runtime
swaps, rebuildable caches and rotated logs. `renorm manage clean --select PATH`
removes only items from a reviewed plan. Manual or unverified Mason
packages, shared tools and user data are retained. Cleanup also protects
packages required by enabled features or components, retained packages and
their runtime dependencies. Live Zellij sessions,
persistent terminals, private backends and previews block private and Mason
removal. Interrupted clean transactions are recovered on the next run.
Manual or unverified Mason packages can be inspected but are never removed by
the general clean pass. Remove one explicitly after reviewing it with
`renorm manage clean --remove-mason NAME --dry-run`; the normal command asks for
confirmation, or use `--yes` in a reviewed script. A package required by a
feature, component or retained package stays protected until that requirement
is released.

## Uninstall

Save work, stop projects and review `renorm manage uninstall --dry-run` from an
external terminal. Then run `renorm manage uninstall`. Default uninstall removes
deployment links, the private runtime, caches and transient state. It keeps
saved project/terminal recovery data, user configuration and shared dependency
ownership records. Add
`--remove recovery`, `--remove config` or `--remove ownership` to remove
those categories explicitly. `--keep runtime`, `--keep cache` and
`--keep state` retain individual categories. Scripts can use
`--confirm-remove-recovery` to request removal of recovery data. Manual or
unverified Mason packages block runtime removal, whether or not a deployment
manifest exists, until `--remove manual-mason` explicitly authorizes their
deletion. Without a deployment manifest, only explicitly requested categories
are removed. `--keep` takes precedence over `--remove`. Using `--keep links`
also preserves the recorded Bash hook and deployment manifest.

Remove any manually added shell integration yourself, including the zsh line
above. Uninstall removes an unchanged Bash hook recorded by the installer.
Review shell startup files for older installs without a hook record.

Before uninstalling, private releases can be migrated to verified shared
copies in the same safe transaction:

```bash
renorm manage uninstall --dry-run --migrate typst=shared
renorm manage uninstall --migrate typst=shared
```

Preview removal of recorded shared additions with
`renorm manage uninstall --dry-run --remove-shared NAME`. Repeat `--remove-shared`
for multiple tools. APT removals are simulated and checked for reverse
dependencies. Scripts use `--confirm-remove-shared` to approve these
removals. Recorded Homebrew additions stay installed and can be inspected
with Homebrew. Uninstall preserves the checkout, project files and shared
tools with unknown ownership.
