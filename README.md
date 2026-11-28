# RenormTerm

A minimal, unified terminal workspace for scientific computing and development.

> Integrate out redundancy. Retain the essential degrees of freedom.

RenormTerm opens project folders over SSH. Zellij provides the project interface and reconnects after a drop. Neovim provides editing, the file tree, and a shared tab bar for files and terminals. A private tmux server keeps project terminals and jobs running independently of the interface. Lazygit handles repository operations. TermPDF reads PDF and typeset previews, and images use the same preview pane (timg on Linux and AppKit on macOS).

## Install and start

```bash
# From the checkout at any location
./bin/renorm install
renorm
```

RenormTerm targets Ubuntu 26.04 on x86-64 and macOS on Apple Silicon. Ubuntu workspaces require a user systemd manager and cgroup v2. The user manager must survive the last SSH logout for disconnected jobs to remain live. macOS uses private Zellij and tmux sessions with zsh and requires Python 3.12+. See [macOS deployment and checks](#macos-deployment-and-checks) for the initial shell setup.

The installer shows the tools it found, their versions and compatibility, and the proposed changes. It reuses compatible public tools and any suitable existing private copies.

| Command | How it handles missing dependencies |
| --- | --- |
| `./bin/renorm install --shared` | Preferred interactive mode. Uses APT or publishes an official release through `~/.local/bin`. |
| `./bin/renorm install --private` | Puts supported portable tools in RenormTerm’s private runtime. System tools such as tmux and timg still use APT. |
| `./bin/renorm install --manual` | Prints installation instructions and continues on a successful rerun. |

Use `--dry-run` to preview the plan and repeat `--dep NAME=shared|private|manual` to choose a strategy for individual tools. For example, `--dep lazygit=shared` switches from a private Lazygit to a shared one. Unattended installs that need to add dependencies require an explicit mode or a previously saved strategy. APT requires sudo authorization.

`deps/compatibility.json` lists the interface and minimum version requirements. `deps/tools.json` records the recommended downloads and SHA256 digests. A compatible user-installed version can be used with any mode. Neovim plugins, parsers, Mason language tools, and the bundled Zellij popup stay private. Existing project environments, repositories, and GPU tools are managed separately.

The links in `$XDG_CONFIG_HOME/renormterm` point into the checkout. Run the installer again if the checkout moves. `renorm` opens the current directory. `renorm <path>` opens the specified folder. Symlink aliases open the same project, and a Git subdirectory can be its own project. Use `renorm -- <path>` for folders named like CLI commands.

From Bash, `rb [path]` opens Renorm Browser, the standalone file browser. Omitting the path starts in the current directory. In the list, press `.` on a directory to make it the current browsing directory, `q` to change the parent shell to that directory, or `o` to open it as a project. `Q` and Escape cancel. Enter opens or expands the selected item using the usual browser behavior.

An existing installation picks up `rb` in new Bash shells. To refresh a running Bash shell in place, run `source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.bash"`. This removes the old `y` function if it came from the RenormTerm script.

## Keys

### Editing

In normal mode, press Space to show named groups, or Space ? to open the in-editor reference. `:IdeHelp` opens the same reference.

An empty workspace opens a welcome page beside the file tree. Its actions work with Enter or a click. Opening a file or terminal replaces the page, and closing the last tab brings it back. The top Zellij row shows the project root, using `~` for paths under your home directory and shortening long paths from the left. Existing layouts restore the main splits and the file tree’s browsing directory, visibility, width, expanded directories, selection, and scroll position. A file tree you close stays closed until you reopen it with Space e or Ctrl-r e.

Neovim also provides `gd` for definition, `grr` for references, and `grn` for rename.

### Workspace shortcuts

Use Space in Neovim Normal mode or Ctrl-r anywhere in the RenormTerm workspace, followed by the same sequence. Pause to see the available keys and their context. Esc cancels the prefix. Ctrl-r twice passes one Ctrl-r through. Set `RENORM_WORKSPACE_PREFIX=F8` before connecting to enable F8, including double-F8 passthrough. Shared Neovim sessions ask which connection to use when a Space action needs a target client.

<!-- shortcuts:start -->
| Keys after prefix | Action | Context |
| --- | --- | --- |
| `e` | Toggle file tree |  |
| `f f` | Find files |  |
| `s g` | Search file contents |  |
| `p p` | Open or focus document preview | Saved file or open preview |
| `g g` | Open Git panel | Git repository |
| `c f` | Format file | File buffer |
| `c v` | Select Python interpreter | Python buffer |
| `x x` | Show diagnostics | Main split |
| `?` | Keyboard shortcuts |  |
| `t t` | New terminal tab | Neovim workspace |
| `t r` | New terminal to the right | Neovim workspace |
| `t b` | New terminal below | Neovim workspace |
| `t u` | Terminal history | Focused terminal |
| `t p` | Toggle terminal Pin | Focused terminal |
| `l s` | Split side by side | Neovim workspace |
| `l v` | Split top to bottom | Neovim workspace |
| `l h` / `l Left` | Focus left |  |
| `l j` / `l Down` | Focus down |  |
| `l k` / `l Up` | Focus up |  |
| `l l` / `l Right` | Focus right |  |
| `l z` | Neovim zoom | Focused main split |
| `l Z` | Zellij fullscreen | Zellij pane |
| `l c` | Close split and move its tabs | Focused main split |
| `l o` | Keep only this split and merge tabs | Focused main split |
| `b b` | Switch Tab | Neovim workspace |
| `b n` | Next tab | Neovim workspace |
| `b p` | Previous tab | Neovim workspace |
| `b h` / `b Left` | Move tab left |  |
| `b l` / `b Right` | Move tab right |  |
| `b m` | Move tab to split | File or terminal tab |
| `b r` | Rename terminal tab | Focused terminal |
| `b s` | Save current file | File buffer |
| `b a` | Save all modified files | Neovim workspace |
| `b x` | Close focused file, terminal, or preview |  |
| `b ?` | Tab actions | File or terminal tab |
| `w o` | Open Folder | RenormTerm project |
| `w p` | Recent Projects | RenormTerm project |
| `w q` | Close Project | RenormTerm project |
| `w s` | Stop Project | RenormTerm project |
<!-- shortcuts:end -->

Layout arrow keys move focus inside Neovim first, then across Zellij panes. `l c` moves a split's tabs to a surviving split, and `l o` merges them into the focused split. `l z` zooms the editor split and `l Z` toggles Zellij fullscreen.

Files finds files on disk. Tabs manages open file and terminal tabs. `b n` and `b p` cycle the tabs in the focused editor split. Focus a preview pane with Layout direction keys and close it with `b x` or the viewer's `q`. In an image preview, use `+` or `=` to zoom in, `-` to zoom out, or scroll the mouse wheel. The arrow keys pan, `0` fits the image to the pane, `1` restores its original size, `r` reloads it, and `Esc` closes the preview.

`b s` saves the current file and asks for a path for an unnamed buffer. `b a` saves modified files across the workspace, including hidden buffers, and reports those that still need attention. Use `b ?` or right-click a tab for its actions. `b b` searches file and terminal tabs, including background terminals. `b m` moves a tab to another split. **Open in Split** shows the file in both splits. Drag a tab horizontally, or use `b h` and `b l`, to reorder the shared tab bar. The order is restored when you reopen the project. File tabs with unsaved changes offer Save, Discard, and Cancel. A terminal hidden to the background can be selected again from the tab bar.

In a RenormTerm editor split, `:q`, `:quit`, and `:close` close a split and move its tabs. The last editor split stays open even with `!` or with the file tree hidden. `:wq` writes first and closes the split only if the write succeeds and another editor split remains. `:only` merges the other editor splits and keeps the file tree as it was. `:bd` closes a file tab while keeping its split. Use `:bd!` to explicitly discard that file's changes. In the tree, `:q` and `:close` hide the sidebar. Use `:qa` to exit Neovim. Persistent terminal tasks continue running after that exit. These rules apply to individual commands entered at the Neovim prompt. Scripts and compound Ex commands use native execution.

### File tree

In the workspace tree and `rb` browser, use a or A, or the header buttons, to add a file or folder. Creation uses the selected directory or file's parent, with the tree's starting root as a fallback. The workspace opens a new file. The `rb` browser reveals it and stays open.

| Key in tree | Action |
| --- | --- |
| Enter / l | Open or expand the selected item |
| `.` / Backspace | Browse the selected directory / the browsing directory’s parent |
| `R` | Reset to the initial root |
| F / P | Temporarily widen the tree / preview |
| q / Esc | Return focus to the editor from the workspace tree |
| y / Y | Copy relative / absolute path |
| Ctrl-y / c / p | Collect file paths for Paste / copy files / paste files |
| r / m | Rename the selected item / move to a full path or move the selection |
| d | Confirm and move the highlighted item to system Trash |
| u | Undo the most recent deletion in this session |

Right-click a node for **Move to Trash** and **Undo Delete**. The deletion dialog shows the target path and starts on **Cancel**. Click a choice, use the arrow keys and Enter, or press Esc to cancel. The project root and its ancestors are protected. If system Trash fails, RenormTerm reports the error.

Press `u` repeatedly to restore items in reverse deletion order. Undo refreshes the file tree after restoring an item and keeps any file or directory already at the original path. **Undo Delete** is disabled when the session has no deletions to undo. Neovim's editor undo still uses `u`. Replacing an existing destination during a move or rename asks for confirmation. Relative paths use the project root in the workspace and the browser’s starting directory in `rb`.

The tree title shows the browsing directory relative to the project root. The tree restores a saved browsing directory if it still resolves inside the project. Use **Browse Here** and **Reset to Initial Root** in the context menu to change the tree view. Use `w o` or `w p` to switch projects. The current tree's browsing directory, Neovim's working directory, and each terminal's working directory can differ. Project file and content search, Git, and new terminals start from the project root.

New terminals open at the project root and can activate the interpreter selected in Neovim. Use `:IdeTerminalPin` in the current terminal tab to toggle whether it survives automatic reclamation. Use `:IdeTerminalRename` to name the tab. Closing a file with unsaved changes or a terminal with running or unknown tasks or Pin requires a decision. An idle, unpinned terminal closes directly.

Selecting a terminal tab starts input immediately. Use `Ctrl-\ Ctrl-n` to browse the current terminal buffer in Normal mode. A drag selects text, and Esc leaves Visual mode. Press `i` from Normal mode to resume input. When the running program leaves the mouse wheel to RenormTerm, scroll up to open the persistent tmux history. The **Terminal history** shortcut `t u` opens the same output and supports search and copy. Close it with `q` or Esc to return to the mode you entered from. Programs that enable mouse reporting receive their own events.

Shell commands, including Vim and Neovim, use the regular shell startup and configuration paths. If an older shell still loads RenormTerm's editor configuration, compare `printenv NVIM_APPNAME VIMRUNTIME NVIM_LOG_FILE` in that shell and in your SSH shell. After its work finishes, exit the affected shell and create a new terminal.

The top project bar shows Zellij's shortcut mode. Neovim shows `-- TERMINAL --` or `-- VISUAL --` on its command line.

## Apply ignore rules in Lazygit

Press **I** or choose **Apply Ignore Rules** from Lazygit's **?** menu. **View** opens a popup that lists tracked and untracked ignored files separately. **Untrack (N)** removes the matching tracked files from the index and keeps their local copies. Press Esc or choose **Cancel** to close the menu.

In the Files panel, press lowercase **i** on a file to add an ignore rule or untrack the file if it already matches one. **Move** appears when the matching rule is a literal path specific to that file and can be moved between `.gitignore` and `.git/info/exclude`. An unanchored basename such as `.nvimlog` can also match files in subdirectories, so the menu only offers **Untrack** and **Cancel** for that rule.

## GitHub in Lazygit

Open Lazygit with Space g g or Ctrl-r g g. Press **G** for the GitHub menu or find it in **?**. For a repository with no remote, choose **Publish to GitHub**. The editable name starts with the current Git repository's directory name, including when Lazygit is open in a nested repository. Visibility defaults to **Private**. Review the active GitHub.com account, repository, visibility and branch before choosing Publish.

Publish sends the current committed branch and sets its upstream. Use Lazygit's regular Push and Pull afterward. If a repository was created but the push failed, reopen **Publish to GitHub** with the same account and target to resume. The menu also provides repository and pull request URLs, PR creation, authentication status, and GitHub CLI account management.

On SSH, choose **Log In**, open the device URL on your local machine, and enter the displayed one-time code. Account switching and logout use GitHub CLI's saved accounts. Install or update RenormTerm to pick up GitHub CLI through the usual dependency installer, and use `renorm doctor` to check the executable.

## Manage projects

| Command | Behavior |
| --- | --- |
| `renorm [path]` | Open, restore, or connect to the folder's project |
| `renorm ls` | Summarize projects with busy or unknown terminals |
| `renorm ls -a`, `renorm la` | List all retained projects |
| `renorm close [path]` | Close the current client or close a project with no clients |
| `renorm stop [path]` | Confirm and stop the project for all clients. Keep only its file layout |
| `renorm forget [path]` | Confirm, stop the project, and remove its recovery records |

Omitting the path uses the current directory. The project lists support `--format table` and `--format tsv`. Use the IDE's terminal history action for a retained shell.

The project status shows **Attached** with clients, **Detached** with a running UI and no clients, **Closed** after closing the UI while retaining recovery, and **Stopped** after stopping it. **Unknown** means the UI or its clients could not be verified. Terminal status describes the observed local terminal. **IDLE** means the shell is at a verified prompt, **BUSY** means terminal work was detected, **UNKNOWN** means the state could not be verified, and **Saved** denotes terminal recovery data.

**Close** leaves other clients in the project. The last explicit Close saves file and terminal tabs, splits, and focus. Close may release idle, unpinned terminals through the platform's supported exit mechanism. Reopening reconnects to live terminals and recreates released shells in their saved positions. **Stop** closes the UI and stops terminals where supported. **Forget** also removes project recovery data and caches once no terminal recovery needs retaining. All three operations preserve the project directory and user files. Modified buffers offer Save, Discard, and Cancel when the editor needs to close. Stop and Forget always ask for explicit confirmation. RenormTerm confirmations start on No or Cancel. Move between choices with arrows, Tab, Shift-Tab, or a click. Enter executes the selected choice, the displayed letter executes its choice, and Esc cancels.

**Open Folder** browses from the current project. It lists directories. Press `.` to enter the highlighted directory and `o` to open the current browsing directory. `Q` or Esc cancels. **Recent Projects** searches the ten most recent projects and any additional projects with BUSY or UNKNOWN tasks. Arrow keys and clicks change the selection. Enter switches projects, and Escape cancels. A switch closes the originating client and reuses the same SSH connection. When a shared shell cannot identify the originating client, use Ctrl-r w o or Ctrl-r w p from the client that should switch.

An unexpected SSH disconnect retains the running editor, unsaved buffers, shells, and tasks for reconnection. A forwarded agent socket can expire with the originating SSH connection. Recreated shells use the current connection, or the most recent live connection for a shared editor, and restore the saved directory and an available Conda or virtualenv. The terminal history view keeps up to 10,000 lines. An explicit Close can release an idle shell with text still in the Readline buffer. Unsubmitted input is not guaranteed to return. Use Pin for drafts, special temporary shell state, or workloads tracked by an external scheduler or host. On Ubuntu, scope ownership covers local processes that remain in the managed scope, including disowned children. External processes with no detectable association are outside task detection and project Stop.

Curses dialogs default to a dark palette. Set `RENORM_MENU_THEME=light` or put `light` in `${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/menu-theme` for a light palette.

### Verify automatic terminal reclamation

Run these checks on the target Ubuntu host with the installed runtime, a working user systemd manager, and cgroup v2.

```bash
python3 tests/project-unit.py
bash tests/workspace-ui.sh
python3 tests/project-host.py --record
renorm doctor
```

The host test creates isolated projects, sockets, PTYs, and systemd scopes. It checks client isolation, disconnect and recovery, process classification, final terminal output, and thaw after worker death or timeout. It writes the current host's verification record only when every check passes. Omit `--record` to run the tests without enabling reclamation for the deployment. If a check fails or the runtime no longer matches the verification, Close retains the shells, and `doctor` reports why.

The automatic collector freezes and verifies each idle shell before ending that shell by PID handle. The systemd worker has a runtime limit and an independent cleanup command that thaws on exit. Explicit Stop and terminal close recheck risk at commit time. A verified idle shell has its input blocked and is frozen while its process identity is rechecked before signalling. The systemd worker releases input and thaws any remaining scopes on exit, including on releases that refuse to stop frozen scopes.

For client acceptance, use two real SSH clients on one project. Check that opening via a symlink reuses the editor, switch one client with Ctrl-r w o, and cancel Ctrl-r w p after using the arrows and search. Verify that popup opening, resize, cancellation, and disconnect leave the other client in its original view. Reconnect with an unsaved buffer and exercise Ctrl-r w s with an idle project and with two clients. On Mac and iPad, check mouse, external keyboard keys, F8, resize or rotation, and graphics previews.

For these interaction changes, run `python3 tests/project-host.py` on Ubuntu without `--record`. In a Mac SSH session, repeat the last-client Close through Space and Ctrl-r, reopen to check the terminal history, and try plain click, drag, wheel, and native mode switching in a shell and in a mouse-enabled TUI. Check the GitHub device URL and account actions using an authorized account. Run real Publish only in an explicitly approved disposable repository, then verify visibility, branch, upstream and native Push/Pull.

## Previews

Space p p opens or focuses a Typst, PDF or image preview. Opening the same file again keeps its position and zoom. Opening a different file uses the existing preview split. The first preview opens beside the editor in wide windows and below it in narrow windows. Use `q` or `b x` to close it. In PDF and Typst previews, TermPDF uses `Esc` to dismiss its search and other viewer modes. Typst PDF previews debounce typing and keep the last good rendering after errors. Markdown renders live in the Neovim buffer. Add a user-local `$XDG_CONFIG_HOME/renormterm/local.lua` to set `vim.g.renorm_typst_save_only = true`. XDG defaults apply if the variables are unset.

## Maintain and move

- `renorm doctor` shows the selected tools, paths, versions, compatibility and ownership. Use `--full` to run isolated functional checks and verify the editor runtime.
- Review and commit lock or configuration changes before `renorm update`. The command does not pull, reset or stash the checkout. It rechecks dependencies, keeps compatible selections and their saved installation strategies, and verifies the private runtime before swapping it in. Use `renorm install` to repair shared dependencies or change a strategy. Configuration itself follows the checked-out Git files. To roll back configuration, save any local edits, switch to the intended Git revision and run the installer there.
- `renorm clean --dry-run` lists disposable RenormTerm runtime items. Run without the flag to remove them.
- Save work and stop projects before `renorm uninstall`. Preview its scope with `--dry-run`. Uninstall asks before deleting saved recovery records. For scripts, `--confirm-remove-recovery` approves that deletion while retaining the checks for live sessions and tasks. Uninstall keeps the checkout, user overrides, shared software and shared ownership records by default. It removes an unchanged Bash hook recorded by the installer. If you added an integration line yourself, including the zsh example below, remove it from your shell configuration yourself. Older installations without a hook record also require manual review. Run `renorm uninstall --dry-run --remove-shared NAME` to preview optional removal of recorded shared additions. Repeat `--remove-shared` as needed. APT removals are simulated and checked for reverse dependencies. Scripts use `--confirm-remove-shared` to approve the optional removal. Shared releases remain directly runnable after default uninstall. Recorded Homebrew additions stay installed and can be inspected separately with Homebrew.
- Existing managed terminals and their task scopes are reused during migration. Legacy outer shell panes remain live. Save work and exit those shells when safe before closing the last project client. Old editor recovery files remain available for manual recovery if their contents could not be imported as static layout data.
- `./bin/renorm install --pilot` leaves Bash startup unchanged. RenormTerm shells still provide `rb`. The `--local` flag uses a pre-provisioned RenormTerm runtime for offline migration checks.

## SSH graphics and known limits

Graphics checks use disposable Zellij and XDG directories. Exit with Ctrl-r w q or close the client to release the test resources. Run `renorm test-reap --dry-run` to inspect abandoned runs, then `renorm test-reap` to remove them. Active tests are skipped.

Use `renorm graphics-check` from the SSH shell to try PDF and Kitty image previews. Ghostty and VVTerm can use the same keyboard prefixes. Stay inside one connection tab in VVTerm Free. Color and image support depend on the actual terminal and multiplexer connection; check both fullscreen and split panes, orientation changes, and reconnecting. A host reboot can restore saved editor state and layout but cannot revive a running computation. CUDA completion depends on the project's compile database and headers, and GPU tests require a working driver and device.

### Rebuild the native popup

The bundled `config/zellij/popup/renorm-popup.wasm` is built against the Zellij API recorded in its Cargo lockfile. When changing the popup source, rebuild the artifact from the Cargo lockfile on a development machine with the `wasm32-wasip1` target installed.

```bash
cargo build --locked --release --target wasm32-wasip1 --manifest-path config/zellij/popup/Cargo.toml
cp config/zellij/popup/target/wasm32-wasip1/release/renorm-popup.wasm config/zellij/popup/renorm-popup.wasm
```

### macOS deployment and checks

On Apple Silicon, run `./bin/renorm install --private --dry-run` from the
checkout to review dependencies, then rerun without `--dry-run` to install.
The installer uses Homebrew when tmux or utf8proc is missing. It keeps Zellij
in the private runtime.
If you already downloaded the locked release assets listed in `deps/tools.json`,
pass `--archives DIR` to reuse them with the same SHA-256 checks.
The installer uses the existing zsh configuration. To enable the commands in
ordinary interactive zsh sessions, source the following from your `.zshrc`:

```zsh
[[ -r "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh" ]] && source "${XDG_CONFIG_HOME:-$HOME/.config}/renormterm/shell/init.zsh"
```

Run `renorm [path]` for a workspace and `rb [path]` for the standalone browser.
On macOS, the last explicit Close requests normal exit from idle, unpinned zsh
shells. The shell verifies the prompt, pending input and jobs before accepting.
Reopening recreates released shells at their saved layout and directory, with
their saved interpreter environment. Pin and SSH disconnect preserve the live
shell. Shells already running from older releases gain cooperative exit after
they are started again.

Typing `exit` yourself removes that terminal's tab, history and layout entry.
Processes detached from a terminal are managed by macOS.

Stop and Forget close the UI, including when there are no terminals. They share
the same verified private tmux pane closure as explicit terminal close. Closing
a busy pane can interrupt its work. Unverified panes are retained and reported.
Detached processes can continue running. Background automatic reclamation
remains disabled on macOS.

After installation, use the deployed Python 3.12+ interpreter for the following
checks. The host test uses an independent runtime copy, private sockets and
temporary projects.

```bash
python3 -B tests/dependencies.py
python3 -B tests/project-unit.py
python3 -B tests/platform-contract.py
bash tests/workspace-ui.sh
python3 -B tests/project-darwin.py
```

For the separate multiplexer smoke test, run
`python3 -B tests/session-smoke.py --zellij /absolute/path/to/private/zellij`.
Pass `--ssh localhost` for a host with an existing trusted host key. To enter a
password for each SSH connection, add `--ssh-interactive` and run from a local
terminal. Use `--tmux-only` to run without Zellij.

Run the Ubuntu host regression from the candidate commit in a separate Git
worktree. Give the tests a copy of the installed editor runtime, since the
existing test harness links its runtime path to the provided directory. The copy
rebases internal symlinks and rejects links that escape the runtime. Keep the
current systemd user session and omit `--record` to preserve the deployed
verification receipt.

```bash
(
    set -e
    runtime="${XDG_DATA_HOME:-$HOME/.local/share}/renormterm/runtime"
    test -d "$runtime"
    systemctl --user show-environment >/dev/null
    test -r /sys/fs/cgroup/cgroup.controllers
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    mkdir -p "$tmp/data/renormterm" "$tmp/home"
    python3 -B tests/runtime_copy.py "$runtime" "$tmp/data/renormterm/runtime"
    export HOME="$tmp/home" XDG_DATA_HOME="$tmp/data"
    export XDG_CONFIG_HOME="$tmp/config" XDG_STATE_HOME="$tmp/state" XDG_CACHE_HOME="$tmp/cache"
    export RENORM_DATA="$XDG_DATA_HOME/renormterm/runtime"
    python3 -B tests/dependencies.py
    python3 -B tests/project-unit.py
    python3 -B tests/platform-contract.py
    bash tests/workspace-ui.sh
    python3 -B tests/project-host.py
)
```
