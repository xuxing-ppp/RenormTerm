"""Keep simulated-Linux fixtures from discovering the Darwin host's tools.

The Manager and Maintenance fixtures model a Linux host. Their platform
substitution alone left the dependency discovery boundary reading the real
host, so Xcode clangd, MacTeX and Homebrew installations leaked into the
fixtures. Scope PATH and the two Darwin discovery hooks instead.
"""

import os
from pathlib import Path
from unittest.mock import patch

import renorm_deps

TEXBIN = Path("/Library/TeX/texbin")


def isolate(test, binaries):
    """Scope PATH and host discovery for one simulated-Linux fixture."""
    original = renorm_deps.Dependencies.public_path

    def public_path(instance):
        return [path for path in original(instance) if path != TEXBIN]

    def clangd_paths(_instance, paths):
        return paths

    environment = patch.dict(os.environ, {"PATH": os.pathsep.join(
        (str(binaries), "/usr/bin", "/bin"))})
    for patcher in (
        patch.object(renorm_deps.Dependencies, "public_path", public_path),
        patch.object(renorm_deps.Dependencies, "_clangd_paths", clangd_paths),
        environment,
    ):
        patcher.start()
        test.addCleanup(patcher.stop)
