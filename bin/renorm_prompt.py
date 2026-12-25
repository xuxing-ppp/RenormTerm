"""Draw RenormTerm management prompts on an opaque Zellij terminal pane."""

import _curses
import ctypes
import curses
import os
import sys

from renorm_display import ANSI, CONTROLS, clip, display_width, graphemes, tail_clip, wrap
from uniseg.graphemecluster import GCB, grapheme_cluster_break


PALETTES = {
    # Explicit xterm-256 pairs. Indices 16–255 also work in True Color clients
    # and avoid inheriting either the client's defaults or its ANSI 0–15.
    "dark": {
        "body": (255, 234), "selected": (255, 238), "search": (255, 236),
        "placeholder": (250, 236), "title": (153, 234), "border": (249, 234),
        "cursor": (234, 255), "hint": (250, 234), "key": (153, 234),
        "match": (153, 234), "selected_match": (153, 238),
        "warning": (223, 234), "selected_warning": (223, 238),
        "attached": (114, 234), "selected_attached": (114, 238),
        "detached": (223, 234), "selected_detached": (223, 238),
        "closed": (245, 234), "selected_closed": (245, 238),
        "unknown": (245, 234), "selected_unknown": (245, 238),
    },
    "light": {
        "body": (233, 255), "selected": (233, 153), "search": (233, 254),
        "placeholder": (239, 254), "title": (24, 255), "border": (241, 255),
        "cursor": (255, 233), "hint": (239, 255), "key": (24, 255),
        "match": (24, 255), "selected_match": (24, 153),
        "warning": (88, 255), "selected_warning": (88, 153),
        "attached": (28, 255), "selected_attached": (28, 153),
        "detached": (136, 255), "selected_detached": (136, 153),
        "closed": (240, 255), "selected_closed": (240, 153),
        "unknown": (240, 255), "selected_unknown": (240, 153),
    },
}
HINTS = (("↑↓", " move"), ("Enter", " choose"), ("Esc", " cancel"))
WORD_LEFT = {"kLFT3", "kLFT5"}
WORD_RIGHT = {"kRIT3", "kRIT5"}
WORD_DELETE = {"kDC3", "kDC5"}
ESCAPE = 0x600
PASTE_START, PASTE_END = 0x601, 0x602


def _define_key():
    # ncurses typically registers only the application-cursor sequences (SS3)
    # for xterm-256color. A multiplexer or SSH client can send CSI instead.
    # A built-in _curses exposes its linked ncurses symbols through the process.
    define_key = ctypes.CDLL(getattr(_curses, "__file__", None)).define_key
    define_key.argtypes = (ctypes.c_char_p, ctypes.c_int)
    define_key.restype = ctypes.c_int
    return define_key


def configure_keys():
    define_key = _define_key()
    for suffix, key in zip(b"ABCD", (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_RIGHT, curses.KEY_LEFT)):
        for prefix in (b"\x1b[", b"\x1bO"):
            define_key(prefix + bytes([suffix]), key)
    for sequence, key in (
            (b"\x1b[H", curses.KEY_HOME), (b"\x1b[F", curses.KEY_END),
            (b"\x1b[1~", curses.KEY_HOME), (b"\x1b[4~", curses.KEY_END),
            (b"\x1b[5~", curses.KEY_PPAGE), (b"\x1b[6~", curses.KEY_NPAGE),
            (b"\x1b[3~", curses.KEY_DC)):
        define_key(sequence, key)
    define_key(b"\x1b[27u", ESCAPE)
    define_key(b"\x1b[13u", curses.KEY_ENTER)
    define_key(b"\x1b[200~", PASTE_START)
    define_key(b"\x1b[201~", PASTE_END)
    for code, key in zip(range(57350, 57354), (curses.KEY_LEFT, curses.KEY_RIGHT,
                                               curses.KEY_UP, curses.KEY_DOWN)):
        define_key(f"\x1b[{code}u".encode(), key)



SGR_MOUSE = 0x603
WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 1 << 40)


def wheel_delta(event):
    return int(bool(event & WHEEL_DOWN)) - int(bool(event & curses.BUTTON4_PRESSED))


class MouseInput:
    def __init__(self, screen):
        self.screen = screen
        self.sgr = not hasattr(curses, "BUTTON5_PRESSED")
        self.event = None
        self.press = None
        if self.sgr:
            _define_key()(b"\x1b[<", SGR_MOUSE)

    def enable(self, enabled):
        self.press = None
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS if enabled and not self.sgr else 0)
        except curses.error:
            pass
        if self.sgr:
            modes = "\x1b[?1006h\x1b[?1000h" if enabled else "\x1b[?1000l\x1b[?1006l"
            sys.stdout.write(modes)
            sys.stdout.flush()

    def read(self, timeout=-1):
        self.screen.timeout(timeout)
        while True:
            key = self.screen.get_wch()
            if key != SGR_MOUSE or not self.sgr:
                return key
            self.screen.timeout(100)
            try:
                event = self._sgr_event()
            finally:
                self.screen.timeout(timeout)
            if event is not None:
                self.event = event
                return curses.KEY_MOUSE

    def getmouse(self):
        if not self.sgr:
            return curses.getmouse()
        event, self.event = self.event, None
        if event is None:
            raise curses.error("No mouse event")
        return event

    def _sgr_event(self):
        fields = ""
        try:
            for _ in range(24):
                char = self.screen.get_wch()
                if not isinstance(char, str):
                    curses.ungetch(char)
                    return None
                if char in "Mm":
                    break
                if char not in "0123456789;":
                    curses.unget_wch(char)
                    return None
                fields += char
            else:
                return None
            button, x, y = map(int, fields.split(";"))
        except (curses.error, ValueError):
            return None
        if x < 1 or y < 1:
            return None
        x, y = x - 1, y - 1
        button &= ~28  # Shift, Alt and Control are independent of the button.
        if char == "M" and button in (64, 65):
            mask = curses.BUTTON4_PRESSED if button == 64 else WHEEL_DOWN
        elif button == 0 and char == "M":
            self.press = (x, y)
            return None
        elif button == 0 and char == "m":
            pressed, self.press = self.press, None
            if pressed != (x, y):
                return None
            mask = curses.BUTTON1_CLICKED
        else:
            return None
        return 0, x, y, 0, mask


def printable_input(key):
    """Accept printable text plus joiners and extenders inside pasted clusters."""
    if not isinstance(key, str) or not key:
        return False
    if key.isprintable():
        return True
    return all(grapheme_cluster_break(char) in (GCB.EXTEND, GCB.ZWJ, GCB.PACINGMARK,
                                                 GCB.PREPEND)
               for char in key)


def read_paste(screen):
    parts = []
    while (key := screen.get_wch()) != PASTE_END:
        if printable_input(key):
            parts.append(key)
    return parts


def clean(text):
    return CONTROLS.sub(" ", ANSI.sub("", text))


def matches(query, label):
    """Retain input order and highlight case-insensitive subsequence matches."""
    indices = set()
    offset = 0
    label = label.lower()
    for char in query.strip().lower():
        offset = label.find(char, offset)
        if offset == -1:
            return None
        indices.add(offset)
        offset += 1
    return indices


class Prompt:
    def __init__(self, screen, theme, mouse=None):
        self.screen = screen
        self.mouse = mouse
        self.styles = {}
        for index, (name, pair) in enumerate(PALETTES.get(theme, PALETTES["dark"]).items(), 1):
            curses.init_pair(index, *pair)
            self.styles[name] = curses.color_pair(index)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.width = self.height = 0

    def put(self, y, x, text, role):
        if y < 0 or y >= self.height or x >= self.width:
            return
        text = clip(text, self.width - x)
        try:
            self.screen.addstr(y, x, text, self.styles[role])
        except curses.error:
            # Curses reports an error after painting the lower-right cell.
            if y != self.height - 1 or x + display_width(text) < self.width:
                raise

    def frame(self, title):
        self.height, self.width = self.screen.getmaxyx()
        self.screen.bkgdset(" ", self.styles["body"])
        self.screen.erase()
        if self.width < 4 or self.height < 4:
            return False
        self.put(0, 0, "╭" + "─" * (self.width - 2) + "╮", "border")
        self.put(0, 2, " " + clip(clean(title), max(1, self.width - 5)) + " ", "title")
        for y in range(1, self.height - 1):
            self.put(y, 0, "│", "border")
            self.put(y, self.width - 1, "│", "border")
        self.put(self.height - 1, 0, "╰" + "─" * (self.width - 2) + "╯", "border")
        return True

    def search(self, y, query, cursor):
        width = self.width - 8
        if width < 1:
            return 0
        self.put(y, 2, "[" + " " * (width + 2) + "]", "title")
        self.put(y, 3, " " * (width + 2), "search")
        x = 4
        if not query:
            self.put(y, x, clip("Type to search", width), "placeholder")
            self.put(y, 3, " ", "cursor")
            return 0
        clusters = list(graphemes(query))
        sizes = [display_width(cluster) for cluster in clusters]
        cursor_width = sum(sizes[:cursor])
        first = 0
        while cursor_width >= width:
            cursor_width -= sizes[first]
            first += 1
        for index, cluster in enumerate(clusters[first:], first):
            cells = sizes[index]
            if x + cells > width + 4:
                if index == cursor:
                    self.put(y, x, " ", "cursor")
                break
            self.put(y, x, cluster, "cursor" if index == cursor else "search")
            x += cells
        else:
            if cursor == len(clusters):
                self.put(y, x, " ", "cursor")
        return first

    def footer(self):
        gap = 2
        hints = HINTS
        if sum(display_width(key + detail) for key, detail in hints) + gap * (len(hints) - 1) > self.width - 4:
            hints = [(key, "") for key, _ in hints]
        x = 2
        for key, description in hints:
            if x + display_width(key + description) > self.width - 2:
                break
            self.put(self.height - 2, x, key, "key")
            x += display_width(key)
            self.put(self.height - 2, x, description, "hint")
            x += display_width(description) + gap

    def confirm(self, title, items, default, dangerous):
        """Render decisions without search or mouse activation."""
        options = [(value, clean(label)) for value, label in items]
        shortcuts = {value[0]: value for value, _ in options}
        if {value for value, _ in options} == {"confirm", "cancel"}:
            options = [("confirm", "Yes"), ("cancel", "No")]
            shortcuts = {"y": "confirm", "n": "cancel"}
        selected = next(index for index, (value, _) in enumerate(options) if value == default)
        detail = clean(title.removeprefix("Confirm: "))
        if self.mouse is None:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
        while True:
            self.height, self.width = self.screen.getmaxyx()
            self.screen.bkgdset(" ", self.styles["body"])
            self.screen.erase()
            width = min(64, max(1, self.width - 2))
            left = max(0, (self.width - width) // 2)
            shown = min(len(options), max(1, self.height - 1))
            offset = max(0, min(selected, len(options) - shown))
            room = max(0, self.height - shown - 1)
            lines = list(wrap(detail, width))
            if len(lines) > room and room:
                lines = lines[:room]
                lines[-1] = clip(lines[-1] + " …", width)
            lines = lines[:room]
            top = max(0, (self.height - len(lines) - shown - 1) // 2)
            for y, line in enumerate(lines, top):
                self.put(y, left, line, "warning" if dangerous else "title")
            first = top + len(lines)
            for index, (value, label) in enumerate(options[offset:offset + shown], offset):
                active = index == selected
                role = "selected" if active else "body"
                if value in dangerous:
                    role = "selected_warning" if active else "warning"
                hotkey = next(key for key, choice in shortcuts.items() if choice == value)
                self.put(first + index - offset, left, ("› " if active else "  ") + f"{label} [{hotkey}]", role)
            self.put(first + shown, left, "↑↓/Tab  Enter  Esc", "hint")
            self.screen.refresh()
            key = self.mouse.read() if self.mouse else self.screen.get_wch()
            if key == PASTE_START:
                read_paste(self.screen)
                continue
            if key in ("\x1b", "\x03", ESCAPE):
                return None
            if key in ("\n", "\r", curses.KEY_ENTER):
                return options[selected][0]
            if isinstance(key, str) and key.lower() in shortcuts:
                return shortcuts[key.lower()]
            if key in (curses.KEY_DOWN, curses.KEY_RIGHT, "\t"):
                selected = (selected + 1) % len(options)
            elif key in (curses.KEY_UP, curses.KEY_LEFT, curses.KEY_BTAB):
                selected = (selected - 1) % len(options)
            elif key == curses.KEY_MOUSE:
                try:
                    _, x, y, _, event = self.mouse.getmouse() if self.mouse else curses.getmouse()
                except curses.error:
                    continue
                if (event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED)
                        and left <= x < left + width and first <= y < first + shown):
                    selected = offset + y - first

    def choose(self, title, items):
        project = bool(items) and all(len(item) == 5 for item in items)
        if project:
            entries = [(value, clean(path), clean(status), clean(tasks), clean(full))
                       for value, path, status, tasks, full in items]
        else:
            entries = [(value, clean(label), "", "", clean(label)) for value, label in items]
        query = Search()
        selected = offset = 0
        if self.mouse is None:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
        search_y, list_y = 1, 2
        while True:
            can_draw = self.frame(title)
            visible = []
            for entry in entries:
                searchable = " ".join(filter(None, (entry[4], entry[1], entry[2], entry[3])))
                if matches(query.text, searchable) is not None:
                    visible.append(entry)
            item_y = list_y + 1 if project else list_y
            page = max(1, self.height - item_y - 2)
            selected = max(0, min(selected, len(visible) - 1))
            offset = max(0, min(selected, max(selected - page + 1, min(offset, len(visible) - page))))
            search_offset = 0
            if can_draw:
                search_offset = self.search(search_y, query.text, query.cursor)
                if not visible:
                    self.put(item_y, 2, clip("No matches" if query.text else "Nothing to choose from",
                                             max(1, self.width - 4)), "hint")
                if project:
                    status_width = max(max((display_width(entry[2]) for entry in entries), default=0),
                                       display_width("STATUS"))
                    status_width = min(status_width, max(0, self.width - 6))
                    status_x = self.width - 1 - status_width
                    path_width = max(0, status_x - 2 - 5)
                    tasks_width = max((display_width(entry[3]) for entry in entries), default=0)
                    show_tasks = bool(tasks_width) and path_width - tasks_width - 2 >= 16
                    if show_tasks:
                        path_width -= tasks_width + 2
                    else:
                        tasks_width = 0
                    if path_width:
                        self.put(list_y, 5, clip("PROJECT PATH", path_width), "hint")
                    if status_width:
                        heading = clip("STATUS", status_width)
                        self.put(list_y, self.width - 1 - display_width(heading), heading, "hint")
                for y, entry in enumerate(visible[offset:offset + page], item_y):
                    active = y - item_y + offset == selected
                    normal = "selected" if active else "body"
                    accent = "selected_match" if active else "match"
                    self.put(y, 1, " " * (self.width - 2), normal)
                    self.put(y, 2, "›" if active else " ", normal)
                    if project:
                        label = entry[1]
                        shown = tail_clip(label, path_width)
                        indices = matches(query.text, shown) or set()
                        x, position = 5, 0
                        for cluster in graphemes(shown):
                            highlighted = position in indices
                            self.put(y, x, cluster, accent if highlighted else normal)
                            position += len(cluster)
                            x += display_width(cluster)
                        if tasks_width and entry[3]:
                            tasks = clip(entry[3], tasks_width)
                            self.put(y, status_x - 2 - tasks_width, tasks, normal)
                        if status_width:
                            status = clip(entry[2], status_width)
                            base = {"Attached": "attached", "Detached": "detached",
                                    "Closed": "closed"}.get(entry[2], "unknown")
                            role = ("selected_" if active else "") + base
                            self.put(y, self.width - 1 - display_width(status), status, role)
                        continue
                    shown = clip(entry[1], max(1, self.width - 6))
                    indices = matches(query.text, shown) or set()
                    x = 5
                    position = 0
                    for cluster in graphemes(shown):
                        highlighted = position in indices
                        self.put(y, x, cluster, accent if highlighted else normal)
                        position += len(cluster)
                        x += display_width(cluster)
                self.footer()
            self.screen.refresh()
            key = self.mouse.read() if self.mouse else self.screen.get_wch()
            if key == PASTE_START:
                for char in read_paste(self.screen):
                    query.edit(char)
                selected = offset = 0
                continue
            if key in ("\x1b", "\x03", ESCAPE):
                return None
            if key in ("\n", "\r", curses.KEY_ENTER) and visible and can_draw:
                return visible[selected][0]
            movement = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page}
            if key == curses.KEY_MOUSE:
                try:
                    _, x, y, _, event = self.mouse.getmouse() if self.mouse else curses.getmouse()
                except curses.error:
                    continue
                if event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    if item_y <= y < min(self.height - 2, item_y + len(visible) - offset) and 1 <= x < self.width - 1:
                        selected = offset + y - item_y
                    if y == search_y and 4 <= x < self.width - 2:
                        query.position(search_offset, x - 4)
                else:
                    selected += wheel_delta(event)
            elif key in movement:
                selected += movement[key]
            elif query.edit(key):
                selected = offset = 0


class Search:
    def __init__(self):
        self.text = ""
        self.cursor = 0
        self.undo = []
        self.redo = []
        self.inserting = False

    def position(self, first, cells):
        self.inserting = False
        self.cursor = first
        for cluster in list(graphemes(self.text))[first:]:
            cells -= display_width(cluster)
            if cells < 0:
                break
            self.cursor += 1

    def edit(self, key):
        before = (self.text, self.cursor)
        clusters = list(graphemes(self.text))
        i = self.cursor

        def word(direction):
            j = i
            backwards = direction < 0
            adjacent = lambda: j - 1 if backwards else j
            for whitespace in (backwards, not backwards):
                while 0 <= adjacent() < len(clusters) and clusters[adjacent()].isspace() == whitespace:
                    j += direction
            return j

        name = curses.keyname(key).decode() if isinstance(key, int) and key > 255 else ""
        if key in ("\x1a", "\x19"):
            source, target = (self.undo, self.redo) if key == "\x1a" else (self.redo, self.undo)
            if source:
                target.append(before)
                self.text, self.cursor = source.pop()
                self.inserting = False
            return self.text != before[0]
        inserting = printable_input(key)
        if key in ("\x1b", "\x03"):
            clusters, i = [], 0
        elif key in ("\x01", curses.KEY_HOME):
            i = 0
        elif key in ("\x05", curses.KEY_END):
            i = len(clusters)
        elif key == curses.KEY_LEFT or name in WORD_LEFT:
            i = word(-1) if name in WORD_LEFT else max(0, i - 1)
        elif key == curses.KEY_RIGHT or name in WORD_RIGHT:
            i = word(1) if name in WORD_RIGHT else min(len(clusters), i + 1)
        elif key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            start = max(0, i - 1)
            del clusters[start:i]
            i = start
        elif key == curses.KEY_DC or name in WORD_DELETE:
            del clusters[i:word(1) if name in WORD_DELETE else i + 1]
        elif inserting:
            clusters.insert(i, key)
            i += 1
        else:
            return False
        self.text = "".join(clusters)
        self.cursor = len(list(graphemes("".join(clusters[:i]))))
        was_inserting, self.inserting = self.inserting, inserting
        if self.text == before[0]:
            return False
        if not (was_inserting and inserting):
            self.undo.append(before)
            if len(self.undo) > 100:
                self.undo.pop(0)
        self.redo.clear()
        return True


def terminal_ui(draw):
    # The helper draws into Zellij's 256-color emulator. With the outer
    # xterm-direct entry, ncurses would interpret palette indices as RGB ints.
    os.environ["TERM"] = "xterm-256color"
    def configured(screen):
        configure_keys()
        sys.stdout.write("\x1b[?2004h")
        sys.stdout.flush()
        try:
            return draw(screen)
        finally:
            sys.stdout.write("\x1b[?2004l")
            sys.stdout.flush()

    return curses.wrapper(configured)
