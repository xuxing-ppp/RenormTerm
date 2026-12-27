# User guide

[Back to README](../README.md) · [Installation](installation.md) · [Troubleshooting](troubleshooting.md)

## Workspace

Open an existing project with `renorm PATH`, or use `renorm` for the current
directory. The file tree and project bar show the workspace context. File
search, content search, Git operations and new terminals start at the project
root even when the tree is browsing another directory.

An empty workspace opens a welcome page beside the file tree. Opening a file or
terminal replaces it; the welcome page returns when you close the last tab.

Use **Space** in Neovim Normal mode or the workspace prefix (default
**Ctrl-r**) in any pane. Pause to see actions, press Esc to cancel, or
press the active prefix twice to send it once. Examples assume Ctrl-r.
To free Ctrl-r, open `renorm settings`, press `4` for **Workspace** and set
**Global prefix** to F8. Detach with the old prefix (`Ctrl-r w d` by default)
and reconnect. Use `F8 ,` to open Settings and `F8 w d` to detach on that
connection. Clients already connected keep their own prefixes.
`RENORM_WORKSPACE_PREFIX=F8` uses only F8 for that connection and leaves
the saved preference alone. `Space ?` or `:IdeHelp` opens the in-editor
reference. See the [complete shortcut reference](../README.md#shortcut-reference).

In the starter configuration, Up and Down move one displayed row at a time
in wrapped text, including in Insert mode. `j`, `k` and counted moves keep
their usual behavior. Existing personal files are preserved. To adopt the
new mappings, copy the arrow section from [starter.lua](../config/nvim/starter.lua)
into your personal `init.lua`.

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
and **Undo Delete**. Check the path in the Trash confirmation. The project root and its
ancestors are protected. Repeated undo restores items in reverse order and
preserves anything already at the original path.

For **Move** (`m`), enter an existing directory to keep the filename, or a
full destination path to change the name too. For example, move `notes.txt`
to `drafts/` to keep its name, or to `drafts/today.txt` to rename it.
With multiple items selected using Tab, right-click a selected item and choose
**Move** to enter a folder, or right-click the destination folder and choose
**Move**. Review the confirmation before proceeding.

The standalone browser shares these file operations. It reveals newly created
files and resolves relative move paths from the directory where you started
browsing. The workspace tree uses the project root. **Rename** (`r`) takes a
single name in the same directory.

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
use the active workspace prefix before `w d` on the connection you want to detach, or
close that specific client. On Ubuntu, the user systemd manager must survive the
last SSH logout for disconnected jobs to keep running. See
[SSH troubleshooting](troubleshooting.md#an-ssh-connection-drops) and
[terminal lifecycle](architecture.md#terminal-types).

## Document previews

Editable text files—including Markdown, HTML, RST, TeX, Org, RTF, CSV and
Typst—open in the editor with Enter, double-click or file search. DOCX, PPTX,
ODT, EPUB and XLSX follow Preview Settings. PDFs and images open in their
viewer on demand. Markdown preview is part of the core workspace.
Use **Settings → Preview** to choose per-format defaults and Typst refresh
behavior. Check viewer dependencies in **Manager → Packages**.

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

- **PDF** opens directly in TermPDF.
- **Images** use timg on Ubuntu and the built-in AppKit viewer on macOS. In an image viewer, `+`/`=` and `-` zoom, arrows pan, `0`
  fits, `1` shows original size, `r` reloads, and the mouse wheel zooms.
  `q`, `b c` or Esc closes the viewer.
- **Markdown** opens in a read-only pane with scrolling and `/` search. Saving
  the source refreshes it; scroll position and cursor are restored on reopen.
- **Typst static PDF preview** uses the
  Typst CLI with TermPDF. `p p` compiles the source into a temporary PDF. Saving
  the source or an imported `.typ` file under the project root recompiles it
  automatically; the viewer reloads atomically without losing position or zoom.
- **Typst live PDF preview** uses Tinymist
  with TermPDF. `p l` updates as you type (or on save when Settings sets Typst
  live-preview refresh to **On save**) and retains the last valid rendering
  after errors. It never switches automatically to static compilation. With the
  Typst Language Server component disabled, live preview starts a preview-only
  Tinymist service and releases it after the last live preview closes.
- **Extended Document Preview** uses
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
source text to move the PDF to the current source position without changing
pane focus. Click rendered PDF text or press `s` in TermPDF to jump back to
the source. A successful jump focuses the editor and highlights the mapped
text for one second. When Tinymist returns only a point, the highlight covers
the character at the cursor and up to three characters on either side.
The PDF viewport, zoom and native cursor stay unchanged. Synchronization
pauses while the PDF is fullscreen or the editor is hidden and resumes in the
normal split layout. Without control-socket support, ordinary PDF viewing
remains available and synchronization reports that it is unavailable.

If a position has no mapping, click another position immediately. Rapid
clicks can produce a late jump. See [Troubleshooting](troubleshooting.md#a-document-preview-fails).

Use `c c`, `:IdeCompile [file]` or the tree context menu to compile a Typst
document with the Typst CLI. Compilation runs on demand and does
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
standalone browser shares file operations as described above. Press `a` for a
new file or `A` for a new folder, or click either label at the top. Wider
windows also show shortcuts for search, rename, move and other actions.
Right-click a folder and choose **Open as Project** to open that folder.

## Manager

Manager is a standalone terminal maintenance tool. Open it from any terminal
with `renorm manage`; it does not require a workspace, Zellij, tmux, Neovim,
Git, Node or any optional Core dependency. There is no workspace shortcut,
floating Manager pane, per-workspace instance or Manager single-instance lock.
Multiple Managers may be opened and may stage drafts simultaneously.

Manager only needs a compatible Python with standard library and curses,
a terminal, the application files and readable configuration, installation and
platform activity evidence. Missing dependencies mark the affected feature or
package unavailable without preventing the interface from opening. An invalid
explicit Python path may still enter the allowed maintenance view with a
compatible maintenance interpreter, without writing that fallback back to the
configuration.

| Page | Purpose |
| --- | --- |
| Overview | Installation, Python runtime and derived attention reminders |
| Packages | Inspect configured Providers, observed installations, versions and availability |
| Maintenance | Validate All, personal restore, Clean Up and Application Upgrade |

**Overview** shows deployment information, the effective Python runtime and
maintenance fallback warnings. Its switch reminder appears only when the
configured Provider is unavailable and the other Provider is independently
verified compatible; it never switches Providers automatically. When both
Providers are unavailable there is no reminder claiming a usable alternative.

Overview shows how many required tools are compatible. It lists affected
features and languages with the missing, incompatible or unchecked tools. See [Settings](#settings) for automatic language services.
Opening Manager and pressing `r` automatically check required tools that lack
a reusable result for the current environment. **Not checked** means the check
is incomplete. An unused installation may stay in that state. **Uninstalled**
means the selected provider has no installation.

Choose **Maintenance → Validate All** and confirm to run compatibility checks
again on every discovered Private and Shared installation in Packages. This
includes additional copies on PATH and tools for disabled features. Esc stops
further checks after the current probe. Completed checks are kept. Inspect any
reported issues in Packages. A problem with an unused copy can coexist with a
working selected tool. Checks leave packages, providers and switches unchanged.

To [move your editor to another machine](installation.md#moving-your-editor-to-another-machine),
open **Maintenance → Restore personal extensions**. Review plugins and personal
language tools separately. You can cancel before downloading, or retry after
a partial failure. Use `:messages` for details and `:qa` to return to Manager.

**Packages** lists observed packages and Python Runtime with configured
Provider, evidence status and version. With multiple Shared copies the first
copy on PATH determines both status and version, even if a later copy is
compatible. Open details to compare the paths. Space stages a supported Provider change
for the selected package. Enter opens package details with configured and
observed Providers, versions, locations, ownership, usage, dependencies and
the installation operations eligible for the current Private record:
**Install Private** for a target without a record (including a dedicated
residual directory), **Repair** for a recorded broken installation, and
**Uninstall Private** for a recorded or residual dedicated installation.
Pending and unsafe-path installations are not offered automatic changes.
Each action opens the same reviewed plan as the CLI: the complete plan,
selected targets, Additional Installations with name, version/source,
installation type, reason and dependency chain, plus Package Uninstall
warnings derived from actual post-removal availability. The review is the
confirmation screen; applying takes the common maintenance lock, rechecks the
plan fingerprint and either commits or rejects the stale confirmation for a
new review. Failure returns to the real records and configuration, never an
optimistic UI state. Shared tools are managed externally; change their Provider
or prepare them in `PATH` and refresh.

**Maintenance** shows deployment details and preserved unfinished installation
transaction evidence. **Clean Up** lists disposable resources (initially
selected) and unrecorded Private residual directories (never initially
selected) from the shared Clean plan. Space toggles a selectable item; choose
**Review selected cleanup** to inspect the exact plan and apply it under the
same lock and revalidation as `renorm manage clean`. Recorded installations,
pending or unverifiable evidence, unsafe paths, external Shared software and
`PATH` files remain protected.

**Application Upgrade** accepts an application archive path (with its
`.sha256` sidecar), a release version, or an empty target for the latest stable
GitHub Release. Only choose local archives from sources you trust. **Review
Upgrade** verifies the package and runs its upgrade code to show
the complete shared upgrade plan, including Maintained installations and
reuse, Additional Installations such as upgrade-added Core with type/reason/
chain, Removed Catalog dependencies and New Optional dependencies. Confirming
applies through the same staged transaction and lock as the CLI; configuration,
target artifact identity or Catalog drift after review invalidates the old
confirmation. The target artifact must pass the same persisted-format
compatibility check as the CLI before planning or applying. After a successful
upgrade Manager cleans its temporary verification source, ends the current
Manager process and prints a message asking you to reopen `renorm manage`
instead of hot-switching in the old process. Failures keep the existing error
page and reload real records. The temporary verification source is removed when
review ends or Manager exits.

Manager stages Provider and Python selections. Press `a` to review them. Changing a Provider to an unavailable Core target shows a red
warning that new workspaces may not start; an unavailable Optional target shows
a yellow warning that dependent features will be unavailable. Both are shown
even when both Providers are unavailable, and explicit confirmation still saves
the complete configuration only. Each draft keeps the configuration snapshot captured when it was loaded; review
and apply compare that snapshot with the file on disk and reject a stale draft
with `ConfigChanged` if another Manager or Settings saved first. Press `r` to reload.
Your draft survives a refresh if the saved configuration is unchanged.
If another window saved changes, choose **Keep draft** (default) to cancel
the reload or **Discard and reload** to use the saved version. A stale draft
cannot overwrite the newer configuration. A refresh failure keeps
the previous state and error evidence for repair; no partial snapshot is
adopted. Applying takes the common maintenance lock, requires no active
protected runtime, compares the original configuration snapshot and Python
validation, and rejects stale drafts from another review. No packages are
installed, repaired, removed or switched by a configuration save. Repeating the
same values is a no-op.

Use `1`–`3` to preview Overview, Packages and Maintenance. Enter or click to
open a page. Up/Down or `j`/`k` move, PgUp/PgDn/Home/End scroll. In Packages,
Space cycles the staged Provider, `/` filters the list and Enter opens details.
Press `a` to review your draft, `r` to reload, `?` for help, Esc to return or
cancel and `q` to quit. While editing the Upgrade target,
Enter/Esc finishes editing and printable text (including Unicode clusters)
edits the target.

## Settings

Open `renorm settings` or use workspace shortcut `,` for a floating pane.
Preferences live in `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/settings.json`.

Language switches save in `config.json` next to that file. Changes apply to
running workspace editors, including other projects. If an editor cannot
apply a change, Settings reports it. Reopen that workspace to pick up the
saved choice. Manager still requires idle workspaces and persistent terminals
for package or provider changes.
**On** allows the built-in service to start when its tools are available. See **Manager → Overview**
for problems and **Packages** for installation choices. Changing a switch
leaves packages, providers and your personal Lua untouched.

- **Appearance** sets the global Theme (Dark or Light). Theme is a saved
  preference and takes effect when a workspace is reopened; detaching and
  reconnecting keeps the current theme. Settings always displays the persisted
  preference.
- **Editor** controls Tab icons and Temporary file tabs. Tab icon changes apply
  immediately to the originating workspace. Disabling temporary file tabs
  promotes any open temporary tab. Reopen the file tree to apply Follow
  current file (off), Show hidden files (off) and Show gitignored files
  (on). Temporary tree toggles leave these defaults and searches unchanged.
- **Preview** sets per-format methods under **Preview defaults** and
  Typst live refresh under
  **Refresh behavior** (`On change` or `On save`).
- **Workspace** sets the global prefix for the next connection. Choose
  Ctrl-r, Ctrl-g, Ctrl-b or F8. Other clients keep their own keys. Choosing
  F8 frees Ctrl-r for redo, Insert-mode registers and shell history.
  Shortcut hint delay controls both Space and workspace menus. Choose
  0, 250 (default), 500 or 1000 ms. Commands run immediately. Restart the
  workspace to apply a new delay. Reconnecting keeps the current delay.
- **Languages** controls built-in services that start automatically when
  opening or saving files. Enter or click expands a language. Space on its
  heading toggles available items together. **Mixed** means only some are
  enabled. Space on a mixed group enables the remaining available items.
  Python's Ruff checks can run even with Pyright off. Formatting through a
  language server requires that server to be running.

Settings checks tools in the background on open and on `r`. With a workspace
or persistent terminal active, it uses the current verified tool set. Otherwise
it checks the selected installations and reuses valid results.

- Built-in language servers attach to open files or stop when you toggle them.
  Turning off Typst editing keeps Tinymist until live previews, pending exports
  and synchronization finish. Turn it back on to keep editing support.
- The starter Markdown and LaTeX checks follow the new choice on the next
  file entry or save. Turning them off also clears their diagnostics. Older
  personal `plugins.lua` files may still read these switches only at startup.
  Compare the nvim-lint section with the [starter](../config/nvim/starter/plugins.lua)
  to adopt the live behavior. Custom servers and plugins follow your Lua.

Dimmed items keep their saved preference through group changes and resets.
Expand to see the reason. Check missing tools in **Manager → Packages**.
For a persistent **Not checked**, try **Maintenance → Validate All**.

**Packages → Language Tools** groups servers, formatters and linters, and
the Typst integration. Ruff appears once, under formatters and linters. Customize or replace
ordinary servers in [editor/tools.lua](installation.md#plugins-and-language-tools).
Personal servers have their own startup rules. Tinymist is reserved for Typst
preview and navigation. Run `:checkhealth vim.lsp` in a source file to see which
clients actually attached.

Viewers, Git and GitHub integrations, persistent terminals, formatting and
compilation run on demand. A persistent terminal can keep running after you
leave it. Earlier explicit choices for these features are preserved. If you
previously disabled PDF preview or Typst compilation, close workspaces and
persistent terminals and restore just the setting you need on an existing
installation. These commands leave packages untouched.

```sh
renorm manage install --feature pdf_preview=on
renorm manage install --component typst:compiler=on
```

Use `1`–`5` to choose a section, Up/Down to select a row, and Left/Right or
Space to change values. Press `r` to reload preferences, switches and tool
status. Use `R` to reset the current setting or choose a wider reset. Section resets affect only the selected type of setting. Resetting
all preferences preserves built-in switches. Esc returns to navigation and
`q` closes Settings.

In **Editor**, the **Personal configuration** section opens `init.lua`,
`plugins.lua`, `tools.lua` or the directory. **Plugin manager** opens
`:Lazy` for your personal plugins. In a workspace close the menu to use the
existing editor. Outside a workspace, file shortcuts open a clean Neovim
for repair. Plugin manager loads your trusted personal plugin declarations.
Use `:qa` to return to Settings. These shortcuts also appear in Manager Overview.
Restart the workspace to load changes. Resetting preferences in `settings.json`
leaves your personal files intact. See [editor configuration layers](installation.md#editor-configuration-layers)
for examples and recovery. To change pairing or completion, edit `plugins.lua`.
To add a language server, edit `tools.lua`. See [plugins and language tools](installation.md#plugins-and-language-tools)
and [external tool configuration](installation.md#public-external-tool-configuration)
for language tool settings.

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
