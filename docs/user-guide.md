# User guide

[Back to README](../README.md) · [Installation](installation.md) · [Troubleshooting](troubleshooting.md)

## Workspace

Open an existing project with `renorm PATH`, or use `renorm` for the current
directory. The file tree and project bar show the workspace context. File
search, content search, Git operations and new terminals start at the project
root even when the tree is browsing another directory.

An empty workspace opens a welcome page beside the file tree. Opening a file or
terminal replaces it; the welcome page returns when you close the last tab.

Use **Space** in Neovim Normal mode or **Ctrl-r** in the workspace, then enter a
shortcut. Pause after the prefix to see available actions. Press Esc to cancel
the prefix; press Ctrl-r twice to send a literal Ctrl-r. Set
`RENORM_WORKSPACE_PREFIX=F8` before connecting to enable F8 as the workspace
prefix with double-F8 passthrough. `Space ?` or `:IdeHelp` opens the in-editor
reference. See the [complete shortcut reference](../README.md#shortcut-reference).

## File operations

The tree stays in Normal mode. Enter or `l` opens a file or expands a
directory. Editable text opens in the editor; binary documents follow Preview
Settings. Press `e` to edit the source file, or view the read-only raw content
for a non-editable file. Press `.` on a directory to browse inside it,
Backspace to go up, and `R` to return to the tree's starting root. The tree
restores its browsing location and view when you reopen the project. Use Tab,
Shift-Tab or Ctrl-a to select multiple items.

| Key in the tree | Action |
| --- | --- |
| `a` / `A` | Create a file / directory in the selected directory or file's parent. A new file opens in the workspace. |
| `e` | Edit the source file, or view it as read-only text when it is not editable. |
| `F` / `P` | Temporarily widen the workspace tree / preview the selection. |
| `q` / Esc | Return focus to the editor. |
| `y` / `Y` | Copy the relative / absolute path. |
| Ctrl-y / `c` / `p` | Collect paths for Paste / copy files / paste files. |
| `r` / `m` | Rename / move the selection. A replacement prompts for confirmation. |
| `d` / `u` | Move to system Trash with confirmation / undo the most recent deletion in this session. |

Right-click for contextual actions such as **Browse Here**, **Move to Trash**
and **Undo Delete**. Menu keys are displayed as Enter, Backspace and similar
names; check the path in the Trash confirmation. The project root and its
ancestors are protected. Repeated undo restores items in reverse order and
preserves anything already at the original path.

The standalone browser shares these file operations. A new file is revealed in
the browser, and relative move or rename paths use the browser's starting
directory; the workspace tree resolves them from the project root.

## Tabs and splits

File and terminal tabs share the tab bar. Use `b b` to search open tabs,
including background terminals, `b h` / `b l` to cycle tabs in the focused
split, and drag tabs horizontally to reorder them. Tab order is saved with the
workspace.

Ordinary single-file opens from the tree or search start as one reusable
temporary file tab, shown in italics with a `◇` marker. Opening another
eligible file replaces that tab in place without moving it; the replaced
temporary buffer is removed only after the new file opens successfully. Editing
the file, double-clicking its tab, or choosing **Keep Tab** makes its tab
permanent. Restored file tabs are permanent. Disable temporary file tabs in
Settings or with `:IdeFileTabs persistent`; use `:IdeFileTabs preview` to
restore the default. Switching to Persistent keeps an existing temporary tab
instead of closing it.

Long file names are shortened in the middle so the extension stays visible.
When the bar is crowded, the active tab keeps more of its name and inactive
tabs shorten first; terminal type indicators are reserved before truncation.

Use `l r` to split right or `l b` to split below. Use `l` followed by a
direction key to move focus; focus moves within Neovim first, then across outer
panes. Use `b m` to move a tab to another split, or **Open in Split** from the
tab menu to show a file in both splits.

- `l s` enters Split Resize for the focused editor split or file tree. Use
  `h`/`j`/`k`/`l` to resize and `H`/`J`/`K`/`L` to resize in the opposite
  direction. `q` or Esc exits.
- `l S` enters **Pane Layout** for the focused outer Zellij pane. Use
  `h`/`j`/`k`/`l` and `H`/`J`/`K`/`L` to resize, `w`/`a`/`s`/`d` to move the
  focused pane, and `c`/`r` to restore an even linear **Columns** or **Rows**
  layout. `q` or Esc exits.
- `l z` toggles **Split Zoom** for the focused editor split; the tab bar shows
  `Split Zoom · lz`.
- `l Z` toggles **Pane Zoom** for the focused outer pane; with a single visible
  content pane it is a no-op. The project bar shows `Pane Zoom · lZ`.
- `l n` toggles **Hide/Show Editor** when previews are open; the project bar
  shows `Editor Hidden · ln`. While Pane Zoom is active, `l n` is refused with
  `Pane Zoom is active. Exit with l Z first.` and does not change the zoom,
  editor visibility or layout.
- `l c` closes a split and moves its tabs; `l o` merges tabs into the focused
  split.

Editor Hidden is the underlying layout state and Pane Zoom is a temporary top
display state: zoom works in both normal and hidden-editor layouts, exits back
to the previous geometry and editor visibility, and the project bar shows both
states when space allows. Internal Split Zoom remains independent. Closing the
last preview restores the editor automatically, including open files, unsaved
edits and terminals.

Use `b s` to save the current file, `b a` to save all modified files including
hidden buffers, and `b c` to close the focused item. An unnamed file prompts for
a path. Unsaved file tabs offer **Save**, **Discard** and **Cancel**. Use `b ?`
or right-click a tab for tab actions. For individual commands such as `:q`,
`:wq`, `:only`, `:bd` and `:qa`, see
[Neovim command behavior](architecture.md#neovim-command-behavior).

## Terminals

| | Temporary | Persistent |
| --- | --- | --- |
| Open | `t t`, `t r`, `t b` | `t T` |
| Backend | Neovim terminal buffer | Optional tmux backend |
| While detached | Continues running with the workspace | Continues running |
| After explicit last-client Close | Ends; a fresh shell is restored in its saved position | Running jobs can be reconnected |
| History | Neovim scrollback | Persistent terminal history view |

Temporary terminals are ordinary Neovim terminals. They start at the project
root, can activate the Python interpreter selected with `c v`, use Neovim's
scrollback (10,000 lines), and keep running while another tab is shown. Closing
the tab, typing `exit`, or closing the project ends them. Multiple splits
showing the same temporary terminal share one buffer. Raw `:terminal` buffers
keep Neovim's stock behavior and are not saved.

Persistent terminals use RenormTerm's optional Private tmux backend. They
require the **Persistent Terminals** feature and a compatible tmux package;
without them the feature is unavailable. A persistent terminal keeps its
identifier, name, ordering and layout placement, stays alive across tab
switches, **Detach** and **Close Project**, and reconnects to the same running
process when the project is reopened. Typing `exit` in the shell removes the
record and tab. Closing a persistent terminal tab explicitly requires
confirmation because it terminates the process. **Stop** and **Forget** also
confirm before terminating persistent terminals.

Selecting a live terminal tab starts input immediately. In a temporary terminal,
Esc enters Normal mode for scrolling and selection, and `i` resumes input. In a
persistent terminal, Ctrl-\ Ctrl-n leaves input for browsing and scrolling. `t h`
opens history for the focused terminal: temporary terminals use Neovim's
scrollback; persistent terminals open the terminal history view (bounded by
tmux's 10,000-line history limit). Full-screen programs retain their own mouse
and scroll behavior.

Use `b r` to rename a terminal. A manual name overrides the title reported by
the running program through OSC 0/2; submitting an empty name restores automatic
naming. Temporary terminal names are saved with the workspace layout.

Tab icons are enabled by default: files use the bundled file-type icon set,
temporary terminals use a terminal icon, and persistent terminals use a server
icon. Run `:IdeTabIcons off` to use the text fallback (`[P]` for persistent
terminals); the bare command toggles. The stored preference applies immediately
and on future launches. Glyph rendering depends on the terminal client's font, including over SSH; the
text indicators remain fully functional without a Nerd Font. File-type icons
come from the bundled, locked internal Neovim plugin `nvim-web-devicons`; they
are not a Manage dependency.

### Clipboard

Local workspaces use the host clipboard, including `"+y` and `"+p` when a native
provider is available. Over SSH, OSC 52 writes to the terminal client's
clipboard when supported; OSC 52 reading is always disabled. Use Cmd+V on
macOS, Ctrl+Shift+V on Linux, or the terminal client's Paste action to paste.
Visual-mode Cmd+C / Ctrl+Shift+C copy through `"+y` when the client forwards the
key. See [clipboard behavior](architecture.md#clipboard).

### SSH and disconnects

After an SSH connection drops, reconnect to the same host and open the same
project path to return to the running workspace. Use `w d` or `Ctrl-r w d` to
detach deliberately while keeping the workspace running. With multiple clients,
use Ctrl-r or enabled F8 before `w d` on the connection you want to detach, or
close that specific client. On Ubuntu, the user systemd manager must survive the
last SSH logout for disconnected jobs to keep running. See
[SSH troubleshooting](troubleshooting.md#an-ssh-connection-drops) and
[terminal lifecycle](architecture.md#terminal-types).

## Document previews

Editable text files—including Markdown, HTML, RST, TeX, Org, RTF, CSV and
Typst—open in the editor with Enter, double-click or file search. DOCX, PPTX,
ODT, EPUB and XLSX follow Preview Settings. PDFs and images open in their
optional viewer when the corresponding feature is enabled. Markdown preview is
part of the core workspace. Enable **PDF Preview**, **Image Preview**,
**Typst Static Preview**, **Typst Live Preview** and **Extended Document
Preview** independently in Manager; one feature never enables another.

| Shortcut | Behavior |
| --- | --- |
| `P` | Automatic preview using the selected file's saved preview preference |
| `p p` | Non-live PDF preview |
| `p m` | Markdown preview |
| `p l` | Typst live PDF preview |
| `p j` | Jump to PDF position in a supported Typst live preview |
| `p P` | Pin or unpin a preview |
| `p s` | Preview Settings |

Preview commands resolve their target from the focused pane: the selected tree
file, the current editor file, or the source of the focused preview. Previewing
from the tree does not open the source in the editor. If no valid saved file is
focused, RenormTerm asks you to select one instead of using another buffer.
`P` and `:IdePreview [file]` use the saved preview method; disabled stops the
automatic `P` preview and default opening of binary documents, but editable text
still opens normally and explicit viewer commands are not restricted. `p p`
does not open images; images use their automatic viewer.

Use `p s` to change the default preview method by extension or format name
(for example `docx`, Word, PowerPoint, Excel or Typst). Choices are PDF, Live
PDF (Typst), Markdown or Disabled where available. Defaults follow the automatic
strategy: Markdown files default to Markdown, Typst to Live PDF, DOCX/PPTX/ODT/
EPUB to PDF, and XLSX/HTML/RST/TeX/Org/RTF/CSV to Markdown. `(default)` marks the
automatic choice; selecting it clears the override. Older saved Edit overrides
are treated as the automatic choice. **Restore all defaults** asks for
confirmation. Preferences are global and written atomically.

### Supported viewers

- **PDF** uses TermPDF and requires **PDF Preview**. A PDF opens directly.
- **Images** use timg on Ubuntu and the built-in AppKit viewer on macOS; enable
  **Image Preview**. In an image viewer, `+`/`=` and `-` zoom, arrows pan, `0`
  fits, `1` shows original size, `r` reloads, and the mouse wheel zooms.
  `q`, `b c` or Esc closes the viewer.
- **Markdown** opens in a read-only pane with scrolling and `/` search. Saving
  the source refreshes it; scroll position and cursor are restored on reopen.
- **Typst static PDF preview** requires **Typst Static Preview** and uses the
  Typst CLI with TermPDF. `p p` compiles the source into a temporary PDF. Saving
  the source or an imported `.typ` file under the project root recompiles it
  automatically; the viewer reloads atomically without losing position or zoom.
- **Typst live PDF preview** requires **Typst Live Preview** and uses Tinymist
  with TermPDF. `p l` updates as you type (or on save when Settings sets Typst
  live-preview refresh to **On save**) and retains the last valid rendering
  after errors. It never switches automatically to static compilation. With the
  Typst Language Server component disabled, live preview starts a preview-only
  Tinymist service and releases it after the last live preview closes.
- **Extended Document Preview** requires **Extended Document Preview** and uses
  Pandoc to convert DOCX, PPTX, ODT, EPUB, XLSX, HTML, RST, TeX, Org, RTF, CSV
  and Typst to Markdown or PDF where supported. Typst-to-Markdown conversion
  requires a Pandoc build with its Typst reader; converted PDF output also uses
  the Typst CLI and TermPDF. Saving the source refreshes converted previews; a
  failed refresh keeps the previous valid preview. The original document is
  never modified.

### Preview lifecycle

The workspace keeps one reusable unpinned preview. The first preview splits
the editor pane locally. Later previews split the most recently pinned valid
preview when no unpinned preview exists, keeping both panes; if that axis lacks
room, the other axis is tried safely. The preferred axis follows the native
Zellij Columns/Rows layout when available with multiple content panes; with a
single content pane or no native direction, it adapts to the target pane's
width and height using the measured character-cell aspect when available
(2:1 fallback). No global layout is applied when previews open or close. A
new unpinned preview replaces the old unpinned one in place
through Zellij's native replacement, preserving its region; the old pane stays
until the new viewer is verified, and a failed start restores it. Pinned
previews are never replaced and can be present any number of times. Pin state
belongs to the instance and is saved with the preview record; legacy records
restore the first preview unpinned and the rest pinned. Reopening the same
viewer focuses its existing pane. Different viewer backends for one source
remain distinct instances. Converted files and extracted media stay in the
preview's private cache directory and are removed with its pane. A successfully
started preview of a temporary file tab keeps that file tab.

Use `q` or `b c` to close a preview; Zellij reclaims its space natively.
Closing an unverified or starting preview cancels it. `l n` hides or shows the
editor while previews are open; `Ctrl-r l n` in a preview restores the editor.
Closing the last preview restores the editor automatically. `c`/`r` in Pane
Layout restores an even global Columns/Rows layout; Hide/Show Editor also
re-evens the layout.

Detach leaves preview processes and in-flight conversions running. Closing the
workspace releases preview processes, conversions and temporary files, and
saves preview paths, viewer types and layout order. Reopening rebuilds saved
conversions from the original documents, restores Markdown scroll/cursor, image
zoom/pan, and TermPDF reading position/zoom when available, and skips missing
files. Closing a preview removes its saved entry; **Forget** clears the project's
saved layout. A conversion failure shows a notification and opens no pane; a
failed refresh keeps the previous valid rendering.

### Typst synchronization and compilation

With a compatible TermPDF build that advertises `--control-socket`, live Typst
preview supports bidirectional source/PDF navigation. Use `p j` or left-click
source text to move the PDF to the current source position. Click rendered PDF
text or press `s` in TermPDF to move the source to that position. Both
directions keep keyboard focus in the pane where the request started; reverse
navigation does not move the PDF viewport, zoom or native cursor. Synchronization
pauses while the PDF is fullscreen or the editor is hidden and resumes in the
normal split layout. Without control-socket support, ordinary PDF viewing
remains available and synchronization reports that it is unavailable.

If a position has no mapping, click another position immediately. Rapid
clicks can produce a late jump. See [Troubleshooting](troubleshooting.md#a-document-preview-fails).

Use `c c`, `:IdeCompile [file]` or the tree context menu to compile a Typst
document with the Typst CLI. Enable the **Compiler** component under Typst in
Language Support. Compilation is independent of every preview feature and does
not require Tinymist, TermPDF or Pandoc. The PDF is written beside the source
with the same name. If the source buffer has unsaved changes, RenormTerm offers
**Save and Compile** or **Cancel**. RenormTerm asks before replacing an existing
PDF, compiles to a temporary sibling file, and replaces the destination only
after success; a failed or cancelled compilation leaves any previous PDF
intact and reports the first error. Relative imports resolve from the document's
Git root, or from its directory when it is not in a repository. Compilation
does not open a preview pane.

## Git and GitHub

Enable **Git Integration** and ensure its Lazygit package is installed and
compatible to use Lazygit. Enable **GitHub Integration** for GitHub actions.
Open Lazygit with `g g`; it starts at the project's Git root. In Lazygit, press
uppercase `I` for **Apply Ignore Rules**. Choose **View** to review ignored
files or **Untrack (N)** to remove matching tracked files from the Git index
while keeping local copies. In the Files panel, lowercase `i` acts on the
selected file. **Move** between `.gitignore` and `.git/info/exclude` is
available for a literal rule specific to that file. A Visual yank in the
Lazygit window returns to terminal input automatically.

Press uppercase `X` for GitHub actions. Over SSH, choose **Log In**, open the
device URL on your local machine and enter the displayed code. For a repository
with no remote, choose **Publish to GitHub** and pick **SSH** or **HTTPS**.
Review the account, repository name, branch, transport and visibility before
publishing. Visibility starts at **Private**, and a pending publication keeps
its recorded transport. Publishing pushes the current committed branch and sets
its upstream. **HTTPS** uses GitHub CLI credentials for that publish only; it
does not change your Git credential configuration, so configure credentials for
normal Push and Pull separately. **SSH** uses your SSH configuration. If GitHub
created the repository but the push failed, reopen **Publish to GitHub** with
the same account and target. The menu also has pull request actions, repository
URLs and account controls.

**Open Repository** resolves the GitHub URL from Git remotes without requiring
GitHub CLI authentication. Over SSH, clicking a repository or pull request URL,
or pressing `Ctrl+O`, copies it to the client clipboard instead of opening a
browser on the workspace host. Visual copy remains available.

## Project management and browser

| Command | Action |
| --- | --- |
| `renorm projects` / `rp` | Search and open projects |
| `renorm browse [path]` / `rb [path]` | Browse directories |
| `renorm ls` | List live workspaces and projects with persistent terminals |
| `renorm ls -a` / `renorm ls --all` | List all retained projects |
| `renorm close [path]` | Close a client, or a detached project with no clients |
| `renorm stop [path]` | Stop persistent terminals and remove their records; keep the file layout |
| `renorm forget [path]` | Stop persistent terminals and remove project records when safe; keep project files |

Omitting the path uses the current directory. `renorm close` from an external
shell closes a project with no attached clients; inside a workspace use
`Ctrl-r w c`. Stop and Forget ask for confirmation because they terminate
persistent terminals; unmanaged or unverifiable external processes may continue
running. See [project status and resources](architecture.md#project-status-and-resources)
for status labels and confirmation behavior.

Workspace shortcuts: `w b` Browse, `w p` Switch Project, `w d` Detach, `w c`
Close Project. In the project picker and browser, Enter opens or expands the
selected item, `.` enters the highlighted directory, `o` opens the browsed
directory as a project, and Esc cancels; in Browse, `Q` also cancels. Switching
projects uses the same SSH connection and closes the originating client. When
Space needs a target client in a shared workspace, RenormTerm asks which
connection to use; `Ctrl-r w b` / `Ctrl-r w p` target a specific client directly.

**Detach** keeps the workspace running, including unsaved buffers, terminals,
previews and tasks, and disconnects only the current client. **Close Project**
closes your client; when it is the last client, it saves the layout, ends
temporary terminals and preserves running persistent terminals and recovery
data. Unsaved files are offered Save, Discard and Cancel before an explicit
close.

Run `renorm browse` in Bash or zsh to browse the current directory, or
`renorm browse ~/projects` to start elsewhere; `rb` is the equivalent shell
shortcut. With shell integration loaded, both change the calling shell's
directory. Without it, `renorm browse` prints the selected directory and
explains that `rb` is needed to change directory. `q` returns to the shell in the
directory being browsed. The standalone browser opens regular text files and
matches active directory searches by basename while retaining ancestor
directories for context. Previews are available in the workspace tree; the
standalone browser shares file operations as described above.

## Manager

Open `renorm manage`, or use workspace shortcut `m`. Inside a workspace Manager
opens in a full-screen floating Zellij pane; a second request focuses the
existing pane, and closing it returns to the originating pane without changing
the project layout. Outside a workspace it runs in the current terminal.
`renorm manage --direct` runs the UI in the current terminal.

| Page | Purpose |
| --- | --- |
| Overview | Installation, Python runtime, storage and attention items |
| Features | Enable or disable features and language components independently |
| Packages | Inspect providers, versions, compatibility and activation; manage owned Private tools |
| Maintenance | Diagnostics (including Validate All Installations), Find Duplicates, Clean Up and Installation |

**Overview** separates installation and Python Runtime summaries, storage bars
for runtime components, caches and shared releases, and attention items. Long
paths and the full revision are available in the detail view. Profiles show
the provisioning preset.

**Features** groups Language Support, Preview & Documents and Integrations.
Language rows are collapsed by default with three-state checkboxes; Enter
expands one, Space enables or disables the whole language, and expanded
Language Server, Formatter, Linter and Compiler rows can be changed independently.
Each row shows `Off`, `Available`, `Unavailable` with a reason, `Not checked`
or `Checking` as appropriate. A feature can be On yet Unavailable because a
dependency is missing.

**Packages** shows Package, Provider, Status and Version with a fixed table
header. The Provider column is the configured Private or Shared provider.
Status is `Compatible`, `Incompatible`, `Uninstalled`, `Not checked`,
`Activation pending`, `Unsupported` or a similar concrete state; use `s` to
cycle the status filter. Open an item to see both providers independently with
compatibility, version, path, provenance, ownership and the active execution
binding. A compatible configured provider without a usable binding reports
`Activation pending`; use **Review & Apply** to activate it. Switching to a new
Shared provider requires a compatible Shared installation before review, while
Private requires a supported Private backend. Choosing Private or Shared stores
an explicit override even when it matches the tool's default; an inherited
default is shown separately from an explicit configured choice.
**Install Private**, **Uninstall Private**, **Repair** and **Validate
providers** act only on eligible Private installations. Install is offered only
when the target has no installation record (including a directory-owned
residual); Repair is offered only for a recorded broken installation; Uninstall
removes only that Private package's complete dedicated directory, record and
entry without changing Provider or Feature settings or cascading to other
packages. Each operation shows the complete reviewed plan and requires fresh
review if state changes before apply. A compatible alternative provider may be
offered as a switch action. Shared tools are managed externally; install,
update or reorder them in `PATH` and recheck. Python Runtime has its own
Auto/Explicit selection.

**Maintenance** has these secondary tabs, with **Diagnostics** selected by
default:

- **Diagnostics** reports runtime, ownership, validation, configured-provider
  and unfinished transaction problems; **Validate All Installations** rechecks
  every discovered installation, including inactive and optional packages,
  without changing configuration or providers. **Validate Runtime** refreshes
  validation of configured dependencies and execution bindings. A genuine
  runtime lock mismatch reports the existing `renorm manage install` command.
  Unfinished package transactions remain visible with journal, token and backup
  paths; Manager does not offer an unverified automatic recovery.
- **Find Duplicates** shows the same package details as Packages and can
  validate every discovered copy.
- **Clean Up** separates disposable resources and unrecorded Private residual
  directories. Disposable resources start selected; residual directories never
  do. Recorded installations, pending transactions, unverifiable ownership
  evidence, unsafe paths and Shared installations are protected; Clean never
  changes Provider, Feature or installation preferences.
- **Installation** is a static information page showing deployment information
  and the shared external-terminal guidance with **Upgrade** and **Uninstall**
  descriptions and commands. Upgrade covers the default latest stable release,
  `--version VERSION` for compatible upgrades and downgrades, `--archive PATH`
  for local archives, and `--dry-run`. Uninstall covers the default full removal
  and `--keep-config`. Application switching and uninstall run from an external
  terminal after closing active workspaces and persistent terminals.

Configuration changes are staged. Use the visible **Review & Apply** action or
press `a` to inspect a structured summary of enabled/disabled features,
provider changes, installs, removals and Python changes. The full install plan
remains available from the review page. Applying rechecks the configuration
snapshot and reconstructs the plan under the maintenance lock; if the plan
changed, Manager asks for review again instead of applying a different plan.
Language component changes are bound when the workspace editor starts: close
and reopen existing workspaces to load them; detach and reconnect is not enough.
Preview feature gates are read on demand, so preview-only changes do not
require a workspace restart.

Keys: Up/Down or `j`/`k` move, Enter opens or activates, Space toggles or cycles
a staged provider, `1`–`4` open the primary pages, `i` shows details, `r`
reloads, `/` searches, `s` cycles the package status filter, `p` in Packages
opens the configured Provider actions, `o` shows the last operation output, `a`
reviews staged changes, Tab/Shift-Tab switch secondary tabs, Esc cancels or
returns, `q` quits, and `?` shows key help. Mouse clicks and the wheel also
work.

## Settings

Open `renorm settings` or use workspace shortcut `,`. Appearance, Editor and
Preview settings are available inside and outside workspaces; inside a workspace
Settings opens in a floating pane. Stored preferences live in
`${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/settings.json`.

- **Appearance** sets the global Theme (Dark or Light). Theme is a saved
  preference and takes effect when a workspace is reopened; detaching and
  reconnecting keeps the current theme. Settings always displays the persisted
  preference.
- **Editor** controls Tab icons and Temporary file tabs. Tab icon changes apply
  immediately to the originating workspace. Disabling temporary file tabs
  promotes any open temporary tab.
- **Preview** sets default preview methods per format and Typst live-preview
  refresh (`On change` or `On save`). Restore all defaults resets stored
  settings after confirmation.

Use Up/Down, Enter, Left/Right or Space to change values, `1`/`2`/`3` for
sections, `r` to reset the current setting, `R` to open reset choices for the
current setting, section or all settings, Esc to return to navigation, and `q`
to close.

Settings are stored only in `settings.json`. RenormTerm also statically extracts
supported native options and mappings from Neovim's public `init.lua` and reads
public `after/ftplugin/<filetype>.lua` files; see
[editor configuration layers](installation.md#editor-configuration-layers) for
the whitelist, mixed-config example and error behavior. `local.lua` is
deprecated from v0.2.2 and is no longer loaded or modified; RenormTerm-specific
preferences belong in Settings, while native editor settings can be moved to
the public Neovim configuration. External tool public configuration paths are
listed in
[public external tool configuration](installation.md#public-external-tool-configuration).

Zellij draws a native frame around tiled panes: the focused pane uses the
RenormTerm cyan accent and inactive panes a low-contrast gray. The frame palette
follows the Theme preference; reopen an existing workspace after changing it.
The Neovim pane is titled **Workspace**; preview and terminal panes keep their
document or terminal names. The workspace window title is **<project folder> |
Workspace**; standalone Projects, Browse and Manager use **RenormTerm |
Projects**, **RenormTerm | Browse** and **RenormTerm | Manager**.

## Maintenance

Use `renorm manage doctor` to diagnose the installation, `renorm manage doctor
--full` for isolated functional checks, `renorm manage doctor --recheck` to
refresh validation, and `renorm manage clean --dry-run` to review cleanup.
`renorm manage deps` inspects provider sources, duplicates, unused Private
tools and Mason ownership; add `--json` for scripts. `renorm manage python`
shows discovered interpreters, compatibility, stability and the effective
runtime. Application upgrades and package operations use the shared reviewed
plan and durable transaction lifecycle; see the
[installation guide](installation.md) for detailed commands and uninstall
behavior.
