"""One-time conversion of historical dependency metadata.

This module is intentionally isolated. Normal resolution, validation and
transaction paths consume the final schema only; conversion runs only through
the explicit ``renorm manage deps --convert-legacy`` command.
"""

import json
import os
from pathlib import Path
import tempfile

DEPENDENCY_SCHEMA_VERSION = 3
FINAL_FIELDS = {"schema", "selected", "verified", "releases"}
UNSUPPORTED = ("This installation uses an unsupported dependency record. "
               "Public v0.1.0 installations cannot be upgraded directly; uninstall "
               "RenormTerm and install the current release.")
PUBLIC_V01 = ("Public v0.1.0 installations cannot be upgraded directly. Uninstall "
              "RenormTerm and install the current release. Authorized development "
              "legacy migration requires the explicit --migrate-legacy workflow.")
CONVERT = ("Dependency metadata requires the explicit one-time conversion; "
           "run 'renorm manage deps --convert-legacy'.")


def metadata_path(app):
    return app.RUNTIME_DATA / "dependencies.json"


def needs_normalization(app):
    """True when the current schema still carries obsolete fields."""
    try:
        data = json.loads(metadata_path(app).read_text())
    except (OSError, ValueError):
        return False
    return (isinstance(data, dict)
            and data.get("schema") == DEPENDENCY_SCHEMA_VERSION
            and set(data) != FINAL_FIELDS)


def metadata_state(app):
    path = metadata_path(app)
    try:
        data = json.loads(path.read_text())
    except OSError:
        return "absent"
    except ValueError:
        return "unsupported"
    if not isinstance(data, dict):
        return "unsupported"
    if data.get("schema") == DEPENDENCY_SCHEMA_VERSION:
        return "final"
    if not any(data.get(key) for key in ("selected", "verified", "releases")):
        return "final"
    return "intermediate"


def legacy_config_evidence(app):
    """True for an existing v0.1.0-style configuration file."""
    try:
        import renorm_config
        data = json.loads(renorm_config.config_path(app).read_text())
    except (OSError, ValueError, AttributeError):
        return False
    if not isinstance(data, dict):
        return True
    dependencies = data.get("dependencies") or {}
    return (data.get("version") != renorm_config.CONFIG_VERSION
            or "retain" in data
            or (isinstance(dependencies, dict) and "default" in dependencies))


def require_current(app, *, allow_legacy=False):
    if not allow_legacy and legacy_config_evidence(app):
        raise RuntimeError(PUBLIC_V01)
    state = metadata_state(app)
    if state == "intermediate":
        raise RuntimeError(CONVERT)
    if state == "unsupported":
        raise RuntimeError(UNSUPPORTED)


def _write(path, value):
    data = json.dumps(value, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".legacy-",
                                     delete=False) as staged:
        temporary = Path(staged.name)
        try:
            staged.write(data)
            os.fchmod(staged.fileno(), 0o600)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def convert_dependency_metadata(app):
    """Convert intermediate metadata into the final schema.

    Provenance is preserved only when it can be attributed to the Private
    installation it describes. Missing or unverifiable evidence stays missing.
    """
    import renorm_deps
    path = metadata_path(app)
    try:
        data = json.loads(path.read_text())
    except OSError:
        return False
    except ValueError:
        raise RuntimeError(UNSUPPORTED)
    if not isinstance(data, dict):
        raise RuntimeError(UNSUPPORTED)
    if data.get("schema") == DEPENDENCY_SCHEMA_VERSION and set(data) == FINAL_FIELDS:
        return False
    if data.get("schema") != DEPENDENCY_SCHEMA_VERSION and not any(
            data.get(key) for key in ("selected", "verified", "releases")):
        raise RuntimeError(UNSUPPORTED)
    selected = data.get("selected")
    selected = {name: value for name, value in selected.items()
                if isinstance(name, str) and isinstance(value, str)} if isinstance(selected, dict) else {}
    verified = data.get("verified")
    verified = dict(verified) if isinstance(verified, dict) else {}
    releases = data.get("releases")
    releases = dict(releases) if isinstance(releases, dict) else {}
    try:
        deps = renorm_deps.Dependencies(app)
    except (OSError, RuntimeError):
        deps = None
    if deps is not None:
        for name in tuple(releases):
            directory = app.RUNTIME_DATA / "tools" / name
            if (name not in deps.releases or directory.is_symlink()
                    or not directory.is_dir()):
                releases.pop(name, None)
                verified.pop(name, None)
                continue
            entry = directory / deps.release_entry(name)
            signature = verified.get(name)
            if entry.is_file() and signature is not None:
                try:
                    if renorm_deps.signature_matches(entry, signature):
                        continue
                except (OSError, RuntimeError, ValueError):
                    pass
            verified.pop(name, None)
    # `verified` is Private release content evidence only. Shared and Mason
    # records are observed through their own mechanisms and must not be
    # promoted into Private provenance.
    verified = ({name: signature for name, signature in verified.items()
                 if name in releases} if deps is not None else {})
    final = {"schema": DEPENDENCY_SCHEMA_VERSION, "selected": selected,
             "verified": verified, "releases": releases}
    try:
        _write(path, final)
    except OSError:
        return False
    return True
