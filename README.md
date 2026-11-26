# RenormTerm

A minimal, unified terminal workspace for scientific computing and development.

> Integrate out redundancy. Retain the essential degrees of freedom.

RenormTerm runs on Ubuntu over one SSH connection. Zellij owns the workspace; Neovim owns editing, the file tree and search. Lazygit handles repository operations. TermPDF reads PDF and typeset previews, and timg displays images in the same preview pane.

## Install and start

```bash
# From the checkout at any location
./bin/renorm install
renorm
```

This release targets Ubuntu 26.04 on x86-64 and Neovim 0.11.6 or newer. Installation uses APT for missing system tools and the checked release and plugin locks for RenormTerm's user-space tools. Mason handles the language tools in `deps/mason.txt`. Installation may prompt for sudo to install missing Ubuntu packages. Existing Conda environments, project repositories, GPU drivers and CUDA Toolkit are managed separately.

The links in `$XDG_CONFIG_HOME/renormterm` point straight to `config/` in the checkout. Use `./bin/renorm install` again if the checkout moves. `renorm [directory]` starts or reattaches to the workspace for that directory. From a shell pane, `y [directory]` opens the same file tree. Press `.` on a directory to enter it, `q` to adopt the current directory, or Escape to cancel.

## Keys

In normal mode, press Space to show named groups, or Space ? to open the in-editor reference. `:IdeHelp` opens the same reference.

| Key | Action |
| --- | --- |
| Space e, F in tree, P in tree | Open file tree, toggle fullscreen, preview item |
| Space f f, Space s g | Find files or search contents in the current project |
| Space p p, Space g g | Preview or source control |
| Space p m | Toggle the live text preview alongside a Markdown file |
| Space c v, Space c f, Space x x | Python interpreter, format, diagnostics |
| Space t (also Space w t) | Open or return to the project shell |
| Space w s, Space w r | Save or restore the editor layout |
| gd, grr, grn | Definition, references, rename |
| Ctrl-g then h/j/k/l | Move between outer panes |
| Ctrl-g then s/v, z, t | Split right/down, fullscreen, open a shell |
| Ctrl-g then n/p, c, x, d | Next/previous tab, new tab, close pane, detach |
| Ctrl-g twice | Pass Ctrl-g to the foreground program |
| q in preview | Close the preview; r redraws an image |

The project shell opens at the project root and can activate the interpreter selected in Neovim. It uses a dedicated tab on narrow displays. Ctrl-g then v opens another ordinary shell directly below the current Zellij pane.

Use Ctrl-g then d to leave a running workspace and reattach later. Ctrl-g then x closes the focused pane. If the workspace has ended and Zellij shows `Waiting to run` on a restored editor pane, press Enter to start that editor.

Typst PDF previews debounce typing and keep the last good rendering after errors. Markdown PDF previews refresh on save. Space p m opens a live text preview of the unsaved Markdown buffer in Neovim. Add a user-local `$XDG_CONFIG_HOME/renormterm/local.lua` to set `vim.g.renorm_typst_save_only = true` or `vim.g.renorm_markdown_font`. XDG defaults apply if the variables are unset. Layout selection uses terminal width.

## Maintain and move

- `renorm doctor` checks component availability, configuration, parser installation, links and the last verified Git commit.
- Review and commit lock or configuration changes before `renorm update`. The command does not pull, reset or stash the checkout. It verifies candidate runtime dependencies before swapping them in. Configuration itself follows the checked-out Git files. To roll back configuration, save any local edits, switch to the intended Git revision and run the installer there.
- `renorm clean --dry-run` lists disposable RenormTerm runtime items. Run without the flag to remove them.
- Save work and end RenormTerm sessions before `renorm uninstall`. Preview its scope with `--dry-run`. It removes the recorded deployment and its data, leaving the checkout, user overrides, and shared system packages. Check a migration package for instructions to recover an older terminal environment.
- `./bin/renorm install --pilot` deploys without editing Bash startup; inside RenormTerm, its shell still provides `y`. The `--local` flag uses a pre-provisioned RenormTerm runtime for offline migration checks.

## SSH graphics and known limits

Use `renorm graphics-check` from the SSH shell to try PDF and Kitty image previews. Ghostty and VVTerm can use the same keyboard prefixes. Stay inside one connection tab in VVTerm Free. Color and image support depend on the actual terminal and multiplexer connection; check both fullscreen and split panes, orientation changes, and detach/reattach. A host reboot can restore saved editor state and layout but cannot revive a running computation. CUDA completion depends on the project's compile database and headers, and GPU tests require a working driver and device.
