# Installation

[Back to README](../README.md) · [User guide](user-guide.md)

Install RenormTerm on the machine that will run the workspace. Normal use
installs a verified GitHub Release. Use a Git checkout when you develop
RenormTerm itself or verify unreleased changes.

The launcher is a thin old-syntax entry that verifies a compatible Python 3.11+
with the required standard library and `tarfile` extraction filters before
loading the application. The release bootstrap also needs `curl` and a POSIX
shell.

## Upgrading from earlier releases

**An in-place upgrade from v0.1.0, v0.2.0 or v0.2.1 is unsupported.**
The v0.2.x releases use configuration format 2 and dependency metadata format 3.
Their installed upgrade code cannot delegate to the new release. Back up any
personal files under the old data or cache directories before running the old
uninstaller, especially if you linked your configuration to a directory there.
RenormTerm rejects incompatible retained data read-only instead of migrating
it automatically; the error begins "Existing RenormTerm data uses an
incompatible format and cannot be upgraded directly." A compatible managed
application switch also rejects target formats that do not match the current
application before executing target code or writing user data. Uninstall the
old release, move its incompatible retained records aside (recommended) or
remove them, then install the current release.

Save your work and stop all RenormTerm workspaces and persistent terminals. Use
an external Bash or zsh terminal with the same `HOME` and XDG settings as the
original installation. Review `renorm manage uninstall --dry-run` first. Do not
continue if uninstall fails or is cancelled.

### Reinstall with a backup (recommended)

**Back up before uninstalling.** The default v0.2.x uninstaller removes
`local.lua`, `settings.json`, `config.json` and project recovery records.
Save a copy of the files you want to keep outside RenormTerm's directories.
Check both `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm` and
`${XDG_STATE_HOME:-$HOME/.local/state}/renormterm`. For symbolic links,
back up the actual contents too. Verify the copies before continuing.

Run the installed version's uninstaller.

```sh
renorm manage uninstall --dry-run
renorm manage uninstall
```

After a successful uninstall, move any remaining incompatible records aside.
This step handles files left behind by v0.1.0 or a previous uninstall with
`--keep-config`. Skip it if none remain.

```sh
(
  set -eu
  config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/renormterm"
  state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/renormterm"
  backup=$(mktemp -d "$HOME/renorm-legacy-backup.XXXXXXXX")
  mkdir -p "$backup/config" "$backup/state"
  if [ -e "$config_dir/config.json" ] || [ -L "$config_dir/config.json" ]; then
    mv "$config_dir/config.json" "$backup/config/config.json"
  fi
  for name in dependencies.json managed; do
    if [ -e "$state_dir/$name" ] || [ -L "$state_dir/$name" ]; then
      mv "$state_dir/$name" "$backup/state/$name"
    fi
  done
  printf 'Backup: %s\n' "$backup"
)
```

Confirm that the backup succeeded, then install the current stable release:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --preset minimal
```

Do not copy the backed-up records back into the new installation. They are kept
only for reference or manual inspection.

### Reinstall without a backup

**This permanently discards the old dependency configuration, ownership records
and project recovery records.** Use the backup procedure instead if you may
need those records.

```sh
renorm manage uninstall --dry-run
renorm manage uninstall
```

After confirming that uninstall succeeded, remove the incompatible retained
records:

```sh
(
  set -eu
  config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/renormterm"
  state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/renormterm"
  rm -f -- "$config_dir/config.json" "$state_dir/dependencies.json"
  rm -rf -- "$state_dir/managed"
)
```

After confirming that removal succeeded, install the current stable release:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --preset minimal
```

### What is preserved?

| Data | Result |
| --- | --- |
| Project files and Git repositories | Remain in place. |
| Shared software | Remains installed and externally managed. |
| Personal editor settings | The v0.2.x default uninstall removes recognized configuration files. Copy desired Lua settings from your backup into the new personal `editor/init.lua` after first launch. Reconfigure preview preferences in Settings. |
| Shell startup files | Installer-owned shell hooks are removed when unchanged; manually added integration and other customizations remain. Reapply shell integration as needed. |
| Old dependency configuration and ownership records | Kept only in the optional backup; not imported. Configure features, providers and Python selection again as needed. |
| Project recovery records | Kept only in the optional backup; not imported. Reopen projects and recreate saved layouts and persistent terminal registrations as needed. |
| Private runtime and application | Removed by the old uninstaller and installed again as required by the new configuration. |

The commands above use `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm` and
`${XDG_STATE_HOME:-$HOME/.local/state}/renormterm`. If you use custom XDG
directories, run the uninstaller, snippets and installer in the same shell
environment (same `HOME`, `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `XDG_DATA_HOME`
and `XDG_CACHE_HOME` settings). The uninstaller and installer handle custom
XDG data/cache paths themselves. Do not delete entire XDG configuration, state
or data directories.

After installing, open a new shell, run `renorm --version` and
`renorm manage doctor`, and open a project to verify the new installation.

## Release installation

Download the bootstrap, review the dry-run plan and install the latest stable
release:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --dry-run
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --preset minimal
```

The same script can be piped to `sh -s --`. It opens the controlling terminal
for confirmation even when the script arrives on stdin. Use `--yes` or
`--non-interactive` for unattended installation.

Install a specific release with `--version VERSION`. The bootstrap uses tag
`vVERSION` and the assets `renormterm-VERSION.tar.gz` and
`renormterm-VERSION.tar.gz.sha256`:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --version VERSION --dry-run
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --version VERSION --preset minimal
```

Without `--version`, the bootstrap resolves the latest stable GitHub Release.
Keep the checksum sidecar beside an archive when using `--archive
/path/to/renormterm-VERSION.tar.gz`; the bootstrap verifies the archive,
artifact identity, file hashes and permissions before executing the packaged
launcher.

Managed application files live under
`${XDG_DATA_HOME:-$HOME/.local/share}/renormterm-app/versions/<artifact-id>/`.
The existing `deployment.json` records the active application, links and
deployment ownership; Python is not stored there. A checkout installation that
was not migrated keeps its application files under the checkout.

### Minimal preset and provider defaults

Every feature and language component defaults to **On** and becomes usable when
its optional dependencies are available. A fresh configuration starts with the
**Minimal** provisioning preset: the core workspace and its build prerequisites.
Use `--preset recommended` to provision PDF and image previews, the Lazygit
panel and persistent terminals, or `--preset full` to provision the full
catalog. Presets choose packages to install; they do not change feature
activation. Missing optional dependencies remain unavailable until installed.
Persistent terminals depend on tmux and remain optional.

Every applicable Catalog tool has an explicit `private` or `shared` Provider
in the complete v3 configuration; there is no inherited or implicit default.
The first-install and upgrade initializer fills only missing Providers: a
compatible Shared installation is preferred, otherwise a supported Private
backend is chosen, otherwise Shared is recorded explicitly as unavailable. This
choice prepares or reports provisioning only and never creates runtime
cross-Provider fallback. After initialization, only the configured Provider is
eligible. Feature, Provider, Python and installation edits remain independent.
See [Dependency choices](#dependency-choices).

The installer prints the tools it found, their compatibility and the proposed
changes. Add `--dry-run` to review without applying. An unattended first
installation accepts an explicit preset, `--dep` Provider choice or `--yes`.
After installing, open a new shell so the shell integration is loaded.

```sh
renorm ~/projects/example
```

Use an existing directory. Run `renorm` by itself to open the current folder.

## Application upgrade

Manage the installed application from the active installation:

```sh
renorm manage upgrade
renorm manage upgrade --version VERSION
renorm manage upgrade --archive /path/to/renormterm-VERSION.tar.gz
```

`renorm manage upgrade` switches to the latest stable GitHub Release.
`--version VERSION` switches to the specified official release, including an
older compatible release (downgrade). `--archive PATH` switches using a local
installation archive. All three entry points use the same managed Application
switching transaction.

**Only use archives from sources you trust.** Both Manager review and
`--dry-run` run the target's upgrade code after verification. A matching
checksum verifies integrity but cannot establish who produced a local archive.
Review shows the proposed changes. Installation requires confirmation or
`--yes`.

Application replacement requires all RenormTerm workspaces and persistent
terminals to be closed. An idle persistent terminal blocks deployment just
like a running one. If the private terminal backend cannot be verified, the
operation fails safely. Unrelated tmux sessions do not block deployment.
Review a switch first:

```sh
renorm --version
renorm manage upgrade --dry-run
renorm manage upgrade --version VERSION --dry-run
renorm manage upgrade --archive /path/to/renormterm-VERSION.tar.gz --dry-run
```

Remove `--dry-run` to apply. Use `--yes` for unattended runs. The commands must
run from the active installation and outside RenormTerm workspaces.

If the target Artifact ID is identical to the active one, the command reports
that it is already active. It leaves the active application, runtime and
configuration unchanged. Repeating the command can still reclaim verified
inactive versions. A dry run leaves them in place. Separate development
builds can share a version number, so the Artifact ID determines the switch.

An Application Upgrade is one independent transaction over the target
application's Catalog, pins and private preparation. It reuses the shared
installation transaction and planning/review boundary: format preflight,
activity check, complete plan and confirmation happen before any persistent
change. Healthy Private records whose pin, content and target compatibility
still match are reused without reinstalling; an upgrade that needs no runtime
preparation reuses the current private runtime. When pins, locks, application
preparation or the dependency set change, a staged runtime copy is verified and
committed atomically.

- Every recorded Private installation is maintained, including installations
  whose configured Provider is Shared, whose Feature is Off or which no current
  plan references. Missing, corrupt, incomplete or pin-mismatched records and
  target-incompatible installations are prepared directly under the target
  specification and replaced atomically. Pending or unsafe-path evidence blocks
  the upgrade rather than being modified or cleared.
- Every applicable Core must be usable after Upgrade. A compatible configured
  Shared Core is verified and reused; a missing or incompatible Shared Core
  blocks the switch before any persistent change. A missing or broken Private
  Core is listed in the plan and prepared in the same transaction, and is
  disclosed under Additional Installations because it was not separately
  selected by the user. A healthy Private Core is reused read-only and is not
  an additional installation.
- Newly added Catalog dependencies initialize only the missing Provider entry
  in configuration. Added Optional dependencies are never installed
  automatically, whether their configured Provider is Private or Shared; they
  remain unavailable until installed later through Install. Features, language
  components, Python selection and existing Providers for retained tools are
  preserved.
- Dependencies removed from the target Catalog are listed in the plan.
  RenormTerm drops their Provider configuration; if a removed dependency owns a
  Private dedicated directory (recorded or residual), the same transaction
  removes that entire directory including extra or replaced content, its
  Private record and its entry. Removal validates the dedicated path boundary
  and refuses unsafe symlinks or escaping paths without touching the target;
  external Shared software and files outside dedicated directories are never
  modified. No retired or orphan installation state is retained.
- Equivalent healthy reuse, refreshed pins and added Private Core each use the
  same plan data, structured presentation and confirmation as first
  installation and package operations. Plans list source/version, installation
  type, reason and dependency chain, and the reviewed plan is checked again
  before commit. `--dry-run` uses the same planning and format checks without
  modifying the deployment, configuration, runtime, records or validation
  cache.

Application switching is available only between compatible application
formats: the target artifact's project index, dependency configuration, runtime
dependency metadata, Private installation records and recovery journal formats
must match the current application exactly. Missing, older or newer format
versions are rejected before target application code, workspace activity checks
or runtime planning run, and before any user data is written. See
[Upgrading from earlier releases](#upgrading-from-earlier-releases) for the
one-time reinstall from v0.1.0 or v0.2.x.

The active application checks its ownership, verifies the target files and
requires the target's `bin/renorm_upgrade_v1.py` entry point. It starts that
entry point in a separate Python process. The target interprets its own
dependency catalog, plugin pins and installer arguments. Manager receives
display lines, blockers and a digest of the reviewed plan. The CLI shows the
target's plan directly. Neither path loads personal or project Lua to prepare
the upgrade.

Only the target takes the maintenance lock for execution. It handles pending
recovery, checks activity and rechecks the plan before switching. A changed
plan requires a new review. Runtime, configuration, Private records, deployment
links and manifest commit together. A failed or interrupted switch restores
the previous state or keeps evidence for recovery. If a preview reports an
unfinished transaction, close workspaces and retry the upgrade without
`--dry-run` to allow recovery before a new plan. An inactive verified copy of
the target may remain after a failure for reuse or later cleanup. A switch
with unchanged runtime inputs and records leaves the existing runtime in place.

After a successful activation, unused old managed Artifacts are removed
regardless of official/local provenance, revision or version label. Recorded
files and ownership must verify; unknown files, symlinks or modified files are
reported and retained. Unlisted Finder `.DS_Store` metadata and legacy history
inside an old Artifact do not block cleanup; that embedded command history is
deleted with the obsolete Artifact. Cleanup never touches the stable user
history file. Repeating a deployment or recovering a committed activation also
reclaims eligible old versions. Taking the maintenance lock alone leaves them
in place. Clean respects the reviewed selection. Incomplete transactions
preserve every version needed for recovery. Interrupted activation recovery
uses the manifest and journal before cleanup. A failed switch automatically
rolls back to the previous application and runtime inside the same transaction.

Embedded legacy `config/shell/zsh/.zsh_history` is discarded with the old
Artifact; normal user history outside the Application is not modified, and no
history backup directory is created. Do not delete version directories by hand
when a version is reported as blocked.

Application Upgrade and `scripts/deploy-local.sh` preserve the existing shell
hook ownership records and leave startup files unchanged. When upgrading an older
managed deployment that recorded only the legacy Bash hook, run the ordinary
installation entry once from the new active version to refresh shell
integration:

```sh
renorm manage install
```

This replaces an unchanged legacy Bash hook with the guarded unified hook and
adds the Zsh hook where applicable. Use `--pilot` to leave external shell files
unchanged. No separate migration step is required.

Existing Private installations use three distinct reviewed operations sharing
the same package planning, dedicated-directory ownership and durable runtime
transaction:

- `renorm manage install --package NAME` installs only a target without a
  Private record. A target with an existing dedicated directory residual is
  allowed and its complete dedicated directory is replaced. A recorded healthy,
  broken or pending installation is never overwritten by Install.
- `renorm manage repair NAME...` repairs only recorded broken installations.
  It preserves the installation record intent, overwrites the target dedicated
  directory, and leaves previous evidence/config/runtime unchanged if
  preparation or commit fails. Pending installations are not changed
  automatically and healthy installations have no Repair action.
- `renorm manage uninstall --package NAME` deletes only the named Private
  package's complete dedicated installation directory, record and package
  entry. It never cascades to other packages and does not change Provider,
  Feature, component or Python settings. Symlinked or escaping dedicated paths
  are refused; external Shared software and user files outside the directory
  boundary are never touched.

All three operations require no active protected runtime, print the complete
plan before confirmation, and revalidate the plan under the maintenance lock
before commit. Uninstall warns from actual availability after removal: removing
a Private Core that makes the selected Provider unusable requires explicit
confirmation and warns that new workspaces may fail without automatic
cross-Provider fallback; an already unusable selected Provider is reported
factually rather than blamed on the removal. Install and Repair disclose any
additional prerequisite installations in the same structured plan used by the
CLI and Manager. `--yes` confirms from scripts and `--dry-run` shows the review
without changing files or records. Application Upgrade and Clean use the same
reviewed maintenance lock and activity gate; Clean removes only disposable
resource rules and explicitly selected unrecorded Private residual directories,
never recorded installations, as described under Cleanup.

## Lossless checkout migration

A registered checkout using the current data formats and dependency contract can
move to managed application storage without losing configuration, provider
selection or user data. This migration applies only to a compatible
current-format checkout deployment. Older v0.1.0 and v0.2.x data require
reinstallation. Save work and stop workspaces so persistent tasks can finish, then
run the release bootstrap from a trusted checkout or use the downloaded script:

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
you want that behavior. A compatible current-format checkout can be migrated to
managed storage at any time without losing configuration.

Shared software is never installed, updated or removed by RenormTerm. Install
compatible Shared tools and system libraries yourself through their own package
managers; installation plans show manual guidance when something is missing.

### Ubuntu

RenormTerm targets Ubuntu 26.04 on x86-64. Workspaces require a user systemd
manager and cgroup v2. The user manager must survive the last SSH logout for
disconnected jobs to keep running. Check these conditions with
`renorm manage doctor`. Install any required Shared system packages or libraries
with `apt` yourself. Unicode display data is bundled with the application.

```bash
./bin/renorm manage install --dry-run
./bin/renorm manage install
```

The installer integrates RenormTerm with existing `~/.bashrc` and `~/.zshrc`
files. If both exist, both shells are integrated. If the default shell has no
startup file yet, the installer creates the needed file. Bash login startup
files are handled using Bash's startup-file order, and Zsh uses `ZDOTDIR` when
set. Open a new shell, or load the integration in the current shell with:

```bash
source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash"
source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh"
```

Use the line for your shell. Reloading removes the old `y` function if it came
from RenormTerm. Use `./bin/renorm manage install --pilot` to skip all
external shell startup changes. RenormTerm shells still provide `rp` and `rb`.
The integration reloads idempotently and avoids duplicate loading. It keeps an
existing conflicting `renorm` alias or function, and an existing `rp` or `rb`
alias, function or external command, instead of overwriting it; it warns when a
shortcut was not installed.

### macOS

Use Apple Silicon with the Xcode Command Line Tools for native builds. The
thin launcher discovers system, PATH, Homebrew, uv and Conda/Miniforge
interpreters and validates their minimum Python version and critical runtime
capabilities (curses/_curses, ctypes, fcntl, archive/hash and safe extraction)
before loading the rest of the application. Source compatibility with the
minimum supported Python grammar is checked by development tests and release
builds, not on every launch. Auto chooses a compatible stable interpreter at
each launch with lightweight candidate metadata and lazy capability validation,
and avoids project virtual environments; it never writes the choice back. Set
`RENORM_PYTHON` to an absolute path for a validated one-run override, or choose
a persistent interpreter with:

```zsh
renorm manage python
renorm manage python --set auto
renorm manage python --set /absolute/path/to/python3
```

Changing the selection requires no active workspace, validates the target
first and keeps the previous configuration if validation or writing fails.
When an Explicit interpreter is unavailable, the configured value is preserved
and a compatible alternative may run only Manager, read-only queries and
maintenance commands with a clear warning; normal workspace launches remain
blocked until the path is repaired or the selection is changed. Workspace and
terminal child processes use the interpreter selected for that run. RenormTerm
never installs or removes Python, uv, Homebrew or Conda environments.

```zsh
./bin/renorm manage install --dry-run
./bin/renorm manage install
```

Auto provisioning can select a compatible Shared Zellij, including Homebrew
Zellij, or provision a pinned Private Zellij. Homebrew installations of tools
such as Zellij and tmux remain user-managed Shared packages; install them with
Homebrew and recheck. RenormTerm does not install or update them.

Installation uses your existing zsh configuration and `ZDOTDIR` when set. The
installer adds the Zsh hook to `.zshrc` and creates it when the default shell is
Zsh and the file is missing. Open a new shell to enable `renorm`, `rp` and
`rb`. To enable them immediately, run this line in the current zsh session:

```zsh
[[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh" ]] && source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh"
```

### Local deployment workflow

`scripts/deploy-local.sh` builds the current checkout, including modified
tracked files, verifies the local artifact, and deploys it through the active
Application's formal upgrade entry or, for a first installation/checkout
migration, the checkout installer. It keeps the temporary build outside the
checkout and removes it afterwards.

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
- a registered compatible checkout: lossless migration to managed storage;
- another managed application or the same managed artifact: a normal
  Application Upgrade through the current active installation; the same
  artifact is reported as already active without replacement.

Only tracked, allowlisted files are included. `git add` a new file and list it
in `scripts/release-files.txt` before building. Editing source does not affect
the running managed application; only an explicit deploy does. A pure
application change reuses the private runtime, while changed Private release
pins, archive checksums, Mason lock inputs or plugin locks are reconciled in
the same deployment transaction. For an existing managed deployment the
wrapper invokes the active Application's `renorm manage upgrade --archive`
entry and forwards `--dry-run`, `--yes`, `--non-interactive`, `--interactive`
and `--archives`; `--non-interactive` maps to `--yes`, and `--pilot` is accepted as
a no-op because managed upgrades preserve the existing configuration,
dependencies and shell integration. Provisioning overrides such as `--preset`, `--dep`,
`--feature`, `--language` and `--component` are accepted only for first
installation and checkout migration. `--archive`, `--version` and `--upgrade`
are selected by the wrapper and cannot be passed through.

Each successful deployment removes the replaced unused managed version when it
can be verified. The checkout is never overwritten; deploy from the desired
checkout revision again or use `renorm manage upgrade --archive` to switch to a
verified local artifact. Incomplete deployments retain all versions needed by
automatic transaction rollback and recovery.

## Install strategies

`--preset minimal|recommended|full` chooses the scope of first installation or
checkout migration. It controls only that invocation; it is not stored and
never changes ongoing Feature or component configuration. Every applicable Core
is included in the scope, and `--dep NAME=shared|private` can supply an
explicit Provider for a specific dependency. Leftover Providers are initialized
only for first installation or newly added Catalog entries: a compatible
Shared installation is preferred, otherwise a supported Private backend is
chosen, otherwise Shared is recorded explicitly as unavailable. Initialization
never installs Shared software.

| Preset | Provisioning scope |
| --- | --- |
| Minimal | Core workspace and installation/build prerequisites. |
| Recommended | Adds PDF and image preview packages, the Lazygit panel and persistent terminals. |
| Full | Includes all Catalog Feature and language packages. |

An explicit Shared installation that is missing or incompatible within the
selected scope rejects the whole first installation; choose a Private-capable
tool or prepare Shared software externally. A Private target is prepared in the
same reviewed transaction; dependencies outside the selected scope are
initialized in configuration only and never installed. Interactive and
unattended first installations show the complete plan, including structured
Additional Installations, before confirmation. Use `--yes` for scripts or an
explicit preset/`--dep` selection. Established installations use explicit
`--dep NAME=shared|private` configuration changes, package operations, Upgrade
or Clean; there is no bulk provisioning mode or Provider inheritance command.

Each package has exactly one configured provider. Shared means a compatible
user-owned installation; RenormTerm verifies and executes it but never installs,
updates, relocates or removes it. Private means a pinned RenormTerm release or an
owned Mason package recorded in `private-installations.json` and contained in
its dedicated installation directory. Changing a Provider in Manager saves only
the complete configuration even when the selected target is unavailable;
Review shows a red warning for an unavailable Core target or a yellow warning
for an unavailable Optional target and still permits explicit confirmation.
Configured providers are retained by later installs, repairs, deployments and
application upgrades. Automatic cross-provider fallback does not exist.

## Validation, Recheck and feature availability

Workspace startup acquires the shared maintenance lock, reads complete
configuration, Private installation records and Shared observations, and
either joins the single active global execution plan or generates one when no
protected runtime is active. The plan records validated absolute targets,
installation identities, command/alias entries and Feature/component
availability. Active workspaces use these fixed targets. External changes
cannot trigger automatic provider switching. Settings can update automatic
language preferences against the existing verified targets. After all protected runtimes exit, the leftover plan is
disposable and the next idle startup rebuilds it.

Compatibility probes are cached by installation identity, environment and probe
revision, so restarting does not repeat expensive checks. `renorm manage doctor`
diagnoses the deployment, configured Providers, Python runtime and preserved
transaction evidence; `renorm manage doctor --full` performs isolated
functional checks and `--recheck` bypasses reusable probe results. Transient
probe failures are not cached as stable incompatibilities. Manager fills missing
checks for required tools on open and reload. **Maintenance → Validate All**
rechecks all discovered copies in Packages, including unused tools. Standalone Manager
and read-only queries derive their results from the shared resolver and
maintenance services without creating or changing an execution plan; opening
Manager requires no Core, optional tool or workspace dependency. Unavailable
configured Providers mark Features and components unavailable with concrete
reasons instead of changing Provider or Feature configuration.

## Dependency choices

### Presets

| Preset | Packages provisioned at installation |
| --- | --- |
| Minimal | Core workspace and build prerequisites. Default for a fresh install. |
| Recommended | Adds PDF and image preview packages, the Lazygit panel and persistent terminals. |
| Full | Provisions all catalog feature and language packages. The host and available providers determine which tools can be installed or reused. |

Configurations are complete version 3 JSON; presets are invocation-only
first-install scope arguments and are never persisted. Legacy `custom`,
version 2, preset, overrides or inheritance data is rejected read-only and is
not converted. Installed packages are preserved and missing optional packages
are not restored automatically.

Pass `--preset minimal`, `--preset recommended` or `--preset full` to first
installation or checkout migration to choose its provisioning scope. Omitted
preset on an established installation preserves installed packages without
provisioning missing optional packages. Feature and component defaults are
explicit booleans (On by default in a new configuration) and are independent
of provisioning.

```bash
./bin/renorm manage install --feature typst_preview=off --component python:lsp=on --dry-run
```

Use `--language NAME=on|off` to toggle all roles for a language. These switches
save complete configuration only; they do not install packages. A
configuration Review and Apply succeeds even when optional dependencies are
unavailable; it changes no package installation, execution plan or Provider.
Enabling a feature only makes it available when its configured Providers are
actually usable; missing optional dependencies leave the configured On item
unavailable until installed. Install one Private package explicitly without
changing Feature, Provider or Python configuration through Manager Package
Details or:

```bash
./bin/renorm manage install --package termpdf --dry-run
./bin/renorm manage install --package termpdf --yes
./bin/renorm manage repair termpdf --yes
./bin/renorm manage uninstall --package termpdf --yes
```

These commands do not change Provider, Feature, component or Python settings.
Use Repair only for a recorded broken installation and Uninstall only to remove
one Private installation completely.

Shared software remains the user's responsibility. The user configuration lives
at `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/config.json`.

### Provider selection

| Provider | How the installer handles dependencies |
| --- | --- |
| Private | Uses a pinned RenormTerm release or owned Mason package. |
| Shared | Reuses a compatible external tool. RenormTerm never installs, updates, relocates or removes Shared software. |

Use `--dep NAME=shared|private` to change an individual tool. Unsupported or
unknown providers are rejected during configuration validation. Every tool has
one explicit Provider in complete version 3 configuration; there is no static
default, overrides map or inherited value to fall back to. Changing a Provider
saves configuration only and never installs, repairs or removes software.
Startup and later operations never change a configured Provider or fall back to
the other one. A configured Private installation is managed independently of
the Provider and can be installed, repaired or removed explicitly. For a first
unattended installation, pass an explicit preset, `--dep` choices or `--yes`.
For an established installation, change one or more explicit per-tool Providers
or use Manager Packages.

For C/C++ support, a Shared clangd is validated against C and C++ compilation
databases through its own compilation check, without a fixed version floor.
This includes Xcode or Homebrew LLVM on macOS and versioned system executables
on Ubuntu. An explicit Private choice keeps clangd on the Mason backend.

Previously managed Shared release paths and system packages are external facts:
RenormTerm never installs, updates, relocates or removes them. It only observes
candidates through normal Shared discovery and validates the configured
Provider; legacy Private ownership metadata is rejected read-only rather than
migrated.

The [compatibility manifest](../deps/compatibility.json) lists required
interfaces and minimum versions. Tree-sitter CLI compatibility checks the
`generate --abi` interface rather than a fixed version floor. The [release
manifest](../deps/tools.json) records recommended downloads and SHA-256
digests. Pass `--archives DIR`
to reuse matching private release archives with the same checksum verification.
`--local` checks a pre-provisioned runtime without fetching missing dependencies.

### Disk usage

Installed size depends on the selected components, providers and tools already
available on the host. Compatible Shared tools can avoid a second Private copy.
Features can share dependencies, including TermPDF, and several language tools
share Node.js and npm. Core Neovim plugins, parsers, configured Private installations
and the bundled Zellij popup live in the private runtime. Manager Overview
reports storage measured for language tools, optional tools, plugins, core
runtime, caches and shared releases when present. Install plans report reused
tools, new Private packages and missing Shared tools; release and Mason additions
have no size estimate in the install plan.

Pandoc powers document conversion for DOCX, PPTX, ODT, EPUB, XLSX and
Pandoc-readable text formats. The installer uses the pinned 3.14 release when the
plan needs a release. An existing installation can be reused if it is at least
3.8.3 and exposes the required conversion interfaces. A fresh copy of the
pinned Pandoc binary uses about 162 MiB on Ubuntu and 188 MiB on macOS.

Live Typst preview uses Tinymist and TermPDF. The standalone Typst CLI is
required for static Typst preview, persistent compilation and Extended Document
Preview, which uses it to compile converted PDF documents.

Neovim 0.13.0 or newer is the supported editor baseline. Private installations
use the pinned 0.13.0 release; Shared Neovim must satisfy the same minimum and
behavioral checks. Neovim plugins, parsers and the bundled Zellij popup stay
private. On first installation, ordinary Private language tools use the
version available in the Mason registry. Manager records the actual version
and receipt. Repair reuses that version. A normal start or application
upgrade leaves a healthy tool alone. Tinymist has a fixed project version
because preview and navigation depend on it. Shared tools are checked and
used in place. Update those with their original installer.

## Ownership boundaries

RenormTerm owns only the paths it records. The managed application lives under
`renormterm-app`, the private runtime under `renormterm/runtime`, and user
configuration, state and cache under their XDG directories. Application links
are owned only while they still point at the recorded target.

Shared dependencies keep the ownership of their provider. RenormTerm never
installs, updates, relocates or removes Shared software, including system tools,
APT/Homebrew packages, user installations and legacy RenormTerm-owned Shared
releases. User-owned tools and tools with unknown ownership are retained.
Project files, repositories, Python environments and user configuration are never
modified by application upgrades or local deployments.

A local deployment builds in a temporary directory and only writes managed
application storage through the normal deploy transaction. The Git checkout and
uncommitted edits remain under the developer's control.

## Local settings

Open RenormTerm Settings with `renorm settings`, **Space ,** or **Ctrl-r ,**.
Appearance, Editor, Preview and Workspace are also available outside a
workspace. Ctrl-r is the default prefix. Change it under Workspace. Stored preferences live in
`${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/settings.json`. See the
[user guide](user-guide.md#settings) for the settings and keys.

### Editor configuration layers

Open **Settings → Editor → Personal configuration** or **Manager → Overview**
and press Enter. Open the editor, plugin or language file, browse the directory
or use **Plugin manager** to open `:Lazy`. The latter loads your plugin code.
The default entry is `~/.config/renormterm/editor/init.lua`. With XDG it is
`${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/editor/init.lua`.

The first editor launch or explicit configuration open creates a commented
starter only when the entire `editor/` directory is absent. To disable the
starter, empty `init.lua` and use `return {}` in `plugins.lua` and `tools.lua`. Existing directories, Git checkouts and
symlinks are never seeded. Reopening a workspace uses your saved file, even
after an application upgrade. Both uninstall modes leave the personal
directory alone. The neighboring `renormterm/nvim` link belongs to the
application. Keep your changes in `editor/`.

Both Private and Shared Neovim load the same personal Lua after core setup.
Only use code you trust. It runs with your account's permissions. Use a
directory you own with private permissions (700) and a regular file you own
(600). Check linked targets before loading them. RenormTerm does not import
or migrate `~/.config/nvim/init.lua`, its filetype scripts, or the deprecated
`renormterm/local.lua`. Copy the parts you want into your personal directory.

For example, add the following to `editor/init.lua` to display relative line
numbers and load a module you created in `editor/lua/options.lua`.

```lua
vim.opt.relativenumber = true
require("options")
```

For Python-specific settings, create `editor/after/ftplugin/python.lua`.

```lua
vim.opt_local.shiftwidth = 4
vim.opt_local.expandtab = true
```

Keep RenormTerm's Space menu, file tabs, workspace lifecycle and plugin
manager initialization intact. A complete external distribution can configure
the same plugins or intercept workspace actions. Move over one plugin at a time.

#### Plugins and language tools

Save these files together in your personal Git repository. Downloads stay in
`$XDG_DATA_HOME/renormterm/editor/{lazy,mason}` (normally under `~/.local/share`).
First launch prepares the complete starter before publishing your personal
directory. If copying fails, reopen the workspace to retry. An interrupted
process can leave a hidden temporary directory next to the destination.
Existing personal directories, even empty ones, are never filled in.
Opening a workspace does not download missing packages. If you only have `init.lua` from an earlier development
build, copy the files you want from [the starter](../config/nvim/starter/)
into your own directory, reopen and use the restore commands.

| Personal file | What to do |
| --- | --- |
| `init.lua` | Change options and mappings. This entry runs after workspace setup. |
| `plugins.lua` | Return Lazy specs. Set `enabled = false` on a plugin to disable it. Add a spec, reopen, then use `:Lazy install`. Use `:Lazy update` to change versions. Review `:Lazy clean` before removing unused downloads. |
| `lazy-lock.json` | Commit the plugin versions written by Lazy. On a new machine use `:EditorRestorePlugins` to review and restore only declared, locked plugins. New entries without a lock need `:Lazy install`. |
| `tools.lua` | Declare Mason package names and optional versions. `:EditorRestoreTools` lists missing or mismatched packages and unmet prerequisites before installation. `:Mason` can install or remove packages directly. It never saves declarations or enables a language server for you. |

The starter includes automatic pairs, Git signs, completion, formatting and
linting. Its lock records the versions tested together for the first launch.
After that, Lazy manages your plugins. RenormTerm upgrades leave your files
and plugin versions alone. Commit your lock before updating so you can restore
a working set with your previous lock and `:EditorRestorePlugins`.

If you updated an older starter to [blink.cmp 2.x](https://github.com/Saghen/blink.cmp/blob/main/UPGRADE.md)
and the completion menu fails, add `dependencies = { "saghen/blink.lib" },` to
the `saghen/blink.cmp` entry in `plugins.lua` (merge with existing dependencies).
Reopen, run `:Lazy install` and reopen again. The starter uses Lua for matching
and needs no Rust build.

#### Moving your editor to another machine

1. Commit `init.lua`, `plugins.lua`, `lazy-lock.json`, `tools.lua` and any personal
   Lua modules you use. Check the changes for credentials and machine-specific
   paths. Leave downloads, caches, history and local Settings on their own machine.
2. Install RenormTerm and put the repository in `~/.config/renormterm/editor`
   (or the equivalent XDG location). Back up any existing configuration before
   replacing it. For a repository you own and trust, use `chmod 700` on the actual
   repository directory if Git made it group-writable. Check linked files separately.
3. In **Manager → Maintenance → Restore personal extensions**, choose plugins.
   Repeat for personal language tools. The review loads trusted declarations
   for the chosen category and skips your entry script and project `.lazy.lua`.
   Plugin code can run. Confirm the list, wait for results and use `:qa` to
   return to Manager. See `:messages` for item names and reasons before quitting.
4. Fix missing prerequisites or download failures and review again. Already
   restored versions are skipped. Use `:Lazy install` for new plugins without
   locked commits. Manager-supplied tools are handled in **Packages**.
5. Reopen your workspace. In a source file run `:checkhealth vim.lsp` to
   check language services. Restoring your repository leaves local Settings intact.

**Packages → Language Tools** lists the built-in options. Choose Private or
Shared here. You can customize or replace any ordinary language server in
`editor/tools.lua`. Keep Tinymist out of this file. RenormTerm manages it for
Typst preview and navigation.

With `managed = true`, a starter entry uses the verified Manager command and
follows **Settings → Languages** for automatic startup. You can edit its
`config` or `args` and keep this behavior. When replacing a server, remove
its old declaration or turn off the corresponding built-in service to avoid
running two clients. Personal servers manage their own startup. In Python,
Ruff can start separately from Pyright. Inspect clients with
`:checkhealth vim.lsp` in the file you are editing.

To use personal Mason instead, replace the entry in your existing list.

```lua
return {
  pyright = {
    bin = "pyright-langserver",
    requires = { "node", "npm" }, lsp = "pyright",
    config = { settings = { python = { analysis = { typeCheckingMode = "basic" } } } },
  },
}
```

Here `pyright` is the Mason package, `bin` the installed executable and `lsp`
the Neovim server name. Without `lsp` no language server starts. Use `args`
to override the server's arguments. Declare prerequisites in `requires`.
Install them separately if missing. Local Mason executables must match
their receipt and any requested version. With no version, restore installs
the current registry version if missing and accepts an existing valid copy.
Use `:Mason` to update personal packages. To require a particular version,
add a field such as `version = "1.1.414"`. Personal packages stay out of the
global shell path. Manager cannot update them or control custom plugins.
Tinymist stays with the workspace for Typst editing, preview and navigation.
A replacement formatter can define `:EditorFormat` for the workspace menu.

Trusted project `.lazy.lua` specs and local Lua imports are checked with the
personal list. A core plugin conflict stops that list before loading.
Remove the conflicting entry or dependency and restart. Package-embedded
specs are disabled. Only run trusted plugins and Lua, which can execute
arbitrary code.

An explicitly disabled declaration (`enabled = false` or `cond = false`)
does not load its imports or dependencies. Enabled references to core plugins
can block the whole personal plugin group. Follow the reported file and
dependency chain, then remove or disable that declaration. Dynamic conditions
and overrides merged from several sources are checked conservatively.

If the file contains a syntax or runtime error, startup reports its path.
Earlier Lua changes can still be active. From a terminal outside the workspace
run `renorm settings` and open the file in a clean editor, then restart the
workspace. If Neovim is unavailable, choose **Show path and editing tips**
and use another editor. Installation, application upgrades and the standalone
folder chooser skip personal Lua. Resetting Settings leaves this directory untouched.

### Public external tool configuration

Tools with native public configuration keep their own discovery rules and
project precedence. RenormTerm preserves the real HOME and XDG configuration
root for tool processes. It no longer imports global LSP settings files or
a global markdownlint configuration. Configure the server in `tools.lua`.
The starter runs markdownlint from the project root with `--no-globs` to
limit diagnostics and fixes to the current file.

| Tool | Public path | Reading |
|---|---|---|
| Ruff | `${XDG_CONFIG_HOME}/ruff/{.ruff.toml,ruff.toml,pyproject.toml}` | Native fallback when no project configuration is found. |
| StyLua | `${XDG_CONFIG_HOME}/stylua/stylua.toml` and native variants | Native fallback through the existing parent-directory search. |
| tex-fmt | macOS `~/Library/Application Support/tex-fmt/tex-fmt.toml`; Linux `~/.config/tex-fmt/tex-fmt.toml` | Native; existing command-line indentation still overrides the file. |
| Marksman | macOS `~/Library/Application Support/marksman/config.toml`; Linux `~/.config/marksman/config.toml` | Native. |
| chktex | `~/.chktexrc` or `$XDG_CONFIG_HOME/chktexrc` | Native. |
| shfmt | `~/.editorconfig` and project `.editorconfig` | Native EditorConfig. |
| clangd | `$XDG_CONFIG_HOME/clangd/config.yaml`, `~/.clang-format` | Native after RenormTerm enables `--enable-config`; `.clang-format` was already native. |

Temporary file tabs are enabled by default. Run `:IdeFileTabs persistent` to
open files permanently; `:IdeFileTabs preview` restores the default and
`:IdeFileTabs` toggles. Switching to Persistent promotes an existing temporary
tab instead of closing it.

File-type icons come from the bundled, locked internal Neovim plugin
`nvim-web-devicons`; they are not a Manage dependency. Glyphs are drawn by your
terminal client's font. Without a Nerd Font, text-only indicators remain fully
functional, including when RenormTerm runs over SSH.

If you set `XDG_CONFIG_HOME`, use its `renormterm` directory for RenormTerm
preferences. Theme is a global persisted preference; choose Dark or Light in
Settings. Theme changes take effect when the workspace is reopened; detaching
and reattaching keeps the current theme. Settings always displays the persisted
preference, including outside a workspace.

On first start, older standalone preference files (`menu-theme`, `tab-icons`,
`file-tabs` and the old preview settings under the state directory) are
migrated into `settings.json`. Original files are renamed with a `.migrated`
suffix only after the new store has been written and verified. An old `edit`
preview choice is treated as the automatic preview default. This existing
Settings migration is unrelated to the deprecated `local.lua`.

## Cleanup

Review items and their sizes with `renorm manage clean --dry-run`. Clean
requires no active protected runtime and never changes configuration, Private
installation records, Provider or Feature preferences, Python selection or the
execution plan. Clean Up separates two groups:

- **Disposable resources** start selected: rebuildable caches (`nvim`, `npm`,
  `zellij-home`, `zellij-runtime`), ended preview session caches, incomplete
  runtime-swap staging, obsolete locked-out plugin directories, rotated Neovim
  logs and verified inactive managed application artifacts. Unverifiable
  ownership, modified application files and active runtimes remain blocked.
- **Residual Private** items are RenormTerm Private dedicated directories under
  `runtime/tools/<name>` or `runtime/mason/packages/<name>` with no Private
  installation record. They are never selected automatically. Selecting one
  removes everything inside that dedicated directory boundary plus its owned
  Mason bin links and staging directory. Recorded installations are never
  listed or removed by Clean, including healthy, missing, corrupt, pending and
  unsafe-path records; use Repair or Uninstall for those. Symlinked or unsafe
  residual paths are blocked, and external Shared software and user files
  outside dedicated directories are preserved.

Dry-run and execution use the same reviewed selection. `renorm manage clean
--select PATH` removes only the reviewed item or residual directory. Interrupted
Clean staging or deletion is recovered from the Clean journal on the next run;
permission failures retain the journal and quarantine for retry, and invalid
journals or unrecognized transaction isolation directories are preserved.

## Uninstall and data retention

Save work, stop projects and review the plan first:

```sh
renorm manage uninstall --dry-run
renorm manage uninstall
renorm manage uninstall --keep-config
```

Both forms support `--dry-run` and `--yes`, and actual removal asks for
confirmation unless `--yes` is supplied. Run uninstall from an external
terminal.

Default uninstall removes the RenormTerm-managed Application, Private Runtime,
Cache, State, Configuration, Recovery records, Dependency Metadata, deployment
links and installer-owned shell hooks. RenormTerm-managed configuration means
recognized files such as `config.json`, `settings.json`, `local.lua`, legacy
preference files (`menu-theme`, `tab-icons`, `file-tabs`) and generated lock
files. It never follows symlinks for files. Unknown files in the configuration
directory and unrecognized directories are retained even on default uninstall.

`--keep-config` preserves genuine user configuration and custom content,
including `config.json`, `settings.json`, `local.lua` and unknown user files,
while still removing generated files such as deployment links and
`settings.lock`, managed runtime data, state, recovery records and
installer-owned shell hooks.

Both forms preserve the personal `editor/` directory or its link and remove
downloaded plugins and tools in RenormTerm's private data directory. Keep
your personal repository and projects outside RenormTerm data, state and
cache directories. If `editor` points into a directory selected for removal,
preview and execution stop. Move the repository to a safe location, update
the link, and preview again. Clean checks the same boundary for its cleanup
candidates.

Verified managed application versions are removed only while their contents
match the recorded artifact. Empty `renormterm-app` and
`renormterm-app/versions` directories are pruned after removal. Unknown files,
changed versions and unowned directories are retained. Manual or unverified
Mason packages and unrecorded residue under Private dedicated directories are
removed with those directories by overall uninstall; external Shared software
and user files outside them remain untouched. If the deployment link is
already gone after an interrupted uninstall, run `manage clean` from a trusted
checkout or another RenormTerm
copy with the same HOME and XDG paths, or invoke the still-present managed
`bin/renorm manage uninstall` to retry the final removal.

Uninstall dry-run reports each recorded shell hook accurately: unchanged
installer-owned hooks are shown as removed, while hooks that were modified,
duplicated, missing or otherwise unsafe to touch are shown as kept with the
reason.

Uninstall leaves Shared software and external project directories alone.
Use the system package manager to remove Shared software.
Uninstall removes unchanged installer-written hooks recorded in
the deployment manifest, including legacy Bash hook records, even with
`--keep-config`. User-modified hooks, manually added hooks and user-authored
startup-file content are preserved. A startup file created by the installer is
deleted only when removing the hook leaves no user content. Review older
startup files for manually added integration.

## Interrupted operations and recovery

An application upgrade records durable transaction evidence before changing the
runtime, configuration, Private records, deployment links or manifest. If an
upgrade is interrupted, rerun the same command with the same artifact. The
maintenance lock recovers a provable interrupted transaction by restoring the
previous application, runtime, configuration, records and links, or preserves
ambiguous journal/backup evidence and refuses further writes. A verified staged
target version that is not active may remain for retry or later cleanup. Do not
delete links or application directories by hand; old versions required by an
unfinished transaction are retained until recovery finishes.

An interrupted uninstall keeps a Clean journal. Rerun uninstall or
`renorm manage clean` from a trusted copy with the same HOME and XDG paths.
Cleanup retries removal only when ownership and unchanged contents still prove
it safe; ambiguous evidence is reported and retained.

If a release archive fails SHA-256 or payload verification, download it again
and keep the matching `.sha256` sidecar. Do not bypass verification. A checkout
migration that reports an incompatible runtime or changed dependency contract
needs that runtime repaired from the original checkout before retrying. For
symptom-specific help, see [Troubleshooting](troubleshooting.md).
