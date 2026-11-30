"""RenormTerm Manager curses interface.

Only presentation and input handling live here.  Configuration, dependency,
ownership, migration, cleanup and uninstall decisions are delegated to the
same modules used by the CLI.
"""

import curses
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import time
import traceback

import renorm_config
import renorm_deps
import renorm_maintenance
import renorm_manager
from renorm_display import clip, display_width, wrap
from renorm_prompt import ESCAPE, PALETTES, Prompt, clean, configure_keys, terminal_ui



def human_size(value):
    if value is None:
        return "unknown"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return (f"{size:.0f} {unit}" if unit == "B" or size >= 10
                    else f"{size:.1f} {unit}")
        size /= 1024
    return f"{value} B"


def join(*values):
    return "  ·  ".join(str(value) for value in values if value not in (None, ""))


def page_of(section):
    return section[0]


class ManagerUI:
    def __init__(self, app):
        self.app = app
        self.catalog = renorm_config.Catalog(app.ROOT)
        self.platform = "darwin" if app.host.DARWIN else "linux"
        config, self.config_source = renorm_config.load_or_migrate(
            app, self.catalog, self.platform)
        self.base_config = config
        self.stage = json.loads(json.dumps(config))
        self.base_snapshot = renorm_config.snapshot(app)
        self.config_conflict = False
        self.section = ("overview", None)
        self.detail = None
        self.focus = "nav"
        self.nav_index = 0
        self.views = {}
        self.notice = ""
        self.notice_role = "hint"
        self.status = None
        self.status_error = None
        self.status_time = 0
        self.sizes = None
        self.plan_cache = {}
        self.last_output = None
        self.revision = renorm_manager.revision(app)
        self.branch = renorm_manager.branch(app)
        self.session = self._session()
        self.ascii = os.environ.get("RENORM_ASCII") == "1"
        self.instance_lock = None
        self._screen = None
        self._prompt = None
        self._theme = "dark"
        self._rows_cache = {}
        self._row_positions = {}
        self._nav_positions = {}
        self.expanded_languages = set()

    # -- lifecycle ---------------------------------------------------------

    def _session(self):
        try:
            return self.app.manager().origin()
        except (OSError, RuntimeError, sp.SubprocessError):
            return None

    def _theme_name(self):
        try:
            return self.app.manager().menu_theme()
        except (OSError, RuntimeError, AttributeError):
            return "dark"

    def run(self):
        self._theme = self._theme_name()
        try:
            self._enter_instance()
        except RuntimeError as error:
            print(str(error), file=sys.stderr)
            return 1
        try:
            return terminal_ui(self._main)
        finally:
            self._leave_instance()

    def _enter_instance(self):
        key = self.session or "standalone"
        path = renorm_manager.manager_store(self.app) / f"manager-instance-{key}.lock"
        try:
            self.instance_lock = renorm_manager.file_lock(path, blocking=False)
            self.instance_lock.__enter__()
        except RuntimeError:
            self.instance_lock = None
            raise
        if self.session:
            renorm_manager.write_record(
                self.app, self.session,
                f"terminal_{os.environ.get('ZELLIJ_PANE_ID', '')}")

    def _leave_instance(self):
        if self.session:
            renorm_manager.clear_record(self.app, os.getpid(), self.session)
        if self.instance_lock is not None:
            try:
                self.instance_lock.__exit__(None, None, None)
            except Exception:
                pass
            self.instance_lock = None

    def _main(self, screen):
        self._screen = screen
        self._init_styles(screen)
        configure_keys()
        screen.keypad(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
        except curses.error:
            pass
        self._prompt = Prompt(screen, self._theme)
        self._draw("Loading RenormTerm Manager…")
        screen.refresh()
        try:
            self._refresh(initial=True)
        except Exception as error:
            self.status = None
            self.status_error = str(error)
            self.last_output = {"title": "Manager startup", "code": 1,
                                "lines": traceback.format_exc().splitlines()}
        while True:
            try:
                self._draw()
                screen.refresh()
                key = screen.get_wch()
                if self._handle(key):
                    break
            except KeyboardInterrupt:
                if self._quit_flow():
                    break
            except (OSError, RuntimeError, ValueError, KeyError, sp.SubprocessError) as error:
                self._set_notice(str(error) or error.__class__.__name__, "warning")
            except Exception as error:
                self.last_output = {"title": "Manager error", "code": 1,
                                    "lines": traceback.format_exc().splitlines()}
                self._set_notice(f"{error.__class__.__name__}: {error}", "warning")

    def _init_styles(self, screen):
        palette = PALETTES.get(self._theme, PALETTES["dark"])
        self.styles = {}
        for index, (name, pair) in enumerate(palette.items(), 1):
            try:
                curses.init_pair(index, *pair)
                self.styles[name] = curses.color_pair(index)
            except curses.error:
                self.styles[name] = {
                    "selected": curses.A_REVERSE,
                    "title": curses.A_BOLD,
                    "warning": curses.A_BOLD,
                    "selected_warning": curses.A_REVERSE | curses.A_BOLD,
                    "error": curses.A_BOLD,
                    "success": curses.A_BOLD,
                }.get(name, curses.A_NORMAL)
        self.styles["muted"] = self.styles["hint"]
        self.styles["ok"] = self.styles["title"]
        background = palette["body"][1]
        colors = getattr(curses, "COLORS", 0)
        if getattr(curses, "has_colors", lambda: False)():
            success = 114 if colors >= 256 else curses.COLOR_GREEN
            error = 203 if colors >= 256 else curses.COLOR_RED
            for offset, (name, foreground) in enumerate((("success", success),
                                                         ("error", error)), 1):
                try:
                    curses.init_pair(len(palette) + offset, foreground, background)
                    self.styles[name] = curses.color_pair(len(palette) + offset)
                except curses.error:
                    self.styles[name] = self.styles["warning" if name == "error" else "title"]

    # -- notifications and data -------------------------------------------

    def _set_notice(self, text, role="hint"):
        self.notice = text or ""
        self.notice_role = role

    def _refresh(self, initial=False):
        if self.session:
            self.session = self._session() or self.session
        try:
            self.status = renorm_maintenance.status(self.app)
            self.status_error = None
            self.status_time = time.monotonic()
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            self.status = None
            self.status_error = str(error)
        self.sizes = None
        self.plan_cache.clear()
        self._rows_cache.clear()
        if not initial:
            self._set_notice("Reloaded configuration and dependency state")

    def _status(self):
        if self.status is None and self.status_error is None:
            self._refresh(initial=True)
        return self.status

    def _deps(self):
        if not hasattr(self, "_dependencies"):
            self._dependencies = renorm_deps.Dependencies(self.app)
        return self._dependencies

    def _effective_policy(self, config, name):
        policy = config.get("dependencies", {})
        return policy.get("overrides", {}).get(name, policy.get("default", "auto"))

    def _policy_capabilities(self, name):
        return self._deps().policy_capabilities(name)

    def _policy_options(self, name):
        capabilities = self._policy_capabilities(name)
        options = ["auto"]
        if capabilities["shared"]:
            options.append("shared")
        if capabilities["private"]:
            options.append("private")
        return options

    def _tool_entries(self, config):
        data = self._status()
        if not data:
            return {}, []
        entries = {item["name"]: dict(item, _source="tool") for item in data.get("tools", [])}
        for item in data.get("mason", {}).get("required_detail", []):
            entries.setdefault(item["name"], dict(item, _source="mason"))
        return entries, list(entries)

    def _required(self, config):
        return self.catalog.required_tools(config, self.platform)

    def _usage(self, config):
        return self.catalog.tool_usage(config)

    def _disk_sizes(self):
        if self.sizes is not None:
            return self.sizes

        def size(path):
            try:
                return renorm_deps.path_size(path)
            except OSError:
                return 0

        runtime = Path(self.app.RUNTIME_DATA)
        lazy = runtime / "lazy"
        mason = runtime / "mason"
        tools = runtime / "tools"
        optional = 0
        for directory in sorted(tools.glob("*")):
            if directory.name in set(self.catalog.core) or directory.is_symlink():
                continue
            optional += size(directory)
        core = max(0, size(runtime) - size(lazy) - size(mason) - optional)
        shared = 0
        seen = set()
        status = self._status()
        for item in (status or {}).get("shared", []):
            directory = item.get("directory")
            if not directory or directory in seen:
                continue
            seen.add(directory)
            shared += size(Path(directory))
        cache = size(self.app.CACHE)
        totals = {
            "core": core,
            "plugins": size(lazy),
            "mason": size(mason),
            "optional": optional,
            "shared": shared,
            "cache": cache,
        }
        totals["total"] = sum(totals.values())
        self.sizes = totals
        return totals

    # -- configuration staging --------------------------------------------

    def _dirty(self):
        return self.stage != self.base_config

    def _config_digest(self):
        return renorm_manager.snapshot_digest(self.base_snapshot)

    def _reload_config(self, keep_stage=False):
        config, source = renorm_config.load_or_migrate(
            self.app, self.catalog, self.platform)
        self.base_config = config
        self.config_source = source
        self.base_snapshot = renorm_config.snapshot(self.app)
        if not keep_stage:
            self.stage = json.loads(json.dumps(config))
        self.config_conflict = False
        self._rows_cache.clear()
        self.plan_cache.clear()

    def _after_edit(self):
        if (self.stage["features"] == self.base_config["features"]
                and self.stage["languages"] == self.base_config["languages"]):
            self.stage["preset"] = self.base_config.get("preset", "custom")
        else:
            self.stage["preset"] = "custom"
        self._rows_cache.clear()
        self.plan_cache.clear()

    def _set_feature(self, identifier, enabled):
        self.stage["features"][identifier] = enabled
        self._after_edit()

    def _toggle_feature(self, identifier):
        current = bool(self.stage["features"].get(identifier))
        self._set_feature(identifier, not current)
        name = self.catalog.features[identifier]["name"]
        self._set_notice(f"{name}: {'disabled' if current else 'enabled'} (staged)")

    def _toggle_language(self, identifier):
        language = self.catalog.languages[identifier]
        roles = list(language.get("components", {}))
        enabled = [bool(self.stage["languages"].get(identifier, {}).get(role)) for role in roles]
        target = not all(enabled)
        for role in roles:
            self.stage["languages"][identifier][role] = target
        self._after_edit()
        self._set_notice(f"{language['name']}: {'enabled' if target else 'disabled'} (staged)")

    def _toggle_component(self, identifier, role):
        current = bool(self.stage["languages"].get(identifier, {}).get(role))
        self.stage["languages"][identifier][role] = not current
        self._after_edit()
        self._set_notice(
            f"{self.catalog.languages[identifier]['name']} {role.upper()}: "
            f"{'disabled' if current else 'enabled'} (staged)")

    def _cycle_policy(self, name):
        options = self._policy_options(name)
        current = self._effective_policy(self.stage, name)
        if current not in options:
            options.append(current)
        index = options.index(current) if current in options else 0
        target = options[(index + 1) % len(options)]
        policy = self.stage["dependencies"]
        default = policy.get("default", "auto")
        if target == default:
            policy.get("overrides", {}).pop(name, None)
        else:
            policy.setdefault("overrides", {})[name] = target
        self._after_edit()
        self._set_notice(f"{name}: {target} (staged)")

    def _config_diff(self):
        result = {"features": [], "components": [], "policies": [], "python": None,
                  "default": None}
        for identifier, feature in self.catalog.features.items():
            before = bool(self.base_config["features"].get(identifier))
            after = bool(self.stage["features"].get(identifier))
            if before != after:
                result["features"].append((feature["name"], after))
        for identifier, language in self.catalog.languages.items():
            for role in language.get("components", {}):
                before = bool(self.base_config["languages"].get(identifier, {}).get(role))
                after = bool(self.stage["languages"].get(identifier, {}).get(role))
                if before != after:
                    result["components"].append((f"{language['name']} {role.upper()}", after))
        base_default = self.base_config["dependencies"].get("default", "auto")
        stage_default = self.stage["dependencies"].get("default", "auto")
        if base_default != stage_default:
            result["default"] = (base_default, stage_default)
        names = (set(self.base_config["dependencies"].get("overrides", {}))
                 | set(self.stage["dependencies"].get("overrides", {})))
        for name in sorted(names):
            before = self._effective_policy(self.base_config, name)
            after = self._effective_policy(self.stage, name)
            if before != after:
                result["policies"].append((name, before, after))
        if self.base_config.get("python") != self.stage.get("python"):
            before = self.base_config.get("python") or {"mode": "auto", "path": None}
            after = self.stage.get("python") or {"mode": "auto", "path": None}
            result["python"] = (before, after)
        return result

    def _prune_items(self, config):
        try:
            deps = self._deps()
            required = self._required(config)
            required_mason = {name for name in required if name in deps.mason}
            return renorm_maintenance.prune_plan(deps, required, required_mason)
        except (OSError, RuntimeError, sp.SubprocessError):
            return ([], [], [])

    # -- layout ------------------------------------------------------------

    def _nav(self):
        return [
            {"label": "Overview", "section": ("overview", None)},
            {"label": "Features", "section": ("features", None)},
            {"label": "Dependencies", "section": ("dependencies", None)},
            {"label": "Maintenance", "section": ("maintenance", None)},
        ]

    def _nav_section_index(self, section):
        page = page_of(section)
        for index, item in enumerate(self._nav()):
            if page_of(item["section"]) == page:
                return index
        return 0

    def _top_page(self):
        return page_of(self.section)

    def _wide(self, width):
        return width >= 100

    def _section_title(self):
        page, sub = self.section
        if self.detail is not None:
            return self._detail_title()
        labels = {
            "overview": "Overview",
            "features": "Features",
            "dependencies": "Dependencies",
            "maintenance": {"update": "Check for Updates",
                            "diagnostics": "Diagnostics",
                            "duplicates": "Find Duplicates",
                            "relocate": "Relocate Shared Tools",
                            "clean": "Clean Up",
                            "uninstall": "Uninstall"}.get(sub, "Maintenance"),
        }
        return labels.get(page, page.title())

    def _section_description(self):
        page, sub = self.section
        if self.detail is not None:
            return self._detail_description()
        if page == "overview":
            return "Manage your RenormTerm installation."
        if page == "features":
            return "Choose the capabilities you need."
        if page == "dependencies":
            return "Manage installation sources and versions."
        if page == "maintenance":
            return {
                "update": "Review available application and runtime updates.",
                "diagnostics": "Check the health of your installation.",
                "duplicates": "Review redundant shared and private installations.",
                "relocate": "Migrate legacy shared installation paths.",
                "clean": "Reclaim unused storage.",
                "uninstall": "Remove RenormTerm and selected components.",
            }.get(sub, "Keep your installation healthy.")
        return ""

    def _breadcrumb(self):
        page, sub = self.section
        names = {"overview": "Overview", "features": "Features",
                 "dependencies": "Dependencies", "maintenance": "Maintenance"}
        title = names.get(page, page.title())
        if self.detail is not None:
            return title + " " + self._glyph("›", ">") + " " + self._detail_title()
        if sub:
            return title + " " + self._glyph("›", ">") + " " + self._section_title()
        return title


    def _block_id(self, block):
        payload = block.get("payload") or {}
        kind = payload.get("kind")
        if kind == "feature":
            return ("feature", payload.get("id"))
        if kind == "language":
            return ("language", payload.get("id"))
        if kind == "component":
            return ("component", payload.get("id"), payload.get("role"))
        if kind == "tool":
            return ("tool", payload.get("name"))
        if kind == "mason":
            return ("mason", payload.get("name"))
        if kind == "python":
            return ("python",)
        if kind in ("update", "clean", "relocate", "uninstall-category",
                    "uninstall-shared", "relocate-disabled"):
            return (kind, payload.get("name") or (payload.get("item") or {}).get("path"))
        if kind == "duplicate":
            return ("duplicate", (payload.get("item") or {}).get("name"))
        if kind == "uninstall-migrate":
            return ("uninstall-migrate", payload.get("name"))
        if kind == "action":
            return ("action", payload.get("action"), payload.get("sub"),
                    payload.get("name"), payload.get("id"), payload.get("role"))
        return None

    def _nearest_selectable(self, selectable, index):
        if not selectable:
            return index
        if index in selectable:
            return index
        before = [item for item in selectable if item < index]
        after = [item for item in selectable if item > index]
        if before:
            return before[-1]
        return after[0]

    def _view_key(self):
        if self.detail is not None:
            return ("detail", self.detail.get("kind"), self.detail.get("name"),
                    self.detail.get("id"))
        return self.section

    # -- blocks ------------------------------------------------------------

    @staticmethod
    def _block(kind, **values):
        result = {"type": kind}
        result.update(values)
        if kind == "action" and "action" in values and "payload" not in values:
            payload = {"kind": "action"}
            for key in ("action", "sub", "name", "id", "role"):
                if key in values:
                    payload[key] = values[key]
            result["payload"] = payload
        return result

    def _table_blocks(self, columns, rows):
        blocks = [self._block("table_header", columns=columns)]
        blocks.extend(rows)
        return blocks

    def _status_block(self, text, status="ok"):
        return self._block("status", text=text, status=status)

    def _glyph(self, unicode, ascii_value):
        return ascii_value if getattr(self, "ascii", False) else unicode

    def _checkbox(self, state):
        on = "[x]" if getattr(self, "ascii", False) else "[✓]"
        return {"on": on, "off": "[ ]", "mixed": "[-]"}.get(state, "[ ]")

    @staticmethod
    def _role_name(role):
        return {"lsp": "Language Server", "formatter": "Formatter",
                "linter": "Linter", "debugger": "Debugger"}.get(role, role.title())

    def _full_revision(self):
        if not hasattr(self, "_full_revision_value"):
            try:
                result = sp.run(["git", "-C", str(self.app.ROOT), "rev-parse", "HEAD"],
                                capture_output=True, text=True, timeout=3)
                self._full_revision_value = result.stdout.strip() if result.returncode == 0 else ""
            except (OSError, sp.SubprocessError):
                self._full_revision_value = ""
        return self._full_revision_value

    def _short_version(self, value):
        text = str(value or "").strip()
        if not text or text.lower() in ("unavailable", "unknown", "not installed", "unverified"):
            return "Unknown"
        match = re.search(r"(?<![\d.])(\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?)", text)
        return match.group(1) if match else text.splitlines()[0][:24]

    def _storage_blocks(self):
        sizes = self._disk_sizes()
        total = max(1, sizes["total"])
        blocks = [self._block("section", text="Storage",
                              note=f"Total {human_size(sizes['total'])}")]
        for label, key in (("Language tools", "mason"), ("Optional tools", "optional"),
                           ("Plugins", "plugins"), ("Core runtime", "core"),
                           ("Caches", "cache"), ("Shared releases", "shared")):
            if key == "shared" and not sizes[key]:
                continue
            blocks.append(self._block("bar", label=label, value=sizes[key], total=total))
        return blocks

    def _attention_items(self):
        status = self._status()
        items = []
        if self.config_conflict:
            items.append(("warning", "Configuration changed in another session; reload with r"))
        if self.config_source in ("migrated", "default"):
            items.append(("warning", "Configuration was derived from the current deployment and has not been written"))
        if status:
            missing = set(status.get("missing", []))
            core_missing = sorted(missing & set(self.catalog.core))
            optional_missing = sorted(missing - set(self.catalog.core))
            if core_missing:
                items.append(("warning", "Missing core tools: " + ", ".join(core_missing)))
            if optional_missing:
                items.append(("warning", "Missing optional tools: " + ", ".join(optional_missing)))
            if status.get("missing_mason"):
                items.append(("warning", "Missing Mason tools: " + ", ".join(status["missing_mason"])))
            if status.get("duplicates"):
                items.append(("warning", "Duplicate private/shared copies: " + ", ".join(
                    item["name"] for item in status["duplicates"])))
            if status.get("unused_private"):
                items.append(("note", "Unused private tools: " + ", ".join(
                    item["name"] for item in status["unused_private"])))
            if status.get("mason", {}).get("manual"):
                manual = [item["name"] for item in status["mason"]["manual"]]
                items.append(("note", f"{len(manual)} retained manual/unknown Mason package(s): "
                                      + ", ".join(manual[:3])
                                      + (" …" if len(manual) > 3 else "")))
            updates = sorted(set(status.get("update", {}).get("refresh_private", []))
                             | set(status.get("update", {}).get("refresh_shared", [])))
            if updates:
                items.append(("note", "Updates available for: " + ", ".join(updates)))
            python = status.get("python", {})
            if python.get("configured_error"):
                items.append(("warning", "Python selection fallback: " + python["configured_error"]))
            if python.get("environment"):
                items.append(("note", "RENORM_PYTHON override is active"))
            for item in status.get("shared", []):
                if item.get("relocatable"):
                    items.append(("note", f"Legacy shared release: {item['name']}"))
        elif self.status_error:
            items.append(("error", "Dependency status unavailable: " + self.status_error))
        return items

    def _attention_blocks(self):
        items = self._attention_items() or [("ok", "No attention items")]
        return [self._block("section", text="Attention")] + [
            self._block("status", text=text, status=role) for role, text in items]

    def _overview_blocks(self):
        status = self._status()
        python = (status or {}).get("python", {})
        effective = python.get("effective") or {}
        core = set(self.catalog.core)
        missing = set((status or {}).get("missing", []))
        missing_core = sorted(missing & core)
        if self.status_error or missing_core:
            overall = ("error", "Runtime incomplete")
        elif not effective and python.get("error"):
            overall = ("error", "Runtime status unavailable")
        elif self._attention_items():
            overall = ("warning", "Runtime ready with attention")
        else:
            overall = ("ok", "Runtime ready")
        blocks = [self._status_block(overall[1], overall[0]), self._block("blank")]
        config = self.base_config
        preset = config.get("preset", "custom")
        platform = self.platform
        machine = os.uname().machine
        if self.platform == "darwin":
            platform = "macOS " + ("ARM64" if machine == "arm64" else machine)
        else:
            platform = "Linux " + machine
        policy = (self.stage.get("python") or {"mode": "auto"}).get("mode", "auto").title()
        groups = [
            {"title": "Installation", "pairs": [
                ("Version", "development"),
                ("Revision", self.revision),
                ("Platform", platform),
                ("Profile", preset.title()),
            ]},
            {"title": "Python Runtime", "pairs": [
                ("Version", effective.get("version") or "Unknown"),
                ("Provider", effective.get("source") or "Unavailable"),
                ("Policy", policy.title()),
                ("Compatibility", "Compatible" if effective.get("compatible") else "Unavailable"),
            ]},
        ]
        blocks.append(self._block("kv_grid", groups=groups))
        blocks.append(self._block("blank"))
        blocks.extend(self._storage_blocks())
        blocks.append(self._block("blank"))
        blocks.extend(self._attention_blocks())
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="View installation details",
                                  detail="Full paths, revision and configuration source.",
                                  action="overview-details"))
        return blocks

    def _feature_state(self, identifier):
        return bool(self.stage["features"].get(identifier))

    def _used_by(self, tools):
        usage = self._usage(self.stage)
        names = []
        for tool in tools:
            for item in usage.get(tool, []):
                if item not in names:
                    names.append(item)
        return ", ".join(names)

    def _staged_features(self):
        return {name for name, enabled in self._config_diff()["features"]}

    def _feature_blocks(self):
        blocks = []
        blocks.append(self._block("action", label="Review & Apply",
                                  detail="Review staged feature and dependency changes.",
                                  action="config-review", button=True,
                                  right="Staged" if self._dirty() else "No changes"))
        staged_features = {name for name, _enabled in self._config_diff()["features"]}
        staged_components = {name for name, _enabled in self._config_diff()["components"]}
        blocks.append(self._block("section", text="Language Support",
                                  note="Enter expands a language. Space toggles the whole language."))
        for identifier, language in self.catalog.languages.items():
            roles = language.get("components", {})
            enabled = [bool(self.stage["languages"].get(identifier, {}).get(role))
                       for role in roles]
            state = ("on" if roles and all(enabled) else
                     "off" if not any(enabled) else "mixed")
            expanded = identifier in self.expanded_languages
            count = sum(1 for value in enabled if value)
            blocks.append(self._block(
                "check", state=state, label=language["name"],
                prefix=self._glyph("▾", "v") if expanded else self._glyph("▸", ">"),
                right=f"{count}/{len(roles)} enabled",
                indent=2, payload={"kind": "language", "id": identifier},
                staged=any(name.startswith(language["name"] + " ")
                           for name in staged_components)))
            if expanded:
                for role in roles:
                    tools = language["components"][role]
                    value = bool(self.stage["languages"].get(identifier, {}).get(role))
                    blocks.append(self._block(
                        "check", state="on" if value else "off",
                        label=self._role_name(role), detail=", ".join(tools),
                        indent=4,
                        payload={"kind": "component", "id": identifier, "role": role},
                        staged=f"{language['name']} {role.upper()}" in staged_components))
        for group, title, note in (
                ("preview", "Preview & Documents", "Document and media previews."),
                ("integrations", "Integrations", "Git and GitHub integration.")):
            blocks.append(self._block("section", text=title, note=note))
            for identifier, feature in self.catalog.features.items():
                if feature.get("group") != group or not self.catalog.feature_applies(
                        feature, self.platform):
                    continue
                enabled = self._feature_state(identifier)
                blocks.append(self._block(
                    "check", state="on" if enabled else "off",
                    label=feature["name"], detail=", ".join(feature.get("tools", [])),
                    indent=2, payload={"kind": "feature", "id": identifier},
                    staged=feature["name"] in staged_features))
        return blocks

    def _tool_row(self, name, entry, kind="tool", extra=None):
        configured = self._effective_policy(self.base_config, name)
        policy = self._effective_policy(self.stage, name)
        source = (entry.get("source") or "Missing").title()
        version = self._short_version(entry.get("version"))
        backend = entry.get("backend") or "—"
        ownership = entry.get("ownership") or "unknown"
        used = ", ".join(entry.get("used_by") or []) or (extra or "")
        installed = bool(entry.get("installed", entry.get("source") is not None))
        role = "body"
        state = ""
        if not installed:
            role, version, state = "warning", "Missing", " missing"
        elif entry.get("duplicate"):
            state = " duplicate"
            role = "warning"
        cells = [entry.get("label") or name, policy.title(), source, version,
                 backend, ownership, used]
        return self._block("table_row", columns=self._dependency_columns(),
                           cells=cells, role=role,
                           payload={"kind": kind, "name": name, "entry": entry},
                           state=state, staged=policy != configured)

    def _dependency_columns(self):
        return [("Tool", 22, 5), ("Policy", 10, 5),
                ("Source", 12, 5), ("Version", 18, 5)]

    def _dependency_blocks(self):
        status = self._status()
        blocks = []
        blocks.append(self._block("action", label="Review & Apply",
                                  detail="Review staged feature and dependency changes.",
                                  action="config-review", button=True,
                                  right="Staged" if self._dirty() else "No changes"))
        if not status:
            return blocks + [self._status_block(
                "Dependency status unavailable: " + (self.status_error or "unknown"), "error")]
        entries, _ = self._tool_entries(self.base_config)
        required = self._required(self.base_config)
        available = set(self._deps().names)
        core = set(self.catalog.core)
        blocks.append(self._block("section", text="Core Dependencies",
                                  note="Required for the RenormTerm runtime."))
        blocks.append(self._block("table_header", columns=self._dependency_columns()))
        python = status.get("python", {})
        effective = python.get("effective") or {}
        selection = python.get("configuration", {})
        blocks.append(self._block(
            "table_row", columns=self._dependency_columns(),
            cells=["Python Runtime", self.stage.get("python", {}).get("mode", "auto").title(),
                   str(effective.get("source") or "Unavailable").title(),
                   self._short_version(effective.get("version")),
                   effective.get("backend") or "—",
                   effective.get("ownership") or "—", "RenormTerm launcher"],
            role="warning" if not effective else "body",
            staged=(self.stage.get("python") or {"mode": "auto"}) !=
                   (self.base_config.get("python") or {"mode": "auto"}),
            payload={"kind": "python"}))
        core_names = [name for name in sorted(core)
                      if name in available or name in entries]
        for name in core_names:
            entry = entries.get(name)
            if entry is None:
                entry = {"name": name, "label": name, "source": None,
                         "version": "unavailable", "installed": False,
                         "used_by": self._usage(self.base_config).get(name, [])}
            blocks.append(self._tool_row(name, entry))
        unsupported = sorted(core - available)
        if unsupported:
            blocks.append(self._block(
                "note", text="Not applicable on this platform: " + ", ".join(unsupported)))
        blocks.append(self._block("blank"))
        blocks.append(self._block("section", text="Optional Dependencies",
                                  note="Features and installed but disabled tools."))
        blocks.append(self._block("table_header", columns=self._dependency_columns()))
        optional_names = [name for name in sorted(required)
                          if name not in core and name in available]
        unused = {item["name"]: item for item in status.get("unused_private", [])}
        for name in sorted(unused):
            if name not in optional_names:
                optional_names.append(name)
        for name in optional_names:
            entry = entries.get(name)
            if entry is None and name in unused:
                item = unused[name]
                try:
                    version, error = self._deps().check(name, Path(item["path"]))
                    version = "Unknown" if error else version
                except (OSError, RuntimeError, AttributeError, sp.SubprocessError):
                    version = "Unknown"
                entry = {"name": name, "label": name, "source": "private",
                         "backend": "Official Release", "ownership": "renormterm",
                         "installed": True, "path": item["path"], "version": version,
                         "size": item["size"], "used_by": []}
            if entry is None:
                entry = {"name": name, "label": name, "source": None,
                         "version": "unavailable", "installed": False,
                         "used_by": self._usage(self.base_config).get(name, [])}
            blocks.append(self._tool_row(name, entry))
        if not optional_names:
            blocks.append(self._block("note", text="No optional dependencies are selected."))

        blocks.append(self._block("blank"))
        blocks.append(self._block("section", text="Language Tools",
                                  note="Language servers, formatters and retained Mason packages."))
        blocks.append(self._block("table_header", columns=self._dependency_columns()))
        packages = {item["name"]: item for item in
                    status.get("mason", {}).get("managed_unused", [])
                    + status.get("mason", {}).get("manual", [])}
        language_names = sorted(status.get("mason", {}).get("required", []))
        for name in sorted(packages):
            if name not in language_names:
                language_names.append(name)
        for name in language_names:
            entry = entries.get(name)
            if entry is None:
                entry = {"name": name, "label": name, "source": None,
                         "version": "unavailable", "installed": False,
                         "used_by": self._usage(self.base_config).get(name, [])}
            row = self._tool_row(name, entry)
            package = packages.get(name)
            if package is not None:
                row["cells"][1] = ("Manual" if package.get("ownership") in ("user", "unknown")
                                   else "Mason")
                row["cells"][2] = "Private"
                row["cells"][3] = self._short_version(package.get("version"))
                row["cells"][4] = "Mason"
                row["cells"][5] = package.get("ownership") or "unknown"
                row["payload"] = {"kind": "mason", "name": name, "entry": package}
                row["role"] = "body"
            blocks.append(row)
        if not language_names:
            blocks.append(self._block("note", text="No language tools are selected."))
        return blocks

    def _maintenance_blocks(self):
        if self.section[1]:
            return getattr(self, "_maintenance_" + self.section[1] + "_blocks")()
        items = [
            ("update", "Check for Updates", "Review available application and runtime updates."),
            ("diagnostics", "Run Diagnostics", "Check the health of your installation."),
            ("duplicates", "Find Duplicates", "Review redundant shared and private installations."),
            ("relocate", "Relocate Shared Tools", "Migrate legacy shared installation paths."),
            ("clean", "Clean Up", "Reclaim unused storage."),
        ]
        blocks = [self._block("action", label=label, detail=detail,
                              action="maintenance", sub=sub, button=False)
                  for sub, label, detail in items]
        blocks.append(self._block("blank"))
        blocks.append(self._block("section", text="Danger Zone"))
        blocks.append(self._block("action", label="Uninstall",
                                  detail="Remove RenormTerm and selected components.",
                                  action="maintenance", sub="uninstall", button=False,
                                  role="error"))
        return blocks


    def _release_version(self, name):
        release = self._deps().releases.get(name) or {}
        match = re.search(r"(?:/|@|v)(\d+\.\d+(?:\.\d+)?)", release.get("url", ""))
        return match.group(1) if match else "Unknown"

    def _installed_version(self, name, shared=False):
        status = self._status() or {}
        if shared:
            link = self.app.ENTRY.parent / name
            try:
                version, error = self._deps().check(name, link)
                return self._short_version(version) if not error else "Unknown"
            except (OSError, RuntimeError, sp.SubprocessError):
                return "Unknown"
        for entry in status.get("tools", []):
            if entry.get("name") == name:
                return self._short_version(entry.get("version"))
        return "Unknown"

    def _refresh_reason(self, name, shared=False):
        deps = self._deps()
        release = deps.releases.get(name) or {}
        target_pin = release.get("sha256")
        if shared:
            bundle = (deps.records.get("files") or {}).get(name) or {}
            old_pin = bundle.get("sha256")
        else:
            old_pin = (deps.saved().get("releases") or {}).get(name)
        installed = self._installed_version(name, shared)
        target = self._release_version(name)
        if not shared:
            saved = deps.saved()
            selected = (saved.get("selected") or {}).get(name)
            verified = (saved.get("verified") or {}).get(name)
            if selected and verified:
                path = Path(selected)
                if not path.is_absolute():
                    path = self.app.RUNTIME_DATA / path
                try:
                    if path.is_file() and renorm_deps.signature(path) != verified:
                        return "Content changed: redeploy"
                except OSError:
                    pass
        if not old_pin:
            return "Missing pin: redeploy"
        if old_pin != target_pin:
            return "Archive pin changed"
        if installed != "Unknown" and target != "Unknown" and installed != target:
            return "Version change"
        if installed == "Unknown":
            return "Version unknown: redeploy"
        return "Redeploy (same pin)"

    def _maintenance_update_blocks(self):
        plan, error = self._maintenance_plan("update", lambda: renorm_maintenance.plan_update(self.app))
        if error:
            return [self._status_block("Update plan unavailable: " + error, "error")]
        names = list(plan["refresh_private"]) + list(plan["refresh_shared"])
        selected = getattr(self, "_update_selected", None)
        if selected is None or not set(selected).issubset(set(names)):
            selected = set(names)
        self._update_selected = {name for name in selected if name in names}
        blocks = []
        if plan["blocked"]:
            for message in plan["blocked"]:
                blocks.append(self._status_block(message, "warning"))
            blocks.append(self._block("blank"))
        columns = [("Update", 18, 5), ("Kind", 15, 4), ("Installed", 10, 4),
                   ("Target", 10, 4), ("Reason", 29, 3)]
        blocks.append(self._block("action", label="Review selected updates",
                                  action="maintenance-action", sub="update", button=True,
                                  right=f"{len(self._update_selected)} selected"))
        blocks.append(self._block("table_header", columns=columns))
        for name in plan["refresh_private"]:
            blocks.append(self._block(
                "table_row", columns=columns,
                cells=[self._checkbox("on" if name in self._update_selected else "off") + " " + name,
                       "Private release", self._installed_version(name),
                       self._release_version(name), self._refresh_reason(name)],
                payload={"kind": "update", "name": name}))
        for name in plan["refresh_shared"]:
            blocks.append(self._block(
                "table_row", columns=columns,
                cells=[self._checkbox("on" if name in self._update_selected else "off") + " " + name,
                       "Shared release", self._installed_version(name, shared=True),
                       self._release_version(name), self._refresh_reason(name, shared=True)],
                payload={"kind": "update", "name": name}))
        if not names:
            blocks.append(self._block("note", text="No installed components need a refresh."))
        for name in plan["missing_core"]:
            blocks.append(self._status_block("Missing core tool: " + name
                                             + " (run install to repair)", "error"))
        if plan["missing_optional"]:
            blocks.append(self._block("note", text="Missing enabled tools (update keeps them "
                                                   "missing; enable/reinstall them explicitly): "
                                                   + ", ".join(plan["missing_optional"])))
        if plan.get("plugins_sync"):
            detail = "Plugins and Mason selection will be synchronized in the same runtime transaction."
            if plan.get("mason_selection"):
                detail += " Private Mason selection: " + ", ".join(plan["mason_selection"]) + "."
            if plan.get("mason_install"):
                detail += (" Mason tools not installed (run install to add): "
                           + ", ".join(plan["mason_install"]) + ".")
            if plan.get("mason_shared"):
                detail += " Reused shared Mason tools: " + ", ".join(plan["mason_shared"]) + "."
            blocks.append(self._block("status", text=detail, status="warning"))
        elif plan.get("mason_install"):
            blocks.append(self._status_block(
                "Mason tools not installed (run install to add): "
                + ", ".join(plan["mason_install"]), "warning"))
        return blocks

    def _maintenance_diagnostics_blocks(self):
        if not hasattr(self, "_diagnostics"):
            return [self._status_block("Diagnostics have not been run.", "warning"),
                    self._block("blank"),
                    self._block("action", label="Run Diagnostics",
                                action="diagnostics-run", button=True)]
        code, output, summary = self._diagnostics
        status = self._status() or {}
        python = status.get("python", {})
        effective = python.get("effective") or {}
        configuration = status.get("configuration", {})
        checks = [
            ("Core dependencies", "error" if summary["core"] else "ok",
             ", ".join(summary["core"]) or "All present"),
            ("Optional dependencies", "warning" if summary["optional"] else "ok",
             ", ".join(summary["optional"]) or "All present"),
            ("Python Runtime", "ok" if effective and effective.get("compatible") else "error",
             (effective.get("version") or "Unavailable") if effective else "Unavailable"),
            ("Configuration", "warning" if configuration.get("source") in ("migrated", "default")
             else "ok", "Derived" if configuration.get("source") in ("migrated", "default")
             else "Valid"),
        ]
        blocks = []
        critical = any(item[1] == "error" for item in checks)
        blocks.append(self._status_block("Critical errors detected" if critical
                                         else "No critical errors",
                                         "error" if critical else "ok"))
        blocks.append(self._block("blank"))
        columns = [("Check", 24, 5), ("Status", 14, 4), ("Detail", 44, 2)]
        blocks.append(self._block("table_header", columns=columns))
        for label, role, detail in checks:
            symbol = {"ok": self._glyph("✓", "+"), "warning": "!", "error": self._glyph("×", "x")}.get(role, ".")
            blocks.append(self._block("table_row", columns=columns,
                                      cells=[label, symbol + " " + {
                                          "ok": "Passed", "warning": "Attention",
                                          "error": "Failed"}.get(role, "Unknown"), detail],
                                      role="success" if role == "ok" else role if role in ("warning", "error") else "body"))
        blocks.append(self._block("blank"))
        blocks.extend(self._attention_blocks())
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="View Full Output",
                                  action="diagnostics-output", button=True))
        blocks.append(self._block("action", label="Run Again",
                                  action="diagnostics-run", button=True))
        return blocks

    def _maintenance_duplicates_blocks(self):
        status = self._status()
        columns = [("Tool", 24, 5), ("Candidates", 60, 3)]
        blocks = [self._block("table_header", columns=columns)]
        for item in (status or {}).get("duplicates", []):
            candidates = "; ".join(f"{entry['source']} {entry['path']}"
                                   for entry in item["candidates"])
            blocks.append(self._block("table_row", columns=columns,
                                      cells=[item["name"], candidates],
                                      payload={"kind": "duplicate", "item": item}))
        if len(blocks) == 1:
            blocks = [self._status_block("No private/shared duplicates detected.", "ok")]
        else:
            blocks.append(self._block("blank"))
            blocks.append(self._block("note", text="Enter a duplicate to choose Shared or Private. "
                                                   "The other copy is removed by the migration transaction."))
        return blocks

    def _maintenance_relocate_blocks(self):
        status = self._status()
        columns = [("Shared release", 24, 5), ("Location", 52, 3), ("State", 18, 2)]
        blocks = [self._block("action", label="Review selected relocations",
                              action="maintenance-action", sub="relocate", button=True,
                              right=f"{len(getattr(self, '_relocate_selected', set()))} selected"),
                  self._block("table_header", columns=columns)]
        selected = getattr(self, "_relocate_selected", set())
        shared = (status or {}).get("shared", [])
        names = [item["name"] for item in shared]
        self._relocate_selected = {name for name in selected if name in names}
        if not shared:
            return [self._status_block("No Shared Releases are recorded.", "ok")]
        for item in shared:
            movable = item.get("relocatable")
            blocks.append(self._block(
                "table_row", columns=columns,
                cells=[self._checkbox("on" if item["name"] in self._relocate_selected else "off")
                       + " " + item["name"], item.get("directory", ""),
                       "Legacy" if movable else "Current / not movable"],
                payload={"kind": "relocate", "name": item["name"]} if movable else
                        {"kind": "relocate-disabled", "name": item["name"]},
                role="body" if movable else "warning"))
        return blocks

    def _maintenance_clean_blocks(self):
        plan, error = self._maintenance_plan("clean", lambda: renorm_maintenance.plan_clean(self.app))
        if error:
            return [self._status_block("Clean plan unavailable: " + error, "error")]
        selected = getattr(self, "_clean_selected", set())
        available = {item["path"] for item in plan["items"] if not item.get("blocked")}
        self._clean_selected = {path for path in selected if path in available}
        columns = [("Item", 32, 5), ("Category", 12, 4), ("Size", 10, 4), ("State", 18, 3)]
        blocks = [self._block("action", label="Review selected cleanup",
                              action="maintenance-action", sub="clean", button=True,
                              right=f"{len(self._clean_selected)} selected"),
                  self._block("table_header", columns=columns)]
        for item in plan["items"]:
            blocked = item.get("blocked")
            chosen = item["path"] in self._clean_selected and not blocked
            state = "Blocked" if blocked else ("Selected" if chosen else "Available")
            name = item.get("name") or Path(item["path"]).name
            if "/commands/" in item["path"]:
                name += " (wrapper)"
            blocks.append(self._block(
                "table_row", columns=columns,
                cells=[self._checkbox("on" if chosen else "off") + " " + name,
                       item["category"], human_size(item["size"]), state],
                payload={"kind": "clean", "item": item},
                role="warning" if blocked else "body"))
        notices = plan.get("notices", [])
        manual = [notice for notice in notices if notice.startswith("Keep manual Mason")]
        if manual:
            blocks.append(self._block("note", text=f"{len(manual)} manual/unknown Mason packages are "
                                                   "retained (see Dependencies)."))
        for notice in notices:
            if notice not in manual:
                blocks.append(self._block("note", text=notice))
        if plan.get("blocked"):
            blocks.append(self._status_block("Live components block private and Mason removal: "
                                             + plan["blocked"], "warning"))
        if not plan["items"]:
            blocks.append(self._block("note", text="Nothing cleanable was found."))
        return blocks

    def _uninstall_plan(self):
        selected = set(getattr(self, "_uninstall_selected", set()))
        shared = set(getattr(self, "_uninstall_shared", set()))
        categories = ["links", "runtime", "cache", "state", "recovery", "config",
                      "ownership", "manual-mason"]
        try:
            plan = renorm_maintenance.plan_uninstall(
                self.app, remove=selected, keep=set(categories) - selected,
                remove_shared=shared, confirm_shared=True)
            return plan, None
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            return None, str(error)

    def _maintenance_uninstall_blocks(self):
        plan, error = self._uninstall_plan()
        if error:
            return [self._status_block("Uninstall plan unavailable: " + error, "error")]
        selected = set(getattr(self, "_uninstall_selected", set()))
        shared = set(getattr(self, "_uninstall_shared", set()))
        blocks = [self._block("action", label="Review uninstall",
                              action="maintenance-action", sub="uninstall", button=True,
                              right=f"{len(selected)} categories")]
        for blocker in plan.get("blockers", []):
            blocks.append(self._status_block(blocker, "warning"))
        if plan.get("blockers"):
            blocks.append(self._block("blank"))
        blocks.append(self._block("section", text="Categories",
                                  note="Runtime and configuration require an external terminal."))
        for name in ("links", "runtime", "cache", "state", "recovery", "config",
                     "ownership", "manual-mason"):
            external = name in ("runtime", "config")
            blocks.append(self._block(
                "check", state="off" if external else ("on" if name in selected else "off"),
                label=name.replace("-", " ").title(),
                detail=self._uninstall_description(name), indent=0,
                right="External terminal" if external else
                      ("Selected" if name in selected else "Retained"),
                payload={"kind": "uninstall-category", "name": name}))
        private = list(plan.get("private", []))
        if not private:
            try:
                private = sorted(self._deps().private_tools())
            except (OSError, RuntimeError, sp.SubprocessError):
                private = []
        if private:
            blocks.append(self._block("blank"))
            blocks.append(self._block("section", text="Private Dependencies",
                                      note="Migrate before removing the runtime."))
            for name in private:
                blocks.append(self._block("action", label=f"Migrate {name} to Shared",
                                          detail="Run the reviewed migration before uninstall.",
                                          action="uninstall-migrate", name=name))
        if plan.get("eligible_shared"):
            blocks.append(self._block("blank"))
            blocks.append(self._block("section", text="Shared Releases",
                                      note="Optional verified RenormTerm-owned releases."))
            for name in plan["eligible_shared"]:
                blocks.append(self._block(
                    "check", state="on" if name in shared else "off",
                    label=name, detail="Remove shared release after uninstall", indent=0,
                    payload={"kind": "uninstall-shared", "name": name}))
        if plan.get("manual_mason"):
            blocks.append(self._block("blank"))
            blocks.append(self._block("note", text="Manual Mason packages: "
                                                   + ", ".join(plan["manual_mason"])
                                                   + ". Select manual-mason explicitly to remove them."))
        return blocks

    @staticmethod
    def _uninstall_description(name):
        return {
            "links": "Deployment links",
            "runtime": "Private runtime; use an external terminal",
            "cache": "Caches and compiled Lua",
            "state": "Transient editor state",
            "recovery": "Saved project and terminal recovery data",
            "config": "User configuration; use an external terminal",
            "ownership": "Shared dependency ownership records",
            "manual-mason": "Manual or unverified Mason packages",
        }.get(name, name)

    # -- drawing -----------------------------------------------------------

    def _put(self, y, x, text, role="body"):
        if self._screen is None:
            return
        height, width = self._screen.getmaxyx()
        if y < 0 or y >= height or x >= width:
            return
        text = clip(text, max(0, width - x))
        try:
            self._screen.addstr(y, x, text, self.styles.get(role, self.styles["body"]))
        except curses.error:
            pass

    def _fill(self, y, x, width, role):
        if width > 0:
            self._put(y, x, " " * width, role)

    def _line(self, y, x, width, role="border"):
        if width > 0:
            self._put(y, x, self._glyph("─", "-") * width, role)

    def _pad(self, text, width):
        text = clip(str(text), width)
        return text + " " * max(0, width - display_width(text))

    def _word_wrap(self, text, width):
        words = clean(text).split()
        if not words:
            return [""]
        lines = []
        current = ""
        for word in words:
            if display_width(word) > width:
                if current:
                    lines.append(current)
                    current = ""
                lines.extend(wrap(word, width))
                continue
            candidate = word if not current else current + " " + word
            if display_width(candidate) <= width:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
        return lines

    def _table_layout(self, columns, width):
        active = list(columns)
        while len(active) > 1:
            total = sum(size for _title, size, _priority in active) + 2 * (len(active) - 1)
            if total <= width:
                break
            drop = min(range(1, len(active)), key=lambda index: (active[index][2], -index))
            active.pop(drop)
        starts = []
        used = 0
        for _title, size, _priority in active:
            starts.append(used)
            used += size + 2
        return active, starts

    def _table_row_text(self, columns, cells):
        active, starts = self._table_layout(columns, 10 ** 6)
        parts = []
        for index, (_title, size, _priority) in enumerate(active):
            cell = cells[index] if index < len(cells) else ""
            parts.append(self._pad(cell, size))
        return "  ".join(parts).rstrip()

    def _display_block(self, block, width, narrow):
        kind = block.get("type")
        role = block.get("role", "body")
        if kind == "blank":
            return [("", "body")]
        if kind == "section":
            lines = [("", "body"), (block.get("text", ""), "title")]
            if block.get("note"):
                lines.extend((line, "hint")
                             for line in self._word_wrap(block["note"], max(1, width)))
            return lines
        if kind == "status":
            symbol = {"ok": self._glyph("●", "+"), "warning": "!",
                      "error": self._glyph("×", "x"), "note": self._glyph("·", ".")}.get(
                block.get("status"), ".")
            status_role = {"ok": "success", "warning": "warning", "error": "error"}.get(
                block.get("status"), "hint")
            text = block.get("text", "")
            wrapped = self._word_wrap(text, max(1, width - 2))
            lines = [(symbol + " " + wrapped[0], status_role)]
            lines.extend(("  " + line, status_role) for line in wrapped[1:])
            return lines
        if kind == "table_header":
            if narrow:
                return []
            active, starts = self._table_layout(block.get("columns", []), width)
            if not active:
                return []
            header = "  ".join(self._pad(title, size) for title, size, _ in active).rstrip()
            return [(header, "hint"), (self._glyph("─", "-") * min(width, sum(
                size for _title, size, _priority in active) + 2 * (len(active) - 1)), "border")]
        if kind == "table_row":
            columns = block.get("columns", [])
            cells = list(block.get("cells", []))
            if block.get("staged") and cells:
                cells[0] = str(cells[0]) + " *"
            if narrow:
                title = cells[0] if cells else ""
                detail = "  ·  ".join(str(cell) for cell in cells[1:] if cell not in ("", None))
                lines = [(clip(title, width), role)]
                if detail:
                    lines.extend((line, "hint") for line in self._word_wrap(detail, max(1, width)))
                return lines
            active, _starts = self._table_layout(columns, width)
            parts = []
            for index, (_title, size, _priority) in enumerate(active):
                cell = cells[index] if index < len(cells) else ""
                parts.append(self._pad(cell, size))
            return [("  ".join(parts).rstrip(), role)]
        if kind == "check":
            prefix = block.get("prefix")
            state = block.get("state", "off")
            mark = self._checkbox(state)
            label = block.get("label", "")
            line = " " * block.get("indent", 0)
            if prefix:
                line += prefix + " "
            line += mark + " " + label
            right = block.get("right") or ""
            if block.get("staged"):
                right = self._glyph("●", "*") + " " + right if right else self._glyph("●", "*")
            lines = [(line, role)]
            if right:
                target = min(width, 80)
                if display_width(line) + display_width(right) + 2 <= target:
                    lines[0] = (line + " " * (target - display_width(line) - display_width(right))
                                + right, role)
                else:
                    lines.append((" " * (block.get("indent", 0) + 6) + right, "hint"))
            if block.get("detail"):
                prefix = " " * (block.get("indent", 0) + 6)
                lines.extend((prefix + line, "hint") for line in
                             self._word_wrap(block["detail"], max(1, width - len(prefix))))
            return lines
        if kind == "action":
            label = block.get("label", "")
            right = block.get("right") or ""
            if block.get("button"):
                text = "[ " + label + " ]"
                if right:
                    text += "  " + right
                return [(text, "title" if role == "body" else role)]
            lines = [("  " + label, role)]
            if block.get("detail"):
                lines.extend(("    " + line, "hint") for line in
                             self._word_wrap(block["detail"], max(1, width - 4)))
            return lines
        if kind == "kv_grid":
            return self._kv_lines(block.get("groups", []), width, narrow)
        if kind == "bar":
            label = block.get("label", "")
            total = max(1, block.get("total", 1))
            value = block.get("value", 0)
            width_bar = max(8, min(24, width - 34))
            filled = int(round(width_bar * value / total)) if total else 0
            bar = self._glyph("█", "#") * filled + self._glyph("░", "-") * (width_bar - filled)
            text = f"{label:<18} {bar} {human_size(value):>9}"
            return [(text, "body")]
        if kind == "note":
            return [(line, "hint") for line in self._word_wrap(block.get("text", ""), max(1, width))]
        if kind == "text":
            return [(line, role) for line in self._word_wrap(block.get("text", ""), max(1, width))]
        return []

    def _kv_lines(self, groups, width, narrow):
        if not groups:
            return []
        prepared = []
        for group in groups:
            pairs = group.get("pairs", [])
            key_width = max((display_width(key) for key, _value in pairs), default=0)
            group_width = key_width + 2 + max(
                (display_width(str(value)) for _key, value in pairs), default=0)
            prepared.append((group, pairs, key_width, group_width))
        lines = []
        two_columns = (not narrow and len(prepared) > 1
                       and sum(item[3] + 4 for item in prepared[:2]) <= width)
        if two_columns:
            left, right = prepared[:2]
            lines.append((left[0].get("title", ""), "title"))
            lines.append((" " * (left[3] + 4) + right[0].get("title", ""), "title"))
            for index in range(max(len(left[1]), len(right[1]))):
                row = ""
                for group, pairs, key_width, group_width in (left, right):
                    if index < len(pairs):
                        key, value = pairs[index]
                        cell = self._pad(key, key_width) + "  " + str(value)
                        row += self._pad(cell, group_width) + "    "
                lines.append((row.rstrip(), "body"))
        else:
            for group, pairs, key_width, _group_width in prepared:
                lines.append((group.get("title", ""), "title"))
                for key, value in pairs:
                    lines.append((self._pad(key, key_width) + "  " + str(value), "body"))
                lines.append(("", "body"))
        return lines

    def _draw(self, loading=None):
        screen = self._screen
        if screen is None:
            return
        height, width = screen.getmaxyx()
        screen.bkgdset(" ", self.styles["body"])
        screen.erase()
        self._row_positions = {}
        self._nav_positions = {}
        if height < 5 or width < 20:
            return
        title = "RenormTerm Manager"
        self._put(0, 1, title, "title")
        breadcrumb = "  " + self._breadcrumb()
        if 2 + display_width(title) + display_width(breadcrumb) < width - 18:
            self._put(0, 2 + display_width(title), clip(breadcrumb, width - 4), "hint")
        right = (self._glyph("●", "*") + " Unsaved") if self._dirty() else ""
        if right:
            self._put(0, width - display_width(right) - 1, right, "warning")
        self._line(1, 0, width)
        if loading:
            self._put(max(3, height // 2), 2, loading, "hint")
            self._put(height - 1, 2, "q Close", "hint")
            return
        wide = self._wide(width)
        body_top = 3
        if not wide:
            self._draw_tabs(2, width)
        body_bottom = height - 2
        if wide:
            nav_width = 20
            nav_x = 1
            self._draw_nav(body_top, nav_x, nav_width, body_bottom - body_top)
            for y in range(body_top, body_bottom):
                self._put(y, nav_x + nav_width + 1, self._glyph("│", "|"), "border")
            content_x = nav_x + nav_width + 4
            content_width = width - content_x - 2
        else:
            content_x = 2
            content_width = width - 4
        self._put(body_top, content_x, self._section_title(), "title")
        description = self._word_wrap(self._section_description(), content_width)[:2]
        for offset, line in enumerate(description):
            self._put(body_top + 1 + offset, content_x, line, "hint")
        blocks = self._rows()
        self._draw_blocks(body_top + 2 + len(description), content_x, content_width,
                          body_bottom, blocks)
        if self.notice:
            self._put(height - 2, 2, clip(self.notice, width - 4),
                      self.notice_role if self.notice_role != "hint" else "hint")
        else:
            self._line(height - 2, 0, width)
        self._draw_footer(height - 1, width)

    def _draw_tabs(self, y, width):
        page = self._top_page()
        labels = [("overview", "1 Overview"), ("features", "2 Features"),
                  ("dependencies", "3 Dependencies"), ("maintenance", "4 Maintenance")]
        if width < 56:
            labels = [("overview", "1 Ov"), ("features", "2 Fe"),
                      ("dependencies", "3 De"), ("maintenance", "4 Ma")]
        x = 2
        for identifier, label in labels:
            if x + display_width(label) + 2 > width:
                break
            role = "selected" if page == identifier else "hint"
            self._put(y, x, " " + label + " ", role)
            x += display_width(label) + 3

    def _draw_nav(self, top, x, width, height):
        items = self._nav()
        selected = self.nav_index
        offset = max(0, min(selected, len(items) - height))
        for line, index in enumerate(range(offset, min(len(items), offset + height))):
            item = items[index]
            y = top + line
            active = index == selected
            role = "selected" if active and self.focus == "nav" else (
                "title" if active else "body")
            if active and self.focus == "content":
                role = "title"
            label = item["label"]
            self._put(y, x, " ", "body")
            self._put(y, x + 1, self._glyph("▌", ">") if active else " ", "title" if active else "body")
            self._put(y, x + 3, clip(label, width - 3), role)
            self._nav_positions[y] = index

    def _draw_blocks(self, top, x, width, bottom, blocks):
        state = self.views.setdefault(self._view_key(), {"index": 0, "offset": 0})
        selectable = [index for index, block in enumerate(blocks) if block.get("payload")]
        previous_id = state.get("id")
        if previous_id is not None:
            match = next((index for index, block in enumerate(blocks)
                          if self._block_id(block) == previous_id), None)
            if match is not None:
                state["index"] = match
            else:
                state.pop("id", None)
        if selectable:
            state["index"] = min(state.get("index", 0), len(blocks) - 1)
            if state["index"] not in selectable:
                state["index"] = self._nearest_selectable(selectable, state["index"])
        heights = [len(self._display_block(block, width, not self._wide(
            self._screen.getmaxyx()[1]))) for block in blocks]
        available = bottom - top
        if available <= 0:
            return
        if not blocks:
            return
        if (state.get("index", 0) == 0 and 0 not in selectable
                and sum(heights) <= available and selectable):
            state["index"] = selectable[0]
        selected = state.get("index", 0)
        if selected in selectable:
            state["id"] = self._block_id(blocks[selected])
        if selected in selectable:
            while state["offset"] > selected:
                state["offset"] = max(0, state["offset"] - 1)
            used = sum(heights[state["offset"]:selected + 1])
            while used > available and state["offset"] < selected:
                used -= heights[state["offset"]]
                state["offset"] += 1
        else:
            state["offset"] = max(0, min(state.get("offset", 0), len(blocks) - 1))
        y = top
        index = state["offset"]
        narrow = not self._wide(self._screen.getmaxyx()[1])
        while index < len(blocks) and y < bottom:
            block = blocks[index]
            active = self.focus == "content" and index == state.get("index") and block.get("payload")
            lines = self._display_block(block, width, narrow)
            if active:
                for offset in range(min(len(lines), bottom - y)):
                    self._fill(y + offset, x, width, "selected")
                if x >= 2:
                    self._put(y, x - 2, self._glyph("›", ">"), "title")
            for offset, (line, role) in enumerate(lines):
                if y + offset >= bottom:
                    break
                self._put(y + offset, x, clip(line, width), "selected" if active else role)
                self._row_positions[y + offset] = index
            y += len(lines)
            index += 1

    def _draw_footer(self, y, width):
        page = self._top_page()
        if self.focus == "nav":
            hints = "Tab Focus   ↑↓ Move   Enter Open   / Search   q Close"
        elif self.detail is not None:
            hints = "↑↓ Move   Enter Select   Esc Back   q Close"
        elif page == "overview":
            hints = "↑↓ Move   Enter Details   Tab Nav   / Search   q Close"
        elif page == "features":
            hints = "↑↓ Move   Enter Expand   Space Toggle   a Review   q Close"
        elif page == "dependencies":
            hints = "↑↓ Move   Enter Details   Space Policy   a Review   q Close"
        elif self.section[1] == "diagnostics":
            hints = "↑↓ Move   Enter Select   r Run Again   Esc Back   q Close"
        elif self.section[1]:
            hints = "↑↓ Move   Space Select   Enter Review   Esc Back   q Close"
        else:
            hints = "↑↓ Move   Enter Open   / Search   q Close"
        if self.focus == "content" and not any(row.get("payload") for row in self._rows()):
            hints = "↑↓ Scroll   " + ("Esc Back   " if self.section[1] else "") + "q Close"
        if not self._wide(width):
            short = {
                "overview": "↑↓ Move  Enter  q Close",
                "features": "↑↓ Move  Space  a Review  q",
                "dependencies": "↑↓ Move  Enter  q Close",
                "maintenance": "↑↓ Move  Enter  q Close",
            }.get(page, "↑↓ Move  Enter  Esc  q")
            if self.detail is not None:
                short = "↑↓ Move  Enter  Esc  q"
            elif self.section[1]:
                short = "↑↓ Move  Space  Enter  Esc"
            hints = short
        self._put(y, 2, clip(hints, width - 4), "hint")

    # -- navigation and input ---------------------------------------------

    def _handle(self, key):
        if key != curses.KEY_RESIZE and self.notice:
            self.notice = ""
        if key == curses.KEY_RESIZE:
            return False
        width = self._screen.getmaxyx()[1]
        if not self._wide(width) and key not in ("1", "2", "3", "4"):
            self.focus = "content"
        if isinstance(key, str) and key in ("1", "2", "3", "4"):
            sections = {"1": ("overview", None), "2": ("features", None),
                        "3": ("dependencies", None), "4": ("maintenance", None)}
            self.section = sections[key]
            self.nav_index = self._nav_section_index(self.section)
            self.detail = None
            self.focus = "content"
            self._set_notice("")
            return False
        if key in ("q", "Q"):
            return self._quit_flow()
        if key in ("\x1b", ESCAPE):
            if self.detail is not None:
                self.detail = None
                self.focus = "content"
                return False
            if self.section[1]:
                self.section = (self.section[0], None)
                self.focus = "content"
                return False
            return self._quit_flow()
        if key in ("\t",):
            if self._wide(width):
                self.focus = "content" if self.focus == "nav" else "nav"
            else:
                self.focus = "content"
            return False
        if key == "a":
            return self._apply_key()
        if key == "i":
            self._info_current()
            return False
        if key == "r":
            if self.config_conflict:
                choice = self._confirm(
                    "Configuration changed",
                    ["The authoritative configuration changed in another session.",
                     "Reload it and discard the staged changes?"],
                    "Reload", dangerous=True)
                if choice == "reload":
                    self._reload_config()
                    self._refresh(initial=True)
                    self._set_notice("Reloaded configuration from disk")
                return False
            if self._top_page() == "maintenance" and self.section[1] == "diagnostics":
                self._draw("Running diagnostics…")
                self._screen.refresh()
                self._run_diagnostics()
                self._rows_cache.clear()
                self._set_notice("Diagnostics rerun")
            else:
                self._refresh()
                self._rows_cache.clear()
                self._set_notice("Reloaded")
            return False
        if key == "o":
            self._show_last_output()
            return False
        if key == "?":
            self._help()
            return False
        if key == "/":
            self._search()
            return False
        if key in (curses.KEY_UP, "k"):
            self._move(-1)
            return False
        if key in (curses.KEY_DOWN, "j"):
            self._move(1)
            return False
        if key in (curses.KEY_LEFT, "h", curses.KEY_BTAB):
            if self.focus == "content":
                if not self._wide(width):
                    if self.detail is not None:
                        self.detail = None
                    elif self.section[1]:
                        self.section = (self.section[0], None)
                    return False
                self.focus = "nav"
            return False
        if key in (curses.KEY_RIGHT, "l"):
            if self.focus == "nav":
                self.focus = "content"
            return False
        if key in (curses.KEY_PPAGE,):
            self._move(-self._page())
            return False
        if key in (curses.KEY_NPAGE,):
            self._move(self._page())
            return False
        if key in (curses.KEY_HOME,):
            self._move_to(0)
            return False
        if key in (curses.KEY_END,):
            self._move_to(10 ** 6)
            return False
        if key in ("\n", "\r", curses.KEY_ENTER):
            self._activate_current()
            return False
        if key == " ":
            self._toggle_current()
            return False
        if key == curses.KEY_MOUSE:
            self._mouse()
            return False
        if self._top_page() == "dependencies" and self.focus == "content":
            self._handle_dependency_key(key)
        return False

    def _page(self):
        height, _ = self._screen.getmaxyx()
        return max(1, height - 7)

    def _current_state(self):
        return self.views.setdefault(self._view_key(), {"index": 0, "offset": 0})

    def _rows(self):
        return self._section_rows()

    def _section_rows(self):
        key = self._view_key() + (self._dirty(), self.config_conflict)
        if key in self._rows_cache:
            return self._rows_cache[key]
        if self.detail is not None:
            blocks = self._detail_blocks()
        elif self._top_page() == "overview":
            blocks = self._overview_blocks()
        elif self._top_page() == "features":
            blocks = self._feature_blocks()
        elif self._top_page() == "dependencies":
            blocks = self._dependency_blocks()
        else:
            blocks = self._maintenance_blocks()
        self._rows_cache[key] = blocks
        return blocks

    def _move(self, delta):
        if self.focus == "nav":
            self.nav_index = max(0, min(len(self._nav()) - 1, self.nav_index + delta))
            self.section = self._nav()[self.nav_index]["section"]
            self.detail = None
            return
        rows = self._rows()
        state = self._current_state()
        selectable = [index for index, row in enumerate(rows) if row.get("payload")]
        if not selectable:
            state["offset"] = max(0, min(len(rows) - 1, state.get("offset", 0) + delta))
            return
        index = state.get("index", 0)
        if index not in selectable:
            state["index"] = selectable[0] if delta >= 0 else selectable[-1]
            return
        position = selectable.index(index)
        position = max(0, min(len(selectable) - 1, position + delta))
        state["index"] = selectable[position]
        state["id"] = self._block_id(rows[state["index"]])

    def _move_to(self, position):
        rows = self._rows()
        selectable = [index for index, row in enumerate(rows) if row.get("payload")]
        if not selectable:
            return
        state = self._current_state()
        state["index"] = selectable[0] if position == 0 else selectable[-1]
        state["id"] = self._block_id(rows[state["index"]])

    def _activate_current(self):
        if self.focus == "nav":
            self.section = self._nav()[self.nav_index]["section"]
            self.detail = None
            self.focus = "content"
            return
        rows = self._rows()
        state = self._current_state()
        if not rows or state.get("index", 0) >= len(rows):
            return
        block = rows[state["index"]]
        payload = block.get("payload") or {}
        if not payload:
            if self.detail is None and self._top_page() == "overview":
                self._run_action({"action": "overview-details"})
            return
        kind = payload.get("kind")
        if kind == "language":
            self._toggle_expansion(payload["id"])
            return
        if kind in ("feature", "component", "tool", "python", "mason"):
            self._open_detail(payload)
            return
        if kind == "maintenance":
            self.section = ("maintenance", payload["sub"])
            self.detail = None
            self.focus = "content"
            return
        if kind == "action":
            self._run_action(payload)
            return
        if kind in ("update", "clean", "relocate", "uninstall-category", "uninstall-shared"):
            self._toggle_selection(payload)
            return
        if kind == "duplicate":
            self._duplicate_flow(payload["item"])
            return
        if kind == "uninstall-migrate":
            self._migrate_uninstall(payload["name"])
            return
        if kind == "detail-action":
            self._detail_action(payload)
            return
        if kind == "relocate-disabled":
            self._set_notice("This shared release is current or cannot be relocated safely",
                             "warning")
            return

    def _toggle_current(self):
        if self.focus == "nav":
            return
        rows = self._rows()
        state = self._current_state()
        if not rows or state.get("index", 0) >= len(rows):
            return
        block = rows[state["index"]]
        payload = block.get("payload") or {}
        kind = payload.get("kind")
        if kind == "feature":
            self._toggle_feature(payload["id"])
        elif kind == "language":
            self._toggle_language(payload["id"])
        elif kind == "component":
            self._toggle_component(payload["id"], payload["role"])
        elif kind == "tool":
            self._cycle_policy(payload["name"])
            self._rows_cache.clear()
        elif kind in ("update", "clean", "relocate", "uninstall-category", "uninstall-shared"):
            self._toggle_selection(payload)
        elif kind == "action":
            return
        else:
            self._activate_current()

    def _toggle_selection(self, payload):
        kind = payload.get("kind")
        if kind == "update":
            selected = set(getattr(self, "_update_selected", set()))
            selected.symmetric_difference_update({payload["name"]})
            self._update_selected = selected
        elif kind == "clean":
            item = payload["item"]
            if item.get("blocked"):
                self._set_notice("This item is blocked by running work", "warning")
                return
            selected = set(getattr(self, "_clean_selected", set()))
            selected.symmetric_difference_update({item["path"]})
            self._clean_selected = selected
        elif kind == "relocate":
            selected = set(getattr(self, "_relocate_selected", set()))
            selected.symmetric_difference_update({payload["name"]})
            self._relocate_selected = selected
        elif kind == "uninstall-category":
            name = payload["name"]
            if name in ("runtime", "config"):
                self._set_notice("Full uninstall must be run from an external terminal", "warning")
                return
            selected = set(getattr(self, "_uninstall_selected", set()))
            selected.symmetric_difference_update({name})
            self._uninstall_selected = selected
        elif kind == "uninstall-shared":
            selected = set(getattr(self, "_uninstall_shared", set()))
            selected.symmetric_difference_update({payload["name"]})
            self._uninstall_shared = selected
        self._rows_cache.clear()

    def _toggle_expansion(self, identifier):
        if identifier in self.expanded_languages:
            self.expanded_languages.remove(identifier)
        else:
            self.expanded_languages.add(identifier)
        self._rows_cache.clear()

    def _run_action(self, payload):
        action = payload.get("action")
        if action == "config-review":
            self._config_review()
        elif action == "overview-details":
            status = self._status() or {}
            python = status.get("python", {})
            effective = python.get("effective") or {}
            self._text_view("Installation details", [
                ("title", "Installation details"),
                ("body", "Revision: " + self.revision),
                ("body", "Full revision: " + (self._full_revision() or "unavailable")),
                ("body", "Branch: " + (self.branch or "unknown")),
                ("body", "Configuration: " + str(renorm_config.config_path(self.app))),
                ("body", "Configuration source: " + self.config_source),
                ("body", "Python Runtime: " + str(effective.get("path") or "unavailable")),
                ("body", "Python Provider: " + str(effective.get("source") or "unknown")),
                ("body", "Python Policy: " + str(
                    python.get("configuration", {}).get("mode", "auto"))),
            ])
        elif action == "maintenance":
            self.section = ("maintenance", payload["sub"])
            self.detail = None
            self.focus = "content"
            if payload.get("sub") == "diagnostics" and not hasattr(self, "_diagnostics"):
                self._draw("Running diagnostics…")
                self._screen.refresh()
                self._run_diagnostics()
        elif action == "maintenance-action":
            self._maintenance_action(payload["sub"])
        elif action == "diagnostics-output":
            self._show_diagnostics_output()
        elif action == "diagnostics-run":
            self._draw("Running diagnostics…")
            self._screen.refresh()
            self._run_diagnostics()
            self._rows_cache.clear()
            self._set_notice("Diagnostics rerun")
        elif action == "policy":
            self._policy_modal(payload["name"])
        elif action == "migrate":
            self._migrate_tool(payload["name"])
        elif action == "remove-mason":
            self._mason_remove(payload["name"])
        elif action == "select-python":
            self._python_picker()
        elif action == "back":
            self.detail = None
            self.focus = "content"
        elif action == "uninstall-migrate":
            self._migrate_uninstall(payload["name"])
        elif action == "toggle-feature":
            self._toggle_feature(payload["id"])
        elif action == "toggle-component":
            self._toggle_component(payload["id"], payload["role"])
        elif action == "toggle-language":
            self._toggle_language(payload["id"])
        elif action == "review-update":
            self._maintenance_action("update")
        elif action == "review-clean":
            self._maintenance_action("clean")
        elif action == "review-relocate":
            self._maintenance_action("relocate")
        elif action == "review-uninstall":
            self._maintenance_action("uninstall")

    def _info_current(self):
        rows = self._rows()
        state = self._current_state()
        if not rows or state.get("index", 0) >= len(rows):
            return
        payload = rows[state["index"]].get("payload") or {}
        if payload.get("kind") in ("feature", "component", "language", "tool", "python", "mason"):
            self._open_detail(payload)
        elif payload.get("kind") == "update":
            self._update_detail(payload["name"])
        elif payload.get("kind") == "clean":
            item = payload["item"]
            self._text_view("Clean item", [
                ("title", item.get("name") or item["path"]),
                ("body", "Category: " + item["category"]),
                ("body", "Path: " + item["path"]),
                ("body", "Size: " + human_size(item["size"])),
                ("body", "Description: " + item["description"]),
                ("warning", "Blocked: " + item["blocked"]) if item.get("blocked") else ("hint", ""),
            ])
        else:
            self._activate_current()


    def _update_detail(self, name):
        deps = self._deps()
        release = deps.releases.get(name) or {}
        saved = deps.saved()
        selected = (saved.get("selected") or {}).get(name)
        installed_pin = (saved.get("releases") or {}).get(name)
        shared = name not in installed_pin and name in {
            item["name"] for item in (self._status() or {}).get("shared", [])}
        if shared:
            installed_pin = ((deps.records.get("files") or {}).get(name) or {}).get("sha256")
        self._text_view("Update details", [
            ("title", name),
            ("body", "Installed version: " + self._installed_version(name, shared)),
            ("body", "Target version: " + self._release_version(name)),
            ("body", "Installed archive pin: " + (installed_pin or "Unknown")),
            ("body", "Target archive pin: " + (release.get("sha256") or "Unknown")),
            ("body", "Reason: " + self._refresh_reason(name, shared)),
            ("body", "Selected path: " + (str(selected) if selected else "Unknown")),
            ("body", "Source: " + ("Shared release" if shared else "Private release")),
        ])

    def _search(self):
        rows = self._rows()
        items = []
        for index, row in enumerate(rows):
            if not row.get("payload"):
                continue
            if row.get("type") == "table_row":
                label = "  ".join(str(cell) for cell in row.get("cells", []))
            else:
                label = row.get("label") or row.get("text") or ""
            items.append((index, label))
        if not items:
            return
        value = self._prompt.choose("Search", items)
        if value is None:
            return
        self.focus = "content"
        state = self._current_state()
        state["index"] = value
        state["offset"] = value
        state["id"] = self._block_id(rows[value])

    def _mouse(self):
        try:
            _, x, y, _, event = curses.getmouse()
        except curses.error:
            return
        height, width = self._screen.getmaxyx()
        wide = self._wide(width)
        if event & curses.BUTTON4_PRESSED:
            delta = -1
        elif event & getattr(curses, "BUTTON5_PRESSED", 0):
            delta = 1
        else:
            delta = 0
        if delta:
            if wide and x < 22:
                self.focus = "nav"
                self._move(delta)
            else:
                self.focus = "content"
                self._move(delta)
            return
        if not (event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED)):
            return
        if wide and x < 22:
            index = self._nav_positions.get(y)
            if index is None:
                return
            self.nav_index = index
            self.section = self._nav()[index]["section"]
            self.detail = None
            self.focus = "nav"
            return
        if not wide and y == 2:
            labels = [("overview", "1 Overview"), ("features", "2 Features"),
                      ("dependencies", "3 Dependencies"), ("maintenance", "4 Maintenance")]
            if width < 56:
                labels = [("overview", "1 Ov"), ("features", "2 Fe"),
                          ("dependencies", "3 De"), ("maintenance", "4 Ma")]
            offset = 2
            for identifier, label in labels:
                end = offset + display_width(label) + 1
                if offset <= x <= end:
                    self.section = (identifier, None)
                    self.nav_index = self._nav_section_index(self.section)
                    self.detail = None
                    self.focus = "content"
                    return
                offset = end + 1
            return
        index = self._row_positions.get(y)
        if index is None:
            return
        rows = self._rows()
        state = self._current_state()
        if state.get("index") == index and event & curses.BUTTON1_CLICKED:
            self.focus = "content"
            self._activate_current()
        else:
            self.focus = "content"
            state["index"] = index
            state["id"] = self._block_id(rows[index])

    def _quit_flow(self):
        if not self._dirty():
            return True
        choice = self._confirm(
            "Unsaved changes",
            ["Apply changes before closing Manager?"],
            "Cancel", dangerous=True,
            extra_options=[("apply", "Apply"), ("discard", "Discard"),
                           ("cancel", "Cancel")], default="cancel")
        if choice == "apply":
            self._config_review()
            return not self._dirty()
        if choice == "discard":
            self._reload_config()
            return True
        return False

    # -- detail pages ------------------------------------------------------

    def _detail_title(self):
        if not self.detail:
            return ""
        kind = self.detail.get("kind")
        if kind == "tool":
            entry = self.detail.get("entry") or {}
            return entry.get("label") or self.detail.get("name") or "Dependency"
        if kind == "mason":
            return self.detail.get("name") or "Mason package"
        if kind == "python":
            return "Python Runtime"
        if kind == "feature":
            return self.catalog.features[self.detail["id"]]["name"]
        if kind == "component":
            language = self.catalog.languages[self.detail["id"]]
            return f"{language['name']} {self._role_name(self.detail['role'])}"
        if kind == "language":
            return self.catalog.languages[self.detail["id"]]["name"]
        return "Details"

    def _detail_description(self):
        return "Inspect this item and choose an action."

    def _open_detail(self, payload):
        kind = payload.get("kind")
        if kind == "tool":
            self.detail = {"kind": "tool", "name": payload["name"],
                           "entry": payload["entry"]}
        elif kind == "mason":
            self.detail = {"kind": "mason", "name": payload["name"],
                           "entry": payload["entry"]}
        elif kind == "python":
            self.detail = {"kind": "python"}
        elif kind == "feature":
            self.detail = {"kind": "feature", "id": payload["id"]}
        elif kind == "component":
            self.detail = {"kind": "component", "id": payload["id"],
                           "role": payload["role"]}
        elif kind == "language":
            self.detail = {"kind": "language", "id": payload["id"]}
        self.focus = "content"

    def _detail_blocks(self):
        detail = self.detail or {}
        kind = detail.get("kind")
        if kind == "python":
            return self._python_detail_blocks()
        if kind == "feature":
            return self._feature_detail_blocks(detail["id"])
        if kind == "component":
            return self._component_detail_blocks(detail["id"], detail["role"])
        if kind == "language":
            return self._language_detail_blocks(detail["id"])
        if kind == "mason":
            return self._mason_detail_blocks(detail["name"], detail.get("entry") or {})
        return self._tool_detail_blocks(detail.get("name"), detail.get("entry") or {})

    def _tool_detail_blocks(self, name, entry):
        configured_policy = self._effective_policy(self.base_config, name)
        policy = self._effective_policy(self.stage, name)
        installed = bool(entry.get("installed", entry.get("source") is not None))
        duplicate = bool(entry.get("duplicate"))
        status = "error" if not installed else "warning" if duplicate else "ok"
        blocks = [self._status_block(
            "Missing" if not installed else "Duplicate copies" if duplicate else "Installed",
            status), self._block("blank")]
        groups = [{"title": "Summary", "pairs": [
            ("Version", self._short_version(entry.get("version"))),
            ("Configured Policy", configured_policy.title()),
            ("Pending Policy", policy.title() if policy != configured_policy else "None"),
            ("Effective Source", str(entry.get("source") or "Missing").title()),
            ("Backend", str(entry.get("backend") or "—")),
            ("Ownership", str(entry.get("ownership") or "unknown").title()),
            ("Compatibility", "Compatible" if entry.get("compatible", True) else "Incompatible"),
            ("Size", human_size(entry.get("size"))),
        ]}]
        blocks.append(self._block("kv_grid", groups=groups))
        blocks.append(self._block("section", text="Path"))
        blocks.append(self._block("text", text=str(entry.get("path") or "—")))
        blocks.append(self._block("section", text="Used By"))
        used = ", ".join(entry.get("used_by") or [])
        blocks.append(self._block("text", text=used or "Unused"))
        candidates = entry.get("candidates") or []
        if candidates:
            blocks.append(self._block("section", text="Candidates"))
            columns = [("Source", 10, 5), ("Backend", 16, 4), ("Ownership", 12, 3),
                       ("Version", 16, 2), ("Path", 42, 1)]
            blocks.append(self._block("table_header", columns=columns))
            for candidate in candidates:
                blocks.append(self._block("table_row", columns=columns,
                                          cells=[candidate.get("source", ""),
                                                 candidate.get("backend", ""),
                                                 candidate.get("ownership", ""),
                                                 self._short_version(candidate.get("version")),
                                                 candidate.get("path", "")]))
        blocks.append(self._block("blank"))
        if name in self.catalog.mason:
            options = self._policy_options(name)
            blocks.append(self._block("note", text=(
                "Policy options: " + ", ".join(options) + ". Shared is reused only when a "
                "compatible shared executable already exists; otherwise Auto installs a "
                "private Mason package.")))
        else:
            options = self._policy_options(name)
            capabilities = self._policy_capabilities(name)
            blocks.append(self._block("note", text=(
                "Policy options: " + ", ".join(options) if len(options) > 1 else
                "Shared and Private are unavailable for this tool.")))
            if not capabilities["shared"]:
                blocks.append(self._block("note", text="Shared is unavailable: no compatible "
                                                       "shared backend is available."))
            if not capabilities["private"]:
                blocks.append(self._block("note", text="Private is unavailable: no RenormTerm "
                                                       "private release or Mason backend exists."))
            if capabilities["shared_existing"] and not capabilities["shared_backend"]:
                blocks.append(self._block("note", text="An existing compatible shared tool can "
                                                       "be reused, but cannot be installed here."))
            if self.platform == "darwin" and name == "zellij":
                blocks.append(self._block("note", text="macOS keeps Zellij private for workspace "
                                                       "isolation."))
        source = entry.get("source")
        if (policy == "private" and source not in (None, "private")) or (
                policy == "shared" and source not in (None, "shared")):
            blocks.append(self._block("note", text="The configured policy differs from the "
                                                   "current source. RenormTerm keeps the existing "
                                                   "installation until you apply an explicit change."))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Change Policy", button=True,
                                  action="policy", name=name))
        if name in self._deps().releases and name not in self.catalog.mason:
            blocks.append(self._block("action", label="Migrate", button=True,
                                      action="migrate", name=name))
        if name in self.catalog.mason and name not in self._required(self.base_config):
            blocks.append(self._block("action", label="Remove Mason Package", button=True,
                                      action="remove-mason", name=name, role="error"))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _python_detail_blocks(self):
        report = (self._status() or {}).get("python") or {}
        effective = report.get("effective") or {}
        selection = report.get("configuration") or {}
        configured = self.base_config.get("python") or {"mode": "auto", "path": None}
        pending = self.stage.get("python") or {"mode": "auto", "path": None}
        status = "ok" if effective and effective.get("compatible") else "error"
        blocks = [self._status_block(
            "Available" if status == "ok" else "Unavailable", status),
            self._block("blank")]
        groups = [{"title": "Selection", "pairs": [
            ("Configured", str(configured.get("mode", "auto")).title()),
            ("Pending", str(pending.get("mode", "auto")).title()
             if pending != configured else "None"),
            ("Version", str(effective.get("version") or "Unavailable")),
            ("Provider", str(effective.get("source") or "Unavailable")),
            ("Compatibility", "Compatible" if effective.get("compatible") else "Unavailable"),
            ("Stability", "Stable" if effective.get("stable") else "Unstable"),
        ]}]
        blocks.append(self._block("kv_grid", groups=groups))
        blocks.append(self._block("section", text="Effective Path"))
        blocks.append(self._block("text", text=str(effective.get("path") or "Unavailable")))
        blocks.append(self._block("section", text="Configured Selection"))
        blocks.append(self._block("text", text=(
            str(configured.get("path")) if configured.get("path") else "Auto")))
        if pending != configured:
            blocks.append(self._block("status", text="Pending selection: "
                                                     + (str(pending.get("path"))
                                                        if pending.get("path") else "Auto"),
                                      status="warning"))
        if report.get("environment"):
            blocks.append(self._block("status", text="RENORM_PYTHON override: "
                                                     + report["environment"], status="warning"))
        if report.get("configured_error"):
            blocks.append(self._block("status", text="Configured path fallback: "
                                                     + report["configured_error"], status="warning"))
        blocks.append(self._block("note", text="This runtime launches RenormTerm. Python Language "
                                               "Support is configured under Features."))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Select Interpreter", button=True,
                                  action="select-python"))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _feature_detail_blocks(self, identifier):
        feature = self.catalog.features[identifier]
        enabled = self._feature_state(identifier)
        blocks = [self._status_block("Enabled" if enabled else "Disabled",
                                     "ok" if enabled else "note"), self._block("blank")]
        blocks.append(self._block("text", text=feature.get("description", "")))
        groups = [{"title": "Details", "pairs": [
            ("State", "On" if enabled else "Off"),
            ("Tools", ", ".join(feature.get("tools", []))),
            ("Used By", self._used_by(feature.get("tools", [])) or "This feature"),
        ]}]
        blocks.append(self._block("kv_grid", groups=groups))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Disable" if enabled else "Enable",
                                  button=True, action="toggle-feature", id=identifier))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _component_detail_blocks(self, identifier, role):
        language = self.catalog.languages[identifier]
        tools = language.get("components", {}).get(role, [])
        enabled = bool(self.stage["languages"].get(identifier, {}).get(role))
        blocks = [self._status_block("Enabled" if enabled else "Disabled",
                                     "ok" if enabled else "note"), self._block("blank")]
        groups = [{"title": "Details", "pairs": [
            ("Language", language["name"]),
            ("Component", self._role_name(role)),
            ("Tools", ", ".join(tools)),
            ("Used By", self._used_by(tools) or "This component"),
        ]}]
        blocks.append(self._block("kv_grid", groups=groups))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Disable" if enabled else "Enable",
                                  button=True, action="toggle-component",
                                  id=identifier, role=role))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _language_detail_blocks(self, identifier):
        language = self.catalog.languages[identifier]
        blocks = [self._block("text", text="Filetypes: " + ", ".join(
            language.get("filetypes", [])))]
        blocks.append(self._block("blank"))
        for role, tools in language.get("components", {}).items():
            enabled = bool(self.stage["languages"].get(identifier, {}).get(role))
            blocks.append(self._block(
                "check", state="on" if enabled else "off",
                label=self._role_name(role), detail=", ".join(tools),
                payload={"kind": "component", "id": identifier, "role": role}))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _mason_detail_blocks(self, name, entry):
        blocks = [self._status_block(
            "Manual / unverified" if entry.get("ownership") in ("user", "unknown")
            else "Managed", "warning" if entry.get("ownership") in ("user", "unknown")
            else "ok"), self._block("blank")]
        groups = [{"title": "Package", "pairs": [
            ("Version", self._short_version(entry.get("version"))),
            ("Ownership", str(entry.get("ownership") or "unknown").title()),
            ("Size", human_size(entry.get("size"))),
            ("Source", str(entry.get("package_source") or "Unverified")),
        ]}]
        blocks.append(self._block("kv_grid", groups=groups))
        blocks.append(self._block("section", text="Path"))
        blocks.append(self._block("text", text=str(entry.get("path") or "—")))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Remove Mason Package", button=True,
                                  action="remove-mason", name=name, role="error"))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _detail_action(self, payload):
        action = payload.get("action")
        if action == "back":
            self.detail = None
            self.focus = "content"
        else:
            self._run_action(payload)
    # -- actions -----------------------------------------------------------

    def _maintenance_plan(self, key, builder):
        if key not in self.plan_cache:
            try:
                self.plan_cache[key] = (builder(), None)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self.plan_cache[key] = (None, str(error))
        return self.plan_cache[key]

    def _run_diagnostics(self):
        import contextlib
        import io
        buffer = io.StringIO()
        code = 1
        summary = {"core": [], "optional": []}
        try:
            with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
                code = self.app.doctor(False)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            print(f"Doctor failed: {error}", file=buffer)
            code = 1
        try:
            plan = renorm_maintenance.plan_update(self.app)
            summary["core"] = plan["missing_core"]
            summary["optional"] = plan["missing_optional"]
        except (OSError, RuntimeError, ValueError, sp.SubprocessError):
            pass
        self._diagnostics = (code, buffer.getvalue(), summary)

    def _show_diagnostics_output(self):
        if not hasattr(self, "_diagnostics"):
            self._run_diagnostics()
        code, output, _summary = self._diagnostics
        self._text_view("Diagnostics output",
                        [("title", f"Doctor exit status: {code}")]
                        + [("body", line) for line in output.splitlines()])

    def _handle_dependency_key(self, key):
        rows = self._rows()
        state = self._current_state()
        if not rows or state.get("index", 0) >= len(rows):
            return
        payload = rows[state["index"]].get("payload") or {}
        if key == "p" and payload.get("kind") == "tool":
            self._policy_modal(payload["name"])
        elif key == "m" and payload.get("kind") == "tool":
            self._migrate_tool(payload["name"])
        elif key == "d" and payload.get("kind") == "mason":
            self._mason_remove(payload["name"])

    def _policy_modal(self, name):
        options = self._policy_options(name)
        current = self._effective_policy(self.stage, name)
        if len(options) <= 1:
            self._set_notice("Shared and Private are unavailable for this tool", "warning")
            return
        labels = []
        for value in options:
            suffix = " (current)" if value == current else ""
            labels.append((value, value.title() + suffix))
        value = self._modal(
            "Change Install Policy",
            ["Choose how RenormTerm should install this dependency.",
             "Auto prefers a compatible shared copy and falls back to a private release."],
            labels, default=current if current in options else "cancel",
            dangerous=False)
        if value is None or value == current:
            return
        policy = self.stage["dependencies"]
        default = policy.get("default", "auto")
        if value == default:
            policy.get("overrides", {}).pop(name, None)
        else:
            policy.setdefault("overrides", {})[name] = value
        self._after_edit()
        self._rows_cache.clear()
        self._set_notice(f"{name}: {value} (staged)")

    def _python_picker(self):
        report = (self._status() or {}).get("python") or {}
        items = [("auto", "Auto · " + join(
            (report.get("effective") or {}).get("version"),
            (report.get("effective") or {}).get("source")))]
        for candidate in report.get("candidates", []):
            items.append((candidate["path"], join(
                candidate.get("path"), candidate.get("version_text"),
                candidate.get("source"),
                "compatible" if candidate.get("compatible") else "incompatible",
                "stable" if candidate.get("stable") else "unstable")))
        value = self._prompt.choose("Python Runtime", items)
        if value is None:
            return
        if value == "auto":
            self.stage["python"] = {"mode": "auto", "path": None}
            self._set_notice("Python Runtime: Auto (staged)")
            self._rows_cache.clear()
            return
        candidate = next((item for item in report.get("candidates", [])
                          if item.get("path") == value), None)
        if candidate is None or not candidate.get("compatible"):
            self._set_notice("The selected interpreter is unavailable or incompatible", "warning")
            return
        if not candidate.get("stable"):
            choice = self._confirm(
                "Unstable Interpreter",
                ["This interpreter is a virtual environment or temporary runtime.",
                 "Use it explicitly for RenormTerm?"],
                "Cancel", dangerous=True,
                extra_options=[("use", "Use"), ("cancel", "Cancel")], default="cancel")
            if choice != "use":
                return
        self.stage["python"] = {"mode": "explicit", "path": candidate["path"]}
        self._set_notice("Python Runtime: " + candidate["path"] + " (staged)")
        self._rows_cache.clear()

    def _migrate_tool(self, name):
        if self._dirty():
            self._set_notice("Apply or discard staged changes before migrating dependencies", "warning")
            return
        deps = self._deps()
        if name in self.catalog.mason or name not in deps.releases:
            self._set_notice("Migration is available only for catalogued release-backed tools",
                             "warning")
            return
        entry = (self._tool_entries(self.base_config)[0].get(name) or {})
        current = entry.get("source")
        options = []
        if current != "shared":
            options.append(("shared", "Use Shared"))
        if current != "private":
            options.append(("private", "Use Private"))
        if not options:
            self._set_notice("No migration target is available", "warning")
            return
        target = self._modal("Migrate " + name,
                             ["Choose the copy to keep. The other verified copy is removed "
                              "by the existing migration transaction."],
                             options, default="cancel", dangerous=True)
        if target is None:
            return
        self._operation_review({"kind": "migration", "targets": {name: target}},
                               "Migrate " + name)

    def _mason_remove(self, name):
        if self._dirty():
            self._set_notice("Apply or discard staged configuration changes first", "warning")
            return
        self._operation_review({"kind": "mason-removal", "names": [name]},
                               "Remove Mason package " + name)

    def _maintenance_action(self, action):
        if action == "update":
            selected = sorted(getattr(self, "_update_selected", set()))
            plan, error = self._maintenance_plan(
                "update", lambda: renorm_maintenance.plan_update(self.app))
            if not selected and (error or not plan.get("plugins_sync")):
                self._set_notice("Select at least one update", "warning")
                return
            self._operation_review({"kind": "update", "only": selected}, "Update components")
        elif action == "clean":
            selected = sorted(getattr(self, "_clean_selected", set()))
            if not selected:
                self._set_notice("Select at least one cleanable item", "warning")
                return
            self._operation_review({"kind": "clean", "paths": selected}, "Clean up")
        elif action == "relocate":
            selected = sorted(getattr(self, "_relocate_selected", set()))
            if not selected:
                self._set_notice("Select at least one shared release", "warning")
                return
            self._operation_review({"kind": "relocation", "names": selected},
                                   "Relocate shared releases")
        elif action == "uninstall":
            selected = sorted(getattr(self, "_uninstall_selected", set()))
            if not selected:
                self._set_notice("Select at least one uninstall category", "warning")
                return
            if {"runtime", "config"} & set(selected):
                self._set_notice("Run the full uninstall from an external terminal", "warning")
                return
            shared = sorted(getattr(self, "_uninstall_shared", set()))
            request = {"kind": "uninstall", "remove": selected,
                       "keep": sorted(set(renorm_maintenance.CATEGORIES) - set(selected)),
                       "remove_shared": shared}
            self._operation_review(request, "Uninstall")

    def _duplicate_flow(self, item):
        if self._dirty():
            self._set_notice("Apply or discard staged changes before migrating a duplicate", "warning")
            return
        sources = {candidate.get("source") for candidate in item.get("candidates", [])}
        options = []
        if "shared" in sources:
            options.append(("shared", "Keep Shared"))
        if "private" in sources:
            options.append(("private", "Keep Private"))
        if not options:
            self._set_notice("No migration target is available", "warning")
            return
        target = self._modal("Duplicate " + item["name"],
                             ["Both private and shared copies are installed.",
                              "Choose the copy to keep. The other copy is removed by the "
                              "existing migration transaction."],
                             options, default="cancel", dangerous=True)
        if target is None:
            return
        self._operation_review({"kind": "migration", "targets": {item["name"]: target}},
                               "Migrate duplicate " + item["name"])

    def _migrate_uninstall(self, name):
        if self._dirty():
            self._set_notice("Apply or discard staged changes before migrating", "warning")
            return
        self._operation_review({"kind": "migration", "targets": {name: "shared"}},
                               "Migrate " + name + " to Shared")
    # -- apply flows -------------------------------------------------------

    def _apply_key(self):
        if self._dirty():
            self._config_review()
            return False
        if self._top_page() == "maintenance":
            sub = self.section[1]
            if sub in ("update", "clean", "relocate", "uninstall"):
                self._maintenance_action(sub)
        return False

    def _config_plan(self, prune):
        key = ("config", renorm_manager.canonical(self.stage), bool(prune))
        if key not in self.plan_cache:
            try:
                self.plan_cache[key] = (renorm_manager.config_plan(
                    self.app, self.stage, prune), None)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self.plan_cache[key] = (None, str(error))
        return self.plan_cache[key]

    def _config_review(self):
        prune = False
        private, mason, manual = self._prune_items(self.stage)
        can_prune = bool(private or mason)
        while True:
            result = self._review(
                "Review & Apply",
                lambda state, width: self._config_review_lines(state, private, mason, manual, width),
                toggle="Delete unused private dependencies" if can_prune else None,
                toggle_state=prune,
                full_plan=lambda state: (self._config_plan(bool(state))[0] or {}).get("output", ""))
            if result is None:
                return
            prune = bool(result)
            plan, error = self._config_plan(prune)
            if error:
                self._set_notice("Install plan unavailable: " + error, "warning")
                return
            value = {
                "version": renorm_manager.PLAN_VERSION,
                "kind": "config",
                "base": self._config_digest(),
                "config": json.loads(json.dumps(self.stage)),
                "prune_unused_private": bool(prune),
                "output": plan["output"],
                "digest": plan["digest"],
            }
            code, _output = self._run_plan(value, "Applying configuration")
            if code == renorm_manager.PLAN_CHANGED:
                self._set_notice("The install plan changed; review the new plan", "warning")
                self.plan_cache.pop(("config", renorm_manager.canonical(self.stage), bool(prune)), None)
                self._refresh(initial=True)
                continue
            if code == renorm_manager.CONFIG_CHANGED:
                self.config_conflict = True
                self._set_notice("Configuration changed in another session; press r to reload", "warning")
                return
            if code == 0:
                self._reload_config()
                self._refresh(initial=True)
                self._set_notice("Configuration applied", "title")
                return
            self._set_notice(f"Configuration apply failed (exit {code})", "warning")
            self._show_last_output()
            return

    def _plain_table(self, columns, rows, width):
        active, _starts = self._table_layout(columns, width)
        lines = ["  ".join(self._pad(title, size) for title, size, _ in active).rstrip(),
                 self._glyph("─", "-") * min(width, sum(size for _title, size, _ in active)
                                              + 2 * (len(active) - 1))]
        for cells in rows:
            lines.append("  ".join(
                self._pad(cells[index] if index < len(cells) else "", size)
                for index, (_title, size, _) in enumerate(active)).rstrip())
        return lines

    def _parse_install_plan(self, output):
        installs, reuse, remove, keep, notes = [], [], [], [], []
        for line in (output or "").splitlines():
            line = line.strip()
            if line.startswith("Plan ") and ":" in line:
                name, detail = line[5:].split(":", 1)
                installs.append((name.strip(), detail.strip()))
            elif line.startswith("Reuse:"):
                reuse = [item.strip() for item in line[6:].split(",") if item.strip()]
            elif line.startswith("Remove unused private tools:"):
                remove.append(("Private", line.split(":", 1)[1].strip()))
            elif line.startswith("Remove unused managed Mason packages:"):
                remove.append(("Mason", line.split(":", 1)[1].strip()))
            elif line.startswith("Retained unused private tools:"):
                keep.append(("Private", line.split(":", 1)[1].strip()))
            elif line.startswith("Retained unused managed Mason packages:"):
                keep.append(("Mason", line.split(":", 1)[1].strip()))
            elif line.startswith("Keep manually installed Mason packages:"):
                keep.append(("Manual", line.split(":", 1)[1].strip()))
            elif line.startswith(("Not installed:", "Core dependencies", "Blocked:")):
                notes.append(line)
        return installs, reuse, remove, keep, notes

    def _config_review_lines(self, prune, private, mason, manual, width):
        diff = self._config_diff()
        table_width = max(24, width - 8)
        pending = (len(diff["features"]) + len(diff["components"])
                   + len(diff["policies"]) + (1 if diff["default"] else 0)
                   + (1 if diff["python"] else 0))
        lines = [("warning", f"{pending} pending change(s)")] if pending else []
        if diff["features"]:
            lines.append(("section", "Enable / Disable Features"))
            for name, enabled in diff["features"]:
                lines.append((("success" if enabled else "warning"),
                              ("+ " if enabled else "- ") + name))
        if diff["components"]:
            lines.append(("section", "Language Components"))
            for name, enabled in diff["components"]:
                lines.append((("success" if enabled else "warning"),
                              ("+ " if enabled else "- ") + name))
        if diff["default"]:
            lines.append(("section", "Installation Policy"))
            lines.append(("body", f"Default: {diff['default'][0]} -> {diff['default'][1]}"))
        if diff["policies"]:
            lines.append(("section", "Installation Policy Changes"))
            table = self._plain_table(
                [("Tool", 22, 5), ("From", 12, 4), ("To", 12, 4)],
                [[name, before, after] for name, before, after in diff["policies"]], table_width)
            lines.extend(("pre", line) for line in table)
        if diff["python"]:
            before, after = diff["python"]
            lines.append(("section", "Python Runtime"))
            lines.append(("body", "Selection: " + str(before.get("mode", "auto")).title()
                                  + " -> " + str(after.get("mode", "auto")).title()))
            if after.get("path"):
                lines.append(("body", "Path: " + after["path"]))
        plan, error = self._config_plan(prune)
        installs, reuse, remove, keep, notes = self._parse_install_plan(
            plan["output"] if plan else "")
        if installs:
            lines.append(("section", "Install Dependencies"))
            table = self._plain_table(
                [("Tool", 20, 5), ("Plan", 54, 3)],
                [[name, detail] for name, detail in installs], table_width)
            lines.extend(("pre", line) for line in table)
        if reuse:
            lines.append(("section", "Reuse Existing Dependencies"))
            lines.append(("body", ", ".join(reuse)))
        if private or mason:
            lines.append(("section", "Remove Dependencies"))
            if prune:
                for name in private:
                    lines.append(("warning", "Remove private " + name))
                for name in mason:
                    lines.append(("warning", "Remove managed Mason " + name))
            else:
                lines.append(("hint", "Keep unused private dependencies (default)"))
                for name in private:
                    lines.append(("body", "Keep private " + name))
                for name in mason:
                    lines.append(("body", "Keep managed Mason " + name))
        if manual:
            lines.append(("section", "Keep Dependencies"))
            lines.append(("hint", "Manual or unverified Mason packages are retained: "
                                  + ", ".join(manual)))
        if error:
            lines.append(("warning", "Plan unavailable: " + error))
        for note in notes:
            lines.append(("warning", note))
        if not any((diff["features"], diff["components"], diff["default"],
                    diff["policies"], diff["python"])):
            lines.append(("hint", "No configuration changes are staged."))
        return lines

    def _operation_review(self, request, title):
        while True:
            try:
                plan = renorm_manager.build_operation_plan(self.app, request)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._text_view(title, [("warning", "Plan unavailable: " + str(error))])
                return
            lines = lambda state, width: self._operation_lines(request, plan, width)
            blocked = (plan.get("errors") or plan.get("blockers"))
            result = self._review(title, lines, apply=not bool(blocked))
            if result is None:
                return
            value = {
                "version": renorm_manager.PLAN_VERSION,
                "kind": request["kind"],
                "request": dict(request, expect=renorm_manager.plan_digest(plan)),
                "expect": renorm_manager.plan_digest(plan),
            }
            code, _output = self._run_plan(value, title)
            if code == renorm_manager.PLAN_CHANGED:
                self._set_notice("The operation plan changed; review it again", "warning")
                continue
            if code == 0:
                self._refresh(initial=True)
                self._set_notice("Completed: " + title, "title")
                return
            self._set_notice(f"{title} failed (exit {code})", "warning")
            self._show_last_output()
            return

    def _operation_lines(self, request, plan, width):
        kind = request["kind"]
        table_width = max(24, width - 8)
        lines = []
        if kind == "update":
            names = list(plan.get("refresh_private", [])) + list(plan.get("refresh_shared", []))
            lines.append(("section", "Refresh"))
            if names:
                table = self._plain_table(
                    [("Component", 18, 5), ("Installed", 11, 4), ("Target", 11, 4),
                     ("Reason", 38, 3)],
                    [[name, self._installed_version(
                        name, shared=name in plan.get("refresh_shared", [])),
                      self._release_version(name),
                      self._refresh_reason(name, shared=name in plan.get("refresh_shared", []))]
                     for name in names], table_width)
                lines.extend(("pre", line) for line in table)
            else:
                lines.append(("hint", "No components selected."))
            if plan.get("plugins_sync"):
                lines.append(("warning", "Plugin lock and Mason selection will be synchronized."))
                if plan.get("mason_selection"):
                    lines.append(("body", "Mason private selection: "
                                          + ", ".join(plan["mason_selection"])))
            for name in plan.get("missing_core", []):
                lines.append(("error", "Core missing: " + name))
            for name in plan.get("missing_optional", []):
                lines.append(("hint", "Optional missing (kept missing): " + name))
            for message in plan.get("blocked", []):
                lines.append(("warning", "Blocked: " + message))
        elif kind in ("migration", "relocation", "mason-removal"):
            lines.append(("section", "Reviewed items"))
            columns = ([("Tool", 20, 5), ("From", 14, 3), ("To", 14, 3)]
                       if kind == "migration" else
                       [("Tool", 20, 5), ("Location", 38, 3), ("State", 16, 2)]
                       if kind == "relocation" else
                       [("Package", 20, 5), ("Version", 14, 3), ("Ownership", 14, 2)])
            rows = []
            for item in plan.get("items", []):
                if kind == "migration":
                    rows.append([item["name"], item["current_source"], item["target"]])
                elif kind == "relocation":
                    rows.append([item["name"], item["legacy"], "Relocate"])
                else:
                    rows.append([item["name"], self._short_version(item.get("version")),
                                 item.get("ownership", "")])
            table = self._plain_table(columns, rows, table_width)
            lines.extend(("pre", line) for line in table)
            for item in plan.get("items", []):
                if kind == "migration" and item.get("retain_shared"):
                    lines.append(("hint", "Keep shared copy: " + item["retain_shared"]))
            for error in plan.get("errors", []):
                lines.append(("error", "Cannot apply: " + error))
        elif kind == "clean":
            lines.append(("section", "Selected cleanup"))
            table = self._plain_table(
                [("Item", 34, 5), ("Category", 12, 4), ("Size", 10, 3)],
                [[Path(item["path"]).name, item["category"], human_size(item["size"])]
                 for item in plan.get("items", [])], table_width)
            lines.extend(("pre", line) for line in table)
            for notice in plan.get("notices", []):
                lines.append(("hint", notice))
            if plan.get("blocked"):
                lines.append(("warning", "Blocked: " + plan["blocked"]))
        elif kind == "uninstall":
            lines.append(("section", "Remove"))
            table = self._plain_table(
                [("Category", 16, 5), ("Path", 44, 3), ("Size", 10, 2)],
                [[item["category"], item["path"], human_size(item["size"])]
                 for item in plan.get("items", [])], table_width)
            lines.extend(("pre", line) for line in table)
            lines.append(("section", "Retained"))
            lines.append(("body", ", ".join(plan.get("retained", []))))
            if plan.get("private"):
                lines.append(("warning", "Private releases removed with runtime: "
                                         + ", ".join(plan["private"])))
            if plan.get("manual_mason"):
                lines.append(("warning", "Manual Mason removed: " + ", ".join(plan["manual_mason"])))
            if plan.get("shared"):
                lines.append(("body", "Shared removal: " + ", ".join(plan["shared"])))
            for blocker in plan.get("blockers", []):
                lines.append(("warning", "Blocked: " + blocker))
        return lines

    def _run_plan(self, value, title):
        path = renorm_manager.write_plan(self.app, value)
        try:
            argv = renorm_manager.renorm_argv(self.app, "_manager-run", str(path))
            return self._system(argv, title)
        finally:
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def _system(self, argv, title):
        if self._screen is None:
            return 1, ""
        curses.def_prog_mode()
        self._screen.endwin()
        print(f"\n{title}\n")
        output = []
        code = 1
        try:
            process = sp.Popen(argv, stdin=sp.DEVNULL, stdout=sp.PIPE,
                               stderr=sp.STDOUT, text=True, errors="replace", bufsize=1)
            if process.stdout is not None:
                for line in iter(process.stdout.readline, ""):
                    output.append(line)
                    sys.stdout.write(line)
                    sys.stdout.flush()
            code = process.wait()
        except KeyboardInterrupt:
            code = 130
            print("\nInterrupted.")
        except (OSError, sp.SubprocessError) as error:
            code = 1
            print(f"\n{error}")
            output.append(str(error) + "\n")
        print(f"\nRenormTerm Manager: exit {code}")
        if sys.stdin.isatty():
            try:
                input("Press Enter to return to RenormTerm Manager…")
            except EOFError:
                pass
        self.last_output = {"title": title, "code": code, "lines": "".join(output).splitlines()}
        curses.reset_prog_mode()
        self._screen.clear()
        self._screen.refresh()
        return code, "".join(output)

    def _show_last_output(self):
        if not self.last_output:
            self._set_notice("No operation output is available", "hint")
            return
        value = self.last_output
        self._text_view(value["title"],
                        [("title", f"Exit status: {value['code']}")]
                        + [("body", line) for line in value["lines"]])
    # -- dialogs -----------------------------------------------------------

    def _confirm(self, title, body, label, dangerous=False, cancel_label="Cancel",
                 extra_options=None, default=None):
        options = list(extra_options or [])
        if not options:
            value = label.lower().replace(" ", "-")
            options = [(value, label)]
        if not any(value == "cancel" for value, _label in options):
            options.append(("cancel", cancel_label))
        return self._modal(title, body, options,
                           default=default or ("cancel" if dangerous else options[0][0]),
                           dangerous=dangerous)

    def _modal(self, title, body, options, default=None, dangerous=False):
        options = list(options)
        if not options:
            return None
        selected = next((index for index, (value, _label) in enumerate(options)
                         if value == default), len(options) - 1)
        while True:
            height, width = self._screen.getmaxyx()
            max_width = max(20, width - 4)
            max_body = max(20, max_width - 6)
            body_lines = []
            for paragraph in body:
                body_lines.extend(self._word_wrap(paragraph, max_body))
            labels = [label for _value, label in options]
            option_width = sum(display_width(label) + 4 for label in labels) + 2 * (len(labels) - 1)
            horizontal = option_width <= max_width - 4
            option_rows = 1 if horizontal else len(options)
            box_width = min(max_width, max(
                44, display_width(title) + 6,
                max((display_width(line) for line in body_lines), default=0) + 6,
                (option_width + 4) if horizontal else
                max((display_width(label) + 6 for label in labels), default=0)))
            box_height = len(body_lines) + 5 + option_rows
            box_height = min(box_height, max(5, height - 2))
            top = max(0, (height - box_height) // 2)
            left = max(0, (width - box_width) // 2)
            self._screen.bkgdset(" ", self.styles["body"])
            self._screen.erase()
            border = "warning" if dangerous else "border"
            tl, tr, bl, br, horizontal, vertical = (
                ("+", "+", "+", "+", "-", "|") if getattr(self, "ascii", False)
                else ("┌", "┐", "└", "┘", "─", "│"))
            self._put(top, left, tl + horizontal * (box_width - 2) + tr, border)
            for y in range(top + 1, top + box_height - 1):
                self._put(y, left, vertical, border)
                self._put(y, left + box_width - 1, vertical, border)
            self._put(top + box_height - 1, left, bl + horizontal * (box_width - 2) + br, border)
            self._put(top + 1, left + 2, clip(title, box_width - 4),
                      "warning" if dangerous else "title")
            for index, line in enumerate(body_lines[:max(0, box_height - 6 - option_rows + 1)]):
                self._put(top + 3 + index, left + 2, line, "body")
            hitboxes = []
            if horizontal:
                total = sum(display_width(label) + 4 for label in labels) + 2 * (len(labels) - 1)
                x = left + max(2, (box_width - total) // 2)
                y = top + box_height - 2
                for index, label in enumerate(labels):
                    text = ("[" + label + "]") if index == selected else (" " + label + " ")
                    role = "selected_warning" if index == selected and dangerous else (
                        "selected" if index == selected else
                        ("warning" if dangerous else "body"))
                    self._put(y, x, text, role)
                    hitboxes.append((x, x + display_width(text), y, index))
                    x += display_width(text) + 2
            else:
                y = top + box_height - 1 - option_rows
                for index, label in enumerate(labels):
                    text = ("[" + label + "]") if index == selected else (" " + label + " ")
                    role = "selected_warning" if index == selected and dangerous else (
                        "selected" if index == selected else
                        ("warning" if dangerous else "body"))
                    self._put(y + index, left + 2, text, role)
                    hitboxes.append((left + 2, left + 2 + display_width(text), y + index, index))
            self._screen.refresh()
            key = self._screen.get_wch()
            if key in ("\x1b", ESCAPE, "\x03", "q"):
                return None
            if key in ("\n", "\r", curses.KEY_ENTER):
                return options[selected][0]
            if key == curses.KEY_RESIZE:
                continue
            if key in (curses.KEY_LEFT, curses.KEY_UP, "\t", curses.KEY_BTAB, "k", "h"):
                selected = (selected - 1) % len(options)
            elif key in (curses.KEY_RIGHT, curses.KEY_DOWN, "j", "l"):
                selected = (selected + 1) % len(options)
            elif key == curses.KEY_MOUSE:
                try:
                    _, mx, my, _, event = curses.getmouse()
                except curses.error:
                    continue
                if event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    for x1, x2, y, index in hitboxes:
                        if y == my and x1 <= mx <= x2:
                            selected = index
                            if event & curses.BUTTON1_CLICKED:
                                return options[selected][0]
                            break

    def _review(self, title, lines, toggle=None, toggle_state=False, apply=True,
                full_plan=None):
        state = toggle_state
        scroll = 0
        selected = 0 if not apply else 1
        while True:
            height, width = self._screen.getmaxyx()
            self._screen.bkgdset(" ", self.styles["body"])
            self._screen.erase()
            self._put(0, 2, clip(title, width - 12), "title")
            if full_plan:
                self._put(0, max(2, width - 9), "v Plan", "hint")
            self._line(1, 0, width)
            body_start = 4 if height >= 15 else 3
            if height >= 15:
                self._put(2, 2, "Review changes before applying.", "hint")
            body = []
            for role, text in (lines(state, width) if callable(lines) else lines):
                if role == "section":
                    if body:
                        body.append(("", "body"))
                    body.append((text, "title"))
                    continue
                if role == "pre":
                    body.append((clip(clean(text), max(1, width - 6)), "body"))
                    continue
                for line in self._word_wrap(text, max(1, width - 6)):
                    body.append((line, role if role in self.styles else "body"))
            toggle_y = height - 2 if toggle else None
            rule_y = height - 3 if toggle else height - 2
            room = max(1, rule_y - body_start)
            scroll = max(0, min(scroll, max(0, len(body) - room)))
            for index, (line, role) in enumerate(body[scroll:scroll + room]):
                self._put(body_start + index, 2, line, role)
            toggle_hit = None
            if toggle:
                mark = self._checkbox("on" if state else "off")
                label = "Delete unused private deps" if width < 60 else toggle
                self._put(toggle_y, 2, mark + " " + label, "body")
                toggle_hit = (2, 2 + display_width(label) + 4, toggle_y)
            self._line(rule_y, 0, width)
            labels = [("apply", "Apply"), ("cancel", "Cancel")] if apply else [("cancel", "Close")]
            x = 2
            hitboxes = []
            for index, (value, label) in enumerate(labels):
                text = ("[" + label + "]") if index == selected else (" " + label + " ")
                role = "selected" if index == selected else "body"
                self._put(height - 1, x, text, role)
                hitboxes.append((x, x + display_width(text), height - 1, index))
                x += display_width(text) + 2
            hints = "←→ Select   Enter Confirm   Space Toggle   Esc Cancel"
            if full_plan:
                hints += "   v Full plan"
            self._put(height - 1, min(width - display_width(hints) - 2, max(x + 2, 30)),
                      clip(hints, width - 3), "hint")
            self._screen.refresh()
            key = self._screen.get_wch()
            if key in ("\x1b", ESCAPE, "\x03", "q"):
                return None
            if key in ("\n", "\r", curses.KEY_ENTER):
                if labels[selected][0] == "apply":
                    return state
                return None
            if key == " " and toggle:
                state = not state
                scroll = 0
            elif key == "v" and full_plan:
                text = full_plan(state) if callable(full_plan) else full_plan
                self._text_view("Full execution plan",
                                [("body", line) for line in str(text).splitlines()])
            elif key in (curses.KEY_LEFT, "h", curses.KEY_BTAB):
                selected = (selected - 1) % len(labels)
            elif key in (curses.KEY_RIGHT, "l", "\t"):
                selected = (selected + 1) % len(labels)
            elif key in (curses.KEY_UP, "k"):
                scroll -= 1
            elif key in (curses.KEY_DOWN, "j"):
                scroll += 1
            elif key == curses.KEY_PPAGE:
                scroll -= room
            elif key == curses.KEY_NPAGE:
                scroll += room
            elif key == curses.KEY_HOME:
                scroll = 0
            elif key == curses.KEY_END:
                scroll = max(0, len(body) - room)
            elif key == curses.KEY_MOUSE:
                try:
                    _, mx, my, _, event = curses.getmouse()
                except curses.error:
                    continue
                if event & curses.BUTTON4_PRESSED:
                    scroll -= 1
                elif event & getattr(curses, "BUTTON5_PRESSED", 0):
                    scroll += 1
                elif event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    if toggle_hit and toggle_hit[2] == my and toggle_hit[0] <= mx <= toggle_hit[1]:
                        state = not state
                        scroll = 0
                        continue
                    for x1, x2, y, index in hitboxes:
                        if y == my and x1 <= mx <= x2:
                            selected = index
                            if event & curses.BUTTON1_CLICKED:
                                if labels[selected][0] == "apply":
                                    return state
                                return None
                            break

    def _text_view(self, title, lines, on_refresh=None):
        values = list(lines)
        scroll = 0
        while True:
            height, width = self._screen.getmaxyx()
            self._screen.bkgdset(" ", self.styles["body"])
            self._screen.erase()
            self._put(0, 2, clip(title, width - 4), "title")
            self._line(1, 0, width)
            body = []
            for role, text in values:
                for line in wrap(clean(text), max(1, width - 6)):
                    body.append((line, role if role in self.styles else "body"))
            room = max(1, height - 4)
            scroll = max(0, min(scroll, max(0, len(body) - room)))
            for index, (line, role) in enumerate(body[scroll:scroll + room]):
                self._put(3 + index, 2, line, role)
            self._line(height - 2, 0, width)
            footer = "↑↓/PgUp/PgDn Scroll   Esc/q Close"
            if on_refresh:
                footer = "r Run Again   " + footer
            self._put(height - 1, 2, clip(footer, width - 4), "hint")
            self._screen.refresh()
            key = self._screen.get_wch()
            if key in ("\x1b", ESCAPE, "\x03", "q"):
                return
            if key in ("r",) and on_refresh:
                values = on_refresh()
                scroll = 0
            elif key in (curses.KEY_UP, "k"):
                scroll -= 1
            elif key in (curses.KEY_DOWN, "j"):
                scroll += 1
            elif key == curses.KEY_PPAGE:
                scroll -= room
            elif key == curses.KEY_NPAGE:
                scroll += room
            elif key == curses.KEY_HOME:
                scroll = 0
            elif key == curses.KEY_END:
                scroll = max(0, len(body) - room)
            elif key == curses.KEY_MOUSE:
                try:
                    _, _mx, _my, _, event = curses.getmouse()
                except curses.error:
                    continue
                if event & curses.BUTTON4_PRESSED:
                    scroll -= 1
                elif event & getattr(curses, "BUTTON5_PRESSED", 0):
                    scroll += 1

    def _help(self):
        lines = [
            ("title", "RenormTerm Manager keys"),
            ("body", "1–4       switch primary page"),
            ("body", "↑↓ / jk   move selection"),
            ("body", "←→ / hl   move between navigation and content"),
            ("body", "Tab       switch focus"),
            ("body", "Enter     open, expand, or activate"),
            ("body", "Space     toggle selection or staged feature"),
            ("body", "a         review staged changes or selected maintenance work"),
            ("body", "i         show details for the selected item"),
            ("body", "r         reload configuration and dependency state"),
            ("body", "/         search the current list"),
            ("body", "o         show output from the last operation"),
            ("body", "Esc       go back one level"),
            ("body", "q         close Manager"),
            ("section", "Dependencies"),
            ("body", "p         change Auto / Shared / Private policy"),
            ("body", "m         migrate a release-backed tool Shared ↔ Private"),
            ("body", "d         remove an unused Mason package explicitly"),
            ("hint", "Targets, ownership, paths and running state are rechecked before execution."),
        ]
        self._text_view("Help", lines)
