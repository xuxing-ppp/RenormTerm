"""Choose an installed interpreter before loading the application."""

import os
from pathlib import Path
import shutil
import subprocess
import sys


def compatible_python(path):
    if not path or not Path(path).is_absolute() or not os.access(path, os.X_OK):
        return False
    try:
        return subprocess.run([path, "-IB", "-c",
            "import curses, hashlib, sys, tarfile; "
            "sys.exit(not (sys.version_info >= (3, 12) and hasattr(hashlib, 'file_digest') "
            "and hasattr(tarfile, 'data_filter')))"],
            capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def select_python(recorded=None):
    explicit = os.environ.get("RENORM_PYTHON")
    if explicit:
        if not compatible_python(explicit):
            raise RuntimeError("RENORM_PYTHON must point to a compatible absolute Python path")
        return explicit
    home = Path.home()
    uv = Path(os.environ.get("UV_PYTHON_INSTALL_DIR", home / ".local/share/uv/python"))
    candidates = (recorded, sys.executable, shutil.which("python3.12"), shutil.which("python3"),
                  *sorted(uv.glob("cpython-3.12.*-macos-aarch64-none/bin/python3"), reverse=True),
                  *sorted(uv.glob("cpython-*-macos-aarch64-none/bin/python3"), reverse=True),
                  "/opt/homebrew/bin/python3", "/opt/homebrew/Caskroom/miniforge/base/bin/python3")
    for path in candidates:
        if compatible_python(path):
            return str(path)
    raise RuntimeError("A compatible Python 3.12+ is required. Set RENORM_PYTHON to its absolute path.")
