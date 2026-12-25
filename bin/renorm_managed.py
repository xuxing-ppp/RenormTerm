"""Stage verified application versions and recover an interrupted activation."""

from contextlib import contextmanager
import base64
import ctypes
import json
import re
import shutil
import os
from pathlib import Path
import stat
import sys
import subprocess
import tempfile

import renorm_deployment as deployment

JOURNAL = "application-activation.json"
INDEX_VERSION = 3
DS_STORE = ".DS_Store"
LEGACY_ZSH_HISTORY = "config/shell/zsh/.zsh_history"


class LegacyProjectIndex(ValueError):
    """The project index uses an unsupported historical format."""


def read_project_index(path):
    """Read and version-check the project index without modifying it."""
    path = Path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise ValueError("Project index is a symlink")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Project index is not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Project index is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            payload = handle.read()
    finally:
        os.close(fd)
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Project index must be a JSON object")
    version = data.get("version")
    if version != INDEX_VERSION:
        if isinstance(version, int) and not isinstance(version, bool) and 1 <= version < INDEX_VERSION:
            raise LegacyProjectIndex(f"Unsupported historical project index version: {version}")
        raise ValueError("Unsupported project index version")
    return data


def private_directory(path, *, create=False):
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"Unsafe managed application directory: {path}")


def store(app):
    # The existing runtime uninstaller removes app.DATA as a whole.
    return app.DATA.parent.resolve() / (app.DATA.name + "-app")


def version_path(app, identity):
    if not deployment.digest(identity):
        raise RuntimeError("Invalid managed artifact identity")
    return store(app) / "versions" / identity


def owned(app, root, identity):
    if root != version_path(app, identity) or not os.path.lexists(root / deployment.OWNER):
        return False
    for path in (store(app), root.parent, root):
        private_directory(path)
    if (root / deployment.OWNER).lstat().st_uid != os.getuid():
        return False
    return deployment.read_json(root, deployment.OWNER) == {
        "owner": "renormterm", "artifact_id": identity,
    }


def stage(app, source, metadata, *, dry_run):
    destination = version_path(app, metadata["artifact_id"])
    for path in (store(app), destination.parent):
        if os.path.lexists(path):
            private_directory(path)
    if os.path.lexists(destination):
        if not owned(app, destination, metadata["artifact_id"]):
            raise RuntimeError(f"Conflicting unowned application directory: {destination}")
        if deployment.artifact_metadata(deployment.read_json(destination, deployment.ARTIFACT)) != metadata:
            raise RuntimeError(f"Managed application metadata changed: {destination}")
        verify_version_contents(destination, metadata, tolerate_runtime=True)
        return destination
    if dry_run:
        deployment.verify_tree(source, metadata)
        return destination
    store(app).parent.mkdir(parents=True, exist_ok=True)
    private_directory(store(app), create=True)
    private_directory(destination.parent, create=True)
    # Publish the version with its receipt in one rename. A failed activation
    # may retain a verified inactive version, which a retry can reuse.
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=destination.parent) as folder:
        staging = Path(folder) / "app"
        private_directory(staging, create=True)
        for name, record in metadata["files"].items():
            data, mode = deployment.read_regular(source, name)
            deployment.verify_file(name, record, data, mode, extracted=True)
            path = staging / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(record["mode"])
        (staging / deployment.ARTIFACT).write_bytes(deployment.canonical(metadata))
        (staging / deployment.OWNER).write_bytes(deployment.canonical({
            "owner": "renormterm", "artifact_id": metadata["artifact_id"],
        }))
        if os.path.lexists(destination):
            raise RuntimeError(f"Application directory appeared during staging: {destination}")
        staging.rename(destination)
    return destination


def manifest_bytes(app):
    if not os.path.lexists(app.MANIFEST):
        return None
    data, mode = deployment.read_regular(app.STATE, app.MANIFEST.name)
    if mode & 0o022 or app.MANIFEST.stat().st_uid != os.getuid():
        raise RuntimeError("Unsafe deployment manifest")
    return data


def fingerprint(data):
    return deployment.sha256(data) if data is not None else None


def directory_identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise RuntimeError(f"Unsafe runtime directory: {path}")
    return [info.st_dev, info.st_ino]


def activation_paths(app):
    home = Path(app.HOME)
    zdotdir = os.environ.get("ZDOTDIR")
    zsh_home = Path(zdotdir) if zdotdir and Path(zdotdir).is_absolute() else home
    return {
        "config": app.CONFIG / "config.json",
        "dependencies": app.STATE / "dependencies.json",
        "private": app.STATE / "private-installations.json",
        # Legacy journal name retained for recovery of an in-flight activation.
        "bash_hook": (home / ".bashrc").resolve(),
        "shell_bashrc": (home / ".bashrc").resolve(),
        "shell_bash_profile": (home / ".bash_profile").resolve(),
        "shell_bash_login": (home / ".bash_login").resolve(),
        "shell_profile": (home / ".profile").resolve(),
        "shell_zshrc": (zsh_home / ".zshrc").resolve(),
    }


def file_state(path):
    try:
        data, mode = deployment.read_regular(path.parent, path.name)
    except FileNotFoundError:
        return None
    return {"data": base64.b64encode(data).decode("ascii"), "mode": mode}


def activation_file(app, name, data, mode=0o600, *, expected_path=None, expected_data=...):
    path = activation_paths(app)[name]
    before = file_state(path)
    original = None if before is None else base64.b64decode(before["data"])
    if (expected_path is not None and path != expected_path
            or expected_data is not ... and original != expected_data):
        raise RuntimeError(f"Application file changed after planning: {path}")
    return {"path": str(path), "before": before,
            "after": {"data": base64.b64encode(data).decode("ascii"), "mode": mode}}


def activation_files(app, entries):
    """Validate all file snapshots and their fixed destination paths before writing."""
    if not isinstance(entries, dict):
        raise RuntimeError("Invalid application file evidence")
    paths = activation_paths(app)
    validated = []
    for name, entry in entries.items():
        path = paths.get(name)
        if (path is None or not isinstance(entry, dict)
                or entry.keys() != {"path", "before", "after"}):
            raise RuntimeError("Invalid application file evidence")
        if entry["path"] != str(path):
            if name == "shell_zshrc" and isinstance(entry["path"], str):
                raise RuntimeError(
                    "Shell hook activation path differs because ZDOTDIR changed; "
                    "restore the original ZDOTDIR before continuing")
            raise RuntimeError("Invalid application file evidence")
        for state in (entry["before"], entry["after"]):
            if state is None:
                continue
            if (not isinstance(state, dict) or state.keys() != {"data", "mode"}
                    or type(state["mode"]) is not int or not 0 <= state["mode"] <= 0o777
                    or not isinstance(state["data"], str)):
                raise RuntimeError(f"Invalid application file snapshot: {path}")
            try:
                base64.b64decode(state["data"], validate=True)
            except ValueError as error:
                raise RuntimeError(f"Invalid application file data: {path}") from error
        current = file_state(path)
        if current not in (entry["before"], entry["after"]):
            raise RuntimeError(f"Application file changed during activation: {path}")
        validated.append((path, entry, current))
    return validated


def finish_files(app, entries, committed):
    for path, entry, current in activation_files(app, entries):
        expected = entry["after" if committed else "before"]
        if current != expected:
            if file_state(path) != current:
                raise RuntimeError(f"Application file changed during activation: {path}")
            if expected is None:
                app.restore_file(path, None)
            else:
                app.restore_file(path, base64.b64decode(expected["data"]), expected["mode"])


def dependency_receipt(app):
    path = app.STATE / "dependencies.json"
    if not os.path.lexists(path):
        return None
    return deployment.read_regular(app.STATE, path.name)[0].decode()


def runtime_evidence(app, temp, receipts):
    return {
        "name": temp.name, "directory": directory_identity(temp),
        "old": directory_identity(app.RUNTIME_DATA), "new": directory_identity(temp / "runtime"),
        "receipts": list(receipts),
    }


def finish_runtime(app, evidence, committed):
    """Reconcile the runtime swap and dependency receipt with the manifest."""
    if (not isinstance(evidence, dict)
            or set(evidence) != {"name", "directory", "old", "new", "receipts"}
            or not isinstance(evidence["name"], str)
            or not re.fullmatch(r"\.candidate-[a-z0-9_]+", evidence["name"])):
        raise RuntimeError("Invalid runtime activation evidence")
    for name in ("directory", "old", "new"):
        value = evidence[name]
        if value is None and name == "old":
            continue
        if not isinstance(value, list) or len(value) != 2 or any(type(part) is not int for part in value):
            raise RuntimeError("Invalid runtime directory identity")
    receipts = evidence["receipts"]
    if (not isinstance(receipts, list) or len(receipts) != 2
            or any(value is not None and not isinstance(value, str) for value in receipts)):
        raise RuntimeError("Invalid dependency receipt evidence")
    temp = app.DATA / evidence["name"]
    live = app.RUNTIME_DATA
    candidate = temp / "runtime"
    backup = temp / "previous"
    old, new = evidence["old"], evidence["new"]
    temp_id = directory_identity(temp)
    if temp_id is not None:
        if temp_id != evidence["directory"]:
            raise RuntimeError("Runtime staging directory changed during activation")
        private_directory(temp)
    observed = dependency_receipt(app)
    if observed not in receipts:
        raise RuntimeError("Dependency receipt changed during application activation")
    current, staged, previous = (directory_identity(path) for path in (live, candidate, backup))
    if committed:
        if current != new or staged is not None or previous not in (None, old):
            raise RuntimeError("Cannot verify the committed runtime")
    else:
        prior_state = (old, new, None)
        halfway_state = (None, new, old)
        switched_state = (new, None, old)
        finished_state = (old, None, None)
        if (current, staged, previous) not in (prior_state, halfway_state, switched_state, finished_state):
            raise RuntimeError("Cannot verify the interrupted runtime swap")
        if current == new:
            live.rename(candidate)
            current = None
        if current is None and old is not None:
            backup.rename(live)
    intended = receipts[int(committed)]
    if observed != intended:
        app.restore_file(app.STATE / "dependencies.json",
                         intended.encode() if intended is not None else None)
    if temp_id is not None:
        shutil.rmtree(temp)


def link_value(path):
    if path.is_symlink():
        return str(path.readlink())
    if os.path.lexists(path):
        raise RuntimeError(f"Conflicting unowned path: {path}")
    return None


def replace_link(app, path, expected, target):
    if link_value(path) != expected:
        raise RuntimeError(f"Deployment link changed during activation: {path}")
    app.replace_deployment_link(path, target)


def pending(app):
    return os.path.lexists(app.STATE / JOURNAL)


def recover(app):
    """Resolve links using the atomic manifest write as the commit record."""
    if not pending(app):
        return
    record = deployment.read_json(app.STATE, JOURNAL)
    fields = {"artifact_id", "old_root", "old_manifest", "new_manifest", "previous"}
    if (not isinstance(record, dict) or not fields <= record.keys()
            or record.keys() - fields - {"runtime", "files"}):
        raise RuntimeError("Invalid application activation journal")
    identity = record["artifact_id"]
    target = version_path(app, identity)
    if not owned(app, target, identity):
        raise RuntimeError("Cannot verify the application activation target")
    targets = app.paths(target)
    paths = {str(path) for path in targets}
    before = record["previous"]
    if (not isinstance(before, dict) or before.keys() != paths
            or not deployment.digest(record["new_manifest"])
            or (record["old_manifest"] is not None and not deployment.digest(record["old_manifest"]))):
        raise RuntimeError("Invalid application activation evidence")
    old_root = record["old_root"]
    if old_root is not None and (not isinstance(old_root, str) or not Path(old_root).is_absolute()):
        raise RuntimeError("Invalid previous application root")
    prior_targets = app.paths(Path(old_root)) if old_root else {}
    for path in targets:
        value = before[str(path)]
        if value is not None and (path not in prior_targets or value != str(prior_targets[path])):
            raise RuntimeError(f"Invalid previous deployment link: {path}")
    digest = fingerprint(manifest_bytes(app))
    if digest not in (record["old_manifest"], record["new_manifest"]):
        raise RuntimeError("Deployment manifest changed during activation")
    observed = {}
    for path, after in targets.items():
        observed[path] = link_value(path)
        if observed[path] not in (before[str(path)], str(after)):
            raise RuntimeError(f"Deployment link changed during activation: {path}")
    committed = digest == record["new_manifest"]
    expected = {path: str(after) if committed else before[str(path)]
                for path, after in targets.items()}
    runtime = record.get("runtime")
    if (runtime and not committed) or (observed != expected and old_root and old_root != str(target)):
        import renorm_maintenance as maintenance
        check_inactive(app, maintenance)
    files = record.get("files")
    if files is not None:
        import renorm_config
        with renorm_config.locked(app, write=True):
            activation_files(app, files)
            if runtime is not None:
                finish_runtime(app, runtime, committed)
            finish_files(app, files, committed)
    elif runtime is not None:
        finish_runtime(app, runtime, committed)
    for path, value in expected.items():
        if observed[path] != value:
            replace_link(app, path, observed[path], value)
    (app.STATE / JOURNAL).unlink()
    # Successful activations settle obsolete versions here. A failed
    # activation that rolled back keeps its verified staged target for retry;
    # the next completed activation or maintenance recovery can reclaim it.
    if committed:
        import renorm_maintenance as maintenance
        maintenance.reconcile_applications(app)


def activate(app, current, targets, data, rollback, *, managed=False, runtime=None, files=None):
    previous = manifest_bytes(app)
    links = {}
    for path, target in targets.items():
        value = link_value(path)
        if value is not None and value != current.get("links", {}).get(str(path)):
            raise RuntimeError(f"Conflicting unowned path: {path}")
        links[str(path)] = value
    if managed:
        receipt = app.STATE / JOURNAL
        if pending(app):
            raise RuntimeError("Recover the interrupted application activation first")
        evidence = {
            "artifact_id": json.loads(data)["artifact_id"],
            "old_root": current.get("root"),
            "old_manifest": fingerprint(previous),
            "new_manifest": fingerprint(data),
            "previous": links,
        }
        if runtime is not None:
            evidence["runtime"] = runtime
        if files:
            if any(entry["before"] != observed for _, entry, observed in activation_files(app, files)):
                raise RuntimeError("Application files changed after staging")
            evidence["files"] = files
        app.install_token_write(receipt, evidence)

        def settle():
            if not rollback.failed:
                receipt.unlink(missing_ok=True)

        rollback.callback(settle)
    if runtime is not None:
        old, new = runtime["receipts"]
        if (dependency_receipt(app) != old or directory_identity(app.RUNTIME_DATA) != runtime["old"]
                or directory_identity(app.DATA / runtime["name"] / "runtime") != runtime["new"]):
            raise RuntimeError("Runtime or dependency receipt changed after staging")
        rollback.callback(finish_runtime, app, runtime, False)
        app.switch_runtime(app.DATA / runtime["name"])
        if old != new:
            app.restore_file(app.STATE / "dependencies.json", new.encode() if new is not None else None)
    if files:
        rollback.callback(finish_files, app, files, False)
        finish_files(app, files, True)
    for path, target in targets.items():
        original = links[str(path)]
        if original != str(target):
            replace_link(app, path, original, target)
            rollback.callback(replace_link, app, path, str(target), original)
    mode = stat.S_IMODE(app.MANIFEST.stat().st_mode) if previous is not None else 0o600
    rollback.callback(app.restore_file, app.MANIFEST, previous, mode)
    app.replace_file(app.MANIFEST, data, 0o600)


@contextmanager
def using_root(app, root):
    previous = app.ROOT
    app.ROOT = root
    try:
        yield
    finally:
        app.ROOT = previous


@contextmanager
def workspace_start(app):
    """Serialize creating a protected runtime with maintenance changes."""
    import renorm_maintenance as maintenance

    with maintenance.exclusive(app):
        if hasattr(app, "MANIFEST"):
            if pending(app):
                raise RuntimeError("Recover the interrupted application activation before opening a workspace")
            evidence = maintenance.package_transaction_evidence(app)
            if evidence and evidence.get("journal"):
                state = evidence.get("state") or "unreadable"
                message = (
                    f"An interrupted package transaction ({state}) must be recovered before "
                    "opening a workspace. Rerun the interrupted maintenance operation from an "
                    "external terminal (for example `renorm manage install`) or use Manager; "
                    "do not delete the journal, install token, or backups.")
                if evidence.get("error"):
                    message += " " + evidence["error"]
                raise RuntimeError(message)
            current = app.manifest()
            if current.get("artifact_id") and not deployment.registered(app, current):
                raise RuntimeError("Open this workspace from the active RenormTerm deployment")
        yield


def _artifact_constant(root, relative, name):
    try:
        data, _mode = deployment.read_regular(Path(root), relative)
        text = data.decode("utf-8")
    except (OSError, RuntimeError, UnicodeError):
        return None
    values = re.findall(rf"^{re.escape(name)} = ([0-9]+)$", text, re.M)
    return int(values[0]) if len(values) == 1 else None


def artifact_index_version(root):
    """Return the project-index version declared by the target artifact."""
    value = _artifact_constant(root, "bin/renorm_managed.py", "INDEX_VERSION")
    return value if value is not None else 1


def artifact_config_version(root):
    """Return the dependency-configuration version declared by an artifact."""
    value = _artifact_constant(root, "bin/renorm_config.py", "CONFIG_VERSION")
    return value if value is not None else 1


def artifact_dependency_schema_version(root):
    """Return the runtime dependency metadata schema declared by an artifact."""
    value = _artifact_constant(root, "bin/renorm_deps.py", "DEPENDENCY_SCHEMA_VERSION")
    return value if value is not None else 1


def check_artifact_compatibility(root):
    """Require the target artifact to support the current persisted formats."""
    import renorm_config
    import renorm_deps

    specs = (
        ("project index", "Project Index", "bin/renorm_managed.py",
         "INDEX_VERSION", INDEX_VERSION),
        ("dependency configuration", "Configuration", "bin/renorm_config.py",
         "CONFIG_VERSION", renorm_config.CONFIG_VERSION),
        ("runtime dependency metadata schema", "Dependency metadata schema",
         "bin/renorm_deps.py", "DEPENDENCY_SCHEMA_VERSION",
         renorm_deps.DEPENDENCY_SCHEMA_VERSION),
    )
    for label, display, relative, name, required in specs:
        value = _artifact_constant(root, relative, name)
        if value is None:
            raise RuntimeError(
                f"Cannot switch to an application that does not support the current {label} format: "
                f"the target artifact has no reliable {display} {name} declaration "
                f"(current {label} format is {required})")
        if value != required:
            raise RuntimeError(
                f"Cannot switch to an application that does not support the current {label} format: "
                f"the target artifact declares {display} {name} = {value}, "
                f"but the current {label} format is {required}; "
                "cross-format application switching is unsupported")


def _legacy_gate(app, options=None, *, prepare=False):
    import renorm_config
    if not prepare and pending(app):
        # Let the maintenance lock recover an interrupted activation first.
        return
    if renorm_config.legacy_evidence(app):
        raise RuntimeError(renorm_config.legacy_error())


def check_inactive(app, maintenance):
    try:
        blockers = maintenance._uninstall_blockers(app)
    except (OSError, RuntimeError, ValueError, AttributeError) as error:
        raise RuntimeError("Cannot verify workspace activity") from error
    if blockers:
        raise RuntimeError("Cannot switch the application while tasks are active or unverified: " + "; ".join(blockers))


def upgrade_root(app):
    """Only the interrupted switch's launcher may delegate back to the old root."""
    active, metadata = active_version(app, app.manifest())
    if active == app.ROOT:
        return active
    if pending(app) and not app.STATE.is_symlink():
        record = deployment.read_json(app.STATE, JOURNAL)
        if (isinstance(record, dict) and record.get("old_root") == str(active)
                and record.get("old_manifest") == fingerprint(manifest_bytes(app))
                and record.get("artifact_id") == app.ROOT.name
                and owned(app, app.ROOT, app.ROOT.name)
                and link_value(app.ENTRY) == str(app.ROOT / "bin/renorm")):
            # The active installer delegates to the manifest owner, which
            # validates the complete journal and recovers under its normal lock.
            deployment.verify_tree(active, metadata)
            return active
    raise RuntimeError("Run upgrade from the active RenormTerm installation")


def _active_installation(app):
    current = app.manifest()
    active, _ = active_version(app, current)
    if active != app.ROOT:
        raise RuntimeError("Run upgrade from the active RenormTerm installation")
    return current


def upgrade_artifact(app, source, options):
    raise RuntimeError(
        "Application upgrade is temporarily unavailable while dependency records "
        "are migrated to the authoritative Private record format")
    # Imports stay local because the ordinary Installer also uses activation.
    import renorm_maintenance as maintenance

    source = Path(source).resolve()
    _active_installation(app)
    _legacy_gate(app, options, prepare=options.dry_run)
    with using_root(app, source):
        metadata = deployment.inspect(app, {})["artifact"]
    if not metadata or os.path.lexists(source / deployment.OWNER):
        raise RuntimeError("Managed deployment requires an unpacked distribution artifact")
    if options.dry_run:
        if pending(app):
            raise RuntimeError("An application activation needs recovery before a new plan")
        return upgrade_locked(app, source, metadata, options, maintenance)
    with maintenance.locked(app, expected_root=app.ROOT):
        _active_installation(app)
        return upgrade_locked(app, source, metadata, options, maintenance)


def upgrade_locked(app, source, metadata, options, maintenance):
    if any(path.is_symlink()
           for path in (app.CONFIG, app.DATA, app.STATE, app.CACHE, app.RUNTIME_DATA)):
        raise RuntimeError("An XDG RenormTerm directory is itself a symlink")
    _legacy_gate(app, options, prepare=True)
    manifest_bytes(app)
    current = app.manifest()
    active_version(app, current)
    destination = version_path(app, metadata["artifact_id"])
    targets = app.paths(destination)
    if current.get("artifact_id") != metadata["artifact_id"]:
        if (options.preset or options.dep or options.feature
                or options.language or options.component or options.local):
            raise RuntimeError("Application upgrades preserve existing configuration and dependency policy")
        return change_version(app, current, source, metadata, options, maintenance)
    deployment.verify_tree(source, metadata)
    stage(app, source, metadata, dry_run=True)
    if not owned(app, destination, metadata["artifact_id"]):
        raise RuntimeError("Managed application ownership is unverified")
    if any(link_value(path) != str(target) for path, target in targets.items()):
        raise RuntimeError("Registered application links are incomplete")
    if not options.dry_run:
        maintenance.reconcile_applications(app)
    print(f"Already active: {destination}")
    return 0


def deploy(app, options):
    # Imports stay local because the ordinary Installer also uses activation.
    import renorm_maintenance as maintenance

    _legacy_gate(app, options, prepare=options.dry_run)
    source = app.ROOT
    identity = deployment.inspect(app, {})["artifact"]
    if not identity or os.path.lexists(source / deployment.OWNER):
        raise RuntimeError("Managed deployment requires an unpacked distribution artifact")
    if options.dry_run:
        if pending(app):
            raise RuntimeError("An application activation needs recovery before a new plan")
        return deploy_locked(app, source, identity, options, maintenance)
    if not options.yes and not sys.stdin.isatty():
        raise RuntimeError("Pass --yes for non-interactive installation")
    with maintenance.locked(app, deploying=True):
        return deploy_locked(app, source, identity, options, maintenance)


def deploy_locked(app, source, metadata, options, maintenance):
    if any(os.path.lexists(path) and path.is_symlink()
           for path in (app.CONFIG, app.DATA, app.STATE, app.CACHE, app.RUNTIME_DATA)):
        raise RuntimeError("An XDG RenormTerm directory is itself a symlink")
    _legacy_gate(app, options, prepare=True)
    manifest_bytes(app)
    current = app.manifest()
    destination = version_path(app, metadata["artifact_id"])
    targets = app.paths(destination)
    old_root = current.get("root")
    repeat = old_root == str(destination) and current.get("artifact_id") == metadata["artifact_id"]
    if current and not repeat:
        raise RuntimeError(
            "Application upgrade is temporarily unavailable while dependency records "
            "are migrated to the authoritative Private record format")
    if current and not repeat:
        if (current.get("artifact_id") or current.get("application_owner") not in (None, "checkout")
                or not isinstance(old_root, str) or not Path(old_root).is_absolute()
                or not os.path.lexists(Path(old_root) / ".git")
                or os.path.lexists(Path(old_root) / deployment.OWNER)):
            raise RuntimeError("Deployment is neither the same managed version nor a Git checkout")
    if current and not repeat:
        with using_root(app, Path(old_root)):
            deployment.revision_info(app, {"artifact": None, "kind": "checkout"},
                                     strict=True, display=False)
    previous_targets = app.paths(Path(old_root)) if old_root else {}
    for path in targets:
        value = link_value(path)
        if value is not None and (value != current.get("links", {}).get(str(path))
                                  or value != str(previous_targets.get(path))):
            raise RuntimeError(f"Conflicting unowned path: {path}")
    if repeat:
        stage(app, source, metadata, dry_run=True)
        if not owned(app, destination, metadata["artifact_id"]):
            raise RuntimeError("Managed application ownership is unverified")
        if any(link_value(path) != str(target) for path, target in targets.items()):
            raise RuntimeError("Registered application links are incomplete")
        if not options.dry_run:
            maintenance.reconcile_applications(app)
        print(f"Already deployed: {destination}")
        return 0
    if current or app.RUNTIME_DATA.exists():
        check_inactive(app, maintenance)
    if current:
        if (options.preset or options.dep or options.feature
                or options.language or options.component or options.archives or options.local):
            raise RuntimeError("Checkout migration preserves the existing configuration and dependencies")
        stamp = app.RUNTIME_DATA / ".locks"
        runtime_dirty = (not stamp.is_file() or stamp.is_symlink()
                         or stamp.read_text() != app.lock_hash()
                         or any(app.runtime_repairs(None).values()))
        if runtime_dirty:
            raise RuntimeError("Existing runtime is incompatible with this artifact; repair it before migrating")
        # Refuse a runtime requiring changes to the dependency contract.
        for name in ("deps/catalog.json", "deps/compatibility.json", "deps/tools.json", "deps/apt.txt"):
            if (Path(old_root) / name).read_bytes() != (source / name).read_bytes():
                raise RuntimeError(f"Runtime dependency contract changed: {name}")
        runtime_plan = None
    if not options.dry_run:
        stage(app, source, metadata, dry_run=True)
    if not options.dry_run and not options.yes and (current or options.local):
        action = "Migrate the checkout deployment" if current else "Deploy using the prepared runtime"
        if input(f"{action} to {destination}? [y/N] ").strip().lower() not in ("y", "yes"):
            raise RuntimeError("Deployment cancelled")
    if current:
        for path, target in targets.items():
            print(f"{path} -> {target}")
        if options.dry_run:
            return 0
        stage(app, source, metadata, dry_run=False)
        runtime = None
        temp = None
        try:
            if runtime_plan:
                deps, selected, actions, policy, mason, before = runtime_plan
                with using_root(app, destination):
                    temp = app.setup_runtime(
                        deps, selected, actions, False,
                        archives=getattr(options, "archives", None),
                        mason_selection=mason, prepare=True)
                if temp is not None:
                    runtime = runtime_evidence(
                        app, temp, staged_receipts(app, deps, temp, mason, before))
            check_inactive(app, maintenance)
            info = dict(current, root=str(destination), revision=metadata["revision"],
                        artifact_id=metadata["artifact_id"], application_owner="renormterm",
                        index_version=INDEX_VERSION,
                        links={str(path): str(target) for path, target in targets.items()})
            info.pop("previous_artifact_id", None)
            info.pop("python", None)
            files = {}
            with app.RollbackStack() as rollback:
                activate(app, current, targets, (json.dumps(info, indent=2) + "\n").encode(),
                         rollback, managed=True, runtime=runtime, files=files)
                rollback.pop_all()
            recover(app)
        finally:
            if temp is not None and not pending(app) and temp.exists():
                shutil.rmtree(temp)
        return 0
    stage(app, source, metadata, dry_run=options.dry_run)
    options.managed_targets = targets
    with using_root(app, source if options.dry_run else destination):
        maintenance.install(app, options)
    return 0


RUNTIME_INPUTS = (
    "deps/apt.txt", "deps/catalog.json", "deps/compatibility.json", "deps/tools.json",
    "deps/mason.txt", "deps/mason-optional.txt", "config/nvim/lazy-lock.json",
    "config/nvim/lua/renorm/bootstrap.lua", "bin/renorm_macos.swift",
)


def recorded_version(app, identity):
    root = version_path(app, identity)
    if not owned(app, root, identity):
        raise RuntimeError(f"Managed application ownership is unverified: {root}")
    metadata = deployment.artifact_metadata(deployment.read_json(root, deployment.ARTIFACT))
    if metadata["artifact_id"] != identity:
        raise RuntimeError(f"Managed application identity changed: {root}")
    return root, metadata


def active_version(app, current):
    if current.get("application_owner") != "renormterm" or not current.get("artifact_id"):
        raise RuntimeError("Application lifecycle operations require a managed RenormTerm deployment")
    root, metadata = recorded_version(app, current["artifact_id"])
    if current.get("root") != str(root):
        raise RuntimeError("The active managed application does not match the deployment record")
    return root, metadata


def verify_version_contents(root, metadata, *, tolerate_runtime=False):
    """Verify recorded files; only cleanup may tolerate known runtime state."""
    allowed = set(metadata["files"]) | {deployment.ARTIFACT, deployment.OWNER}
    directories = {str(parent) for name in allowed for parent in Path(name).parents if parent != Path(".")}
    unexpected = []
    for path in root.rglob("*"):
        name = str(path.relative_to(root))
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise RuntimeError(f"Application entry is a symlink: {path}")
        if stat.S_ISDIR(info.st_mode):
            if name not in directories:
                raise RuntimeError(f"Unexpected directory in the managed application: {name}")
            continue
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError(f"Unexpected non-regular application entry: {name}")
        if name in allowed:
            continue
        if (tolerate_runtime and info.st_uid == os.getuid()
                and (path.name == DS_STORE or name == LEGACY_ZSH_HISTORY)):
            continue
        unexpected.append(name)
    if unexpected:
        raise RuntimeError("Unrecognized files in the managed application: " + ", ".join(unexpected))
    try:
        deployment.verify_tree(root, metadata)
    except FileNotFoundError as error:
        raise RuntimeError(f"Recorded application file is missing: {error.filename}") from error


def application_cleanup_report(app, *, include_active=False):
    """Account for every version; deletable entries contain no unknown data."""
    if pending(app):
        return []
    current = app.manifest()
    versions = store(app) / "versions"
    if not os.path.lexists(versions):
        return []
    private_directory(store(app))
    private_directory(versions)
    keep = current.get("artifact_id")
    report = []
    for root in sorted(versions.iterdir()):
        try:
            info = root.lstat()
        except FileNotFoundError:
            continue
        if (root.name == DS_STORE and stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()):
            continue
        active = root.name == keep
        if active and not include_active:
            continue
        entry = {"path": root, "deletable": False, "reason": None}
        try:
            version, metadata = recorded_version(app, root.name)
            if root != version:
                raise RuntimeError("Application version is not at its owned store path")
            verify_version_contents(root, metadata, tolerate_runtime=True)
            entry["deletable"] = True
        except (OSError, RuntimeError, ValueError) as error:
            entry["reason"] = str(error)
        report.append(entry)
    return report


def deletable_version(app, root):
    """Accept recorded content plus the two known runtime-generated files."""
    try:
        version, metadata = recorded_version(app, root.name)
        if root != version:
            return False
        verify_version_contents(root, metadata, tolerate_runtime=True)
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def cleanup_candidates(app, *, include_active=False):
    return [entry["path"] for entry in application_cleanup_report(
        app, include_active=include_active) if entry["deletable"]]


def dependency_names(root):
    """Return the dependency identifiers declared by one application."""
    import renorm_config

    catalog = renorm_config.Catalog(root)
    return set(catalog.tool_names()) | set(catalog.mason)


def migrate_config(app, target, source, *, removed=(), base_config=None):
    """Normalize the user configuration for the target application."""
    import renorm_config

    if base_config is None:
        with using_root(app, source):
            old = renorm_config.load(app, renorm_config.Catalog(source))
    else:
        old = base_config
    if old is None:
        raise RuntimeError("The active RenormTerm configuration is missing; "
                           "clean reinstall RenormTerm")
    with using_root(app, target):
        catalog = renorm_config.Catalog(target)
        known = set(catalog.tool_names()) | set(catalog.mason)
        ignored = set(removed)
        old_overrides = old["dependencies"]["overrides"]
        overrides = {name: policy for name, policy in old_overrides.items()
                     if name in known and name not in ignored}
        adjusted = dict(old, dependencies={"overrides": overrides})
        new = catalog.normalized(adjusted)
        new = renorm_config.normalized_dependencies(app, new)
    if any(new[field] != adjusted[field] for field in ("dependencies", "python", "preset")):
        raise RuntimeError("The target application cannot preserve the current configuration")
    return new


def private_release_owned(app, deps, name, saved):
    """Require matching release pin, applied target and current content signature."""
    import renorm_deps

    release = deps.releases.get(name)
    if not release:
        return False
    if (saved.get("releases") or {}).get(name) != release.get("sha256"):
        return False
    selected = (saved.get("selected") or {}).get(name)
    signature = (saved.get("verified") or {}).get(name)
    if not isinstance(selected, str) or signature is None:
        return False
    tools = app.RUNTIME_DATA / "tools"
    directory = tools / name
    entry = directory / deps.release_entry(name)
    try:
        if (tools.is_symlink() or not tools.is_dir()
                or tools.lstat().st_uid != os.getuid()):
            return False
        if (directory.is_symlink() or not directory.is_dir()
                or directory.lstat().st_uid != os.getuid()):
            return False
        path = Path(selected)
        if not path.is_absolute():
            path = app.RUNTIME_DATA / path
        if path.is_symlink() or not path.is_file():
            return False
        current = directory
        for part in Path(deps.release_entry(name)).parts:
            if part in ("", ".", ".."):
                return False
            current = current / part
            if (current.is_symlink() or not current.exists()
                    or current.lstat().st_uid != os.getuid()):
                return False
        if path.resolve(strict=True) != entry.resolve(strict=True):
            return False
        if deps.private_release_target_error(name, path):
            return False
        if not renorm_deps.signature_matches(path, signature):
            return False
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def obsolete_dependency_state(app, old_root, removed):
    """Collect cleanup evidence from the previous application and runtime."""
    import renorm_deps

    removed = sorted(set(removed))
    result = {
        "removed": removed,
        "private": [],
        "mason": [],
        "packages": {},
    }
    if not removed:
        return result
    with using_root(app, old_root):
        deps = renorm_deps.Dependencies(app)
        saved = deps.saved()
        packages = deps.mason_receipts()
        for name in removed:
            if name in deps.releases and private_release_owned(app, deps, name, saved):
                result["private"].append(name)
            if name in deps.mason and deps.mason_owned(name, packages):
                result["mason"].append(name)
            package = deps.packages.get(name)
            if package:
                result["packages"][name] = package
    return result


def mason_before_upgrade(app, deps, names):
    pins = {}
    for name in ("mason.txt", "mason-optional.txt"):
        for line in (app.ROOT / "deps" / name).read_text().splitlines():
            if "@" in line:
                key, version = line.rsplit("@", 1)
                pins[key] = version
    packages = deps.mason_receipts()
    for name in names:
        existing = app.RUNTIME_DATA / "mason/packages" / name
        if os.path.lexists(existing) and not deps.mason_owned(name, packages):
            if not pins.get(name) or packages.get(name, {}).get("version") != pins[name]:
                raise RuntimeError(f"Mason {name} is user-owned; prepare the compatible package before switching")
    return packages


def staged_receipts(app, deps, temp, names, before, *, removed=(), records_changed=False):
    old = dependency_receipt(app)
    live = app.RUNTIME_DATA
    try:
        if temp is not None:
            app.RUNTIME_DATA = temp / "runtime"
        after = deps.mason_receipts()
    finally:
        app.RUNTIME_DATA = live
    for name, package in before.items():
        if not deps.mason_owned(name, before):
            if after.get(name, {}).get("receipt_sha256") != package["receipt_sha256"]:
                raise RuntimeError(f"The target would change the user-owned Mason package {name}")
    removed = None if removed is None else set(removed)
    changed = deps.sync_mason_records(names, before=before, removed=removed, packages=after, persist=False)
    records = getattr(deps, "records", None)
    if removed is not None and isinstance(records, dict):
        mason = records.get("mason")
        if isinstance(mason, dict):
            for name in sorted(removed):
                if name in mason:
                    del mason[name]
                    changed = True
    if changed or records_changed:
        return old, json.dumps(records, indent=2) + "\n"
    return old, old


def runtime_compatible(app, config, selection):
    """Probe only the required, recorded tools on the reuse path."""
    import renorm_deps

    if (not isinstance(selection, dict)
            or selection.get("schema") != renorm_deps.DEPENDENCY_SCHEMA_VERSION
            or not isinstance(selection.get("selected"), dict)
            or any(not isinstance(value, str) for value in selection["selected"].values())):
        return False
    deps = renorm_deps.Dependencies(app)
    required = deps.catalog.runtime_tools(config, "darwin" if app.host.DARWIN else "linux")
    core = renorm_deps.platform_tools(deps.catalog.core)
    choices = selection["selected"]
    try:
        with deps.observation():
            commands = app.RUNTIME_DATA / "commands"
            if commands.is_symlink():
                return False

            def resolved_target(name, path):
                if not path.is_file() or not os.access(path, os.X_OK):
                    return False
                decision = deps.resolve(name, config)
                if decision["target"] is None:
                    return False
                try:
                    return path.resolve() == Path(decision["target"]).resolve()
                except OSError:
                    return False

            for name in sorted((required & set(deps.names)) | (core - deps.mason.keys())):
                if name not in choices:
                    if name in core:
                        return False
                    continue
                value = choices[name]
                path = Path(value) if Path(value).is_absolute() else app.RUNTIME_DATA / value
                if not resolved_target(name, path) or deps.check(name, path)[1]:
                    return False
                if not renorm_deps.command_matches(app.RUNTIME_DATA, name, value):
                    return False
            for name in sorted(required & deps.mason.keys()):
                if name not in choices:
                    if name in core:
                        return False
                    continue
                executable = deps.mason[name]["executable"]
                value = choices[name]
                path = Path(value) if Path(value).is_absolute() else app.RUNTIME_DATA / value
                if not resolved_target(name, path):
                    return False
                import renorm_validation
                if not renorm_validation.probe_candidate(deps, name, path).get("ok"):
                    return False
                if (os.path.lexists(commands / executable) or name == "clangd" and choices.get(name)):
                    if not renorm_deps.command_matches(app.RUNTIME_DATA, executable, value):
                        return False
                for alias, target in renorm_deps.mason_wrapper_aliases(
                        deps, {name: value}, app.RUNTIME_DATA).items():
                    if not renorm_deps.command_matches(app.RUNTIME_DATA, alias, target):
                        return False
            for library in deps.libraries.values():
                ctypes.CDLL(library)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return False
    return True


def core_runtime_error(app, config, temp, records=None):
    """Verify every target Core dependency and binding in a staged runtime."""
    import renorm_deps
    import renorm_validation

    live = app.RUNTIME_DATA
    runtime = Path(temp) / "runtime"
    app.RUNTIME_DATA = runtime
    try:
        deps = renorm_deps.Dependencies(app)
        if isinstance(records, dict):
            deps.records = json.loads(json.dumps(records))
            deps.owned_packages = None
        for name in sorted(renorm_deps.platform_tools(deps.catalog.core)):
            decision = deps.resolve(name, config, probe=True, recheck=True)
            if decision["status"] != "compatible" or decision["target"] is None:
                return f"{name}: {decision['error'] or 'target Core dependency is unavailable'}"
            target = decision["target"]
            aliases = None
            if name in deps.mason:
                aliases = renorm_deps.mason_wrapper_aliases(
                    deps, {name: deps.encode(Path(target))}, runtime)
            ok, _applied, error = renorm_validation.binding_state(
                deps, name, target, aliases=aliases, primary=name not in deps.mason)
            if not ok:
                return f"{name}: target Core execution binding is invalid: {error}"
        for library in deps.libraries.values():
            ctypes.CDLL(library)
        return None
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        return f"Could not verify target Core dependencies: {error}"
    finally:
        app.RUNTIME_DATA = live


def cleanup_dependency_records(deps, cleanup):
    """Remove obsolete internal records without touching external software."""
    removed = set(cleanup.get("removed") or ())
    records = getattr(deps, "records", None)
    if not removed or not isinstance(records, dict):
        return False
    before = (deps.snapshot_records() if hasattr(deps, "snapshot_records")
              else json.loads(json.dumps(records)))
    for section in ("files", "private_files", "brew"):
        values = records.get(section)
        if isinstance(values, dict):
            for name in removed:
                values.pop(name, None)
    remaining_packages = set((getattr(deps, "packages", None) or {}).values())
    for name, package in (cleanup.get("packages") or {}).items():
        if package in remaining_packages:
            continue
        for section in ("apt", "apt_identity"):
            values = records.get(section)
            if isinstance(values, dict):
                values.pop(package, None)
    return deps.records != before


def change_version(app, current, source, metadata, options, maintenance):
    import renorm_config

    _legacy_gate(app, options, prepare=True)
    if os.path.lexists(maintenance._clean_journal(app)):
        raise RuntimeError("Recover the interrupted cleanup before switching the application")
    if any(path.is_symlink() for path in (app.CONFIG, app.DATA, app.STATE, app.CACHE, app.RUNTIME_DATA)):
        raise RuntimeError("An XDG RenormTerm directory is itself a symlink")
    active, old = active_version(app, current)
    if old["artifact_id"] == metadata["artifact_id"]:
        raise RuntimeError("The requested application version is already active")
    if isinstance(metadata.get("files"), dict):
        verify_version_contents(source, metadata)
    check_artifact_compatibility(source)
    check_inactive(app, maintenance)
    destination = stage(app, source, metadata, dry_run=True)
    deployment.verify_tree(active, old)
    snapshot = renorm_config.snapshot(app)
    removed = sorted(dependency_names(active) - dependency_names(source))
    added = sorted(dependency_names(source) - dependency_names(active))
    with using_root(app, active):
        old_config = renorm_config.load(app, renorm_config.Catalog(active))
    config = migrate_config(app, source, active, removed=removed, base_config=old_config)
    old_overrides = ((old_config or {}).get("dependencies") or {}).get("overrides") or {}
    new_overrides = (config.get("dependencies") or {}).get("overrides") or {}
    removed_overrides = sorted(name for name in old_overrides if name not in new_overrides)
    cleanup = obsolete_dependency_state(app, active, removed)
    cleanup.update(added=added, overrides=removed_overrides)
    config_changed = config != old_config
    config_data = (json.dumps(config, indent=2) + "\n").encode() if config_changed else None
    drift = [name for name in RUNTIME_INPUTS
             if old["files"].get(name) != metadata["files"].get(name)]
    targets = app.paths(destination)
    expected = {str(path): str(target) for path, target in app.paths(active).items()}
    if current.get("links") != expected or any(link_value(Path(path)) != target
                                               for path, target in expected.items()):
        raise RuntimeError("Active application links changed; repair them before switching")
    print(f'Upgrade application: {old["version"]} ({old["artifact_id"][:12]})'
          f' -> {metadata["version"]} ({metadata["artifact_id"][:12]})')
    runtime_plan = None
    removed_set = set(removed)
    previous_ephemeral = getattr(app, "_renorm_ephemeral_probes", False)
    app._renorm_ephemeral_probes = True
    try:
        with using_root(app, source):
            stamp = app.RUNTIME_DATA / ".locks"
            selection = app.Manager.read_json(app.RUNTIME_DATA / "dependencies.json")
            if (drift or removed or added or not stamp.is_file() or stamp.is_symlink()
                    or stamp.read_text() != app.lock_hash()
                    or any(app.runtime_repairs(None).values())
                    or not runtime_compatible(app, config, selection)):
                if drift:
                    print("Changed runtime inputs: " + ", ".join(drift))
                settings = maintenance._install_options(
                    config, dry_run=True, archives=getattr(options, "archives", None), pilot=True)
                settings.application_upgrade = True
                settings.yes = True
                settings.application_base_config = old_config
                settings.added_dependencies = set(added)
                settings.removed_dependencies = removed_set
                settings.removed_private_dependencies = set(cleanup["private"])
                settings.removed_mason_dependencies = set(cleanup["mason"])
                settings.removed_dependency_packages = dict(cleanup["packages"])
                settings.removed_overrides = list(removed_overrides)
                # Plan only; mutation stays in the activation transaction below.
                deps, selected, actions, policy = app.dependency_plan(settings)
                if settings.plan_blockers:
                    raise RuntimeError("; ".join(settings.plan_blockers))
                mason_selection = [
                    name for name in (getattr(settings, "mason_selection", None) or [])
                    if name not in removed_set]
                settings.mason_selection = mason_selection
                for name in removed_set:
                    selected.pop(name, None)
                before = mason_before_upgrade(app, deps, mason_selection)
                runtime_plan = deps, selected, actions, policy, mason_selection, before, cleanup
            else:
                print("Reuse the current private runtime.")
    finally:
        if not previous_ephemeral:
            app.__dict__.pop("_renorm_ephemeral_probes", None)
    if options.dry_run:
        return 0
    if not options.yes:
        if not sys.stdin.isatty():
            raise RuntimeError("Pass --yes for non-interactive application switching")
        if input("Upgrade the application and apply the reviewed runtime changes? [y/N] ").strip().lower() not in ("y", "yes"):
            raise RuntimeError("Application switch cancelled")
    temp = None
    try:
        stage(app, source, metadata, dry_run=False)
        runtime = None
        receipt_update = None
        with using_root(app, destination):
            if runtime_plan:
                deps, selected, actions, policy, mason, before, cleanup = runtime_plan
                removed_set = set(cleanup.get("removed") or ())
                temp = app.setup_runtime(
                    deps, selected, actions, False,
                    archives=getattr(options, "archives", None),
                    mason_selection=mason, prepare=True,
                    drop=set(cleanup.get("private") or ()),
                    prune_mason=set(cleanup.get("mason") or ()),
                    retired=removed_set,
                    removed_mason=set(cleanup.get("mason") or ()))
                records_changed = cleanup_dependency_records(deps, cleanup)
                if temp is not None:
                    receipts = staged_receipts(
                        app, deps, temp, mason, before, removed=removed_set,
                        records_changed=records_changed)
                    if hasattr(deps, "resolve"):
                        error = core_runtime_error(
                            app, config, temp, getattr(deps, "records", None))
                        if error:
                            raise RuntimeError(
                                "Target Core dependencies are not compatible after staging: "
                                + error)
                    runtime = runtime_evidence(app, temp, receipts)
                elif removed_set or records_changed:
                    receipts = staged_receipts(
                        app, deps, None, mason, before, removed=removed_set,
                        records_changed=records_changed)
                    if receipts[0] != receipts[1]:
                        receipt_update = receipts[1]
        check_inactive(app, maintenance)
        info = dict(current, root=str(destination), revision=metadata["revision"],
                    artifact_id=metadata["artifact_id"],
                    index_version=INDEX_VERSION,
                    links={str(path): str(target) for path, target in targets.items()})
        info.pop("previous_artifact_id", None)
        info.pop("python", None)
        with renorm_config.locked(app):
            if renorm_config.snapshot(app) != snapshot:
                raise RuntimeError("Configuration changed during staging; review the application switch again")
            files = {}
            if config_changed:
                files["config"] = activation_file(
                    app, "config", config_data, expected_data=snapshot)
            if receipt_update is not None:
                files["dependencies"] = activation_file(
                    app, "dependencies", receipt_update.encode())
            with app.RollbackStack() as rollback:
                activate(app, current, targets, deployment.canonical(info), rollback, managed=True,
                         runtime=runtime, files=files)
                rollback.pop_all()
        recover(app)
    finally:
        if temp is not None and not pending(app) and temp.exists():
            shutil.rmtree(temp)
    return 0
