#!/bin/sh
# Build the current checkout, including tracked worktree edits, and deploy it.
set -eu
umask 077

fail() { printf 'renorm deploy-local: %s\n' "$*" >&2; exit 1; }

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
home=$HOME
if [ "$(uname -s)" = Darwin ] && [ -n "${RENORM_OUTER_HOME:-}" ]; then
    home=$RENORM_OUTER_HOME
fi
if [ "${RENORM_ORIGINAL_XDG_STATE_HOME+set}" = set ]; then
    state=$RENORM_ORIGINAL_XDG_STATE_HOME
else
    state=${XDG_STATE_HOME:-}
fi
[ -n "$state" ] || state=$home/.local/state
case "$state" in /*) ;; *) state=$home/.local/state ;; esac
manifest=$state/renormterm/deployment.json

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
identity=$("$python" -B "$root/scripts/package_release.py" verify "$archive") ||
    fail "could not verify the local artifact"

# Only the currently active Application may upgrade itself. An intact managed
# record always goes through its formal upgrade entry, including same-artifact
# repeats. First installs and checkout migrations keep their separate bootstrap.
managed=no
if [ -f "$manifest" ]; then
    if "$python" -I - "$manifest" <<'PY'
import json
import sys

try:
    record = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit(1)
raise SystemExit(not isinstance(record, dict) or record.get("application_owner") != "renormterm")
PY
    then managed=yes; fi
fi

if [ "$managed" = yes ]; then
    entry=$home/.local/bin/renorm
    [ -x "$entry" ] || fail "the active RenormTerm entry is unavailable: $entry"
    status=0
    "$python" -B - "$entry" "$archive" "$@" <<'PY' || status=$?
import subprocess
import sys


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
    forwarded = normalize(sys.argv[3:])
except ValueError as error:
    print(f"renorm deploy-local: {error}", file=sys.stderr)
    raise SystemExit(2)
try:
    completed = subprocess.run(
        [sys.executable, "-B", sys.argv[1], "manage", "upgrade", "--archive", sys.argv[2], *forwarded])
except OSError as error:
    print(f"renorm deploy-local: cannot run the active RenormTerm entry: {error}", file=sys.stderr)
    raise SystemExit(1)
if completed.returncode < 0:
    raise SystemExit(128 - completed.returncode)
raise SystemExit(completed.returncode)
PY
    exit "$status"
fi

status=0
/bin/sh "$root/install.sh" --archive "$archive" "$@" || status=$?
exit "$status"
