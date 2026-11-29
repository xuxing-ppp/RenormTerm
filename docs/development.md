# Development

[Back to README](../README.md)

Run commands from the checkout. Use Python 3.12 for the same dependency,
project and platform tests that [CI](../.github/workflows/platform.yml) runs on
Ubuntu x86-64 and Apple Silicon macOS.

```bash
python3 -B tests/dependencies.py
python3 -B tests/project-unit.py
python3 -B tests/platform-contract.py
```

## Update the shortcut reference

Edit [the shortcut registry](../config/shortcuts.json). Neovim and the Zellij
binding generator consume this registry. Regenerate the README table by
replacing the text between its existing markers with the output below.

```bash
PYTHONPATH=bin python3 -B -c 'from pathlib import Path; from renorm_keys import readme_table, registry; print(readme_table(registry(Path.cwd())))'
python3 -B tests/project-unit.py
```

The project unit test checks the table against the registry, including aliases
and context labels. Run `bash tests/workspace-ui.sh` with the installed editor
runtime for editor, workspace and browser changes.

## Rebuild the native popup

The bundled `config/zellij/popup/renorm-popup.wasm` uses the Zellij API
recorded in its Cargo lockfile. When changing the popup source, rebuild
with the `wasm32-wasip1` target installed.

```bash
cargo build --locked --release --target wasm32-wasip1 --manifest-path config/zellij/popup/Cargo.toml
cp config/zellij/popup/target/wasm32-wasip1/release/renorm-popup.wasm config/zellij/popup/renorm-popup.wasm
```

## macOS host and SSH checks

After installation, use the deployed Python 3.12+ interpreter for the following
checks. The host test uses an independent runtime copy, private sockets and
temporary projects.

```bash
bash tests/workspace-ui.sh
python3 -B tests/project-darwin.py
```

For the separate multiplexer smoke test, run
`python3 -B tests/session-smoke.py --zellij /absolute/path/to/private/zellij`.
Pass `--ssh localhost` for a host with an existing trusted host key. To enter a
password for each SSH connection, add `--ssh-interactive` and run from a local
terminal. Use `--tmux-only` to run without Zellij.

## Ubuntu host regression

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

## Verify automatic terminal reclamation

Run these checks on the target Ubuntu host with the installed runtime,
a working user systemd manager and cgroup v2.

```bash
python3 -B tests/project-unit.py
bash tests/workspace-ui.sh
python3 -B tests/project-host.py --record
renorm doctor
```

The host test creates isolated projects, sockets, PTYs and systemd scopes.
It checks client isolation, disconnect and recovery, process classification,
final terminal output, and thaw after worker death or timeout. With
`--record`, it writes the current host’s verification record only when
every check passes. Omit the flag for a test run that leaves the record
alone. See [terminal reclamation](architecture.md#terminal-reclamation)
for the safety checks and fallback.

## Interactive acceptance

- Use two real SSH clients on one project. Open via a symlink and verify
  that both clients share the editor. Switch one client with Ctrl-r w o.
  Open Ctrl-r w p, use arrows and search, then cancel. Check that popup
  opening, resize, cancellation and disconnect leave the other client’s
  view intact. Reconnect with an unsaved buffer and try Ctrl-r w s in an
  idle project and with two clients.
- On Mac and iPad, check mouse input, external keyboard keys, F8, resize
  or rotation and graphics previews. In a Mac SSH session, test last-client
  Close through Space and Ctrl-r, then reopen and check terminal history.
  Try click, drag, wheel and mode switching in a shell and a mouse-enabled TUI.
- For interaction changes on Ubuntu, use the [host regression](#ubuntu-host-regression).
- Check the GitHub device URL and account actions with an authorized
  account. Run real Publish only in an explicitly approved disposable
  repository. Verify visibility, branch, upstream and native Push/Pull.
