<p align="center">
  <img src="assets/logo.svg" width="112" height="112" alt="RenormTerm logo">
</p>

<h1 align="center">RenormTerm</h1>

<p align="center">A minimal, unified terminal workspace for scientific computing and development.</p>

<p align="center"><em>Integrate out redundancy. Retain the essential degrees of freedom.</em></p>

<p align="center">
  <a href="https://github.com/xuxing-ppp/RenormTerm/releases"><img src="https://img.shields.io/github/v/release/xuxing-ppp/RenormTerm?style=flat&amp;color=087e8b&amp;label=release" alt="Latest GitHub release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-475569?style=flat" alt="MIT License"></a>
  <a href="docs/installation.md#ubuntu"><img src="https://img.shields.io/badge/Ubuntu-x86--64-475569?style=flat" alt="Ubuntu x86-64"></a>
  <a href="docs/installation.md#macos"><img src="https://img.shields.io/badge/macOS-Apple_Silicon-475569?style=flat" alt="macOS Apple Silicon"></a>
</p>

<p align="center">
  <a href="#quick-install">Install</a> · <a href="#workspace">Workspace</a> · <a href="#renormterm-manager">Manager</a> · <a href="#document-previews">Previews</a><br>
  <a href="#project-management">Projects</a> · <a href="#shortcut-reference">Shortcuts</a> · <a href="docs/installation.md">Installation Guide</a>
</p>

![RenormTerm Workspace with a file tree, Python editor, terminal output, and PDF preview](assets/workspace.png)

## Core features

- **Unified Workspace** — Navigate project files, edit code, and organize tabs and split panes in one terminal workspace.
- **Terminals** — Open ordinary Neovim terminals for everyday work, or persistent terminals when a long-running job must survive a reconnect.
- **Persistent Terminals** — Reopen a project to restore its layout and reconnect to terminal jobs that are still running.
- **Document Previews** — Preview Markdown in the core workspace. Enable optional viewers for PDF, images, and other supported documents.
- **Local & SSH Development** — Use the same project workflow on your machine and over SSH.
- **Minimal Installation** — Start with the core workspace and enable Git integration and language tools as needed.

## Quick install

Normal use installs a verified GitHub Release:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --dry-run
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --preset minimal
```

Install a specific version with `--version 0.1.0`. Use `--yes` for unattended
installation. Every feature and language component defaults to **On**, and
becomes usable when its optional dependencies are available. A fresh
configuration starts with the **Minimal** provisioning preset: the core
workspace and its build prerequisites. **Private** is the default for tools with
a RenormTerm release or Mason package; other tools use **Shared**. Private
installs are pinned and verified. Shared installs remain owned by the user and
are never modified or removed by RenormTerm. Use `--preset recommended` to
provision PDF and image previews, the Lazygit panel and persistent terminals,
or `--preset full` to provision the complete catalog. Presets choose packages
to install; they do not turn features off.

The launcher requires Python 3.11.4 or later with `tarfile` extraction filters.
On Ubuntu, open a new Bash shell after installing. On macOS, complete the
[zsh setup](docs/installation.md#macos) before launching.

```bash
renorm ~/projects/example
```

Use an existing directory. Run `renorm` by itself to open the current folder.

**Developer option.** From a RenormTerm checkout, use
`scripts/deploy-local.sh --dry-run` and then `scripts/deploy-local.sh` to build
local changes and upgrade the managed application. Editing the checkout has no
effect until you deploy. A live checkout deployment with
`./bin/renorm manage install` remains available for development. See
[Installation](docs/installation.md#developer-installation) for migration,
upgrades and recovery.

## Workspace

The top bar shows the project root. An empty workspace opens a welcome page
beside the file tree. Press Enter or click a welcome action to get started.
Opening a file or terminal replaces the welcome page. It returns when you
close the last tab.

Press **Space** in Neovim Normal mode or **Ctrl-r** anywhere in the workspace,
then enter the keys below. Pause after the prefix to see the available actions.

| To do this | Keys after prefix |
| --- | --- |
| Find a file by name | `f f` |
| Search file contents | `f g` |
| Show or hide the file tree | `e` |

Try **Space f f** to find a file, **Space b s** in Normal mode to save it,
then **Ctrl-r t t** to open a shell in the project.

File search, content search, Git and new terminals start from the project
root. The tree can browse a different directory without changing that root.

## RenormTerm Settings

Run `renorm settings` from an external terminal, press **Space ,** in Neovim,
or press **Ctrl-r ,** in the workspace. Inside a workspace Settings opens in a
floating Zellij pane; externally it runs in the current terminal. The same
fixed three sections are available in both forms: Appearance, Editor and
Preview. Stored preferences live in `settings.json` under the XDG configuration
directory. Theme is a global persisted preference: changing it updates the
saved value, and the workspace applies it when reopened. Detach/reattach keeps
the current theme. Settings always shows the persisted preference. Theme
controls Manager, Settings, prompts, Zellij frames and the Neovim editor,
including the tree, statusline, tabs and Snacks pickers. `local.lua` remains
available for unrelated customization; it is not a theme preference.

## RenormTerm Manager

Run `renorm manage` from an external terminal, press **Space m** in Neovim, or
press **Ctrl-r m** in the workspace. Inside a RenormTerm workspace the same
Manager opens in a full-screen floating Zellij pane; a second request focuses
the existing Manager. Closing it returns to the originating pane and leaves
the project layout unchanged.

<p align="center">
  <img src="assets/manager.png" width="800" alt="RenormTerm Manager showing the Packages inventory">
</p>

The Manager uses a compact left navigation, a padded content area and a
context-sensitive action bar. On narrow terminals the navigation becomes a
single tab row and the content becomes a single-column list/detail view.

The Manager has four pages:

- **Overview** separates installation and Python Runtime summaries, storage
  bars and attention items. Long paths and the full revision are available in
  a detail view.
- **Features** groups Language Support, Preview & Documents and Integrations.
  Language rows are collapsed by default and use three-state checkboxes;
  Enter expands one, Space enables or disables the whole language, and expanded
  Language Server, Formatter and Linter rows can be changed independently.
- **Packages** shows Package, Provider, Status and Version with a fixed table
  header. The Provider column is the configured Private or Shared provider;
  Status is Compatible, Incompatible, Uninstalled, Not checked or Activation
  pending. Open an item to see both providers independently with compatibility,
  version, path, provenance, ownership and the active execution binding. A
  compatible configured provider without a usable binding reports Activation
  pending; use Review and Apply to activate it. A compatible alternative exposes
  Switch to Shared or Switch to Private. Uninstall Package removes a
  RenormTerm-owned Private installation and shows the resulting feature and
  component availability. Python Runtime has its own Auto/Explicit selection.
- **Maintenance** is a concise menu for environment-wide work. Runtime Changes
  coordinates updates and plugin/Mason lock synchronization; Diagnostics
  reports runtime, ownership, validation and unfinished-transaction problems.
  Diagnostics also offers Validate All, which rechecks every discovered
  installation without changing configuration or providers.
  Find Duplicates opens the same package details as Packages. Clean Up separates
  disposable resources, inactive Private copies and unused Private packages.
  Disposable resources start selected; package copies never do. Uninstall
  reviews deployment removal and must be run from an external terminal.
  Cleanup protects in-use packages, pending transactions, unverifiable
  ownership evidence and all external Shared installations.

Switching to a smaller provisioning preset leaves previously installed private
packages in place. Remove a package explicitly in Dependencies, or select a
specific inactive/unused copy in Clean Up. Clean Up never updates, relocates or
removes external Shared software. Use **Recheck** in Diagnostics or
`renorm manage doctor --recheck` after changing an installation.

**Shared** uses a compatible user-owned tool outside the private runtime.
**Private** uses a pinned RenormTerm release or Mason package. Each package has
exactly one configured provider; runtime execution never falls back to the other
provider. A new Shared choice requires a compatible Shared installation before
Review, while Private requires a supported Private backend. Startup evaluates
and never changes an execution binding. Missing or incompatible optional
dependencies disable only their dependent feature or language component and
print one summary when a workspace is created; core dependency failures produce
an actionable startup error and open the standalone Manager. An existing binding
from the other provider reports Activation pending, not a silent switch.
Restoring a dependency recovers the feature after the next validation.

Validation is cached per installation, execution context and command. The cache
tracks executables, companion files, Private pins, Mason receipts and relevant
environment inputs. Inventory lists reuse cached evidence; use Recheck,
Validate All, Validate providers or Doctor to validate further candidates.
Corrupt or stale derived
status is ignored, a changed execution target is never silently substituted,
and unverified installations never authorize execution.

Package transactions with unclear evidence stay blocked and remain visible in
Diagnostics with their journal, token and backup paths; the Manager does not
offer an unverified automatic recovery.

Configuration changes are staged. Use the visible **Review & Apply** action or
press `a` to inspect a structured summary of enabled/disabled features, provider
changes, installs, removals and Python changes. The full install plan remains
available from the review page. Applying rechecks the configuration snapshot
and reconstructs the plan under the maintenance lock; if the plan changed, the
Manager asks for review again instead of applying a different plan. Simple
confirmations use a centered modal with a safe default. Configuration Apply
shows progress for the affected dependencies. Use `o` to see the full operation
output. Language component changes are bound when the workspace editor starts:
close and reopen existing workspaces to load them; detach and reconnect is not
enough. Preview feature gates are read on demand, so preview-only changes do
not require a workspace restart.

Use Up and Down to move, Enter to open or activate, and Space to toggle.
Use `1`–`4` for the primary pages, `i` for details, `r` to reload, `/` to
search, and `o` for the last operation output. Use Tab, Shift-Tab or the
overflow arrows to reach secondary tabs. In Packages, `p` opens the configured Provider.
Esc cancels local interactions or returns to navigation.
Use `q` to quit. Mouse clicks and the wheel also work.
`renorm manage --direct` runs the UI in the current terminal.

## File operations

Press Enter or `l` on a tree item to open a file or expand a directory.
Editable text files open in the editor; binary documents follow Preview
Settings. Press `e` to edit the source file, or view the read-only raw content
for a non-editable file. PDFs, images and directories keep their default open
behavior. Press `.` on a directory to browse inside it, Backspace to go up, or
`R` to return to the tree’s starting root. The tree restores its browsing location
and view when you reopen the project. The tree list stays in Normal mode.
Use Tab, Shift-Tab or Ctrl-a to select multiple items.

| Keys in the tree | Action |
| --- | --- |
| `a` / `A` | Create a file / folder in the selected directory or file’s parent. The workspace opens a new file. |
| `e` | Edit the source file, or view it as read-only text when it is not editable. |
| `F` / `P` | Temporarily widen the workspace tree / preview the selection. |
| `q` / Esc | Return focus to the editor. |
| `y` / `Y` | Copy the relative / absolute path. |
| Ctrl-y / `c` / `p` | Collect paths for Paste / copy files / paste files. |
| `r` / `m` | Rename / move the selection. A replacement prompts for confirmation. |
| `d` / `u` | Confirm a move to system Trash / undo the most recent deletion in this session. |

Right-click for actions such as **Browse Here**, **Move to Trash** and
**Undo Delete**. Every shortcut shown in the menu also works directly in the
tree list. **Edit** / **View as Text** uses `e`; **Preview as PDF** and
**Preview as Markdown** have no dedicated key. Menu keys are displayed as
Enter, Backspace and similar names. Check the path in the Trash confirmation.
The project root and its ancestors are protected. Repeated undo restores items
in reverse order and preserves anything already at the original path.

## Tabs and splits

File and terminal tabs share a tab bar. Use `b b` to search open tabs,
including background terminals, and `b h` or `b l` to cycle tabs in the
focused split. Drag tabs horizontally to reorder them. The order is restored
when you reopen the project.

Ordinary single-file opens from the tree or search start as one reusable
temporary file tab, shown in italics. Opening another eligible file replaces
that tab in place without moving it; the replaced temporary buffer is removed
only after the new file opens. Editing the file, double-clicking its tab, or
choosing **Keep Tab** makes it permanent. Tabs restore as permanent tabs.
`:IdeFileTabs persistent` disables temporary file tabs; `:IdeFileTabs preview`
restores the default. Switching to Persistent keeps an already-temporary tab
instead of closing it.

Long file names are cut in the middle so the extension stays visible. When
the bar is crowded, the active tab keeps more of its name and inactive tabs
shorten first; terminal type indicators are reserved before the name is
truncated.

Use `l r` to split right or `l b` to split below. Use
`l` followed by an arrow key to move focus. Focus moves within Neovim
first, then across outer panes. Use `b m` to move a tab to another split
or **Open in Split** from the tab menu to show a file in both.

Zellij draws a native frame around every tiled pane: the focused pane uses
the RenormTerm cyan accent and inactive panes use a low-contrast gray. The
same cue applies to terminals, the Neovim workspace, and preview panes. The
frame palette follows the Theme preference instead of guessing from the host
terminal; reopen an existing workspace after changing that setting.
Zellij 0.46 cannot hide the frame when only one pane is open, so a single
pane keeps its border as well. The Neovim pane is titled **Workspace**;
preview and terminal panes keep their document or terminal names. The terminal
window title is **<project folder> | Workspace**; standalone Projects, Browse
and Manager use **RenormTerm | Projects**, **RenormTerm | Browse** and
**RenormTerm | Manager**.

Use `b s` to save the current file or `b a` to save all modified files,
including hidden buffers. An unnamed file prompts for a path. Use `b c` to
close the focused item. Unsaved file tabs offer **Save**, **Discard** and
**Cancel**. Use `b ?` or right-click a tab for more actions.

Use `l c` to close a split and move its tabs, or `l o` to merge tabs into
the focused split. For editor commands such as `:q` and `:wq`, see
[Neovim command behavior](docs/architecture.md#neovim-command-behavior).

## Terminals

Use `t t` for a terminal tab, `t r` for a terminal to the right or `t b`
for one below. Terminals are ordinary Neovim terminals: they start at the
project root, can activate the Python interpreter selected with `c v`, use
Neovim's own scrollback and keep running while another tab is shown. Closing
the tab, typing `exit`, or closing the project ends them.

Use `t T` (or `:IdeTerminalPersistent`) when a shell or job must survive a
disconnect. Persistent terminals run under RenormTerm's private tmux server,
keep their identifier and history, and are restored when the project is
reopened. `b m` moves either kind of tab to another split.

Type icons are enabled by default: files use the bundled file-type icon set,
temporary terminals use a terminal icon, and persistent terminals use a
server icon. Run `:IdeTabIcons off` to use the text fallback (`[P]` for
persistent terminals). The preference is stored with RenormTerm's settings and
applies immediately and on future launches; `vim.g.renorm_tab_icons` in local
settings overrides it. Glyph rendering depends on your terminal client's font,
including over SSH; the text indicators remain fully functional without a Nerd
Font.

Selecting a live terminal tab starts input immediately. In a native terminal,
`Esc` leaves to Normal mode for scrolling and selection, and `i` resumes
input. In a persistent terminal, Ctrl-\ Ctrl-n does the same. `t h` enters
browsing for the focused terminal: native terminals show Neovim's scrollback,
persistent terminals open the terminal history view; `Esc` returns. Full-screen
programs such as Codex or OpenCode keep their own scrolling and mouse handling.

Use `b r` to rename a terminal. A manual name overrides the title reported by
the running program through OSC 0/2; submitting an empty name restores
automatic naming. Temporary terminal names are saved with the workspace layout.

Local workspaces use the host clipboard, including normal `"+y` and `"+p`.
Workspaces started over SSH use OSC 52 for writing, so `"+y` reaches the
terminal client's clipboard. OSC 52 reading is always disabled; use Cmd+V,
Ctrl+Shift+V, or the terminal's Paste action. In Visual mode, Cmd+C (macOS) and Ctrl+Shift+C (Linux) copy through
`"+y` when the client forwards the key. A Visual yank in the Lazygit window
returns to terminal input automatically. See
[clipboard behavior](docs/architecture.md#clipboard).

After an SSH drop, reconnect and open the same folder to return to the
running workspace. An explicit last-client **Close** saves the layout and
keeps persistent terminals running; reopening reconnects to them. Temporary
terminals are recreated as fresh shells in their saved positions. **Detach**
keeps both terminal types running.

Closing a project never asks a terminal-specific confirmation. Stop and Forget
confirm because they terminate persistent terminal processes. See
[persistent terminals](docs/architecture.md#terminal-types).

## Document previews

Editable text files, including HTML, RST, TeX, Org, RTF, CSV and Typst, open
for editing with Enter, double-click or file search. DOCX, PPTX, ODT, EPUB
and XLSX follow Preview Settings. PDFs and images open in their viewer when
the corresponding feature is enabled. Markdown preview works with the core
editor. Enable **PDF Preview**, **Image Preview**, **Typst Static Preview**,
**Typst Live Preview** and **Extended Document Preview** independently in
Manager. A shared package is installed once, and enabling one feature never
enables another.

Use `p s` to set only the default preview method. Search by extension or by
name, for example `docx`, Word, PowerPoint, Excel or Typst, then choose PDF,
Live PDF, Markdown or Disabled where available. Defaults follow the automatic
preview strategy: Markdown files default to Markdown, Typst to Live PDF, DOCX
and PPTX to PDF, and XLSX to Markdown. Preferences are global and written
atomically. `(default)` marks the automatic choice, selecting it clears the
override, and older saved Edit settings are treated as the automatic choice.
Restore all defaults asks for confirmation.

`P` and `:IdePreview [file]` use the saved preview method for the focused
file. Disabled stops this automatic `P` preview and the default open of binary
documents, but editable text still opens normally. Edit, View as Text, `p p`,
`p m`, `p l`, the context menu and the explicit `:IdePdfPreview`,
`:IdeLivePreview` or `:IdeMarkdownPreview` commands are not restricted.
`p p` does not open images; images use their automatic viewer.

`p p` always uses a non-live PDF viewer. A PDF opens with TermPDF. A Typst
document is compiled with the Typst CLI into a temporary PDF and opened with
TermPDF; this requires **Typst Static Preview** and does not need Tinymist or
Pandoc. Saving the source, or a Typst file imported below the same project
root, recompiles the static PDF without reopening the preview. `p l` opens the
Tinymist live preview and requires **Typst Live Preview**; it never falls back
to static compilation. With the Typst Language Server disabled, live preview
acquires Tinymist for the preview only and releases it when the last live
preview closes. Pandoc converts DOCX,
PPTX, ODT, EPUB, XLSX, HTML, RST, TeX, Org, RTF, CSV and Typst for Markdown and
PDF previews and needs **Extended Document Preview**. Typst Markdown conversion
needs a Pandoc build with its Typst reader. The original document is never
modified.

`p p`, `p m` and `p l` resolve the target from the focused pane: the selected
tree file, the current editor file, or the source file of the focused preview.
Previewing from the tree does not open the source in the editor. From an
existing preview, `Ctrl-r p p` / `Ctrl-r p m` / `Ctrl-r p l` opens the
requested viewer for the same source, including while Neovim is hidden with
`l n`. If no valid file is focused, RenormTerm asks you to select one instead
of using another buffer. Right-click a tree file for **Preview as PDF**,
**Preview as Markdown**, **Live Preview** or **Compile** when it applies.

New preview panes open to the right when space permits and below in narrow
layouts. A workspace keeps one reusable unpinned preview: opening a different
viewer replaces that pane in place, preserving its position and size. Existing
unpinned previews are updated only after the requested viewer starts; a failed
start keeps the previous preview. Pinning with `p P` (or `:IdePreviewPin`)
protects a preview from replacement and adds `⚑` to its title; pinning any
number of previews is allowed, and unpinning one while another unpinned
preview exists pins the other. The same viewer reopens by focusing its existing
pane and preserves its reading position. Converted files and extracted media
stay in the preview's private cache directory and are removed with its pane.
Different viewer modes of the same document are separate preview instances.
A successfully started preview of a temporary file tab keeps that file tab.

Typst Live Preview updates as you type and keeps the last valid rendering
after an error. See [local settings](docs/installation.md#local-settings) for
updates on save. Static and converted previews do not watch their source; close
the pane and open it again after changing the document. The read-only Markdown
pane supports scrolling, `/` search and refreshes when the source file is
saved.

When TermPDF supports the Control Socket, the live Typst preview also supports
source/PDF synchronization. Use `p j`, or left-click source text, to move the
PDF to the current source position. Click rendered PDF text or press `s` in
TermPDF to open the source at that position. Both directions keep keyboard
focus in the pane where the request started. Reverse navigation does not move
the PDF viewport, zoom, or native cursor. Synchronization pauses while the PDF
preview is fullscreen or the editor is hidden and resumes when the split layout
returns. An older TermPDF without Control Socket support keeps ordinary PDF
viewing; synchronization reports that it is unavailable instead of changing
the viewer.

Use `q` or `b c` to close the focused preview. In an image preview, Esc also
closes it. Use `+` or `=` to zoom in, `-` to zoom out, arrows to pan,
`0` to fit, `1` for original size, or `r` to reload. The mouse wheel also
zooms images.

Use `l n` to hide Neovim while previews are open and `Ctrl-r l n` in a
preview to restore it. This restores the editor to its original layout
position. Closing the last preview restores the editor automatically,
including its open files, unsaved edits and terminals.

Hide/Show Editor and Pane Zoom are mutually exclusive display modes. Entering
Hide/Show Editor exits outer fullscreen before hiding; entering Pane Zoom from
the hidden state restores the editor before zooming. Toggling either mode off
returns to the normal layout, and repeated `l Z` / `l n` combinations do not
leave the editor on the wrong side. The project bar shows **Editor Hidden · ln**
or **Pane Zoom · lZ** while active. Internal split zoom (`l z`) stays
independent and is shown as **Split Zoom · lz** in the tab bar.

Detach leaves preview processes and in-flight document conversions running.
Closing the Workspace releases preview processes, conversions and temporary files.
Close Project and Stop save the preview files, viewer types, and split order and direction. When
the project reopens, saved conversion previews are rebuilt from their original
documents. Markdown restores its scroll and cursor, the image viewer restores
zoom and pan, and TermPDF restores its reading position and zoom when
available. Missing files are skipped. Closing a preview removes its saved
entry. Forget clears the project's saved layout. A conversion failure shows a
notification and removes its temporary preview without opening a pane.

## Compilation

Use `c c`, `:IdeCompile [file]`, or the tree context menu to compile a Typst
document with the Typst CLI. Enable the **Compiler** component under Typst in
Language Support. Compilation is independent of every preview feature and does
not need Tinymist, TermPDF or Pandoc.

The PDF is written beside the source with the same name. If the source buffer
has unsaved changes, RenormTerm offers **Save and Compile** or **Cancel**.
RenormTerm asks before replacing an existing PDF, compiles to a temporary
sibling file, and replaces the destination only after success. A failed or
cancelled compilation leaves any previous PDF intact. RenormTerm does not open
a preview pane. Relative imports resolve from the document's Git root, or from
its directory when it is not in a repository.

## Git and GitHub

Enable **Git Integration** for Lazygit and **GitHub Integration** for
GitHub actions in Manager.

Open Lazygit with `g g`. Press uppercase `I` for **Apply Ignore Rules**.
Choose **View** to review ignored files or **Untrack (N)** to remove matching
tracked files from the Git index while keeping local copies. In the Files
panel, lowercase `i` acts on the selected file. **Move** between
`.gitignore` and `.git/info/exclude` is available for a literal rule
specific to that file.

Press uppercase `X` for GitHub actions. Over SSH, choose **Log In**, open
the device URL on your local machine and enter the displayed code. For a
repository with no remote, choose **Publish to GitHub** and pick **SSH** or
**HTTPS**. Review the account, name, branch, transport and visibility before
publishing. Visibility starts at **Private**, and a pending publication keeps
its recorded transport.

Publishing pushes the current committed branch and sets its upstream.
**HTTPS** uses GitHub CLI credentials for that publish only; it does not change
your Git credential configuration, so configure credentials for normal Push
and Pull separately. **SSH** uses your SSH configuration. Use normal Push and
Pull afterward. If GitHub created the repository but the push failed, reopen
**Publish to GitHub** with the same account and target. The menu also has pull
request actions, URLs and account controls.

**Open Repository** resolves the GitHub URL from the Git remotes without
requiring GitHub CLI authentication. Over SSH, clicking a repository or pull
request URL, or pressing `Ctrl+O`, copies it to the client clipboard instead
of opening a browser on the workspace host. Visual copy remains available.

## Project management

Use `w b` (**Browse**) to browse directories. Press `.` to enter the
highlighted directory and `o` to open the directory you are browsing.
Use `w p` (**Switch Project**) to search and switch with Enter. Esc cancels either
picker. In Browse, `Q` also cancels. Switching uses the same SSH connection.
Run `renorm projects` or `rp` from a shell for the same project picker, or
`renorm browse [path]` / `rb [path]` for the file browser.

Use `w d` (**Detach**) to disconnect and keep the Workspace running, including
unsaved buffers, Terminal, Preview and tasks. Use Ctrl-r or enabled F8 from
the connection you want to detach when sharing a Workspace. Space can detach
when there is one verified client. Use `w c` (**Close Project**) to close your
client and, when it is the last, close the Workspace and preserve running
tasks and recovery data.

| Command | Result |
| --- | --- |
| `renorm projects` / `rp` | Search and open a project. |
| `renorm ls` | List live workspaces and projects with persistent terminals. |
| `renorm ls -a` / `renorm ls --all` | List all retained projects. |
| `renorm close [path]` | Close this client, or close a project with no clients. The last explicit Close saves the layout. |
| `renorm stop [path]` | Terminate persistent terminals after confirmation and remove their records. Keep the file layout. |
| `renorm forget [path]` | Terminate persistent terminals after confirmation and remove project records when safe. Keep project files. |

Omitting the path uses the current directory. Unmanaged or unverifiable
external processes may continue running after Stop or Forget. See
[project status and resources](docs/architecture.md#project-status-and-resources)
for status labels and confirmation behavior.

## Renorm Browser

Run `renorm browse` in Bash or zsh to browse the current directory, or
`renorm browse ~/projects` to start elsewhere. `rb` is the equivalent shell
shortcut. With shell integration loaded, both change the calling shell’s
directory. Without it, `renorm browse` prints the selected directory and
explains that `rb` is needed to change directory. Use Enter to open or
expand an item and `.` on a directory to browse inside it. Press `q` to
return to the shell in the directory you are browsing, `o` to open it as a
project, or `Q` or Esc to cancel.

The browser shares the [file operations](#file-operations) for creating,
moving, copying and trashing items. A new file is revealed in the browser.
Relative move and rename paths use the browser’s starting directory. The
workspace tree resolves them from the project root. Previews are available
in the workspace tree. The standalone browser opens regular text files.

## Shortcut reference

Use the listed sequences after **Space** in Neovim Normal mode or **Ctrl-r**
in the workspace. Esc cancels the prefix. Press Ctrl-r twice to send a
literal Ctrl-r. Set `RENORM_WORKSPACE_PREFIX=F8` before connecting to enable
F8 as a prefix, with double-F8 passthrough.

<!-- shortcuts:start -->
| Keys after prefix | Action | Context |
| --- | --- | --- |
| `e` | Toggle File Tree |  |
| `f f` | Find Files |  |
| `f g` | Search File Contents |  |
| `p p` | PDF Preview | Saved file |
| `p m` | Markdown Preview | Saved document |
| `p l` | Live Preview | Typst document |
| `p j` | Jump to PDF | Typst live preview |
| `p P` | Pin/Unpin Preview | Focused or selected preview |
| `p s` | Preview Settings |  |
| `g g` | Open Git Panel | Git repository |
| `c c` | Compile File | Typst document |
| `c f` | Format File | File buffer |
| `c v` | Select Python Interpreter | Python buffer |
| `c d` | Show Diagnostics | File buffer |
| `m` | Manage |  |
| `,` | Settings |  |
| `?` | Keyboard Shortcuts |  |
| `t t` | New Terminal Tab | Editor workspace |
| `t r` | New Terminal to the Right | Editor workspace |
| `t b` | New Terminal Below | Editor workspace |
| `t T` | New Persistent Terminal Tab | Editor workspace |
| `t h` | Terminal History | Focused terminal |
| `l r` | Split Right | Editor workspace |
| `l b` | Split Below | Editor workspace |
| `l h` / `l Left` | Focus Left |  |
| `l j` / `l Down` | Focus Down |  |
| `l k` / `l Up` | Focus Up |  |
| `l l` / `l Right` | Focus Right |  |
| `l z` | Zoom Split | Focused split |
| `l n` | Hide/Show Editor | Preview open |
| `l Z` | Zoom Pane | Focused pane |
| `l c` | Close Split and Move Its Tabs | Focused split |
| `l o` | Keep Only This Split and Merge Tabs | Focused split |
| `l s` | Resize Split | Focused split |
| `l S` | Resize Pane | Focused pane |
| `b b` | Switch Tab | Editor workspace |
| `b h` / `b Left` | Previous Tab | Editor workspace |
| `b l` / `b Right` | Next Tab | Editor workspace |
| `b p` | Move Tab Left |  |
| `b n` | Move Tab Right |  |
| `b m` | Move Tab to Split | File or terminal tab |
| `b r` | Rename Terminal Tab | Focused terminal |
| `b s` | Save Current File | File buffer |
| `b a` | Save All Modified Files | Editor workspace |
| `b c` | Close Focused Item | File tab, terminal tab, or preview pane |
| `b ?` | Tab Actions | File or terminal tab |
| `w b` | Browse | Project |
| `w p` | Switch Project | Project |
| `w d` | Detach | Project |
| `w c` | Close Project | Project |
<!-- shortcuts:end -->

Use `Space ?` or `:IdeHelp` for the in-editor reference. With a language
server attached, use `gd` for definition, `grr` for references and `grn`
for rename. See [file operations](#file-operations), [persistent terminals](#persistent-terminals)
and [document previews](#document-previews) for their local keys.

## Routine maintenance

| Command | Use it to |
| --- | --- |
| `renorm manage` | Open RenormTerm Manager. Use `--direct` to keep it in the current terminal. |
| `renorm settings` | Open RenormTerm Settings. |
| `renorm manage upgrade --dry-run` | Review an Application Upgrade. Add `--version VERSION` to choose a release. The private runtime is reused for application-only changes. |
| `renorm manage rollback --dry-run` | Review switching back to the previous successful managed application. |
| `renorm manage update --dry-run` | Refresh installed, provisioned runtime dependencies without changing application code. In a checkout, commit local changes first. Add `--only NAME` to refresh a reviewed subset. |
| `renorm manage doctor` | Check tool paths, versions, ownership and compatibility. Add `--full` for isolated functional checks. |
| `renorm manage deps` | Inspect shared/private sources, duplicates, unused private tools and Mason ownership. Add `--json` for scripts. |
| `renorm manage python` | Show discovered interpreters, compatibility, stability and the effective runtime. Use `--set auto\|PATH` to persist a selection. |
| `renorm manage install --package NAME` | Install or repair one Private package without changing feature activation. |
| `renorm manage install --prune-unused-private` | Remove unrecorded RenormTerm-owned private releases and managed Mason packages after activity checks. |
| `renorm manage clean --dry-run` | Review disposable resources, inactive Private copies and unused Private packages. `renorm manage clean` removes disposable resources; package copies require `--select PATH`. |
| `renorm manage clean --remove-mason NAME` | Explicitly remove one managed Mason package after confirming it is unused. Manual or unverifiable packages are never removed. |
| `renorm manage uninstall --dry-run` | Review removable categories. Recovery data, user configuration and ownership records are kept by default. Save work and stop projects first. |
| `renorm manage graphics-check` | Check terminal graphics support. On macOS, open a preview inside the workspace instead. |
| `renorm manage test-reap` | Test session cleanup. Add `--dry-run` to review without removing sessions. |

For a checkout deployment, rerun its installer if you move the checkout.
Managed releases upgrade with `renorm manage upgrade`. See
[Installation](docs/installation.md) for upgrades and removal,
[Architecture](docs/architecture.md) for workspace and recovery behavior,
[Development](docs/development.md) for tests and shortcut maintenance, and
[Troubleshooting](docs/troubleshooting.md) for common failures.

## Acknowledgments

Developed with AI assistance from OpenAI GPT and DeepSeek.

## License

RenormTerm's own code and documentation are available under the [MIT License](LICENSE).
See [Third-party notices](THIRD_PARTY_NOTICES.md) for the terms that apply to
the bundled Zellij popup and the software installed separately, including
credits to the maintainers of the tools and plugins RenormTerm builds on.
