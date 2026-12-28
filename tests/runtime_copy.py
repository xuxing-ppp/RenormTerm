#!/usr/bin/env python3
"""Copy an installed runtime so tests cannot write through to the deployment."""

from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

import renorm_config
import renorm_private
from renorm_test_linux import copy_runtime


def configure_host(app, original, *, preview=False):
    """Carry the installed provider choices and Private evidence into a test copy."""
    def location(key, default):
        root = original.get("RENORM_ORIGINAL_" + key) or original.get(key) or Path(original["HOME"]) / default
        return Path(root) / "renormterm"

    source = SimpleNamespace(ROOT=app.ROOT, CONFIG=location("XDG_CONFIG_HOME", ".config"),
                             STATE=location("XDG_STATE_HOME", ".local/state"))
    if app.CONFIG == source.CONFIG or app.STATE == source.STATE:
        raise RuntimeError("Host tests require isolated configuration and state")
    catalog = renorm_config.Catalog(app.ROOT)
    config = catalog.default_config()
    installed = renorm_config.load(source, catalog)
    if installed:
        config["dependencies"] = installed["dependencies"]
    if preview:
        config["languages"]["typst"].update(lsp=False, formatter=False)
    renorm_config.save(app, config)
    original_runtime = Path(original["RENORM_TEST_SOURCE_RUNTIME"]) if "RENORM_TEST_SOURCE_RUNTIME" in original else (
        location("XDG_DATA_HOME", ".local/share") / "runtime")
    records = renorm_private.load(source)
    for record in records["installations"].values():
        relative = Path(record["location"]).relative_to(original_runtime)
        record["location"] = str(app.RUNTIME_DATA / relative)
    renorm_private.save(app, records)
    # The test controller needs its own validated Zellij and tmux commands
    # before it can observe the first frontend or clean up a failed start.
    with app.runtime_start(app, recover=False):
        pass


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
