"""Generate RenormTerm's Zellij bindings from the shared shortcut registry."""

import json

MODES = {
    "": "Pane", "t": "Tab", "l": "EnterSearch", "b": "RenameTab", "w": "Session",
    "c": "Move", "f": "Tmux", "g": "Search", "p": "Scroll",
}
DIRECTIONS = {"left": "Left", "down": "Down", "up": "Up", "right": "Right"}
PROJECT = {"folder", "recent", "close"}
HELPER_KEYS = {"left": "F5", "down": "F6", "up": "F7", "right": "F10", "popup": "F9", "zoom": "F11"}
# Dedicated hand-off keys. They are no-ops outside the Layout submenu so a
# delayed manager response cannot reach the focused application.
HANDOFF_APPROVE = "Ctrl F12"
HANDOFF_CANCEL = "Ctrl Alt F12"
# Native Zellij Resize mode. The Layout submenu lives in EnterSearch so this
# mode can keep Zellij's own directional resize keys.
RESIZE_KEYS = {
    "h": ("Increase", "Left"), "j": ("Increase", "Down"),
    "k": ("Increase", "Up"), "l": ("Increase", "Right"),
    "H": ("Decrease", "Left"), "J": ("Decrease", "Down"),
    "K": ("Decrease", "Up"), "L": ("Decrease", "Right"),
}
MOVE_KEYS = {"w": "Up", "a": "Left", "s": "Down", "d": "Right"}


def registry(root):
    return json.loads((root / "config/shortcuts.json").read_text())


def hints(data, graphics=False):
    root = [f"{key}  {label}" for key, label in data["groups"].items()
            if not graphics or key in ("l", "w")]
    result = {MODES[""]: root}
    for seq, action, label, *metadata in data["actions"]:
        if graphics and action not in {*DIRECTIONS, "zoom_outer", "close"}:
            continue
        keys = seq.split()
        condition = metadata[0] if metadata else None
        aliases = metadata[1] if len(metadata) > 1 else []
        displayed_keys = "/".join([keys[-1], *(alias.split()[-1] for alias in aliases)])
        result.setdefault(MODES[keys[0] if len(keys) > 1 else ""], []).append(
            f"{displayed_keys}  {label}" + (f" · {condition}" if condition and not graphics else "")
        )
    return {mode: "\n".join(lines) for mode, lines in result.items()}


def readme_table(data):
    rows = ["| Keys after prefix | Action | Context |", "| --- | --- | --- |"]
    for sequence, _, label, *extra in data["actions"]:
        aliases = extra[1] if len(extra) > 1 else []
        keys = " / ".join(f"`{key}`" for key in (sequence, *aliases))
        rows.append(f"| {keys} | {label} | {(extra[0] or '') if extra else ''} |")
    return "\n".join(rows)


def effective_prefix(data, settings, override=None):
    return "F8" if override == "F8" else settings.get("workspace_prefix", data["prefix"])


def bindings(data, entry, session="", token=None, prefix=None, quit_graphics=False):
    quote = json.dumps
    graphics = token is None
    reset = 'SwitchToMode "Normal";'
    modes = {mode: {} for mode in MODES.values()}
    # The session config and client preset are merged. Only a client (or
    # standalone graphics session) owns the prefix, never their shared base.
    modes["Normal"] = {}
    if token or quit_graphics:
        prefix = prefix or data["prefix"]
        key = prefix.replace("+", " ")
        sequence = " ".join(map(str, data["prefixes"][prefix]))
        modes["Normal"][key] = 'SwitchToMode "Pane";'
        modes["Pane"][key] = f"{reset} Write {sequence};"

    def run(*args):
        return "Run " + " ".join(map(quote, args)) + " { background true; };"

    def popup(action):
        return run("/bin/true", "renorm-popup", action, token, session)

    for seq, action, _, *extra in data["actions"]:
        if graphics and action not in {*DIRECTIONS, "zoom_outer", "close"}:
            continue
        alternatives = extra[1] if len(extra) > 1 else []
        if action == "zoom_outer":
            call = "ToggleFocusFullscreen;" if graphics else run("/bin/true", "renorm-zoom-pane")
        elif action == "toggle_editor":
            call = run("/bin/true", "renorm-toggle-editor")
        elif graphics:
            call = (f'MoveFocus "{DIRECTIONS[action]}";' if action in DIRECTIONS
                    else "Quit;" if quit_graphics else "")
        elif action == "resize_pane":
            # The manager checks eligibility and clears a stale Neovim Split
            # Resize before answering with the hidden EnterSearch R binding.
            call = run(entry, "_manage", "resize-pane-enter", token, session)
        elif action == "detach":
            call = "Detach;"
        elif action in PROJECT:
            call = popup(action)
        else:
            call = run(entry, "_manage", "shortcut:" + action, token, session)
        for sequence in [seq, *alternatives]:
            keys = sequence.split()
            group = keys[0] if len(keys) > 1 else ""
            if group:
                modes["Pane"][group] = f'SwitchToMode "{MODES[group]}";'
            modes[MODES[group]][keys[-1]] = (
                call if action == "resize_pane" else f"{reset} {call}"
            )
    modes["Resize"] = {
        key: f'Resize "{amount} {direction}";'
        for key, (amount, direction) in RESIZE_KEYS.items()
    }
    for key, direction in MOVE_KEYS.items():
        modes["Resize"][key] = f'MovePane "{direction}";'
    modes["Resize"]["c"] = run("/bin/true", "renorm-layout", "columns")
    modes["Resize"]["r"] = run("/bin/true", "renorm-layout", "rows")
    modes["Resize"]["Esc"] = reset
    modes["Resize"]["q"] = reset
    no_op = run("/bin/true")
    for keys in modes.values():
        keys[HANDOFF_APPROVE] = no_op
        keys[HANDOFF_CANCEL] = no_op
    modes["EnterSearch"][HANDOFF_APPROVE] = 'SwitchToMode "Resize";'
    modes["EnterSearch"][HANDOFF_CANCEL] = 'SwitchToMode "Normal";'
    if not graphics:
        for action, key in HELPER_KEYS.items():
            if action == "popup":
                call = popup("queued")
            elif action == "zoom":
                call = "ToggleFocusFullscreen;"
            else:
                call = f'MoveFocus "{DIRECTIONS[action]}";'
            modes["Pane"][key] = f"{reset} {call}"

    block = ["keybinds clear-defaults=true {"]
    simple_keys = {"Esc", "Enter", "Space", "Tab", "Left", "Right", "Up", "Down"}
    simple_keys.update(chr(code) for code in range(33, 127))
    simple_keys.update(f"Ctrl {key}" for key in "abcdefghijklmnopqrstuvwxyz")
    simple_keys.update(f"F{number}" for number in range(1, 13))
    simple_keys.update({"Backspace", "Delete", "Home", "End", "PageUp", "PageDown"})
    for mode, keys in modes.items():
        block.append(f"    {mode.lower()} {{")
        if mode != "Normal":
            unused = " ".join(map(quote, sorted(simple_keys - keys.keys())))
            block.append(f"        bind {unused} {{ {'NoOp;' if mode == 'Resize' else reset} }}")
        block.extend(f"        bind {quote(key)} {{ {call} }}" for key, call in keys.items())
        block.append("    }")
    return "\n".join([*block, "}", ""])
