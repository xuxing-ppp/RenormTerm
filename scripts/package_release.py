#!/usr/bin/env python3
"""Build and verify RenormTerm application archives."""

import argparse
import gzip
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import renorm_deployment as deployment
import renorm_python

PREFIX = "renormterm/"
POPUP = "config/zellij/popup/"


def source_files(root, revision, official):
    if official:
        entries = deployment.git(root, "ls-tree", "-r", "-z", revision)
    else:
        entries = deployment.git(root, "ls-files", "--stage", "-z")
    files = {}
    for entry in entries.split(b"\x00"):
        if not entry:
            continue
        fields, name = entry.split(b"\t", 1)
        parts = fields.split()
        if not official and parts[2] != b"0":
            raise RuntimeError("Resolve index conflicts before building")
        files[name] = parts[0]
    return files


def check_python_sources(files):
    """Development/release-time validation of shipped source compatibility."""
    for name, (data, _mode) in files.items():
        if name.endswith(".py"):
            try:
                renorm_python.validate_python_source(name, data)
            except RuntimeError as error:
                raise RuntimeError(
                    "Release application source is not compatible with Python {}.{}+: {}".format(
                        renorm_python.MINIMUM[0], renorm_python.MINIMUM[1], error)) from error


def check_popup(files):
    notice = files[POPUP + "THIRD_PARTY_NOTICES.txt"][0].decode()
    for label, name in (("Current renorm-popup.wasm SHA-256", "renorm-popup.wasm"),
                        ("Cargo.lock SHA-256", "Cargo.lock")):
        expected = deployment.sha256(files[POPUP + name][0])
        if not re.search(rf"(?m)^{re.escape(label)}:\n  {expected}$", notice):
            raise RuntimeError(f"Update the popup notices for the distributed {name}")


def build(args):
    if args.official and (not deployment.version_valid(args.version) or not args.revision):
        raise RuntimeError("Official builds require --version and --revision")
    if args.local and (args.version or args.revision):
        raise RuntimeError("Local builds use development and the current HEAD")
    revision = deployment.git(ROOT, "rev-parse", "--verify", "--end-of-options",
                              (args.revision or "HEAD") + "^{commit}").decode().strip()
    manifest = "scripts/release-files.txt"
    manifest_data = (deployment.git(ROOT, "cat-file", "blob", f"{revision}:{manifest}")
                     if args.official else (ROOT / manifest).read_bytes())
    allowlist = manifest_data.decode().splitlines()
    if not allowlist or sorted(set(allowlist)) != allowlist:
        raise RuntimeError("Release allowlist must be sorted and unique")
    tracked = source_files(ROOT, revision, args.official)
    files = {}
    for name in allowlist:
        mode = 0o755 if name == "bin/renorm" else 0o644
        if tracked.get(name.encode()) not in (b"100644", b"100755"):
            raise RuntimeError(f"Missing or non-regular tracked release file: {name}")
        if args.official:
            data = deployment.git(ROOT, "cat-file", "blob", f"{revision}:{name}")
        else:
            data, source_mode = deployment.read_regular(ROOT, name)
            if name == "bin/renorm" and not source_mode & 0o100:
                raise RuntimeError("bin/renorm must be executable")
        files[name] = data, mode
    check_popup(files)
    check_python_sources(files)
    metadata = {
        "schema": 1, "version": args.version or "development", "revision": revision,
        "provenance": "official" if args.official else "local",
        "dirty": args.local and bool(deployment.git(ROOT, "status", "--porcelain", "-uno")),
        "files": {name: {"sha256": deployment.sha256(data), "mode": mode}
                  for name, (data, mode) in files.items()},
    }
    metadata["artifact_id"] = deployment.sha256(deployment.canonical(metadata))
    deployment.artifact_metadata(metadata)
    label = args.version or "local-" + metadata["artifact_id"]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    target = args.output_dir / f"renormterm-{label}.tar.gz"
    files[deployment.ARTIFACT] = deployment.canonical(metadata), 0o644
    with tempfile.TemporaryDirectory(dir=args.output_dir) as temp:
        archive = Path(temp) / target.name
        with archive.open("wb") as output, gzip.GzipFile(
            filename="", mode="wb", fileobj=output, mtime=0, compresslevel=9
        ) as zipped, tarfile.open(fileobj=zipped, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for name, (data, mode) in sorted(files.items()):
                member = tarfile.TarInfo(PREFIX + name)
                member.size = len(data)
                member.mode = mode
                tar.addfile(member, io.BytesIO(data))
        checksum = sidecar(archive)
        checksum.write_text(f"{deployment.sha256(archive.read_bytes())}  {target.name}\n")
        verify(archive)
        for source, dest in ((archive, target), (checksum, sidecar(target))):
            if dest.is_symlink() or (dest.exists() and dest.read_bytes() != source.read_bytes()):
                raise RuntimeError(f"Output already exists with different contents: {dest}")
        archive.replace(target)
        checksum.replace(sidecar(target))
    print(target)


def sidecar(path):
    return path.with_name(path.name + ".sha256")


def verify(path):
    data = path.read_bytes()
    calculated = deployment.sha256(data)
    if sidecar(path).read_text() != f"{calculated}  {path.name}\n":
        raise RuntimeError("Archive SHA-256 does not match")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = {}
        for member in tar:
            if (member.type != tarfile.REGTYPE or not member.name.startswith(PREFIX)
                    or member.name in members):
                raise RuntimeError(f"Unexpected archive member: {member.name}")
            members[member.name] = member
        info = members.pop(PREFIX + deployment.ARTIFACT, None)
        if info is None or info.mode != 0o644:
            raise RuntimeError("Archive is missing regular artifact metadata")
        metadata = deployment.artifact_metadata(json.load(tar.extractfile(info)))
        expected = {PREFIX + name for name in metadata["files"]}
        if members.keys() != expected:
            raise RuntimeError("Archive members differ from artifact metadata")
        for name, record in metadata["files"].items():
            member = members[PREFIX + name]
            deployment.verify_file(name, record, tar.extractfile(member).read(), member.mode)
    return metadata


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    package = sub.add_parser("build")
    mode = package.add_mutually_exclusive_group(required=True)
    mode.add_argument("--official", action="store_true")
    mode.add_argument("--local", action="store_true")
    package.add_argument("--version")
    package.add_argument("--revision")
    package.add_argument("--output-dir", required=True, type=Path)
    sub.add_parser("verify").add_argument("archive", type=Path)
    args = cli.parse_args()
    try:
        if args.command == "build":
            build(args)
        else:
            print(verify(args.archive)["artifact_id"])
    except (OSError, RuntimeError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        cli.exit(1, f"package_release: {error}\n")


if __name__ == "__main__":
    main()
