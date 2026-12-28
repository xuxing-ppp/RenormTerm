<p align="center">
  <img src="assets/logo.svg" width="96" alt="RenormTerm logo">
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
  <a href="https://github.com/xuxing-ppp/RenormTerm/releases">Releases</a> ·
  <a href="docs/installation.md">Installation</a> ·
  <a href="docs/user-guide.md">User guide</a> ·
  <a href="LICENSE">MIT License</a>
</p>

![RenormTerm workspace with a compact file tree, Ising analysis source, terminal results and a rendered Typst report with equations and plots](assets/workspace.png)

RenormTerm brings Neovim, Zellij and optional development tools together in a
project-oriented terminal environment. Edit source code, run computations, read
documents and manage Git without leaving the terminal. Use the same workflow
locally or on a remote machine over SSH.

## Product Showcase

[![RenormTerm — Product Trailer](assets/trailer-cover.jpg)](https://youtu.be/-MK_2Rx9fEo)

<p align="center">
  <a href="https://youtu.be/-MK_2Rx9fEo">▶ Watch on YouTube</a> ·
  <a href="https://www.bilibili.com/video/BV11ymZz5Efc/">▶ 哔哩哔哩（中文版）</a>
</p>

## Features

| | |
| --- | --- |
| **Project workspace** | File tree, file and content search, editor tabs, split panes and saved layouts. |
| **Temporary and persistent terminals** | Temporary shell tabs for everyday work; optional persistent terminals for long-running jobs. |
| **Document previews** | Markdown, PDF, images, static and live Typst previews, and Pandoc document conversion with optional tools. |
| **Language tools** | Optional language servers, formatters, linters and Typst compilation. |
| **Git and GitHub** | Lazygit integration and optional GitHub workflows. |
| **Manager and Settings** | Configure language services and providers, inspect package status, review maintenance operations and tune appearance, editor, preview and workspace preferences. |

## Installation

| Platform | Target |
| --- | --- |
| Ubuntu | 26.04, x86-64; user systemd and cgroup v2 |
| macOS | Apple Silicon; Xcode Command Line Tools for native builds |

The launcher requires Python 3.11.4 or later with `tarfile` extraction filters.
The release bootstrap requires `curl` and a POSIX shell.

> [!IMPORTANT]
> Coming from v0.1.0, v0.2.0 or v0.2.1? Back up your files **before**
> uninstalling the old version. Follow the
> [reinstallation instructions](docs/installation.md#upgrading-from-earlier-releases)
> to install 0.3.0. The old upgrade command cannot make this switch.

See [what changed in 0.3.0](docs/releases/v0.3.0.md).

Review the install plan, then install the latest stable release:

```sh
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --dry-run
curl -fsSL https://raw.githubusercontent.com/xuxing-ppp/RenormTerm/main/install.sh \
  | sh -s -- --preset minimal
```

Use `--version VERSION` to choose a release and `--yes` for unattended
installation. Use `--preset recommended` for PDF and image previews, Lazygit
and persistent terminals, or `--preset full` for the complete catalog. Presets
provision packages; they do not turn features on or off.

The installer integrates with existing Bash and Zsh startup files (and creates
the default shell's startup file when needed). Open a new shell after
installing; use `--pilot` to skip external shell startup changes.

## Quick start

Open an existing project directory:

```sh
renorm ~/projects/example
```

Run `renorm` without a path to open the current directory. Use `rp` to switch
projects or `rb` to browse directories when shell integration is loaded.

Press **Space** in Neovim Normal mode or the workspace prefix in any pane,
then press the shortcut below. Examples use the default **Ctrl-r**. If you
choose F8 in **Settings → Workspace** and reconnect, use `F8 w d` to detach
and a single Ctrl-r to redo in Neovim.

| Keys after prefix | Action |
| --- | --- |
| `f f` / `f g` | Find files / search file contents |
| `e` | Toggle the file tree |
| `b s` | Save the current file |
| `t t` | Open a terminal tab |
| `t T` | Open a persistent terminal tab (requires tmux) |
| `l r` / `l b` | Split right / below |
| `p p` / `p m` / `p l` | PDF / Markdown / live Typst preview |
| `,` | Settings |
| `?` | Show all shortcuts |

### Workspaces and terminals

A workspace keeps editing, terminal and preview panes associated with the
project root. Temporary file tabs let you browse files without accumulating
tabs; editing a file or choosing **Keep Tab** makes its tab permanent.

Temporary terminals are ordinary Neovim terminals. Persistent terminals use an
optional tmux backend and reconnect to running jobs when the project is
reopened. **Detach** keeps the workspace running; closing the last client
explicitly saves its layout and ends temporary terminals while preserving
running persistent terminals.

![Persistent terminal continuing an Ising annealing monitor after detach and reconnect](assets/persistent-terminal.gif)

This persistent terminal workflow runs an Ising annealing monitor, detaches
with `Ctrl-r w d`, and checks the project with `renorm ls` while the computation
continues in the background. Reopening the project reconnects to the same
terminal, now further along in the same run.

See the [user guide](docs/user-guide.md) for project navigation, file
operations, tabs, terminal lifecycle and SSH behavior.

### Document previews

Open previews beside the editor without changing the source document. A
reusable unpinned preview is replaced by the next preview; pin a preview to keep
it open. Optional Typst live preview supports source/PDF navigation when the
installed viewer supports it.

![Typst live preview updating results after a source edit and moving to Results with Jump to PDF](assets/typst-preview.gif)

The Typst workflow edits the highlighted temperature in `report.typ` and shows
the result card updating in the integrated live preview. It then uses
**Jump to PDF** (`Ctrl-r p j`) to demonstrate source-to-preview synchronization
by moving the preview to the report's Results section.

With a compatible TermPDF build, live Typst preview supports bidirectional
synchronization:

- **Source → PDF:** Click source text or use `Ctrl-r p j`.
- **PDF → Source:** Click rendered PDF text or press `s` in the viewer.

Source-to-PDF navigation keeps keyboard focus in the editor. A successful
PDF-to-source jump focuses the editor and briefly highlights the source text.

Markdown preview is part of the core workspace. Other viewers and document
conversion require the corresponding optional packages. See
[Document previews](docs/user-guide.md#document-previews) for supported formats,
preview settings and controls.

## Manager and Settings

### Manager · Install and check tools

Run `renorm manage` in a terminal. You can use Manager even when the workspace
cannot start. Open **Packages** to check which installation each tool uses,
whether it is compatible and which version was found.

![Manager on Ubuntu showing the three main pages and the Core package list with Private Neovim and Shared system tools](assets/manager.png)

Use ↑/↓ or `1`–`3` to preview **Overview**, **Packages** and **Maintenance**.
Press Enter or click to open a page. In Packages use ←/→ or Tab to switch
sections. Esc returns to the menu.

Opening Manager or pressing `r` checks required tools in the background,
reusing valid results. **Not checked** means there is no current result.
Choose **Maintenance → Validate All** to recheck every discovered installation,
including unused tools and additional copies. Checking leaves your choice of
tools and installed software unchanged.

Overview lists problems with enabled features and suggests a provider change
when the configured provider is unavailable and the alternative is verified.
Provider and Python changes are staged and reviewed
before saving. Package details provide Install, Repair and Uninstall, while
Maintenance offers upgrades, cleanup and **Restore personal extensions**. Choose **Review upgrade**
to download and verify the latest stable GitHub release, or edit **Target** to
choose a version or local archive. **Use only trusted archives.** Even preview
runs the target's upgrade code after integrity checks. Confirm the plan to install it. Manager
does not schedule upgrades. Select cleanup items on the same page and choose
**Review cleanup** to confirm what will be removed.

Each managed package has exactly one configured provider:

| Provider | Responsibility |
| --- | --- |
| **Private** | RenormTerm installs tools and records their exact versions. |
| **Shared** | Compatible external tools installed and maintained by the user. |

Runtime execution uses only the configured provider. There is no automatic
cross-provider fallback. Optional features can remain enabled even when their
dependencies are unavailable. For ordinary Private language tools, a new installation takes
the current Mason registry version. Repair reuses the recorded version.
Tinymist stays pinned for Typst preview and navigation.

### Settings · Choose what starts automatically

Run `renorm settings` or press the workspace prefix followed by `,`.
Open **5 Languages** and press Enter on Python, for example, to control
Pyright and Ruff separately.

![Settings on macOS showing separate switches for the Python language server and automatic linting](assets/settings.png)

Press Space to toggle an available service across running workspaces. If a
workspace cannot be reached, reopen it to pick up the change. Turning off the
Typst language server leaves live preview running until the last preview closes.

Standalone Settings checks language tools in the background on open and on
`r`. Dimmed entries keep their preferences. Check missing tools in
**Manager → Packages**. Use **3 Preview** to choose how to open documents
and when to refresh them.

### Personal Neovim configuration

**Manager → Packages → Language Tools** lists the built-in choices.
You can [customize or replace ordinary
language servers](docs/installation.md#plugins-and-language-tools) in
`~/.config/renormterm/editor/tools.lua`. Tinymist is reserved for Typst preview
and navigation. Personal servers have their own startup settings.

Reopen the tree for file tree defaults, reconnect for the workspace
prefix, and restart the workspace for theme and shortcut hint delay changes.
Open **Editor → Plugin manager** for `:Lazy`. **Editor → Personal configuration**
also provides shortcuts to the files in your
[personal Neovim configuration](docs/installation.md#editor-configuration-layers).
It lives in `~/.config/renormterm/editor/` by default and survives upgrades.
To [set up another machine](docs/installation.md#moving-your-editor-to-another-machine),
bring your editor repository and use **Manager → Maintenance → Restore personal extensions**.

See [Installation and dependency management](docs/installation.md) for
provisioning, provider choices, validation, updates and removal.

## Shortcut reference

Use **Space** in Neovim Normal mode or the workspace prefix in any pane.
The default is **Ctrl-r**. Choose Ctrl-r, Ctrl-g, Ctrl-b or F8 under
**Settings → Workspace** and reconnect. Esc cancels the menu. Press the
active prefix twice to send it once. Choosing a different prefix frees
Ctrl-r for redo, register insertion and shell history. Set
`RENORM_WORKSPACE_PREFIX=F8` for an F8-only override on one connection. `Space ?` or `:IdeHelp` opens the in-editor
reference.

<details>
<summary>Complete workspace shortcut table</summary>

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
| `l S` | Pane Layout | Focused pane |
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

</details>

## Documentation

| Guide | Contents |
| --- | --- |
| [Installation](docs/installation.md) | Setup, upgrades, dependencies, recovery, replacing older releases and uninstall |
| [User guide](docs/user-guide.md) | Workspace, files, tabs, terminals, previews, Git, projects and preferences |
| [Troubleshooting](docs/troubleshooting.md) | Common problems and diagnostics |
| [Architecture](docs/architecture.md) | Runtime design, provider resolution and resource lifecycle |
| [Development](docs/development.md) | Local deployment, development and testing |

## Acknowledgments

Built on Neovim, Zellij and the open-source tools listed in the
[third-party notices](THIRD_PARTY_NOTICES.md). Developed with AI assistance from
OpenAI GPT and DeepSeek.

## License

RenormTerm is available under the [MIT License](LICENSE). See
[Third-party notices](THIRD_PARTY_NOTICES.md) for the licenses of bundled and
separately installed software.
