#!/bin/sh
# Install an official RenormTerm release, or exercise the same path with a local archive.
set -eu
umask 077

fail() { printf 'renorm install: %s\n' "$*" >&2; exit 1; }

version=
archive=
interaction=auto
dry=no
upgrade=no
remaining=$#
while [ "$remaining" -gt 0 ]; do
    option=$1
    shift
    remaining=$((remaining - 1))
    case "$option" in
        --version|--archive)
            [ "$remaining" -gt 0 ] && [ -n "$1" ] || fail "$option requires a value"
            case "$option" in
                --version) version=$1 ;;
                --archive) archive=$1 ;;
            esac
            shift
            remaining=$((remaining - 1))
            ;;
        --yes|--non-interactive)
            [ "$interaction" = auto ] || fail "conflicting interaction options"
            interaction=automatic
            ;;
        --interactive)
            [ "$interaction" = auto ] || fail "conflicting interaction options"
            interaction=interactive
            ;;
        --upgrade)
            upgrade=yes
            ;;
        --dry-run)
            dry=yes
            set -- "$@" "$option"
            ;;
        --help|-h)
            cat <<'HELP'
Usage: install.sh [--version VERSION | --archive PATH] [--dry-run] [--upgrade]
                  [--interactive | --yes | --non-interactive] [installer options]

Defaults to the latest stable GitHub Release. --archive requires a matching
.tar.gz.sha256 file. Only use trusted archives. Upgrade previews run verified
target code. Installer options include --preset, --dep, --feature, --language,
--component, --archives, --local and --pilot.
HELP
            exit 0
            ;;
        *) set -- "$@" "$option" ;;
    esac
done
[ -z "$version" ] || [ -z "$archive" ] || fail "--version and --archive are mutually exclusive"
[ "$(id -u)" -ne 0 ] || fail "install as the intended user, without sudo"
case "$(uname -s)" in Darwin|Linux) ;; *) fail "unsupported operating system" ;; esac
python=${RENORM_PYTHON:-${RENORM_BOOTSTRAP_PYTHON:-}}
if [ -z "$python" ]; then
    for candidate in python3 python3.15 python3.14 python3.13 python3.12 python3.11; do
        if python=$(command -v "$candidate"); then break; fi
    done
fi
[ -n "$python" ] || fail "Python is required. Install a compatible Python or set RENORM_PYTHON."
"$python" -IB -c 'import gzip, hashlib, json, pathlib, tarfile' ||
    fail "Python cannot run the bootstrap. Set RENORM_PYTHON to a compatible interpreter."

# A piped installer must never read its confirmation from the script stream.
if [ "$interaction" = automatic ]; then
    set -- "$@" --yes
    exec 3</dev/null
elif [ "$dry" = yes ]; then
    exec 3</dev/null
elif ( : </dev/tty ) 2>/dev/null; then
    exec 3</dev/tty
else
    fail "a terminal is required to confirm installation. Pass --yes for automation."
fi

temp=$(mktemp -d "${TMPDIR:-/tmp}/renorm-install.XXXXXXXX") || fail "could not create a temporary directory"
trap 'rm -rf -- "$temp"' 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
expected_version=
if [ -z "$archive" ]; then
    command -v curl >/dev/null 2>&1 || fail "curl is required to download a release"
    base=https://github.com/xuxing-ppp/RenormTerm/releases
    fetch() { curl -q -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 15 "$@"; }
    if [ -z "$version" ]; then
        location=$(fetch -o /dev/null -w '%{url_effective}' "$base/latest") ||
            fail "could not resolve the latest GitHub Release"
        case "$location" in
            "$base"/tag/*) tag=${location#"$base/tag/"} ;;
            *) fail "the latest stable GitHub Release is unavailable" ;;
        esac
    else
        case "$version" in v*) tag=$version ;; *) tag=v$version ;; esac
    fi
    expected_version=${tag#v}
    "$python" -IB -c 'import re, sys; sys.exit(not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z]+(?:[.+-][0-9A-Za-z]+)*)?", sys.argv[1]))' "$expected_version" ||
        fail "invalid release version"
    if [ -z "$version" ]; then
        case "${expected_version%%+*}" in *-*) fail "the latest release must be stable" ;; esac
    fi
    archive=$temp/renormterm-$expected_version.tar.gz
    url=$base/download/$tag/${archive##*/}
    fetch -o "$archive" "$url" || fail "could not download $url"
    fetch -o "$archive.sha256" "$url.sha256" || fail "could not download the release checksum"
fi

# Verify the archive, identity, and payload with the standard library before
# executing any packaged Python. Deployment verifies again at the copy boundary.
"$python" -IB -c '
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tarfile

archive, temp = map(Path, sys.argv[1:3])
version = sys.argv[3]
upgrade = sys.argv[4] == "yes"
forwarded = sys.argv[5:]
try:
    data = archive.read_bytes()
    checksum = Path(str(archive) + ".sha256").read_text()
    if checksum != hashlib.sha256(data).hexdigest() + "  " + archive.name + "\n":
        raise ValueError("archive SHA-256 does not match")
    root = temp / "renormterm"
    root.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        files = {}
        for member in tar:
            if member.type != tarfile.REGTYPE or not member.name.startswith("renormterm/"):
                raise ValueError("unexpected archive member: " + member.name)
            relative = member.name[len("renormterm/"):]
            path = PurePosixPath(relative)
            if (not path.parts or path.is_absolute() or path.as_posix() != relative
                    or ".." in path.parts or chr(92) in relative or relative in files):
                raise ValueError("unsafe or duplicate archive path: " + relative)
            files[relative] = member
        artifact = files.pop("artifact.json")
        metadata = json.load(tar.extractfile(artifact))
        identity = metadata.pop("artifact_id")
        canonical = (json.dumps(metadata, sort_keys=True, separators=(",", ":")) + "\n").encode()
        if hashlib.sha256(canonical).hexdigest() != identity:
            raise ValueError("artifact identity does not match its metadata")
        if files.keys() != metadata["files"].keys() or "bin/renorm" not in files:
            raise ValueError("archive members differ from artifact metadata")
        if version and (metadata["provenance"] != "official" or metadata["version"] != version):
            raise ValueError("unexpected release version or provenance")
        files["artifact.json"] = artifact
        for name, member in files.items():
            mode = 0o755 if name == "bin/renorm" else 0o644
            if member.mode != mode:
                raise ValueError("unexpected archive permissions: " + name)
            content = tar.extractfile(member).read()
            if name != "artifact.json":
                record = metadata["files"][name]
                if record["mode"] != mode or hashlib.sha256(content).hexdigest() != record["sha256"]:
                    raise ValueError("artifact file failed verification: " + name)
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(content)
            path.chmod(mode)

    # The active application verifies the handoff before the target plans
    # and applies the switch. Verify the recorded
    # active installation in the same isolated state locations as renorm.
    def xdg(name, default):
        value = Path(os.environ.get("RENORM_ORIGINAL_" + name,
                                    os.environ.get(name)) or default)
        return value if value.is_absolute() else Path(default)

    home = Path(os.environ.get("HOME") or Path.home())
    if sys.platform == "darwin" and os.environ.get("RENORM_OUTER_HOME"):
        home = Path(os.environ["RENORM_OUTER_HOME"])
    state_dir = xdg("XDG_STATE_HOME", home / ".local/state") / "renormterm"
    data_dir = xdg("XDG_DATA_HOME", home / ".local/share") / "renormterm"
    manifest = state_dir / "deployment.json"

    def declared_formats(app_root):
        specs = (
            ("bin/renorm_managed.py", "INDEX_VERSION", "Project Index"),
            ("bin/renorm_config.py", "CONFIG_VERSION", "Configuration"),
            ("bin/renorm_deps.py", "DEPENDENCY_SCHEMA_VERSION", "Dependency metadata schema"),
            ("bin/renorm_private.py", "SCHEMA_VERSION", "Private installation records"),
        )
        found = {}
        for relative, name, label in specs:
            path = Path(app_root) / relative
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    raise OSError("not a regular file")
                text = path.read_text()
            except (OSError, UnicodeError):
                return None, label
            values = re.findall(rf"^{re.escape(name)} = ([0-9]+)$", text, re.M)
            if len(values) != 1:
                return None, label
            found[label] = int(values[0])
        return found, None

    record = None
    if manifest.exists() or manifest.is_symlink():
        info = manifest.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o022):
            raise ValueError("Invalid deployment record")
        try:
            parsed = json.loads(manifest.read_text())
        except ValueError as error:
            raise ValueError("Invalid deployment record") from error
        if not isinstance(parsed, dict):
            raise ValueError("Invalid deployment record")
        record = parsed
    managed = record is not None and record.get("application_owner") == "renormterm"
    if managed:
        active_id = record.get("artifact_id")
        if not isinstance(active_id, str) or not re.fullmatch(r"[0-9a-f]{64}", active_id):
            raise ValueError("Invalid managed deployment record")
        if not upgrade and active_id != identity:
            raise ValueError(
                "A different managed RenormTerm application is active; use --upgrade to switch")
        store = data_dir.parent.resolve() / (data_dir.name + "-app")
        active_root = store / "versions" / active_id
        if record.get("root") != str(active_root):
            raise ValueError("Managed deployment record does not match its owned application")
        for check_path in (store, active_root.parent, active_root):
            info = check_path.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                raise ValueError("Unsafe managed application directory")
        marker = active_root / "application-owner.json"
        info = marker.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Invalid managed application ownership")
        if json.loads(marker.read_text()) != {"owner": "renormterm", "artifact_id": active_id}:
            raise ValueError("Managed application ownership does not match the deployment")
        launcher = active_root / "bin/renorm"
        info = launcher.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or not os.access(launcher, os.X_OK)):
            raise ValueError("Managed application launcher is unavailable")
        launch_args = ["_apply-upgrade", str(root), identity, *forwarded]
    elif upgrade:
        raise ValueError("No managed RenormTerm deployment is available to upgrade")
    else:
        if record is not None:
            checkout_root = record.get("root")
            checkout = (
                record.get("application_owner") in (None, "checkout")
                and not record.get("artifact_id")
                and isinstance(checkout_root, str)
                and Path(checkout_root).is_absolute()
                and os.path.lexists(Path(checkout_root) / ".git")
            )
            if not checkout:
                raise ValueError(
                    "Existing deployment is not a managed RenormTerm deployment or compatible Git checkout")
            existing_formats, bad = declared_formats(checkout_root)
            if existing_formats is None:
                raise ValueError(
                    f"Cannot verify existing checkout deployment: missing or invalid {bad} format declaration")
            target_formats, bad = declared_formats(root)
            if target_formats is None:
                raise ValueError(
                    f"Incompatible target application: missing or invalid {bad} format declaration")
            for label, existing in existing_formats.items():
                if target_formats[label] != existing:
                    raise ValueError(
                        f"Cannot migrate checkout deployment with incompatible {label} format: "
                        f"checkout declares {existing}, target artifact declares {target_formats[label]}")
        launcher = root / "bin/renorm"
        launch_args = ["manage", "deploy", *forwarded]
except (AttributeError, KeyError, OSError, TypeError, ValueError, tarfile.TarError) as error:
    raise SystemExit("renorm install: " + str(error))
os.execv(sys.executable, [sys.executable, "-EB", str(launcher), *launch_args])
' "$archive" "$temp" "$expected_version" "$upgrade" "$@" <&3
