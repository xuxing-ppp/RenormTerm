# Architecture

[Back to README](../README.md)

## Workspace components

| Component | Role |
| --- | --- |
| Zellij | Hosts the project interface and its clients, including preview panes and project menus. |
| Neovim | Hosts editing, the file tree, splits and the shared file and terminal tab bar. |
| Private tmux server | Keeps project shells, local jobs and terminal history independent of the editor UI. |
| Lazygit and GitHub CLI | Handle repository operations and GitHub account, publishing and pull request actions. |
| TermPDF and image backends | Display PDF and typeset Typst output. Images use timg on Ubuntu and AppKit on macOS. |
| Pandoc | Converts documents and Pandoc-readable text to Markdown or Typst PDF for preview. |

## Document conversion

DOCX, PPTX, ODT and EPUB default to PDF; XLSX defaults to Markdown. HTML,
RST, TeX, Org, RTF and CSV stay edit-only until previewed explicitly. Typst
keeps its native Tinymist PDF preview; `p m` and `:IdeMarkdownPreview` convert
it with Pandoc when the installed Pandoc lists the Typst reader. `p p` always
selects the native PDF viewer for Typst. Preview settings only change the
automatic preview method for binary documents and `P`; editable text always
opens for editing and explicit preview commands ignore the settings. Legacy
Edit overrides are treated as the automatic preview choice. The user-level
setting file is written atomically under Neovim's state directory so separate
workspaces do not drop each other's changes.

A preview request resolves its target from the focused tree selection, the
current editor file, or the source path recorded for the focused preview pane.
A converted preview keeps its identity as the original file path plus the
viewer type. Pandoc writes the converted document and extracted media into that
preview's private instance directory; Typst compiles PDF output with that
directory as its root. Closing the preview, Close Project and Stop remove the
directory. Restoring a saved preview runs the conversion again. Conversion
failures show a notification, remove the temporary directory and do not open a
pane. Images remain on their automatic viewer; `p p` is PDF Preview only.

Project identity follows the resolved folder. Symlink aliases reuse the
same project. A Git subdirectory can be its own project. Use
`renorm -- <path>` for a folder named like a CLI command.

The project bar abbreviates home paths with `~` and shortens long paths
from the left. It also shows Zellij shortcut modes. Neovim shows its
terminal and visual modes on the command line.

Each client has its own view. When a Space action needs a target client,
a shared Neovim session asks which connection to use. To switch projects
from a specific client, use Ctrl-r followed by `w o` or `w p`. The
switch closes the originating client and reuses the SSH connection.
Recent Projects includes the ten most recent projects and additional
projects with BUSY or UNKNOWN tasks.

## Project status and recovery

| Project status | Meaning |
| --- | --- |
| Attached | The UI has connected clients. |
| Detached | The UI is running with no clients. |
| Closed | The UI has closed and recovery is retained. |
| Stopped | The project was stopped. |
| Unknown | The UI or its clients could not be verified. |

Project lists accept `--format table` or `--format tsv`. Terminal status
describes observed local work. **IDLE** indicates a verified prompt,
**BUSY** indicates detected work, **UNKNOWN** indicates an unverified
state and **Saved** indicates terminal recovery data.

The last explicit Close saves file and terminal tabs, splits and focus.
The tree restores visibility, width, expanded directories, selection and
scroll position. Its saved browsing directory must still resolve inside
the project. The tree, Neovim and each terminal may have different working
directories.

An unexpected SSH disconnect leaves the editor, unsaved buffers, shells
and tasks running, subject to the host’s [logout requirements](installation.md#ubuntu).
Recreated shells use the current connection, or the most recent live
connection in a shared editor, and restore the saved directory and an
available Conda or virtualenv. The terminal history view keeps up to
10,000 lines. A mouse-wheel scroll can open that history when the running
program leaves mouse events to RenormTerm. Programs with mouse reporting
receive their own events.

When the editor needs to close, modified buffers offer **Save**,
**Discard** and **Cancel**. Stop and Forget require explicit confirmation.
Confirmations start on **No** or **Cancel**. Use arrows, Tab, Shift-Tab
or a click to select a choice, then Enter to execute it. A displayed
choice letter executes that choice directly. Esc cancels.

## Terminal reclamation

On Ubuntu, [host verification](development.md#verify-automatic-terminal-reclamation)
enables automatic reclamation for the verified runtime. If verification
fails or becomes stale, Close retains the shells and `renorm doctor`
reports why. An explicit Close can release a verified idle shell with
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

On macOS, the last explicit Close requests normal exit from unpinned
zsh shells. A shell accepts only after checking the prompt, pending input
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
