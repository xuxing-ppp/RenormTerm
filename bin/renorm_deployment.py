"""Application identity and the shared release integrity format."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess

ARTIFACT = "artifact.json"
OWNER = "application-owner.json"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def version_valid(value):
    return isinstance(value, str) and re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z]+(?:[.+-][0-9A-Za-z]+)*)?", value
    ) is not None


def artifact_metadata(value):
    if not isinstance(value, dict):
        raise RuntimeError("Invalid artifact metadata")
    fields = {"schema", "version", "revision", "provenance", "dirty", "files", "artifact_id"}
    if set(value) != fields or type(value["schema"]) is not int or value["schema"] != 1:
        raise RuntimeError("Unsupported artifact metadata")
    provenance = value["provenance"]
    version = value["version"]
    revision = value["revision"]
    if (provenance not in ("official", "local") or type(value["dirty"]) is not bool
            or (provenance == "official" and value["dirty"])
            or not (version_valid(version) or (provenance == "local" and version == "development"))
            or not isinstance(revision, str)
            or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision)):
        raise RuntimeError("Invalid artifact source metadata")
    files = value["files"]
    if not isinstance(files, dict) or "bin/renorm" not in files:
        raise RuntimeError("Invalid artifact file list")
    for name, record in files.items():
        path = PurePosixPath(name)
        if (not path.parts or path.is_absolute() or path.as_posix() != name
                or ".." in path.parts or "\\" in name or name in (ARTIFACT, OWNER)
                or not isinstance(record, dict) or set(record) != {"sha256", "mode"}
                or type(record["mode"]) is not int
                or record["mode"] != (0o755 if name == "bin/renorm" else 0o644)
                or not digest(record["sha256"])):
            raise RuntimeError(f"Invalid artifact file record: {name}")
    identity = sha256(canonical({k: v for k, v in value.items() if k != "artifact_id"}))
    if value["artifact_id"] != identity:
        raise RuntimeError("Artifact identity does not match its metadata")
    return value


def read_regular(root, name):
    path = root / name
    for part in PurePosixPath(name).parts[:-1]:
        root = root / part
        if not stat.S_ISDIR(root.lstat().st_mode):
            raise RuntimeError(f"Artifact path contains a non-directory: {root}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode):
            raise RuntimeError(f"Artifact member is not a regular file: {name}")
        return stream.read(), stat.S_IMODE(mode)


def verify_file(name, record, data, mode, *, extracted=False):
    expected = record["mode"]
    if extracted:
        # An extractor may narrow permissions according to the user's umask.
        mode_matches = not (mode & ~expected) and (mode & 0o100) == (expected & 0o100)
    else:
        mode_matches = mode == expected
    if not mode_matches or record["sha256"] != sha256(data):
        raise RuntimeError(f"Artifact file failed verification: {name}")


def verify_tree(root, metadata):
    for name, record in metadata["files"].items():
        verify_file(name, record, *read_regular(root, name), extracted=True)


def read_json(root, name):
    try:
        return json.loads(read_regular(root, name)[0])
    except ValueError as error:
        raise RuntimeError(f"Invalid {name}: {error}") from error


def git(root, *args):
    env = {key: value for key, value in os.environ.items()
           if key not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                          "GIT_NAMESPACE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY",
                          "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        env=env, capture_output=True, check=True, timeout=15,
    ).stdout


def registered(app, current):
    return bool(current) and current.get("root") == str(app.ROOT)


def inspect(app, current=None):
    root = app.ROOT
    artifact = artifact_metadata(read_json(root, ARTIFACT)) if os.path.lexists(root / ARTIFACT) else None
    marker = read_json(root, OWNER) if os.path.lexists(root / OWNER) else None
    external = marker == {"owner": "external"}
    managed = False
    if marker is not None and not external:
        import renorm_managed
        managed = bool(artifact and renorm_managed.owned(app, root, artifact["artifact_id"]))
        if not managed:
            raise RuntimeError("Invalid application ownership marker")
    kind = "unknown"
    if artifact:
        kind = "artifact"
    elif not external and os.path.lexists(root / ".git"):
        kind = "checkout"
    owner = "user"
    if managed:
        owner = "renormterm"
    elif external:
        owner = "external"
    elif kind == "checkout":
        owner = "checkout"
    if current is None:
        current = app.manifest() if hasattr(app, "manifest") else {}
    same_root = registered(app, current)
    identity = artifact and artifact["artifact_id"]
    matches = same_root and current.get("artifact_id") == identity
    return {
        "kind": kind, "owner": owner, "registered": matches,
        "root": str(root), "artifact": artifact, "artifact_id": identity,
    }


def revision_info(app, deployment, *, strict=False, display=True):
    artifact = deployment["artifact"]
    if artifact:
        revision = artifact["revision"]
        return {
            "version": artifact["version"], "revision": revision, "summary": revision[:12],
            "branch": None, "dirty": artifact["dirty"], "provenance": artifact["provenance"],
        }
    info = {"version": "development", "revision": None, "summary": "unrecorded",
            "branch": None, "dirty": None, "provenance": None}
    if deployment["kind"] != "checkout":
        return info
    try:
        if Path(os.fsdecode(git(app.ROOT, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve() != app.ROOT:
            raise RuntimeError("Application root is not the RenormTerm Git worktree")
        info["revision"] = git(app.ROOT, "rev-parse", "--verify", "HEAD").decode().strip()
        if display:
            summary = git(app.ROOT, "describe", "--tags", "--always", "--dirty").decode().strip()
            info.update(summary=summary, dirty=summary.endswith("-dirty"),
                        branch=git(app.ROOT, "branch", "--show-current").decode().strip() or None)
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        if strict:
            raise RuntimeError(f"Cannot inspect the RenormTerm Git worktree: {error}") from error
        current = app.manifest() if hasattr(app, "manifest") else {}
        if not info["revision"] and registered(app, current):
            info["revision"] = current.get("revision")
    if info["summary"] == "unrecorded" and info["revision"]:
        info["summary"] = info["revision"][:12]
    return info


def check_install(app, current, deployment):
    if deployment["owner"] == "external":
        raise RuntimeError("The application is externally managed")
    if deployment["kind"] == "unknown":
        raise RuntimeError("Expected a RenormTerm Git checkout or verified artifact")
    if (current and (deployment["artifact"] or current.get("artifact_id"))
            and not deployment["registered"]):
        raise RuntimeError("Deployment points to a different application or artifact")
    if deployment["artifact"] and any(
        app.ROOT.is_relative_to(getattr(app, name).resolve())
        for name in ("CONFIG", "DATA", "STATE", "CACHE")
    ):
        raise RuntimeError("Place the artifact outside RenormTerm runtime and user directories")
