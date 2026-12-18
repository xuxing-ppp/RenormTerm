#!/bin/sh
# Build the current checkout, including tracked worktree edits, and deploy it.
set -eu
umask 077

fail() { printf 'renorm deploy-local: %s\n' "$*" >&2; exit 1; }

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
for option in "$@"; do
    case "$option" in
        --help|-h)
            cat <<'HELP'
Usage: scripts/deploy-local.sh [--dry-run] [--interactive | --yes | --non-interactive]
                               [installer options]

Build the current Git checkout as a local artifact, verify it, and deploy it.
An existing managed deployment goes through its active `renorm manage upgrade`
entry; first installation and checkout migration use the checkout installer.
The same managed artifact is left unchanged. The current private runtime is
reused when the build changes only application files.

Managed upgrades accept --dry-run, --yes, --non-interactive, --interactive and
--archives and preserve existing configuration and dependency policy. First
installation and checkout migration also accept --preset, --dependency-mode,
--dep, --feature, --language, --component and --pilot.
HELP
            exit 0
            ;;
        --archive|--version|--upgrade)
            fail "$option is selected by deploy-local.sh"
            ;;
    esac
done

python=${RENORM_PYTHON:-${RENORM_BOOTSTRAP_PYTHON:-}}
if [ -z "$python" ]; then
    for candidate in python3 python3.15 python3.14 python3.13 python3.12 python3.11; do
        if python=$(command -v "$candidate"); then break; fi
    done
fi
[ -n "$python" ] || fail "Python is required. Set RENORM_PYTHON to a compatible interpreter."
"$python" -IB -c 'import gzip, hashlib, json, pathlib, tarfile' ||
    fail "Python cannot build the local artifact."

temp=$(mktemp -d "${TMPDIR:-/tmp}/renorm-local.XXXXXXXX") || fail "could not create a temporary directory"
trap 'rm -rf -- "$temp"' 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

archive=$("$python" -B "$root/scripts/package_release.py" build --local --output-dir "$temp") ||
    fail "could not build the local artifact"
"$python" -B "$root/scripts/package_release.py" verify "$archive" >/dev/null ||
    fail "could not verify the local artifact"

# Resolve the manifest owner before running any installed code. Execute the
# verified path directly, even if the public link changes after validation.
status=0
"$python" -IB - "$root" "$archive" "$@" <<'PY' || status=$?
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

root, archive = sys.argv[1:3]
sys.path.insert(0, str(Path(root) / "bin"))
import renorm_deployment as deployment
import renorm_managed as managed


def xdg(name, default):
    value = Path(os.environ.get("RENORM_ORIGINAL_" + name, os.environ.get(name)) or default)
    return (value if value.is_absolute() else default) / "renormterm"


def active_launcher():
    home = Path.home()
    if sys.platform == "darwin" and os.environ.get("RENORM_OUTER_HOME"):
        home = Path(os.environ["RENORM_OUTER_HOME"])
    state = xdg("XDG_STATE_HOME", home / ".local/state")
    app = SimpleNamespace(STATE=state, MANIFEST=state / "deployment.json",
                          DATA=xdg("XDG_DATA_HOME", home / ".local/share"),
                          ENTRY=home / ".local/bin/renorm")
    data = managed.manifest_bytes(app)
    if data is None:
        return None
    record = json.loads(data)
    if not isinstance(record, dict):
        raise RuntimeError("Invalid deployment record")
    if record.get("application_owner") != "renormterm":
        return None
    active, metadata = managed.active_version(app, record)
    launcher = active / "bin/renorm"
    link = managed.link_value(app.ENTRY)
    if link != str(launcher):
        # A journaled switch may have moved the link before manifest commit.
        if not link or Path(link).parts[-2:] != ("bin", "renorm") or not managed.pending(app):
            raise RuntimeError("The active RenormTerm entry is missing or changed")
        app.ROOT = Path(link).parent.parent
        app.manifest = lambda: record
        managed.upgrade_root(app)
    else:
        deployment.verify_tree(active, metadata)
    if launcher.stat().st_uid != os.getuid() or not os.access(launcher, os.X_OK):
        raise RuntimeError("Unsafe managed application launcher")
    return launcher


def normalize(arguments):
    forwarded = []
    rejected = ("--preset", "--dep", "--feature", "--language", "--component")
    index = 0
    while index < len(arguments):
        option = arguments[index]
        index += 1
        if option == "--":
            forwarded.extend(arguments[index - 1:])
            break
        if option == "--non-interactive":
            forwarded.append("--yes")
        elif option == "--pilot":
            continue
        elif option == "--dependency-mode" or option.startswith("--dependency-mode="):
            value = arguments[index] if option == "--dependency-mode" and index < len(arguments) else option.partition("=")[2]
            if option == "--dependency-mode":
                index += 1
            if value not in ("auto", "private", "advanced"):
                raise ValueError("invalid --dependency-mode value")
            # Valid managed upgrade compatibility option; upgrades preserve policy.
        elif option in rejected or any(option.startswith(item + "=") for item in rejected):
            raise ValueError("Application upgrades preserve existing configuration and dependency policy")
        elif option == "--archives" and index < len(arguments):
            forwarded.extend((option, arguments[index]))
            index += 1
        else:
            forwarded.append(option)
    return forwarded


try:
    launcher = active_launcher()
    if launcher is None:
        os.execv("/bin/sh", ["/bin/sh", root + "/install.sh", "--archive", archive, *sys.argv[3:]])
    forwarded = normalize(sys.argv[3:])
    os.execv(sys.executable, [sys.executable, "-EB", str(launcher), "manage", "upgrade",
                              "--archive", archive, *forwarded])
except (OSError, ValueError, RuntimeError) as error:
    print(f"renorm deploy-local: {error}", file=sys.stderr)
    raise SystemExit(2 if isinstance(error, ValueError) else 1)
PY
exit "$status"
