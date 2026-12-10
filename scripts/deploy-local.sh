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

Build the current Git checkout as a local artifact, including modified tracked
files, verify it, and deploy it through install.sh. An existing managed
deployment is upgraded, a checkout deployment is migrated, and the same
artifact is left unchanged. The current private runtime is reused when the
build changes only application files.

Installer options include --preset, --dependency-mode, --dep, --feature, --language,
--component, --archives, --pilot and --migrate-legacy.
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

# Managed records carry an explicit owner. A checkout migration has the
# checkout root but no managed owner, so only a different managed artifact
# needs the application-switch path.
upgrade=no
if [ -f "$manifest" ]; then
    action=$("$python" -I - "$manifest" "$identity" <<'PY'
import json
import sys

try:
    record = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    print("unknown")
else:
    if record.get("application_owner") != "renormterm":
        print("migrate")
    elif record.get("artifact_id") == sys.argv[2]:
        print("repeat")
    else:
        print("upgrade")
PY
)
    if [ "$action" = upgrade ]; then upgrade=yes; fi
fi
[ "$upgrade" = no ] || set -- "$@" --upgrade

status=0
/bin/sh "$root/install.sh" --archive "$archive" "$@" || status=$?
exit "$status"
