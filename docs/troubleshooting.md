# Troubleshooting

[Back to README](../README.md)

## A command or tool is missing

Run `renorm manage doctor` to see the selected executables, paths, versions,
compatibility and ownership. Use `renorm manage doctor --full` for isolated
functional checks and editor runtime verification. If `renorm` or `rb`
is missing from an interactive shell, check the platform’s
[shell setup](installation.md). Rerun the installer if a checkout deployment
moved; managed releases upgrade with `renorm manage upgrade`.

If Lazygit cannot use GitHub CLI, check its executable with `renorm manage doctor`.
Configure or repair a Private package from Manager Packages or with
`renorm manage install --package NAME`. Shared tools are installed and updated
outside RenormTerm; place a compatible installation in `PATH` and recheck. See
[dependency choices](installation.md#dependency-choices).

## A document preview fails

Check **Settings → Preview** and the tools in **Manager → Packages**. PDF Preview uses TermPDF. Typst Static
Preview uses the Typst CLI and TermPDF. Typst Live Preview uses Tinymist and
TermPDF. Extended Document Preview uses Pandoc 3.8.3 or newer with the `docx`,
`pptx`, `xlsx` and `typst` readers; converted PDF output also uses the Typst
CLI and TermPDF. The Typst Compiler component uses the Typst CLI and does not
require a preview feature.
`renorm manage doctor` reports the selected tools and compatibility.
A conversion failure notification removes the failed preview attempt; fix the
source document and try again. A failed refresh of an existing preview keeps
the previous valid rendering and reports the failure when you save again.
RenormTerm does not modify the source file. The same document can have
static/live PDF and Markdown previews, so close the specific pane before
retrying it. A failed `c c` compilation leaves the previous PDF in place and
reports the first error.

If `p j` or PDF-to-source navigation says synchronization is unavailable,
check that the selected TermPDF build advertises `--control-socket`. An older
or Shared viewer still provides ordinary PDF viewing. Blank areas and source
definitions may have no matching position. Try clicking visible text or
its source immediately. If a delayed jump moves you elsewhere, repeat the
desired jump.

## Clipboard read or `"+p` is unavailable

OSC 52 clipboard reading is intentionally disabled for security and
reliability. This applies to SSH and local OSC 52 fallback; a local native
clipboard provider keeps normal `"+p` behavior. Use Cmd+V (macOS),
Ctrl+Shift+V (Linux), or the terminal client's native Paste action instead
when OSC 52 is active. `"+p`, `"+P`, `"*p`, `"*P`, and
`:put +`/`:put *` do not read the client clipboard and do not fall back to
an internal register. They report that clipboard reading is unavailable
instead of waiting for a timeout.

Which-key and `:registers` remain safe: they show the system registers as
empty rather than sending an OSC 52 read. Ordinary `p`, `P`, and internal
registers continue to work normally.

Workspaces created by older RenormTerm versions that enabled Zellij clipboard
reads keep that server option until restarted. RenormTerm does not terminate
running tasks automatically; close and reopen each old workspace through the
normal workspace lifecycle when you want to revoke it. Do not kill the Zellij
server while tasks are running. New and restarted workspaces never enable
clipboard reading.

On a local Linux host without a native clipboard tool such as `wl-clipboard`
or `xclip`, Neovim may fall back to OSC 52 for writing. Reading remains
disabled; use the terminal's paste action.

## An old terminal uses the workspace’s editor configuration

Commands launched from a project shell normally use regular shell startup
and configuration paths. Compare `printenv NVIM_APPNAME VIMRUNTIME NVIM_LOG_FILE`
in the affected terminal and your SSH shell. When the terminal’s work
finishes, exit that shell and open a new one.

## An SSH connection drops

Reconnect to the same host and run `renorm` with the same project path.
Use `w d` to disconnect deliberately while keeping the Workspace running.
With multiple clients, use your workspace prefix before `w d` on the
connection you want to detach.
A forwarded agent socket can expire with the originating connection.
Recreated shells use the connection described in
[project resources](architecture.md#project-status-and-resources).

On Ubuntu, check `renorm manage doctor` for user systemd, cgroup and runtime
status. Persistent terminals remain alive across Close and Detach while the
host keeps the private tmux server running; ensure the user systemd manager
survives the last SSH logout. See [Ubuntu prerequisites](installation.md#ubuntu)
and [persistent terminals](architecture.md#terminal-types).

A reboot can restore saved editor state and layout. Running computations
end when the host reboots.

## Graphics previews over SSH

On Ubuntu, run `renorm manage graphics-check` from the SSH shell to try PDF and
Kitty image previews in disposable Zellij and XDG directories. Exit with
your prefix (default Ctrl-r) followed by `w c`, or close the client. To inspect abandoned runs,
use `renorm manage test-reap --dry-run`, then `renorm manage test-reap` to remove them.
Active tests are skipped. On macOS, open a
[preview inside the workspace](user-guide.md#document-previews).

Color and image support depend on the terminal and multiplexer connection.
Check fullscreen and split panes, orientation changes and reconnecting.
Ghostty and VVTerm can use the same keyboard prefixes. Stay inside one
connection tab in VVTerm Free.

## A local deployment does not pick up changes

Run `scripts/deploy-local.sh --dry-run` from the checkout first. The build
includes tracked files that are listed in `scripts/release-files.txt`; commit or
add new files and update that allowlist when needed. Editing a checkout does not
change a managed deployment until you deploy again. A first deployment, a
checkout migration and an Application Upgrade take different paths, which the
wrapper detects from the recorded deployment. If migration reports an active
workspace, close workspaces and persistent tasks before retrying.

## An upgrade or uninstall was interrupted

Rerun the same reviewed operation with the same artifact. Recovery uses the
durable installation transaction journal and deployment manifest to finish the
switch or restore the previous application, runtime, configuration and records
automatically. Do not delete links, version
directories or the Clean journal by hand. If the deployment entry point is gone after an
uninstall, run `renorm manage clean` from a trusted checkout or another copy
with the same HOME and XDG paths. See
[interrupted operations](installation.md#interrupted-operations-and-recovery).

## A release archive fails verification

Download the archive and its `.tar.gz.sha256` sidecar again, keeping both names
together. The bootstrap verifies the checksum, artifact identity, file hashes,
permissions and archive paths before executing anything. Do not bypass the
check when a download is truncated or a sidecar is missing.

## Old Artifact remains after upgrading from v0.2.0

The released v0.2.0 upgrade code may leave the replaced Application in
`~/.local/share/renormterm-app/versions/`, because it accepts only pristine old
directories. The new version does not clean it during ordinary `renorm` startup.
A later successful managed upgrade can reclaim it. To remove just that old
version now, run `renorm manage clean --dry-run` and copy the complete path
of the removable old version. Replace the example path in both commands.

```sh
renorm manage clean --dry-run --select "/absolute/path/to/old-version"
renorm manage clean --select "/absolute/path/to/old-version"
```

Omitting `--select` applies the default Clean selection, which can also
include caches and rotated logs.

Embedded in-artifact Zsh history is deleted with the old version. Unknown files,
modified files and unsafe paths remain blocked and reported; do not delete
version directories manually.

## Uninstall left empty application directories

Uninstall removes `renormterm-app/versions` and `renormterm-app` only when they
are empty, user-owned and contain no unknown files. Unlisted `.DS_Store`
metadata is removed when pruning those directories. Legacy Zsh history found
inside an obsolete or active Application is discarded with that Artifact; it is
not backed up. Normal Shell history in the user's stable `HISTFILE` location is
not part of the Application and is not removed or modified by Uninstall. A
retained version is reported with the reason; unknown content, modified files
and unsafe paths are deliberately kept. Inspect the reported path before
removing it manually.

## Upgrade reports incompatible RenormTerm data

RenormTerm rejects existing data in an older format instead of modifying or
converting it. Save work, stop all workspaces and persistent terminals, and
follow [Upgrading from v0.1.0](installation.md#upgrading-from-v010). Follow the
[upgrade from v0.1.0](installation.md#upgrading-from-v010) steps to move or
remove incompatible records before installing the current release. Do not
delete entire XDG configuration, state or data directories.

## CUDA completion and GPU tests

CUDA completion depends on the project's compile database and headers.
GPU tests require a working driver and device.
