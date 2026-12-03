"""Discover, validate and select the Python interpreter used by RenormTerm.

This module is also imported by the launcher before the authoritative
configuration is loaded.  It therefore uses only the standard library and
must remain runnable by an older interpreter that can then re-exec into the
selected one.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

MINIMUM = (3, 11)
REQUIREMENT = "Python 3.11+ with tarfile extraction filters"

_PROBE = r"""
import json
import os
import sys

info = {
    "version": list(sys.version_info[:3]),
    "version_text": sys.version.split()[0],
    "prefix": sys.prefix,
    "base_prefix": sys.base_prefix,
    "executable": sys.executable,
    "venv": (sys.prefix != sys.base_prefix or
             os.path.isfile(os.path.join(sys.prefix, "pyvenv.cfg"))),
    "conda": os.path.isdir(os.path.join(sys.prefix, "conda-meta")),
}
try:
    import curses, ctypes, fcntl, gzip, hashlib, tarfile, zipfile
    info["imports"] = True
    info["data_filter"] = hasattr(tarfile, "data_filter")
except Exception as error:
    info["imports"] = False
    info["data_filter"] = False
    info["import_error"] = repr(error)
print(json.dumps(info))
"""


def _path_key(path):
    try:
        return os.path.realpath(os.fspath(path))
    except (OSError, TypeError):
        return os.fspath(path)


def probe_python(path):
    """Return version, stability and standard-library compatibility evidence."""
    candidate = Path(path)
    result = {
        "path": str(candidate),
        "resolved": _path_key(candidate),
        "version": None,
        "version_text": "unavailable",
        "prefix": None,
        "base_prefix": None,
        "venv": False,
        "conda": False,
        "imports": False,
        "data_filter": False,
        "stable": False,
        "compatible": False,
        "error": "",
    }
    if not candidate.is_absolute() or not candidate.is_file() or not os.access(candidate, os.X_OK):
        result["error"] = "not an executable absolute path"
        return result
    try:
        completed = subprocess.run([str(candidate), "-IB", "-c", _PROBE],
                                   capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        result["error"] = str(error)
        return result
    if completed.returncode:
        result["error"] = (completed.stderr or completed.stdout).strip() or "interpreter probe failed"
        return result
    try:
        info = json.loads(completed.stdout)
    except ValueError:
        result["error"] = "interpreter probe returned invalid data"
        return result
    result.update({
        "version": tuple(info.get("version") or ()),
        "version_text": info.get("version_text") or "unavailable",
        "prefix": info.get("prefix"),
        "base_prefix": info.get("base_prefix"),
        "venv": bool(info.get("venv")),
        "conda": bool(info.get("conda")),
        "imports": bool(info.get("imports")),
        "data_filter": bool(info.get("data_filter")),
    })
    version = result["version"]
    if version < MINIMUM:
        result["error"] = f"requires {REQUIREMENT}"
    elif not info.get("imports"):
        result["error"] = "missing standard library: " + str(info.get("import_error") or "unknown")
    elif not info.get("data_filter"):
        result["error"] = "tarfile extraction filters are unavailable"
    else:
        result["compatible"] = True
    parts = {part.lower() for part in Path(result["resolved"]).parts}
    result["stable"] = bool(result["compatible"] and not result["venv"]
                            and "envs" not in parts)
    return result


def compatible_python(path):
    return probe_python(path)["compatible"]


def _python_roots(environ, home):
    home = Path(home or environ.get("HOME") or Path.home())
    uv = Path(environ.get("UV_PYTHON_INSTALL_DIR") or home / ".local/share/uv/python")
    explicit_brew = environ.get("HOMEBREW_PREFIX")
    if Path("/opt/homebrew").is_dir():
        brew_default = "/opt/homebrew"
    elif Path("/home/linuxbrew/.linuxbrew").is_dir():
        brew_default = "/home/linuxbrew/.linuxbrew"
    else:
        brew_default = "/usr/local"
    brew_candidate = Path(explicit_brew or brew_default)
    brew = (brew_candidate if explicit_brew or (brew_candidate / "bin/brew").is_file()
            else Path("/__renorm_no_homebrew__"))
    conda = [
        environ.get("CONDA_PREFIX"),
        str(home / "miniforge3/bin/python3"),
        str(home / "mambaforge/bin/python3"),
        str(home / "miniconda3/bin/python3"),
        str(home / "anaconda3/bin/python3"),
        "/opt/homebrew/Caskroom/miniforge/base/bin/python3",
        "/opt/miniconda3/bin/python3",
        "/opt/miniforge3/bin/python3",
    ]
    return uv, brew, [path for path in conda if path]


def _glob_pythons(root):
    patterns = ("python3", "python3.1[0-9]", "python3.[0-9]")
    result = []
    for pattern in patterns:
        try:
            result.extend(root.glob(pattern))
        except OSError:
            pass
    return sorted({str(path) for path in result if path.is_file()}, reverse=True)


def _infer_source(path, fallback, uv, brew):
    resolved = Path(_path_key(path))
    if resolved.is_relative_to(uv):
        return "uv"
    if any(part in ("miniforge3", "miniconda3", "anaconda3", "miniforge", "conda") or
           part == "envs" for part in resolved.parts):
        return "conda"
    if resolved.is_relative_to(brew) or "/Cellar/" in str(resolved):
        return "homebrew"
    if resolved.parent == Path("/usr/bin") or str(resolved).startswith("/usr/lib/"):
        return "system"
    return fallback


def path_source(path, environ=None, home=None):
    """Classify a path by likely installation origin (system/Homebrew/uv/conda)."""
    environ = dict(os.environ if environ is None else environ)
    uv, brew, _ = _python_roots(environ, home)
    return _infer_source(path, "path", uv, brew)


def _candidate_paths(recorded, environ, home):
    uv, brew, conda = _python_roots(environ, home)
    path_entries = []
    for name in ("python3.15", "python3.14", "python3.13", "python3.12", "python3.11", "python3"):
        found = shutil.which(name, path=environ.get("PATH", ""))
        if found:
            path_entries.append((found, "path"))
    homebrew = [str(brew / "bin/python3"), *(_glob_pythons(brew / "bin")),
                *sorted((str(path) for path in brew.glob("opt/python@*/bin/python3*")
                         if path.is_file() and not path.name.endswith("-config")), reverse=True)]
    try:
        uv_entries = sorted((str(path) for path in uv.glob("cpython-*/bin/python3")
                             if path.is_file()), reverse=True)
    except OSError:
        uv_entries = []
    candidates = []
    for path, source in (
        (recorded, "recorded"),
        (sys.executable, "current"),
        *path_entries,
        *((path, "homebrew") for path in homebrew),
        *((path, "uv") for path in uv_entries),
        *((path, "conda") for path in conda),
        ("/usr/bin/python3", "system"),
        ("/usr/local/bin/python3", "system"),
    ):
        if not path:
            continue
        source = _infer_source(path, source, uv, brew)
        candidates.append((str(path), source))
    return candidates


def _discovery_key(info, distinct_venvs):
    if distinct_venvs and info["venv"]:
        return info["resolved"], info["prefix"], info["base_prefix"]
    return info["resolved"]


def discover(recorded=None, environ=None, home=None, *, probe=None, distinct_venvs=False):
    """Return every discovered interpreter with source, version and compatibility."""
    environ = dict(os.environ if environ is None else environ)
    probe = probe if probe is not None else probe_python
    entries, seen = [], {}
    explicit = environ.get("RENORM_PYTHON")

    def entry_key(path):
        return (_discovery_key(probe(path), distinct_venvs)
                if distinct_venvs else _path_key(path))

    current_key = entry_key(sys.executable)
    recorded_key = entry_key(recorded) if recorded else None
    if explicit:
        info = probe(explicit)
        key = _discovery_key(info, distinct_venvs)
        info["source"] = "environment"
        info["environment"] = True
        info["recorded"] = False
        info["current"] = key == current_key
        entries.append(info)
        seen[key] = info
    for path, source in _candidate_paths(recorded, environ, home):
        info = probe(path)
        key = _discovery_key(info, distinct_venvs)
        info.update({
            "source": source,
            "environment": False,
            "recorded": bool(recorded and key == recorded_key),
            "current": key == current_key,
        })
        if key in seen:
            existing = seen[key]
            existing["recorded"] = existing["recorded"] or info["recorded"]
            existing["current"] = existing["current"] or info["current"]
            continue
        seen[key] = info
        entries.append(info)
    return entries


def _config_selection(path):
    if not path:
        return "auto", None
    try:
        config_path = Path(path)
        if config_path.is_symlink():
            return "auto", None
        data = json.loads(config_path.read_text())
    except (OSError, ValueError):
        return "auto", None
    value = data.get("python") if isinstance(data, dict) else None
    if not isinstance(value, dict):
        return "auto", None
    mode = value.get("mode", "auto")
    selected = value.get("path")
    if mode == "explicit" and isinstance(selected, str) and selected:
        return "explicit", selected
    return "auto", None


def _stable_candidate(candidates):
    stable = [entry for entry in candidates
              if entry["compatible"] and entry["stable"] and not entry["environment"]]
    if not stable:
        details = ", ".join(f"{entry['path']} ({entry['version_text']}: "
                            f"{entry['error'] or 'not stable'})" for entry in candidates)
        raise RuntimeError(f"{REQUIREMENT} is required. Set RENORM_PYTHON or "
                           f"`renorm manage python --set PATH`. Detected: " + (details or "none"))
    recorded = next((entry for entry in stable if entry["recorded"]), None)
    if recorded:
        return recorded
    current = next((entry for entry in stable if entry["current"]), None)
    if current:
        return current
    preferred = next((entry for entry in stable
                      if tuple(entry["version"][:2]) == (3, 12)), None)
    return preferred or max(stable, key=lambda entry: tuple(entry["version"]))


def auto_python(recorded=None, environ=None, home=None):
    """Select a stable automatic candidate without applying a configured path."""
    environ = dict(os.environ if environ is None else environ)
    environ.pop("RENORM_PYTHON", None)
    return _stable_candidate(discover(recorded, environ, home))


def resolve_python(recorded=None, config_path=None, environ=None, home=None, *, probe=None):
    """Resolve the interpreter, including config fallback and stability rules."""
    environ = dict(os.environ if environ is None else environ)
    verify = probe if probe is not None else probe_python
    mode, configured_path = _config_selection(config_path)
    result = {
        "path": None,
        "source": None,
        "config_mode": mode,
        "config_path": configured_path,
        "configured_error": None,
        "override": bool(environ.get("RENORM_PYTHON")),
        "candidates": [],
    }
    explicit = environ.get("RENORM_PYTHON")
    if explicit:
        info = verify(explicit)
        if not info["compatible"]:
            raise RuntimeError(f"RENORM_PYTHON must point to {REQUIREMENT}: {info['error']}")
        result.update(path=str(Path(explicit).absolute()), source="environment")
        return result

    if mode == "explicit" and configured_path:
        info = verify(configured_path)
        if info["compatible"]:
            result.update(path=str(Path(configured_path).absolute()), source="config")
            return result
        result["configured_error"] = (
            f"configured Python is unavailable or incompatible ({configured_path}): "
            + (info["error"] or "unknown error"))

    uv, brew, _ = _python_roots(environ, home)
    for candidate, fallback in ((recorded, "recorded"), (sys.executable, "current")):
        if not candidate:
            continue
        info = verify(candidate)
        if info["compatible"] and info["stable"]:
            result.update(path=str(candidate), source=_infer_source(candidate, fallback, uv, brew))
            return result

    candidates = discover(recorded, environ, home, probe=probe)
    preferred = _stable_candidate(candidates)
    result.update(path=preferred["path"], source=preferred["source"])
    return result


def select_python(recorded=None, config_path=None, environ=None):
    """Return the selected absolute path; print a warning when an explicit config fell back."""
    resolved = resolve_python(recorded, config_path, environ)
    if resolved["configured_error"]:
        print("renorm: " + resolved["configured_error"] + "; using an automatic interpreter",
              file=sys.stderr)
    return resolved["path"]


def set_python(path):
    """Validate an explicit interpreter path without changing configuration."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise RuntimeError("The Python path must be absolute")
    info = probe_python(candidate)
    if not info["compatible"]:
        raise RuntimeError(f"{candidate} is not usable: {info['error']}")
    return info
