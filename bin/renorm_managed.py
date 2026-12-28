"""Stage verified application versions and recover an interrupted activation."""

from contextlib import contextmanager
import hashlib
import io
import json
import re
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile

import renorm_deployment as deployment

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


def link_value(path):
    if path.is_symlink():
        return str(path.readlink())
    if os.path.lexists(path):
        raise RuntimeError(f"Conflicting unowned path: {path}")
    return None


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
            current = app.manifest()
            if current.get("artifact_id") and not deployment.registered(app, current):
                raise RuntimeError("Open this workspace from the active RenormTerm deployment")
            import renorm_install
            evidence = renorm_install.transaction_evidence(app)
            if evidence:
                detail = evidence.get("error") or (
                    f"state={evidence.get('state')} | root={evidence.get('root')}")
                raise RuntimeError(
                    "An interrupted installation transaction must be recovered before opening "
                    f"a workspace. Rerun the installation from an external terminal or use "
                    f"Manager; the journal and backups were preserved at {evidence['journal']} "
                    f"({detail})")
        yield


def _artifact_constant(root, relative, name):
    try:
        data, _mode = deployment.read_regular(Path(root), relative)
        text = data.decode("utf-8")
    except (OSError, RuntimeError, UnicodeError):
        return None
    values = re.findall(rf"^{re.escape(name)} = ([0-9]+)$", text, re.M)
    return int(values[0]) if len(values) == 1 else None


def check_artifact_compatibility(root):
    """Require the target artifact to support the current persisted formats."""
    import renorm_config
    import renorm_deps
    import renorm_private
    import renorm_install

    specs = (
        ("project index", "Project Index", "bin/renorm_managed.py",
         "INDEX_VERSION", INDEX_VERSION),
        ("dependency configuration", "Configuration", "bin/renorm_config.py",
         "CONFIG_VERSION", renorm_config.CONFIG_VERSION),
        ("runtime dependency metadata schema", "Dependency metadata schema",
         "bin/renorm_deps.py", "DEPENDENCY_SCHEMA_VERSION",
         renorm_deps.DEPENDENCY_SCHEMA_VERSION),
        ("private installation records", "Private installation records",
         "bin/renorm_private.py", "SCHEMA_VERSION",
         renorm_private.SCHEMA_VERSION),
        ("installation journal", "Installation journal", "bin/renorm_install.py",
         "JOURNAL_VERSION", renorm_install.JOURNAL_VERSION),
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


RELEASE_BASE = "https://github.com/xuxing-ppp/RenormTerm/releases"
RELEASE_VERSION = re.compile(
    r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z]+(?:[.+-][0-9A-Za-z]+)*)?")


def extract_upgrade_archive(archive, destination):
    """Verify one application archive and its sidecar, then extract it safely."""
    archive = Path(archive)
    destination = Path(destination)
    data = archive.read_bytes()
    checksum_path = archive.with_name(archive.name + ".sha256")
    checksum = checksum_path.read_text()
    if checksum != deployment.sha256(data) + "  " + archive.name + "\n":
        raise RuntimeError("archive SHA-256 does not match")
    if os.path.lexists(destination):
        raise RuntimeError(f"upgrade staging destination already exists: {destination}")
    destination.mkdir(mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        files = {}
        for member in tar:
            if member.type != tarfile.REGTYPE or not member.name.startswith("renormterm/"):
                raise RuntimeError("unexpected archive member: " + member.name)
            relative = member.name[len("renormterm/"):]
            path = Path(relative)
            if (not path.parts or path.is_absolute() or ".." in path.parts
                    or "\\" in relative or relative in files or relative.startswith("/")):
                raise RuntimeError("unsafe or duplicate archive path: " + relative)
            files[relative] = member
        artifact = files.pop("artifact.json", None)
        if artifact is None:
            raise RuntimeError("archive is missing artifact metadata")
        metadata = json.load(tar.extractfile(artifact))
        identity = metadata.pop("artifact_id")
        if deployment.sha256(deployment.canonical(metadata)) != identity:
            raise RuntimeError("artifact identity does not match its metadata")
        if set(files) != set(metadata.get("files") or {}):
            raise RuntimeError("archive members differ from artifact metadata")
        if "bin/renorm" not in files:
            raise RuntimeError("archive is missing bin/renorm")
        metadata["artifact_id"] = identity
        metadata = deployment.artifact_metadata(metadata)
        for name, member in files.items():
            mode = 0o755 if name == "bin/renorm" else 0o644
            if member.mode != mode:
                raise RuntimeError("unexpected archive permissions: " + name)
            content = tar.extractfile(member).read()
            record = metadata["files"][name]
            if record["mode"] != mode or deployment.sha256(content) != record["sha256"]:
                raise RuntimeError("artifact file failed verification: " + name)
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(content)
            path.chmod(mode)
    (destination / deployment.ARTIFACT).write_bytes(deployment.canonical(metadata))
    return metadata


def download_upgrade_archive(version, directory):
    """Download an official release archive and checksum into a private directory."""
    import urllib.request

    directory = Path(directory)
    version_text = None if version in (None, "") else str(version)
    if version_text is None:
        with urllib.request.urlopen(RELEASE_BASE + "/latest", timeout=30) as response:
            location = response.geturl()
    else:
        tag = version_text if version_text.startswith("v") else "v" + version_text
        location = RELEASE_BASE + "/tag/" + tag
    prefix = RELEASE_BASE + "/tag/"
    if not isinstance(location, str) or not location.startswith(prefix):
        raise RuntimeError("the requested GitHub Release is unavailable")
    tag = location[len(prefix):]
    expected_version = tag.lstrip("v")
    if not RELEASE_VERSION.fullmatch(expected_version):
        raise RuntimeError("invalid release version: " + tag)
    if version_text is None and "-" in expected_version.split("+", 1)[0]:
        raise RuntimeError("the latest release must be stable")
    archive = directory / f"renormterm-{expected_version}.tar.gz"
    url = RELEASE_BASE + "/download/" + tag + "/" + archive.name
    with urllib.request.urlopen(url, timeout=30) as response:
        archive.write_bytes(response.read())
    with urllib.request.urlopen(url + ".sha256", timeout=30) as response:
        archive.with_name(archive.name + ".sha256").write_bytes(response.read())
    return archive


def _legacy_gate(app, options=None, *, prepare=False):
    import renorm_config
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
    """Only an interrupted switch's launcher may delegate back to the old root."""
    active, metadata = active_version(app, app.manifest())
    if active == app.ROOT:
        return active
    import renorm_install
    if (renorm_install.transaction_pending(app) and not app.STATE.is_symlink()
            and deployment.digest(app.ROOT.name)):
        root, target = recorded_version(app, app.ROOT.name)
        if root == app.ROOT:
            # The interrupted install transaction still points at the old active
            # manifest root. Delegate to it so recovery runs under its normal lock.
            deployment.verify_tree(active, metadata)
            return active
    raise RuntimeError("Run upgrade from the active RenormTerm installation")


def _active_installation(app):
    current = app.manifest()
    active, metadata = active_version(app, current)
    if active != app.ROOT:
        raise RuntimeError("Run upgrade from the active RenormTerm installation")
    return current, metadata


@contextmanager
def _ephemeral_probes(app):
    had = hasattr(app, "_renorm_ephemeral_probes")
    previous = getattr(app, "_renorm_ephemeral_probes", False)
    app._renorm_ephemeral_probes = True
    try:
        yield
    finally:
        if had:
            app._renorm_ephemeral_probes = previous
        else:
            delattr(app, "_renorm_ephemeral_probes")


def _upgrade_item(renorm_install, name, **fields):
    item = {
        "name": name,
        "provider": "private",
        "backend": None,
        "source": None,
        "version": None,
        "target": None,
        "action": "blocked",
        "selected": False,
        "additional": False,
        "type": "recorded-maintenance",
        "type_label": renorm_install.TYPE_LABELS["recorded-maintenance"],
        "reason": "",
        "chain": [name],
        "error": "",
        "archive": None,
        "health": None,
        "health_reason": None,
    }
    item.update(fields)
    if item.get("type") in renorm_install.TYPE_LABELS:
        item["type_label"] = renorm_install.TYPE_LABELS[item["type"]]
    return item


def _upgrade_target_details(app, name, backend, deps, archives, records, renorm_private):
    if backend == renorm_private.BACKEND_RELEASE:
        release = deps.releases.get(name)
        if release is None:
            return None
        archive = None
        source = release["url"]
        if archives is not None:
            candidate = archives / source.rsplit("/", 1)[-1]
            if candidate.is_file() and not candidate.is_symlink():
                archive = str(candidate)
                source = str(candidate)
        return {
            "backend": backend,
            "source": source,
            "archive": archive,
            "version": release.get("version") or source.rsplit("/", 1)[-1],
            "target": str(Path(app.RUNTIME_DATA) / "tools" / name
                           / deps.release_entry(name)),
        }
    if backend == renorm_private.BACKEND_MASON:
        if name not in deps.mason:
            return None
        version = renorm_private.mason_targets(app, [name], records=records)[name]
        executable = deps.mason[name]["executable"]
        return {
            "backend": backend,
            "source": f"Mason package {name}" + (f"@{version}" if version else ""),
            "archive": None,
            "version": version,
            "target": str(Path(app.RUNTIME_DATA) / "mason/bin" / executable),
        }
    return None


def _plan_upgrade(app, source, metadata, options):
    import renorm_config
    import renorm_deps
    import renorm_install
    import renorm_private

    source = Path(source).resolve()
    active_root = Path(app.ROOT).resolve()
    current_manifest = app.manifest()
    active_root_recorded, active_metadata = active_version(app, current_manifest)
    if Path(active_root_recorded).resolve() != active_root:
        raise RuntimeError("Run upgrade from the active RenormTerm installation")
    old_catalog = renorm_config.Catalog(active_root)
    old_config = renorm_config.load(app, old_catalog)
    if old_config is None:
        raise RuntimeError("The active RenormTerm configuration is missing")
    records = renorm_private.load(app)
    old_deps = renorm_deps.Dependencies(app)
    target_catalog = renorm_config.Catalog(source)
    old_names = set(old_catalog.tool_names())
    target_names = set(target_catalog.tool_names())
    removed_names = sorted(
        (old_names - target_names)
        | {name for name in records["installations"] if name not in target_names})
    archives = Path(options.archives) if getattr(options, "archives", None) else None
    platform = "darwin" if app.host.DARWIN else "linux"
    destination = version_path(app, metadata["artifact_id"])
    items = []
    blockers = []
    removed_private = []

    for name in removed_names:
        record = records["installations"].get(name)
        provider = ((old_config.get("dependencies") or {}).get("providers") or {}).get(
            name, "shared")
        if record is not None:
            backend = record["backend"]
        elif name in old_deps.releases:
            backend = renorm_private.BACKEND_RELEASE
        elif name in old_deps.mason:
            backend = renorm_private.BACKEND_MASON
        else:
            backend = None
        if backend is None:
            items.append(_upgrade_item(
                renorm_install, name, provider=provider, action="remove-config",
                type="removed-reference",
                reason="Dependency removed from the target Catalog; only RenormTerm "
                       "configuration references are dropped and external Shared "
                       "software is never modified"))
            continue
        try:
            path = renorm_install._dedicated_path(
                app.RUNTIME_DATA, name, backend)
            if record is not None and Path(record["location"]) != Path(path):
                raise renorm_install.InstallError(
                    "recorded location is outside the dedicated Private directory: "
                    + str(record["location"]))
            present_directory = os.path.lexists(path)
            if record is None and not present_directory:
                items.append(_upgrade_item(
                    renorm_install, name, provider=provider, action="remove-config",
                    type="removed-reference",
                    reason="Dependency removed from the target Catalog; no Private "
                           "installation directory or record remains, so only "
                           "configuration references are dropped"))
                continue
            items.append(_upgrade_item(
                renorm_install, name, provider=provider, backend=backend,
                source=(f"Recorded Private {backend} installation at {record['location']}"
                        if record is not None else
                        f"Unrecorded Private directory {path}"),
                version=(record or {}).get("version"),
                target=str(path), action="remove", type="removed-private",
                reason="Dependency removed from the target Catalog; remove its complete "
                       "Private dedicated directory, installation record and obsolete "
                       "Provider configuration in the upgrade transaction"))
            removed_private.append({
                "name": name, "backend": backend, "path": str(path),
                "record": record is not None,
                "directory": bool(present_directory),
            })
        except (renorm_install.InstallError, OSError, RuntimeError) as error:
            message = f"{name}: unsafe dedicated installation path: {error}"
            blockers.append(message)
            items.append(_upgrade_item(
                renorm_install, name, provider=provider, backend=backend,
                action="blocked", type="removed-private", error=message,
                reason="Dependency removed from the target Catalog, but its Private "
                       "dedicated path cannot be removed safely; evidence is preserved"))

    applicable_core = sorted(
        set(target_catalog.core)
        & set(renorm_deps.platform_tools(set(target_catalog.core))))
    new_names = sorted(target_names - old_names)
    members = {}
    with using_root(app, source):
        target_deps = renorm_deps.Dependencies(app)
        providers = {
            name: policy for name, policy in
            old_config["dependencies"]["providers"].items() if name in target_names
        }
        features = {
            identifier: old_config["features"].get(identifier, True)
            for identifier in target_catalog.features
        }
        languages = {
            identifier: {
                role: (old_config["languages"].get(identifier) or {}).get(role, True)
                for role in language.get("components", {})
            }
            for identifier, language in target_catalog.languages.items()
        }
        base_config = {
            "version": renorm_config.CONFIG_VERSION,
            "features": features,
            "languages": languages,
            "dependencies": {"providers": providers},
            "python": json.loads(json.dumps(old_config["python"])),
        }
        new_config = target_catalog.normalized(renorm_config.initialize_providers(
            app, base_config, catalog=target_catalog, deps=target_deps))
        config_changed = new_config != old_config

        for name in sorted(set(records["installations"]) - set(removed_names)):
            record = records["installations"][name]
            provider = new_config["dependencies"]["providers"][name]
            state = renorm_private.health(app, name, records)
            item = _upgrade_item(
                renorm_install, name, provider=provider,
                health=state["status"], health_reason=state.get("reason"))
            if state["status"] == renorm_private.PENDING:
                error = (f"installation cannot be verified right now; recheck later: "
                         + str(state.get("detail") or state.get("reason")))
                item.update(action="blocked", error=error)
                blockers.append(f"{name}: {error}")
            elif state.get("reason") == "unsafe-path":
                error = ("unsafe dedicated installation path: "
                         + str(state.get("detail") or state.get("reason")))
                item.update(action="blocked", error=error)
                blockers.append(f"{name}: {error}")
            else:
                healthy = state["status"] == renorm_private.HEALTHY
                incompatibility = ""
                decision = None
                if healthy:
                    decision = target_deps.resolve(
                        name, new_config, policy="private", probe=True, recheck=True)
                    if (decision.get("status") != "compatible"
                            or decision.get("target") is None):
                        healthy = False
                        incompatibility = str(
                            decision.get("error") or "target specification is incompatible")
                if healthy:
                    item.update(
                        action="reuse", backend=record["backend"],
                        source=f"Recorded Private {record['backend']} installation at "
                               f"{record['location']}",
                        version=record["version"], target=str(decision["target"]),
                        type="reused-private",
                        reason="Recorded Private installation is healthy for the target "
                               "specification; reuse without reinstalling")
                else:
                    reason = (state.get("reason") if state["status"] == renorm_private.BROKEN
                              else "incompatible")
                    if incompatibility:
                        detail = incompatibility
                    else:
                        detail = str(state.get("detail") or "")
                    details = _upgrade_target_details(
                        app, name, record["backend"], target_deps, archives,
                        records, renorm_private)
                    if details is None:
                        error = (f"{name}: recorded Private backend "
                                 f"{record['backend']} is unavailable in the target application")
                        item.update(action="blocked", error=error)
                        blockers.append(error)
                    else:
                        item.update(
                            action="refresh", additional=True,
                            reason=f"Recorded Private installation requires refresh for "
                                   f"the target specification ({reason}): {detail}",
                            **details)
            items.append(item)
            members[name] = item

        for name in applicable_core:
            provider = new_config["dependencies"]["providers"][name]
            existing = members.get(name)
            if provider == "shared":
                decision = target_deps.resolve(
                    name, new_config, probe=True, recheck=True)
                result = decision.get("result") or {}
                target = decision.get("target")
                if (decision.get("status") == "compatible" and target is not None):
                    if existing is not None:
                        existing["reason"] = (
                            existing["reason"]
                            + f"; configured Shared Core Provider verified at {target}")
                        existing["configured_core_provider"] = "shared"
                    else:
                        item = _upgrade_item(
                            renorm_install, name, provider="shared", backend="Shared",
                            source=f"Shared installation {target}",
                            version=result.get("version"), target=str(target),
                            action="verify-shared", type="selected-core",
                            reason="Applicable Core dependency verified from the configured "
                                   "Shared Provider; verify only and reuse")
                        items.append(item)
                        members[name] = item
                else:
                    error = str(decision.get("error")
                                or "configured Shared Provider is missing or incompatible")
                    message = f"{name}: configured Shared Core Provider is unavailable: {error}"
                    blockers.append(message)
                    items.append(_upgrade_item(
                        renorm_install, name, provider="shared", action="blocked",
                        type="selected-core", error=error,
                        reason="Applicable Core dependency must be usable after Upgrade "
                               "from the configured Shared Provider"))
            elif existing is not None:
                if existing["action"] == "blocked":
                    continue
                continue
            else:
                if name in target_deps.releases:
                    backend = renorm_private.BACKEND_RELEASE
                elif name in target_deps.mason:
                    backend = renorm_private.BACKEND_MASON
                else:
                    error = f"{name}: no supported Private installation backend is available"
                    blockers.append(error)
                    items.append(_upgrade_item(
                        renorm_install, name, provider="private", action="blocked",
                        type="upgrade-core", error=error,
                        reason="Applicable Private Core dependency cannot be installed"))
                    continue
                details = _upgrade_target_details(
                    app, name, backend, target_deps, archives,
                    records, renorm_private)
                reason = (
                    "New applicable Core dependency required after application upgrade; "
                    "not explicitly selected"
                    if name in new_names else
                    "Applicable Private Core dependency is not installed; Upgrade restores "
                    "it to guarantee Core availability")
                item = _upgrade_item(
                    renorm_install, name, provider="private", additional=True,
                    action="install", type="upgrade-core", reason=reason, **details)
                items.append(item)
                members[name] = item

        for name in new_names:
            if name in applicable_core or name in members:
                continue
            provider = new_config["dependencies"]["providers"][name]
            if provider == "shared":
                decision = target_deps.resolve(
                    name, new_config, probe=True, recheck=True)
                result = decision.get("result") or {}
                target = decision.get("target")
                if (decision.get("status") == "compatible" and target is not None):
                    item = _upgrade_item(
                        renorm_install, name, provider="shared", backend="Shared",
                        source=f"Shared installation {target}",
                        version=result.get("version"), target=str(target),
                        action="verify-shared", type="new-optional",
                        reason="New Optional dependency is already available from the "
                               "configured Shared Provider; no installation is performed")
                else:
                    item = _upgrade_item(
                        renorm_install, name, provider="shared", backend="Shared",
                        action="optional", type="new-optional",
                        reason="New Optional dependency is not installed by Upgrade; "
                               "the configured Shared Provider is currently unavailable")
            else:
                item = _upgrade_item(
                    renorm_install, name, provider="private",
                    action="optional", type="new-optional",
                    reason="New Optional dependency is not installed by Upgrade; "
                           "install it explicitly if wanted")
            items.append(item)
            members[name] = item

    installations = [item for item in items
                     if item["action"] in ("install", "refresh")]
    additional = [item for item in installations if item["additional"]]
    reuse = [item for item in items if item["action"] in ("reuse", "verify-shared")]
    blocked = [item for item in items if item["action"] == "blocked"]
    drift = [name for name in RUNTIME_INPUTS
             if active_metadata["files"].get(name) != metadata["files"].get(name)]
    lazy_sync = (
        any(name in drift for name in (
            "config/nvim/lazy-lock.json",
            "config/nvim/lua/renorm/bootstrap.lua"))
        or ("config/nvim/starter/lazy-lock.json" in drift and not os.path.lexists(app.CONFIG / "editor"))
        or any(item["name"] == "nvim" for item in installations))
    native_rebuild = False
    if app.host.DARWIN:
        expected = metadata["files"].get("bin/renorm_macos.swift", {}).get("sha256")
        stamp = app.RUNTIME_DATA / "native/.source"
        helper = app.RUNTIME_DATA / "native/renorm-macos"
        try:
            native_rebuild = not (
                helper.is_file() and os.access(helper, os.X_OK)
                and stamp.is_file() and stamp.read_text() == expected)
        except OSError:
            native_rebuild = True
    runtime_changed = bool(installations or removed_private or lazy_sync or native_rebuild)
    if runtime_changed:
        import renorm_maintenance
        renorm_maintenance.protect_editor(app, [app.RUNTIME_DATA])
    mason_selection = sorted(
        {name for name, record in records["installations"].items()
         if record.get("backend") == renorm_private.BACKEND_MASON
         and name not in removed_names}
        | {item["name"] for item in installations
           if item["backend"] == renorm_private.BACKEND_MASON})
    activity = renorm_install._activity_blocker(app, "upgrading the application")
    if activity:
        blockers.append(activity)
    return {
        "kind": "upgrade",
        "platform": platform,
        "current": {
            "artifact_id": active_metadata["artifact_id"],
            "version": active_metadata["version"],
            "revision": active_metadata["revision"],
            "root": str(active_root),
        },
        "target": {
            "artifact_id": metadata["artifact_id"],
            "version": metadata["version"],
            "revision": metadata["revision"],
            "root": str(destination),
            "source": str(source),
        },
        "config": new_config,
        "previous_config": old_config,
        "config_changed": config_changed,
        "config_snapshot": renorm_install._config_digest(app),
        "records_digest": renorm_install._records_digest(app),
        "core": applicable_core,
        "items": items,
        "installations": installations,
        "additional": additional,
        "reuse": reuse,
        "blocked": blocked,
        "removed": [item for item in items
                    if item["action"] in ("remove", "remove-config")],
        "removed_dependencies": removed_names,
        "removed_private": removed_private,
        "blockers": blockers,
        "errors": [],
        "archives": str(archives) if archives is not None else None,
        "runtime_inputs_changed": drift,
        "runtime_changed": runtime_changed,
        "lazy_sync": lazy_sync,
        "native_rebuild": native_rebuild,
        "mason_selection": mason_selection,
    }


def plan_upgrade(app, source, metadata, options=None):
    """Plan one complete application upgrade without writing persistent state."""
    with _ephemeral_probes(app):
        return _plan_upgrade(app, source, metadata, options)


def _validate_active_links(app, current, active):
    targets = app.paths(active)
    expected = {str(path): str(target) for path, target in targets.items()}
    if current.get("links") != expected:
        raise RuntimeError("Active application links changed; repair them before switching")
    for path, target in targets.items():
        if link_value(path) != str(target):
            raise RuntimeError("Active application links changed; repair them before switching")


UPGRADE_ENTRY = "bin/renorm_upgrade_v1.py"


def upgrade_target(source, identity):
    from renorm_manager import PlanChanged

    if not source.is_dir() or source.is_symlink() or os.path.lexists(source / deployment.OWNER):
        raise RuntimeError("Upgrade requires an unpacked distribution artifact")
    metadata = deployment.artifact_metadata(deployment.read_json(source, deployment.ARTIFACT))
    if metadata["artifact_id"] != identity:
        raise PlanChanged("The target application changed. Review the upgrade again.")
    verify_version_contents(source, metadata)
    check_artifact_compatibility(source)
    if UPGRADE_ENTRY not in metadata["files"]:
        raise RuntimeError("Target application does not support upgrade protocol v1")
    return metadata


def _run_target(app, source, request):
    import renorm_manager

    review = request["mode"] == "review"
    result = subprocess.run(
        [sys.executable, "-IB", str(source / UPGRADE_ENTRY), json.dumps(request)],
        capture_output=review, text=True, timeout=180 if review else None)
    if request["mode"] == "cli":
        return result.returncode
    if result.returncode == renorm_manager.PLAN_CHANGED:
        raise renorm_manager.PlanChanged("The upgrade plan changed. Review it again.")
    if result.returncode:
        raise RuntimeError((result.stderr or "").strip() or "Target application upgrade failed")
    if review:
        plan = json.loads(result.stdout)
        if not (isinstance(plan, dict) and plan.get("kind") == "upgrade"
                and deployment.digest(plan.get("digest"))
                and isinstance(plan.get("lines"), list) and plan["lines"]
                and all(isinstance(row, list) and len(row) == 2
                        and all(isinstance(field, str) for field in row) for row in plan["lines"])
                and isinstance(plan.get("blockers"), list)
                and all(isinstance(item, str) and item for item in plan["blockers"])):
            raise RuntimeError("Invalid target upgrade review")
        return plan


def handoff_upgrade(app, source, identity, *, mode, expected=None, archives=None,
                    yes=False, dry_run=False):
    """Verify before running any target code. Only the target plans and takes the lock."""
    _, old = _active_installation(app)
    _legacy_gate(app)
    deployment.verify_tree(app.ROOT, old)
    source = Path(source).absolute()
    upgrade_target(source, identity)
    return _run_target(app, source, dict(
        mode=mode, active=old["artifact_id"], target=identity, expect=expected,
        archives=str(archives) if archives else None, yes=yes, dry_run=dry_run))


def upgrade_locked(app, source, metadata, options, maintenance, *, expected=None, review=False):
    import renorm_install

    check_artifact_compatibility(source)
    for path in (app.CONFIG, app.DATA, app.STATE, app.CACHE, app.RUNTIME_DATA):
        if os.path.lexists(path) and path.is_symlink():
            raise RuntimeError("An XDG RenormTerm directory is itself a symlink")
    _legacy_gate(app, options, prepare=True)
    manifest_bytes(app)
    current, old = _active_installation(app)
    deployment.verify_tree(app.ROOT, old)
    _validate_active_links(app, current, app.ROOT)
    stage(app, source, metadata, dry_run=True)
    same = old["artifact_id"] == metadata["artifact_id"]
    if same and not review and expected is None:
        if not options.dry_run:
            maintenance.reconcile_applications(app)
        print(f"Already active: {app.ROOT}")
        return 0
    plan = plan_upgrade(app, source, metadata, options)
    if review:
        return plan
    if expected is not None and renorm_install.plan_fingerprint(plan) != expected:
        import renorm_manager
        raise renorm_manager.PlanChanged(
            "The upgrade plan changed; review it again before applying.")
    print(renorm_install.format_plan(plan), flush=True)
    problems = list(plan.get("errors") or []) + list(plan.get("blockers") or [])
    if problems:
        if options.dry_run:
            return 1
        raise RuntimeError("; ".join(problems))
    if options.dry_run:
        return 0
    if same:
        maintenance.reconcile_applications(app)
        print(f"Already active: {app.ROOT}")
        return 0
    if expected is None and not options.yes:
        if not sys.stdin.isatty():
            raise RuntimeError("Pass --yes for non-interactive application switching")
        if input("Upgrade the application and apply the reviewed changes? [y/N] ").strip().lower() not in ("y", "yes"):
            raise RuntimeError("Application upgrade cancelled")
        # Manager already supplied a digest from its separate review. Only the
        # interactive CLI waits for user input while holding the lock.
        fresh = plan_upgrade(app, source, metadata, options)
        if renorm_install.plan_fingerprint(fresh) != renorm_install.plan_fingerprint(plan):
            raise RuntimeError("The upgrade plan changed; review it again before applying")
        plan = fresh
    stage(app, source, metadata, dry_run=False)
    renorm_install.apply_upgrade_plan(app, plan)
    maintenance.reconcile_applications(app)
    print("Upgrade complete.", flush=True)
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
        import renorm_install
        if renorm_install.transaction_pending(app):
            raise RuntimeError(
                "An interrupted installation transaction needs recovery before a new plan")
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
            "Deploy only installs a fresh deployment or repeats the active artifact; "
            "use 'renorm manage upgrade' to switch an existing managed application")
    for path, target in targets.items():
        value = link_value(path)
        if repeat:
            if value not in (None, current.get("links", {}).get(str(path)), str(target)):
                raise RuntimeError(f"Conflicting unowned path: {path}")
        elif value is not None:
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
    if app.RUNTIME_DATA.exists():
        check_inactive(app, maintenance)
    if not options.dry_run:
        stage(app, source, metadata, dry_run=True)
    if not options.dry_run and not options.yes and options.local:
        if input(f"Deploy using the prepared runtime to {destination}? [y/N] ").strip().lower() not in ("y", "yes"):
            raise RuntimeError("Deployment cancelled")
    stage(app, source, metadata, dry_run=options.dry_run)
    options.managed_targets = targets
    with using_root(app, source if options.dry_run else destination):
        maintenance.install(app, options)
    return 0


RUNTIME_INPUTS = (
    "deps/apt.txt", "deps/catalog.json", "deps/compatibility.json", "deps/tools.json",
    "deps/mason.txt", "deps/mason-optional.txt", "config/nvim/lazy-lock.json",
    "config/nvim/starter/lazy-lock.json", "config/nvim/lua/renorm/bootstrap.lua", "bin/renorm_macos.swift",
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
    import renorm_install
    if renorm_install.transaction_pending(app):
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
