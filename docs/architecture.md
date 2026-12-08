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
package policy and installed records, and `renorm_maintenance` combines them
into a plan before any change. The Manager does not keep a separate model of
what is installed.

| Layer | Responsibility |
| --- | --- |
| Configuration | `config.json` under the XDG config directory records presets, enabled features and languages, dependency policy overrides, retained tools, and Python selection. It is validated and written atomically under a lock. |
| Catalog | `deps/catalog.json` declares core tools, feature and language tools, Mason packages and presets. It expands a configuration into required tools, including retained tools and their runtime dependencies. |
| Policy | Resolves the effective `auto`, `shared` or `private` provider per tool from the configuration default, explicit overrides, supported providers and existing candidates. An explicit choice is preserved; an unsupported global default falls back to Auto only for that tool. |
| Inventory | Joins catalog requirements, runtime observations, package records and saved selections into the package list shown in the Manager. Requirements determine usage and the target provider; they do not rewrite what was observed on disk. |

These records answer different questions and are deliberately separate:

- **Runtime selection** (`runtime/dependencies.json` and
  `runtime/mason-selected.txt` under the XDG data directory) records the
  provider and version chosen for a tool, plus release pins and verified
  candidates.
- **Ownership records** (`dependencies.json` under the XDG state directory)
  record which files, packages, libraries, transactions and Mason packages
  RenormTerm installed. They are evidence for safe removal, not a selection.
- **Deployment manifest** (`deployment.json` under the XDG state directory)
  records the installed RenormTerm root, revision, linked entry points,
  Python runtime and shell hook. A link is owned only while it still points
  at the recorded target.
- **Managed application store** (`renormterm-app/versions/<artifact-id>`
  under the XDG data directory) holds immutable verified application trees.
  The deployment manifest selects the active version. Application upgrades
  retain the current and previous versions for rollback, and
  `scripts/deploy-local.sh` writes a local build only through an explicit
  deployment.

### Review, apply, transactions and recovery

A configuration change is staged, then reviewed. Review builds the real
dry-run install plan and a digest of that plan. Apply takes the maintenance
lock, rechecks the configuration snapshot and rebuilds the plan. If either
the configuration or the plan digest changed, it stops and asks for another
review instead of applying a different change. Package operations follow the
same rule: the reviewed plan carries a digest that is checked again under the
lock before the operation runs.

Package removal uses a journal and a token. Original paths are renamed into a
backup area before installation or removal continues. Recovery runs at the
start of a writing maintenance operation and restores a transaction only when
its journal, token and backup identity prove that restoration is safe.
Ambiguous evidence is retained and reported in Diagnostics rather than
guessed at.

`renorm manage clean` and Manager Clean Up skip private tools and Mason packages in
the required closure, including retained tools and the runtime dependencies
they pull in. Manual Mason packages and shared tools with external ownership
are kept with a notice. `renorm manage clean --remove-mason NAME` explicitly requests
removal. The package stays protected until its feature, component or
retention requirement is released.

## Workspace components

| Component | Role |
| --- | --- |
| Zellij | Hosts the project interface and its clients, including preview panes and project menus. |
| Neovim | Hosts editing, the file tree, splits and the shared file and terminal tab bar. |
| Private tmux server | Keeps project shells, local jobs and terminal history independent of the editor UI. |
| Lazygit and GitHub CLI | Handle repository operations and GitHub account, publishing and pull request actions. |
| TermPDF and image backends | Display PDF and typeset Typst output. Images use timg on Ubuntu and AppKit on macOS. |
| Typst CLI | Compiles static Typst previews and persistent PDF output. |
| Pandoc | Converts documents and Pandoc-readable text to Markdown or Typst PDF for preview. |

## Document conversion

DOCX, PPTX, ODT and EPUB default to PDF; XLSX defaults to Markdown. HTML,
RST, TeX, Org, RTF and CSV stay edit-only until previewed explicitly. `p p`
always selects a non-live PDF view: PDFs open directly, Typst is compiled with
the Typst CLI into a temporary PDF, and other converted documents use the
Pandoc-to-Typst pipeline. `p l` uses Tinymist live output for Typst and never
falls back to static compilation. `p m` keeps native Markdown and Pandoc
Markdown conversion. Typst static, Typst live and Pandoc conversion have
independent feature gates even though they share packages.
Preview settings only change the automatic preview method for binary documents
and `P`; Typst defaults to Live PDF. Editable text always opens for editing and
explicit preview commands ignore the settings. Legacy Edit overrides are
treated as the automatic preview choice. The user-level setting file is
written atomically under Neovim's state directory so separate workspaces do
not drop each other's changes.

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
atomically into the preview directory. A static Typst preview compiles the source into a staging directory
using the document's Git root, or its directory outside a repository, then
atomically replaces `preview.pdf`. Closing the preview or the Workspace removes
the private directory. Restoring a saved preview runs the conversion again.
Conversion failures show a notification, remove the staging directory and do
not open a pane; a failed refresh keeps the previous valid preview.

Static Typst and Pandoc previews listen for `BufWritePost` and coalesce saves
through one active conversion per instance. TermPDF is started with its
supported watch mode, so an atomically replaced PDF reloads without losing the
reader position or zoom. Native Markdown keeps its existing `checktime` reload.
Images remain on their automatic viewer with manual `r`; `p p` is PDF Preview
only.

Typst live preview uses the Typst language client when its Language Server
component is enabled. Otherwise it starts a Tinymist client scoped to the
preview's hidden source buffer and stops that client after the last live
preview and any in-flight export finish. When the language component owns the
client, it stops after the last Typst editing buffer closes unless a live
preview still needs it. Static preview and persistent compilation never start
Tinymist. Feature tools only describe packages; they do not activate an LSP.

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
original PDF point. Both directions preserve the initiating pane's keyboard
focus. The orange click indicator is sent immediately, independently of source
mapping. Requests are serialized. A timeout briefly pauses further requests for
that preview instead of allowing an untagged late Tinymist response to satisfy
a newer request; a short retry window then restores navigation. The existing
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
from a specific client, use Ctrl-r followed by `w b` or `w p`. The
switch closes the originating client and reuses the SSH connection.
Projects lists every retained project, ordered by most recent access.
Detach keeps the Workspace running and disconnects only the current client.
Ctrl-r and enabled F8 identify that client directly. Space Detach requires a
single verified connection.

## Terminal types

RenormTerm has two terminal lifecycles behind one tab, split, focus, menu and
renaming layer.

**Terminal** is an ordinary Neovim terminal buffer, created with the same
project directory and Python environment as a persistent shell but without
RenormTerm's Shell markers. It keeps Neovim's own scrollback (10,000 lines),
application mouse reporting and job control. It is never registered, never
restored, and its tab is removed when its shell exits. Raw `:terminal`
buffers are treated as tabs by the same presentation layer, but keep Neovim's
stock behavior after their process exits.

**Persistent Terminal** is the existing private tmux backend: identifiers,
background jobs, reattachment, Pin, BUSY/IDLE/UNKNOWN, history capture and
layout restoration are unchanged. The attach buffer keeps a one-line
scrollback because tmux renders an alternate screen; raising it would store
repainted frames rather than history. Full-screen programs also have no tmux
history: capture reads the normal screen, so their own scrolling is used.
That limitation is the reason ordinary work uses native terminals.

Only persistent terminals enter the recovery registry. Closing a workspace
prunes native-only splits; a split that also contains files or persistent
terminals keeps those tabs. Native labels, positions and scrollback are never
saved. Dynamic titles come from OSC 0/2: Neovim exposes them as `b:term_title`
and RenormTerm refreshes the tab label from the terminal request event. The
persistent server reports `#{pane_title}` to its attaching client the same
way, so both types use one display policy. A hidden persistent terminal has no
attach client and therefore keeps its last known title until it is shown
again. A manual name always wins; an empty name restores automatic naming.
Closing a project with running terminals asks once, together with any
unsaved-file choice; Detach never ends them.

Tab labels are fitted before Bufferline renders them. File names use a
middle ellipsis that keeps the extension, terminal titles truncate from the
end, and the active tab receives any width left after a base share for the
others. Type indicators and the Pin flag are reserved in that budget, so a
long title never hides them. Bufferline's duplicate-name prefixes are
disabled because they group by the fitted label and would treat terminal
titles as paths; duplicate file basenames are prefixed with the nearest
unique parent directory from their real paths instead. Tab icons are stored
as one preference (`:IdeTabIcons`, default off) and use the bundled,
locked `nvim-web-devicons` provider.

## Project status and recovery

| Project status | Meaning |
| --- | --- |
| Attached | The UI has connected clients. |
| Detached | The UI is running with no clients. |
| Closed | The UI is confirmed to be absent, including after Close or Stop. |
| Unknown | The UI or its clients could not be verified. |

`renorm ls` lists projects with a live session or busy or unverified terminal work;
`--all` also lists retained inactive projects. Project lists accept
`--format table` or `--format tsv`. Terminal status describes observed local
work. **IDLE** indicates a verified prompt,
**BUSY** indicates detected work, **UNKNOWN** indicates an unverified
state and **Saved** indicates terminal recovery data.

The last explicit Close saves file and terminal tabs, splits and focus while
preserving running tasks and recovery data. Stop removes terminal recovery
data and keeps the file layout. Forget removes project recovery data and
keeps project files. Stop and Forget act on verifiable managed tasks.
The tree restores visibility, width, expanded directories, selection and
scroll position. Its saved browsing directory must still resolve inside
the project. The tree, Neovim and each terminal may have different working
directories.

An unexpected SSH disconnect leaves the editor, unsaved buffers, shells
and tasks running, subject to the host’s [logout requirements](installation.md#ubuntu).
Recreated shells use the current connection, or the most recent live
connection in a shared editor, and restore the logical terminal, its layout,
saved directory and history. Each restoration starts a fresh shell initialized
by the normal shell rc; previous Conda or virtualenv activation is not replayed.
Selecting an environment applies only when creating a new logical terminal.
Pin and Detach keep the live shell and its state. The terminal history view keeps up to
10,000 lines. A mouse-wheel scroll can open that history when the running
program leaves mouse events to RenormTerm. Programs with mouse reporting
receive their own events. Closing a workspace or releasing an idle runtime
keeps the logical terminal and its history; restoring it starts a fresh
shell without replaying old output. History is persisted before a runtime is
released, and a small runtime-identity sidecar prevents captures from
different shells being deduplicated as if they were the same shell. The
sidecar is only a merging hint: if it is missing, stale or does not match
the history digest, the next capture is appended conservatively.

When the editor needs to close, modified buffers offer **Save**,
**Discard** and **Cancel**. Stop and Forget require explicit confirmation.
Confirmations start on **No** or **Cancel**. Use arrows, Tab, Shift-Tab
or a click to select a choice, then Enter to execute it. A displayed
choice letter executes that choice directly. Esc cancels.

## Terminal reclamation

On Ubuntu, [host verification](development.md#verify-automatic-terminal-reclamation)
runs after installation and application switches when the current receipt
is missing or stale. The verifier uses a private test slice, state and tmux
socket. If verification fails or becomes stale, Close retains the shells
and `renorm manage doctor` reports why. An explicit Close can release a verified idle shell with
text still in its Readline buffer. Pin keeps the live shell for unsubmitted
input, temporary shell state or work tracked on an external host or scheduler.
Use the Pin action or `:IdeTerminalPin`. Use `:IdeTerminalRename` to name a tab.

The automatic collector freezes and verifies each idle shell before ending
it by PID handle. The systemd worker has a time limit and an independent
cleanup command that thaws on exit. Explicit Stop and terminal close
recheck risk at commit time. A verified idle shell has its input blocked
and is frozen while its identity is rechecked before signalling. Cleanup
releases input and thaws remaining scopes, including on systemd releases
that refuse to stop frozen scopes.

Ubuntu scope ownership covers local processes that stay in the managed
scope, including disowned children. External processes with no detectable
association are outside task detection and project Stop.

Deployment and upgrade preflight observes terminal state without mutating
it, then uses the installed, verified platform reclamation mechanism for
closed idle terminals. Pinned, busy or unverified runtimes remain blockers.
A dry run only reports what it would reclaim. Deployments from a version
without the current terminal-history contract are blocked while such a
runtime exists, rather than letting the old release delete history.

On macOS, the last explicit Close requests normal exit from unpinned
zsh shells. While a release request is pending, reopen, attach and Pin are
blocked until the shell acknowledges that it declined or the runtime exits. A shell accepts only after checking the prompt, pending input
and jobs. Shells from older releases gain cooperative exit after they are
started again. macOS disables background automatic reclamation. Stop and
Forget close the UI even when there are no terminals. They use the same
verified private tmux pane closure as explicit terminal close. Closing a
busy pane can interrupt work. Unverified panes are retained and reported.
Detached processes can continue running.

Typing `exit` in a project shell removes its terminal tab, history and
layout entry. Forget removes recovery data and caches once there is no
terminal recovery left to retain. See [project management](../README.md#project-management)
for the user commands.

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
