#!/usr/bin/env python3
"""Copy an installed runtime so tests cannot write through to the deployment."""

import os
from pathlib import Path
import shutil
import sys


def copy_runtime(source, destination):
    supplied = source.absolute()
    source = source.resolve(strict=True)
    destination = destination.resolve()
    if destination.is_relative_to(source) or destination.is_relative_to(supplied):
        raise RuntimeError("Test runtime destination must be outside the installed runtime")

    links = {}
    for path in source.rglob("*"):
        if path.is_symlink():
            target = path.resolve(strict=True)
            if not target.is_relative_to(source):
                raise RuntimeError(f"Runtime symlink escapes the installed runtime: {path} -> {target}")
            links[path.relative_to(source)] = target.relative_to(source)
    shutil.copytree(source, destination, symlinks=True)
    copied_links = {path.relative_to(destination) for path in destination.rglob("*") if path.is_symlink()}
    if copied_links != links.keys():
        raise RuntimeError("Runtime symlinks changed during copy; retry when deployment is idle")
    for relative, target in links.items():
        copy = destination / relative
        copy.unlink()
        copy.symlink_to(os.path.relpath(destination / target, copy.parent))
    for relative in links:
        if not (destination / relative).resolve(strict=True).is_relative_to(destination):
            raise RuntimeError(f"Copied symlink escapes the test runtime: {relative}")

    # RenormTerm command wrappers use relative paths for private tools. Refuse
    # an older or custom wrapper that would still execute from the deployment.
    source_paths = {os.fsencode(source), os.fsencode(supplied)}
    for script in (destination / "commands").glob("*"):
        if script.is_file() and any(prefix + b"/" in script.read_bytes() for prefix in source_paths):
            raise RuntimeError(f"Command wrapper refers to the installed runtime: {script.name}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        copy_runtime(args.source, args.destination)
    except (OSError, RuntimeError) as error:
        sys.exit(str(error))
