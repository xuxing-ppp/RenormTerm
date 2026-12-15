#!/usr/bin/env python3
"""Build a local-only one-time transition artifact for existing dev deployments.

This tooling is temporary: it copies the current release files into an isolated
git repository, adds the removed target-entry bootstrap shim, and verifies a
deterministic local artifact. It never builds an official release artifact.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]

DISPATCH_OLD = """        if action == "deploy":
            if upgrade_source is not None:
                return renorm_managed.upgrade_artifact(app_module, upgrade_source, settings)
            return renorm_managed.deploy(app_module, settings)
"""
DISPATCH_NEW = """        if action == "deploy":
            if upgrade_source is not None:
                return renorm_managed.upgrade_artifact(app_module, upgrade_source, settings)
            if settings.upgrade:
                return renorm_managed.transition_deploy(app_module, settings)
            return renorm_managed.deploy(app_module, settings)
"""
DEPLOY_OPTION_OLD = """        if action == "deploy":
            parser.add_argument("--yes", action="store_true", help="approve deployment without prompting")
"""
DEPLOY_OPTION_NEW = """        if action == "deploy":
            parser.add_argument("--upgrade", action="store_true", help="switch an existing managed application")
            parser.add_argument("--yes", action="store_true", help="approve deployment without prompting")
"""
TRANSITION_FUNCTIONS = """

def transition_deploy(app, options):
    import renorm_maintenance as maintenance

    _legacy_gate(app, options, prepare=options.dry_run)
    source = app.ROOT
    identity = deployment.inspect(app, {})["artifact"]
    if not identity or os.path.lexists(source / deployment.OWNER):
        raise RuntimeError("Managed deployment requires an unpacked distribution artifact")
    if options.dry_run:
        if pending(app):
            raise RuntimeError("An application activation needs recovery before a new plan")
        return _transition_deploy_locked(app, source, identity, options, maintenance)
    if not options.yes and not sys.stdin.isatty():
        raise RuntimeError("Pass --yes for non-interactive installation")
    with maintenance.locked(app, deploying=True):
        return _transition_deploy_locked(app, source, identity, options, maintenance)


def _transition_deploy_locked(app, source, metadata, options, maintenance):
    if any(path.is_symlink()
           for path in (app.CONFIG, app.DATA, app.STATE, app.CACHE, app.RUNTIME_DATA)):
        raise RuntimeError("An XDG RenormTerm directory is itself a symlink")
    _legacy_gate(app, options, prepare=True)
    manifest_bytes(app)
    current = app.manifest()
    destination = version_path(app, metadata["artifact_id"])
    targets = app.paths(destination)
    old_root = current.get("root")
    repeat = old_root == str(destination) and current.get("artifact_id") == metadata["artifact_id"]
    active_version(app, current)
    if not repeat:
        if (options.preset or options.dep or options.feature
                or options.language or options.component or options.local):
            raise RuntimeError("Application upgrades preserve existing configuration and dependency policy")
        return change_version(app, current, source, metadata, options, maintenance)
    stage(app, source, metadata, dry_run=True)
    if not owned(app, destination, metadata["artifact_id"]):
        raise RuntimeError("Managed application ownership is unverified")
    if any(link_value(path) != str(target) for path, target in targets.items()):
        raise RuntimeError("Registered application links are incomplete")
    print(f"Already deployed: {destination}")
    return 0
"""


def replace_once(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise RuntimeError(f"Transition patch could not locate expected code in {path}")
    path.write_text(text.replace(old, new, 1))


def run(argv, *, cwd, env=None):
    return subprocess.run(argv, cwd=cwd, env=env, check=True, capture_output=True, text=True)


def build(output_dir):
    allowlist = (ROOT / "scripts/release-files.txt").read_text().splitlines()
    if not allowlist or sorted(set(allowlist)) != allowlist:
        raise RuntimeError("Release allowlist must be sorted and unique")
    with tempfile.TemporaryDirectory(prefix="renorm-transition-") as folder:
        src = Path(folder) / "src"
        src.mkdir()
        for name in allowlist + ["scripts/release-files.txt", "scripts/package_release.py"]:
            source = ROOT / name
            if not source.is_file():
                raise RuntimeError(f"Missing release source file: {name}")
            target = src / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            target.chmod(0o755 if name == "bin/renorm" else 0o644)
        replace_once(src / "bin/renorm", DEPLOY_OPTION_OLD, DEPLOY_OPTION_NEW)
        replace_once(src / "bin/renorm", DISPATCH_OLD, DISPATCH_NEW)
        with (src / "bin/renorm_managed.py").open("a") as output:
            output.write(TRANSITION_FUNCTIONS)
        git_env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "RenormTerm Transition",
            "GIT_AUTHOR_EMAIL": "renorm-transition@example.invalid",
            "GIT_AUTHOR_DATE": "2026-12-15T00:00:00Z",
            "GIT_COMMITTER_NAME": "RenormTerm Transition",
            "GIT_COMMITTER_EMAIL": "renorm-transition@example.invalid",
            "GIT_COMMITTER_DATE": "2026-12-15T00:00:00Z",
        }
        run(["git", "init", "-q"], cwd=src, env=git_env)
        run(["git", "add", "--", "."], cwd=src, env=git_env)
        run(["git", "-c", "commit.gpgsign=false", "commit", "-qm",
             "Temporary transition artifact source"], cwd=src, env=git_env)
        revision = run(["git", "rev-parse", "HEAD"], cwd=src, env=git_env).stdout.strip()
        output_dir = Path(output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        result = run([sys.executable, "-B", str(src / "scripts/package_release.py"),
                      "build", "--local", "--output-dir", str(output_dir)],
                     cwd=src, env=git_env)
        archive = Path(result.stdout.strip().splitlines()[-1])
        verified = run([sys.executable, "-B", str(src / "scripts/package_release.py"),
                        "verify", str(archive)], cwd=src, env=git_env).stdout.strip()
        with tarfile.open(archive) as tar:
            metadata = json.load(tar.extractfile("renormterm/artifact.json"))
        if (metadata.get("provenance") != "local" or metadata.get("version") != "development"
                or metadata.get("dirty") is not False or metadata.get("revision") != revision
                or metadata.get("artifact_id") != verified):
            raise RuntimeError("Transition artifact metadata did not verify as a local development build")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        sidecar = Path(str(archive) + ".sha256")
        if sidecar.read_text() != f"{digest}  {archive.name}\n":
            raise RuntimeError("Transition artifact checksum sidecar mismatch")
        print(f"transition_archive={archive}")
        print(f"transition_sha256={digest}")
        print(f"transition_artifact_id={verified}")
        print("provenance=local version=development")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        build(args.output_dir)
    except (OSError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"transition artifact: {error}\n")


if __name__ == "__main__":
    main()
