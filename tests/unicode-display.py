#!/usr/bin/env python3
"""Self-contained Unicode display, truncation and editing checks."""

import contextlib
import io
import json
import os
from pathlib import Path
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time
import unittest
from types import SimpleNamespace

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

import renorm_deps
import renorm_display as display
import renorm_platform
from renorm_display import clip, cluster_width, display_width, graphemes, tail_clip, wrap
from renorm_prompt import Search


# Grapheme clusters and their expected cell widths. These extend the frozen
# baseline with scripts and sequences that exercise every accepted border.
SAMPLES = {
    "chinese": ("中文abc", ["中", "文", "a", "b", "c"], [2, 2, 1, 1, 1]),
    "combining": ("e\u0301x", ["e\u0301", "x"], [1, 1]),
    "double_combining": ("a\u0301\u0302z", ["a\u0301\u0302", "z"], [1, 1]),
    "variation15": ("\u2764\ufe0e", ["\u2764\ufe0e"], [1]),
    "variation16": ("\u2764\ufe0f", ["\u2764\ufe0f"], [2]),
    "emoji_modifier": ("\U0001f469\U0001f3fd", ["\U0001f469\U0001f3fd"], [2]),
    "zwj_profession": ("\U0001f469\U0001f3fd\u200d\U0001f680", ["\U0001f469\U0001f3fd\u200d\U0001f680"], [2]),
    "family": (
        "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466",
        ["\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466"],
        [2],
    ),
    "keycap": ("1\ufe0f\u20e3", ["1\ufe0f\u20e3"], [2]),
    "keycap_no_vs": ("1\u20e3", ["1\u20e3"], [1]),
    "variation15_wide": ("\u231a\ufe0e", ["\u231a\ufe0e"], [1]),
    "flag": ("\U0001f1e8\U0001f1f3", ["\U0001f1e8\U0001f1f3"], [2]),
    "two_flags": (
        "\U0001f1e8\U0001f1f3\U0001f1fa\U0001f1f8",
        ["\U0001f1e8\U0001f1f3", "\U0001f1fa\U0001f1f8"],
        [2, 2],
    ),
    "subdivision_flag": (
        "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
        ["\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"],
        [2],
    ),
    "devanagari_conjunct": ("\u0915\u094d\u0937", ["\u0915\u094d\u0937"], [2]),
    "thai": ("\u0e01\u0e33", ["\u0e01\u0e33"], [2]),
    "hangul_jamo": ("\u1100\u1161", ["\u1100\u1161"], [2]),
    "controls": ("A\tB\nC\x7f", ["A", "\t", "B", "\n", "C", "\x7f"], [1, 0, 1, 0, 1, 0]),
    "zero_width": ("a\u200bb", ["a", "\u200b", "b"], [1, 0, 1]),
    "soft_hyphen": ("\xad", ["\xad"], [1]),
    "ambiguous": ("\u00b7\u03a9\u00a7", ["\u00b7", "\u03a9", "\u00a7"], [1, 1, 1]),
    "crlf": ("\r\n", ["\r\n"], [0]),
}


def _prefixes(clusters):
    result = {""}
    current = ""
    for cluster in clusters:
        current += cluster
        result.add(current)
    return result


def _suffixes(clusters):
    result = {""}
    current = ""
    for cluster in reversed(clusters):
        current = cluster + current
        result.add(current)
    return result


class GraphemeAndWidthTests(unittest.TestCase):
    @staticmethod
    def expected_record():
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

    def test_expected_graphemes_and_widths(self):
        for name, (text, expected_clusters, expected_widths) in SAMPLES.items():
            with self.subTest(name=name):
                clusters = list(graphemes(text))
                self.assertEqual(clusters, expected_clusters)
                self.assertEqual([cluster_width(cluster) for cluster in clusters],
                                 expected_widths)
                self.assertEqual(display_width(text), sum(expected_widths))
                self.assertEqual("".join(clusters), text)

    def test_empty_value_has_no_clusters_and_zero_width(self):
        self.assertEqual(list(graphemes("")), [])
        self.assertEqual(display_width(""), 0)

    def test_wcwidth_cluster_rules_replace_manual_overrides(self):
        self.assertEqual(cluster_width("\ufe0f"), 0)
        self.assertEqual(cluster_width("\u20e3"), 0)
        self.assertEqual(display_width("a\ufe0f"), 1)
        self.assertEqual(display_width("a\u20e3"), 1)
        self.assertEqual(display_width("\u231a\ufe0e"), 1)

    def test_historical_display_baseline_with_step2_corrections(self):
        record = self.expected_record()
        for name, expected in record["samples"].items():
            text = expected["text"]
            clusters = list(graphemes(text))
            self.assertEqual(clusters, expected["graphemes"], name)
            self.assertEqual([cluster_width(cluster) for cluster in clusters],
                             expected["cluster_widths"], name)
            self.assertEqual(display_width(text), expected["display_width"], name)
        for name, widths in record["clip_wrap"].items():
            text = record["samples"][name]["text"]
            for width_text, expected in widths.items():
                width = int(width_text)
                self.assertEqual(clip(text, width), expected["clip"], (name, width))
                self.assertEqual(tail_clip(text, width), expected["tail_clip"],
                                 (name, width))
                self.assertEqual(list(wrap(text, width)), expected["wrap"],
                                 (name, width))
        columns = [
            display.Column("name", "Project", minimum=5),
            display.Column("path", "Path", minimum=8),
            display.Column("status", "Status", status=True, minimum=4),
            display.Column("note", "Note", minimum=4),
        ]
        rows = [
            {"name": "中文项目", "path": "/data/项目/长名称", "status": "Attached",
             "note": "e\u0301 👩🏽‍💻"},
            {"name": "ascii", "path": "/data/tmp/demo", "status": "Closed",
             "note": "1️⃣ 🇨🇳"},
            {"name": "empty", "path": None, "status": "", "note": "a\u0301\tb\nc" * 5},
        ]
        for width, expected in record["tables"].items():
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                if width == "empty":
                    display.table(columns, [], 80)
                else:
                    display.table(columns, rows, int(width))
            self.assertEqual(output.getvalue().splitlines(), expected, width)


class ContainmentTests(unittest.TestCase):
    def values(self):
        return [value[0] for value in SAMPLES.values()] + [
            "中文 e\u0301 👩🏽‍💻 1️⃣ 🇨🇳",
            "a\u200bb\u0301\u0302c",
            "क्षक्ष",
            "🇨🇳🇺🇸🇯🇵",
            "x\t\t👩🏽‍🚀\n",
        ]

    def test_clip_and_tail_clip_never_split_or_overflow(self):
        for text in self.values():
            clusters = list(graphemes(text))
            prefixes = _prefixes(clusters)
            suffixes = _suffixes(clusters)
            width_total = display_width(text)
            for width in range(0, max(4, width_total + 3)):
                with self.subTest(text=text, width=width):
                    clipped = clip(text, width)
                    if width <= 0:
                        self.assertEqual(clipped, "")
                    else:
                        self.assertLessEqual(display_width(clipped), width)
                        if width_total <= width:
                            self.assertEqual(clipped, text)
                        else:
                            self.assertTrue(clipped.endswith("…"))
                            self.assertIn(clipped[:-1], prefixes)
                    tail = tail_clip(text, width)
                    if width <= 0:
                        self.assertEqual(tail, "")
                    else:
                        self.assertLessEqual(display_width(tail), width)
                        if width_total <= width:
                            self.assertEqual(tail, text)
                        else:
                            self.assertTrue(tail.startswith("…"))
                            self.assertIn(tail[1:], suffixes)

    def test_wrap_keeps_whole_clusters_within_width(self):
        for text in self.values():
            clusters = list(graphemes(text))
            for width in range(0, max(4, display_width(text) + 3)):
                with self.subTest(text=text, width=width):
                    lines = list(wrap(text, width))
                    if width <= 0:
                        self.assertEqual(lines, [""])
                        continue
                    for line in lines:
                        self.assertLessEqual(display_width(line), width)
                    expected = [
                        cluster if cluster_width(cluster) <= width else "…"
                        for cluster in clusters
                    ]
                    actual = [
                        cluster for line in lines for cluster in graphemes(line)
                    ]
                    self.assertEqual(actual, expected)

    def test_table_and_compact_layout_respect_target_width(self):
        columns = [
            display.Column("name", "Project", minimum=5),
            display.Column("path", "Path", minimum=8),
            display.Column("status", "Status", status=True, minimum=4),
            display.Column("note", "Note", minimum=4),
        ]
        rows = [
            {"name": "中文项目", "path": "/data/项目/长名称", "status": "Attached",
             "note": "e\u0301 👩🏽‍💻"},
            {"name": "ascii", "path": "/data/tmp/demo", "status": "Closed",
             "note": "1️⃣ 🇨🇳"},
            {"name": "empty", "path": None, "status": "",
             "note": "a\u0301\tb\nc" * 5},
        ]
        for width in (24, 36, 48, 80, 120):
            for selected in (rows, []):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    display.table(columns, selected, width)
                lines = output.getvalue().splitlines()
                self.assertTrue(lines)
                for line in lines:
                    self.assertLessEqual(display_width(line), width, (width, line))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            display.table(columns, rows, 120)
        rendered = output.getvalue()
        self.assertIn("中文项目", rendered)
        self.assertIn("e\u0301 👩🏽‍💻", rendered)
        self.assertIn("1️⃣ 🇨🇳", rendered)


class EditingTests(unittest.TestCase):
    def test_search_edits_and_positions_by_grapheme_cluster(self):
        text = "e\u0301👩🏽‍💻🇨🇳1️⃣中"
        expected_clusters = ["e\u0301", "👩🏽‍💻", "🇨🇳", "1️⃣", "中"]
        self.assertEqual(list(graphemes(text)), expected_clusters)
        search = Search()
        for char in text:
            self.assertTrue(search.edit(char))
        self.assertEqual(search.text, text)
        self.assertEqual(search.cursor, len(expected_clusters))
        for count in range(len(expected_clusters) - 1, 0, -1):
            self.assertTrue(search.edit("\x7f"))
            remaining = "".join(expected_clusters[:count])
            self.assertEqual(search.text, remaining)
            self.assertEqual(search.cursor, len(expected_clusters[:count]))
        self.assertTrue(search.edit("\x7f"))
        self.assertEqual(search.text, "")
        self.assertEqual(search.cursor, 0)

        search.text = "a中👩🏽‍💻e\u0301🇨🇳"
        search.cursor = 0
        widths = [cluster_width(cluster) for cluster in graphemes(search.text)]
        self.assertEqual(widths, [1, 2, 2, 1, 2])
        for cells, expected_cursor in ((0, 0), (1, 1), (2, 1), (3, 2), (5, 3),
                                       (6, 4), (8, 5)):
            search.position(0, cells)
            self.assertEqual(search.cursor, expected_cursor, cells)

    def test_paste_keeps_cluster_joiners_and_drops_controls(self):
        from renorm_prompt import PASTE_END, printable_input, read_paste

        values = ["👩", "\U0001f3fd", "\u200d", "\U0001f4bb", "\U0001f3f4",
                  "\U000e0067", "\U000e007f", "\t", "\n", "\x1b", "中", PASTE_END]
        screen = SimpleNamespace(get_wch=lambda: values.pop(0))
        self.assertEqual("".join(read_paste(screen)),
                         "👩\U0001f3fd\u200d\U0001f4bb\U0001f3f4\U000e0067\U000e007f中")
        self.assertTrue(printable_input("\u200d"))
        self.assertTrue(printable_input("\U000e0067"))
        self.assertFalse(printable_input("\n"))

    def test_search_home_end_and_undo_keep_cluster_boundaries(self):
        search = Search()
        for char in "a👩🏽‍💻中":
            search.edit(char)
        self.assertEqual(search.cursor, 3)
        search.edit("\x01")
        self.assertEqual(search.cursor, 0)
        search.edit("\x05")
        self.assertEqual(search.cursor, 3)
        self.assertTrue(search.edit("\x7f"))
        self.assertEqual(search.text, "a👩🏽‍💻")
        self.assertTrue(search.edit("\x1a"))
        self.assertEqual(search.text, "a👩🏽‍💻中")
        self.assertTrue(search.edit("\x19"))
        self.assertEqual(search.text, "a👩🏽‍💻")


class SelfContainedTests(unittest.TestCase):
    def test_licenses_versions_and_release_manifest(self):
        import wcwidth

        self.assertEqual(wcwidth.__version__, "0.9.6")
        self.assertTrue(hasattr(wcwidth, "iter_graphemes"))
        self.assertTrue(hasattr(wcwidth, "width"))
        path = Path(wcwidth.__file__).resolve()
        self.assertTrue(path.is_relative_to(ROOT / "bin/vendor"), path)
        vendor = ROOT / "bin/vendor"
        self.assertFalse((vendor / "uniseg").exists())
        wcwidth_license = (vendor / "wcwidth/LICENSE").read_text()
        self.assertIn("Jeff Quast", wcwidth_license)
        self.assertIn("Markus Kuhn", wcwidth_license)
        self.assertIn("UNICODE LICENSE V3", (vendor / "UNICODE-LICENSE.txt").read_text())
        readme = (vendor / "README.md").read_text()
        self.assertIn("wcwidth-0.9.6-py3-none-any.whl", readme)
        self.assertNotIn("uniseg", readme.lower())
        listed = set((ROOT / "scripts/release-files.txt").read_text().splitlines())
        for path in vendor.rglob("*"):
            if not path.is_file() or path.name == ".DS_Store" or "__pycache__" in path.parts:
                continue
            relative = path.relative_to(ROOT).as_posix()
            self.assertIn(relative, listed)
        for required in ("bin/vendor/README.md", "bin/vendor/UNICODE-LICENSE.txt",
                         "bin/vendor/wcwidth/LICENSE"):
            self.assertIn(required, listed)
        self.assertFalse(any("uniseg" in entry for entry in listed))

    def test_display_imports_only_stdlib_and_vendored_data(self):
        script = r"""
import builtins
import socket
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
real_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name == "ctypes" or name.startswith("ctypes."):
        raise AssertionError("display attempted to import ctypes")
    return real_import(name, *args, **kwargs)
builtins.__import__ = guarded_import

def no_network(*_args, **_kwargs):
    raise AssertionError("display attempted network access")
socket.socket = no_network

sys.path.insert(0, str(root / "bin"))
import renorm_display as display
assert Path(display.__file__).resolve().is_relative_to(root)
path = Path(sys.modules["wcwidth"].__file__).resolve()
assert path.is_relative_to(root / "bin/vendor"), path
assert "uniseg" not in sys.modules
assert sys.modules["wcwidth"].__version__ == "0.9.6"
assert "ctypes" not in sys.modules
assert display.display_width("中文e\u0301👩🏽‍💻1️⃣🇨🇳") == 11
assert list(display.graphemes("👨‍👩‍👧‍👦🇨🇳1️⃣")) == [
    "👨‍👩‍👧‍👦", "🇨🇳", "1️⃣"
]
print("SELF-CONTAINED OK")
"""
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "LC_ALL": os.environ.get("LC_ALL", ""),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-c", script, str(ROOT)],
            capture_output=True, text=True, timeout=30, env=env, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("SELF-CONTAINED OK", result.stdout)

    def test_removed_display_dependencies_are_absent(self):
        self.assertFalse(hasattr(renorm_platform, "utf8proc"))
        for removed in ("utf8proc", "uniseg"):
            for relative in (
                "bin/renorm_display.py",
                "bin/renorm_prompt.py",
                "bin/renorm_platform.py",
                "bin/renorm_deps.py",
                "deps/apt.txt",
                "docs/development.md",
                "docs/installation.md",
                ".github/workflows/platform.yml",
                ".github/workflows/release.yml",
                "THIRD_PARTY_NOTICES.md",
                "bin/vendor/README.md",
            ):
                self.assertNotIn(
                    removed, (ROOT / relative).read_text().lower(), relative
                )
            self.assertNotIn(
                removed, (ROOT / "scripts/release-files.txt").read_text().lower()
            )

    def test_dependencies_do_not_declare_display_system_library(self):
        app = SimpleNamespace(
            ROOT=ROOT,
            HOME=ROOT / "home",
            STATE=ROOT / "state",
            RUNTIME_DATA=ROOT / "runtime",
            CONFIG=ROOT / "config",
            DATA=ROOT / "data",
            CACHE=ROOT / "cache",
            ENTRY=ROOT / "home/.local/bin/renorm",
            Manager=SimpleNamespace(read_json=lambda path: None),
        )
        deps = renorm_deps.Dependencies(app)
        self.assertEqual(deps.libraries, {})
        self.assertNotIn("utf8proc", deps.brew)
        self.assertNotIn("libutf8proc3", deps.packages)


def _utf8_locale():
    try:
        available = set(subprocess.run(
            ["locale", "-a"], capture_output=True, text=True, timeout=5, check=False
        ).stdout.splitlines())
    except (OSError, subprocess.SubprocessError):
        available = set()
    for candidate in ("C.UTF-8", "C.utf8", "en_US.UTF-8", "en_US.utf8", "UTF-8"):
        if candidate in available:
            return candidate
    return os.environ.get("LC_ALL") or os.environ.get("LANG") or "C.UTF-8"


class RealTerminalTests(unittest.TestCase):
    def test_curses_prompt_renders_and_edits_unicode_in_a_pty(self):
        script = r"""
import curses
import sys
sys.path.insert(0, sys.argv[1])
from renorm_prompt import Prompt

def run(screen):
    prompt = Prompt(screen, "dark")
    prompt.frame("Unicode")
    prompt.put(1, 0, "中文 e\u0301 👩🏽‍💻 1️⃣ 🇨🇳", "body")
    screen.refresh()
    sys.stdout.write("READY\n")
    sys.stdout.flush()
    return prompt.choose("Unicode", [
        ("a", "~/中文/👩🏽‍💻项目", "Attached", "", "")
    ])

print("RESULT=" + repr(curses.wrapper(run)))
"""
        locale = _utf8_locale()
        env = dict(os.environ)
        env.update({"TERM": "xterm-256color", "LC_ALL": locale, "LANG": locale})
        master, slave = pty.openpty()
        import fcntl
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 16, 60, 0, 0))
        process = subprocess.Popen(
            [sys.executable, "-B", "-S", "-c", script, str(ROOT / "bin")],
            stdin=slave, stdout=slave, stderr=slave, env=env,
            start_new_session=True, close_fds=True,
        )
        os.close(slave)
        output = bytearray()

        def pump(timeout):
            ready, _, _ = select.select([master], [], [], timeout)
            if not ready:
                return False
            try:
                chunk = os.read(master, 8192)
            except OSError:
                return False
            if not chunk:
                return False
            output.extend(chunk)
            return True

        try:
            deadline = time.monotonic() + 8
            while b"READY" not in output and time.monotonic() < deadline:
                if not pump(0.05) and process.poll() is not None:
                    break
            self.assertIn(b"READY", bytes(output), bytes(output[-2000:]))
            os.write(master, "👩🏽‍💻".encode() + b"\x7f" + "中".encode() + b"\r")
            deadline = time.monotonic() + 8
            while process.poll() is None and time.monotonic() < deadline:
                pump(0.05)
            while pump(0.05):
                pass
            self.assertIsNotNone(process.poll(), bytes(output[-2000:]))
            self.assertEqual(process.wait(timeout=2), 0, bytes(output[-2000:]))
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            os.close(master)
        self.assertIn(b"RESULT='a'", bytes(output), bytes(output[-2000:]))


if __name__ == "__main__":
    unittest.main()
