# Installation

[Back to README](../README.md)

Install RenormTerm on the machine that will run the workspace. Normal use
installs a verified GitHub Release. Use a Git checkout when you develop
RenormTerm itself or verify unreleased changes.

The launcher requires Python 3.11.4 or later with `tarfile` extraction
filters. The release bootstrap also needs `curl` and a POSIX shell.

## Release installation

Download the bootstrap, review the dry-run plan and install the latest
stable release:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --dry-run
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --preset minimal
```

The same script can be piped to `sh -s --`. It opens the controlling terminal
for confirmation even when the script arrives on stdin. Use `--yes` or
`--non-interactive` for unattended installation.

Install a specific release with `--version`. The bootstrap uses tag
`vVERSION` and the assets `renormterm-VERSION.tar.gz` and
`renormterm-VERSION.tar.gz.sha256`:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --version 0.1.0 --dry-run
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --version 0.1.0 --preset minimal
```

Without `--version`, the bootstrap resolves the latest stable GitHub
Release. Keep the checksum sidecar beside an archive when using
`--archive /path/to/renormterm-VERSION.tar.gz`; the bootstrap verifies the
archive, artifact identity, file hashes and permissions before executing
the packaged launcher.

Managed application files live under
`${XDG_DATA_HOME:-$HOME/.local/share}/renormterm-app/versions/<artifact-id>/`.
The existing `deployment.json` records the active application, links and
Python runtime. A checkout installation that was not migrated keeps its
application files under the checkout.

### Minimal preset and dependency policies

Every feature and language component defaults to **On** and becomes usable when
its optional dependencies are available. A fresh configuration starts with the
**Minimal** provisioning preset: the core workspace and its build prerequisites.
Use `--preset recommended` to provision PDF and image previews, the Lazygit panel
and persistent terminals, or `--preset full` to provision the full catalog.
Presets choose packages to install; they do not change feature activation.
Missing optional dependencies remain unavailable until installed. Persistent
terminals depend on tmux and remain optional.

**Private** is the default for tools with a RenormTerm release or Mason package;
other tools use **Shared**. Existing configured providers and selections are
preserved, and Manager Packages can set Private or Shared for an individual
tool. See [Dependency choices](#dependency-choices).

The installer prints the tools it found, their compatibility and the proposed
changes. Add `--dry-run` to review without applying. An unattended install that
adds dependencies must pass an explicit preset, provider or selection override.
After installing on Ubuntu, open a new Bash shell. On macOS, complete the
[zsh setup](#macos) before launching.

```sh
renorm ~/projects/example
```

Use an existing directory. Run `renorm` by itself to open the current folder.

## Application upgrade and runtime update

These are separate operations:

| Operation | Command | Changes |
| --- | --- | --- |
| Application Upgrade | `renorm manage upgrade` | Replaces the RenormTerm application with a newer verified artifact. Managed releases keep the active and previous versions. |
| Runtime Update | `renorm manage update` | Refreshes installed, provisioned runtime dependencies for the current application. It does not install missing optional tools or change application code. |

Application replacement requires all RenormTerm workspaces and persistent
terminals to be closed. An idle persistent terminal blocks deployment just
like a running one. If the private terminal backend cannot be verified, the
operation fails safely. Unrelated tmux sessions do not block deployment.

Review either operation first:

```sh
renorm --version
renorm manage upgrade --dry-run
renorm manage upgrade --version 0.2.0 --dry-run
renorm manage upgrade --archive /path/to/renormterm-0.2.0.tar.gz --dry-run
renorm manage update --dry-run
```

Remove `--dry-run` to apply. Use `--yes` for unattended runs. The commands must
run from the active installation and outside RenormTerm workspaces.

An Application Upgrade reuses the current private runtime when the release
changes only application files. If pins, locks or runtime inputs changed, the
compatible Private runtime changes are staged in the same transaction. Prepare
incompatible Shared dependency changes separately through their package
manager before upgrading. Rollback checks the current configuration and runtime
against the previous application.

`renorm manage update` refreshes only provisioned components that are already
installed, reuses the saved dependency strategy, and verifies the private
runtime before swapping it in. A missing optional tool is reported and points
back to the installer. In a Git checkout, commit local changes first. Mason
tools, plugin locks, parsers and private or shared release bundles are updated
only when selected. System, APT and Homebrew tools remain with their own package
managers. Manage Git revisions separately.

To roll back a managed application:

```sh
renorm manage rollback --dry-run
renorm manage rollback
```

Rollback switches to the previous successful managed application and keeps the
version it replaced, so the operation is reversible. It is available only after
a later managed application has replaced the active one. A first managed
installation or checkout migration records no previous application, so rollback
becomes available after the next Application Upgrade or local deployment. It
does not select an older release by tag. To install a specific older release
instead, use `renorm manage upgrade --version VERSION`. A checkout deployment
rolls back with Git: check out the intended revision and rerun its installer.

For a managed installation created before these commands were bundled, use the
release bootstrap with `--upgrade`:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --upgrade
```

## Lossless checkout migration

A registered checkout can move to managed application storage without losing
configuration, provider selection or user data. Save work and stop workspaces
so persistent tasks can finish, then run the release bootstrap from a trusted
checkout or use the downloaded script:

```sh
# from the trusted checkout
sh ./install.sh --dry-run
sh ./install.sh

# or from the published bootstrap
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --dry-run
```

Migration requires a compatible private runtime and unchanged dependency
contract files. It preserves the existing configuration and dependencies,
rejects configuration or provider overrides, and refuses to run while workspaces
or persistent terminals are active or unverified. The Git checkout itself is not
modified. After migration, editing that checkout has no effect until you deploy
again explicitly.

## Developer installation

Use a checkout when you change RenormTerm source, its configuration, dependency
catalog or installers. Daily local development should use
`scripts/deploy-local.sh`, which keeps the checkout separate from the managed
application that is running. The commands below install directly from the
checkout, so edits become live after restarting workspaces; use them only when
you want that behavior. An existing checkout can be migrated to managed storage
at any time without losing configuration.

### Ubuntu

RenormTerm targets Ubuntu 26.04 on x86-64. Workspaces require a user systemd
manager and cgroup v2. The user manager must survive the last SSH logout for
disconnected jobs to keep running. Check these conditions with
`renorm manage doctor`.

```bash
./bin/renorm manage install --dry-run
./bin/renorm manage install
```

APT changes require sudo authorization. The installer adds a Bash startup
hook. Open a new Bash shell, or load the hook in the current shell with:

```bash
source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash"
```

Reloading removes the old `y` function if it came from RenormTerm. Use
`./bin/renorm manage install --pilot` to leave Bash startup unchanged.
RenormTerm shells still provide `rp` and `rb`. The integration reloads
idempotently. It keeps an existing conflicting `renorm` alias or function, and
an existing `rp` or `rb` alias, function or external command, instead of
overwriting it; it warns when a shortcut was not installed.

### macOS

Use Apple Silicon with the Xcode Command Line Tools for native builds.
The launcher discovers system, PATH, Homebrew, uv and Conda/Miniforge
interpreters. Auto reuses a stable compatible interpreter and avoids project
virtual environments. Set `RENORM_PYTHON` to an absolute path for a one-run
override, or choose a persistent interpreter with:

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

Auto can reuse a compatible Shared Zellij, including Homebrew Zellij, or a
pinned Private Zellij. It can also use Homebrew for missing tmux or utf8proc.
It uses your existing zsh configuration. Add the following
line to `~/.zshrc` and open a new shell to enable `renorm`, `rp` and `rb`. To
enable them immediately, run the line in the current zsh session.

```zsh
[[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh" ]] && source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh"
```

### Local deployment workflow

`scripts/deploy-local.sh` builds the current checkout, including modified
tracked files, verifies the local artifact, and deploys it through the same
bootstrap used by releases. It keeps the temporary build outside the checkout
and removes it afterwards.

```sh
scripts/deploy-local.sh --dry-run
scripts/deploy-local.sh
scripts/deploy-local.sh --yes
scripts/deploy-local.sh --interactive
```

Run it from an external terminal, not inside a RenormTerm workspace. An active
or unverified workspace or persistent terminal blocks the switch.

The wrapper selects the operation automatically:

- no deployment: first managed installation;
- a registered checkout: lossless migration to managed storage;
- another managed application: an Application Upgrade;
- the same artifact: no change, after verifying the deployment.

Only tracked, allowlisted files are included. `git add` a new file and list it
in `scripts/release-files.txt` before building. Editing source does not affect the running
managed application; only an explicit deploy does. A pure application change
reuses the private runtime. `--dry-run`, `--yes`, `--non-interactive`,
`--interactive` and installer options such as `--preset`,
`--dependency-mode`, `--dep`, `--feature`, `--language`, `--component`,
`--archives` and `--pilot` are forwarded. `--archive`, `--version` and
`--upgrade` are selected by the wrapper and cannot be passed through.

After a later local deployment has replaced an active managed application, use
`renorm manage rollback` to return to it. The first local deployment, like a
first checkout migration, has no previous managed application and therefore
nothing to roll back. The checkout is never overwritten, and cleanup or rollback
still use the existing managed transactions.

## Install strategies

```bash
./bin/renorm manage install --dependency-mode auto --dry-run
./bin/renorm manage install --dependency-mode private --dry-run
./bin/renorm manage install --dependency-mode advanced --dep lazygit=shared --dry-run
```

Dependency installation modes plan a first installation only. The configuration
stores concrete Private/Shared overrides that differ from the static default;
later installs, updates, repairs and application upgrades preserve them.

| Mode | Behaviour |
| --- | --- |
| Auto | Reuse a compatible Shared installation when supported, otherwise install Private. Shared-only tools remain Shared. This is the default for new installations. |
| Private | Prefer Private wherever Private is supported; shared-only tools remain Shared. |
| Advanced | Use the Auto plan, then apply `--dep NAME=shared\|private` adjustments. |

Interactive first installations prompt for the mode on a terminal; Advanced
then offers a per-dependency adjustment prompt (leave blank to keep Auto). On a
terminal, an explicit `--dependency-mode auto` or `private` skips the mode
prompt, while `advanced` opens the adjustment prompts unless `--dep` is also
given. Established installations reject bulk modes; use `--dep NAME=shared|private`
or Manager Packages for explicit per-package changes. `--dep` or `--yes` skips
the prompts; without a terminal the run is non-interactive.

Each package has exactly one configured provider. Shared means a compatible
user-owned installation; RenormTerm verifies and executes it but never installs,
updates, relocates or removes it. Private means a pinned RenormTerm release or an
owned Mason package. A new Shared choice requires a compatible Shared
installation before Review; Private requires a supported Private backend.
Existing configured providers are retained by later installs, repairs, updates,
deployments and application upgrades. Automatic cross-provider fallback does not
exist.

## Validation, Recheck and feature availability

Workspace and editor startup evaluate the configured providers and verify their
applied execution bindings. Each execution context has its own cached validation
status keyed by command and execution evidence; one workspace cannot consume
another workspace's results. Private releases require a recorded target, a
matching installed pin and the verified content signature. Mason tools require a
recorded receipt matching the pinned version and RenormTerm ownership. Shared
tools must match the actual execution wrapper.

Startup never rewrites an execution binding. A compatible configured provider
without a usable binding reports Activation pending and requires Review and
Apply in Manager; a binding from the other provider is a mismatch. A missing or
incompatible optional dependency disables only its dependent feature or language
component and prints one summary when a workspace is created. A missing
runtime-core dependency produces an actionable startup error and opens the
standalone recovery Manager. Do not edit the validation cache manually. After
changing an installation, run:

```sh
renorm manage doctor
renorm manage doctor --recheck
```

`--recheck` ignores cached behavioural probes. Probe failures are bounded and
transient failures are not retained as stable incompatibilities.

## Explicit legacy migration

Ordinary install, upgrade and deployment reject a legacy v1 dependency
configuration. Back up the configuration and state directories, review the
migration, then opt in explicitly:

```sh
renorm manage deploy --migrate-legacy --dry-run
renorm manage deploy --migrate-legacy
# Published/managed installations:
renorm manage upgrade --migrate-legacy
```

The migration writes configuration v2 only as part of the reviewed transaction.
Direct upgrades from v0.1.0 and cross-format rollback are unsupported. Use the
explicit deployment or upgrade migration command with the candidate artifact.
Direct checkout deployment reconciles the runtime transactionally.

## Dependency choices

### Presets

| Preset | Packages provisioned at installation |
| --- | --- |
| Minimal | Core workspace and build prerequisites. Default for a fresh install. |
| Recommended | Adds PDF and image preview packages, the Lazygit panel and persistent terminals. |
| Full | Provisions all catalog feature and language packages. The host and available providers determine which tools can be installed. |

Existing Custom configurations remain loadable, but the preset is no longer
used as an ongoing package requirement. Installed packages are preserved and
missing optional packages are not restored automatically.

Pass `--preset minimal`, `--preset recommended` or `--preset full` to provision
packages explicitly. Omit `--preset` to preserve installed packages without
provisioning missing optional packages. Feature and component activation
defaults to On and is independent of provisioning.

```bash
./bin/renorm manage install --feature typst_preview=off --component python:lsp=on --dry-run
```

Use `--language NAME=on|off` to toggle all roles for a language. These switches
change activation only; they do not install packages. A feature-only Review and
Apply succeeds even when optional dependencies are unavailable; it schedules no
installation, activation or Provider change. Enabling a feature only makes it
available once Packages installs or activates its configured providers. Missing
optional dependencies leave the configured On item unavailable until then. Install one Private package explicitly without changing
activation through Manager Package Details or:

```bash
./bin/renorm manage install --package termpdf --dry-run
./bin/renorm manage install --package termpdf
```

Shared software remains the user's responsibility. The user configuration lives
at `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/config.json`.

### Provider selection

| Provider | How the installer handles dependencies |
| --- | --- |
| Private | Uses a pinned RenormTerm release or owned Mason package. |
| Shared | Reuses a compatible external tool. RenormTerm never installs, updates, relocates or removes Shared software. |

Use `--dep NAME=shared|private` to change an individual tool. Unsupported or
unknown providers are rejected during configuration validation. Only concrete
choices that differ from the static backend default are persisted; startup and
later installs never change a configured provider or fall back to the other one.
For a first unattended installation, pass an explicit preset or dependency mode.
For an established installation, pass explicit per-tool providers.

For C/C++ support, a Shared clangd 21 or newer is validated against C and C++
compilation databases. This includes Xcode or Homebrew LLVM on macOS and
versioned system executables on Ubuntu. An explicit Private choice keeps clangd
on the Mason backend.

Legacy RenormTerm-owned Shared releases may exist under `~/.local/opt/<tool>/`
or `~/.local/opt/renormterm/<tool>/`. RenormTerm discovers and uses them but
never updates, relocates or removes them. The one-time legacy migration
preserves compatible Shared policies as explicit overrides.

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

Neovim 0.13.0 or newer is the supported editor baseline. Private installations
use the pinned 0.13.0 release; Shared Neovim must satisfy the same minimum and
behavioral checks. Neovim plugins, parsers, Mason language tools and the
bundled Zellij popup stay private. Manage project environments, repositories
and GPU tools separately.

## Ownership boundaries

RenormTerm owns only the paths it records. The managed application lives under
`renormterm-app`, the private runtime under `renormterm/runtime`, and user
configuration, state and cache under their XDG directories. Application links
are owned only while they still point at the recorded target.

Shared dependencies keep the ownership of their provider. APT and Homebrew
packages stay with those package managers; RenormTerm records additions only
for safe reporting and removal. Verified shared releases use
`~/.local/opt/<tool>` and `~/.local/bin/<tool>`. User-owned tools and tools with
unknown ownership are retained. Project files, repositories, Python
environments and user configuration are never modified by application upgrades
or local deployments.

A local deployment builds in a temporary directory and only writes managed
application storage through the normal deploy transaction. The Git checkout and
uncommitted edits remain under the developer's control.

## Local settings

Open RenormTerm Settings with `renorm settings`, **Space ,** or **Ctrl-r ,**.
The fixed Appearance, Editor and Preview sections are also available outside a
workspace. Stored preferences live in
`${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/settings.json`.

Persisted settings and `local.lua` overrides remain distinct. The following
overrides Typst Live Preview to update on save:

```lua
vim.g.renorm_typst_save_only = true
```

Tab icons are enabled by default. Run `:IdeTabIcons off` to use the text
fallback, where persistent terminals have a `[P]` prefix; the bare command
toggles. `vim.g.renorm_tab_icons` in `local.lua` overrides the stored value:

```lua
vim.g.renorm_tab_icons = true
```

Temporary file tabs are enabled by default. Run `:IdeFileTabs persistent` to
open files permanently; `:IdeFileTabs preview` restores the default and
`:IdeFileTabs` toggles. Switching to Persistent promotes an existing
temporary tab instead of closing it.

File-type icons come from the bundled, locked internal Neovim plugin
`nvim-web-devicons`; they are not a Manage dependency. Glyphs are drawn by
your terminal client's font. Without a Nerd Font, text-only indicators remain
fully functional, including when RenormTerm runs over SSH.

If you set `XDG_CONFIG_HOME`, use its `renormterm` directory instead.
Theme is a global persisted preference. Choose Dark or Light in Settings.
Theme changes take effect when the workspace is reopened; detaching and
reattaching keeps the current theme. Settings always displays the persisted
preference, including outside a workspace. Theme controls Manager, Settings,
prompts, Zellij pane frames and the Neovim editor, including the file tree,
statusline, tabs and Snacks pickers. `local.lua` remains available for
unrelated customization; it is not a theme preference.

The first start after upgrading migrates `menu-theme`, `tab-icons`,
`file-tabs` and the old preview settings into `settings.json`. The original
files are renamed with a `.migrated` suffix only after the new store has been
written and verified.

## Cleanup

Review items and their sizes with `renorm manage clean --dry-run`. Clean Up
separates disposable resources, inactive Private copies and unused Private
packages. Disposable resources such as incomplete swaps, rebuildable caches,
rotated logs and obsolete owned application artifacts start selected. Inactive
copies and unused packages are never selected automatically and show why they
are inactive or unused. In-use packages, external Shared tools, active core
targets and user data are excluded. Inactive core Private copies are eligible
when the configured provider is Shared and a compatible Shared installation
remains. Dry-run and execution use the same default selection.
`renorm manage clean --select PATH` removes only reviewed items; deliberate
package removal uses the same package transaction as Dependencies. Live Zellij
sessions, persistent terminals, private backends and
previews block package removal. Interrupted clean transactions are recovered on
the next run. A managed Mason package can also be removed explicitly with
`renorm manage clean --remove-mason NAME --dry-run`; the normal command asks
for confirmation, or use `--yes` in a reviewed script.

## Uninstall and data retention

Save work, stop projects and review `renorm manage uninstall --dry-run` from an
external terminal. Then run `renorm manage uninstall`. Default uninstall removes
deployment links, the managed application, the private runtime, caches and
transient state. It keeps project and terminal records, user
configuration and shared dependency ownership records.

Add `--remove recovery`, `--remove config` or `--remove ownership` to remove
those categories explicitly. `--keep runtime`, `--keep cache` and
`--keep state` retain individual categories. Scripts can use
`--confirm-remove-recovery` to request removal of recovery data. Manual or
unverifiable Mason ownership blocks runtime removal until the evidence is
resolved. Without a deployment manifest, only explicitly requested categories
are removed. `--keep` takes precedence over `--remove`. Using `--keep links`
also preserves the recorded Bash hook and deployment manifest.

Verified managed application versions are removed only while their contents
match the recorded artifact. Empty `renormterm-app` and `renormterm-app/versions`
directories are pruned after removal. Unknown files, changed versions and
unowned directories are retained. If the deployment link is already gone after
an interrupted uninstall, run `manage clean` from a trusted checkout or another
RenormTerm copy with the same HOME and XDG paths, or invoke the still-present
managed `bin/renorm manage uninstall` to retry the final removal.

Remove any manually added shell integration yourself, including the zsh line
above. Uninstall removes an unchanged Bash hook recorded by the installer.
Review shell startup files for older installs without a hook record.

Uninstall never removes Shared software; remove it with its own package
manager. Uninstall preserves the checkout, project files and shared tools with
unknown ownership.

## Interrupted operations and recovery

An application or local deployment records its activation evidence before
changing links. If a deploy, upgrade or rollback is interrupted, rerun the same
command with the same artifact. Recovery uses the deployment manifest to decide
whether to complete the switch or restore the previous application and runtime.
Do not delete links or application directories by hand.

An interrupted uninstall keeps a Clean journal. Rerun uninstall or
`renorm manage clean` from a trusted copy with the same HOME and XDG paths.
Cleanup retries removal only when ownership and unchanged contents still prove
it safe; ambiguous evidence is reported and retained.

If a release archive fails SHA-256 or payload verification, download it again
and keep the matching `.sha256` sidecar. Do not bypass verification. A checkout
migration that reports an incompatible runtime or changed dependency contract
needs that runtime repaired from the original checkout before retrying. For
symptom-specific help, see [Troubleshooting](troubleshooting.md).
