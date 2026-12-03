"""Terminal presentation for RenormTerm's list commands."""

import ctypes
from renorm_platform import utf8proc
import curses
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
import sys
import textwrap

# CSI, OSC (including hyperlinks), other terminal strings, and single escapes.
ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b[P^_X]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c)"
    r"|\x1b[ -/]*[0-~]"
)
CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
MISSING = "—"

# Explicit foreground/background pairs keep status labels legible on either theme.
# RGB equivalents of these xterm palette entries are used on True Color terminals.
STATUS = {"Attached": 23, "Detached": 24, "Closed": 238, "Stopped": 238, MISSING: 238}


@lru_cache(maxsize=1)
def unicode_width():
    # Ubuntu's Neovim already ships with utf8proc. Use the same Unicode data
    # for grapheme boundaries and the component widths used for display.
    library = ctypes.CDLL(utf8proc())
    library.utf8proc_grapheme_break_stateful.argtypes = (
        ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(ctypes.c_int32),
    )
    library.utf8proc_grapheme_break_stateful.restype = ctypes.c_bool
    library.utf8proc_charwidth.argtypes = (ctypes.c_int32,)
    library.utf8proc_charwidth.restype = ctypes.c_int
    return library


def graphemes(value):
    if not value:
        return
    library = unicode_width()
    state = ctypes.c_int32()
    start = 0
    previous = ord(value[0])
    for end, char in enumerate(value[1:], 1):
        current = ord(char)
        if library.utf8proc_grapheme_break_stateful(previous, current, ctypes.byref(state)):
            yield value[start:end]
            start = end
        previous = current
    yield value[start:]


@lru_cache(maxsize=1024)
def cluster_width(cluster):
    charwidth = unicode_width().utf8proc_charwidth
    # Joined emoji and decomposed characters occupy a single glyph's cells.
    if "\ufe0f" in cluster or "\u20e3" in cluster or 0x1F1E6 <= ord(cluster[0]) <= 0x1F1FF:
        return 2
    return max(charwidth(ord(char)) for char in cluster)


def display_width(value):
    return sum(map(cluster_width, graphemes(value)))


def clip(value, width):
    if display_width(value) <= width:
        return value
    result = []
    remaining = width - 1
    for cluster in graphemes(value):
        remaining -= cluster_width(cluster)
        if remaining < 0:
            break
        result.append(cluster)
    return "".join(result) + "…"


def tail_clip(value, width):
    """Keep the end of a value, which carries the project name."""
    if width <= 0:
        return ""
    if display_width(value) <= width:
        return value
    if width == 1:
        return "…"
    result = []
    remaining = width - 1
    for cluster in reversed(list(graphemes(value))):
        cells = cluster_width(cluster)
        if cells > remaining:
            break
        result.append(cluster)
        remaining -= cells
    return "…" + "".join(reversed(result))


def wrap(value, width):
    line = []
    used = 0
    for cluster in graphemes(value):
        cells = cluster_width(cluster)
        if used + cells > width:
            if line:
                yield "".join(line)
            line, used = [], 0
        line.append(cluster if cells <= width else "…")
        used += min(cells, width)
    yield "".join(line)


def rgb(index):
    if index >= 232:
        level = 8 + (index - 232) * 10
        return f"{level};{level};{level}"
    red, rest = divmod(index - 16, 36)
    green, blue = divmod(rest, 6)
    return ";".join(str(level * 40 + 55 if level else 0) for level in (red, green, blue))


@lru_cache(maxsize=8)
def color_depth(term, colorterm):
    if colorterm.lower() in ("truecolor", "24bit") or term.endswith("-direct"):
        return 24
    if "256color" in term:
        return 8
    try:
        curses.setupterm(term=term, fd=sys.stdout.fileno())
        colors = curses.tigetnum("colors")
        return 24 if colors >= 1 << 24 else 8 if colors >= 256 else 0
    except (curses.error, OSError, ValueError):
        return 0


def style(value, *, bold=False, status=None):
    term = os.environ.get("TERM", "")
    if not sys.stdout.isatty() or term in ("", "dumb") or "NO_COLOR" in os.environ:
        return value
    color = STATUS.get(status)
    depth = color_depth(term, os.environ.get("COLORTERM", "")) if color is not None else 0
    if depth:
        foreground, background = (
            (f"38;2;{rgb(255)}", f"48;2;{rgb(color)}") if depth == 24
            else ("38;5;255", f"48;5;{color}")
        )
        return f"\x1b[{foreground};{background}m{value}\x1b[0m"
    return f"\x1b[1m{value}\x1b[0m" if bold else value


def terminal_width():
    columns = os.environ.get("COLUMNS", "")
    if columns.isdecimal() and 0 < int(columns):
        return int(columns)
    try:
        return os.get_terminal_size(sys.stdout.fileno()).columns or None
    except (OSError, ValueError):
        return None


def pretty_path(value):
    home = str(Path.home())
    if value == home:
        return "~"
    prefix = home.rstrip("/") + "/"
    return "~/" + value[len(prefix):] if value.startswith(prefix) else value


@dataclass(frozen=True)
class Column:
    key: str
    title: str
    numeric: bool = False
    status: bool = False
    minimum: int = 0

    def value(self, row):
        value = row.get(self.key)
        if value is None or value == "":
            return MISSING
        text = CONTROLS.sub(" ", ANSI.sub("", str(value)))
        if not text or ((self.numeric or self.status) and text == "Unknown"):
            return MISSING
        return pretty_path(text) if self.key == "path" else text

    def paint(self, value):
        return style(value, status=value) if self.status else value


def table(columns, rows, width):
    values = [[column.value(row) for column in columns] for row in rows]
    widths = [max(display_width(value) for value in (column.title, *cells))
              for column, cells in zip(columns, zip(*values) if values else [()] * len(columns))]
    total = sum(widths) + 2 * (len(columns) - 1)
    excess = max(0, total - width) if width is not None else 0
    # Give space back from the project path first, then from the display name.
    for index in reversed(range(len(columns))):
        column = columns[index]
        if column.minimum:
            cut = min(excess, max(0, widths[index] - max(column.minimum, display_width(column.title))))
            widths[index] -= cut
            excess -= cut
    if excess:
        compact(columns, values, width)
        return

    def line(cells, header=False):
        fields = []
        for column, cell, space in zip(columns, cells, widths):
            value = clip(cell, space)
            padding = " " * (space - display_width(value))
            painted = style(value, bold=True) if header else column.paint(value)
            fields.append(padding + painted if column.numeric else painted + padding)
        return "  ".join(fields).rstrip()

    print(line([column.title for column in columns], header=True))
    print("  ".join("─" * space for space in widths))
    for cells in values:
        print(line(cells))
    if not values:
        print(MISSING)


def compact(columns, values, width):
    if not values:
        print(MISSING)
    label_width = max(display_width(column.title) for column in columns)
    usable = width - label_width - 2
    numeric_width = min(usable, max(
        (display_width(value) for row in values for column, value in zip(columns, row) if column.numeric),
        default=0,
    ))
    for index, row in enumerate(values):
        if index:
            print()
        for column, value in zip(columns, row):
            if usable < 8 or (column.key == "id" and display_width(value) > usable):
                print(clip(column.title, width))
                for part in wrap(value, width):
                    print(column.paint(part))
                continue
            label = column.title.ljust(label_width) + "  "
            for part in wrap(value, usable):
                padding = " " * (numeric_width - display_width(part)) if column.numeric else ""
                print(label + padding + column.paint(part))
                label = " " * (label_width + 2)


def listing(parser, default=None):
    parser.add_argument("--format", choices=("table", "tsv"),
                        default=default,
                        help="output format (default: table on a terminal, TSV when redirected)")


def use_table(options):
    return options.format == "table" or (options.format is None and sys.stdout.isatty())


def tsv(header, keys, rows):
    print(header)
    for row in rows:
        print(*(ANSI.sub("", str(row[key])) for key in keys), sep="\t")

