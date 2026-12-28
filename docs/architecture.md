# Architecture

[Back to README](../README.md)

## Clipboard

Local sessions use the host's native clipboard provider when one is
available. Sessions started over SSH use Neovim's OSC 52 provider, so `"+y`
writes to the clipboard of the terminal client that is actually displaying
the workspace, not to the Ubuntu host. On a local host without a native
provider, Neovim may auto-select OSC 52; RenormTerm then uses the same
write-only behavior.

Local native clipboard providers keep normal reading and writing, so
`"+p` works locally when a native provider is active. OSC 52 writing is
always available. OSC 52 reading is always disabled:
`"+p`, `"+P`, `"*p`, `"*P`, their counted and `gp`/`gP` forms,
`:put +`, `:put *`, and other system-register reads do not send a read
request and do not paste. The provider returns an
empty register, and explicit system-paste keys are blocked so they cannot
fall back to an internal register or delete a Visual selection. Use the
terminal client's paste action instead: Cmd+V on macOS, Ctrl+Shift+V on
Linux, or the native Paste command on mobile clients. Each active attempt
shows a short notice; ordinary `p`, `P`, and internal registers are unchanged.

Terminal selection copy remains the universal way to copy text outside
Neovim, including Terminal History, Markdown Preview, the Manager, and search
prompts. In Neovim Visual mode, `<D-c>` and `<C-S-c>` map to `"+y`; macOS
Ghostty has been verified locally and over SSH, while other clients depend on
whether they forward the modified key. No client-side operating system
detection is used. A client that cannot encode Super or Ctrl+Shift may send a
plain `c` or `Ctrl+C` instead; in that case the Visual mapping cannot
intercept it, and RenormTerm does not guess with mode-wide empty mappings.
Normal, Insert, Select, and terminal input modes are intentionally unmapped;
verify in a real terminal that forwarded Cmd+C or Ctrl+Shift+C does not insert
text or edit the buffer there.

Zellij broadcasts clipboard writes to every attached client. Workspaces
created by older RenormTerm versions that enabled Zellij clipboard reads keep
that server option until they are restarted; RenormTerm does not terminate
them automatically. Restart them through the normal Close/Reopen lifecycle
after running tasks finish. New and restarted workspaces never enable it.

## Manager and dependency management

The Manager UI is a view over the same maintenance code used by the CLI.
`renorm_config` owns the user configuration and catalog, `renorm_deps` owns
provider selection and installed records, and `renorm_maintenance` combines them
into a plan before any change. The Manager does not keep a separate model of
what is installed.

| Layer | Responsibility |
| --- | --- |
| Configuration | `config.json` under the XDG config directory is complete version 3 JSON: every Feature and component is an explicit boolean, `dependencies.providers` maps every applicable Catalog dependency to an explicit `private` or `shared` Provider, and Python selection is `auto` or `explicit`. Preset is only an invocation argument for first-install range and is never persisted. Missing/unknown fields, missing Providers, unsupported backends, invalid values and malformed JSON are rejected read-only and atomically written only when valid. Historical version 2 is rejected without modification. |
| Catalog | `deps/catalog.json` declares runtime-core, install/build prerequisites, feature and language tools, Mason packages and presets. Initial provisioning uses a preset's prerequisites; ordinary installs use core plus recorded selections, while startup validation uses only runtime requirements. Presets do not control ongoing feature activation. |
| Provider | Resolves only the explicit `private` or `shared` value in `dependencies.providers`. There is no static default, inheritance or cross-provider fallback. Only the first-install/upgrade initializer fills missing entries: explicit choices are preserved; remaining entries use Auto (compatible Shared preferred, otherwise supported Private, otherwise explicit Shared reported unavailable) without installing software. Feature, Provider, Python and installation edits are independent; changing a Provider only saves configuration, even when the target is unavailable. |
| Inventory | Joins catalog requirements, an operation-scoped observation of both providers and Private installation records into the package list shown by the Manager. Requirements determine usage and the configured Provider; compatibility evidence is recomputed from the configured target without rewriting what was observed on disk. |

The Manager is a standalone terminal maintenance tool with the single entry
`renorm manage`. It has no workspace pane, shortcut, session, current-workspace
query or single-instance lock. `renorm_manager_ui` only presents services and
collects input; `renorm_manager` derives Overview and Provider-review warnings
from resolver facts, stages reviewed plans against configuration snapshots and
submits them through the common maintenance lock. A missing Core or optional
dependency only marks corresponding status unavailable. Manager/read-only
queries and Manager execution subprocesses are not protected runtime activity.
The Manager display worker fills missing validation evidence for required
provider targets. Manual Validate All forces fresh checks for every installation
in the package inventory. Neither path writes execution bindings or configuration.

These records answer different questions and are deliberately separate:

- **Private installation records** (`private-installations.json` under the
  XDG state directory, `DEPENDENCY_SCHEMA_VERSION` 5) are the single
  authority for Private installation intent, backend, dedicated installation
  location, version, release pins, Mason receipt and health-only content
  digests. Ownership is the exclusive dedicated installation directory
  boundary, not per-file proofs: everything inside belongs to that package,
  and nothing outside does. Record existence is the user's intent to keep one
  installation; Provider, Feature, plan usage and runtime health are not
  stored. Health is recomputed from the record, content digests and current
  specification as not installed, healthy, broken (missing, incomplete,
  corrupt, pin/receipt invalid or unsafe path), pending when temporarily
  uninspectable, or residual when a dedicated directory exists without a
  record. Digests only judge health; they never gate overwriting or deleting
  the dedicated directory. Install/Repair may overwrite missing-record,
  residual or mismatched dedicated directories; single Uninstall deletes the
  complete dedicated directory (including extra files and unrecorded residue)
  plus its record and entry. Overall uninstall deletes all Private software
  directories (including unrecorded Mason packages and residue) without
  consulting records or health, while external Shared software, projects,
  user configuration and files outside dedicated directories remain outside
  the boundary. Path-boundary and symlink safety checks are preserved.
- **Global execution plan** (`execution-plan.json` under the XDG state
  directory, `DEPENDENCY_SCHEMA_VERSION` 6) is the single disposable runtime
  artifact for all active workspaces. The first protected runtime generates it
  under the maintenance lock from current configuration, Private records and
  Shared observations; later workspaces join the same plan without
  re-resolving. It records selected installation identities, validated
  absolute targets, command and alias entries, tool availability and
  Feature/component availability plus configured flags. Runtime consumers
  (editor/Lua, language services, terminals, Preview, background entries and
  command wrappers) read only this plan and never re-read configuration or
  re-probe Providers. External target disappearance fails the fixed command
  without switching or rewriting the plan. After all protected runtimes exit
  the leftover plan is overwritable runtime residue and the next idle startup
  rebuilds it. Active runtimes with missing, corrupt or unverifiable plans
  refuse new startup without overwriting them. The old
  `runtime/dependencies.json` selection, installer-generated
  `runtime/commands` bindings and config-level validation status files are
  removed; old runtime selection metadata is rejected read-only.
- **Shared and system ownership records** (`dependencies.json` under the XDG
  state directory) retain file bundles, system package and transaction
  evidence for objects outside the Private record model. Legacy Private
  ownership sections in that file are rejected read-only.
- **Deployment manifest** (`deployment.json` under the XDG state directory)
  records the installed RenormTerm root, revision, linked entry points and
  shell hook ownership. It records deployment facts only; the Python selection
  lives in configuration and is resolved by the launcher at each launch. A link
  is owned only while it still points at the recorded target. Shell hook
  records cover Bash and Zsh startup files and remain compatible with legacy
  Bash-only hook records.
- **Managed application store** (`renormterm-app/versions/<artifact-id>`
  under the XDG data directory) holds immutable verified application trees.
  The deployment manifest selects the active version. A managed Application
  Upgrade is planned by the active application from the target artifact's
  Catalog, pins and Config, then executed through the same durable
  `install-transaction.json` transaction as first installation and package
  maintenance. Every recorded Private installation is maintained regardless of
  configured Provider, Feature state or current plan references: healthy
  records whose pin, content and compatibility still match the target
  specification are reused; missing, broken, pin-mismatched or incompatible
  records are refreshed under the target specification and commit new records
  only after staged verification. Existing Features, language components,
  Python selection and retained Providers are preserved; Providers for removed
  Catalog entries are dropped and missing Providers for added Catalog entries
  are initialized (Auto), without installing Shared software.
  Applicable Core must be usable after Upgrade: missing or incompatible
  configured Shared Core blocks the upgrade, while missing or broken Private
  Core is listed and prepared as an additional installation. New Optional
  dependencies are initialized only and never installed automatically.
  Removed Catalog dependencies that own a Private dedicated directory are
  listed and removed in the same transaction as their complete directory
  (including residual or extra content), Private record and obsolete Provider
  configuration; unsafe paths block removal, and external Shared software and
  files outside dedicated directories are never modified. No retired or orphan
  installation state is kept. Healthy unchanged pins skip reinstallation, and
  an application-only change that needs no runtime preparation reuses the
  current private runtime without replacing it. `scripts/deploy-local.sh`
  writes a local build only through an explicit deployment. Every successful
  switch settles obsolete versions through the same maintenance lock and
  quarantine as recovery. Verified repeat deployments and recovery of a
  committed activation also reclaim eligible old versions. Acquiring the
  maintenance lock alone leaves versions in place so Clean can recheck and
  apply exactly the reviewed selection. Ordinary `renorm` startup skips this
  scan. Incomplete transactions retain the versions needed for recovery.
  Recorded files must still verify. The only tolerated unlisted regular
  user-owned files are Finder `.DS_Store` metadata and legacy Zsh history at
  the exact path `config/shell/zsh/.zsh_history`; both are discarded with the
  obsolete Artifact. User history in the stable `HISTFILE` location is never
  touched by Application cleanup. Unknown files, symlinks, modified files and
  unverified ownership are reported and retained. Package maintenance and
  Application Upgrade use the shared reviewed Install/Repair/Uninstall
  transaction; application runtime reconciliation belongs to the application
  lifecycle.

### Review, apply, transactions and recovery

Manager and CLI configuration edits require idle protected runtimes. Their
reviewed save operation takes the maintenance lock, rechecks the file snapshot
and Python candidate validation, then atomically saves the v3 configuration.
Settings accepts only automatic language roles as described below. All three
use the same configuration writer and preserve packages and the execution
plan. Repeating the same values is a no-op. A changed snapshot or review
digest requires new review. Package operations keep the same lock/recheck
boundary and their reviewed plan digest. Files outside dedicated Private
directories, external Shared installations, user projects and user
configuration follow their own ownership boundaries.

First installation is a single reviewed plan built from explicit v3 settings,
the Catalog, Private records and Shared observations. The invocation-only
preset chooses this installation's scope and always includes every applicable
Core; all Features and language components default On independently. Missing
Providers are initialized explicitly for the whole Catalog, while tools outside
the chosen preset range are initialized only and never installed. A missing or
incompatible in-scope Shared dependency rejects the whole order; Auto selects
Private only when the configured Private backend is supported and never
provisions Shared software. The plan lists selected scope, verified Shared or
healthy Private reuse, and newly installed Private releases or Mason packages.
Anything installed beyond the explicitly selected range is derived from the
same complete plan and shown under Additional Installations with its source,
installation type, reason and dependency chain; healthy reuse is never counted
as additional. Confirmation covers the complete plan.

First-install preparation owns a staging directory under the data directory and
the journal `install-transaction.json` in the state directory. Private packages
are prepared and staged there; their records are captured only after the staged
content satisfies the current specification, and the complete configuration
is saved in the same transaction. The journal records owned staging/backup
paths and content evidence before runtime, configuration, Private records,
shell hooks, deployment links and manifest are applied under the maintenance
lock. A committed journal is the commit point; temporary evidence is removed
only after that point. Failure rolls back the original state. The common
maintenance lock recovers a provable interrupted transaction before the next
modification, while ambiguous journal, target or backup evidence is preserved
and reported; workspace startup refuses pending installation evidence.

Existing-installation Install, Repair and Uninstall reuse the same durable
transaction. Their plans are revalidated under the maintenance lock and
rejected as changed when configuration, records, target directory, activity or
other plan facts drift after review. Install accepts only a target without a
Private record, including a directory-owned residual, and overwrites that
target's dedicated directory; it never replaces a recorded healthy, broken or
pending installation or repairs another package. Repair accepts only a recorded
broken target, preserves the installation record intent and overwrites that
dedicated directory; failure restores or preserves the previous runtime,
record and evidence. Pending installations are never changed automatically.
Uninstall deletes only the named Private package's complete dedicated directory
(including extra files and residual content), record and entry; it never
cascades to other packages and never touches external Shared software, user
projects or files outside the directory boundary. Symlinked or escaping
dedicated paths are refused. None of the three operations changes Provider,
Feature, component or Python configuration.

Uninstall plans derive warnings from actual post-removal availability. Removing
a Private Core with a usable selected Provider warns that new workspaces may
fail and that the other Provider is never selected automatically; if the
selected Provider remains usable there is no startup-failure warning; if it was
already unusable before removal the factual pre-existing outage is reported
without blaming the removal. CLI and Manager use the same structured package
plan, including additional-installation disclosure for Install/Repair and
warnings for Uninstall. The plan fingerprint is checked again before commit.

Application Upgrade uses the same durable installation transaction: format
preflight, activity check, complete plan and confirmation occur before any
persistent change; staging prepares and verifies runtime changes, records are
captured only from verified staged content, and manifest, deployment links,
configuration and records are committed together. Failure or interruption
restores the previous application, configuration, runtime, Private records and
links, preserving ambiguous evidence for recovery. Install, Repair, Uninstall
and Upgrade use Private records and the dedicated directory boundary, and
explicit Private maintenance is not blocked by a configured Shared Provider.

Manager package details offer Install/Repair/Uninstall only from the shared
record health state and render the same structured package plan and
`plan_fingerprint` as the CLI; review and apply are separate steps so stored
target, record, configuration or Catalog drift rejects stale confirmation.
Manager Clean Up uses `plan_clean`/`select_clean`/`apply_clean` and its
reviewed request digest under the same lock. Manager Application Upgrade
verifies and extracts the selected archive (or downloaded official release)
into temporary storage, calls the shared `plan_upgrade` and applies through
`upgrade_locked` with the reviewed `plan_fingerprint` expected; configuration,
target artifact identity or Catalog changes reject the old confirmation. The
temporary upgrade source is cleaned when the review ends or Manager exits.

Clean and Manager Clean Up share one reviewed plan under the same maintenance
lock and require no active protected runtime. Clean removes only objects with
explicit disposable resource rules: rebuildable caches and ended preview
caches, incomplete runtime-swap staging, locked-out temporary plugin data,
rotated logs and verified inactive managed application artifacts. It also
lists unrecorded Private dedicated directories as residual items for explicit
selection only; a selected residual directory is removed as one complete
directory boundary, together with its owned Mason entry links and staging
directory. Recorded Private installations, including healthy, missing,
corrupt or pending records, are never listed or removed by Clean, and Clean
does not read Provider, Feature or the execution plan to infer installation
intent. External Shared installations and user files outside dedicated
directories are never touched. Quarantine deletion uses the durable Clean
journal: interrupted staging or deletion is restored or completed on retry,
permission-blocked deletions retain their journal and quarantine until a
retry succeeds, and invalid journals or unrecognized transaction isolation
directories are preserved rather than deleted.

## Settings

RenormTerm Settings presents two independent stores. `renorm_settings` owns
validation, migration and atomic writes of preferences in `settings.json`.
Neovim reads those preferences directly. Languages accepts only built-in
LSP and automatic linter changes through `renorm_manager.save_language_settings`.
It checks the original configuration snapshot under the maintenance lock before
writing `config.json`. When idle, Settings checks the configured leading
candidates for those roles on open and refresh, reusing valid results.
During protected activity both checks and saves use the fixed plan's tool
availability. No bindings or plan files are rewritten.

The editor launcher and Settings derive effective components from the same
plan and automatic preferences through `renorm_plan.editor_components`.
After saving, Settings releases the lock before contacting running editors.
Each editor switches managed servers and emits `User RenormLanguagesChanged`
for the starter linters. Tinymist shutdown waits for preview and sync cleanup.
Unreachable editors pick up saved settings on their next start.
Unavailable switches retain user intent. This UI rule leaves the configuration
format, CLI and execution plan unchanged. Each reset affects one store only.
Settings never manages package state. The single persisted Theme preference drives the Python TUI palette,
Zellij frame hue and Neovim's `background` when a workspace is opened. Theme
changes are saved only; an existing workspace keeps its current theme until
it is reopened. Workspace prefixes belong to client presets. The shared
Zellij base leaves all four candidates free. Hint delay is read on startup
by both the popup and which-key. A newly opened workspace file tree reads
its own defaults independently of the standalone directory browser.

`renorm.personal` seeds the private editor directory only when it creates
that directory. Normal editor startup initializes the workspace first, adds
the trusted personal directory and its `after/` to the runtime path, then runs
the user's `init.lua`. The application never imports standalone Neovim settings.
The browser, bootstrap and maintenance check skip the personal entry. Both
maintenance paths also suppress project-local Lazy specs. Workspace UI
actions reuse the originating editor. Standalone repairs use the same verified
Neovim command and startup registration as the browser, with `--clean`.
The maintenance lock is released as soon as the child has been registered.

Core plugins are pinned for maintenance and loaded through Neovim’s
runtime path. The installer also prepares a separate starter set when the
personal repository is absent. Its seed becomes eligible for cleanup after
first launch. Interactive Lazy owns only the personal root and lock. The
preflight expands imports once and checks nested declarations before Lazy
can merge them. Lazy’s own entry is disabled to protect its help tags.

Interactive Mason uses `editor/mason` with PATH modification disabled.
`tools.lua` declares intent. Installed package receipts and executable links
determine which personal commands are available. Only explicit restore
refreshes the registry for these declarations. For existing Manager packages
`managed = true` still uses the execution plan. Core maintenance runs in
another process and never evaluates the personal list. The explicit
personal restore action opens a registered interactive editor and skips
project specs. For ordinary Manager packages, `@latest` is a first-install
request. The stored pin is the concrete version from the verified receipt.
A repair uses that pin. An explicit release pin takes priority. Native tool and project
configuration discovery is unchanged. Markdown diagnostics and manual fixes
run from the workspace root with `--no-globs`.

## Workspace components

| Component | Role |
| --- | --- |
| Zellij | Hosts the project interface and its clients, including preview panes and project menus. |
| Neovim | Hosts editing, the file tree, splits, temporary terminals and the shared file and terminal tab bar. |
| Optional private tmux backend | Keeps persistent terminal shells, jobs and terminal history independent of the editor UI. |
| Lazygit and GitHub CLI | Handle repository operations and GitHub account, publishing and pull request actions. |
| TermPDF and image backends | Display PDF and typeset Typst output. Images use timg on Ubuntu and AppKit on macOS. |
| Typst CLI | Compiles static Typst previews and persistent PDF output. |
| Pandoc | Converts documents and Pandoc-readable text to Markdown or Typst PDF for preview. |

## Document conversion

DOCX, PPTX, ODT and EPUB open in PDF preview; XLSX opens in Markdown preview.
HTML, RST, TeX, Org, RTF, CSV, Markdown and Typst are editable text and open in
the editor; Preview Settings controls their automatic method for `P` (Typst
defaults to Live PDF; Markdown, HTML, RST, TeX, Org, RTF and CSV default to
Markdown). `p p` always selects a non-live PDF view: PDFs open directly, Typst is
compiled with the Typst CLI into a temporary PDF, and other converted documents
use the Pandoc-to-Typst pipeline. `p l` uses Tinymist live output for Typst and
never falls back to static compilation. `p m` keeps native Markdown and Pandoc
Markdown conversion. Typst static, Typst live and Pandoc conversion have
independent feature gates even though they share packages; Markdown preview is
core.
Preview settings only change the automatic preview method for binary documents
and `P`. Editable text always opens for editing and explicit preview commands
ignore the settings. Old saved Edit overrides are treated as the automatic
preview choice. User-level preferences share one `settings.json` store under the
XDG configuration directory. The Python settings module is the only writer and
writes atomically under an independent bounded lock; Neovim reads the same file
directly.

One workspace keeps at most one unpinned preview instance. The first preview
splits the editor pane locally. When no unpinned preview exists, a new preview
splits the most recently pinned valid preview in place, keeping both panes; the
preferred split axis follows a valid native Zellij Columns/Rows layout when
multiple content panes exist, otherwise it adapts to the target pane's width
and height using the terminal's character-cell pixel aspect when available
(with a 2:1 fallback), and falls back to the other axis when the native split
lacks room.
Replacing an existing unpinned preview keeps Zellij's in-place predecessor
lifecycle: the old pane
stays until the new viewer is verified, then is moved/retired asynchronously;
a failed startup restores the old pane. Replacement chooses its local split
axis from the predecessor's available space and also allows a safe fallback.
Previews never trigger a global swap-layout apply on open, close, replacement,
failure cleanup or Pin/Unpin; ordinary close uses native space reclamation.
Pinned previews are never replaced and can be present any number of times.
Pin state belongs to the instance and is saved with the preview record; a
session-only pin order records the latest Pin without adding persistent
metadata, and restored pinned previews use the existing restore order until
pinned again. Legacy records restore the first preview unpinned and the rest
pinned. Different viewer backends for one source remain distinct instances. A
preview started for a temporary file tab promotes that tab after viewer
startup.

Editor Hidden is the underlying layout state and outer pane zoom (native
fullscreen) is a temporary top display state derived from the current Zellij
pane state. Both can be active together: zoom works while the editor is
suppressed and exits back to the same hidden geometry and editor visibility.
`l n` is refused with a notice while zoom is active; entering zoom with one
visible content pane is a no-op. The project bar renders both states when
space allows, while internal split zoom is rendered in the Neovim tab bar from
the live zoom state. Hide/Show Editor, editor restoration and `c`/`r` apply one
of the two generic native swap layouts (`columns`/`rows`), and auto layout is
disabled. Native Zellij `TabInfo.active_swap_layout_name` is the only direction
source when it names Columns/Rows; otherwise the target pane's dimensions choose
the direction adaptively. The popup and Neovim keep no separate direction state,
and `c`/`r` apply the native swap layout directly.

Ordinary single-file opens use one buffer-local temporary marker per Neovim
workspace. A new eligible file replaces the marked buffer in every split,
split-membership list and the saved tab order, but only after the new buffer
opens successfully. Modification, double-click, or **Keep Tab** promotes it;
the state is never serialized, so restored file tabs are permanent.

`c c` compiles a Typst document with the Typst CLI into a persistent PDF beside
the source. The Typst Compiler language component gates it independently of
all preview features. Compilation saves a modified buffer after confirmation,
writes a temporary sibling file, replaces an existing PDF only after success,
and never opens a preview pane.

A preview request resolves its target from the focused tree selection, the
current editor file, or the source path recorded for the focused preview pane.
A converted preview keeps its identity as the original file path plus the
viewer type. Pandoc writes the converted document and extracted media into a
staging directory inside that preview's private instance directory; the
conversion's Typst compiler uses the staging directory as its root. Successful
conversions publish the document, extracted media, auxiliary assets and PDF
atomically into the preview directory. A static Typst preview compiles into a
staging directory using the workspace project root when the source is inside the
project, or its directory outside a workspace, then atomically replaces
`preview.pdf`. Typst compilation via `c c` uses the document's Git root instead,
or its directory outside a repository. Closing the preview or the Workspace
removes the private directory. Restoring a saved preview runs the conversion
again. Conversion failures show a notification, remove the staging directory and
do not open a pane; a failed refresh keeps the previous valid preview.

Static Typst and Pandoc previews listen for `BufWritePost` and coalesce saves
through one active conversion per instance. Static Typst previews refresh when
the source or a `.typ` file below the workspace root is saved; converted
previews refresh when the source is saved, and Typst-to-Pandoc conversions also
refresh for imported `.typ` files below the project root. TermPDF is started with
its supported watch mode, so an atomically replaced PDF reloads without losing
the reader position or zoom. Native Markdown keeps its existing `checktime`
reload. Images remain on their automatic viewer with manual `r`; `p p` is PDF
Preview only.

Typst live preview uses the Typst language client when its Language Server
component is enabled. Otherwise it starts a Tinymist client scoped to the
preview's hidden source buffer and stops that client after the last live
preview and any in-flight export finish. When the language component owns the
client, it stops after the last Typst editing buffer closes unless a live
preview still needs it. Static preview and persistent compilation never start
Tinymist. Feature tools only describe packages; they do not activate an LSP.
The Settings preference `Typst live-preview refresh` (`On change` or `On save`)
narrows live refresh events to buffer writes; pending unsaved import edits are
flushed before export.

## Typst source/PDF synchronization

Live Typst preview uses the existing `preview.lua` export path. When the
selected TermPDF advertises `--control-socket`, RenormTerm starts a hidden
Tinymist preview task for the live source and a short-lived Python WebSocket
bridge. The bridge incrementally discards Tinymist rendering frames and keeps
only bounded `jump,` synchronization messages. The viewer receives
source-to-page `goto` requests and sends click/native-cursor events back
through a private Unix socket.

Forward requests wait for the current edit to export, then require the source
revision and PDF digest to match the TermPDF generation before navigation.
Reverse requests require the same generation, update the source buffer, cursor
and visible position, and send only a non-navigating `highlight` at the
original PDF point. Forward navigation preserves pane focus. After a successful
reverse jump, Neovim selects the source window and requests editor focus once
for a client still on the originating preview pane. A nonempty source range
determines the highlight. Point mappings use a short span on the same line.
Reverse mapping proceeds even if the viewer is still acknowledging a
previous command. In that case the optional click indicator is skipped.
New input replaces the current mapping context without waiting for a result.
TermPDF receives one navigation command at a time. While it is busy, only
the latest mapped destination for the current forward input is retained.
Tinymist does not identify requests in mapping events, so a delayed response
can still move the cursor or viewport after a newer click. The existing
preview pane sweep supplies the visible/fullscreen state: synchronization is
ignored while the PDF is fullscreen or the editor is hidden, and resumes in the
normal split layout without restarting services. Closing the preview asks
Tinymist to kill the preview task before closing the bridge, then uses a
bounded fallback for an unresponsive process and removes its socket and hidden
buffer.

Tinymist does not expose a document-generation token for position mappings, so
this is conservative best-effort synchronization, not a strict compiler/PDF
identity guarantee. A viewer without Control Socket support, or a viewer whose
socket fails to start, continues to provide ordinary PDF viewing.

Project identity follows the resolved folder. Symlink aliases reuse the
same project. A Git subdirectory can be its own project. Use
`renorm -- <path>` for a folder named like a CLI command.

The project bar abbreviates home paths with `~` and shortens long paths
from the left. It also shows Zellij shortcut modes. Neovim shows its
terminal and visual modes on the command line.

Each client has its own view. When a Space action needs a target client,
a shared Neovim session asks which connection to use. To switch projects
from a specific client, use its prefix followed by `w b` or `w p`. The
switch closes the originating client and reuses the SSH connection.
Projects lists every retained project, ordered by most recent access.
Detach keeps the Workspace running and disconnects only the current client.
The active prefix identifies that client directly. Space Detach requires a
single verified connection.

## Terminal types

RenormTerm has two terminal lifecycles behind one tab, split, focus, menu and
renaming layer.

**Temporary Terminal** is an ordinary Neovim terminal buffer. It keeps
Neovim's scrollback (10,000 lines), application mouse reporting and job
control. Its identity, manual name, tab order and split placement are saved in
the workspace layout. Close Project terminates the job and discards its
output; reopening starts one fresh interactive shell per saved identity from
the project root. Multiple splits referencing the same temporary terminal
resolve to the same buffer. Raw `:terminal` buffers keep Neovim's stock
behavior and are not saved.

**Persistent Terminal** runs under RenormTerm's isolated private tmux server.
Its identifier, name, project ownership, ordering and layout are recorded in
the project index. It stays alive across tab switches, Detach and Close, and
reopening attaches to the same process. Explicit shell exit removes the
record and tab. Explicit tab closure requires confirmation because it
terminates the persistent process. Stop and Forget also confirm before
terminating persistent terminals. There is no Pin state, idle/busy
classification, automatic release or automatic restart.

The attach buffer keeps a one-line scrollback because tmux renders an
alternate screen. The terminal history viewer reads the live tmux scrollback,
bounded by the 10,000-line tmux history limit. Full-screen programs use their
own scrolling. Dynamic titles come from OSC 0/2: Neovim exposes them as
`b:term_title`, and the persistent server reports `#{pane_title}` to its
attaching client the same way. A manual name always wins; an empty name
restores automatic naming.

Tab labels are fitted before Bufferline renders them. File names use a
middle ellipsis that keeps the extension, terminal titles truncate from the
end, and the active tab receives any width left after a base share for the
others. Type indicators are reserved in that budget. Bufferline's
duplicate-name prefixes are disabled because they group by the fitted label
and would treat terminal titles as paths; duplicate file basenames are
prefixed with the nearest unique parent directory from their real paths
instead. Tab icons are enabled by default and use the bundled, locked
`nvim-web-devicons` provider. `:IdeTabIcons off` restores the `[P]` text
prefix for persistent terminals.

## Shell startup

Both terminal types respect `$SHELL`, then the user's login shell. Bash runs
interactively with RenormTerm's rc wrapper; Zsh runs interactively with a
private `ZDOTDIR` wrapper; other shells run natively. The wrappers load normal
user configuration first, then RenormTerm's shell integration and the selected
Python environment. `.bashrc` and `.zshrc` apply; startup is interactive
non-login, so `.bash_profile` and `.zprofile` do not. Interactive Zsh history
uses the stable user location (`HISTFILE` when set, otherwise
`$HOME/.zsh_history`), never the versioned Application directory. Bash
interactive sessions likewise leave the Application content unchanged.

External interactive shells are integrated by one unified hook mechanism for
Bash and Zsh. Existing `.bashrc` and `.zshrc` files are integrated
independently, both when both exist, and the default shell's missing startup
file is created on demand. Bash login startup follows Bash's startup-file
order; Zsh resolves `.zshrc` through `ZDOTDIR` when set. Hooks use a guard to
avoid duplicate loading, preserve user content and manually added hooks, and
are recorded in the deployment manifest. Legacy Bash hook ownership records
remain readable. Application Upgrade and local deployment preserve those hook
records and startup files rather than running the target application's
integration code; the ordinary `renorm manage install` entry refreshes an
unchanged legacy Bash hook and adds Zsh integration when desired. Pending
shell-hook activation recovery validates fixed startup paths from the current
environment; a changed `ZDOTDIR` fails safely until the original `ZDOTDIR` is
restored instead of trusting a path stored in the journal. Uninstall removes
unchanged installer-owned hooks even with `--keep-config`, and removes an
installer-created startup file only when it contains no user content.
`--pilot` skips all external shell startup changes.

## Project status and resources

| Project status | Meaning |
| --- | --- |
| Attached | The UI has connected clients. |
| Detached | The UI is running with no clients. |
| Closed | The UI is confirmed to be absent, including after Close or Stop. |
| Unknown | The UI or its clients could not be verified. |

`renorm ls` lists projects with a live workspace or persistent terminals;
`--all` also lists retained inactive projects. Normal status queries reuse
Zellij's read-only session/pane/client queries for workspace status and tmux's
read-only session query for the Tasks count. Stale terminal records are filtered
out of the count without modifying the project index. If those tools are
unavailable or cannot answer, listing falls back to conservative owned
socket/process/scope evidence and reports unavailable or unverified state with
known live activity kept visible.

Maintenance safety is independent of Core and normal status tools: it reads
owned sockets, verified process identity, boot/owner records and platform scopes
directly without executing Zellij, tmux or systemctl. Unverifiable owned runtime
state is shown as Unknown and blocks maintenance; a closed UI with a live
persistent terminal stays visible. Preview panes live inside the workspace
session and are covered by workspace and persistent-terminal evidence. The Tasks
column reports the number of live persistent terminals, or that the persistent
backend is unavailable or unverified. It does not classify terminal activity.

Workspace startup and persistent-terminal creation acquire the same exclusive
state lock as maintenance before planning or creating processes. The lock is
held until the new runtime is independently observable, then released before
the interactive client session. Maintenance waits for that lock and checks
activity after acquiring it; startup waiting for maintenance reads the new
configuration and installations after release. A crash after child creation
releases the lock but leaves the live socket/scope/owner evidence visible to
later maintenance, while stale residual files alone do not block.

The last explicit Close saves file and temporary terminal tabs, splits and
focus, keeps persistent terminals running, and closes the UI. Stop terminates
persistent terminals and keeps the file layout. Forget removes project records
and keeps project files. Close never asks a terminal-specific confirmation.
Stop and Forget confirm because they terminate persistent terminals.
Temporary terminals die with Close or Stop. Detach keeps both terminal types
running.

The tree restores visibility, width, expanded directories, selection and
scroll position. Its saved browsing directory must still resolve inside the
project.

When the editor needs to close, modified buffers offer **Save**,
**Discard** and **Cancel**. Confirmations start on **No** or **Cancel**.
Use arrows, Tab, Shift-Tab or a click to select a choice, then Enter to
execute it. A displayed choice letter executes that choice directly. Esc
cancels.

## Deployment resource checks

Deploy, Upgrade and uninstall reuse one resource-existence check.
Application replacement is allowed only when no RenormTerm workspace is
active and no owned persistent terminal session exists. An idle persistent
terminal blocks just like a busy one. If the private backend or terminal
state cannot be verified, the operation fails safely. Unrelated user tmux
sessions are ignored. No deployment path reclaims, freezes, restarts or
migrates terminal processes. Application switching also requires the target
artifact's project index, dependency configuration, runtime dependency metadata
and Private installation record schema declarations to match the current
application exactly; missing, older or newer formats are rejected before target
code executes, activity is planned or any user data is written, and
cross-format migration is unsupported.

The active application owns the managed Application Upgrade lifecycle. The
installer verifies and unpacks the target artifact and hands it to the current
active installation; the target artifact does not run its own maintenance or
activation transaction before the switch. Switching to the same Artifact ID is
a no-op. Successful switching removes unused verified old versions; failed or
interrupted upgrade automatically rolls back runtime, configuration, Private
records, deployment links and manifest through the shared installation
transaction journal. A verified staged target version that is not active may
remain reusable for retry or later cleanup.

Replacing the application version requires closing workspaces and persistent
terminal tabs first. Stop and Forget are the explicit ways to terminate
persistent terminals.

## Neovim command behavior

These rules apply to individual commands entered at the Neovim prompt.
Scripts and compound Ex commands use native execution.

| Command | Workspace behavior |
| --- | --- |
| `:q`, `:quit`, `:close` | Close an editor split and move its tabs. The final editor split stays open, even with `!` or with the tree hidden. In the file tree, quit and close hide the sidebar. |
| `:wq` | Write first. Close the split only if the write succeeds and another editor split remains. |
| `:only` | Merge other editor splits into the focused one, preserving the file tree’s visibility. |
| `:bd` | Close a file tab while keeping the split. Use `:bd!` to discard its changes. On terminal tabs, hide the terminal in the background. |
| `:qa` | Exit Neovim. Persistent terminal tasks continue running. |
