#!/usr/bin/env python3
"""Refactor contract registry, baseline checks and legacy mismatch observations.

``ENABLED_STEPS`` is the required set. Step 1 contains only behavior that is
already accepted and must not regress. Contracts owned by later steps stay as
explicit decision tables until the implementation arrives; ``--observe`` runs
their probes against the legacy code and reports either an observed mismatch
or a harness error. Mismatches are expected in observation mode and are never
converted into skips or permanent failing tests.
"""

import argparse
from contextlib import contextmanager
import io
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import refactor_isolation as isolation

ROOT = isolation.ROOT
sys.path.insert(0, str(ROOT / "bin"))
ENABLED_STEPS = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14})


@dataclass(frozen=True)
class Contract:
    id: str
    plan: str
    step: int
    title: str
    given: str
    expected: str
    legacy: str = "not-probed"
    evidence: str = ""
    check: object = field(default=None, repr=False, compare=False)


CONTRACTS = []


def add(
    identifier,
    plan,
    step,
    title,
    given,
    expected,
    *,
    legacy="not-probed",
    evidence="",
    check=None,
):
    CONTRACTS.append(
        Contract(
            identifier, plan, step, title, given, expected, legacy, evidence, check
        )
    )


class FakeManager:
    @staticmethod
    def read_json(path):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return None

    @staticmethod
    def write_file(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)


def fake_app(root):
    app = SimpleNamespace(
        ROOT=ROOT,
        HOME=root / "home",
        CONFIG=root / "config/renormterm",
        DATA=root / "data/renormterm",
        STATE=root / "state/renormterm",
        CACHE=root / "cache/renormterm",
        RUNTIME_DATA=root / "data/renormterm/runtime",
        ENTRY=root / "home/.local/bin/renorm",
        MANIFEST=root / "state/renormterm/deployment.json",
        Manager=FakeManager,
    )
    for path in (app.STATE, app.CACHE, app.RUNTIME_DATA):
        path.mkdir(parents=True, exist_ok=True)
    return app


def _tool(path, compatible=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    if compatible:
        body = """#!/bin/sh
case "$1" in
  --version) printf '%s\\n' 'ripgrep 16.0.0' ;;
  --help) printf '%s\\n' '--files --json' ;;
  *) printf '%s\\n' 'missing interface' ;;
esac
"""
    else:
        body = """#!/bin/sh
case "$1" in
  --version) printf '%s\\n' 'ripgrep 16.0.0' ;;
  *) printf '%s\\n' 'missing interfaces' ;;
esac
"""
    path.write_text(body)
    path.chmod(0o755)
    return path


def _display_expectations():
    record = json.loads((ROOT / "tests/refactor-display-baseline.json").read_text())
    corrections = json.loads(
        (ROOT / "tests/refactor-display-corrections.json").read_text()
    )["corrections"]
    for name, fields in corrections.get("samples", {}).items():
        record["samples"][name].update(fields)
    for name, widths in corrections.get("clip_wrap", {}).items():
        for width_text, expected in widths.items():
            record["clip_wrap"][name][width_text] = expected
    return record


def _display_probe():
    import contextlib

    import renorm_display as display

    record = _display_expectations()
    problems = []
    for name, expected in record["samples"].items():
        text = expected["text"]
        clusters = list(display.graphemes(text))
        actual = {
            "graphemes": clusters,
            "cluster_widths": [display.cluster_width(cluster) for cluster in clusters],
            "display_width": display.display_width(text),
        }
        for key, value in actual.items():
            if value != expected[key]:
                problems.append(f"{name}.{key}: {value!r} != {expected[key]!r}")
    for name, widths in record["clip_wrap"].items():
        text = record["samples"][name]["text"]
        for width_text, expected in widths.items():
            width = int(width_text)
            clipped, tail, lines = (
                display.clip(text, width),
                display.tail_clip(text, width),
                list(display.wrap(text, width)),
            )
            actual = {
                "clip": clipped,
                "clip_width": display.display_width(clipped),
                "tail_clip": tail,
                "tail_clip_width": display.display_width(tail),
                "wrap": lines,
                "wrap_widths": [display.display_width(line) for line in lines],
            }
            for key, value in actual.items():
                if value != expected[key]:
                    problems.append(
                        f"{name}@{width}.{key}: {value!r} != {expected[key]!r}"
                    )
    columns = [
        display.Column("name", "Project", minimum=5),
        display.Column("path", "Path", minimum=8),
        display.Column("status", "Status", status=True, minimum=4),
        display.Column("note", "Note", minimum=4),
    ]
    rows = [
        {
            "name": "中文项目",
            "path": "/data/项目/长名称",
            "status": "Attached",
            "note": "e\u0301 👩🏽‍💻",
        },
        {"name": "ascii", "path": "/data/tmp/demo", "status": "Closed", "note": "1️⃣ 🇨🇳"},
        {"name": "empty", "path": None, "status": "", "note": "a\u0301\tb\nc" * 5},
    ]
    for width, expected in record["tables"].items():
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            if width == "empty":
                display.table(columns, [], 80)
            else:
                display.table(columns, rows, int(width))
        actual = output.getvalue().splitlines()
        if actual != expected:
            problems.append(f"table[{width}] differs")
    if problems:
        return False, f"{len(problems)} display differences; first: {problems[0]}"
    corrections = json.loads(
        (ROOT / "tests/refactor-display-corrections.json").read_text()
    )["corrections"]
    return True, (
        f"{len(record['samples'])} grapheme/width samples, "
        f"{len(record['clip_wrap'])} clip/wrap cases, "
        f"{len(record['tables'])} tables match historical baseline "
        f"with {len(corrections.get('samples', {}))} sample and "
        f"{len(corrections.get('clip_wrap', {}))} clip/wrap correction groups"
    )


def _unicode_grapheme_probe():
    import renorm_display as display

    samples = {
        "chinese": ("中文abc", ["中", "文", "a", "b", "c"], [2, 2, 1, 1, 1]),
        "combining": ("e\u0301x", ["e\u0301", "x"], [1, 1]),
        "double_combining": ("a\u0301\u0302z", ["a\u0301\u0302", "z"], [1, 1]),
        "variation15": ("\u2764\ufe0e", ["\u2764\ufe0e"], [1]),
        "variation16": ("\u2764\ufe0f", ["\u2764\ufe0f"], [2]),
        "skin_tone_zwj": ("\U0001f469\U0001f3fd\u200d\U0001f680",
                          ["\U0001f469\U0001f3fd\u200d\U0001f680"], [2]),
        "family": ("\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466",
                   ["\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466"], [2]),
        "keycap": ("1\ufe0f\u20e3", ["1\ufe0f\u20e3"], [2]),
        "keycap_no_vs": ("1\u20e3", ["1\u20e3"], [1]),
        "flags": ("\U0001f1e8\U0001f1f3\U0001f1fa\U0001f1f8",
                  ["\U0001f1e8\U0001f1f3", "\U0001f1fa\U0001f1f8"], [2, 2]),
        "subdivision_flag": (
            "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
            ["\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"], [2],
        ),
        "indic_conjunct": ("\u0915\u094d\u0937", ["\u0915\u094d\u0937"], [2]),
        "thai": ("\u0e01\u0e33", ["\u0e01\u0e33"], [2]),
        "hangul": ("\u1100\u1161", ["\u1100\u1161"], [2]),
        "controls": ("A\tB\nC\x7f", ["A", "\t", "B", "\n", "C", "\x7f"],
                     [1, 0, 1, 0, 1, 0]),
        "zero_width": ("a\u200bb", ["a", "\u200b", "b"], [1, 0, 1]),
        "crlf": ("\r\n", ["\r\n"], [0]),
    }
    for name, (text, clusters, widths) in samples.items():
        actual = list(display.graphemes(text))
        if actual != clusters:
            return False, f"{name}: clusters {actual!r} != {clusters!r}"
        actual_widths = [display.cluster_width(cluster) for cluster in actual]
        if actual_widths != widths:
            return False, f"{name}: widths {actual_widths!r} != {widths!r}"
        if display.display_width(text) != sum(widths):
            return False, f"{name}: total width mismatch"
    ok, detail = _display_probe()
    if not ok:
        return False, detail
    return True, f"{len(samples)} extended samples plus frozen baseline conform"


def _unicode_containment_probe():
    import contextlib

    import renorm_display as display

    def prefixes(clusters):
        result = {""}
        current = ""
        for cluster in clusters:
            current += cluster
            result.add(current)
        return result

    def suffixes(clusters):
        result = {""}
        current = ""
        for cluster in reversed(clusters):
            current = cluster + current
            result.add(current)
        return result

    corpus = [
        "中文 e\u0301 👩🏽\u200d💻 1\ufe0f\u20e3 🇨🇳",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466",
        "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
        "\u0915\u094d\u0937\u0915\u094d\u0937",
        "a\u200bb\u0301\u0302c",
        "x\t\t\U0001f469\U0001f3fd\u200d\U0001f680\n",
        "\u00b7\u03a9\u00a7",
    ]
    checked = 0
    for text in corpus:
        clusters = list(display.graphemes(text))
        pre, suf = prefixes(clusters), suffixes(clusters)
        total = display.display_width(text)
        for width in range(max(4, total + 3)):
            checked += 1
            clipped = display.clip(text, width)
            if width == 0:
                if clipped != "":
                    return False, f"clip({text!r}, 0) = {clipped!r}"
            elif display.display_width(clipped) > width or (
                total <= width and clipped != text
            ) or (total > width and (
                not clipped.endswith("…") or clipped[:-1] not in pre
            )):
                return False, f"clip({text!r}, {width}) split or overflow: {clipped!r}"
            tail = display.tail_clip(text, width)
            if width == 0:
                if tail != "":
                    return False, f"tail_clip({text!r}, 0) = {tail!r}"
            elif display.display_width(tail) > width or (
                total <= width and tail != text
            ) or (total > width and (
                not tail.startswith("…") or tail[1:] not in suf
            )):
                return False, f"tail_clip({text!r}, {width}) split or overflow: {tail!r}"
            lines = list(display.wrap(text, width))
            if width == 0:
                if lines != [""]:
                    return False, f"wrap({text!r}, 0) = {lines!r}"
                continue
            if any(display.display_width(line) > width for line in lines):
                return False, f"wrap({text!r}, {width}) overflows: {lines!r}"
            expected = [
                cluster if display.cluster_width(cluster) <= width else "…"
                for cluster in clusters
            ]
            actual = [cluster for line in lines for cluster in display.graphemes(line)]
            if actual != expected:
                return False, f"wrap({text!r}, {width}) split a cluster"
    columns = [
        display.Column("name", "Project", minimum=5),
        display.Column("path", "Path", minimum=8),
        display.Column("status", "Status", status=True, minimum=4),
        display.Column("note", "Note", minimum=4),
    ]
    rows = [
        {"name": "中文项目", "path": "/data/项目/长名称", "status": "Attached",
         "note": "e\u0301 👩🏽\u200d💻"},
        {"name": "ascii", "path": "/data/tmp/demo", "status": "Closed",
         "note": "1️⃣ 🇨🇳"},
        {"name": "empty", "path": None, "status": "", "note": "a\u0301\tb\nc" * 5},
    ]
    for width in (24, 36, 48, 80):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            display.table(columns, rows, width)
        for line in output.getvalue().splitlines():
            if display.display_width(line) > width:
                return False, f"table at {width} overflowed: {line!r}"
    return True, f"{checked} clip/tail/wrap width cases and four table widths contained clusters"


def _unicode_editing_probe():
    from types import SimpleNamespace

    import renorm_display as display
    import renorm_manager_ui
    from renorm_prompt import Search

    clusters = ["e\u0301", "👩🏽\u200d💻", "🇨🇳", "1️⃣", "中"]
    text = "".join(clusters)
    search = Search()
    for char in text:
        if not search.edit(char):
            return False, f"Search rejected insertion of {char!r}"
    if search.text != text or search.cursor != len(clusters):
        return False, f"Search insertion state wrong: {search.text!r}/{search.cursor}"
    for expected in ("".join(clusters[:-1]), "".join(clusters[:-2]),
                     "".join(clusters[:-3]), "".join(clusters[:-4]), ""):
        search.edit("\x7f")
        if search.text != expected or search.cursor != len(list(display.graphemes(expected))):
            return False, f"Search backspace state wrong: {search.text!r}/{search.cursor}"
    search.text = "a中👩🏽\u200d💻e\u0301🇨🇳"
    search.cursor = 0
    for cells, expected in ((0, 0), (1, 1), (3, 2), (5, 3), (6, 4), (8, 5)):
        search.position(0, cells)
        if search.cursor != expected:
            return False, f"Search position({cells}) = {search.cursor}, expected {expected}"
    state = SimpleNamespace(
        notice="",
        _screen=SimpleNamespace(getmaxyx=lambda: (24, 80)),
        _top_page=lambda: "packages",
        _package_editing=True,
        _package_search="👩🏽\u200d💻e\u0301🇨🇳",
        _rows_cache=[],
    )
    renorm_manager_ui.ManagerUI._handle(state, "\x7f")
    if state._package_search != "👩🏽\u200d💻e\u0301":
        return False, f"Manager package search removed partial cluster: {state._package_search!r}"
    return True, "search cursor/position and backspace keep grapheme clusters"


def _unicode_vendor_probe():
    import subprocess

    script = r"""
import builtins, socket, sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
real_import = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == "ctypes" or name.startswith("ctypes."):
        raise AssertionError("ctypes import attempted")
    return real_import(name, *args, **kwargs)
builtins.__import__ = guarded
def no_network(*_args, **_kwargs):
    raise AssertionError("network attempted")
socket.socket = no_network
sys.path.insert(0, str(root / "bin"))
import renorm_display as display
path = Path(sys.modules["wcwidth"].__file__).resolve()
assert path.is_relative_to(root / "bin/vendor"), path
assert "uniseg" not in sys.modules
assert sys.modules["wcwidth"].__version__ == "0.9.6"
assert "ctypes" not in sys.modules
assert display.display_width("中文e\u0301👩🏽‍💻1️⃣🇨🇳") == 11
assert list(display.graphemes("👨‍👩‍👧‍👦🇨🇳1️⃣")) == ["👨‍👩‍👧‍👦", "🇨🇳", "1️⃣"]
print("OK")
"""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [sys.executable, "-B", "-S", "-c", script, str(ROOT)],
        capture_output=True, text=True, timeout=30, env=env, check=False,
    )
    if result.returncode:
        return False, f"isolated import failed: {result.stderr.strip() or result.stdout.strip()}"
    listed = set((ROOT / "scripts/release-files.txt").read_text().splitlines())
    for path in (ROOT / "bin/vendor").rglob("*"):
        if not path.is_file() or path.name == ".DS_Store" or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(ROOT).as_posix()
        if relative not in listed:
            return False, f"release manifest is missing {relative}"
    for relative in ("bin/vendor/README.md", "bin/vendor/UNICODE-LICENSE.txt",
                     "bin/vendor/wcwidth/LICENSE"):
        if relative not in listed:
            return False, f"release manifest is missing {relative}"
    if any("uniseg" in entry for entry in listed):
        return False, "removed uniseg file remains in release manifest"
    for relative in ("bin/renorm_display.py", "bin/renorm_prompt.py", "bin/renorm_platform.py",
                     "bin/renorm_deps.py", "deps/apt.txt", "docs/development.md",
                     "docs/installation.md", ".github/workflows/platform.yml",
                     ".github/workflows/release.yml", "THIRD_PARTY_NOTICES.md",
                     "bin/vendor/README.md"):
        text = (ROOT / relative).read_text().lower()
        for removed in ("utf8proc", "uniseg"):
            if removed in text:
                return False, f"removed {removed} reference remains in {relative}"
    return True, "vendored wcwidth imports, data, licenses and release manifest verified without ctypes or network"


def _provider_probe(selected, shared_compatible, private_healthy):
    import renorm_deps

    with TemporaryDirectory(prefix="rt-contract-provider-") as folder:
        base = Path(folder)
        app = fake_app(base / "app")
        shared_dir = base / "shared"
        shared = _tool(shared_dir / "rg", compatible=shared_compatible)
        private = app.RUNTIME_DATA / "tools/rg/rg"
        deps = renorm_deps.Dependencies(app)
        if private_healthy:
            import renorm_private
            _tool(private, compatible=True)
            root = app.RUNTIME_DATA / "tools/rg"
            records = renorm_private.load(app)
            record = renorm_private.capture(
                app, "rg", renorm_private.BACKEND_RELEASE, root, version="rg 16.0.0")
            renorm_private.save(app, renorm_private.set_record(records, "rg", record))
        deps.base_path = [shared_dir]
        deps.names = ["rg"]
        deps.libraries = {}
        deps.env = dict(deps.env, PATH=str(shared_dir) + ":/usr/bin:/bin")
        decision = deps.resolve("rg", policy=selected, probe=True)
        expected = (
            str(shared)
            if selected == "shared" and shared_compatible
            else (str(private) if selected == "private" and private_healthy else None)
        )
        actual = str(decision["target"]) if decision["target"] is not None else None
        if actual != expected:
            return (
                False,
                f"selected={selected}, shared_ok={shared_compatible}, private_ok={private_healthy}: target={actual}, status={decision['status']}",
            )
        return (
            True,
            f"target={Path(actual).name if actual else None}, status={decision['status']}",
        )


def _shared_order_probe(mode):
    import renorm_deps

    with TemporaryDirectory(prefix="rt-contract-order-") as folder:
        base = Path(folder)
        app = fake_app(base / "app")
        first_dir, second_dir = base / "first", base / "second"
        first = _tool(first_dir / "rg", compatible=mode != "leading-incompatible")
        _tool(second_dir / "rg", compatible=True)
        deps = renorm_deps.Dependencies(app)
        deps.base_path = [first_dir, second_dir]
        deps.names = ["rg"]
        deps.libraries = {}
        deps.env = dict(deps.env, PATH=f"{first_dir}:{second_dir}:/usr/bin:/bin")
        decision = deps.resolve("rg", policy="shared", probe=True)
        expected = None if mode == "leading-incompatible" else str(first)
        actual = str(decision["target"]) if decision["target"] is not None else None
        if actual != expected:
            return False, f"shared target={actual}, status={decision['status']}"
        return True, f"shared target={actual or None}, status={decision['status']}"


def _file_check(payload, expect_reject):
    import renorm_config

    with TemporaryDirectory(prefix="rt-contract-config-") as folder:
        base = Path(folder)
        app = fake_app(base)
        path = renorm_config.config_path(app)
        path.parent.mkdir(mode=0o700, parents=True)
        before = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload, indent=2).encode() + b"\n"
        )
        path.write_bytes(before)
        try:
            renorm_config.load(app, renorm_config.Catalog(ROOT))
        except (RuntimeError, ValueError) as error:
            if path.read_bytes() != before:
                return (
                    False,
                    f"file was rewritten while rejecting ({type(error).__name__})",
                )
            if not expect_reject:
                return False, f"unexpectedly rejected: {error}"
            return True, f"rejected read-only: {str(error).split(': ', 1)[-1][:100]}"
        if expect_reject:
            return False, "accepted input that the contract requires rejecting"
        if path.read_bytes() != before:
            return False, "load rewrote the file"
        return True, "accepted without rewriting the file"


def _v3_sample():
    import renorm_config

    catalog = renorm_config.Catalog(ROOT)
    return {
        "version": 3,
        "features": {name: True for name in catalog.features},
        "languages": {
            name: {role: True for role in info["components"]}
            for name, info in catalog.languages.items()
        },
        "dependencies": {
            "providers": {name: "shared" for name in sorted(catalog.tool_names())}
        },
        "python": {"mode": "auto", "path": None},
    }


def _config_probe(case):
    import renorm_config

    catalog = renorm_config.Catalog(ROOT)
    if case == "v3-complete":
        sample = _v3_sample()
        try:
            normalized = catalog.normalized(sample)
        except RuntimeError as error:
            return False, f"complete explicit v3 rejected: {error}"
        ok = (
            normalized.get("version") == 3
            and normalized.get("dependencies", {}).get("providers")
            == sample["dependencies"]["providers"]
        )
        return (
            ok,
            f"version={normalized.get('version')}, providers={len(normalized.get('dependencies', {}).get('providers', {}))}",
        )
    if case == "missing-provider":
        sample = _v3_sample()
        sample["dependencies"]["providers"].pop(next(iter(sample["dependencies"]["providers"])))
        try:
            normalized = catalog.normalized(sample)
        except RuntimeError as error:
            return True, f"rejected: {error}"
        return (
            False,
            f"accepted incomplete dependencies {normalized['dependencies']}; resolver derives the default",
        )
    if case == "unknown-field":
        sample = _v3_sample()
        sample["unknown_field"] = True
        try:
            normalized = catalog.normalized(sample)
        except RuntimeError as error:
            return True, f"rejected: {error}"
        return (
            False,
            f"accepted unknown top-level field (normalized keys: {sorted(normalized)})",
        )
    if case == "unknown-dependency":
        sample = _v3_sample()
        sample["dependencies"]["providers"]["not-in-catalog"] = "shared"
        try:
            catalog.normalized(sample)
        except RuntimeError as error:
            return True, f"rejected unknown dependency: {error}"
        return False, "accepted an unknown dependency"
    if case == "preset-persisted":
        config = catalog.preset_config("minimal")
        if "preset" in config:
            return (
                False,
                f"default/preset configuration persists preset={config['preset']!r}",
            )
        return True, "default configuration has no preset field"
    if case == "features-default":
        for preset in ("minimal", "recommended", "full"):
            config = catalog.preset_config(preset)
            if not all(config["features"].values()) or not all(
                value
                for roles in config["languages"].values()
                for value in roles.values()
            ):
                return False, f"{preset} does not enable every feature and component"
        return True, "all features/components default On for every preset"
    if case == "complete-map-initialization":
        config = catalog.default_config()
        providers = (config.get("dependencies") or {}).get("providers")
        if isinstance(providers, dict) and providers:
            return True, f"{len(providers)} explicit providers initialized"
        return (
            False,
            f"initial configuration has only {config.get('dependencies')}; providers stay implicit",
        )
    if case == "reject-v2":
        try:
            catalog.normalized({"version": 2})
        except RuntimeError as error:
            return True, f"rejected old configuration read-only: {error}"
        return (
            False,
            "legacy implementation accepts configuration version 2 (its current format)",
        )
    if case == "python-independent":
        config = catalog.preset_config("minimal")
        config["features"] = {
            name: not value for name, value in config["features"].items()
        }
        normalized = catalog.normalized(config)
        if normalized["python"] != {"mode": "auto", "path": None}:
            return (
                False,
                f"feature normalization changed python selection: {normalized['python']}",
            )
        return True, "feature changes preserve python selection"
    if case == "explicit-false":
        config = catalog.preset_config("minimal")
        feature = next(iter(catalog.features))
        language = next(iter(catalog.languages))
        role = next(iter(catalog.languages[language]["components"]))
        config["features"][feature] = False
        config["languages"][language][role] = False
        normalized = catalog.normalized(config)
        if (
            normalized["features"][feature] is not False
            or normalized["languages"][language][role] is not False
        ):
            return False, "explicit false value was not preserved"
        return True, f"{feature}=false and {language}.{role}=false preserved"
    raise RuntimeError(f"unknown configuration probe: {case}")


def _config_activity_probe():
    import renorm_config
    import renorm_maintenance
    import renorm_manager
    import renorm_python

    with TemporaryDirectory(prefix="rt-contract-config-active-") as folder:
        app = fake_app(Path(folder) / "app")
        catalog = renorm_config.Catalog(ROOT)
        base = catalog.default_config()
        renorm_config.save(app, base)
        before = renorm_config.snapshot(app)
        changed = json.loads(json.dumps(base))
        changed["features"][next(iter(changed["features"]))] = False
        plan = renorm_manager.config_plan(app, changed)
        plan.update({"config": changed,
                     "base": renorm_manager.snapshot_digest(renorm_config.snapshot(app))})
        active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
                  "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
                  "unknown": False}
        with patch.object(renorm_maintenance, "activity", return_value=active):
            try:
                renorm_manager.apply_config_plan(app, plan)
            except RuntimeError as error:
                assert "Close running" in str(error), error
            else:
                raise AssertionError("active runtime allowed configuration apply")
            with patch.object(renorm_maintenance.renorm_python, "set_python",
                              return_value={"path": "/opt/python/bin/python3"}):
                try:
                    renorm_maintenance.set_python(app, "/opt/python/bin/python3")
                except RuntimeError as error:
                    assert "Close running" in str(error), error
                else:
                    raise AssertionError("active runtime allowed Python configuration write")
        assert renorm_config.snapshot(app) == before
        return True, "active runtime blocks Feature, Provider and Python writes before saving"


def _config_feature_probe():
    import renorm_config
    import renorm_maintenance
    import renorm_manager
    import renorm_private

    with TemporaryDirectory(prefix="rt-contract-feature-config-") as folder:
        app = fake_app(Path(folder) / "app")
        catalog = renorm_config.Catalog(ROOT)
        base = catalog.default_config()
        renorm_config.save(app, base)
        renorm_private.save(app, renorm_private.empty())
        record_before = renorm_private.record_path(app).read_bytes()
        changed = json.loads(json.dumps(base))
        feature = next(iter(changed["features"]))
        changed["features"][feature] = not changed["features"][feature]
        inactive = {"status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}
        plan = renorm_manager.config_plan(app, changed)
        plan.update({"config": changed,
                     "base": renorm_manager.snapshot_digest(renorm_config.snapshot(app))})
        with patch.object(renorm_maintenance, "activity", return_value=inactive), \
                patch.object(renorm_maintenance, "install",
                             side_effect=AssertionError("Feature change attempted package installation")):
            renorm_manager.apply_config_plan(app, plan)
        saved = renorm_config.load(app, catalog)
        assert saved["features"][feature] == changed["features"][feature]
        assert saved["dependencies"] == base["dependencies"]
        assert saved["python"] == base["python"]
        assert renorm_private.record_path(app).read_bytes() == record_before
        return True, "Feature change saved configuration only; Providers, Python and installations untouched"


def _config_provider_probe():
    import renorm_config
    import renorm_deps
    import renorm_maintenance
    import renorm_manager
    import renorm_private

    with TemporaryDirectory(prefix="rt-contract-provider-config-") as folder:
        app = fake_app(Path(folder) / "app")
        catalog = renorm_config.Catalog(ROOT)
        base = _v3_sample()
        base["dependencies"]["providers"]["typst"] = "private"
        renorm_config.save(app, base)
        renorm_private.save(app, renorm_private.empty())
        record_before = renorm_private.record_path(app).read_bytes()
        changed = json.loads(json.dumps(base))
        changed["dependencies"]["providers"]["typst"] = "shared"
        changed["features"][next(iter(changed["features"]))] = False
        changed["python"] = {"mode": "auto", "path": None}
        inactive = {"status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}
        plan = renorm_manager.config_plan(app, changed)
        plan.update({"config": changed,
                     "base": renorm_manager.snapshot_digest(renorm_config.snapshot(app))})
        with patch.object(renorm_maintenance, "activity", return_value=inactive), \
                patch.object(renorm_maintenance, "install",
                             side_effect=AssertionError("Provider change attempted package installation")):
            renorm_manager.apply_config_plan(app, plan)
        saved = renorm_config.load(app, catalog)
        assert saved == catalog.normalized(changed)
        assert saved["dependencies"]["providers"]["typst"] == "shared"
        assert saved["features"] == changed["features"]
        assert saved["python"] == base["python"]
        assert renorm_private.record_path(app).read_bytes() == record_before
        assert not (app.RUNTIME_DATA / "dependencies.json").exists()
        assert not (app.RUNTIME_DATA / "commands").exists()
        assert not (app.STATE / "execution-plan.json").exists()
        return True, "Provider/Feature change saved complete v3 configuration only; install, records and runtime state untouched"


def _lock_exclusive_probe():
    import signal
    import subprocess

    import renorm_maintenance as maintenance

    with isolation.isolated_environment(prefix="rt-contract-lock-") as layout:
        app = SimpleNamespace(STATE=layout.state / "renormterm")
        child_code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import renorm_maintenance as m\n"
            "with m.locked(SimpleNamespace(STATE=Path(sys.argv[2]))):\n"
            "    print('acquired')\n"
        )
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", child_code, str(ROOT / "bin"), str(app.STATE)],
            env=layout.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            with maintenance.locked(app):
                try:
                    child.wait(timeout=0.4)
                    blocked = False
                except subprocess.TimeoutExpired:
                    blocked = True
            output, error = child.communicate(timeout=5)
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=5)
        if not blocked:
            return (
                False,
                f"second process exited while lock was held: exit {child.returncode}, {error.decode('utf-8', 'replace')[:160]}",
            )
        if child.returncode != 0 or b"acquired" not in output:
            return (
                False,
                f"waiter did not acquire after release: exit {child.returncode}, {error.decode('utf-8', 'replace')[:160]}",
            )
        return True, "second process blocked while held and acquired after release"


def _lock_scripts(layout, tools, **extra):
    import refactor_lock as fixture

    return fixture.child_env(layout, tools, **extra)


def _lock_startup_probe():
    import subprocess
    import time

    import refactor_lock as fixture
    import refactor_isolation as isolation

    with isolation.isolated_environment(prefix="rt-lk-") as layout:
        tools = fixture.make_tools(layout.root / "tools")
        project = layout.home / "project"
        project.mkdir(parents=True)
        try:
            acquired = layout.root / "acquired"
            release = layout.root / "release"
            observed = layout.root / "observed"
            maintenance = fixture.CHILD_PRELUDE + """
import time
import renorm_maintenance

app = fixture.make_app(layout, tools)
with renorm_maintenance.locked(app):
    (layout.root / "acquired").write_text("1")
    (layout.root / "config-state.txt").write_text("new")
    deadline = time.time() + 10
    while not (layout.root / "release").exists() and time.time() < deadline:
        time.sleep(0.01)
"""
            startup = fixture.CHILD_PRELUDE + """
def validate(command):
    (layout.root / "observed").write_text(
        (layout.root / "config-state.txt").read_text() if (layout.root / "config-state.txt").exists() else "missing")

app = fixture.make_app(layout, tools, startup_validation=validate)
manager = fixture.manager_for(app)
manager.frontend = lambda name: 0
os.environ.pop("ZELLIJ", None)
os.environ.pop("TMUX", None)
(layout.root / "startup-started").write_text("1")
manager.open(str(layout.home / "project"))
"""
            (layout.root / "config-state.txt").write_text("old")
            env = _lock_scripts(layout, tools)
            with isolation.owned_process(
                    [sys.executable, "-B", "-c", maintenance], env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) as waiting:
                if not isolation.wait_until(acquired.exists):
                    return False, "maintenance could not acquire the lock"
                with isolation.owned_process(
                        [sys.executable, "-B", "-c", startup], env,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE) as creating:
                    storage = layout.state / "renormterm"
                    try:
                        if not isolation.wait_until(
                                (layout.root / "startup-started").exists):
                            return False, "startup child did not start"
                        time.sleep(0.25)
                        if creating.poll() is not None:
                            return False, "startup did not wait for the maintenance lock"
                        if observed.exists():
                            return False, "startup planned before maintenance released the lock"
                        if (storage / "managed/index.json").exists():
                            return False, "startup created project state while maintenance was running"
                        if (storage / "fake-tools/attach-started").exists():
                            return False, "startup spawned a runtime while maintenance was running"
                        release.write_text("1")
                        _, waiting_error = waiting.communicate(timeout=10)
                        if waiting.returncode:
                            return False, "maintenance failed: " + waiting_error.decode("utf-8", "replace")[:200]
                        _, creating_error = creating.communicate(timeout=10)
                        if creating.returncode:
                            return False, "startup failed after waiting: " + creating_error.decode("utf-8", "replace")[:200]
                    finally:
                        release.write_text("1")
            if observed.read_text() != "new":
                return False, f"startup used stale state: {observed.read_text()!r}"
            index = layout.state / "renormterm/managed/index.json"
            if not index.is_file():
                return False, "startup did not create project registry after release"
            return True, "maintenance held the lock before startup planned or spawned; startup waited and read new state"
        finally:
            fixture.stop_tool_servers(layout, kill=True, unlink=True)


def _lock_release_probe():
    import subprocess
    import time

    import refactor_lock as fixture
    import refactor_isolation as isolation

    with isolation.isolated_environment(prefix="rt-lk-") as layout:
        tools = fixture.make_tools(layout.root / "tools")
        project = layout.home / "project"
        project.mkdir(parents=True)
        import hashlib
        workspace = "renormterm-" + hashlib.sha256(os.fsencode(project)).hexdigest()[:12]
        store = layout.state / "renormterm/managed"
        store.mkdir(mode=0o700, parents=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3, "workspaces": {workspace: {"path": str(project)}},
            "terminals": {}}))
        try:
            startup = fixture.CHILD_PRELUDE + """
def validate(command):
    (layout.root / "validation").write_text("1")

app = fixture.make_app(layout, tools, startup_validation=validate)
manager = fixture.manager_for(app)
manager.ensure_ui(os.environ["WORKSPACE_NAME"])
"""
            maintenance = fixture.CHILD_PRELUDE + """
import renorm_activity
import renorm_maintenance

app = fixture.make_app(layout, tools)
with renorm_maintenance.locked(app):
    report = renorm_activity.activity(app)
    (layout.root / "maintenance").write_text(json.dumps({
        "status": report["status"], "sessions": report["sessions"],
        "blocks": renorm_activity.blocks(report),
    }))
"""
            env = _lock_scripts(layout, tools, WORKSPACE_NAME=workspace,
                                FAKE_SERVER_DELAY="0.4")
            with isolation.owned_process(
                    [sys.executable, "-B", "-c", startup], env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) as creating:
                attach = layout.state / "renormterm/fake-tools/attach-started"
                if not isolation.wait_until(attach.exists):
                    return False, "workspace process was not created"
                with isolation.owned_process(
                        [sys.executable, "-B", "-c", maintenance], env,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE) as waiting:
                    result = layout.root / "maintenance"
                    time.sleep(0.15)
                    if waiting.poll() is not None:
                        return False, "maintenance did not wait for the startup lock"
                    if result.exists():
                        return False, "maintenance acquired the lock while startup was creating"
                    _, creating_error = creating.communicate(timeout=10)
                    if creating.returncode:
                        return False, "workspace startup failed: " + creating_error.decode("utf-8", "replace")[:200]
                    _, waiting_error = waiting.communicate(timeout=10)
                    if waiting.returncode:
                        return False, "maintenance failed after waiting: " + waiting_error.decode("utf-8", "replace")[:200]
            report = json.loads(result.read_text())
            if (report["status"] != "active" or workspace not in report["sessions"]
                    or not report["blocks"]):
                return False, f"waiting maintenance did not observe active runtime: {report}"
            return True, "startup retained the lock through process creation and readiness; waiting maintenance observed active evidence"
        finally:
            fixture.stop_tool_servers(layout, kill=True, unlink=True)


def _lock_maintenance_recheck_probe():
    import subprocess
    import time

    import refactor_lock as fixture
    import refactor_isolation as isolation

    with isolation.isolated_environment(prefix="rt-lk-") as layout:
        tools = fixture.make_tools(layout.root / "tools")
        project = layout.home / "project"
        project.mkdir(parents=True)
        import hashlib
        workspace = "renormterm-" + hashlib.sha256(os.fsencode(project)).hexdigest()[:12]
        store = layout.state / "renormterm/managed"
        store.mkdir(mode=0o700, parents=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3, "workspaces": {workspace: {"path": str(project)}},
            "terminals": {}}))
        try:
            startup = fixture.CHILD_PRELUDE + """
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)
manager.ensure_ui(os.environ["WORKSPACE_NAME"])
"""
            maintenance = fixture.CHILD_PRELUDE + """
import renorm_activity
import renorm_maintenance

app = fixture.make_app(layout, tools)
with renorm_maintenance.locked(app):
    report = renorm_activity.activity(app)
    if renorm_activity.blocks(report):
        outcome = {"blocked": True, "status": report["status"]}
    else:
        (layout.root / "mutated").write_text("changed")
        outcome = {"blocked": False, "status": report["status"]}
    (layout.root / "outcome").write_text(json.dumps(outcome))
"""
            env = _lock_scripts(layout, tools, WORKSPACE_NAME=workspace,
                                FAKE_SERVER_DELAY="0.4")
            with isolation.owned_process(
                    [sys.executable, "-B", "-c", startup], env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) as creating:
                attach = layout.state / "renormterm/fake-tools/attach-started"
                if not isolation.wait_until(attach.exists):
                    return False, "workspace process was not created"
                with isolation.owned_process(
                        [sys.executable, "-B", "-c", maintenance], env) as waiting:
                    outcome = layout.root / "outcome"
                    time.sleep(0.15)
                    if waiting.poll() is not None or outcome.exists():
                        return False, "maintenance checked activity before lock wait completed"
                    _, creating_error = creating.communicate(timeout=10)
                    if creating.returncode:
                        return False, "workspace startup failed: " + creating_error.decode("utf-8", "replace")[:200]
                    rc = waiting.wait(timeout=10)
                    if rc:
                        return False, f"waiting maintenance exited {rc}"
            data = json.loads(outcome.read_text())
            if not data["blocked"] or (layout.root / "mutated").exists():
                return False, f"maintenance mutated after waiting for active startup: {data}"
            return True, "maintenance acquired the lock only after startup finished and then rechecked active evidence to block mutation"
        finally:
            fixture.stop_tool_servers(layout, kill=True, unlink=True)


def _lock_no_reentrant_probe():
    import subprocess

    import refactor_lock as fixture
    import refactor_isolation as isolation

    with isolation.isolated_environment(prefix="rt-lk-") as layout:
        tools = fixture.make_tools(layout.root / "tools")
        project = layout.home / "project"
        project.mkdir(parents=True)
        import hashlib
        workspace = "renormterm-" + hashlib.sha256(os.fsencode(project)).hexdigest()[:12]
        store = layout.state / "renormterm/managed"
        store.mkdir(mode=0o700, parents=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3, "workspaces": {workspace: {"path": str(project)}},
            "terminals": {}}))
        try:
            script = fixture.CHILD_PRELUDE + """
import renorm_manage
import renorm_maintenance

def forbidden(*args, **kwargs):
    raise AssertionError("startup reentered the maintenance lock")

renorm_maintenance.locked = forbidden
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)
manager.ensure_ui(os.environ["WORKSPACE_NAME"])
manager.new_terminal(os.environ["WORKSPACE_NAME"], "", "/bin/sh")
manager.frontend = lambda name: 0
os.environ.pop("ZELLIJ", None)
os.environ.pop("TMUX", None)
second = layout.home / "second"
second.mkdir()
manager.open(str(second))
print("ok")
"""
            result = fixture.run_child(
                script, layout, tools, timeout=12, WORKSPACE_NAME=workspace)
            if result.returncode != 0:
                return False, f"startup reacquired the maintenance lock or failed: {result.stderr[:240]}"
            if result.stdout.strip() != "ok":
                return False, f"unexpected child output: {result.stdout!r}"
            state = layout.state / "renormterm"
            if not (state / "managed/index.json").is_file():
                return False, "startup did not persist workspace state"
            return True, "workspace UI, terminal creation and open completed without nested maintenance lock acquisition"
        finally:
            fixture.stop_tool_servers(layout, kill=True, unlink=True)


def _lock_crash_probe():
    import subprocess

    import refactor_lock as fixture
    import refactor_isolation as isolation

    details = []
    for kind in ("workspace", "terminal"):
        with isolation.isolated_environment(prefix="rt-lk-") as layout:
            tools = fixture.make_tools(layout.root / "tools")
            project = layout.home / "project"
            project.mkdir(parents=True)
            import hashlib
            workspace = "renormterm-" + hashlib.sha256(os.fsencode(project)).hexdigest()[:12]
            if kind == "terminal":
                store = layout.state / "renormterm/managed"
                store.mkdir(mode=0o700, parents=True)
                (store / "index.json").write_text(json.dumps({
                    "version": 3, "workspaces": {workspace: {"path": str(project)}},
                    "terminals": {}}))
            try:
                if kind == "workspace":
                    script = fixture.CHILD_PRELUDE + """
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)
name = manager.project_for(str(layout.home / "project"), opening=True)
manager.print_startup_summary = lambda: os._exit(91)
manager.ensure_ui(name)
"""
                else:
                    script = fixture.CHILD_PRELUDE + """
app = fixture.make_app(layout, tools)
manager = fixture.manager_for(app)

def crash(data):
    os._exit(92)

manager.write_index = crash
manager.new_terminal(os.environ["WORKSPACE_NAME"], "", "/bin/sh")
"""
                result = fixture.run_child(
                    script, layout, tools, timeout=12, WORKSPACE_NAME=workspace)
                expected = 91 if kind == "workspace" else 92
                if result.returncode != expected:
                    return False, f"{kind} fault injection exited {result.returncode}: {result.stderr[:200]}"
                app = fixture.make_app(layout, tools)
                import renorm_activity
                if not isolation.wait_until(
                        lambda: renorm_activity.activity(app)["status"] == "active"):
                    return False, f"{kind} crash left surviving runtime undetected: {renorm_activity.activity(app)}"
                import renorm_maintenance
                with renorm_maintenance.locked(app):
                    report = renorm_activity.activity(app)
                    if report["status"] != "active" or not renorm_activity.blocks(report):
                        return False, f"{kind} crash evidence did not block maintenance: {report}"
                if kind == "terminal":
                    data = json.loads((layout.state / "renormterm/managed/index.json").read_text())
                    if data["terminals"]:
                        return False, "terminal crash registered a terminal record before fault"
                fixture.stop_tool_servers(layout, kill=True, unlink=False)
                sockets = fixture.make_app_layout_sockets(layout)
                leftover = [str(path) for path in sockets.rglob("*") if path.is_socket()]
                if not leftover:
                    return False, f"{kind} crash did not leave residual socket evidence to verify"
                if not isolation.wait_until(
                        lambda: not renorm_activity.blocks(renorm_activity.activity(app))):
                    return False, f"{kind} stale residual socket was treated as active: {renorm_activity.activity(app)}"
                with renorm_maintenance.locked(app):
                    if renorm_activity.blocks(renorm_activity.activity(app)):
                        return False, f"{kind} maintenance still blocked after runtime exited"
                details.append(f"{kind} crash exit {expected}, live evidence blocked, stale socket ignored")
            finally:
                fixture.stop_tool_servers(layout, kill=True, unlink=True)
    return True, "; ".join(details)


def _install_active_probe():
    import renorm_maintenance as maintenance

    calls = []
    app = SimpleNamespace(
        install=lambda options: calls.append(options) or "installer-ran"
    )
    options = SimpleNamespace(prune_unused_private=False)
    with patch.object(
        maintenance, "activity", return_value={"sessions": ["live-workspace"]}
    ):
        try:
            result = maintenance.install(app, options)
        except RuntimeError as error:
            return True, f"blocked: {error}"
    if calls:
        return (
            False,
            f"activity reported live-workspace; install wrapper still called {result}",
        )
    return False, f"no active-runtime rejection; result={result}"


def _thin_entry_probe():
    import ast
    import subprocess
    import sys

    source = (ROOT / "bin/renorm").read_text()
    ast.parse(source, filename="bin/renorm", feature_version=(3, 8))
    ast.parse((ROOT / "bin/renorm_python.py").read_text(),
              filename="bin/renorm_python.py", feature_version=(3, 8))
    tree = ast.parse(source)
    top_imports = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_imports.add(node.module.split(".")[0])
    unexpected = top_imports - {"os", "pathlib", "sys", "renorm_python"}
    if unexpected:
        return False, f"thin entry imports application modules before selection: {sorted(unexpected)}"
    with isolation.isolated_environment(prefix="rt-contract-python-entry-") as layout:
        env = dict(layout.env, RENORM_PYTHON=sys.executable)
        system_python = Path("/usr/bin/python3")
        executable = str(system_python if system_python.is_file() else sys.executable)
        result = subprocess.run(
            [executable, "-B", str(ROOT / "bin/renorm"), "--help"],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0 or "RenormTerm" not in result.stdout:
            return False, f"entry failed under {executable}: {result.stderr[:200]}"
        writes = [path for root in (layout.config, layout.state, layout.home / ".local")
                  if root.exists() for path in root.rglob("*")]
        if writes:
            return False, f"read-only help wrote user paths: {[str(p) for p in writes[:3]]}"
    return True, "old-syntax thin entry selects an interpreter before loading the split application"


def _python_capability_probe():
    import os
    import sys

    import renorm_python

    info = renorm_python.probe_python(sys.executable)
    if not info["compatible"] or info["missing"]:
        return False, f"supported interpreter rejected: {info['error']}"
    required = {"curses", "_curses", "ctypes", "fcntl", "gzip", "hashlib", "tarfile", "zipfile"}
    if set(renorm_python.PROBE_MODULES) != required:
        return False, f"lightweight compatibility definition changed: {renorm_python.PROBE_MODULES}"
    if "compile(" in renorm_python._PROBE:
        return False, "runtime capability probe compiles application sources"
    with TemporaryDirectory(prefix="rt-contract-python-cap-") as folder:
        broken = Path(folder) / "broken_app.py"
        broken.write_text("def broken(:\n    pass\n")
        with patch.object(renorm_python, "_application_sources", return_value=[str(broken)]):
            runtime = renorm_python.probe_python(sys.executable)
        if not runtime["compatible"]:
            return False, "runtime probe depended on application source syntax"
        try:
            renorm_python.validate_application_sources([str(broken)])
        except RuntimeError:
            pass
        else:
            return False, "release source validation accepted broken Python syntax"
        try:
            renorm_python.validate_python_source("future.py", b"type Alias = int\n")
        except RuntimeError:
            pass
        else:
            return False, "release source validation accepted syntax newer than the minimum grammar"
    if renorm_python.validate_application_sources() < 28:
        return False, "release source validation did not cover shipped Python sources"
    rejected = {
        "path": "/probe/python3", "resolved": "/probe/python3", "version": (3, 10, 0),
        "version_text": "3.10.0", "compatible": False, "stable": False, "venv": False,
        "missing": ["requires Python 3.11+", "standard library _curses: missing"],
        "error": "requires Python 3.11+; standard library _curses: missing",
    }
    metadata = {
        "path": "/probe/other/python3", "resolved": "/probe/other/python3",
        "version": (3, 10, 0), "version_text": "3.10.0", "venv": False, "conda": False,
        "stable": False, "compatible": False, "potential_stable": False, "missing": [],
        "error": "requires Python 3.11+; standard library _curses: missing",
    }
    with patch.dict(os.environ, {"RENORM_PYTHON": ""}), \
            patch.object(renorm_python, "_candidate_paths",
                         return_value=[("/probe/python3", "path")]), \
            patch.object(renorm_python, "probe_metadata", return_value=metadata), \
            patch.object(renorm_python, "probe_python", return_value=rejected):
        try:
            renorm_python.resolve_python()
        except RuntimeError as error:
            message = str(error)
        else:
            return False, "incompatible-only candidates were accepted"
    for expected in ("/probe/other/python3", "_curses", "3.11", "Probed candidates",
                     "RENORM_PYTHON", "renorm manage python --set"):
        if expected not in message:
            return False, f"no-candidate error lacks {expected!r}: {message}"
    return True, "lightweight runtime capabilities and development/release source validation verified"


def _python_lazy_selection_probe():
    import os
    import sys

    import renorm_python

    first, second, third = "/probe/3.15/python3", "/probe/3.12/python3", "/probe/3.13/python3"

    def metadata(path, version):
        return {
            "path": path, "resolved": path, "version": tuple(version),
            "version_text": ".".join(map(str, version)), "venv": False,
            "conda": False, "error": "", "missing": [], "stable": False,
            "compatible": False, "potential_stable": True,
        }

    metadata_map = {
        first: metadata(first, (3, 15, 0)),
        second: metadata(second, (3, 12, 0)),
        third: metadata(third, (3, 13, 0)),
    }
    full_calls = []

    def full(path):
        full_calls.append(path)
        if path == sys.executable:
            return {"path": path, "resolved": path, "version": (3, 9, 0),
                    "version_text": "3.9.0", "compatible": False, "stable": False,
                    "venv": False, "missing": ["requires Python 3.11+"],
                    "error": "requires Python 3.11+"}
        version = (3, 12, 0) if path == second else ((3, 15, 0) if path == first else (3, 13, 0))
        return {"path": path, "resolved": path, "version": version,
                "version_text": ".".join(map(str, version)), "compatible": True,
                "stable": True, "venv": False, "missing": [], "error": ""}

    with patch.dict(os.environ, {"RENORM_PYTHON": ""}), \
            patch.object(renorm_python, "_candidate_paths",
                         return_value=[(sys.executable, "current"), (first, "uv"),
                                       (second, "uv"), (third, "uv")]), \
            patch.object(renorm_python, "probe_metadata",
                         side_effect=lambda path: dict(metadata_map[path])):
        resolved = renorm_python.resolve_python(
            config_path="/nonexistent/renormterm/config.json", probe=full)
    if resolved["path"] != second or full_calls != [sys.executable, second]:
        return False, f"launch selection full-probed unused candidates: {full_calls}, selected={resolved['path']}"

    enumerated = []

    def enumerate_probe(path):
        enumerated.append(path)
        return {"path": path, "resolved": path, "version": (3, 12, 0),
                "version_text": "3.12.0", "compatible": True, "stable": True,
                "venv": False, "missing": [], "error": "", "imports": True,
                "data_filter": True}

    with patch.object(renorm_python, "_candidate_paths",
                      return_value=[(sys.executable, "current"),
                                    (first, "uv"), (second, "uv"), (third, "uv")]):
        entries = renorm_python.discover(environ={"PATH": ""}, probe=enumerate_probe)
    expected = {sys.executable, first, second, third}
    if set(enumerated) != expected or {entry["path"] for entry in entries} != expected:
        return False, f"Manager candidate enumeration was incomplete: {enumerated}"
    return True, "normal Auto full-probed only selected 3.12; Manager discovery enumerated every candidate"


def _python_auto_probe():
    import subprocess
    import sys

    with isolation.isolated_environment(prefix="rt-contract-python-auto-") as layout:
        env = dict(layout.env)
        env.pop("RENORM_PYTHON", None)
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/renorm"), "--help"],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0 or "Usage: renorm" not in result.stdout:
            return False, f"Auto launch failed: {result.stderr[:200]}"
        writes = [path for root in (layout.config, layout.state, layout.home / ".local")
                  if root.exists() for path in root.rglob("*")]
        if writes:
            return False, f"Auto selection wrote config or deployment data: {[str(p) for p in writes[:3]]}"
    return True, "Auto selected the compatible stable interpreter without writing configuration or manifest"


def _python_override_probe():
    import subprocess
    import sys

    with isolation.isolated_environment(prefix="rt-contract-python-env-") as layout:
        env = dict(layout.env, RENORM_PYTHON=sys.executable)
        accepted = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/renorm"), "--help"],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if accepted.returncode != 0 or "Usage: renorm" not in accepted.stdout:
            return False, f"valid override failed: {accepted.stderr[:200]}"
        if (layout.config / "renormterm/config.json").exists():
            return False, "RENORM_PYTHON override was persisted"
        env["RENORM_PYTHON"] = "/nonexistent/override-python"
        rejected = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/renorm"), "--help"],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if (rejected.returncode == 0 or "RENORM_PYTHON" not in rejected.stderr
                or "3.11" not in rejected.stderr or "Traceback" in rejected.stderr
                or "Usage: renorm" in rejected.stdout):
            return False, f"invalid override did not fail before app load: {rejected.stderr[:200]}"
        if (layout.config / "renormterm/config.json").exists():
            return False, "invalid RENORM_PYTHON override wrote configuration"
    return True, "one-run override validated through the same compatibility rules and never persisted"


def _python_explicit_fallback_probe():
    import json
    import subprocess
    import sys

    import renorm_config

    with isolation.isolated_environment(prefix="rt-contract-python-explicit-") as layout:
        env = dict(layout.env)
        env.pop("RENORM_PYTHON", None)
        missing = str(layout.root / "missing-python")
        config = renorm_config.Catalog(ROOT).default_config()
        config["python"] = {"mode": "explicit", "path": missing}
        config_path = layout.config / "renormterm/config.json"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(config, indent=2) + "\n")
        before = config_path.read_bytes()
        allowed = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/renorm"), "manage", "python", "--json"],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if allowed.returncode != 0:
            return False, f"maintenance fallback command failed: {allowed.stderr[:240]}"
        if "maintenance interpreter only" not in allowed.stderr or missing not in allowed.stderr:
            return False, f"maintenance fallback warning is missing: {allowed.stderr[:240]}"
        try:
            report = json.loads(allowed.stdout)
        except ValueError:
            return False, "maintenance fallback status was not JSON"
        if not report.get("fallback") or report["configuration"].get("selected") != missing:
            return False, "Explicit selection was not preserved/reported as maintenance fallback"
        if config_path.read_bytes() != before:
            return False, "Explicit fallback rewrote configuration"
        project = layout.root / "project"
        project.mkdir()
        blocked = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/renorm"), str(project)],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if (blocked.returncode == 0 or "configured Python" not in blocked.stderr
                or "workspace" not in blocked.stderr):
            return False, f"normal workspace launch was not refused under fallback: {blocked.stderr[:240]}"
        if config_path.read_bytes() != before or (layout.state / "renormterm/deployment.json").exists():
            return False, "refused workspace launch mutated configuration or deployment data"
    return True, "Explicit failure kept its value; maintenance commands warned; normal workspace launch refused"


def _python_manifest_probe():
    import json
    import subprocess
    import sys

    import renorm_python

    for relative in ("bin/renorm_app.py", "bin/renorm_maintenance.py", "bin/renorm_managed.py"):
        text = (ROOT / relative).read_text()
        for forbidden in ('info["python"]', 'manifest["python"]', 'manifest()["python"]',
                          'manifest.get("python")'):
            if forbidden in text:
                return False, f"deployment manifest still stores Python selection: {relative} {forbidden}"
    with isolation.isolated_environment(prefix="rt-contract-python-manifest-") as layout:
        manifest = layout.state / "renormterm/deployment.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({
            "root": str(ROOT), "links": {},
            "python": "/nonexistent/legacy-recorded-python",
        }) + "\n")
        env = dict(layout.env)
        env.pop("RENORM_PYTHON", None)
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin/renorm"), "--help"],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return False, f"legacy manifest python was still used as a selection source: {result.stderr[:240]}"
        resolved = renorm_python.resolve_python(
            config_path=layout.config / "renormterm/config.json", environ=env,
        )
        if "legacy-recorded-python" in str(resolved.get("path")) or resolved.get("source") == "recorded":
            return False, "legacy manifest Python path influenced selection"
    return True, "deployment manifest records deployment facts only; legacy python fields are ignored"


def _python_child_env_probe():
    import subprocess
    import sys

    with isolation.isolated_environment(prefix="rt-contract-python-child-") as layout:
        code = """
import importlib.machinery, importlib.util, os, sys
from unittest.mock import patch
path = sys.argv[1]
sys.path.insert(0, os.path.dirname(path))
loader = importlib.machinery.SourceFileLoader("contract_child_app", path)
spec = importlib.util.spec_from_loader(loader.name, loader)
app = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = app
loader.exec_module(app)
with patch.dict(os.environ, {"RENORM_PYTHON": "/stale/override"}):
    print(app.editor_env()["RENORM_PYTHON"])
    print(app.terminal_env()["RENORM_PYTHON"])
"""
        env = dict(layout.env)
        env.pop("RENORM_PYTHON", None)
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, str(ROOT / "bin/renorm_app.py")],
            env=env, cwd=str(layout.home), capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return False, f"child environment probe failed: {result.stderr[:240]}"
        lines = result.stdout.splitlines()
        if lines != [sys.executable, sys.executable]:
            return False, f"workspace/terminal children did not inherit selected interpreter: {lines}"
    return True, "editor/workspace and terminal environments derive RENORM_PYTHON from the selected interpreter"



def _activity_independent_probe():
    import hashlib
    import json
    import socket
    import subprocess
    import sys

    short = "/private/tmp" if sys.platform == "darwin" else "/tmp"
    with TemporaryDirectory(prefix="rt-ca-", dir=short) as folder, \
            isolation.isolated_environment(prefix="rt-contract-activity-ind-") as layout:
        runtime = Path(folder).resolve() / "run"
        runtime.mkdir(mode=0o700)
        state = layout.state / "renormterm"
        cache = layout.cache / "renormterm"
        home = layout.home
        import renorm_platform

        sockets = renorm_platform.socket_root(runtime, cache.parent, False, namespace=state)
        sockets.mkdir(mode=0o700, parents=True)
        contract = sockets / "contract_version_1"
        contract.mkdir(mode=0o700)
        project = home / "project"
        project.mkdir(parents=True)
        workspace = "renormterm-" + hashlib.sha256(os.fsencode(project)).hexdigest()[:12]
        store = state / "managed"
        store.mkdir(mode=0o700, parents=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3, "workspaces": {workspace: {"path": str(project)}},
            "terminals": {}}))
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(contract / workspace))
        listener.listen(8)
        server = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(60)",
             "--server", str(contract / workspace)],
            env=dict(os.environ, ZELLIJ_SESSION_NAME=workspace),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tools = Path(folder) / "tools"
        tools.mkdir()
        marker = Path(folder) / "tool-executed"
        for name in ("zellij", "tmux", "systemctl"):
            script = tools / name
            script.write_text('#!/bin/sh\nprintf executed > "$ACTIVITY_MARKER"\nexit 127\n')
            script.chmod(0o755)
        child_code = r"""
import json, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
paths = json.loads(sys.argv[2])
blocked = {"renorm_app", "renorm_manage", "renorm_deps", "renorm_config",
           "renorm_validation", "renorm_manager", "renorm_manager_ui",
           "renorm_maintenance", "renorm_macos", "renorm_display", "renorm_prompt",
           "renorm_settings", "renorm_settings_ui", "wcwidth"}
class Block:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in blocked:
            raise ImportError("blocked module import: " + fullname)
        return None
sys.meta_path.insert(0, Block())
import renorm_activity
app = SimpleNamespace(STATE=Path(paths["state"]), CACHE=Path(paths["cache"]),
                      HOME=Path(paths["home"]), RUNTIME=Path(paths["runtime"]),
                      ROOT=Path(paths["root"]), APP="renormterm")
report = renorm_activity.activity(app)
print(json.dumps({"status": report["status"], "sessions": report["sessions"],
                  "terminals": report["terminals"], "unknown": report["unknown"],
                  "evidence": report["evidence"], "modules": sorted(sys.modules)}))
"""
        paths = {"state": str(state), "cache": str(cache), "home": str(home),
                 "runtime": str(runtime), "root": str(ROOT)}
        env = dict(layout.env, PATH=str(tools), RENORM_PYTHON="",
                   ACTIVITY_MARKER=str(marker))
        try:
            result = subprocess.run(
                [sys.executable, "-B", "-c", child_code, str(ROOT / "bin"), json.dumps(paths)],
                env=env, cwd=str(home), capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                return False, f"standalone activity child failed: {result.stderr[:240]}"
            try:
                data = json.loads(result.stdout)
            except ValueError as error:
                return False, f"standalone activity produced invalid output: {error}: {result.stdout[:160]}"
            if (data["status"] != "active" or data["sessions"] != [workspace]
                    or data["unknown"]):
                return False, f"standalone activity misclassified live socket: {data}"
            leaked = sorted(set(data["modules"]) & {"renorm_app", "renorm_manage",
                                                     "renorm_deps", "renorm_config",
                                                     "renorm_validation", "renorm_manager",
                                                     "renorm_manager_ui", "renorm_maintenance",
                                                     "renorm_macos", "renorm_display", "wcwidth"})
            if leaked:
                return False, f"activity imported forbidden modules: {leaked}"
            if marker.exists():
                return False, "standalone activity executed a managed command"
            before = {str(path): isolation.tree_snapshot(path)
                      for path in (layout.config, layout.data, layout.home / "project",
                                   layout.state / "renormterm/managed") if path.exists()}
            env["RENORM_PYTHON"] = sys.executable
            env["RENORM_ORIGINAL_XDG_RUNTIME_DIR"] = str(runtime)
            env["XDG_RUNTIME_DIR"] = str(runtime)
            env["UV_PYTHON_INSTALL_DIR"] = str(layout.root / "no-uv-python")
            listing = subprocess.run(
                [sys.executable, "-B", str(ROOT / "bin/renorm"), "ls", "--format", "tsv"],
                env=env, cwd=str(home), capture_output=True, text=True, timeout=60)
            after = {str(path): isolation.tree_snapshot(path)
                     for path in (layout.config, layout.data, layout.home / "project",
                                  layout.state / "renormterm/managed") if path.exists()}
        finally:
            listener.close()
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
        if listing.returncode != 0:
            return False, f"renorm ls failed without Core tools: {listing.stderr[:240]}"
        lines = [line.split("\t") for line in listing.stdout.splitlines()]
        rows = {parts[0]: parts[1:] for parts in lines[1:] if len(parts) >= 3}
        if rows.get(str(project)) != ["Detached", ""]:
            return False, f"renorm ls did not fall back to direct evidence: {listing.stdout!r}"
        if before != after:
            return False, "renorm ls mutated config, project or managed records while falling back"
    return True, ("no-Core standalone activity reads direct socket evidence without commands; "
                  "renorm ls falls back to direct evidence when managed tools are unavailable "
                  "without changing config, project or managed records")


def _activity_unknown_probe():
    import hashlib
    import json
    import os
    import socket
    import subprocess
    import sys

    short = "/private/tmp" if sys.platform == "darwin" else "/tmp"
    with TemporaryDirectory(prefix="rt-ca-", dir=short) as folder, \
            isolation.isolated_environment(prefix="rt-contract-activity-unknown-") as layout:
        runtime = Path(folder).resolve() / "run"
        runtime.mkdir(mode=0o700)
        import renorm_activity
        import renorm_platform
        import renorm_process

        state = layout.state / "renormterm"
        cache = layout.cache / "renormterm"
        home = layout.home
        app = SimpleNamespace(STATE=state, CACHE=cache, HOME=home, RUNTIME=runtime,
                              ROOT=ROOT, APP="renormterm", host=renorm_platform)
        sockets = renorm_platform.socket_root(runtime, cache.parent, False, namespace=state)
        sockets.mkdir(mode=0o700, parents=True)
        project = home / "project"
        project.mkdir(parents=True)
        workspace = "renormterm-" + hashlib.sha256(os.fsencode(project)).hexdigest()[:12]
        store = state / "managed"
        store.mkdir(mode=0o700, parents=True)
        index = store / "index.json"
        index.write_text(json.dumps({
            "version": 3,
            "workspaces": {workspace: {"path": str(project), "closed": True,
                                       "operation": "close"}},
            "terminals": {"c" * 32: {"workspace": workspace, "name": "term",
                                     "default_name": "term", "name_auto": True,
                                     "created": 1}}}))
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        dead = subprocess.Popen([sys.executable, "-B", "-c", "pass"])
        dead.wait(timeout=10)
        clients = sockets / "clients"
        token = "a" * 32
        entry = clients / token
        clients.mkdir(mode=0o700)
        entry.mkdir(mode=0o700)
        record_path = entry / "client.json"
        preview_root = cache / "preview"
        preview_root.mkdir(mode=0o700, parents=True)
        preview = preview_root / str(child.pid)
        preview.mkdir(mode=0o700)
        old = __import__("time").time() - 3600
        os.utime(preview, (old, old))
        contract = sockets / "contract_version_1"
        contract.mkdir(mode=0o700)
        stale_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale_socket.bind(str(contract / "renormterm-stale"))
        stale_socket.close()
        import time
        identity = renorm_process.process(child.pid)
        if renorm_platform.DARWIN:
            parsed = time.strptime(" ".join(identity.start.split()),
                                   "%a %b %d %H:%M:%S %Y")
            other_start = time.strftime("%a %b %d %H:%M:%S %Y",
                                        time.localtime(time.mktime(parsed) - 86400))
        else:
            other_start = str(int(identity.start) + 1)
        record_path.write_text(json.dumps({"project": "renormterm-client", "pid": child.pid,
                                           "start": other_start}))
        try:
            report = renorm_activity.activity(app)
            if (report["status"] != "inactive" or report["unknown"]
                    or report["sessions"] or report["terminals"]
                    or renorm_activity.blocks(report)):
                return False, f"stale records, valid PID mismatch or preview dir were treated as active/unknown: {report}"
            record_path.write_text(json.dumps({"project": "renormterm-client",
                                               "pid": child.pid, "start": "reused"}))
            report = renorm_activity.activity(app)
            if (report["status"] != "unknown" or not report["unknown"]
                    or not any(str(record_path) in item for item in report["evidence"])):
                return False, f"corrupt start identity was treated as exited: {report}"
            record_path.write_text("{broken")
            report = renorm_activity.activity(app)
            if (report["status"] != "unknown" or not report["unknown"]
                    or not any(str(record_path) in item for item in report["evidence"])):
                return False, f"corrupt owned client record did not name evidence: {report}"
            message = renorm_activity.activity_message(report)
            if "unverified process state" not in message or str(record_path) not in message:
                return False, f"unknown evidence message lacks concrete reason: {message}"
            if os.geteuid() != 0:
                record_path.write_text(json.dumps({
                    "project": "renormterm-client", "pid": child.pid,
                    "start": identity.start}))
                record_path.chmod(0)
                try:
                    report = renorm_activity.activity(app)
                finally:
                    record_path.chmod(0o600)
                if (report["status"] != "unknown"
                        or not any(str(record_path) in item and "unreadable" in item
                                   for item in report["evidence"])):
                    return False, f"permission error was treated as exited: {report}"
            record_path.unlink()
            report = renorm_activity.activity(app)
            if (report["status"] != "inactive" or report["unknown"]
                    or renorm_activity.blocks(report)):
                return False, f"missing client record blocked maintenance: {report}"
            record_path.mkdir()
            report = renorm_activity.activity(app)
            if (report["status"] != "unknown"
                    or not any(str(record_path) in item and "not a regular file" in item
                               for item in report["evidence"])):
                return False, f"abnormal client record type was not rejected: {report}"
            record_path.rmdir()
            outside = Path(folder) / "outside"
            outside.mkdir()
            record_path.symlink_to(outside)
            report = renorm_activity.activity(app)
            if (report["status"] != "unknown"
                    or not any(str(record_path) in item and "symlink" in item
                               for item in report["evidence"])):
                return False, f"symlink client record did not block: {report}"
            record_path.unlink()
            workspaces = cache / "workspaces"
            workspaces.symlink_to(outside)
            record_path.parent.rmdir()
            clients.rmdir()
            index.write_text("{broken")
            report = renorm_activity.activity(app)
            if (report["status"] != "unknown" or not report["unknown"]
                    or not any(str(index) in item for item in report["evidence"])):
                return False, f"corrupt owned project index did not name evidence: {report}"
            index.write_text(json.dumps({
                "version": 3, "workspaces": {}, "terminals": {}}))
            if renorm_platform.DARWIN:
                owner = sockets / "tmux-owner.json"
                identity = renorm_process.process(os.getpid())
                owner.write_text(json.dumps({
                    "boot": "not-a-boot-uuid", "pid": os.getpid(),
                    "start": identity.start}))
                report = renorm_activity.activity(app)
                if (report["status"] != "unknown"
                        or not any(str(owner) in item and "invalid" in item
                                   for item in report["evidence"])):
                    return False, f"invalid Darwin boot UUID was not Unknown: {report}"
                current_boot = renorm_process.boot_id()
                other_boot = "00000000-0000-4000-8000-000000000000"
                if current_boot.lower() == other_boot:
                    other_boot = "11111111-1111-4111-8111-111111111111"
                owner.write_text(json.dumps({
                    "boot": other_boot, "pid": os.getpid(), "start": identity.start}))
                report = renorm_activity.activity(app)
                if report["status"] != "inactive" or report["unknown"]:
                    return False, f"valid mismatched boot UUID was not stale/inactive: {report}"
                owner.write_text(json.dumps({
                    "boot": current_boot, "pid": os.getpid(),
                    "start": "reused"}))
                report = renorm_activity.activity(app)
                if (report["status"] != "unknown"
                        or not any(str(owner) in item and "invalid" in item
                                   for item in report["evidence"])):
                    return False, f"corrupt Darwin owner start identity was treated as exited: {report}"
                owner.write_text("{broken")
                report = renorm_activity.activity(app)
                if (report["status"] != "unknown"
                        or not any(str(owner) in item for item in report["evidence"])):
                    return False, f"corrupt Darwin owner record did not name evidence: {report}"
                owner.unlink()
            workspaces.unlink()
            report = renorm_activity.activity(app)
            if report["status"] != "inactive" or report["unknown"]:
                return False, f"preview/workspace cache paths were treated as activity: {report}"
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
    return True, ("stale records, valid PID/boot UUID mismatch, operation flag and preview resources were inactive; "
                  "missing record was ignored; corrupt start/boot UUID, permission-denied/abnormal-type owned client, "
                  "owner and index evidence blocked as Unknown")


def _activity_closed_ui_terminal_probe():
    import hashlib
    import json
    import os
    import socket
    import subprocess
    import sys

    short = "/private/tmp" if sys.platform == "darwin" else "/tmp"
    with TemporaryDirectory(prefix="rt-ca-", dir=short) as folder, \
            isolation.isolated_environment(prefix="rt-contract-activity-terminal-") as layout:
        runtime = Path(folder).resolve() / "run"
        runtime.mkdir(mode=0o700)
        import renorm_activity
        import renorm_linux
        import renorm_manage
        import renorm_platform
        import renorm_process

        state = layout.state / "renormterm"
        cache = layout.cache / "renormterm"
        home = layout.home
        app = SimpleNamespace(STATE=state, CACHE=cache, HOME=home, RUNTIME=runtime,
                              ROOT=ROOT, APP="renormterm", host=renorm_platform,
                              zellij_env=lambda make=True: {"ZELLIJ_SOCKET_DIR": str(sockets)})
        sockets = renorm_platform.socket_root(runtime, cache.parent, False, namespace=state)
        sockets.mkdir(mode=0o700, parents=True)
        project = home / "project"
        project.mkdir(parents=True)
        workspace = "renormterm-" + hashlib.sha256(os.fsencode(project)).hexdigest()[:12]
        identifier = "b" * 32
        store = state / "managed"
        store.mkdir(mode=0o700, parents=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3,
            "workspaces": {workspace: {"path": str(project), "closed": True}},
            "terminals": {identifier: {"workspace": workspace, "name": "term",
                                       "default_name": "term", "name_auto": True,
                                       "created": 1}}}))
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(60)"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        preview = cache / "preview" / str(child.pid)
        preview.mkdir(mode=0o700, parents=True)
        report = renorm_activity.activity(app)
        if report["status"] != "inactive" or report["unknown"]:
            return False, f"preview resource alone was not covered/inactive: {report}"
        owner = None
        tmux = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        tmux.bind(str(sockets / "tmux"))
        tmux.listen(8)
        try:
            if renorm_platform.DARWIN:
                identity = renorm_process.process(os.getpid())
                owner = sockets / "tmux-owner.json"
                owner.write_text(json.dumps({
                    "boot": renorm_process.boot_id(), "pid": os.getpid(),
                    "start": identity.start}))
            unrelated_dir = Path(folder) / "unrelated"
            unrelated_dir.mkdir()
            unrelated = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            unrelated.bind(str(unrelated_dir / "tmux"))
            unrelated.listen(8)
            try:
                with patch("renorm_activity._linux_scopes",
                           return_value=(set(), {identifier}, True, False)):
                    report = renorm_activity.activity(app)
                    if (report["status"] != "active" or report["sessions"]
                            or "term" not in report["terminals"]
                            or report["unknown"] or not renorm_activity.blocks(report)):
                        return False, f"live private terminal with closed UI not classified: {report}"
                    manager = renorm_manage.Manager(app)
                    manager.zellij_sessions = lambda: {}
                    manager.panes = lambda name: []
                    manager.tmux_available = lambda: True
                    manager.live = lambda: {
                        identifier: (False, False, 1, "/dev/null", False)}
                    rows = {row["id"]: row for row in manager.workspaces(all=True)}
                    if ((rows[workspace]["status"], rows[workspace]["active"],
                         rows[workspace]["tasks"])
                            != ("Closed", True, "1 persistent terminal")):
                        return False, f"renorm ls did not use tmux query for terminal count: {rows[workspace]}"
                    manager.zellij_sessions = lambda: (_ for _ in ()).throw(
                        RuntimeError("zellij unavailable"))
                    manager.tmux_available = lambda: False
                    rows = {row["id"]: row for row in manager.workspaces(all=True)}
                    if ((rows[workspace]["status"], rows[workspace]["active"],
                         rows[workspace]["tasks"])
                            != ("Closed", True, "persistent terminals unavailable")):
                        return False, f"renorm ls fallback lost live terminal activity: {rows[workspace]}"
                tmux.close()
                (sockets / "tmux").unlink()
                if owner is not None:
                    owner.unlink()
                with patch("renorm_activity._linux_scopes",
                           return_value=(set(), set(), False, False)):
                    report = renorm_activity.activity(app)
                    if (report["status"] != "inactive" or report["terminals"]
                            or report["unknown"] or renorm_activity.blocks(report)):
                        return False, f"exited owned terminal or unrelated tmux blocked: {report}"
                    rows = {row["id"]: row for row in manager.workspaces(all=True)}
                if ((rows[workspace]["status"], rows[workspace]["active"],
                     rows[workspace]["tasks"])
                        != ("Closed", False, "persistent terminals unavailable")):
                    return False, f"renorm ls did not clear exited terminal activity: {rows[workspace]}"
            finally:
                unrelated.close()
        finally:
            tmux.close()
            if (sockets / "tmux").exists():
                (sockets / "tmux").unlink()
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
        tag = hashlib.sha256(os.fsencode(state)).hexdigest()[:10]
        proc = Path(folder) / "proc"
        entries = {
            "10": f"0::/user.slice/renorm-{tag}-workspace-{workspace}.scope/child.scope",
            "11": f"0::/user.slice/renorm-{tag}-terminal-{identifier}.scope",
            "12": f"0::/user.slice/renorm-{tag}-backend.scope",
            "13": "0::/user.slice/unrelated.scope",
        }
        for pid, cgroup in entries.items():
            (proc / pid).mkdir(parents=True)
            (proc / pid / "cgroup").write_text(cgroup + "\n")
        scoped_app = SimpleNamespace(STATE=state, CACHE=cache, HOME=home, RUNTIME=runtime,
                                     ROOT=ROOT, APP="renormterm",
                                     host=SimpleNamespace(DARWIN=False, MANAGED=True))
        with patch("renorm_linux.Path", lambda value: proc if value == "/proc" else Path(value)):
            report = renorm_activity.activity(scoped_app)
        if (report["status"] != "active" or report["sessions"] != [workspace]
                or "term" not in report["terminals"] or report["unknown"]):
            return False, f"background scope classification failed: {report}"
    return True, ("closed-UI live terminal blocks maintenance through direct evidence; "
                  "normal tool queries report its terminal count and fallback keeps it visible; "
                  "preview resources are covered, exited/unrelated tmux stays inactive, "
                  "and background scopes classify independently")


def _activity_readonly_manager_probe():
    import json
    import os
    import socket
    import subprocess
    import sys
    import time

    short = "/private/tmp" if sys.platform == "darwin" else "/tmp"
    with TemporaryDirectory(prefix="rt-ca-", dir=short) as folder, \
            isolation.isolated_environment(prefix="rt-contract-activity-readonly-") as layout:
        runtime = Path(folder).resolve() / "run"
        runtime.mkdir(mode=0o700)
        import renorm_activity
        import renorm_platform
        import renorm_process

        state = layout.state / "renormterm"
        cache = layout.cache / "renormterm"
        home = layout.home
        sockets = renorm_platform.socket_root(runtime, cache.parent, False, namespace=state)
        sockets.mkdir(mode=0o700, parents=True)
        project = home / "project"
        project.mkdir(parents=True)
        workspace = "renormterm-" + __import__("hashlib").sha256(
            os.fsencode(project)).hexdigest()[:12]
        store = state / "managed"
        store.mkdir(mode=0o700, parents=True)
        (store / "index.json").write_text(json.dumps({
            "version": 3, "workspaces": {workspace: {"path": str(project)}},
            "terminals": {}}))
        contract = sockets / "contract_version_1"
        contract.mkdir(mode=0o700)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(contract / workspace))
        listener.listen(8)
        server = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(60)",
             "--server", str(contract / workspace)],
            env=dict(os.environ, ZELLIJ_SESSION_NAME=workspace),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        identity = renorm_process.process(os.getpid())
        (store / "manager.json").write_text(json.dumps({
            "version": 1, "pid": os.getpid(), "started": time.time(),
            "session": "workspace", "pane": "terminal_1", "revision": "probe"}))
        app = SimpleNamespace(STATE=state, CACHE=cache, HOME=home, RUNTIME=runtime,
                              ROOT=ROOT, APP="renormterm", host=renorm_platform)
        env = dict(layout.env, XDG_RUNTIME_DIR=str(runtime),
                   RENORM_ORIGINAL_XDG_RUNTIME_DIR=str(runtime),
                   RENORM_PYTHON=sys.executable,
                   UV_PYTHON_INSTALL_DIR=str(layout.root / "no-uv-python"))
        try:
            report = renorm_activity.activity(app)
            if (report["status"] != "active" or report["sessions"] != [workspace]
                    or report["unknown"] or not renorm_activity.blocks(report)):
                return False, f"live workspace evidence not classified: {report}"
            if identity.start == "":
                return False, "manager process identity unavailable"
            stable = (layout.config, layout.data, home / "project",
                      state / "managed")
            before = {str(path): isolation.tree_snapshot(path)
                      for path in stable if path.exists()}
            status_query = subprocess.run(
                [sys.executable, "-B", str(ROOT / "bin/renorm"), "manage", "python", "--json"],
                env=env, cwd=str(home), capture_output=True, text=True, timeout=60)
            list_query = subprocess.run(
                [sys.executable, "-B", str(ROOT / "bin/renorm"), "ls", "--format", "tsv"],
                env=env, cwd=str(home), capture_output=True, text=True, timeout=60)
            after = {str(path): isolation.tree_snapshot(path)
                     for path in stable if path.exists()}
        finally:
            listener.close()
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
        if status_query.returncode != 0:
            return False, f"read-only query failed while work was active: {status_query.stderr[:240]}"
        if list_query.returncode != 0:
            return False, f"renorm ls failed while work was active: {list_query.stderr[:240]}"
        if not any(line.split("\t")[:2] == [str(project), "Detached"]
                   for line in list_query.stdout.splitlines()[1:]):
            return False, f"renorm ls did not show active workspace: {list_query.stdout!r}"
        try:
            status = json.loads(status_query.stdout)
        except ValueError:
            return False, "read-only query did not return JSON"
        if not status.get("effective", {}).get("compatible"):
            return False, f"read-only query reported no usable interpreter: {status.get('error')}"
        if before != after:
            changed = sorted(set(before) ^ set(after))
            for root in set(before) & set(after):
                if before[root] != after[root]:
                    changed.append(root)
            return False, f"read-only query or activity mutated config, project or managed records: {changed}"
    return True, ("live activity allows read-only query and renorm ls; Manager record is not activity; "
                  "config, installation data, project files and managed records are unchanged")

def _private_record_probe(case):
    import json
    import renorm_deps
    import renorm_private as private

    with TemporaryDirectory(prefix="rt-contract-private-") as folder:
        base = Path(folder)
        app = fake_app(base / "app")
        app.RUNTIME_DATA = app.DATA / "runtime"
        app.RUNTIME_DATA.mkdir(parents=True, exist_ok=True)

        def tool(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nprintf '%s\\n' 'typst 0.15.1'\n")
            path.chmod(0o755)
            return path

        def release(recorded=True):
            root = private.expected_location(app, "typst", private.BACKEND_RELEASE)
            tool(root / "typst")
            if recorded:
                records = private.load(app)
                value = private.capture(app, "typst", private.BACKEND_RELEASE, root,
                                        version="typst 0.15.1")
                private.save(app, private.set_record(records, "typst", value))
            return root

        if case == "no-record":
            state = private.health(app, "typst")
            assert state["status"] == private.NOT_INSTALLED, state
            assert not private.has_record(app, "typst")
            return True, "no record and no files: not-installed"
        if case == "residual":
            root = release(recorded=False)
            state = private.health(app, "typst")
            assert state["status"] == private.RESIDUAL, state
            assert not state["installed"] and str(root) in state["detail"]
            return True, "dedicated directory without record: residual, not installed"
        if case == "healthy":
            release()
            state = private.health(app, "typst")
            assert state["status"] == private.HEALTHY, state
            assert private.has_record(app, "typst")
            return True, "record plus matching content and pin: healthy"
        if case == "broken":
            root = release()
            (root / "typst").write_text("#!/bin/sh\nprintf '%s\\n' 'changed'\n")
            assert private.health(app, "typst")["reason"] == "corrupt"
            (root / "typst").unlink()
            state = private.health(app, "typst")
            assert state["status"] == private.BROKEN and state["reason"] == "incomplete", state
            assert private.has_record(app, "typst")
            return True, "corrupt or incomplete recorded content is broken; record preserved"
        if case == "pending":
            root = release()
            root.chmod(0)
            try:
                if os.geteuid() == 0:
                    return True, "root bypasses permission check; pending verified on unprivileged host"
                state = private.health(app, "typst")
                assert state["status"] == private.PENDING, state
                before = private.record_path(app).read_bytes()
                assert private.health(app, "typst")["status"] == private.PENDING
                assert private.record_path(app).read_bytes() == before
                return True, "unreadable recorded installation stays pending without repair or record change"
            finally:
                root.chmod(0o755)
        if case == "provider":
            release()
            before = private.health(app, "typst")
            import renorm_config
            catalog = renorm_config.Catalog(ROOT)
            config = catalog.default_config()
            config["features"]["pdf_preview"] = False
            config["dependencies"]["providers"]["typst"] = "shared"
            (app.CONFIG / "config.json").parent.mkdir(parents=True, exist_ok=True)
            (app.CONFIG / "config.json").write_text(json.dumps(config))
            (app.RUNTIME_DATA / "dependencies.json").write_text(json.dumps({
                "schema": renorm_deps.DEPENDENCY_SCHEMA_VERSION,
                "selected": {"typst": "/outside/shared/typst"}}))
            after = private.health(app, "typst")
            assert after == before and after["status"] == private.HEALTHY, after
            return True, "health unchanged by Shared preference, disabled Feature or execution binding"
        if case == "format":
            assert renorm_deps.DEPENDENCY_SCHEMA_VERSION > 3
            path = private.record_path(app)
            path.write_text(json.dumps({"schema": 3, "installations": {}}))
            before = path.read_bytes()
            try:
                private.load(app)
            except private.FormatError:
                pass
            else:
                raise AssertionError("old Private record schema accepted")
            try:
                private.save(app, private.empty())
            except private.FormatError:
                pass
            else:
                raise AssertionError("old Private record schema overwritten")
            assert path.read_bytes() == before
            runtime = app.RUNTIME_DATA / "dependencies.json"
            runtime.write_text(json.dumps({"schema": 3, "selected": {}, "verified": {}, "releases": {}}))
            runtime_before = runtime.read_bytes()
            try:
                renorm_deps.reject_legacy_runtime_selection(app)
            except RuntimeError:
                pass
            else:
                raise AssertionError("removed runtime selection metadata accepted")
            assert runtime.read_bytes() == runtime_before
            return True, "DEPENDENCY_SCHEMA_VERSION raised; old record and removed runtime selection formats rejected read-only"
        raise AssertionError(f"unknown private record probe case: {case}")


def _first_install_app(base):
    import renorm_install

    class Manager:
        @staticmethod
        def read_json(path):
            try:
                return json.loads(path.read_text())
            except FileNotFoundError:
                return None

        @staticmethod
        def write_file(path, value):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)

    app = SimpleNamespace(
        ROOT=ROOT, HOME=base / "home", CONFIG=base / "config/renormterm",
        DATA=base / "data/renormterm", STATE=base / "state/renormterm",
        RUNTIME_DATA=base / "data/renormterm/runtime",
        CACHE=base / "cache/renormterm", RUNTIME=base / "run",
        ENTRY=base / "home/.local/bin/renorm",
        MANIFEST=base / "state/renormterm/deployment.json",
        Manager=Manager, host=SimpleNamespace(DARWIN=False, LINUX=True),
    )
    for directory in (app.CONFIG, app.STATE, app.CACHE, app.RUNTIME):
        directory.mkdir(parents=True, exist_ok=True)
    app.install_lazy = lambda runtime: None
    app.editor_check = lambda *args, **kwargs: None
    app.relocate_links = lambda stage: None
    app.shell_hook_plan = lambda _app, current=None: ([], [])
    app.paths = lambda: {}
    app.manifest = lambda: {}
    app.owned_link = lambda path, known: (
        path.is_symlink() and str(path.readlink()) == known.get(str(path)))
    app.replace_deployment_link = lambda path, target: (
        path.unlink() if target is None else path.symlink_to(target))
    return app


def _first_install_options(**overrides):
    values = dict(preset=None, feature=[], language=[], component=[], dep=[],
                  mode=None, dependency_mode=None, update=False, local=False,
                  dry_run=False, archives=None, pilot=False, yes=True,
                  prune_unused_private=False)
    values.update(overrides)
    return SimpleNamespace(**values)


def _first_install_resolver(shared_missing, base):
    def decision(deps, name, config=None, *, policy=None, probe=True,
                 recheck=False, exclude=None):
        provider = policy or deps.configured_policy(config, name)
        if provider == "shared" and name not in shared_missing:
            target = base / "shared" / name
            return {"name": name, "provider": "shared", "target": target,
                    "result": {"ok": True, "version": "shared 1.0"},
                    "status": "compatible", "error": "", "installable": False,
                    "candidates": [{"source": "shared", "path": target, "ok": True}],
                    "alternative": None}
        return {"name": name, "provider": provider, "target": None, "result": None,
                "status": "uninstalled" if provider == "private" else "incompatible",
                "error": f"no compatible {provider} installation",
                "installable": provider == "private", "candidates": [],
                "alternative": None}
    return decision


def _extra_install_plan(app, base):
    import copy
    import renorm_config
    import renorm_install
    import renorm_private

    catalog = copy.copy(renorm_config.Catalog(ROOT))
    catalog.mason = dict(catalog.mason)
    catalog.mason["pyright"] = dict(catalog.mason["pyright"], runtime=["node", "typst"])
    catalog.mason["node"] = {"label": "Node", "executable": "node", "runtime": ["helper"]}
    catalog.mason["helper"] = {"label": "Helper", "executable": "helper"}
    catalog.private_supported("nvim")
    catalog._release_names |= {"pyright", "node", "typst", "helper", "make"}
    config = catalog.default_config()
    for name in catalog.tool_names():
        config["dependencies"]["providers"][name] = (
            "private" if name in {"pyright", "node", "typst", "helper", "make"} else "shared")
    root = renorm_private.expected_location(app, "typst", renorm_private.BACKEND_RELEASE)
    healthy_tool = _tool(root / "typst", compatible=True)
    records = renorm_private.load(app)
    record = renorm_private.capture(
        app, "typst", renorm_private.BACKEND_RELEASE, root, version="typst 0.15.1")
    renorm_private.save(app, renorm_private.set_record(records, "typst", record))
    releases = {name: {"url": f"https://example.invalid/{name}-1.0.tar.gz",
                       "sha256": "b" * 64}
                for name in ("pyright", "node", "helper", "make")}
    shared = _tool(base / "shared" / "rg", compatible=True)

    class PlanDeps:
        def __init__(self):
            self.catalog, self.mason, self.releases = catalog, catalog.mason, releases

        @contextmanager
        def observation(self):
            yield

        @staticmethod
        def configured_policy(config, name):
            return config["dependencies"]["providers"][name]

        @staticmethod
        def release_entry(name):
            return name

        def resolve(self, name, config=None, probe=True):
            provider = self.configured_policy(config, name)
            if provider == "shared" and name == "rg":
                return {"status": "compatible", "target": shared,
                        "result": {"ok": True, "version": "ripgrep 16.0.0"},
                        "error": "", "installable": False, "candidates": [],
                        "alternative": None}
            if provider == "private" and name == "typst":
                return {"status": "compatible", "target": healthy_tool,
                        "result": {"ok": True, "version": "typst 0.15.1"},
                        "error": "", "installable": False, "candidates": [],
                        "alternative": None}
            return {"status": "uninstalled", "target": None, "result": None,
                    "error": "not installed", "installable": True,
                    "candidates": [], "alternative": None}

    plan = renorm_install.build_plan(
        app, config, goals={"pyright"},
        required={"pyright", "node", "typst", "helper", "make", "rg"},
        operation="install", deps=PlanDeps(), catalog=catalog)
    return plan, renorm_install.format_plan(plan), {item["name"]: item for item in plan["items"]}


def _extra_install_probe(case):
    with TemporaryDirectory(prefix="rt-contract-extra-") as folder:
        base = Path(folder)
        app = _first_install_app(base / "app")
        plan, text, items = _extra_install_plan(app, base)
    assert not plan["blockers"], plan["blockers"]
    additional = {item["name"]: item for item in plan["additional"]}
    section = text.split("Additional Installations:", 1)[1].split("Blocked:", 1)[0]
    if case == "direct-target":
        assert not items["pyright"]["additional"] and "pyright" not in additional
        assert "  pyright@" in text.split("Additional Installations:", 1)[0]
        assert "  pyright@" not in section and "pyright@" not in section
        return True, "explicitly selected target pyright is in the selected plan, not Additional Installations"
    if case == "prereqs":
        assert items["node"]["additional"] and items["helper"]["additional"]
        assert items["node"]["type"] == "direct-runtime-prerequisite"
        assert items["helper"]["type"] == "indirect-runtime-prerequisite"
        assert items["node"]["chain"] == ["pyright", "node"]
        assert items["helper"]["chain"] == ["pyright", "node", "helper"]
        for name in ("node", "helper"):
            assert name in section and f"reason: " in section and "chain: " in section
        assert "chain: pyright -> node -> helper" in text
        return True, "direct node and indirect helper prerequisites listed with name, source, type, reason and chain"
    if case == "preparation":
        item = items["make"]
        assert item["additional"] and item["type"] == "preparation-only"
        assert item["type_label"] == "preparation-only tool"
        assert "Preparation-only" in item["reason"] and item["chain"] == ["pyright", "make"]
        assert "  make@" in section and "preparation-only tool" in section
        return True, "preparation-only make is listed as an additional installation with source, reason and chain"
    if case == "reuse":
        assert items["typst"]["action"] == "reuse" and not items["typst"]["additional"]
        assert items["rg"]["action"] == "verify-shared" and not items["rg"]["additional"]
        assert "typst" not in additional and "rg" not in additional
        assert "  typst@" not in section and "  rg@" not in section
        return True, "healthy Private typst and compatible Shared rg are reused, shown in plan outside Additional Installations"
    raise AssertionError(case)


def _first_install_runtime_fixture(app, base, release_calls=None):
    import renorm_deps

    def unpack(deps, name, target, archive_path=None):
        if release_calls is not None:
            release_calls.append(name)
        target.mkdir(parents=True, exist_ok=True)
        entry = target / deps.release_entry(name)
        entry.write_text(f"#!/bin/sh\nprintf '%s\\n' '{name} 1.0'\n")
        entry.chmod(0o755)
        (target / "LICENSE").write_text("fixture license")
        return entry

    def check(deps, name, path, env=None):
        return f"{name} 1.0", ""

    return (patch.object(renorm_deps.Dependencies, "unpack", new=unpack),
            patch.object(renorm_deps.Dependencies, "check", new=check))


def _first_install_probe(case):
    import io
    from contextlib import ExitStack, redirect_stdout
    import renorm_config
    import renorm_deps
    import renorm_install
    import renorm_maintenance
    import renorm_private

    inactive = {"status": "inactive", "sessions": [], "terminals": [],
                "workspaces": [], "unknown": False}
    if case == "presets":
        with TemporaryDirectory(prefix="rt-contract-install-") as folder:
            base = Path(folder)
            app = _first_install_app(base / "app")
            scopes = {}
            for preset in ("minimal", "recommended", "full"):
                with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                                  side_effect=_first_install_resolver({"typst"}, base)):
                    plan = renorm_install.plan_first_install(
                        app, _first_install_options(preset=preset, dep=[("zellij", "private")]))
                assert not plan["blockers"], plan["blockers"]
                scopes[preset] = set(plan["scope"])
                assert set(plan["core"]) <= set(plan["scope"])
                assert all(plan["config"]["features"].values())
                assert all(value for roles in plan["config"]["languages"].values()
                           for value in roles.values())
                assert set(plan["config"]["dependencies"]["providers"]) == set(
                    renorm_config.Catalog(ROOT).tool_names())
                assert "preset" not in plan["config"]
                providers = plan["config"]["dependencies"]["providers"]
                assert providers["zellij"] == "private" and providers["typst"] == "private"
                names = {item["name"] for item in plan["items"]}
                assert ("typst" in names) if preset == "full" else ("typst" not in names)
                assert all(not item["additional"] for item in plan["installations"])
                assert not renorm_config.config_path(app).exists()
                assert not renorm_private.record_path(app).exists()
                assert not app.RUNTIME_DATA.exists()
            assert scopes["minimal"] < scopes["recommended"] < scopes["full"]
            return True, ("Minimal/Recommended/Full ranges nest, include all applicable Core, keep "
                          "Features On, initialize all explicit Providers and install nothing while planning")
    if case == "shared":
        with TemporaryDirectory(prefix="rt-contract-install-") as folder:
            base = Path(folder)
            app = _first_install_app(base / "app")
            with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                              side_effect=_first_install_resolver({"zellij", "git"}, base)):
                plan = renorm_install.plan_first_install(
                    app, _first_install_options(preset="minimal"))
                providers = plan["config"]["dependencies"]["providers"]
                assert providers["zellij"] == "private" and providers["git"] == "shared"
                assert any(item["name"] == "zellij" and item["action"] == "install"
                           for item in plan["items"])
                assert any("git:" in blocker for blocker in plan["blockers"])
                with patch.object(renorm_install, "_begin",
                                  side_effect=AssertionError("started transaction")):
                    try:
                        with redirect_stdout(io.StringIO()):
                            renorm_install.install_first(app, _first_install_options(preset="minimal"))
                    except renorm_install.InstallError as error:
                        assert "blocked" in str(error)
                    else:
                        raise AssertionError("blocked first installation was accepted")
                assert not renorm_config.config_path(app).exists()
                assert not renorm_private.record_path(app).exists()
                assert not app.RUNTIME_DATA.exists()
                assert not renorm_install.journal_path(app).exists()
            return True, ("missing Shared Core rejects the whole order while Auto Private selection "
                          "provisions only Private; no configuration, runtime or record was written")
    if case in ("transaction", "evidence"):
        with TemporaryDirectory(prefix="rt-contract-install-") as folder:
            base = Path(folder)
            app = _first_install_app(base / "app")
            calls = []
            unpack_patch, check_patch = _first_install_runtime_fixture(app, base, calls)
            options = _first_install_options(
                preset="minimal", yes=True, dep=[("zellij", "private")])
            with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                              side_effect=_first_install_resolver(set(), base)), \
                    unpack_patch, check_patch, \
                    patch.object(renorm_install, "host", SimpleNamespace(DARWIN=False, LINUX=True)), \
                    patch.object(renorm_maintenance, "activity", return_value=inactive), \
                    redirect_stdout(io.StringIO()):
                if case == "transaction":
                    assert renorm_install.install_first(app, options) == 0
                    assert renorm_config.load(app, renorm_config.Catalog(ROOT))["version"] == 3
                    state = renorm_private.health(app, "zellij")
                    assert state["status"] == renorm_private.HEALTHY, state
                    assert renorm_private.record(app, "zellij")["version"] == "zellij 1.0"
                    assert calls == ["zellij"]
                    assert not renorm_install.transaction_pending(app)
                    assert not list(Path(app.DATA).glob(".renorm-install-*"))
                    assert not (app.RUNTIME_DATA / "dependencies.json").exists()
                    assert not (app.RUNTIME_DATA / "commands").exists()
                    assert not (app.STATE / "execution-plan.json").exists()
                    # A failure after runtime/config writes restores the original empty state.
                    failing = _first_install_app(base / "failing")
                    records_path = renorm_private.record_path(failing)
                    original = renorm_install._atomic_write

                    def fail(path, data, mode, *, temporary=None):
                        if Path(path) == records_path:
                            raise renorm_install.InstallError("injected record-write failure")
                        return original(path, data, mode, temporary=temporary)

                    with patch.object(renorm_install, "_atomic_write", side_effect=fail):
                        try:
                            renorm_install.install_first(failing, options)
                        except renorm_install.InstallError:
                            pass
                        else:
                            raise AssertionError("injected failure did not reject installation")
                    assert not renorm_config.config_path(failing).exists()
                    assert not records_path.exists()
                    assert not failing.RUNTIME_DATA.exists()
                    assert not renorm_install.transaction_pending(failing)
                    assert not list(Path(failing.DATA).glob(".renorm-install-*"))
                    return True, ("verified Private content committed with full configuration; "
                                  "injected record-write failure restored runtime, configuration and records")
                # Durable crash evidence: leave an installing journal after partial writes.
                journal = renorm_install._begin(app)
                plan = renorm_install.plan_first_install(app, options)
                prepared = renorm_install._prepare_transaction(app, plan, options, journal)
                payloads = prepared.pop("payloads")
                journal.update(prepared)
                journal["state"] = "installing"
                renorm_install._write_journal(app, journal)
                runtime = journal["runtime"]
                Path(runtime["staged"]).rename(Path(runtime["target"]))
                entry = next(item for item in journal["files"]
                             if Path(item["path"]) == renorm_config.config_path(app))
                renorm_install._atomic_write(
                    Path(entry["path"]), payloads[entry["path"]], entry["after"]["mode"])
                with renorm_maintenance.exclusive(app):
                    renorm_install.recover(app)
                assert not renorm_config.config_path(app).exists()
                assert not renorm_private.record_path(app).exists()
                assert not app.RUNTIME_DATA.exists()
                assert not renorm_install.transaction_pending(app)
                assert not Path(journal["root"]).exists()
                return True, ("interrupted installing journal recovered under the maintenance lock, "
                              "restored empty state and removed owned staging evidence")
    raise AssertionError(case)


def _package_contract_probe(case):
    import io
    import shutil
    from contextlib import redirect_stdout
    import renorm_config
    import renorm_deps
    import renorm_install
    import renorm_maintenance
    import renorm_manager
    import renorm_platform
    import renorm_private

    inactive = {"status": "inactive", "sessions": [], "terminals": [],
                "workspaces": [], "unknown": False}
    active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
              "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
              "unknown": False}
    with TemporaryDirectory(prefix="rt-contract-package-") as folder:
        base = Path(folder)
        app = _first_install_app(base / "app")
        app.RUNTIME_DATA.mkdir(parents=True, exist_ok=True)
        app.host.copy_runtime = renorm_platform.copy_runtime
        app.relocate_links = lambda stage: None
        app.editor_env = lambda runtime: dict(os.environ, RENORM_DATA=str(runtime))
        app.editor_check = lambda *args, **kwargs: None
        (app.RUNTIME_DATA / "unrelated.txt").write_text("keep runtime")
        catalog = renorm_config.Catalog(ROOT)
        config = catalog.default_config()
        renorm_config.save(app, config)
        state = {"running": inactive}

        def unpack(deps, name, target, archive_path=None):
            target.mkdir()
            entry = target / deps.release_entry(name)
            entry.write_text(f"#!/bin/sh\\nprintf '%s\\\\n' '{name} 1.0'\\n")
            entry.chmod(0o755)
            (target / "LICENSE").write_text("fixture")
            return entry

        def check(deps, name, path, env=None):
            return f"{name} 1.0", ""

        def seed(name):
            root = renorm_private.expected_location(
                app, name, renorm_private.BACKEND_RELEASE)
            root.mkdir(parents=True)
            entry = root / name
            entry.write_text(f"#!/bin/sh\\nprintf '%s\\\\n' '{name} 1.0'\\n")
            entry.chmod(0o755)
            (root / "LICENSE").write_text("fixture")
            record = renorm_private.capture(
                app, name, renorm_private.BACKEND_RELEASE, root,
                version=f"{name} 1.0")
            renorm_private.save(
                app, renorm_private.set_record(renorm_private.load(app), name, record))
            return root

        with patch.object(renorm_deps.Dependencies, "unpack", new=unpack), \
                patch.object(renorm_deps.Dependencies, "check", new=check), \
                patch.object(renorm_maintenance, "activity",
                             side_effect=lambda _app: state["running"]), \
                patch.object(renorm_install, "host",
                             SimpleNamespace(DARWIN=False, LINUX=True)):
            if case == "install":
                cfg_before = renorm_config.snapshot(app)
                root = renorm_private.expected_location(
                    app, "typst", renorm_private.BACKEND_RELEASE)
                root.mkdir(parents=True)
                (root / "residual").write_text("unrecorded")
                plan = renorm_maintenance.plan_package_install(app, ["typst"])
                assert not plan["blockers"] and plan["errors"] == []
                item = next(item for item in plan["items"] if item["name"] == "typst")
                assert item["action"] == "install" and item["provider"] == "private"
                assert not item["additional"] and not plan["additional"]
                with redirect_stdout(io.StringIO()):
                    renorm_maintenance.apply_package_plan(app, plan)
                assert renorm_private.health(app, "typst")["status"] == renorm_private.HEALTHY
                assert not (root / "residual").exists()
                assert renorm_config.snapshot(app) == cfg_before
                assert (app.RUNTIME_DATA / "unrelated.txt").read_text() == "keep runtime"
                healthy = renorm_maintenance.plan_package_install(app, ["typst"])
                assert any("already installed" in blocker for blocker in healthy["blockers"])
                before = renorm_private.record_path(app).read_bytes()
                (root / "extra").write_text("mismatch")
                broken = renorm_maintenance.plan_package_install(app, ["typst"])
                assert any("use Repair" in blocker for blocker in broken["blockers"])
                for rejected in (healthy, broken):
                    try:
                        renorm_maintenance.apply_package_plan(app, rejected)
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError("Install overwrote a recorded target")
                assert renorm_private.record_path(app).read_bytes() == before
                assert renorm_config.snapshot(app) == cfg_before
                return True, ("Install accepted only the residual/no-record target, replaced its complete "
                              "dedicated directory, wrote a healthy record and left config/unrelated data unchanged")
            if case == "repair":
                no_record = renorm_maintenance.plan_package_repair(app, ["typst"])
                assert any("no recorded Private installation" in blocker
                           for blocker in no_record["blockers"])
                root = seed("typst")
                healthy = renorm_maintenance.plan_package_repair(app, ["typst"])
                assert any("healthy; no Repair" in blocker for blocker in healthy["blockers"])
                (root / "typst").write_text("#!/bin/sh\\nexit 1\\n")
                (root / "extra").write_text("old broken content")
                cfg_before = renorm_config.snapshot(app)
                before = renorm_private.record_path(app).read_bytes()
                broken = renorm_maintenance.plan_package_repair(app, ["typst"])
                assert not broken["blockers"] and broken["errors"] == []
                with patch.object(renorm_deps.Dependencies, "check",
                                  new=lambda deps, name, path, env=None: (name, "invalid content")):
                    try:
                        renorm_maintenance.apply_package_plan(app, broken)
                    except renorm_install.InstallError:
                        pass
                    else:
                        raise AssertionError("Repair failure was not reported")
                assert renorm_private.record_path(app).read_bytes() == before
                assert (root / "extra").read_text() == "old broken content"
                assert renorm_config.snapshot(app) == cfg_before
                with redirect_stdout(io.StringIO()):
                    renorm_maintenance.apply_package_plan(app, broken)
                assert renorm_private.health(app, "typst")["status"] == renorm_private.HEALTHY
                assert not (root / "extra").exists()
                assert renorm_config.snapshot(app) == cfg_before
                return True, ("Repair rejected no-record and healthy targets; broken content was overwritten "
                              "only on success and preserved with config on preparation failure")
            if case in ("uninstall", "unsafe", "no-config"):
                typst = seed("typst")
                zellij = seed("zellij")
                (typst / "extra").write_text("extra inside dedicated directory")
                (typst / "typst").write_text("changed content")
                zellij_record = renorm_private.record(app, "zellij")
                cfg_before = renorm_config.snapshot(app)
                if case == "unsafe":
                    shutil.rmtree(typst)
                    outside = base / "outside-user"
                    outside.mkdir()
                    (outside / "user.txt").write_text("user file")
                    typst.symlink_to(outside, target_is_directory=True)
                    plan = renorm_maintenance.plan_package_uninstall(app, "typst")
                    assert any("unsafe dedicated installation path" in blocker
                               for blocker in plan["blockers"])
                    try:
                        renorm_maintenance.apply_package_plan(app, plan)
                    except (RuntimeError, renorm_install.InstallError):
                        pass
                    else:
                        raise AssertionError("unsafe symlink accepted")
                    assert (outside / "user.txt").read_text() == "user file"
                    assert typst.is_symlink()
                    typst.unlink()
                    typst.mkdir()
                    write = typst / "typst"
                    write.write_text("#!/bin/sh\\nprintf 'typst 1.0\\n'\\n")
                    write.chmod(0o755)
                    plan = renorm_maintenance.plan_package_uninstall(app, "typst")
                    with redirect_stdout(io.StringIO()):
                        renorm_maintenance.apply_package_plan(app, plan)
                    assert not typst.exists() and not renorm_private.has_record(app, "typst")
                    assert (outside / "user.txt").is_file()
                    assert zellij.is_dir() and renorm_private.record(app, "zellij") == zellij_record
                    assert renorm_config.snapshot(app) == cfg_before
                    return True, ("unsafe dedicated symlink refused without touching external user data; "
                                  "safe Uninstall removed only target directory/record")
                plan = renorm_maintenance.plan_package_uninstall(app, "typst")
                assert plan["action"] == "remove-installation" and not plan["blockers"]
                text = renorm_install.format_plan(plan)
                assert "Warnings:" not in text or "Core dependency" not in text
                with redirect_stdout(io.StringIO()):
                    renorm_maintenance.apply_package_plan(app, plan)
                assert not typst.exists() and not renorm_private.has_record(app, "typst")
                assert zellij.is_dir() and renorm_private.record(app, "zellij") == zellij_record
                assert renorm_private.health(app, "zellij")["status"] == renorm_private.HEALTHY
                assert renorm_config.snapshot(app) == cfg_before
                assert (app.RUNTIME_DATA / "unrelated.txt").read_text() == "keep runtime"
                residual = renorm_private.expected_location(
                    app, "typst", renorm_private.BACKEND_RELEASE)
                residual.mkdir(parents=True)
                (residual / "residue").write_text("residual")
                plan = renorm_maintenance.plan_package_uninstall(app, "typst")
                assert plan["action"] == "remove-residual"
                with redirect_stdout(io.StringIO()):
                    renorm_maintenance.apply_package_plan(app, plan)
                assert not residual.exists()
                return True, ("Uninstall removed only the specified complete dedicated directory, record and "
                              "entry without cascade; residual was removable; config and unrelated runtime unchanged")
            if case.startswith("activity-"):
                kind = case.split("-", 1)[1]
                root = seed("zellij")
                (root / "extra").write_text("broken")
                state["running"] = active
                if kind == "install":
                    plan = renorm_maintenance.plan_package_install(app, ["typst"])
                elif kind == "repair":
                    plan = renorm_maintenance.plan_package_repair(app, ["zellij"])
                else:
                    plan = renorm_maintenance.plan_package_uninstall(app, "zellij")
                assert any("Close running RenormTerm work" in blocker
                           for blocker in plan["blockers"]), plan
                try:
                    renorm_maintenance.apply_package_plan(app, plan)
                except (RuntimeError, renorm_install.InstallError, renorm_manager.PlanChanged):
                    pass
                else:
                    raise AssertionError("active runtime allowed package operation")
                assert root.is_dir()
                assert not (app.RUNTIME_DATA / "tools/typst").exists()
                assert not renorm_install.transaction_pending(app)
                return True, f"{kind} was rejected by direct active-runtime evidence before package files or records changed"
            if case in ("warning-still", "warning-breaks", "warning-already"):
                seed("zellij")
                cfg = json.loads(json.dumps(config))
                if case == "warning-still":
                    cfg["dependencies"]["providers"]["zellij"] = "shared"
                renorm_config.save(app, cfg)
                def resolve(deps, name, config=None, *, policy=None, probe=True,
                            recheck=False, exclude=None):
                    provider = policy or deps.configured_policy(config, name)
                    if name == "zellij":
                        if provider == "shared":
                            return {"name": name, "provider": provider,
                                    "target": base / "shared/zellij",
                                    "result": {"ok": True, "version": "zellij 0.46.1"},
                                    "status": "compatible", "error": "", "installable": False,
                                    "candidates": [], "alternative": None}
                        if case == "warning-already" or (
                                exclude is not None and
                                exclude(name, app.RUNTIME_DATA / "tools/zellij/zellij")):
                            return {"name": name, "provider": provider, "target": None,
                                    "result": None, "status": "uninstalled", "error": "missing",
                                    "installable": True, "candidates": [], "alternative": None}
                        return {"name": name, "provider": provider,
                                "target": app.RUNTIME_DATA / "tools/zellij/zellij",
                                "result": {"ok": True, "version": "zellij 0.46.1"},
                                "status": "compatible", "error": "", "installable": True,
                                "candidates": [], "alternative": None}
                    return {"name": name, "provider": provider, "target": base / "shared" / name,
                            "result": {"ok": True, "version": "ok"}, "status": "compatible",
                            "error": "", "installable": False, "candidates": [], "alternative": None}
                with patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                                  side_effect=resolve):
                    plan = renorm_maintenance.plan_package_uninstall(app, "zellij")
                text = renorm_install.format_plan(plan)
                if case == "warning-still":
                    assert not any(item["code"].startswith("core-")
                                   for item in plan["warnings"])
                    assert any("remains available" in note for note in plan["notes"])
                    assert "remains available" in text and "New workspaces may fail" not in text
                    return True, "selected Shared provider remains usable after removing duplicate Private Core; no startup-failure warning"
                if case == "warning-breaks":
                    warning = next(item for item in plan["warnings"]
                                   if item["code"] == "core-breaks-selected")
                    assert warning["severity"] == "error"
                    assert "will not automatically switch" in warning["message"]
                    assert "Warnings:" in text and "makes the configured private Provider unavailable" in text
                    return True, "removing active selected Private Core has explicit red warning, no automatic switch, confirmation still allowed"
                warning = next(item for item in plan["warnings"]
                               if item["code"] == "core-already-unavailable")
                assert warning["severity"] == "warning"
                assert "already unavailable before this removal" in warning["message"]
                assert "makes the configured" not in warning["message"]
                assert "already unavailable before this removal" in text
                return True, "pre-existing selected-Provider outage is reported factually instead of blaming the removal"
            if case == "review":
                first = renorm_maintenance.plan_package_install(app, ["typst"])
                second = renorm_maintenance.plan_package_install(app, ["typst"])
                with redirect_stdout(io.StringIO()):
                    renorm_maintenance.apply_package_plan(app, first)
                snapshot = (app.RUNTIME_DATA / "tools/typst/typst").read_bytes()
                try:
                    renorm_maintenance.apply_package_plan(app, second)
                except renorm_manager.PlanChanged:
                    pass
                else:
                    raise AssertionError("stale reviewed plan was applied")
                assert (app.RUNTIME_DATA / "tools/typst/typst").read_bytes() == snapshot
                return True, "stale reviewed plan rejected before commit under lock revalidation; only first conflicting change applied"
            raise AssertionError(case)


def _register_contracts():
    add(
        "BASE-DISPLAY-GOLDEN",
        "§10, §15 stage 1, §16.6",
        1,
        "Historical display baseline is preserved with documented step-2 defect corrections",
        "Pre-refactor display output in tests/refactor-display-baseline.json plus the confirmed corrections in tests/refactor-display-corrections.json",
        "Unchanged grapheme/width/clip/wrap/table baseline lines still match; corrected legacy widths are recorded instead of preserved as errors",
        evidence="Step 2 confirmed old max(charwidth) and forced keycap rules were defects: Devanagari conjunct and Thai SARA AM width 2, keycap without VS16 width 1; the historical baseline file remains untouched.",
        check=_display_probe,
    )
    add(
        "UNI-GRAPHEME-WIDTH",
        "§10, §16.6",
        2,
        "Self-contained Unicode grapheme boundaries and widths cover accepted scripts",
        "Chinese, combining marks, variation selectors, emoji modifiers, ZWJ sequences, keycaps, flags, Indic conjuncts, Thai, Hangul and controls",
        "Vendored wcwidth segmentation and cluster widths preserve common Unicode behavior and every corrected historical sample",
        check=_unicode_grapheme_probe,
    )
    add(
        "UNI-CLIP-WRAP-CONTAINMENT",
        "§10, §16.6",
        2,
        "Truncation, wrapping and tables never split a cluster or exceed target width",
        "Unicode values and widths including zero, one, narrow and oversized targets",
        "clip/tail_clip/wrap/table outputs contain only whole clusters and fit the requested width",
        check=_unicode_containment_probe,
    )
    add(
        "UNI-INPUT-CLUSTER-EDITING",
        "§10, §16.6",
        2,
        "Editable Unicode input deletes and positions by grapheme cluster",
        "Search and Manager package search contain combining, ZWJ, keycap and flag clusters",
        "Backspace removes the whole cluster; cursor/position stay on cluster boundaries",
        check=_unicode_editing_probe,
    )
    add(
        "UNI-SELF-CONTAINED-VENDOR",
        "§10, §16.6",
        2,
        "Unicode implementation and data ship with the application without system library loading",
        "Fresh isolated import with ctypes and network blocked; frozen versions and release manifest checked",
        "Vendored wcwidth files, Unicode data, licenses and notices are present; no utf8proc or uniseg loading or dependency remains",
        check=_unicode_vendor_probe,
    )
    for selected in ("shared", "private"):
        for shared_ok in (True, False):
            for private_ok in (True, False):
                label = f"{selected}-shared-{'ok' if shared_ok else 'bad'}-private-{'ok' if private_ok else 'missing'}"
                add(
                    f"PROV-8-{label.upper()}",
                    "§2.1, §2.4, §16.1",
                    1,
                    "Configured provider is the only eligible target",
                    f"Selected {selected}; Shared compatible={shared_ok}; Private healthy={private_ok}",
                    "Use the selected provider's compatible target; otherwise no target, never the other provider",
                    check=lambda s=selected, a=shared_ok, b=private_ok: _provider_probe(
                        s, a, b
                    ),
                )
    add(
        "PROV-SHARED-LEADING-INCOMPATIBLE",
        "§2.4, §16.1",
        1,
        "Incompatible leading Shared candidate is not bypassed",
        "PATH has an incompatible first rg and compatible second rg",
        "Shared resolution has no target and reports the first candidate problem",
        check=lambda: _shared_order_probe("leading-incompatible"),
    )
    add(
        "PROV-SHARED-PATH-FIRST",
        "§2.4, §16.1",
        1,
        "Compatible Shared candidates follow PATH order",
        "PATH has two compatible rg candidates",
        "The first Shared candidate is the target",
        check=lambda: _shared_order_probe("path-first"),
    )
    add(
        "BASE-FORMAT-MALFORMED-UNCHANGED",
        "§2.2, §12, §16.1",
        1,
        "Malformed JSON is rejected without rewriting it",
        "config.json contains truncated JSON",
        "Loading raises an error and the bytes are unchanged",
        check=lambda: _file_check(b'{"version": 2, "features": {', True),
    )
    add(
        "BASE-FORMAT-INVALID-POLICY-UNCHANGED",
        "§2.2, §16.1",
        1,
        "Invalid Provider value is rejected without rewriting the file",
        "Configuration contains dependency policy 'system'",
        "Loading raises an error and the bytes are unchanged",
        check=lambda: _file_check(
            {"version": 2, "dependencies": {"overrides": {"nvim": "system"}}}, True
        ),
    )
    add(
        "BASE-FORMAT-LEGACY-ROOT-UNCHANGED",
        "§12, §16.7",
        1,
        "Historical configuration is rejected read-only",
        "config.json declares version 1",
        "Loading raises an incompatible-format error and preserves the file bytes",
        check=lambda: _file_check({"version": 1, "features": {}}, True),
    )

    add(
        "CFG-V3-COMPLETE-ACCEPTED",
        "§2.2, §16.1",
        7,
        "Complete explicit v3 configuration is accepted",
        _v3_sample()["dependencies"]
        and f"Version 3 with explicit providers for all {len(_v3_sample()['dependencies']['providers'])} catalog tools",
        "Validation succeeds and preserves every explicit Provider",
        check=lambda: _config_probe("v3-complete"),
    )
    add(
        "CFG-MISSING-PROVIDER-REJECTED",
        "§2.2, §2.3, §16.1",
        7,
        "Missing Provider is an error on ordinary reads",
        "Configuration has no explicit Provider for a configurable dependency",
        "Reject; do not fill, derive, or use a static default",
        check=lambda: _config_probe("missing-provider"),
    )
    add(
        "CFG-UNKNOWN-FIELD-REJECTED",
        "§2.2, §16.1",
        7,
        "Unknown configuration fields are rejected",
        "Configuration contains an unknown top-level field",
        "Reject without modifying the file",
        check=lambda: _config_probe("unknown-field"),
    )
    add(
        "CFG-UNKNOWN-DEPENDENCY-REJECTED",
        "§2.2, §16.1",
        7,
        "Unknown dependency identity is rejected",
        "Configuration names a dependency absent from the Catalog",
        "Reject without filling or rewriting configuration",
        check=lambda: _config_probe("unknown-dependency"),
    )
    add(
        "CFG-PRESET-NOT-PERSISTED",
        "§2.2, §7.1, §16.3",
        7,
        "Preset is an invocation argument, not persisted intent",
        "Default or first-install configuration is created",
        "No preset field is stored; preset controls neither Feature nor Provider afterward",
        check=lambda: _config_probe("preset-persisted"),
    )
    add(
        "CFG-FEATURES-DEFAULT-ON",
        "§7.1, §16.3",
        7,
        "First-install Feature and component defaults are On",
        "Each of Minimal, Recommended and Full is considered",
        "All Features and language components default On independently of the preset",
        check=lambda: _config_probe("features-default"),
    )
    add(
        "CFG-INITIALIZER-FILLS-ALL-MISSING",
        "§2.2, §2.3, §7.1, §16.1",
        7,
        "First install initializes complete Provider mapping only for missing entries",
        "No prior configuration; explicit user choices where supplied",
        "Every applicable dependency has an explicit Provider; explicit values are preserved; no software is installed",
        evidence="Legacy default_config() stores only dependencies.overrides={} and resolves missing policies statically; first-install planning fills concrete non-default overrides (bin/renorm dependency_plan).",
        legacy="mismatch",
        check=lambda: _config_probe("complete-map-initialization"),
    )
    add(
        "CFG-FEATURE-EXPLICIT-FALSE",
        "§2.1, §2.2, §16.1",
        7,
        "Explicit Feature and component false values are preserved",
        "A normalized configuration turns features/components Off",
        "The saved intent stays Off; missing entries default On independently",
        evidence="tests/configuration.py::test_missing_settings_default_on_and_explicit_off_is_preserved and tests/manager.py::test_feature_activation_does_not_change_provisioning passed baseline.",
        legacy="conforms",
        check=lambda: _config_probe("explicit-false"),
    )
    add(
        "CFG-PYTHON-INDEPENDENT",
        "§2.2, §9, §16.6",
        7,
        "Feature normalization does not change Python selection",
        "Feature values change while python mode/path stay the same",
        "Normalization preserves the Python selection",
        check=lambda: _config_probe("python-independent"),
    )
    add(
        "FMT-CONFIG-OLD-READ-REJECT",
        "§12, §16.7",
        7,
        "New configuration reader rejects the old on-disk shape read-only",
        "Version 2 configuration is encountered by new code",
        "Raise an incompatibility error and leave the file unchanged; no conversion",
        evidence="Legacy code accepts version 2 because it is its current format; this is an expected cross-version difference, not a legacy product failure.",
        legacy="mismatch",
        check=lambda: _config_probe("reject-v2"),
    )

    add(
        "HEALTH-NO-RECORD-NO-FILES",
        "§2.3, §4.1, §16.2",
        6,
        "No Private record and no managed files mean Not installed",
        "No record; no managed files",
        "Not installed: Install allowed; Repair/Uninstall are unavailable; Clean treats no installation as present",
        evidence="Legacy has no single Private installation record with health; runtime/dependencies.json selected/verified/releases, runtime/mason-selected.txt and state ownership/files/mason records are separate.",
        legacy="mismatch",
        check=lambda: _private_record_probe("no-record"),
    )
    add(
        "HEALTH-RESIDUAL-WITHOUT-RECORD",
        "§2.3, §4.1, §16.2",
        6,
        "A dedicated Private installation directory without a record is directory-owned residue",
        "No record; the package's dedicated installation directory exists",
        "Residual, not installed; Install or Repair may overwrite the dedicated directory and Uninstall may delete it; never treated as installed from files alone",
        evidence="Legacy Dependencies.private_tools() lists any runtime/tools/<name> directory; ownership is inferred from location/records elsewhere.",
        legacy="mismatch",
        check=lambda: _private_record_probe("residual"),
    )
    add(
        "HEALTH-RECORD-HEALTHY",
        "§4.1, §16.2",
        6,
        "Record plus valid complete content is Healthy",
        "Private record exists; files complete; pin/content evidence matches current spec",
        "Healthy: Uninstall only; no Install or Repair; independent of Provider, Feature, other Provider and plan references",
        evidence="Legacy health/status mixes provider policy, validation binding, selected runtime and ownership evidence.",
        legacy="mismatch",
        check=lambda: _private_record_probe("healthy"),
    )
    add(
        "HEALTH-RECORD-MISSING-OR-CORRUPT",
        "§4.1, §16.2",
        6,
        "Broken Private installation keeps its intent and evidence",
        "Record exists; file missing, corrupt, incomplete, pin changed or receipt invalid",
        "Broken health only: Repair may overwrite the dedicated directory contents and Uninstall may delete it; Install does not overwrite a healthy record; Clean cannot delete it",
        evidence="Legacy classifies through several validation/probe/integrity paths and repair can reinstall missing selections; no install-record health model exists.",
        legacy="mismatch",
        check=lambda: _private_record_probe("broken"),
    )
    add(
        "HEALTH-UNVERIFIABLE-PENDING",
        "§4.1, §16.2",
        6,
        "Temporarily uninspectable record is Pending, not Broken",
        "Private record exists; inspection raises permissions/IO/transient evidence",
        "Pending: recheck later; no automatic Repair, Install, Uninstall or Clean; preserve evidence",
        evidence="Legacy validation has not-checked/unverified states, but package repair planning and Clean are not governed by one pending Private record.",
        legacy="partial",
        check=lambda: _private_record_probe("pending"),
    )
    add(
        "HEALTH-PROVIDER-FEATURE-INDEPENDENT",
        "§2.3, §4.1, §6, §16.2",
        6,
        "Private health ignores selection and runtime use",
        "Any combination of provider preference, Feature state, other Provider health, plan reference or runtime health",
        "Health classification is unchanged; Shared preference never blocks maintaining a Private installation",
        evidence="Legacy inventory status and actions derive from configured/staged policy and applied bindings; existing tests cover coexistence but not an independent Private health record.",
        legacy="mismatch",
        check=lambda: _private_record_probe("provider"),
    )
    add(
        "OP-INSTALL-ONLY-MISSING",
        "§4.1, §7.2, §16.2",
        10,
        "Install is only for a target without a record",
        "Target has a healthy or broken record",
        "Do not run Install; do not overwrite a record or incidentally repair another package",
        evidence="Legacy CLI documents --package as install or repair and shares planning paths with repair/refresh.",
        legacy="mismatch",
        check=lambda: _package_contract_probe("install"),
    )
    add(
        "OP-REPAIR-BROKEN-ONLY",
        "§4.1, §7.2, §16.2",
        10,
        "Repair applies only to recorded broken installations",
        "Target is healthy, missing a record, or Pending",
        "No Repair action; for broken record preserve installation intent and previous healthy evidence on failure",
        evidence="Legacy plan_package_repair supports install_missing/activate/refresh modes beyond broken recorded installations.",
        legacy="mismatch",
        check=lambda: _package_contract_probe("repair"),
    )
    add(
        "OP-UNINSTALL-ONLY-TARGET",
        "§4.1, §7.2, §16.2",
        10,
        "Uninstall removes only the specified installation and never cascades",
        "Target installation has dependencies or dependents; another Private installation exists",
        "Delete the target's complete dedicated installation directory including extra files and unrecorded residue, plus record and entry; leave other installations, Provider and Feature unchanged",
        evidence="Legacy tests explicitly codify cascading optional-runtime removal and disabling/reporting real dependents: test_optional_runtime_uninstall_cascades_to_real_dependents, test_owned_optional_runtime_uninstall_removes_transitive_packages, test_manual_mason_uninstall_requires_explicit_plan_and_disables_components.",
        legacy="mismatch",
        check=lambda: _package_contract_probe("uninstall"),
    )
    add(
        "OP-UNINSTALL-PRESERVE-UNSAFE",
        "§4.1, §13, §16.2",
        10,
        "Uninstall owns the dedicated directory boundary and preserves path safety",
        "Extra or replaced files inside the package's dedicated directory; unsafe symlink or path escape; Shared/user files outside the directory",
        "Delete complete dedicated directory including extra/residual content; refuse unsafe symlink or escaping deletion; never touch external Shared or user files outside the boundary",
        evidence="Simplified directory ownership deletes complete dedicated Private directories while retaining path-boundary and symlink safety; legacy file-level ownership padding is removed in this step.",
        legacy="conforms",
        check=lambda: _package_contract_probe("unsafe"),
    )
    add(
        "OP-INSTALL-REPAIR-UNINSTALL-NO-CONFIG-CHANGE",
        "§2.1, §4.1, §16.2",
        10,
        "Installation maintenance leaves intent untouched",
        "Install, Repair or Uninstall completes or fails",
        "Provider preferences, Feature/component settings, Python selection and unrelated installations are unchanged",
        evidence="Legacy package uninstall tests preserve activation, but install/refresh paths also write dependency/provider evidence; final single-record behavior arrives in steps 6 and 10.",
        legacy="partial",
        check=lambda: _package_contract_probe("no-config"),
    )
    add(
        "PACKAGE-REVIEW-REVALIDATED-BEFORE-COMMIT",
        "§4, §5.4, §7.2, §16.4",
        10,
        "Reviewed Install/Repair/Uninstall plans are revalidated under the maintenance lock",
        "Two operations reviewed from the same installation state; first commits and changes target records/directory",
        "Second stale plan is rejected with review-changed before touching files or records; Manager/CLI use the same plan digest/fingerprint",
        check=lambda: _package_contract_probe("review"),
    )
    add(
        "OP-CLEAN-DISPOSABLE-ONLY",
        "§7.5, §12, §16.2",
        12,
        "Clean removes only provably disposable resources or explicitly selected owned residue",
        "Caches, temporary conversions, stale staging, obsolete verified artifacts, explicit unrecorded residue in a Private dedicated directory",
        "Delete eligible items by resource rules and directory boundary; never infer installation intent from Provider, Feature or use; never delete recorded installations, external Shared or user files outside the dedicated directory",
        evidence="Legacy Clean already protects active consumers, ownership and pending transactions, but classifies Private copies as unused using provider/requirements.",
        legacy="partial",
        check=lambda: _clean_contract_probe("disposable"),
    )
    add(
        "OP-CLEAN-IGNORES-PROVIDER-FEATURE",
        "§7.5, §12, §16.2",
        12,
        "Clean does not judge Provider, Feature, use or installation records",
        "Owned Private installation is unused or its Provider is Shared; another owned installation is missing/corrupt with a record",
        "Do not remove recorded installations; only recorded Broken can be repaired and only Uninstall removes it; external Shared is never touched",
        evidence="Legacy tests codify provider/use-based cleanup: test_shared_policy_clean_removes_private_copy_and_keeps_wrapper, test_clean_lists_unused_private_and_excludes_in_use, test_clean_removes_owned_unused_items_and_preserves_manual_mason.",
        legacy="mismatch",
        check=lambda: _clean_contract_probe("ignores-intent"),
    )
    add(
        "CLEAN-INTERRUPTED-RECOVERY",
        "§7.5, §12, §16.2, §16.7",
        12,
        "Interrupted Clean recovers through its journal without deleting unrecognized isolation or following symlinked parents",
        "Staging/deleting Clean journal, permission-blocked quarantine, invalid journal, orphan quarantine and transaction staging directories",
        "Restore or finish only journal-scoped quarantines; keep invalid or unrecognized isolation evidence and user files; retry after permission repair removes the quarantined item",
        check=lambda: _clean_contract_probe("recovery"),
    )
    add(
        "CLEAN-REVIEW-REVALIDATED-BEFORE-COMMIT",
        "§5.4, §7.2, §7.5, §12",
        12,
        "Reviewed Clean selections are revalidated under the maintenance lock",
        "A residual Private directory becomes recorded before the reviewed Clean commit; Manager and CLI share the same plan",
        "Reject stale selection before removing anything; Manager applies only a matching reviewed plan",
        check=lambda: _clean_contract_probe("review"),
    )

    add(
        "ACT-READ-AND-MANAGER-ALLOWED",
        "§4, §5.1, §5.4, §16.5",
        4,
        "Read-only status/query and opening Manager are allowed while work is active",
        "A protected workspace or persistent terminal is live; user opens Manager or runs read-only query",
        "No configuration, installation, execution-plan or project-record mutation; operation succeeds and ephemeral tool caches do not count as managed state",
        evidence="Legacy status/importer read-only commands do not check activity; standalone Manager and manager-not-activity semantics are implemented in step 13.",
        legacy="partial",
        check=_activity_readonly_manager_probe,
    )
    add(
        "ACT-CONFIG-CHANGE-BLOCKED",
        "§4, §16.4",
        7,
        "Feature, Provider and Python configuration writes require no active protected Runtime",
        "Any active workspace, persistent terminal, preview or background scope; including manager-initiated apply",
        "Reject before saving; read-only review remains possible; no install is attempted",
        evidence="Existing tests/manager.py::test_feature_only_review_and_apply_ignore_an_unrelated_stale_binding patches activity to fail if called, and CLI renorm manage python --set only takes the maintenance lock without an activity check. Both permit configuration writes without the target idle gate.",
        legacy="mismatch",
        check=_config_activity_probe,
    )
    add(
        "ACT-PROVIDER-CHANGE-CONFIG-ONLY",
        "§2.1, §4, §4.4, §16.1",
        7,
        "Changing Provider only saves complete configuration and shows warnings",
        "Switch either direction to an available or unavailable target",
        "No install, repair, uninstall, binding switch or target re-selection; warning severity derived from target role; confirmed unavailable save allowed",
        evidence="Existing tests show legacy Manager applies provider changes through install planning and rewrites runtime selected/wrappers or refreshes pins (test_manager_review_apply_private_to_shared_keeps_external_and_private_copy, test_manager_review_apply_shared_to_private_reuses_current_pin_private, test_manager_review_apply_refreshes_stale_private_pin_during_provider_switch).",
        legacy="mismatch",
        check=_config_provider_probe,
    )
    add(
        "ACT-INSTALL-BLOCKED",
        "§4, §16.4",
        10,
        "Install requires no active protected Runtime",
        "Activity reports any live workspace/terminal/preview/background scope or unknown owned evidence",
        "Reject install before touching package files or records",
        evidence="Legacy renorm_maintenance.install checks activity only when prune_unused_private is set; ordinary install proceeds while active.",
        legacy="mismatch",
        check=lambda: _package_contract_probe("activity-install"),
    )
    add(
        "ACT-REPAIR-BLOCKED",
        "§4, §16.2, §16.4",
        10,
        "Repair requires no active protected Runtime",
        "Any protected activity or unverifiable owned activity evidence",
        "Reject repair before changing files or records; failure preserves previous evidence",
        evidence="Legacy plan_package_repair only adds an activity blocker when refresh_private is needed; non-refresh readiness repair is not gated by the common idle rule.",
        legacy="mismatch",
        check=lambda: _package_contract_probe("activity-repair"),
    )
    add(
        "ACT-UNINSTALL-BLOCKED",
        "§4, §5.1, §16.2",
        10,
        "Uninstall requires no active protected Runtime",
        "Any protected activity or unverifiable owned activity evidence",
        "Reject before removal; Manager remains available; existing running work is untouched",
        evidence="Legacy removal paths call activity(), but the legacy activity evidence depends on Manager/full application and is not yet the independent step 4 evidence.",
        legacy="partial",
        check=lambda: _package_contract_probe("activity-uninstall"),
    )
    add(
        "ACT-UPGRADE-BLOCKED",
        "§4, §7.3, §16.4",
        11,
        "Application Upgrade requires no active protected Runtime",
        "Any protected activity or unknown evidence",
        "Reject before switching app/dependencies; idle check precedes persistent changes",
        evidence="Legacy managed upgrade calls check_inactive(app, maintenance), but still depends on legacy activity evidence and the step 5 lock transition.",
        legacy="partial",
        check=lambda: _upgrade_contract_probe("blocked"),
    )
    add(
        "ACT-CLEAN-BLOCKED",
        "§4, §7.5, §16.2",
        12,
        "Clean requires no active protected Runtime",
        "Any protected activity or unknown evidence",
        "Reject cleanup that could touch runtime resources; recorded installs remain untouched",
        evidence="Legacy plan_clean/apply_clean check activity(); final independent activity and common lock requirements belong to steps 4/5/12.",
        legacy="partial",
        check=lambda: _clean_contract_probe("blocked"),
    )
    add(
        "IND-FEATURE-NO-INSTALL",
        "§2.1, §2.2, §16.1",
        7,
        "Changing Feature or component state does not provision packages",
        "Feature toggled On/Off with no installer intent",
        "Save configuration only; missing optional dependency remains legitimately unavailable",
        evidence="Baseline tests test_feature_activation_does_not_change_provisioning and test_feature_only_apply_does_not_provision_dependencies passed for covered feature-only toggles.",
        legacy="conforms",
        check=_config_feature_probe,
    )

    add(
        "WARN-OV-BOTH-USABLE",
        "§4.4, §16.1",
        13,
        "Overview has no switch reminder when the selected Provider is usable",
        "Current Provider usable; other Provider also usable",
        "No Overview reminder about switching provider",
        evidence="Legacy _attention_items warns Duplicate installations when both candidates are compatible; tests/manager.py::test_overview_duplicate_attention_requires_two_compatible_candidates passed that legacy behavior.",
        legacy="mismatch",
        check=lambda: _manager_contract_probe("overview-both-usable"),
    )
    add(
        "WARN-OV-ONLY-OTHER-USABLE",
        "§4.4, §16.1",
        13,
        "Overview reminds only when selected Provider is unusable and other is actually usable",
        "Current Provider unusable/uninstalled; other Provider verified compatible",
        "Derived reminder recommending the other provider; never an automatic switch",
        evidence="Legacy _attention_items derives warnings from missing/duplicates/unavailable features; feature detail can show alternatives, but Overview has no selected-vs-other verified reminder rule.",
        legacy="partial",
        check=lambda: _manager_contract_probe("overview-only-other"),
    )
    add(
        "WARN-OV-BOTH-UNUSABLE",
        "§4.4, §16.1",
        13,
        "Overview has no switch reminder when both Providers are unusable",
        "Current Provider unusable; other Provider missing or incompatible",
        "No reminder claiming a usable alternative",
        evidence="Legacy can warn Missing core tools or Unavailable features irrespective of alternative availability; target reminder is absent. A broader old warning may still appear for a different fact.",
        legacy="partial",
        check=lambda: _manager_contract_probe("overview-both-unusable"),
    )
    add(
        "WARN-OV-OTHER-UNVERIFIED",
        "§4.4, §16.1",
        13,
        "Unverified alternative is not presented as usable",
        "Current Provider unusable; other candidate exists but evidence is not-checked/unverified",
        "No Overview reminder based on unverified alternative",
        evidence="Legacy feature availability tracks unchecked candidates separately, but Overview/provider alternatives are not derived by this rule before step 13.",
        legacy="not-probed",
        check=lambda: _manager_contract_probe("overview-other-unverified"),
    )
    add(
        "WARN-REVIEW-OPTIONAL-YELLOW",
        "§4.4, §16.1",
        13,
        "Changing Provider to an unavailable Optional target is a yellow warning",
        "Staged Provider target cannot satisfy an Optional dependency",
        "Review explains the unavailable target with yellow warning severity; apply may proceed after confirmation",
        evidence="Legacy config review lists policy changes and real install plan blockers; it has no target-role yellow/red severity derived from resulting availability.",
        legacy="mismatch",
        check=lambda: _manager_contract_probe("review-optional"),
    )
    add(
        "WARN-REVIEW-CORE-RED",
        "§4.4, §16.1",
        13,
        "Changing Provider to an unavailable Core target is a red warning",
        "Staged Provider target cannot satisfy a Core dependency",
        "Review explains potential inability to start new workspaces with red severity; explicit confirmation still allows saving",
        evidence="Legacy review table has no Core/Optional warning severity; unavailable Shared switches are rejected during install planning rather than saved with warning.",
        legacy="mismatch",
        check=lambda: _manager_contract_probe("review-core"),
    )
    add(
        "WARN-REVIEW-BOTH-UNAVAILABLE",
        "§4.4, §16.1",
        13,
        "Review still explains an explicitly selected unavailable target",
        "Both Providers are unavailable; user actively switches target",
        "Display target-specific warning even though no alternative works; confirmation permits saving without runnable plan",
        evidence="Legacy dependency_plan raises when a newly selected Shared provider has no compatible installation, preventing a confirmed save with a warning.",
        legacy="mismatch",
        check=lambda: _manager_contract_probe("review-both"),
    )
    add(
        "WARN-UNINSTALL-CORE-STILL-AVAILABLE",
        "§4.3, §16.2",
        10,
        "Removing a duplicate Private Core is not a startup-failure warning when selected Provider stays usable",
        "Current Provider Shared and compatible; uninstall duplicate Private Core",
        "Uninstall allowed with no workspace-start failure warning; actual selected-Provider availability decides",
        evidence="Legacy already has some inactive-copy removal coverage (test_core_inactive_private_copy_can_be_removed_when_shared_is_effective), but warning text and records change in step 10.",
        legacy="partial",
        check=lambda: _package_contract_probe("warning-still"),
    )
    add(
        "WARN-UNINSTALL-CORE-BREAKS-SELECTED",
        "§4.3, §16.2",
        10,
        "Uninstall warns explicitly when it makes selected Provider Core unusable",
        "Selected Provider is currently usable; removing its Core installation leaves no usable Core",
        "Warn new workspaces may not start and no automatic switch even if other Provider is usable; allow after explicit confirmation",
        evidence="Legacy uninstall impact reports provider/fallback information (test_inactive_private_removal_reports_provider_and_fallback_loss); final post-deletion selected-provider wording and no-fallback warning arrive in step 10.",
        legacy="partial",
        check=lambda: _package_contract_probe("warning-breaks"),
    )
    add(
        "WARN-UNINSTALL-CORE-ALREADY-UNAVAILABLE",
        "§4.3, §16.2",
        10,
        "Uninstall warning describes actual post-deletion state",
        "Selected Provider was already unusable before removing a Core installation",
        "State the factual result after removal; do not blame this operation for a pre-existing selected-Provider outage",
        evidence="Target derives from post-removal facts; old impact fields are tied to legacy selection/binding records, so exact output is verified when step 10 enables this contract.",
        legacy="not-probed",
        check=lambda: _package_contract_probe("warning-already"),
    )

    add(
        "UPGRADE-MAINTAINS-ALL-RECORDS",
        "§7.3, §16.3",
        11,
        "Upgrade maintains every Private installation record",
        "Recorded Private installation whose Provider is Shared, Feature is Off, plan does not reference it, or no longer selected",
        "Include in maintenance; refresh when pin changes or content broken; healthy unchanged-pin copy may be reused as internal optimization",
        evidence="Legacy Upgrade reads old runtime/state selection and per-file ownership rather than dedicated directory records; Upgrade remains withdrawn until step 11.",
        legacy="mismatch",
        check=lambda: _upgrade_contract_probe("records"),
    )
    add(
        "UPGRADE-RESTORES-MISSING-PRIVATE-CORE",
        "§4.2, §7.3, §16.3",
        11,
        "Missing recorded Private Core is restored by an explicit Upgrade plan",
        "Core applies to new Catalog; its Private record exists (even if user removed files or previously uninstalled while Core still required)",
        "List and prepare it, guaranteeing all applicable Core usable after Upgrade; disclose as additional installation",
        evidence="Legacy provides Core guarantees for selected runtime inputs and upgrade-added Core tests; independent Private record intent arrives with steps 6 and 11.",
        legacy="partial",
        check=lambda: _upgrade_contract_probe("core"),
    )
    add(
        "UPGRADE-DOES-NOT-RESTORE-UNINSTALLED-OPTIONAL",
        "§4.2, §7.3, §16.3",
        11,
        "Uninstalled Optional stays uninstalled across Upgrade",
        "Optional dependency has no Private record and is not required by Core",
        "Do not install it automatically when Feature is On; report unavailable if selected Provider lacks it",
        evidence="tests/distribution.py::test_application_upgrade_does_not_install_added_optional_dependencies and tests/maintenance.py::test_refresh_does_not_restore_missing_optional_mason_tool passed baseline for legacy covered cases.",
        legacy="conforms",
        check=lambda: _upgrade_contract_probe("optional"),
    )
    add(
        "UPGRADE-CATALOG-REMOVED-OWNED-PRIVATE",
        "§7.3, §16.3",
        11,
        "Catalog removal lists Private dedicated installations and removes them atomically",
        "Dependency removed from target Catalog; Private dedicated installation directory exists",
        "Upgrade plan lists deletion; same transaction deletes the complete dedicated directory, Private record and obsolete Provider entry; rollback restores all on failure",
        evidence="Legacy upgrade operates on old selection/ownership state; step 6 directory ownership and step 7 explicit Providers define the target behavior.",
        legacy="partial",
        check=lambda: _upgrade_contract_probe("removed"),
    )
    add(
        "UPGRADE-CATALOG-REMOVED-SHARED-UNTOUCHED",
        "§2.4, §7.3, §16.3",
        11,
        "Catalog removal never modifies external Shared software",
        "Dependency removed from Catalog; external Shared installation exists",
        "Remove internal Catalog/config references only; external files and other Provider installations remain unchanged",
        evidence="tests/distribution.py::test_application_upgrade_removes_deleted_shared_references_only passed baseline for legacy removed dependency.",
        legacy="conforms",
        check=lambda: _upgrade_contract_probe("shared"),
    )
    add(
        "UPGRADE-CATALOG-REMOVED-UNVERIFIED-PRESERVE",
        "§7.3, §16.3",
        11,
        "Catalog removal respects directory boundary and path safety",
        "Catalog removed dependency with Private dedicated directory containing extra or modified content; unsafe symlink path; external Shared or user files outside",
        "Delete complete owned dedicated directory including extra/replaced content; refuse unsafe symlink/path escape; preserve external Shared and user files outside the directory; do not keep retired/orphan state",
        evidence="Legacy tests preserving modified files reflect old file-level ownership; step 6 directory ownership supersedes that for Private dedicated directories while retaining path/symlink safety.",
        legacy="partial",
        check=lambda: _upgrade_contract_probe("preserve"),
    )
    add(
        "UPGRADE-FORMAT-PREFLIGHT",
        "§7.3, §12, §16.7",
        11,
        "Upgrade checks target artifact persisted-format declarations before modifying state",
        "Target artifact declares mismatched configuration/installation/execution format or lacks reliable declaration",
        "Reject before executing target code or modifying app/links/config/installations/projects; no migration",
        evidence="Legacy check_artifact_compatibility and tests for index/config/dependency declaration mismatches passed for current constants; new formats introduced in steps 6-8 must extend the same declaration boundary.",
        legacy="conforms",
        check=lambda: _upgrade_contract_probe("format"),
    )
    add(
        "UPGRADE-ATOMIC-ROLLBACK",
        "§7.3, §13, §16.3, §16.7",
        11,
        "Failed Upgrade restores application, configuration, private files, records and ownership",
        "Failure at staging, switch, persistence or interrupted transaction boundary",
        "Previous valid state is recoverable; ambiguous evidence retained; no partially switched authority state",
        evidence="Baseline distribution/maintenance suite passed existing rollback and interruption tests for legacy formats; final single-record and format transitions remain to be validated in steps 6-11.",
        legacy="partial",
        check=lambda: _upgrade_contract_probe("rollback"),
    )

    add(
        "FIRST-INSTALL-PRESET-PROVIDER-CORE",
        "§2.2, §2.3, §7.1, §16.3",
        9,
        "First installation builds one complete explicit v3 plan with preset scope and Core guarantee",
        "Minimal, Recommended and Full presets; explicit Provider choices; Shared-only out-of-scope dependencies",
        "Scope nests by preset, includes all applicable Core, all Features/components default On, every Provider explicit, out-of-scope tools only initialized; planning writes no config/record/runtime",
        check=lambda: _first_install_probe("presets"),
    )
    add(
        "FIRST-INSTALL-SHARED-MISSING-REJECTS",
        "§2.1, §2.4, §7.1, §16.3",
        9,
        "Missing Shared dependency rejects the whole first installation while Auto Private never provisions Shared",
        "Shared Core git missing with Auto; Private-capable zellij missing Shared; explicit/unattended order",
        "Auto selects supported Private for zellij without installing Shared software; git blocks the whole order before config, runtime or record writes",
        check=lambda: _first_install_probe("shared"),
    )
    add(
        "FIRST-INSTALL-RECORD-COMMIT-ROLLBACK",
        "§2.3, §7.1, §7.2, §16.3",
        9,
        "First installation commits records only after verified content and rolls back failed atomic apply",
        "Verified Private release staged in transaction runtime; injected record-write failure after runtime/config apply",
        "Healthy record matches staged content and current pin; configuration and runtime commit with it; failure restores original empty config/runtime/records and leaves no staging/journal",
        check=lambda: _first_install_probe("transaction"),
    )
    add(
        "FIRST-INSTALL-DURABLE-EVIDENCE",
        "§4.1, §5.2, §7.2, §16.3",
        9,
        "Interrupted first installation preserves evidence and recovers or refuses safely",
        "Installing journal after runtime move and partial config write; maintenance lock recovery; ambiguous external modification",
        "Proven interrupted transaction rolls back under the common lock; ambiguous evidence is preserved and blocks writes instead of overwriting",
        check=lambda: _first_install_probe("evidence"),
    )
    add(
        "EXTRA-DIRECT-TARGET-NOT-EXTRA",
        "§6, §16.7",
        9,
        "User-selected target is not an additional installation",
        "Install Package P explicitly selected by user",
        "Show P in complete plan as selected goal, not in the Additional Installations section",
        evidence="Legacy CLI marks installed tools as generic 'Plan name:' lines; Manager config review shows generic Install Dependencies table. There is no selected-goal versus extra classification.",
        legacy="mismatch",
        check=lambda: _extra_install_probe("direct-target"),
    )
    add(
        "EXTRA-DIRECT-AND-INDIRECT-PREREQS",
        "§6, §16.7",
        9,
        "Every direct and transitive prerequisite is disclosed as additional",
        "Installing selected P requires runtime Q directly and transitive R",
        "Each additional item lists software name/version or source, installation type and dependency chain to P; rendered prominently in CLI and Manager",
        evidence="Legacy install output has generic Plan lines for planned Mason runtimes (e.g. node/npm) without a separate additional section, stable categories, version/source or dependency chain fields.",
        legacy="mismatch",
        check=lambda: _extra_install_probe("prereqs"),
    )
    add(
        "EXTRA-PREP-ONLY-TOOLS",
        "§6, §11, §16.7",
        9,
        "Install/build-only preparation tools are additional installations",
        "Preparing target requires compiler/build tool/helper not selected by user",
        "Name it, classify as preparation-only, give reason/chain; show in plan before confirmation",
        evidence="Legacy installer plans required tools as ordinary plans; there is no preparation-only category in the shared plan data.",
        legacy="mismatch",
        check=lambda: _extra_install_probe("preparation"),
    )
    add(
        "EXTRA-UPGRADE-ADDED-CORE",
        "§6, §7.3, §16.3, §16.7",
        11,
        "Core added automatically by Upgrade is an additional installation",
        "Target Catalog adds Core C not explicitly chosen by user; Upgrade will prepare C",
        "List C in Additional Installations with reason/version/source; full Upgrade confirmation covers it; already healthy reused tool is not additional",
        evidence="Legacy application upgrade can plan/install added Private Core, but output uses generic Plan lines; no separate upgrade-added Core additional section with chain disclosure.",
        legacy="mismatch",
        check=lambda: _upgrade_contract_probe("added-core"),
    )
    add(
        "EXTRA-HEALTHY-REUSE-NOT-ADDITIONAL",
        "§6, §16.7",
        9,
        "Read-only reuse of an already healthy installation is not additional installation",
        "Required helper already healthy and only reused without installation",
        "List as reuse/keep in complete plan, not Additional Installations or warning",
        evidence="Legacy manager UI parses 'Reuse:' separately; behavior must move into the shared plan rather than text parsing.",
        legacy="partial",
        check=lambda: _extra_install_probe("reuse"),
    )
    add(
        "EXTRA-FIRST-INSTALL-PRESET-RANGE",
        "§6, §7.1, §16.3",
        9,
        "First-install Preset scope is not additional, but complete plan remains visible",
        "First install with Minimal/Recommended/Full explicit Provider choices",
        "Packages within explicitly chosen preset scope are selected range, not additional; all Core and every planned installation still displayed; all Core must be included",
        evidence="Legacy Catalog.preset_tools includes core and selected features, but legacy plans do not share structured scope/additional data or guarantee Core independently of old catalog defaults.",
        legacy="partial",
        check=lambda: _first_install_probe("presets"),
    )
    add(
        "EXTRA-SAME-SHARED-PLAN-DATA",
        "§6, §16.7",
        14,
        "Manager and CLI consume one structured plan and disclose extras equivalently",
        "Any installation/Upgrade plan with additional dependencies",
        "Manager and CLI use identical items/types/reasons/chains; Manager prominent section, CLI equivalent heading and per-item output; not only logs/progress/collapsed detail; confirmation covers complete plan",
        evidence="Step 9 provides the shared structured plan and CLI presentation; Manager installation review rendering is added by step 14 on top of the same data.",
        legacy="partial",
        check=lambda: _manager_contract_probe("extra-same-plan"),
    )
    add(
        "EXTRA-RECONFIRM-AFTER-CHANGE",
        "§5.4, §6, §16.7",
        14,
        "A changed plan requires fresh confirmation of changed/added additional items",
        "Review shown; before Apply Catalog/target/plan adds or swaps an extra dependency",
        "Reject stale confirmation and re-plan; user must confirm new complete plan; Apply under common lock rechecks",
        evidence="Legacy Manager uses plan digests and rechecks configuration snapshot/plan, but no separate additional-items confirmation exists; final UI review belongs to step 14.",
        legacy="partial",
        check=lambda: _manager_contract_probe("extra-reconfirm"),
    )

    add(
        "LOCK-MAINTENANCE-EXCLUSIVE-BASELINE",
        "§5.3, §13, §16.4",
        1,
        "Existing maintenance lock is exclusive across processes",
        "One process holds renorm_maintenance.locked(app); another tries the same lock",
        "Second acquisition waits until release; after release it can acquire",
        evidence="tests/maintenance.py::test_operation_lock_is_exclusive_across_processes also covers this.",
        check=_lock_exclusive_probe,
    )
    add(
        "LOCK-STARTUP-OUTERMOST-SAME-LOCK",
        "§5.3, §7.4, §16.4",
        5,
        "Creating the first protected runtime acquires the existing maintenance lock outermost",
        "No protected runtime exists; workspace startup races with maintenance",
        "Startup acquires renorm_maintenance.locked before planning/spawning; maintenance and startup serialize by lock acquisition order",
        evidence="Legacy workspace open uses project index lock (Manager.locked) and dependency preflight without holding renorm_maintenance.locked across planning/spawn; existing tests explicitly expect preflight to release the maintenance lock before recovery.",
        legacy="mismatch",
        check=_lock_startup_probe,
    )
    add(
        "LOCK-STARTUP-RELEASE-AFTER-VISIBLE",
        "§5.3, §7.4, §16.4",
        5,
        "Startup releases the common lock only after runtime is independently observable",
        "First workspace starts under lock; waiting maintenance is queued",
        "Plan/join or create, start process, make activity evidence observable/register, then release; waiter must see active runtime and block",
        evidence="Legacy has no outer startup maintenance critical section; activity can be observed only after preflight returns, leaving the maintenance-check to startup-create race.",
        legacy="mismatch",
        check=_lock_release_probe,
    )
    add(
        "LOCK-MAINT-WAIT-THEN-RECHECK",
        "§5.3, §16.4",
        5,
        "Maintenance acquires lock before activity test and re-evaluates after waiting",
        "Startup holds lock; maintenance wants file-changing operation",
        "Wait for lock, then check independent activity; if runtime now exists block/replan; if maintenance won first, startup waits and reads new state",
        evidence="Legacy maintenance.locked serializes maintenance writers, but does not include startup in that protocol; maintenance activity checks after its own lock cannot stop a concurrent legacy startup.",
        legacy="partial",
        check=_lock_maintenance_recheck_probe,
    )
    add(
        "LOCK-NO-REENTRANT-INTERNAL",
        "§5.3, §16.4",
        5,
        "Startup critical section does not reacquire the same maintenance lock",
        "Outer startup already holds maintenance lock; internal helpers need activity/index checks",
        "Use no-reentrancy internal functions; no nested lock acquisition or self-deadlock",
        evidence="Legacy acquisition is scattered across commands/Manager methods; there is no outermost startup-lock contract yet, so this rule is verified when step 5 introduces it.",
        legacy="not-probed",
        check=_lock_no_reentrant_probe,
    )
    add(
        "LOCK-CRASH-BEFORE-REGISTRATION",
        "§5.3, §16.4",
        5,
        "Runtime created before launcher crash is still found by maintenance",
        "Fault injection kills startup after child process creation but before normal registration returns",
        "Subsequent maintenance finds live independently observable runtime and blocks; no stale temp treated as active without evidence; no timeout-based safety assumption",
        evidence="Legacy startup has no proven child-before-registration fault-injection coverage tied to common lock; step 1 provides owned_process fixture for this future test but does not claim the property.",
        legacy="not-probed",
        check=_lock_crash_probe,
    )
    add(
        "LOCK-WAIT-READS-NEW-STATE",
        "§5.3, §16.4",
        5,
        "Startup waiting for maintenance reads the post-transaction state",
        "Maintenance holds lock, mutates config/installations, then releases; startup was waiting",
        "Startup proceeds only after release and plans from new durable state rather than stale pre-lock observation",
        evidence="No startup wait on renorm_maintenance.locked exists in legacy path.",
        legacy="mismatch",
        check=_lock_startup_probe,
    )
    add(
        "LOCK-MANAGER-SAME-PROTOCOL",
        "§5.4, §16.4",
        13,
        "All Manager writes use the common lock and snapshot/plan drift checks",
        "Two Managers edit; Manager and CLI write concurrently; Manager reviews then state changes",
        "Read/draft without holding lock; writes serialize in common lock; stale config snapshot/plan rejects and requires review again; only one conflicting apply succeeds",
        evidence="Legacy Manager config apply already takes renorm_maintenance.locked and rejects snapshot/plan drift, but it writes legacy config/activations through install plan; standalone multi-Manager no-instance-lock behavior arrives in step 13/14.",
        legacy="partial",
        check=lambda: _manager_contract_probe("lock-manager"),
    )

    add(
        "ACT-INDEPENDENT-OF-CORE-AND-MANAGER",
        "§5.1, §5.2, §8, §16.5",
        4,
        "Maintenance safety uses direct activity evidence without Core/Manager; listing falls back when tools are unavailable",
        "All optional tools and Core removed or unavailable; only app files, compatible Python/stdlib, platform data readable",
        "Maintenance activity reads owned sockets, process/start identity, scopes and backend records directly without executing managed tools; normal renorm ls uses read-only Zellij/tmux queries and falls back conservatively when they are unavailable without mutating config/project/managed records",
        evidence="Legacy bin/renorm imports the complete application modules before selecting Python, and maintenance.activity(app) calls app.manager() then legacy Manager/platform methods. Direct socket helpers exist, but no standalone no-Core activity entry.",
        legacy="mismatch",
        check=_activity_independent_probe,
    )
    add(
        "ACT-UNKNOWN-EVIDENCE-BLOCKS-WITH-REASON",
        "§5.2, §16.5",
        4,
        "Owned but unreadable activity evidence is Unknown and names the evidence",
        "Own app socket/process/scope cannot be read due to permissions/corruption; or stale project/PID record only",
        "Unknown owned evidence blocks with concrete evidence; corrupt identity or permission errors are not exited; stale records, reused PID and preview resources do not block",
        evidence="Legacy activity returns unknown for several read errors and stale checks exist, but evidence set still coupled to legacy Manager/records and Core readiness; full classification matrix is implemented in step 4.",
        legacy="partial",
        check=_activity_unknown_probe,
    )
    add(
        "ACT-CLOSED-UI-LIVE-TERMINAL",
        "§5.1, §5.2, §16.5",
        4,
        "Live persistent terminal protects even when workspace UI is closed",
        "Workspace UI exited; Private tmux terminal still alive; another idle६ unrelated tmux session",
        "Owned live terminal blocks modifications; normal tools report live terminal count; fallback keeps live backend visible without tools; unrelated tmux/exited terminal/only stale record does not block; Preview is covered by workspace/terminal evidence; background scope independently classified",
        evidence="Legacy has direct tmux socket check and host integration tests, but final cross-platform evidence without Manager/Core belongs to step 4 and real Ubuntu acceptance to step 5/6.",
        legacy="partial",
        check=_activity_closed_ui_terminal_probe,
    )
    add(
        "ACT-MANAGER-NOT-ACTIVE",
        "§5.1, §5.4, §8, §16.5",
        13,
        "Manager process/UI/read-only query/maintenance wait is not a protected runtime",
        "One or more standalone Managers open or querying; no workspace/terminal/preview/scope active",
        "Activity result empty; modification can proceed; Manager stays open for viewing; no single-instance lock",
        evidence="Legacy Manager is embedded as a workspace pane and records manager instances/session; standalone Manager semantics arrive in step 13.",
        legacy="mismatch",
        check=lambda: _manager_contract_probe("manager-not-active"),
    )
    add(
        "FMT-DEPENDENCY-FORMAT-DECLARATION",
        "§12, §16.7",
        6,
        "Changed installation/execution metadata versions are declared and old versions rejected",
        "Steps 6-8 change Private record or runtime metadata shape incompatibly",
        "Raise existing DEPENDENCY_SCHEMA_VERSION with the change and reject old schema read-only; do not convert or rewrite; unchanged format keeps version",
        evidence="Legacy DEPENDENCY_SCHEMA_VERSION=3 validates legacy selected/verified/releases metadata. New Private record and execution plan formats do not exist yet; their declarations belong to steps 6/8.",
        legacy="not-probed",
        check=lambda: _private_record_probe("format"),
    )
    add(
        "FMT-REJECT-BEFORE-USER-DATA-WRITE",
        "§12, §16.7",
        11,
        "New/old incompatible application encounters reject before any persistent mutation",
        "New app meets old config/install format or old app/artifact meets new declaration during upgrade",
        "Download/unpack only in temporary verification; reject target code/migration before app, links, config, installations or project data changes; existing v0.1.0 uninstaller boundary preserved",
        evidence="Legacy distribution tests verify target declaration rejection before switch and legacy v0.1.0 rejection; extending this across new v3 config and new install record is verified in steps 6-11 and final step 15.",
        legacy="partial",
        check=lambda: _upgrade_contract_probe("format"),
    )
    add(
        "PY-THIN-ENTRY-OLD-INTERPRETER",
        "§9.1, §9.4, §16.6",
        3,
        "Thin entry runs on old Python and loads the application only after selection",
        "System Python older than the application runs the installed entry; application modules are split out",
        "Old-syntax entry imports only standard library/minimal selection code and re-executes a compatible interpreter before loading the full application",
        check=_thin_entry_probe,
    )
    add(
        "PY-SINGLE-CAPABILITY-PROBE",
        "§9.2, §16.6",
        3,
        "Lightweight runtime capability probing and development/release source compatibility validation",
        "Supported interpreter, lightweight capability set, broken/future application source and incompatible-only candidates",
        "Startup probes only the lightweight version/key-capability definition without importing all stdlib or compiling application sources; development/release validation checks source syntax against the minimum grammar; failure lists probed candidates, missing capabilities and recovery guidance",
        check=_python_capability_probe,
    )
    add(
        "PY-LAZY-AUTO-SELECTION",
        "§9.2, §9.3, §16.6",
        3,
        "Normal Auto selection lazily capability-probes only candidates that can win while Manager enumerates all",
        "Current interpreter incompatible; candidates include 3.12 preferred and 3.15/3.13 alternatives",
        "Normal launch full-probes only selected 3.12 candidate after lightweight metadata ranking; Manager discovery still enumerates and probes every candidate",
        check=_python_lazy_selection_probe,
    )
    add(
        "PY-AUTO-NO-PERSISTENT-SELECTION",
        "§9.3, §16.6",
        3,
        "Auto selects a current compatible stable interpreter each launch without writing configuration",
        "Isolated environment with no configuration or deployment manifest",
        "Entry launches successfully and creates no config, state or deployment record",
        check=_python_auto_probe,
    )
    add(
        "PY-RENORM-PYTHON-OVERRIDE",
        "§9.3, §16.6",
        3,
        "RENORM_PYTHON is a validated one-run override, not persisted state",
        "Valid override launches; invalid override points to a missing path",
        "Valid override runs without writing config; invalid override fails before app load with compatibility error",
        check=_python_override_probe,
    )
    add(
        "PY-EXPLICIT-MAINTENANCE-FALLBACK-ONLY",
        "§9.3, §9.4, §16.6",
        3,
        "Unavailable Explicit interpreter preserves config and uses another interpreter only for maintenance",
        "Explicit path missing; maintenance query versus normal workspace launch",
        "Maintenance/read-only entry works with clear warning; normal workspace launch is refused before app load; config and deployment remain unchanged",
        check=_python_explicit_fallback_probe,
    )
    add(
        "PY-MANIFEST-NO-PYTHON-SELECTION",
        "§9.4, §16.6",
        3,
        "Deployment manifest records deployment facts only and never supplies a second Python selection",
        "Legacy manifest contains a python path that does not exist",
        "Manifest path is ignored by selection and production code does not write Python selection into deployment records",
        check=_python_manifest_probe,
    )
    add(
        "PY-WORKSPACE-TERMINAL-SELECTED-INTERPRETER",
        "§9.4, §16.6",
        3,
        "Workspace and terminal child environments derive from the selected interpreter",
        "Application runs under its selected interpreter with a stale override in the parent environment",
        "editor_env and terminal_env expose the selected sys.executable as RENORM_PYTHON",
        check=_python_child_env_probe,
    )


    add(
        "PLAN-SINGLE-GLOBAL-ACTIVE-JOIN",
        "§3.2, §7.4, §16.4",
        8,
        "One global execution plan is generated when idle and joined while active",
        "First protected runtime starts from idle; a later workspace starts while activity exists",
        "Idle startup generates one plan under the maintenance lock; active startup joins the same plan without regenerating or re-resolving",
        check=lambda: _plan_probe("join"),
    )
    add(
        "PLAN-REFUSE-BAD-ACTIVE",
        "§3.2, §16.4",
        8,
        "Active runtime with missing, corrupt or unverifiable plan refuses new startup",
        "Protected activity exists while plan is missing/corrupt, or activity evidence is unknown",
        "Refuse without overwriting or regenerating; only confirmed idle startup may rebuild a leftover artifact",
        check=lambda: _plan_probe("bad-active"),
    )
    add(
        "PLAN-CONSUMERS-FIXED-NO-REPROBE",
        "§3.2, §3.3, §7.4, §16.4",
        8,
        "Runtime consumers use fixed plan targets without re-reading configuration or re-probing",
        "Configuration changes and external target disappears after plan generation",
        "Command entry remains the plan entry; missing target fails; plan and old runtime selection/commands/validation status stay absent",
        check=lambda: _plan_probe("consumer"),
    )
    add(
        "CONFIG-PURE-SAVE-UNIFIED-NOOP",
        "§4, §5.4, §8",
        8,
        "CLI and Manager pure configuration edits share one idle-gated save core",
        "Existing installation configuration changes; same values are applied again; work is active",
        "Save complete configuration only without installer/activation; same values are a no-op; active runtime blocks real changes before saving",
        check=lambda: _plan_probe("config-save"),
    )


def _plan_probe(case):
    import subprocess
    import renorm_activity
    import renorm_config
    import renorm_deps
    import renorm_maintenance
    import renorm_manager
    import renorm_plan

    with TemporaryDirectory(prefix="rt-contract-plan-") as folder:
        base = Path(folder)
        app = fake_app(base / "app")
        app.RUNTIME = base / "run"
        app.RUNTIME.mkdir(parents=True)
        app.host = SimpleNamespace(DARWIN=False, LINUX=True)
        catalog = renorm_config.Catalog(ROOT)
        config = catalog.default_config()
        config["features"] = {name: False for name in config["features"]}
        config["languages"] = {name: {role: False for role in roles}
                               for name, roles in config["languages"].items()}
        renorm_config.save(app, config)
        shared = _tool(base / "shared/rg", compatible=True)
        rg = _tool(app.RUNTIME_DATA / "tools/rg/rg", compatible=True)
        inactive = {"status": "inactive", "sessions": [], "terminals": [],
                    "workspaces": [], "unknown": False}
        active = {"status": "active", "sessions": ["rt-active"], "terminals": [],
                  "workspaces": [{"session": "rt-active", "path": "/tmp/rt-active"}],
                  "unknown": False}
        unknown = {"status": "unknown", "sessions": [], "terminals": [],
                   "workspaces": [], "unknown": True, "evidence": ["unreadable socket"]}

        def resolve(deps, name, config=None, policy=None, probe=True,
                    recheck=False, exclude=None):
            provider = policy or deps.configured_policy(config, name)
            if name == "rg":
                target = rg if provider == "private" else shared
                return {"name": name, "provider": provider, "target": target,
                        "result": {"ok": True, "version": "ripgrep 16.0.0"},
                        "status": "compatible", "error": "", "installable": False,
                        "candidates": [{"source": provider, "path": target, "ok": True,
                                        "version": "ripgrep 16.0.0"}],
                        "alternative": None}
            return {"name": name, "provider": provider, "target": None,
                    "result": None, "status": "uninstalled",
                    "error": f"{name} is not installed", "installable": False,
                    "candidates": [], "alternative": None}

        if case == "join":
            with patch.object(renorm_activity, "activity", return_value=inactive), \
                    patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                                 side_effect=resolve) as resolver:
                plan = renorm_plan.ensure(app)
                assert resolver.call_count == len(renorm_deps.platform_tools(catalog.tool_names()))
            assert renorm_plan.load_plan(app) == plan
            before = renorm_plan.plan_path(app).read_bytes()
            with patch.object(renorm_activity, "activity", return_value=active), \
                    patch.object(renorm_plan, "generate",
                                 side_effect=AssertionError("active join regenerated plan")):
                assert renorm_plan.ensure(app) == plan
            assert renorm_plan.plan_path(app).read_bytes() == before
            return True, "idle startup generated one plan; active workspace joined same plan without regeneration"
        if case == "bad-active":
            with patch.object(renorm_activity, "activity", return_value=inactive), \
                    patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                                 side_effect=resolve):
                renorm_plan.ensure(app)
            path = renorm_plan.plan_path(app)
            path.unlink()
            with patch.object(renorm_activity, "activity", return_value=active):
                try:
                    renorm_plan.ensure(app)
                except renorm_plan.PlanError:
                    pass
                else:
                    raise AssertionError("active runtime with missing plan was allowed")
            assert not path.exists()
            corrupt = b"{broken"
            path.write_bytes(corrupt)
            with patch.object(renorm_activity, "activity", return_value=active):
                try:
                    renorm_plan.ensure(app)
                except renorm_plan.PlanError:
                    pass
                else:
                    raise AssertionError("active runtime with corrupt plan was allowed")
            assert path.read_bytes() == corrupt
            with patch.object(renorm_activity, "activity", return_value=unknown):
                try:
                    renorm_plan.ensure(app)
                except renorm_plan.PlanError:
                    pass
                else:
                    raise AssertionError("unknown activity allowed plan regeneration")
            assert path.read_bytes() == corrupt
            with patch.object(renorm_activity, "activity", return_value=inactive), \
                    patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                                 side_effect=resolve):
                rebuilt = renorm_plan.ensure(app)
            assert renorm_plan.load_plan(app) == rebuilt
            return True, "active missing/corrupt plan and unknown activity refused without overwrite; confirmed idle rebuilt"
        if case == "consumer":
            with patch.object(renorm_activity, "activity", return_value=inactive), \
                    patch.object(renorm_deps.Dependencies, "resolve", autospec=True,
                                 side_effect=resolve):
                plan = renorm_plan.ensure(app)
            entry = renorm_plan.command(app, "rg")
            assert Path(entry) == renorm_plan.commands_dir(app) / "rg"
            assert subprocess.run([entry], capture_output=True, text=True).returncode == 0
            before = renorm_plan.plan_path(app).read_bytes()
            changed = json.loads(json.dumps(config))
            changed["dependencies"]["providers"]["rg"] = "private"
            renorm_config.save(app, changed)
            with patch.object(renorm_deps.Dependencies, "resolve",
                              side_effect=AssertionError("consumer re-resolved")):
                assert renorm_plan.command(app, "rg") == entry
            assert renorm_plan.plan_path(app).read_bytes() == before
            rg.unlink()
            failed = subprocess.run([entry], capture_output=True, text=True)
            assert failed.returncode == 127, failed
            assert renorm_plan.plan_path(app).read_bytes() == before
            assert not (app.RUNTIME_DATA / "dependencies.json").exists()
            assert not (app.RUNTIME_DATA / "commands").exists()
            assert not (app.STATE / "validation").exists()
            return True, "consumer used fixed plan entry without config re-read or re-probe; missing target failed and plan stayed unchanged"
        if case == "config-save":
            changed = json.loads(json.dumps(config))
            changed["features"][next(iter(changed["features"]))] = True
            with patch.object(renorm_maintenance, "activity", return_value=inactive), \
                    patch.object(renorm_maintenance, "install",
                                 side_effect=AssertionError("pure config entered installer")):
                assert renorm_manager.save_configuration(app, changed) == 0
            assert renorm_config.load(app, catalog) == catalog.normalized(changed)
            before = renorm_config.snapshot(app)
            with patch.object(renorm_maintenance, "activity", return_value=active):
                assert renorm_manager.save_configuration(app, changed) == 0
            assert renorm_config.snapshot(app) == before
            other = json.loads(json.dumps(changed))
            other["features"][next(iter(other["features"]))] = False
            with patch.object(renorm_maintenance, "activity", return_value=active):
                try:
                    renorm_manager.save_configuration(app, other)
                except RuntimeError as error:
                    assert "Close running" in str(error)
                else:
                    raise AssertionError("active runtime allowed configuration write")
            assert renorm_config.snapshot(app) == before
            assert not renorm_plan.plan_path(app).exists()
            assert not (app.RUNTIME_DATA / "dependencies.json").exists()
            return True, "CLI/Manager pure config save core is config-only, idle-gated and same-value no-op"
        raise AssertionError(case)



def observe(contract):
    if contract.check is None:
        return contract.legacy, contract.evidence
    try:
        ok, detail = contract.check()
    except Exception as error:  # noqa: BLE001 - probe error is not a product mismatch
        return "error", f"{type(error).__name__}: {error}"
    return ("conforms" if ok else "mismatch"), detail


def harness_checks():
    """Self-check isolation and owned-process cleanup used by later fault injection."""
    import signal
    import subprocess

    with isolation.isolated_environment(prefix="rt-harness-check-") as layout:
        assert layout.env["HOME"] == str(layout.home)
        assert layout.env["TMPDIR"] == str(layout.tmp)
        assert layout.run.is_dir() and layout.bin.joinpath("python3").is_symlink()
        marker = layout.tmp / "ready"
        code = (
            "import os,pathlib,time; "
            "pathlib.Path(os.environ['MARKER']).write_text(os.environ['HOME']); "
            "time.sleep(60)"
        )
        env = dict(layout.env, MARKER=str(marker))
        with isolation.owned_process(
            [sys.executable, "-B", "-c", code],
            env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as process:
            assert isolation.wait_until(marker.is_file)
            assert marker.read_text() == str(layout.home)
            pid = process.pid
            os.killpg(pid, signal.SIGKILL)
            process.wait(timeout=5)
            assert process.returncode == -signal.SIGKILL
        assert marker.is_relative_to(layout.root)
    return True, "isolated HOME/XDG/TMPDIR and owned process-group kill/reap verified"



def _upgrade_contract_probe(case):
    import unittest
    import upgrade as upgrade_tests

    methods = {
        "blocked": ("test_upgrade_blocked_by_active_runtime_before_writes",),
        "records": ("test_upgrade_maintains_broken_recorded_private_optional_regardless_of_provider_or_feature",),
        "core": ("test_upgrade_restores_missing_recorded_private_core_as_additional",),
        "optional": ("test_upgrade_does_not_restore_actively_uninstalled_optional",),
        "removed": ("test_upgrade_catalog_removal_deletes_whole_private_directory_and_record",),
        "shared": ("test_upgrade_catalog_removal_shared_only_preserves_external_software",),
        "preserve": ("test_upgrade_catalog_removal_deletes_whole_private_directory_and_record",
                     "test_upgrade_removal_refuses_unsafe_symlinked_dedicated_path"),
        "format": ("test_upgrade_format_preflight_rejects_before_any_persistent_change",),
        "rollback": ("test_failed_upgrade_rolls_back_and_interrupted_upgrade_recovers",),
        "added-core": ("test_upgrade_adds_private_core_as_additional_and_does_not_install_new_optional",),
    }[case]
    for method in methods:
        result = unittest.TestResult()
        unittest.TestSuite([upgrade_tests.UpgradeTests(method)]).run(result)
        if not result.wasSuccessful():
            detail = []
            for _test, trace in result.failures + result.errors:
                detail.append(trace.splitlines()[-1])
            raise AssertionError(f"{method}: " + "; ".join(detail))
    return True, "upgrade contract probe passed: " + ", ".join(methods)


def _manager_contract_probe(case):
    import unittest
    import manager as manager_tests

    methods = {
        "overview-both-usable": ("test_overview_no_reminder_when_both_usable",),
        "overview-only-other": ("test_overview_reminder_only_when_other_verified",),
        "overview-both-unusable": ("test_overview_no_reminder_when_both_unusable",),
        "overview-other-unverified": ("test_overview_no_reminder_for_unverified_alternative",),
        "review-optional": ("test_provider_review_optional_yellow_warning",),
        "review-core": ("test_provider_review_core_red_warning",),
        "review-both": ("test_provider_review_both_unavailable_still_warns_and_saves",),
        "lock-manager": ("test_two_managers_concurrent_apply_one_succeeds_other_reconfigures",),
        "manager-not-active": (
            "test_manager_is_not_activity_and_has_no_instance_lock",
            "test_standalone_entry_and_removed_pane_surface",
        ),
        "extra-same-plan": ("test_manager_operation_review_matches_cli_extra_installations",),
        "extra-reconfirm": ("test_review_change_invalidates_confirmation_before_commit",),
    }[case]
    for method in methods:
        result = unittest.TestResult()
        unittest.TestSuite([manager_tests.ManagerTests(method)]).run(result)
        if not result.wasSuccessful():
            detail = []
            for _test, trace in result.failures + result.errors:
                detail.append(trace.splitlines()[-1])
            raise AssertionError(f"{method}: " + "; ".join(detail))
    return True, "manager contract probe passed: " + ", ".join(methods)


def _clean_contract_probe(case):
    import unittest
    import clean as clean_tests

    methods = {
        "disposable": (
            "test_clean_removes_disposable_resources_and_keeps_runtime_state",
            "test_clean_keeps_unrecorded_symlinks_and_preserves_outside_targets",
        ),
        "ignores-intent": (
            "test_clean_only_removes_explicitly_selected_unrecorded_private_residuals",
        ),
        "blocked": (
            "test_clean_blocks_active_or_unknown_work_before_touching_resources",
            "test_clean_blocks_active_before_journal_and_install_recovery",
        ),
        "recovery": (
            "test_clean_recovers_interrupted_quarantine_and_preserves_unrecognized_isolation",
            "test_clean_recovery_refuses_symlinked_parent_and_keeps_journal",
            "test_clean_permission_failure_keeps_quarantine_for_recovery_retry",
            "test_quarantine_refuses_symlinked_parent_without_moving_outside_files",
        ),
        "review": (
            "test_reviewed_residual_selection_is_revalidated_before_commit",
        ),
    }[case]
    for method in methods:
        result = unittest.TestResult()
        unittest.TestSuite([clean_tests.CleanTests(method)]).run(result)
        if not result.wasSuccessful():
            detail = []
            for _test, trace in result.failures + result.errors:
                detail.append(trace.splitlines()[-1])
            raise AssertionError(f"{method}: " + "; ".join(detail))
    return True, "clean contract probe passed: " + ", ".join(methods)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list", action="store_true", help="print the contract decision tables"
    )
    parser.add_argument(
        "--observe",
        action="store_true",
        help="observe all contracts against legacy code",
    )
    parser.add_argument(
        "--step", type=int, action="append", help="filter contracts by owning step"
    )
    parser.add_argument("--id", action="append", help="filter by exact contract id")
    parser.add_argument("--json", type=Path, help="write full results to this path")
    args = parser.parse_args()
    _register_contracts()
    identifiers = [contract.id for contract in CONTRACTS]
    if len(identifiers) != len(set(identifiers)):
        raise RuntimeError("duplicate contract id")
    selected = [
        contract
        for contract in CONTRACTS
        if (not args.step or contract.step in args.step)
        and (not args.id or contract.id in args.id)
    ]
    if args.list:
        for contract in selected:
            print(
                f"{contract.id} [step {contract.step}; {contract.plan}] {contract.title}"
            )
            print(f"  Given:    {contract.given}")
            print(f"  Expected: {contract.expected}")
            if contract.evidence:
                print(f"  Legacy:   {contract.legacy}: {contract.evidence}")
        return 0
    records = []
    if args.observe:
        if not args.id:
            harness = {"id": "HARNESS-ISOLATION", "status": "conforms"}
            try:
                ok, detail = harness_checks()
                harness.update(status="conforms" if ok else "mismatch", detail=detail)
            except Exception as error:  # noqa: BLE001 - fixture failure is reported separately
                harness.update(
                    status="error", detail=f"{type(error).__name__}: {error}"
                )
            records.append(harness)
            print(f"{harness['status']:9} {harness['id']}: {harness.get('detail', '')}")
        counts = {}
        for contract in selected:
            legacy, detail = observe(contract)
            counts[legacy] = counts.get(legacy, 0) + 1
            records.append(
                {
                    "id": contract.id,
                    "plan": contract.plan,
                    "step": contract.step,
                    "title": contract.title,
                    "given": contract.given,
                    "expected": contract.expected,
                    "status": legacy,
                    "detail": detail,
                }
            )
            print(f"{legacy:9} step={contract.step:2} {contract.id}: {detail}")
        print(
            "SUMMARY "
            + ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
        )
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(
                json.dumps({"schema": 1, "observations": records}, indent=2) + "\n"
            )
        return 2 if counts.get("error") else 0
    required = [contract for contract in selected if contract.step in ENABLED_STEPS]
    if not required:
        print("No contracts are enabled for the selected step(s).", file=sys.stderr)
        return 2
    failures = []
    try:
        ok, detail = harness_checks()
        print(f"{'PASS' if ok else 'FAIL'} HARNESS-ISOLATION: {detail}")
        if not ok:
            failures.append(f"HARNESS-ISOLATION: {detail}")
    except Exception as error:  # noqa: BLE001 - fixture failure is reported separately
        failures.append(f"HARNESS-ISOLATION: {type(error).__name__}: {error}")
        print(f"FAIL HARNESS-ISOLATION: {type(error).__name__}: {error}")
    for contract in required:
        if contract.check is None:
            failures.append(f"{contract.id}: enabled contract has no executable check")
            continue
        status, detail = observe(contract)
        if status != "conforms":
            failures.append(f"{contract.id}: {status}: {detail}")
            print(f"FAIL {contract.id}: {detail}")
        else:
            print(f"PASS {contract.id}: {detail}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "enabled_steps": sorted(ENABLED_STEPS),
                    "required": len(required),
                    "failures": failures,
                },
                indent=2,
            )
            + "\n"
        )
    if failures:
        print(f"{len(failures)} required contract(s) failed", file=sys.stderr)
        return 1
    print(
        f"OK: {len(required)} required contract(s) passed at steps {sorted(ENABLED_STEPS)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
