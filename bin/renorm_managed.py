"""Stage verified application versions and recover an interrupted activation."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

import renorm_deployment as deployment

JOURNAL = "application-activation.json"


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
        deployment.verify_tree(destination, metadata)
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
    if not isinstance(record, dict) or set(record) != {
        "artifact_id", "old_root", "old_manifest", "new_manifest", "previous",
    }:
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
    if observed != expected and old_root and old_root != str(target):
        import renorm_maintenance as maintenance
        check_inactive(app, maintenance)
    for path, value in expected.items():
        if observed[path] != value:
            replace_link(app, path, observed[path], value)
    (app.STATE / JOURNAL).unlink()


def activate(app, current, targets, data, rollback, *, managed=False):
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
        app.install_token_write(receipt, {
            "artifact_id": json.loads(data)["artifact_id"],
            "old_root": current.get("root"),
            "old_manifest": fingerprint(previous),
            "new_manifest": fingerprint(data),
            "previous": links,
        })

        def settle():
            if not rollback.failed:
                receipt.unlink(missing_ok=True)

        rollback.callback(settle)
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
    """Keep a workspace from starting against a partially switched deployment."""
    if not hasattr(app, "MANIFEST"):
        yield
        return
    app.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(app.STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        if pending(app):
            raise RuntimeError("Recover the interrupted application activation before opening a workspace")
        current = app.manifest()
        if current.get("artifact_id") and not deployment.registered(app, current):
            raise RuntimeError("Open this workspace from the active RenormTerm deployment")
        yield
    finally:
        os.close(fd)


def check_inactive(app, maintenance):
    try:
        blockers = maintenance._uninstall_blockers(app)
        manager = app.manager()
        if os.path.lexists(manager.store):
            with manager.locked() as state:
                for name, record in state["workspaces"].items():
                    if record.get("operation") or (app.host.MANAGED and manager.scope("workspace", name) != set()):
                        blockers.append("A workspace operation or process is active or unverified")
                        break
        if app.host.MANAGED:
            for suffix in (".timer", ".service"):
                result = manager.systemctl("is-active", manager.reaper + suffix)
                if result.stdout.strip() not in ("inactive", "failed", "unknown"):
                    blockers.append("Linux reaper state is active or unverified")
                    break
    except (OSError, RuntimeError, ValueError) as error:
        raise RuntimeError("Cannot verify workspace activity") from error
    if blockers:
        raise RuntimeError("Cannot migrate while tasks are active or unverified: " + "; ".join(blockers))


def deploy(app, options):
    # Imports stay local because the ordinary Installer also uses activation.
    import renorm_maintenance as maintenance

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
    manifest_bytes(app)
    current = app.manifest()
    destination = version_path(app, metadata["artifact_id"])
    targets = app.paths(destination)
    old_root = current.get("root")
    repeat = old_root == str(destination) and current.get("artifact_id") == metadata["artifact_id"]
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
        print(f"Already deployed: {destination}")
        return 0
    if current or app.RUNTIME_DATA.exists():
        check_inactive(app, maintenance)
    if current:
        if (options.preset or options.mode or options.dep or options.feature
                or options.language or options.component or options.archives or options.local):
            raise RuntimeError("Checkout migration preserves the existing configuration and dependencies")
        stamp = app.RUNTIME_DATA / ".locks"
        if (not stamp.is_file() or stamp.is_symlink() or stamp.read_text() != app.lock_hash()
                or any(app.runtime_repairs(None).values())):
            raise RuntimeError("Existing runtime is incompatible with this artifact; repair it before migrating")
        # Refuse a runtime requiring changes to the dependency contract.
        for name in ("deps/catalog.json", "deps/compatibility.json", "deps/tools.json", "deps/apt.txt"):
            if (Path(old_root) / name).read_bytes() != (source / name).read_bytes():
                raise RuntimeError(f"Runtime dependency contract changed: {name}")
    if not options.dry_run and not options.yes and (current or options.local):
        action = "Migrate the checkout deployment" if current else "Deploy using the prepared runtime"
        if input(f"{action} to {destination}? [y/N] ").strip().lower() not in ("y", "yes"):
            raise RuntimeError("Deployment cancelled")
    stage(app, source, metadata, dry_run=options.dry_run)
    if current:
        for path, target in targets.items():
            print(f"{path} -> {target}")
        if options.dry_run:
            return 0
        check_inactive(app, maintenance)
        info = dict(current, root=str(destination), revision=metadata["revision"],
                    artifact_id=metadata["artifact_id"], application_owner="renormterm",
                    links={str(path): str(target) for path, target in targets.items()})
        with app.RollbackStack() as rollback:
            activate(app, current, targets, (json.dumps(info, indent=2) + "\n").encode(),
                     rollback, managed=True)
            rollback.pop_all()
        (app.STATE / JOURNAL).unlink()
        return 0
    options.managed_targets = targets
    with using_root(app, source if options.dry_run else destination):
        maintenance.install(app, options)
    return 0
