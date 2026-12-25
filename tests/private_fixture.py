"""Test-only helpers that seed the authoritative Private record format.

Production code never converts historical fixtures; tests exercising the new
model create records through the same public shape as the installer.
"""

from pathlib import Path
import json

import renorm_private as private


def _save(app, name, record):
    records = private.load(app)
    private.save(app, private.set_record(records, name, record))


def seed_release(app, name, *, pin=None, path=None, version="unknown"):
    root = Path(path) if path is not None else private.expected_location(
        app, name, private.BACKEND_RELEASE)
    if not root.is_dir() or root.is_symlink():
        return None
    record = private.capture(app, name, private.BACKEND_RELEASE, root, version=version)
    if pin is not None:
        record["pin"] = str(pin)
    _save(app, name, record)
    return record


def seed_mason(app, name, *, pin=None, path=None, version=None):
    root = Path(path) if path is not None else private.expected_location(
        app, name, private.BACKEND_MASON)
    receipt = root / "mason-receipt.json"
    if not root.is_dir() or root.is_symlink() or not receipt.is_file():
        return None
    try:
        data = json.loads(receipt.read_text())
        source = data.get("source")
        identifier = source.get("id") if isinstance(source, dict) else None
        observed = identifier.rsplit("@", 1)[1] if isinstance(identifier, str) and "@" in identifier else None
    except (OSError, ValueError):
        return None
    record = private.capture(app, name, private.BACKEND_MASON, root,
                             version=version or observed or "unknown")
    if pin is not None:
        record["pin"] = str(pin)
    _save(app, name, record)
    return record


def seed_selection(app, selected, releases=None, verified=None):
    """Create records for Private paths referenced by an execution fixture."""
    runtime = Path(app.RUNTIME_DATA)
    for name, value in (selected or {}).items():
        if not isinstance(value, str):
            continue
        path = Path(value)
        if path.is_absolute():
            try:
                path.relative_to(runtime)
            except ValueError:
                continue
            else:
                candidate = path
        else:
            candidate = runtime / path
        try:
            relative = candidate.relative_to(runtime)
        except ValueError:
            continue
        pin = (releases or {}).get(name)
        if relative.parts[:2] == ("tools", name):
            root = runtime / "tools" / name
            if root.is_dir() and not root.is_symlink():
                seed_release(app, name, pin=pin, path=root)
        elif relative.parts[:3] == ("mason", "packages", name):
            root = runtime / "mason/packages" / name
            seed_mason(app, name, pin=pin, path=root)


def clear_records(app):
    private.save(app, private.empty())
