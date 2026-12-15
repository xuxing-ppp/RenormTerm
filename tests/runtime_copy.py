#!/usr/bin/env python3
"""Copy an installed runtime so tests cannot write through to the deployment."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

from renorm_test_linux import copy_runtime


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
