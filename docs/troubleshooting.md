# Troubleshooting

[Back to README](../README.md)

## A command or tool is missing

Run `renorm manage doctor` to see the selected executables, paths, versions,
compatibility and ownership. Use `renorm manage doctor --full` for isolated
functional checks and editor runtime verification. If `renorm` or `rb`
is missing from an interactive shell, check the platform’s
[shell setup](installation.md). Rerun the installer if the checkout moved.

If Lazygit cannot use GitHub CLI, check its executable with `renorm manage doctor`.
Use the [dependency installer](installation.md#dependency-choices) to add
or repair it.

## A document preview fails

Check the relevant feature in Manager. PDF Preview uses TermPDF, and
live Typst Preview uses Tinymist and TermPDF. Extended Document Preview
uses Pandoc 3.8.3 or newer with the `docx`, `pptx`, `xlsx` and `typst`
readers. Converted PDF output also uses the Typst CLI and TermPDF.
`renorm manage doctor` reports the selected tools and compatibility.
A conversion failure notification removes the temporary preview; fix or
re-save the source document and open it again. RenormTerm does not modify the
source file. The same document can have PDF and Markdown previews, so close
the specific pane before retrying it.

## An old terminal uses the workspace’s editor configuration

Commands launched from a project shell normally use regular shell startup
and configuration paths. Compare `printenv NVIM_APPNAME VIMRUNTIME NVIM_LOG_FILE`
in the affected terminal and your SSH shell. When the terminal’s work
finishes, exit that shell and open a new one.

## An SSH connection drops

Reconnect to the same host and run `renorm` with the same project path.
A forwarded agent socket can expire with the originating connection.
Recreated shells use the connection described in
[project recovery](architecture.md#project-status-and-recovery).

On Ubuntu, check `renorm manage doctor` if jobs disappear after the last SSH
logout or idle shells stay live after Close. It reports user systemd,
cgroup v2 and reclamation verification status. See [Ubuntu prerequisites](installation.md#ubuntu)
and [terminal reclamation](architecture.md#terminal-reclamation).

A reboot can restore saved editor state and layout. Running computations
end when the host reboots.

## Graphics previews over SSH

On Ubuntu, run `renorm manage graphics-check` from the SSH shell to try PDF and
Kitty image previews in disposable Zellij and XDG directories. Exit with
Ctrl-r followed by `w q`, or close the client. To inspect abandoned runs,
use `renorm manage test-reap --dry-run`, then `renorm manage test-reap` to remove them.
Active tests are skipped. On macOS, open a
[preview inside the workspace](../README.md#document-previews).

Color and image support depend on the terminal and multiplexer connection.
Check fullscreen and split panes, orientation changes and reconnecting.
Ghostty and VVTerm can use the same keyboard prefixes. Stay inside one
connection tab in VVTerm Free.

## CUDA completion and GPU tests

CUDA completion depends on the project’s compile database and headers.
GPU tests require a working driver and device.
