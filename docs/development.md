# Development

[Back to README](../README.md)

Run commands from the checkout. Use Python 3.11+ with `tarfile` extraction
filters. [CI](../.github/workflows/platform.yml) runs the configuration-v3,
private-records, project unit, platform contract, Settings, Manager and
execution plan tests on Ubuntu x86-64 and Apple Silicon macOS.
Python 3.12 is the recommended development interpreter.

```bash
python3 -B tests/activity.py
python3 -B tests/clean.py
python3 -B tests/configuration.py
python3 -B tests/configuration-v3.py
python3 -B tests/execution-plan.py
python3 -B tests/first-install.py
python3 -B tests/upgrade.py
python3 -B tests/upgrade-handoff.py
python3 -B tests/distribution.py
python3 -B tests/manager.py
python3 -B tests/private-records.py
python3 -B tests/private-maintenance.py
python3 -B tests/python-runtime.py
python3 -B tests/project-unit.py
python3 -B tests/platform-contract.py
python3 -B tests/settings.py
python3 -B tests/startup-lock.py
python3 -B tests/unicode-display.py
```

`tests/settings.py` covers the preference store, migration, preview catalog and
the Settings UI/PTY smoke test. `bash tests/user-config.sh` requires the
installed editor runtime and checks personal template creation, file and link
preservation, native Lua and filetype settings, pairing, unsaved buffers,
configuration errors, and maintenance and browser isolation.
`python3 -B tests/editor-extensions.py` uses local Git and Mason fixtures to
check isolated updates, restoration, conflicts, LSP attachment and terminal
activation. Put StyLua on PATH for the real formatting check.
`bash tests/markdownlint-config.sh` requires the editor runtime, Node.js
and markdownlint-cli2. It checks `--no-globs` diagnostic safety, workspace-root-only
configuration, and manual formatting behavior.

`tests/manager.py` covers the standalone Manager services, derived Overview and
Provider-review warnings, concurrent Managers, shared package/Clean review and
result flows, stale extra-installation confirmation, removed workspace-pane
surface and a real PTY no-Core/explicit-Python-fallback curses launch;
`tests/upgrade.py` also covers Manager archive verification, upgrade review
drift rejection and application through the shared transaction. The launcher
checks Python 3.11+ and critical runtime capabilities including curses,
`ctypes`, `fcntl`, archive/hash and `tarfile` extraction filters, so run it with
the same interpreter used for the other tests. `bin/renorm` is the thin
old-syntax entry; it resolves and re-executes a compatible interpreter before
loading `bin/renorm_app.py` and the rest of the application. Development tests
and `scripts/package_release.py` validate shipped Python sources against the
minimum supported grammar. Run it once with `umask 022` and once with `umask
077` when changing installed paths or file permissions.

Unicode grapheme segmentation and display widths are provided by the pure-Python
libraries vendored under `bin/vendor/`; their source, data and licenses ship with
the application, so no system display library is installed for development or
CI. The macOS host test, `tests/project-darwin.py`, also needs `pdftotext` from
Poppler to check PDF preview content. `tests/project-host.py` uses the same
helper for its preview checks. `pdftotext` is a test-only dependency for those
PDF content assertions; it is not required to run RenormTerm. `bash
tests/workspace-ui.sh` requires the installed editor runtime.

## Local deployment workflow

Use `scripts/deploy-local.sh` to run current source without making the checkout
the live application. It builds a local artifact from tracked, allowlisted
files, including uncommitted tracked modifications, verifies it, and deploys it.
First installation and checkout migration pass it to the checkout `install.sh`;
an existing managed deployment is handed to the active Application through
`renorm manage upgrade --archive`. The wrapper checks the deployment record,
ownership, public link and recorded application files before executing the
verified launcher directly. A journaled switch can use the recorded owner's
launcher for recovery. The temporary build directory is removed afterwards.

```bash
scripts/deploy-local.sh --dry-run
scripts/deploy-local.sh
scripts/deploy-local.sh --yes
```

Run this from an external terminal. An active workspace or persistent terminal
blocks the application switch.

The wrapper selects first installation, checkout migration, or the active
Application's normal upgrade entry automatically. Existing managed deployments
always use that active entry, including same-artifact repeats, which report the
artifact as already active without replacing it. A build that changes only
application files reuses the private runtime; changed runtime inputs, including
added or removed dependency declarations, use the normal staged runtime
transition with Application Upgrade dependency reconciliation. Managed upgrades
forward `--dry-run`, `--yes`, `--non-interactive`, `--interactive` and
`--archives`; `--non-interactive` maps to `--yes`, and `--pilot` is accepted as
a no-op because configuration, dependency policy and shell integration are
preserved. Upgrade itself plans every recorded Private
installation against the target Catalog, initializes only missing Providers,
prepares added or broken Private Core as additional installations, leaves new
Optional dependencies uninstalled, removes Catalog-deleted Private dedicated
directories with their records and obsolete Providers, and commits runtime,
configuration, records, links and manifest through the shared durable
installation transaction. Provisioning options such as `--preset`,
`--dep`, `--feature`, `--language` and `--component` apply only to first
installation and checkout migration. Do not pass `--archive`, `--version` or
`--upgrade`; the wrapper selects those.

Editing the checkout does not change the managed application. Only a deploy
does. New distributed files must be tracked and listed in
[`scripts/release-files.txt`](../scripts/release-files.txt); untracked files are
not included. Documentation, drafts and presentation assets are repository-only
and are not packaged in release archives. For applications with the v1 upgrade entry, the active application verifies
the target and delegates planning, application and recovery to its upgrade
entry. Older launchers still run their own preparation code. A successful
preview alone cannot establish that an older launcher supplies every argument
required by the target. Rehearse a transition from an older development build
in an isolated copy. See the [upgrade guidance](installation.md) for unsupported
released versions. The switch preserves existing shell hook ownership and
startup files. Run `renorm manage install` from the new active version once to refresh
a legacy Bash hook and add Zsh integration. Each successful switch removes the
replaced unused managed version when it can be verified; incomplete
transactions retain the versions needed for automatic rollback and recovery.
To switch back, deploy the desired checkout revision again or use
`renorm manage upgrade --archive`. Checkout migration applies only to
compatible current-format data. Older v0.1.0 and v0.2.x installations require
[reinstallation](installation.md#upgrading-from-earlier-releases).

### Keeping upgrades from 0.3.0 working

The installed launcher must be able to download, unpack and verify the
candidate **before** any fix in that candidate can run. Keep the archive
layout, checksum sidecar, artifact schema 1 and the five format declarations
checked by `tests/distribution.py` readable by 0.3.0. Keep a compatible
`bin/renorm_upgrade_v1.py` even if a later release adds a new entry point.
The installed Python invokes it with `-IB` and a single JSON argument.

| v1 request | Target responsibility |
| --- | --- |
| All modes | Read `mode`, `active`, `target`, `archives`, `yes`, `dry_run` and `expect`. Both identities are artifact IDs. |
| `cli` | Show the plan. Respect dry runs, confirmation and the process exit status. |
| `review` | Return JSON only on stdout with `kind="upgrade"`, `lines` (style and text pairs), `blockers` and a plan `digest`. |
| `apply` | Recheck the plan under the maintenance lock against `expect`. Return 12 for a changed plan, 0 for success and a different nonzero status on failure. |

Keep new installer arguments, dependency decisions and recovery logic on the
target side. Run `python3 -B tests/upgrade-handoff.py` with a supported Neovim
on both platforms before release. Its fixed 0.3.0 request exercises the target
independently of the current caller. For changes to the launcher or package
format, also rehearse a switch from an isolated copy of the last release.
If a future format is incompatible, plan the transition while the old
launcher can still accept an intermediate release. Never bypass the checks.

## Release validation

The [Release workflow](../.github/workflows/release.yml) builds official
artifacts from a `vVERSION` tag. It runs the distribution, upgrade, dependency, project
unit and platform contract tests, builds with the official packager, verifies
the archive and SHA-256 sidecar, and compares the Ubuntu and macOS artifact
identities before publishing the Ubuntu build. The asset names are
`renormterm-VERSION.tar.gz` and `renormterm-VERSION.tar.gz.sha256`.

Run the same workflow manually with `publish` disabled to validate changes
without creating a tag or Release. Publishing requires a tag whose commit is
the built revision and an existing tag name that does not already have a
Release. The workflow does not overwrite an existing release.

Write the GitHub release body in `docs/releases/vVERSION.md` before tagging.
Both platform builds include it in the workflow artifacts and the publish
job compares the copies before using the Ubuntu copy as the release body.
For a version without a notes file, the workflow links to its installation
guide. The downloadable application archive and checksum stay separate.

## Feature Extension Guide

### Declare the integration

1. Add a stable ID to the [Catalog](../deps/catalog.json). A Feature has a
   `group`, `name`, `description` and `tools`. Use `platforms` with
   `linux` and/or `darwin` and use `builtin` when a host provides the
   implementation without those tools. Update the applicable preset lists
   deliberately. For an action that needs multiple Features, check each gate
   at the action entry point with `renorm.features.require_features(...)`.
2. For a Language Component, add a language with `filetypes` and map each
   role in `components` to its tool IDs. Existing editor hooks cover `lsp`,
   `formatter`, `linter` and `compiler`. Use `component_meta` for the role's
   `backend` (CLI by default), narrower `filetypes` and sibling role
   `requires`. A formatter that requires the LSP needs both roles enabled.
   Explicit `false` wins in both Python and Lua. Reuse
   [renorm.features](../config/nvim/lua/renorm/features.lua) and wire the
   action into the existing LSP, formatter, linter, compiler or preview entry
   point. Platform filtering is available for Features. A platform-specific
   language role requires extra support in component selection.
3. For an ordinary runtime tool, reference its ID in the Catalog. Give it
   an executable discovery entry in [compatibility.json](../deps/compatibility.json)
   or a package mapping in [apt.txt](../deps/apt.txt). Use `minimum`, `aliases`,
   `version` and `interfaces` as needed for compatibility checks. Add a
   release per supported target to [tools.json](../deps/tools.json) with its
   pinned URL, SHA-256, archive members and any supplemental notice. For a
   Homebrew-provided tool on macOS, add its formula mapping in
   [renorm_deps.py](../bin/renorm_deps.py) so plans can show the manual
   `brew install` hint and scope related tools. Provider capabilities and
   runtime resolution come from these backends and verified installed
   candidates; Shared software is never installed by RenormTerm, and runtime
   resolution never crosses from the configured provider to another.
   Use a Feature's tool list to declare all ordinary tools it needs.
4. For a Mason package, add its registry ID under `mason` with `label` and
   `executable`, plus `version_executable`, the Neovim `lsp` name and
   `runtime` tool IDs where needed. Pin a new optional package as
   `NAME@VERSION` in [mason-optional.txt](../deps/mason-optional.txt).
   Private Mason intent lives only in the Private installation records
   (`private-installations.json`); an operation passes the explicit package
   names it plans to prepare to the editor bootstrap. There is no separate
   selection file. Mason is a Private install backend; a Shared Mason tool is discovered from a compatible
   external executable in PATH, with no automatic switch to Private. The
   catalog adds Mason `runtime` links for language roles and packages. For a
   Feature that needs those runtime tools, also list them in its `tools`.

**Python Language Server.** The `python.lsp` role selects `pyright`.
Its Mason entry supplies the `pyright-langserver` executable, probes
`pyright` for the version and declares `node` and `npm` as runtime
dependencies. `renorm.features.lsp_servers()` feeds the server name to
[editor setup](../config/nvim/lua/renorm/editor.lua). Ruff remains a separate
formatter and linter selection.

**Extended Document Preview.** The `document_preview` Feature lists
Pandoc, Typst and TermPDF. [preview.lua](../config/nvim/lua/renorm/preview.lua)
checks that gate before conversion and uses the existing preview instance
and cleanup paths. It shares TermPDF with PDF Preview. Live Typst preview
uses its own gate and Tinymist, so it can run without the standalone Typst CLI.

### Reuse the package lifecycle

Catalog entries using existing tools and backends need the declaration and
feature implementation. New tools on supported backends also need the
registration and pins above. Extend the underlying mechanism when an
integration needs behavior the current data cannot express, such as a new
provider, an executable-specific functional probe, or additional editor
support for a role. The external clangd probe in `renorm_deps.py` is an
example of executable-specific validation.

- Let Catalog compute required tools, `renorm_deps.Dependencies.resolve`
  resolve the configured provider, and `renorm_private.health()` provide the
  Private installation fact. Manager stages complete configuration drafts
  through [renorm_manager.py](../bin/renorm_manager.py) and reads the shared
  [Installer](../bin/renorm_install.py) and
  [Maintenance](../bin/renorm_maintenance.py) plans without re-deriving facts.
- Keep Feature, component, Provider and installation edits independent.
  Turning a feature off or installing/removing a package does not implicitly
  change Provider preferences or Feature configuration; installed files remain
  until a reviewed removal. Ownership is the Private dedicated installation
  directory boundary, recorded in `private-installations.json`. Shared
  installations are observed and validated but never installed, updated or
  removed by RenormTerm.
- Route writes through Review / Apply and the maintenance lock. Rebuild the
  reviewed plan and recheck configuration snapshots, plan fingerprints,
  records and activity under the lock. Use the shared durable installation
  transaction for rollback and recovery; it owns Install, Repair, Uninstall,
  Upgrade and first installation. Leave ambiguous transaction evidence for
  Diagnostics. See
  [maintenance architecture](architecture.md#manager-and-dependency-management).

### Minimum regression coverage

- In [configuration tests](../tests/configuration.py) and
  [configuration-v3 tests](../tests/configuration-v3.py), cover the enabled
  and disabled tool closure, preset membership, complete explicit Providers,
  strict read-only rejection and any platform split or default behavior.
  Exercise the real editor gate in
  [workspace-ui.sh](../tests/workspace-ui.sh) for Lua changes.
- If adding a tool, cover the supported configured Provider, an incompatible or
  missing candidate, strict configured-provider resolution, Independent
  Private health records and any new probe in
  [private-records](../tests/private-records.py),
  [configuration-v3](../tests/configuration-v3.py) and
  [execution-plan](../tests/execution-plan.py) tests.
- For a changed lifecycle path, cover explicit Shared handling, first
  installation, private package operations, upgrade, clean, stale Review /
  Apply, failure recovery and Manager interactions in
  [first-install](../tests/first-install.py),
  [private-maintenance](../tests/private-maintenance.py),
  [upgrade](../tests/upgrade.py), [clean](../tests/clean.py) and
  [Manager](../tests/manager.py) tests. Reuse the existing fixtures and
  dry-run plan assertions.

## Update the shortcut reference

Edit [the shortcut registry](../config/shortcuts.json). Neovim and the Zellij
binding generator consume this registry. Regenerate the README table by
replacing the text between its existing markers with the output below.

```bash
PYTHONPATH=bin python3 -B -c 'from pathlib import Path; from renorm_keys import readme_table, registry; print(readme_table(registry(Path.cwd())))'
python3 -B tests/project-unit.py
```

The project unit test checks the table against the registry, including aliases
and context labels. The markers may remain inside a GitHub `<details>` block as
long as they still wrap the generated table. Run `bash tests/workspace-ui.sh`
with the installed editor runtime for editor, workspace and browser changes.

## Rebuild the native popup

The bundled `config/zellij/popup/renorm-popup.wasm` uses the Zellij API
recorded in its Cargo lockfile. The current artifact records Rust 1.93.1.
Rebuild it with that toolchain and the `wasm32-wasip1` target installed.
Rust and the license audit tools are only needed for development.

```bash
cargo +1.93.1 build --locked --release --target wasm32-wasip1 --manifest-path config/zellij/popup/Cargo.toml
cp config/zellij/popup/target/wasm32-wasip1/release/renorm-popup.wasm config/zellij/popup/renorm-popup.wasm
```

## Audit release licenses

Update [the notices inventory](../THIRD_PARTY_NOTICES.md) when copying upstream
code or updating installed dependencies. Record the exact source revision and
retain its existing copyright, license, and applicable NOTICE files. When
updating a release download, verify its checksum and inspect actual archive
members on both supported platforms. Keep upstream notices alongside the
installed tool. For TermPDF, check that the PDFium library still matches the
recorded upstream build and refresh the PDFium notices when that build changes.
For Pandoc, confirm the archive still lacks its license files and refresh
`deps/pandoc-NOTICES.txt` from the pinned source tag. Document conversion
checks require the installed Pandoc and Typst binaries.

When updating the popup or its lockfile or toolchain, regenerate the Cargo
portion of the [popup notices](../config/zellij/popup/THIRD_PARTY_NOTICES.txt).
Run the following from the checkout with Rust 1.93.1 and cargo-about 0.9.3
available. Install any audit-only tools into a temporary directory or use
existing copies. Keep the lockfile unchanged during the audit.

```bash
(
    set -e
    audit=$(mktemp -d)
    trap 'rm -rf -- "$audit"' EXIT
    export CARGO_HOME="$audit/cargo" CARGO_TARGET_DIR="$audit/target"
    manifest=config/zellij/popup/Cargo.toml

    cargo +1.93.1 fetch --locked --manifest-path "$manifest"
    cargo +1.93.1 rustc --offline --locked --release --target wasm32-wasip1 \
        --manifest-path "$manifest" --message-format=json-render-diagnostics \
        -- -C "link-arg=-Map=$audit/popup.map" >"$audit/build.jsonl"

    cat >"$audit/about.toml" <<'EOF'
targets = ["wasm32-wasip1"]
ignore-build-dependencies = true
ignore-dev-dependencies = true
accepted = ["MIT", "Apache-2.0", "Unicode-3.0", "MPL-2.0", "ISC"]
EOF
    cargo +1.93.1 about generate --offline --locked --fail --format json \
        --manifest-path "$manifest" --config "$audit/about.toml" >"$audit/about.json"
    shasum -a 256 "$audit/target/wasm32-wasip1/release/renorm-popup.wasm" \
        config/zellij/popup/renorm-popup.wasm config/zellij/popup/Cargo.lock

    # Keep this subshell open while reviewing or copying the audit output.
    printf 'Audit files are in %s\n' "$audit"
    "${SHELL:-/bin/sh}"
)
```

Use each `licenses` entry in the JSON to list its `used_by` crates and full
`text`. Review the build records and linker map alongside that inventory for
generated code, embedded data, and native inputs. Verify fallback text against
the crate's published source and add applicable LICENSE, COPYRIGHT, and NOTICE
files that the scan misses. Include the exact source URLs for any distributed
MPL-covered code. Review the Rust release's `COPYRIGHT-library.html` and the
versions of its linked WASI libc, startup objects, and compiler builtins.
Refresh the standard-library report and the supplemental license texts as
needed. Record the released WASM and lockfile hashes in the resulting notices.
Compare symbols and build inputs when builds from different hosts differ.
Ship both notice files with the WASM and run the multiplexer smoke test below.

## macOS host and SSH checks

After installation, use the deployed Python 3.11+ interpreter for the following
checks. `renorm manage python` shows the effective interpreter. The host test uses an independent runtime copy, private sockets and
temporary projects.

```bash
bash tests/workspace-ui.sh
python3 -B tests/project-darwin.py
python3 -B tests/project-darwin.py --preview-only
python3 -B tests/project-darwin.py --sync-only
```

`--sync-only` runs the source/PDF synchronization checks when the selected
TermPDF exposes a control socket, plus unsaved rapid-edit and compile-error
recovery checks. It skips only the synchronization portion for an older viewer.

For the separate multiplexer smoke test, run
`python3 -B tests/session-smoke.py --zellij /absolute/path/to/private/zellij`.
Pass `--ssh localhost` for a host with an existing trusted host key. To enter a
password for each SSH connection, add `--ssh-interactive` and run from a local
terminal. Use `--tmux-only` to run without Zellij.

## Ubuntu host regression

Run the Ubuntu host regression from the candidate checkout. The test harness
creates isolated projects, sockets, session identifiers and systemd scopes,
and gives the tests a copy of the installed editor runtime. The copy rebases
internal symlinks and rejects links that escape the runtime. Keep the current
systemd user session and run the regression from the candidate checkout.

```bash
(
    set -e
    runtime="${XDG_DATA_HOME:-$HOME/.local/share}/renormterm/runtime"
    original_config="${XDG_CONFIG_HOME:-$HOME/.config}"
    original_state="${XDG_STATE_HOME:-$HOME/.local/state}"
    test -d "$runtime"
    systemctl --user show-environment >/dev/null
    test -r /sys/fs/cgroup/cgroup.controllers
    tmp=$(mktemp -d /var/tmp/rt-accept.XXXXXX)
    trap 'rm -rf -- "$tmp"' EXIT
    mkdir -p "$tmp/data/renormterm" "$tmp/home" "$tmp/run" "$tmp/tmp"
    chmod 700 "$tmp/run" "$tmp/tmp"
    python3 -B tests/runtime_copy.py "$runtime" "$tmp/data/renormterm/runtime"
    export HOME="$tmp/home" XDG_DATA_HOME="$tmp/data"
    export XDG_CONFIG_HOME="$tmp/config" XDG_STATE_HOME="$tmp/state" XDG_CACHE_HOME="$tmp/cache"
    export TMPDIR="$tmp/tmp"
    # Keep XDG_RUNTIME_DIR on the user manager for systemctl; isolate RenormTerm
    # sockets and runtime files through RENORM_ORIGINAL_XDG_RUNTIME_DIR.
    export RENORM_ORIGINAL_XDG_RUNTIME_DIR="$tmp/run"
    export RENORM_DATA="$XDG_DATA_HOME/renormterm/runtime"
    # Headless UI probes use the copied Neovim and formatters when installed.
    export PATH="$RENORM_DATA/tools/nvim/nvim-linux-x86_64/bin:$RENORM_DATA/mason/bin:$PATH"
    python3 -B tests/execution-plan.py
    python3 -B tests/project-unit.py
    python3 -B tests/platform-contract.py
    bash tests/workspace-ui.sh
    # project-host reuses the installed providers and ownership records without
    # redirecting the other isolated tests to the user's real XDG directories.
    RENORM_ORIGINAL_XDG_CONFIG_HOME="$original_config" \
    RENORM_TEST_SOURCE_RUNTIME="$runtime" \
    RENORM_ORIGINAL_XDG_STATE_HOME="$original_state" \
        python3 -B tests/project-host.py
)
```

If a shared preview tool launcher refers to `$HOME`, give the temporary
home its own copy of that tool. Keep the original Shared tools on PATH for the host regression.

Do not run from a second worktree. Run the tests from the candidate checkout;
the harness derives project and session identities from its own temporary
paths, so the real deployment and recovery records stay untouched.

Application replacement now requires all workspaces and persistent terminals
to be closed. Host regression fixtures should verify that an idle persistent
terminal blocks deployment and that an unrelated tmux session does not.

## Clipboard acceptance

Run these checks in a disposable project with a real terminal client. Do not
change the client's persistent configuration for the test; use a temporary
profile or window if a keybinding experiment is needed.

- Local native and SSH: verify `y`/`p` still use Neovim registers and
  `"+y`/`"*y` reach the clipboard. With a local native provider, `"+p` must
  still read normally. With OSC 52, `"+p` must fail immediately without
  reading or pasting. Confirm Which-key's `"` menu does not wait for an OSC 52
  response.
- Clipboard fallback: copy A with `yy`; run `"+p` twice and verify the buffer
  is unchanged and each attempt shows the unavailable notice; run `p` and
  verify A is pasted. Copy B with `"+y`, run `"+p` again and verify neither A
  nor B is pasted; use terminal-native Paste and verify B is inserted.
- System registers: check `"+P`, `"*p`, `"*P`, counts such as `2"+p`,
  `"+100p`, `100"+p`, `"*100gp`, and `"+[p`/`"+]p` do not change the buffer
  or delete a Visual selection. Check `:put +`, `:put *`, `:registers`, and
  Which-key do not wait or produce repeated notices.
- Old workspaces: if a workspace was created before OSC 52 reading was
  removed, verify it keeps the old server permission only until restarted;
  restarting it must not enable Zellij clipboard reading.
- Visual copy: in Neovim Visual mode, `<D-c>` and `<C-S-c>` are mapped to
  `"+y`. macOS Ghostty has been verified locally and over SSH to Ubuntu with
  both Cmd+C and Ctrl+Shift+C; Linux client terminals still need a real
  terminal check. Without a mapping, Neovim treats `<D-c>` like `c` in Visual
  mode, which deletes the selection.
- Terminal selection: select text with the mouse while the client has no
  Neovim Visual selection. Cmd+C on macOS or Ctrl+Shift+C on Linux should copy
  the terminal selection and consume the key. If the client sends the key to
  Neovim instead, the Visual mapping copies the Neovim selection; if the
  client cannot encode the modifier, use the terminal selection or plain `y`.
- Paste: Cmd+V, Ctrl+Shift+V, and the mobile client's Paste action must still
  reach Neovim in Normal, Insert, and terminal input modes. Ctrl+C must still
  interrupt a running command.
- Multi-client: attach two clients and verify that a copy is broadcast to
  both. Verify system-clipboard reads stay disabled for both clients.

## Interactive acceptance

- Use two real SSH clients on one project. Open via a symlink and verify
  that both clients share the editor. Switch one client with Ctrl-r w b.
  Open Ctrl-r w p, use arrows and search, then cancel. Check that popup
  opening, resize, cancellation and disconnect leave the other client’s
  view intact. Detach from one client with Ctrl-r w d or enabled F8 w d.
  With two clients, check that Space w d prompts you to use a client-specific
  prefix. Detach the last client with unsaved edits, a preview and a running
  task. Reconnect and verify that all three are still present.
- On Mac and iPad, check mouse input, external keyboard keys, F8, resize
  or rotation and graphics previews. In a Mac SSH session, test last-client
  Close through Space and Ctrl-r, then reopen and check terminal history.
  From the SSH shell, check the confirmation for Stop and Forget and verify
  that Stop leaves a Closed project while Forget removes its recovery entry.
  Try click, drag, wheel and mode switching in a shell and a mouse-enabled TUI.
- For interaction changes on Ubuntu, use the [host regression](#ubuntu-host-regression).
- Check the GitHub device URL and account actions with an authorized
  account. Run real Publish only in an explicitly approved disposable
  repository. Verify visibility, branch, upstream and native Push/Pull.
