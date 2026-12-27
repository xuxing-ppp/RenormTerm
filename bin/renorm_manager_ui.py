"""Standalone RenormTerm Manager curses interface.

Only presentation, input handling and temporary draft state live here.
Dependency resolution, health checks, warnings, operation planning and
transactions are provided by ``renorm_manager`` and the shared maintenance,
install and clean cores.
"""

from concurrent.futures import ThreadPoolExecutor
import curses
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys
from threading import Event

import renorm_config
import renorm_deps
import renorm_manager
import renorm_settings_ui
from renorm_display import clip, display_width, graphemes, wrap
from renorm_prompt import (ESCAPE, PALETTES, MouseInput, Prompt, clean,
                           printable_input, terminal_ui, wheel_delta)


PAGES = (("overview", "Overview"), ("features", "Features"),
         ("packages", "Packages"), ("maintenance", "Maintenance"))

TABS = {
    "features": (("language", "Language Support"), ("preview", "Preview & Docs"),
                 ("integrations", "Integrations")),
    "packages": (("all", "All"), ("core", "Core"), ("optional", "Optional"),
                 ("language-tools", "Language Tools")),
}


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


class ManagerUI:
    def __init__(self, app):
        self.app = app
        self.catalog = renorm_config.Catalog(app.ROOT)
        self.platform = "darwin" if app.host.DARWIN else "linux"
        self.config_error = None
        self.base_config = None
        self.stage = None
        self.config_source = None
        self.base_snapshot = None
        self._load_initial_config()
        self.page = "overview"
        self.menu_focus = True
        self.expanded_languages = set()
        self.tabs = {page: items[0][0] for page, items in TABS.items()}
        self._menu_hits = []
        self._row_hits = {}
        self._worker = None
        self._loading = None
        self._load_error = None
        self._deps = None
        self.detail = None
        self.mode = "main"
        self.notice = ""
        self.notice_role = "hint"
        self.config_conflict = False
        self._screen = None
        self._mouse_input = None
        self._prompt = None
        self.styles = {}
        self.ascii = os.environ.get("RENORM_ASCII") == "1"
        self._package_search = ""
        self._package_editing = False
        self.selection = {}
        self.scroll = {}
        self._status_cache = {}
        self._availability_cache = {}
        self._inventory_cache = {}
        self._overview_cache = None
        self._plan_cache = {}
        self.review = None
        self.text = None
        self.text_parent = "main"
        self._clean_selected = None
        self._clean_plan = None
        self._clean_task = None
        self._upgrade_input = ""
        self._upgrade_editing = None
        self._upgrade_prepared = None
        self._exit_after_upgrade = False
        self._exit_message = ("Application upgraded successfully. "
                              "Reopen RenormTerm Manager to continue.")

    # -- lifecycle and configuration --------------------------------------

    def _adopt_config(self, config, source, snapshot):
        self.base_config = config
        self.config_source = source
        self.base_snapshot = snapshot
        self.stage = json.loads(json.dumps(config))
        self.config_error = None

    def _load_initial_config(self):
        try:
            self._adopt_config(*renorm_config.load_snapshot(self.app, self.catalog))
        except (OSError, RuntimeError, ValueError) as error:
            self.base_snapshot = None
            self.base_config = None
            self.stage = None
            self.config_source = None
            self.config_error = str(error)

    def _cleanup_upgrade(self):
        prepared = getattr(self, "_upgrade_prepared", None)
        if prepared:
            shutil.rmtree(prepared.get("temporary") or "", ignore_errors=True)
            self._upgrade_prepared = None

    def _reload_config(self, keep_stage=False):
        staged = (json.loads(json.dumps(self.stage))
                  if keep_stage and self.stage is not None else None)
        try:
            loaded = renorm_config.load_snapshot(self.app, self.catalog)
        except (OSError, RuntimeError, ValueError) as error:
            self.config_error = str(error)
            return False
        unchanged = loaded[2] == self.base_snapshot
        self._adopt_config(*loaded)
        if unchanged and staged is not None:
            self.stage = staged
        self.config_conflict = False
        self.review = None
        self._invalidate()
        return True

    def _dependencies(self):
        if self._deps is None:
            self._deps = renorm_deps.Dependencies.display_snapshot(self.app)
        return self._deps

    def _cancel_load(self):
        if self._loading is not None:
            self._cancelled.set()
            self._loading.cancel()
            self._loading = None

    def _invalidate(self):
        self._cancel_load()
        self._load_error = None
        self._deps = None
        self._status_cache.clear()
        self._overview_cache = None
        self._clear_draft_views()
        if self._clean_task is not None:
            self._clean_task.cancel()
            self._clean_task = None
        self._clean_plan = None
        self._clean_selected = None

    def _clear_draft_views(self):
        self._availability_cache.clear()
        self._inventory_cache.clear()
        self._plan_cache.clear()

    def _after_edit(self):
        self._clear_draft_views()
        self._status_cache.pop("draft", None)
        self.config_conflict = False

    def _dirty(self):
        return (self.config_error is None and self.stage is not None
                and self.stage != self.base_config)

    def run(self):
        previous = {}

        def stop(signum, _frame):
            raise SystemExit(128 + signum)

        for signum in (signal.SIGTERM, signal.SIGHUP):
            try:
                previous[signum] = signal.signal(signum, stop)
            except (OSError, ValueError):
                pass
        term = os.environ.get("TERM")

        def draw(screen):
            # terminal_ui sets TERM for ncurses initialization. Dependency evidence
            # must match the invoking terminal used by Doctor and the workspace.
            if term is None:
                os.environ.pop("TERM", None)
            else:
                os.environ["TERM"] = term
            return self._main(screen)

        try:
            result = terminal_ui(draw)
        finally:
            for signum, handler in previous.items():
                try:
                    signal.signal(signum, handler)
                except (OSError, ValueError):
                    pass
            self._cleanup_upgrade()
        if self._exit_after_upgrade:
            print(self._exit_message, flush=True)
            return 0
        return result

    def _refresh_display(self):
        if self._clean_task is not None and self._clean_task.done():
            try:
                self._clean_plan = self._clean_task.result()
                self._clean_selected = set(self._clean_plan["default_selection"])
            except Exception as error:
                self._clean_plan = {"blocked": "Cleanup scan failed. " + str(error)}
            finally:
                self._clean_task = None
        if (self.mode == "main" and self.page == "maintenance"
                and self._clean_plan is None and self._clean_task is None):
            self._clean_task = self._worker.submit(renorm_manager.clean_plan, self.app)

        if self._loading is None:
            if self._deps is None and self._load_error is None and self.config_error is None:
                self._cancelled = Event()
                self._loading = self._worker.submit(
                    renorm_manager.load_display, self.app, self.base_config, self._cancelled)
            return
        if not self._loading.done():
            return
        try:
            self._deps, report, packages = self._loading.result()
        except Exception as error:
            self._load_error = str(error) or type(error).__name__
        else:
            self._overview_cache = (report, None)
            self._status_cache["base"] = (report["status"], None)
            key = renorm_manager.canonical(self.base_config)
            self._inventory_cache[key, key] = (packages, None)
        finally:
            self._loading = None

    def _main(self, screen):
        self._screen = screen
        self._init_styles(screen)
        screen.keypad(True)
        if "ESCDELAY" not in os.environ and hasattr(curses, "set_escdelay"):
            curses.set_escdelay(75)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self._mouse_input = MouseInput(screen)
        self._mouse_input.enable(True)
        self._prompt = Prompt(screen, "dark", mouse=self._mouse_input)
        self._worker = ThreadPoolExecutor(max_workers=1)
        try:
            while True:
                self._refresh_display()
                self._draw()
                try:
                    key = self._get_key()
                except (KeyboardInterrupt, EOFError):
                    break
                if key is None or key == curses.KEY_RESIZE:
                    continue
                try:
                    previous_mode = self.mode
                    if self._handle(key) or self._exit_after_upgrade:
                        break
                    if self.mode == "review" and previous_mode != "review":
                        # A repeated Enter buffered during preparation cannot confirm the plan.
                        curses.flushinp()
                except Exception as error:  # noqa: BLE001 - keep the TUI usable
                    self._set_notice(error.__class__.__name__ + ": " + str(error),
                                     "warning")
        finally:
            self._cancel_load()
            self._mouse_input.enable(False)
            self._worker.shutdown(wait=True, cancel_futures=True)
            self._cleanup_upgrade()

    def _get_key(self):
        pending = self._loading or self._clean_task
        while pending is not None:
            try:
                return self._mouse_input.read(80)
            except curses.error:
                if pending.done():
                    return None
        return self._mouse_input.read()

    def _set_notice(self, text, role="hint"):
        self.notice = text or ""
        self.notice_role = role

    def _glyph(self, unicode_value, ascii_value):
        return ascii_value if self.ascii else unicode_value

    # -- services and caches ----------------------------------------------

    def _status_for(self, config=None):
        key = "base" if config == self.base_config else "draft"
        if key not in self._status_cache:
            try:
                self._status_cache[key] = (renorm_manager.status_report(self.app, config, deps=self._dependencies()), None)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._status_cache[key] = (None, str(error))
        return self._status_cache[key]

    def _overview(self):
        if self._overview_cache is None:
            try:
                self._overview_cache = (renorm_manager.overview(self.app, deps=self._dependencies()), None)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._overview_cache = (None, str(error))
        return self._overview_cache

    def _availability(self, config=None):
        config = self.stage if config is None else config
        key = renorm_manager.canonical(config)
        if key not in self._availability_cache:
            report, error = self._status_for(config)
            if error is not None:
                self._availability_cache[key] = (None, error)
            else:
                try:
                    self._availability_cache[key] = (
                        renorm_manager.availability(self.app, config, report=report), None)
                except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                    self._availability_cache[key] = (None, str(error))
        return self._availability_cache[key]

    def _inventory(self):
        key = (renorm_manager.canonical(self.stage),
               renorm_manager.canonical(self.base_config))
        if key not in self._inventory_cache:
            try:
                self._inventory_cache[key] = (
                    renorm_manager.inventory(self.app, self.stage, self.base_config, deps=self._dependencies()), None)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._inventory_cache[key] = (None, str(error))
        return self._inventory_cache[key]

    def _config_plan(self):
        key = (renorm_manager.canonical(self.stage),
               renorm_manager.snapshot_digest(self.base_snapshot))
        if key not in self._plan_cache:
            try:
                self._plan_cache[key] = (
                    renorm_manager.config_plan(
                        self.app, self.stage, base_snapshot=self.base_snapshot),
                    None)
            except renorm_manager.ConfigChanged:
                raise
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._plan_cache[key] = (None, str(error))
        return self._plan_cache[key]

    # -- configuration staging --------------------------------------------

    def _toggle_feature(self, identifier):
        if self.config_error is not None:
            return
        current = bool(self.stage["features"].get(identifier))
        self.stage["features"][identifier] = not current
        self._after_edit()
        name = self.catalog.features[identifier]["name"]
        self._set_notice(f"{name}: {'disabled' if current else 'enabled'} (staged)")

    def _set_feature(self, identifier, enabled):
        if self.config_error is not None:
            return
        self.stage["features"][identifier] = bool(enabled)
        self._after_edit()

    def _toggle_language(self, identifier):
        if self.config_error is not None:
            return
        language = self.catalog.languages[identifier]
        roles = list(language.get("components", {}))
        enabled = [bool(self.stage["languages"].get(identifier, {}).get(role)) for role in roles]
        target = not all(enabled)
        for role in roles:
            self.stage["languages"][identifier][role] = target
        self._after_edit()
        self._set_notice(f"{language['name']}: {'enabled' if target else 'disabled'} (staged)")

    def _toggle_component(self, identifier, role):
        if self.config_error is not None:
            return
        current = bool(self.stage["languages"].get(identifier, {}).get(role))
        self.stage["languages"][identifier][role] = not current
        self._after_edit()
        self._set_notice(
            f"{self.catalog.languages[identifier]['name']} {role.upper()}: "
            f"{'disabled' if current else 'enabled'} (staged)")

    def _stage_policy(self, name, policy):
        if self.config_error is not None:
            return
        providers = self.stage["dependencies"]["providers"]
        if providers.get(name) == policy:
            self._set_notice(f"{name}: {policy} (unchanged)", "hint")
            return
        if policy not in renorm_manager.provider_options(self.app, name):
            self._set_notice(f"{name}: {policy} is not supported", "warning")
            return
        providers[name] = policy
        self._after_edit()
        self._set_notice(f"{name}: {policy} (staged)")

    def _cycle_policy(self, name):
        options = renorm_manager.provider_options(self.app, name)
        current = self.stage["dependencies"]["providers"].get(name)
        if not options:
            self._set_notice("No supported Provider is available for " + name, "warning")
            return
        target = options[(options.index(current) + 1) % len(options)] if current in options else options[0]
        self._stage_policy(name, target)

    def _python_picker(self):
        report, _error = self._status_for(self.base_config)
        python = (report or {}).get("python") or {}
        effective = python.get("effective") or {}
        items = [("auto", "Auto  ·  " + "  ·  ".join(filter(None, (
            effective.get("version"), effective.get("source")))))]
        for candidate in python.get("candidates") or ():
            items.append((candidate["path"], "  ·  ".join(filter(None, (
                candidate.get("path"), candidate.get("version_text"),
                candidate.get("source"),
                "compatible" if candidate.get("compatible") else "incompatible",
                "stable" if candidate.get("stable") else "unstable")))))
        value = self._prompt.choose("Python Runtime", items)
        if value is None:
            return
        if value == "auto":
            self.stage["python"] = {"mode": "auto", "path": None}
            self._set_notice("Python Runtime: Auto (staged)")
        else:
            self.stage["python"] = {"mode": "explicit", "path": value}
            self._set_notice("Python Runtime: " + value + " (staged)")
        self._after_edit()

    # -- models -----------------------------------------------------------

    def _top_page(self):
        return self.page

    def _view_key(self):
        if self.mode == "detail" and self.detail:
            return ("detail", self.detail.get("kind"), self.detail.get("name") or self.detail.get("id"))
        return ("main", self.page, self.tabs.get(self.page))

    def _overview_entries(self):
        entries = [{"kind": "heading", "text": "Runtime"}]
        if self.config_error:
            entries.append({"kind": "text", "role": "error", "text": self.config_error})
        elif self._loading or self._load_error:
            entries.append(self._loading_row())
        else:
            report, error = self._overview()
            if error:
                entries.append({"kind": "text", "role": "error", "text": error})
                return entries + self._configuration_entries()
            warnings = report["warnings"]
            if not any(item["severity"] == "error" or item["code"] == "not-checked"
                       for item in warnings):
                entries.append({"kind": "text", "role": "success", "text": "Core ready"})
            for item in warnings:
                entries.append({"kind": "text", "role": item["severity"], "text": item["message"]})
            if report["reminders"]:
                entries.append({"kind": "text", "role": "hint",
                                "text": "Choose in Packages. RenormTerm does not switch Providers automatically."})
            source = report["source"]
            deployment = report["deployment"]
            python = report["status"].get("python") or {}
            effective = python.get("effective") or {}
            entries.extend([
                {"kind": "heading", "text": "Installation"},
                {"kind": "text", "text": "Version   " + str(source.get("version") or "Unknown")
                 + "  ·  " + str(source.get("summary") or "Unknown")},
                {"kind": "text", "text": "Owner     " + str(deployment.get("owner") or "unknown")
                 + "  ·  " + self.platform},
                {"kind": "text", "text": "Root      " + str(deployment.get("root") or "Unknown")},
                {"kind": "text", "text": "Python    " + "  ·  ".join(filter(None, (
                    effective.get("version"), effective.get("path") or "Unavailable",
                    effective.get("source"))))},
            ])
            if python.get("environment"):
                entries.append({"kind": "text", "role": "hint",
                                "text": "RENORM_PYTHON  " + str(python["environment"])})
        return entries + self._configuration_entries()

    def _configuration_entries(self):
        entries = [{"kind": "heading", "text": "Configuration"}]
        entries.append({"kind": "text", "text": str(renorm_config.config_path(self.app))})
        entries.append({"kind": "action", "id": "personal", "label": "Personal configuration",
                        "detail": str(self.app.CONFIG / "editor" / "init.lua"),
                        "payload": {"kind": "action", "action": "personal"}})
        if self.config_conflict:
            entries.append({"kind": "text", "role": "warning",
                            "text": "Configuration changed in another session. Press r to reload."})
        return entries

    def _feature_entries(self, section=None):
        if self.config_error is not None:
            return [{"kind": "text", "role": "error",
                     "text": "Configuration unavailable: " + self.config_error}]
        entries = []
        if self._loading or self._load_error:
            availability = None
            entries.append(self._loading_row())
        else:
            availability, error = self._availability(self.stage)
            if error:
                entries.append({"kind": "text", "role": "error", "text": error})

        def feature_status(identifier, enabled, role=None):
            if not enabled:
                return "Off"
            key = f"{identifier}.{role}" if role else "feature." + identifier
            if availability is None or key in availability["unchecked"]:
                return "Not checked"
            if role is None:
                ready = availability["features"].get(identifier)
            else:
                ready = availability["components"].get(identifier, {}).get(role)
            return "Available" if ready else "Unavailable"

        if section in (None, "language"):
            for identifier, language in self.catalog.languages.items():
                components = language.get("components", {})
                values = self.stage["languages"].get(identifier, {})
                statuses = {role: feature_status(identifier, values.get(role), role)
                            for role in components}
                enabled = [status for status in statuses.values() if status != "Off"]
                state = "off" if not enabled else "on" if len(enabled) == len(components) else "mixed"
                expanded = identifier in self.expanded_languages
                arrow = self._glyph("▾", "v") if expanded else self._glyph("▸", ">")
                status = ("Off" if not enabled else "Not checked" if "Not checked" in enabled
                          else "Partial" if len(set(enabled)) > 1 else enabled[0])
                entries.append({"kind": "row", "id": "language:" + identifier,
                                "payload": {"kind": "language", "id": identifier},
                                "state": state, "label": arrow + " " + language["name"],
                                "status": status, "detail": f"{len(enabled)}/{len(components)} on"})
                if expanded:
                    for role, tools in components.items():
                        entries.append({
                            "kind": "row", "id": f"component:{identifier}:{role}",
                            "payload": {"kind": "component", "id": identifier, "role": role},
                            "state": "on" if values.get(role) else "off",
                            "label": "    " + role.upper(), "status": statuses[role],
                            "detail": ", ".join(tools),
                        })
        for identifier, feature in self.catalog.features.items():
            if (section not in (None, feature.get("group"))
                    or not self.catalog.feature_applies(feature, self.platform)):
                continue
            value = bool(self.stage["features"].get(identifier))
            entries.append({
                "kind": "row", "id": "feature:" + identifier,
                "payload": {"kind": "feature", "id": identifier},
                "state": "on" if value else "off", "label": feature["name"],
                "status": feature_status(identifier, value),
                "detail": ", ".join(feature.get("tools", [])),
            })
        return entries

    def _python_record(self):
        report, _error = self._status_for(self.base_config)
        python = (report or {}).get("python") or {}
        effective = python.get("effective") or {}
        configured = ((self.base_config or {}).get("python")
                      or {"mode": "auto", "path": None})
        installed = bool(effective and effective.get("compatible"))
        return {
            "name": "python-runtime", "label": "Python Runtime", "kind": "python",
            "provider": str(configured.get("mode", "auto")).title(),
            "status_label": "Available" if installed else "Unavailable",
            "status": "compatible" if installed else "unavailable",
            "installed": installed,
            "version": effective.get("version"),
            "path": effective.get("path"),
            "search_text": "python runtime " + " ".join(str(value or "") for value in (
                effective.get("version"), effective.get("source"), effective.get("path"))).lower(),
        }

    def _filtered_packages(self):
        inventory, error = self._inventory()
        if error is not None:
            return [], error
        records = list(inventory.get("packages") or []) + [self._python_record()]
        section = self.tabs["packages"]
        if section != "all":
            records = [record for record in records if record.get("category", "core") == section]
        query = self._package_search.strip().lower().split()
        if query:
            records = [record for record in records
                       if all(token in (record.get("search_text") or "").lower()
                              for token in query)]
        return records, None

    def _package_entries(self):
        if self.config_error is not None:
            return [{"kind": "text", "role": "error",
                     "text": "Configuration unavailable: " + self.config_error}]
        records, error = self._filtered_packages()
        if error is not None:
            return [{"kind": "text", "role": "error", "text": "Package inventory unavailable: " + error}]
        entries = []
        if self._package_search or self._package_editing:
            entries.append({"kind": "text", "role": "hint",
                            "text": "Filter: " + self._package_search})
        if not records:
            return entries + [{"kind": "text", "role": "hint",
                               "text": "No packages match the current filter."}]
        for record in records:
            name = record["name"]
            python = record.get("kind") == "python"
            provider = str(record.get("provider") or "").title()
            version = record.get("version")
            entries.append({
                "kind": "row", "id": "package:" + name,
                "payload": {"kind": "python"} if python else {"kind": "package", "name": name},
                "label": record.get("label") or name, "provider": provider,
                "status": record["status_label"],
                "role": "error" if record.get("missing") else None,
                "detail": "" if version in (None, "unavailable") else str(version),
            })
        return entries

    def _maintenance_entries(self):
        target = self._upgrade_input.strip() or "Latest stable GitHub release"
        if self._upgrade_editing is not None:
            target = self._upgrade_editing + self._glyph("▏", "_")
        entries = [{"kind": "heading", "text": "Application Upgrade"}]
        if self._overview_cache and self._overview_cache[0]:
            source = self._overview_cache[0]["source"]
            entries.append({"kind": "text", "text": "Active  " + str(source.get("version") or "Unknown")
                            + "  ·  " + str(source.get("summary") or "Unknown")})
        entries.extend([
            {"kind": "action", "id": "action:upgrade-review", "label": "Review upgrade",
             "payload": {"kind": "action", "action": "upgrade-review"}},
            {"kind": "action", "id": "action:edit-upgrade-target", "label": "Target",
             "detail": target, "payload": {"kind": "action", "action": "edit-upgrade-target"}},
            {"kind": "text", "role": "hint",
             "text": "Review runs verified target code. Only use trusted archives."},
            {"kind": "heading", "text": "Personal Neovim"},
            {"kind": "action", "id": "action:restore-personal", "label": "Restore personal extensions",
             "payload": {"kind": "action", "action": "restore-personal"}},
            {"kind": "text", "role": "hint",
             "text": "Personal downloads only. For managed tools use Packages."},
            {"kind": "text", "role": "hint",
             "text": "Review in Neovim. Wait for completion, then use :qa to return."},
            {"kind": "heading", "text": "Clean Up"},
        ])
        plan = self._clean_plan
        if plan is None:
            return entries + [{"kind": "text", "role": "hint", "text": "Scanning for cleanup items..."}]
        if plan.get("blocked"):
            return entries + [{"kind": "text", "role": "warning", "text": str(plan["blocked"])}]
        for notice in plan.get("notices", []):
            entries.append({"kind": "text", "role": "hint", "text": str(notice)})
        if not plan["items"]:
            return entries + [{"kind": "text", "role": "hint", "text": "Nothing to clean."}]
        selected = self._clean_selected
        if selected:
            size = sum(item["size"] for item in plan["items"] if item["path"] in selected)
            entries.append({"kind": "action", "id": "action:clean-review",
                            "label": "Review cleanup", "detail": f"{len(selected)} selected  ·  {human_size(size)}",
                            "payload": {"kind": "action", "action": "clean-review"}})
        for item in plan["items"]:
            path = item["path"]
            label = item.get("name") or Path(path).name
            if item.get("blocked"):
                entries.append({"kind": "text", "role": "hint",
                                "text": "Keep " + label + "  ·  " + str(item["blocked"])})
            else:
                entries.append({
                    "kind": "row", "id": "clean:" + path,
                    "payload": {"kind": "clean-item", "path": path},
                    "state": "on" if path in selected else "off",
                    "label": label,
                    "detail": renorm_manager.clean_category_label(item) + "  ·  " + human_size(item["size"]),
                })
        return entries

    def _python_detail_entries(self):
        report, error = self._status_for(self.base_config)
        python = (report or {}).get("python") or {}
        effective = python.get("effective") or {}
        configured = (self.base_config or {}).get("python") or {"mode": "auto", "path": None}
        pending = self.stage.get("python") or {"mode": "auto", "path": None}
        entries = [
            {"kind": "text", "role": "success" if effective.get("compatible") else "error",
             "text": "Available" if effective.get("compatible") else "Unavailable"},
            {"kind": "heading", "text": "Selection"},
            {"kind": "text", "text": "Configured  " + str(configured.get("mode", "auto")).title()},
            {"kind": "text", "text": "Effective  " + str(effective.get("path") or "Unavailable")},
            {"kind": "text", "text": "Version  " + str(effective.get("version") or "Unavailable")},
            {"kind": "text", "text": "Provider  " + str(effective.get("source") or "Unavailable")},
        ]
        if pending != configured:
            entries.append({"kind": "text", "role": "warning",
                            "text": "Staged Python  "
                                    + (str(pending.get("path")) if pending.get("path") else "Auto")})
        if python.get("environment"):
            entries.append({"kind": "text", "role": "warning",
                            "text": "RENORM_PYTHON override  " + str(python["environment"])})
        if python.get("configured_error"):
            entries.append({"kind": "text", "role": "warning",
                            "text": "Maintenance fallback  " + str(python["configured_error"])})
        entries.append({"kind": "action", "id": "action:select-python",
                        "label": "Select Interpreter", "payload": {"kind": "action", "action": "select-python"}})
        entries.append({"kind": "action", "id": "action:back",
                        "label": "Back", "payload": {"kind": "action", "action": "back"}})
        return entries

    def _package_detail_entries(self, name):
        inventory, error = self._inventory()
        record = ((inventory or {}).get("by_name") or {}).get(name)
        if error is not None:
            return [{"kind": "text", "role": "error", "text": "Inventory unavailable: " + error}]
        if record is None:
            return [{"kind": "text", "role": "warning", "text": "This package is no longer in the inventory."}]
        status = record.get("status")
        role = {"incompatible": "error", "unsupported": "warning",
                "uninstalled": "hint", "not-checked": "warning",
                "compatible": "success"}.get(status, "hint")
        entries = [
            {"kind": "text", "role": role, "text": record.get("status_label") or status or "Unknown"},
            {"kind": "text", "text": "Version  " + str(record.get("version") or "Unknown")},
        ]
        if record.get("error"):
            entries.append({"kind": "text", "role": role, "text": str(record["error"])})
        entries.append({"kind": "heading", "text": "Configured Provider"})
        before = (self.base_config or {}).get("dependencies", {}).get("providers", {}).get(name)
        staged = self.stage["dependencies"]["providers"].get(name)
        for policy in renorm_manager.provider_options(self.app, name):
            label = "Mason (Private)" if policy == "private" and name in self.catalog.mason else policy.title()
            marker = ("Configured" if policy == before else "") + (
                "  Staged" if policy == staged and staged != before else "")
            entries.append({"kind": "action", "id": "provider:" + policy,
                            "label": label, "detail": marker,
                            "payload": {"kind": "action", "action": "select-provider",
                                        "name": name, "policy": policy}})
        candidates = record.get("candidates") or []
        if candidates:
            entries.append({"kind": "heading", "text": "Installed Providers"})
            for candidate in candidates:
                source = "Private" if candidate.get("source") == "private" else "Shared"
                entries.append({"kind": "text", "role": "title",
                                "text": f"{source} ({candidate.get('backend') or 'Provider'})"})
                entries.append({"kind": "text", "text": "  " + "  ·  ".join(filter(None, (
                    str(candidate.get("version") or "Unknown"),
                    "Owner " + (candidate.get("ownership") or "unknown"),
                    str(candidate.get("path") or ""))))})
                if candidate.get("error"):
                    entries.append({"kind": "text", "role": "hint", "text": "  " + str(candidate["error"])})
        else:
            entries.append({"kind": "text", "role": "hint", "text": "No installation is present"})
        used_by = record.get("used_by") or []
        entries.append({"kind": "heading", "text": "Used By"})
        if used_by:
            for label in used_by:
                entries.append({"kind": "text", "text": "  " + str(label)})
        else:
            entries.append({"kind": "text", "role": "hint", "text": "  Not referenced by the Catalog."})
        if record.get("runtime_dependencies"):
            entries.append({"kind": "heading", "text": "Dependencies"})
            entries.append({"kind": "text", "text": "  " + ", ".join(record["runtime_dependencies"])})
        if record.get("dependents"):
            entries.append({"kind": "heading", "text": "Required By"})
            entries.append({"kind": "text", "text": "  " + ", ".join(record["dependents"])})
        entries.extend(self._package_operation_entries(name, record))
        entries.append({"kind": "action", "id": "action:back",
                        "label": "Back", "payload": {"kind": "action", "action": "back"}})
        return entries

    def _package_operation_entries(self, name, record):
        actions = renorm_manager.package_operation_actions(self.app, name, deps=self._dependencies())
        entries = [{"kind": "heading", "text": "Operations"}]
        if not actions:
            entries.append({"kind": "text", "role": "hint",
                            "text": "No installation operation is eligible for the current record."})
            return entries
        for action in actions:
            entries.append({
                "kind": "action", "id": "action:" + action["action"],
                "label": action["label"],
                "role": "button_warning" if action["action"] == "package-uninstall" else "button",
                "payload": {"kind": "action", "action": action["action"], "name": name},
            })
        return entries

    def _detail_entries(self):
        detail = self.detail or {}
        if detail.get("kind") == "python":
            return self._python_detail_entries()
        return self._package_detail_entries(detail.get("name"))

    def _loading_row(self):
        if self._load_error:
            return {"kind": "text", "role": "error", "text": self._load_error + "  ·  r Reload"}
        return {"kind": "text", "role": "hint", "text": "Loading dependency status..."}

    def _entries(self):
        if (self._loading or self._load_error) and (
                self.mode == "detail" or self.mode == "main" and self.page == "packages"):
            return [self._loading_row()]
        if self.mode == "detail":
            return self._detail_entries()
        if self.page == "overview":
            return self._overview_entries()
        if self.page == "features":
            return self._feature_entries(self.tabs[self.page])
        if self.page == "packages":
            return self._package_entries()
        return self._maintenance_entries()

    # -- drawing ----------------------------------------------------------

    def _init_styles(self, screen):
        # Prompt owns the first color pairs. Keep the Manager selection independent.
        palette = PALETTES["dark"]
        self.styles = {}
        colors = {"body": 255, "title": 117, "border": 240, "hint": 248,
                  "success": 114, "warning": 221, "error": 210}
        pair = len(palette)
        for name, foreground in colors.items():
            for selected in (False, True):
                pair += 1
                role = "selected_" + name if selected else name
                try:
                    curses.init_pair(pair, foreground, 24 if selected else palette["body"][1])
                    style = curses.color_pair(pair)
                except curses.error:
                    style = curses.A_REVERSE if selected else curses.A_NORMAL
                if selected or name in ("title", "error"):
                    style |= curses.A_BOLD
                self.styles[role] = style
        self.styles["selected"] = self.styles["selected_body"]
        self.styles["section"] = self.styles["title"]
        self.styles["button"] = self.styles["body"]
        self.styles["button_warning"] = self.styles["warning"]
        self.styles["selected_button_warning"] = self.styles["selected_warning"]
        self.styles["note"] = self.styles["hint"]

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

    def _line(self, y, x, width, role="border"):
        if width > 0:
            self._put(y, x, self._glyph("─", "-") * width, role)

    def _word_wrap(self, text, width):
        lines = list(wrap(clean(str(text)), max(1, width)))
        return lines or [""]

    def _selected_role(self, role):
        candidate = "selected_" + role
        return candidate if candidate in self.styles else "selected"

    def _visual_lines(self, entries, width):
        visual = []
        content_width = max(1, width - 4)
        for entry in entries:
            kind = entry.get("kind")
            if kind == "heading":
                if visual:
                    visual.append(("", "body", None))
                for line in self._word_wrap(entry["text"], content_width):
                    visual.append((line, "section", None))
            elif kind == "text":
                for line in self._word_wrap(entry.get("text", ""), content_width):
                    visual.append(("  " + line, entry.get("role", "body"), None))
            elif kind == "row":
                mark = {"on": "[x]", "off": "[ ]", "mixed": "[-]"}.get(entry.get("state"))
                prefix = (mark + " ") if mark else ""
                indent = " " * int(entry.get("indent", 0))
                text = indent + prefix + entry.get("label", "")
                if entry.get("detail"):
                    text += "  " + str(entry["detail"])
                lines = self._word_wrap(text, content_width)
                for index, line in enumerate(lines):
                    visual.append(("  " + ("  " if index else "") + line,
                                   entry.get("role", "body"), entry["id"]))
            elif kind == "action":
                text = entry.get("label", "")
                if entry.get("detail"):
                    text += "  " + str(entry["detail"])
                lines = self._word_wrap(text, content_width)
                for index, line in enumerate(lines):
                    visual.append(("  " + ("  " if index else "") + line,
                                   entry.get("role", "button"), entry["id"]))
        return visual

    def _selectable_ids(self, entries):
        return [entry["id"] for entry in entries if entry.get("id")]

    def _current_index(self, selectable):
        if not selectable:
            return None
        key = self._view_key()
        selected = self.selection.get(key)
        if selected not in selectable:
            selected = selectable[0]
            self.selection[key] = selected
        return selectable.index(selected)

    def _move(self, delta, entries=None, page=None):
        entries = self._entries() if entries is None else entries
        selectable = self._selectable_ids(entries)
        if not selectable or self.page == "overview":
            key = self._view_key()
            self.scroll[key] = max(0, self.scroll.get(key, 0) + (page or delta))
            return
        index = self._current_index(selectable)
        if page is not None:
            index += page
        else:
            index += delta
        index = max(0, min(len(selectable) - 1, index))
        self.selection[self._view_key()] = selectable[index]

    def _selected_entry(self, entries=None):
        entries = self._entries() if entries is None else entries
        selectable = self._selectable_ids(entries)
        index = self._current_index(selectable)
        if index is None:
            return None
        wanted = selectable[index]
        return next(entry for entry in entries if entry.get("id") == wanted)

    def _open_page(self, index):
        self.page = PAGES[index][0]
        self.menu_focus = False
        self._set_notice("")

    def _draw_menu(self, height, width):
        wide = width >= 86 and height >= 12
        left = 20 if wide else 0
        self._menu_hits.clear()

        def item(y, x, label, role, page, tab=None):
            end = min(width - 1, x + display_width(label))
            self._put(y, x, clip(label, end - x), role)
            self._menu_hits.append((y, x, end, page, tab))
            return end + 1

        x = 2
        for index, (page, label) in enumerate(PAGES):
            role = ("selected" if self.menu_focus else "title") if page == self.page else "body"
            marker = self._glyph("▶", ">") if role == "selected" else " "
            text = f"{marker} {index + 1} {label}"
            if not wide and width < 64 and page != self.page:
                text = f" {index + 1} "
            if wide:
                item(4 + index * 2, 1, text.ljust(17), role, index)
            else:
                x = item(1, x, text, role, index)
        if wide:
            for y in range(1, height - 3):
                self._put(y, left - 1, self._glyph("│", "|"), "border")
        x = left + 2
        tabs = TABS.get(self.page, ())
        if not tabs and wide:
            self._put(1, x, dict(PAGES)[self.page], "title")
        compact = sum(len(label) + 3 for _, label in tabs) > width - x
        for tab, label in tabs:
            active = tab == self.tabs[self.page]
            if compact:
                label = label.split()[0]
            x = item(1 if wide else 2, x, f"[{label}]" if active else " " + label + " ",
                     "title" if active else "hint", None, tab)
        return left

    def _table_line(self, y, x, width, entry=None, active=False):
        packages = self.page == "packages"
        language = not packages and self.tabs["features"] == "language"
        if entry is None:
            label = "Package" if packages else "Language" if language else "Feature"
            setting = "Provider" if packages else "Default" if language else "Setting"
            status = "Readiness" if language else "Status"
            detail = "Version" if packages else "Components / tools" if language else "Dependencies"
            role = status_role = detail_role = "title"
        else:
            label = entry["label"]
            setting = entry["provider"] if packages else entry["state"].title()
            status, detail = entry["status"], entry["detail"]
            role, detail_role = "body", "hint"
            status_role = entry.get("role") or {
                "Available": "success", "Compatible": "success", "Incompatible": "error",
                "Unavailable": "warning", "Partial": "warning",
            }.get(status, "hint")
        # Reserve the key columns. Small terminals show the last column below the list.
        setting_width = 10 if packages else 9
        status_width = 14
        if width < 38:
            setting_width = 0
        remaining = width - 2 - setting_width - status_width
        name_width = max(1, min(36, remaining // 2 + 2) if remaining >= 36 else remaining)
        if active:
            self._put(y, x, " " * width, "selected")
            self._put(y, x, self._glyph("▶", ">"), "selected_title")
        end = x + width
        x += 2
        clipped = False
        for value, size, color in ((label, name_width, role), (setting, setting_width, role),
                                   (status, status_width, status_role), (detail, width, detail_role)):
            cell = clip(clean(value), min(size - 1, end - x))
            if cell:
                self._put(y, x, cell, self._selected_role(color) if active else color)
            clipped |= cell != value
            x += size
        if active and clipped:
            return "  ·  ".join(filter(None, (label.strip(), setting, detail)))
        return ""

    def _hints(self, width):
        if self._upgrade_editing is not None:
            return "Version or .tar.gz path   Empty for latest   Enter Save   Esc Cancel"
        if self._package_editing:
            return "Type to edit   Backspace Delete   Enter/Esc Done"
        if self.mode == "detail":
            return "↑↓ Move   Enter Select   Esc Back"
        if self.menu_focus:
            return "↑↓ / 1–4 Preview   Enter or click Open"
        if self.page == "overview":
            return "↑↓ Scroll   Enter Personal configuration   Esc Menu"
        if self.page == "maintenance":
            return "↑↓ Move   Enter Select   Space Toggle item   Esc Menu"
        if width < 67:
            actions = "Enter Open  / Find" if self.page == "packages" else "Space Toggle"
            return "←→ Tabs  " + actions + "  Esc Menu"
        if self.page == "packages":
            actions = "Enter Details  Space Provider  / Search"
        elif self.tabs["features"] == "language":
            actions = "Enter Expand  Space Toggle"
        else:
            actions = "Enter/Space Toggle"
        return "↑↓ Move  ←→ Tabs  " + actions + "  Esc Menu"

    def _draw(self):
        if self._screen is None:
            return
        self._screen.bkgdset(" ", self.styles.get("body", curses.A_NORMAL))
        self._screen.erase()
        height, width = self._screen.getmaxyx()
        if self.mode in ("review", "text"):
            self._draw_overlay(height, width)
            self._screen.refresh()
            return
        title = renorm_manager.MANAGER_TITLE
        self._put(0, 2, clip(title, width - 4), "title")
        if self._dirty():
            self._put(0, max(2 + len(title) + 1, width - 19), "Staged changes", "warning")
        self._row_hits.clear()
        left = 0
        if self.mode == "main":
            left = self._draw_menu(height, width)
        else:
            title = (self.detail or {}).get("name") or (self.detail or {}).get("kind", "")
            self._put(1, 2, clip(self._glyph("› ", "> ") + str(title), max(1, width - 4)), "title")
        self._line(3, left, width - left)
        if self.notice:
            self._put(2 if left or self.mode != "main" else 3, left + 2,
                      clip(self.notice, width - left - 4), self.notice_role)
        entries = self._entries()
        table = self.mode == "main" and self.page in TABS
        rows = [entry for entry in entries if entry["kind"] == "row"] if table else []
        body_start = 4
        if rows:
            for entry in entries:
                if entry["kind"] == "text":
                    self._put(body_start, left + 2, clip(clean(entry["text"]), width - left - 4),
                              entry.get("role", "hint"))
                    body_start += 1
            self._table_line(body_start, left + 2, width - left - 4)
            body_start += 1
            visual = [("", "body", entry["id"]) for entry in rows]
        else:
            visual = self._visual_lines(entries, width - left - 2)
        selectable = self._selectable_ids(entries)
        selected_id = None
        if selectable:
            index = self._current_index(selectable)
            selected_id = selectable[index]
        selected_visual = next((i for i, (text, role, key) in enumerate(visual)
                                if selected_id is not None and key == selected_id), None)
        room = max(1, height - body_start - 3)
        key = self._view_key()
        scroll = self.scroll.get(key, 0)
        if selected_visual is not None and self.page != "overview":
            if selected_visual < scroll:
                scroll = selected_visual
            elif selected_visual >= scroll + room:
                scroll = selected_visual - room + 1
        scroll = max(0, min(scroll, max(0, len(visual) - room)))
        self.scroll[key] = scroll
        summary = ""
        for row, index in enumerate(range(scroll, min(len(visual), scroll + room)), body_start):
            text, role, entry_key = visual[index]
            active = (selected_id is not None and entry_key == selected_id
                      and (self.mode != "main" or not self.menu_focus))
            space = width - left - 4
            if rows:
                extra = self._table_line(row, left + 2, space, rows[index], active)
                if extra:
                    summary = extra
                self._row_hits[row] = (left + 2, rows[index])
            else:
                if entry_key and self.mode == "main":
                    self._row_hits[row] = (left + 2, next(e for e in entries if e.get("id") == entry_key))
                if active:
                    if index == selected_visual:
                        text = self._glyph("▶ ", "> ") + text.lstrip()
                    self._put(row, left + 2, " " * space, "selected")
                self._put(row, left + 2, clip(text, space),
                          self._selected_role(role) if active else role)
        self._line(height - 3, 0, width)
        if summary:
            self._put(height - 3, 2, clip(" " + clean(summary) + " ", width - 4), "hint")
        self._put(height - 2, 2, clip(self._hints(width - 4), width - 4), "body")
        if not self._package_editing and self._upgrade_editing is None:
            footer = "a Review   r Reload   ? Help   q Quit" if self.mode == "main" else "r Reload   q Quit"
            self._put(height - 1, 2, clip(footer, width - 4), "hint")

    def _draw_overlay(self, height, width):
        if self.mode == "review":
            data = self.review or {}
            lines = data.get("lines") or []
        else:
            data = self.text or {}
            lines = data.get("lines") or []
        self._put(0, 2, clip(data.get("title") or "", max(1, width - 4)), "title")
        self._put(1, 2, clip(data.get("subtitle") or "", max(1, width - 4)), "hint")
        self._line(2, 0, width)
        visual = []
        for role, text in lines:
            role = role if role in self.styles else "body"
            for line in self._word_wrap(text, max(1, width - 6)):
                visual.append((line, role))
        room = max(1, height - 6)
        scroll = max(0, min(data.get("scroll", 0), max(0, len(visual) - room)))
        data["scroll"] = scroll
        for index, (line, role) in enumerate(visual[scroll:scroll + room]):
            self._put(3 + index, 2, line, role)
        self._line(height - 3, 0, width)
        if self.mode == "review":
            can_apply = data.get("can_apply")
            hints = ("↑↓ PgUp PgDn Scroll   Enter/y Apply   Esc Cancel"
                     if can_apply else "↑↓ PgUp PgDn Scroll   Blocked: Esc Close")
        else:
            hints = "↑↓ PgUp PgDn Scroll   Esc/Enter Close"
        self._put(height - 2, 2, clip(hints, max(1, width - 4)), "hint")

    # -- input ------------------------------------------------------------

    def _handle(self, key):
        if getattr(self, "_package_editing", False) and self._top_page() == "packages":
            if key in ("\x1b", ESCAPE, "\n", "\r", curses.KEY_ENTER):
                self._package_editing = False
                return False
            if key in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
                self._package_search = "".join(list(graphemes(self._package_search))[:-1])
                return False
            if printable_input(key) and key not in ("\t",):
                self._package_search += key
            return False
        if self._upgrade_editing is not None:
            if key in ("\x1b", ESCAPE):
                self._upgrade_editing = None
            elif key in ("\n", "\r", curses.KEY_ENTER):
                self._upgrade_input = self._upgrade_editing.strip()
                self._upgrade_editing = None
                self.selection[self._view_key()] = "action:upgrade-review"
            elif key in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
                self._upgrade_editing = "".join(list(graphemes(self._upgrade_editing))[:-1])
            elif printable_input(key):
                self._upgrade_editing += key
            return False
        if key != curses.KEY_RESIZE and self.notice:
            self.notice = ""
        if key == curses.KEY_RESIZE:
            return False
        if self.mode == "review":
            return self._handle_review(key)
        if self.mode == "text":
            return self._handle_text(key)
        if key in ("q", "Q"):
            return self._quit_flow()
        if key in ("\x1b", ESCAPE):
            if self.mode == "detail":
                self.mode = "main"
                self.detail = None
                return False
            self.menu_focus = True
            return False
        if self.mode == "main":
            if isinstance(key, str) and key in ("1", "2", "3", "4"):
                self.page = PAGES[int(key) - 1][0]
                self.menu_focus = True
                return False
            if self.menu_focus:
                if key in (curses.KEY_DOWN, "j", curses.KEY_UP, "k"):
                    step = 1 if key in (curses.KEY_DOWN, "j") else -1
                    index = next(i for i, pair in enumerate(PAGES) if pair[0] == self.page)
                    self.page = PAGES[max(0, min(len(PAGES) - 1, index + step))][0]
                    return False
                if key in ("\n", "\r", curses.KEY_ENTER):
                    self.menu_focus = False
                    return False
            elif self.page in TABS and key in (curses.KEY_LEFT, "h", curses.KEY_BTAB, curses.KEY_RIGHT, "l", "\t"):
                tabs = list(dict(TABS[self.page]))
                step = -1 if key in (curses.KEY_LEFT, "h", curses.KEY_BTAB) else 1
                self.tabs[self.page] = tabs[(tabs.index(self.tabs[self.page]) + step) % len(tabs)]
                return False
            if key == "?":
                self._show_help()
                return False
        if key == "a":
            self._start_config_review()
            return False
        if key == "r":
            self._reload_action()
            return False
        if self.mode == "main" and self.menu_focus and key != curses.KEY_MOUSE:
            return False
        if key == "/" and self.mode == "main" and self.page == "packages":
            self._package_editing = True
            self._set_notice("")
            return False
        if key in (curses.KEY_UP, "k"):
            self._move(-1)
            return False
        if key in (curses.KEY_DOWN, "j"):
            self._move(1)
            return False
        if key == curses.KEY_PPAGE:
            self._move(0, page=-max(1, self._screen.getmaxyx()[0] - 7 if self._screen else 10))
            return False
        if key == curses.KEY_NPAGE:
            self._move(0, page=max(1, self._screen.getmaxyx()[0] - 7 if self._screen else 10))
            return False
        if key == curses.KEY_HOME:
            entries = self._entries()
            selectable = self._selectable_ids(entries)
            if selectable:
                self.selection[self._view_key()] = selectable[0]
            return False
        if key == curses.KEY_END:
            entries = self._entries()
            selectable = self._selectable_ids(entries)
            if selectable:
                self.selection[self._view_key()] = selectable[-1]
            return False
        if key in ("\n", "\r", curses.KEY_ENTER):
            entry = self._selected_entry()
            if entry:
                self._activate_entry(entry)
            return False
        if key == " ":
            entry = self._selected_entry()
            if entry and not (self.mode == "main" and self.page == "maintenance"
                              and entry["kind"] == "action"):
                self._toggle_entry(entry)
            return False
        if key == curses.KEY_MOUSE:
            self._mouse()
            return False
        return False

    def _handle_overlay_scroll(self, data, key, room):
        if key in (curses.KEY_UP, "k"):
            data["scroll"] = max(0, data.get("scroll", 0) - 1)
        elif key in (curses.KEY_DOWN, "j"):
            data["scroll"] = data.get("scroll", 0) + 1
        elif key == curses.KEY_PPAGE:
            data["scroll"] = max(0, data.get("scroll", 0) - room)
        elif key == curses.KEY_NPAGE:
            data["scroll"] = data.get("scroll", 0) + room
        elif key == curses.KEY_HOME:
            data["scroll"] = 0
        elif key == curses.KEY_END:
            data["scroll"] = 10 ** 6
        elif key == curses.KEY_MOUSE:
            try:
                _, _x, _y, _, event = self._get_mouse()
            except curses.error:
                return
            data["scroll"] = max(0, data.get("scroll", 0) + wheel_delta(event))

    def _handle_review(self, key):
        data = self.review or {}
        height = self._screen.getmaxyx()[0] if self._screen else 24
        room = max(1, height - 6)
        if key in ("\x1b", ESCAPE, "\x03", "q", "n"):
            if (data.get("request") or {}).get("kind") == "upgrade":
                self._cleanup_upgrade()
            self.review = None
            self.mode = data.get("parent_mode", "main")
            return False
        if key in ("\n", "\r", curses.KEY_ENTER, "y", "Y"):
            if data.get("can_apply"):
                self._apply_review()
            else:
                self._set_notice("This plan is blocked and cannot be applied", "warning")
            return False
        self._handle_overlay_scroll(data, key, room)
        return False

    def _handle_text(self, key):
        data = self.text or {}
        height = self._screen.getmaxyx()[0] if self._screen else 24
        room = max(1, height - 6)
        if key in ("\x1b", ESCAPE, "\x03", "q", "\n", "\r", curses.KEY_ENTER):
            self.text = None
            self.mode = self.text_parent
            if self.mode == "detail" and not self.detail:
                self.mode = "main"
            self._set_notice("")
            return False
        self._handle_overlay_scroll(data, key, room)
        return False

    def _mouse(self):
        try:
            _, x, y, _, event = self._get_mouse()
        except curses.error:
            return
        if event & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED) and self.mode == "main":
            for row, start, end, page, tab in self._menu_hits:
                if row == y and start <= x < end:
                    if tab is None:
                        self._open_page(page)
                    else:
                        self.tabs[self.page] = tab
                        self.menu_focus = False
                    return
            if y in self._row_hits:
                start, entry = self._row_hits[y]
                if x >= start:
                    self.menu_focus = False
                    self.selection[self._view_key()] = entry["id"]
                    self._activate_entry(entry)
                    return
        if delta := wheel_delta(event):
            if self.mode == "main" and self.menu_focus:
                self._handle(curses.KEY_DOWN if delta > 0 else curses.KEY_UP)
            else:
                self._move(delta)

    def _get_mouse(self):
        return self._mouse_input.getmouse() if self._mouse_input else curses.getmouse()

    def _reload_action(self):
        self._cleanup_upgrade()
        self.review = None
        previous = self.base_snapshot
        had_draft = self._dirty() or self.config_conflict
        if not self._reload_config(keep_stage=True):
            self._set_notice("Configuration reload failed: " + self.config_error,
                             "warning")
            return
        if previous == self.base_snapshot:
            self._set_notice("Reloaded configuration and dependency state")
        elif had_draft:
            self._set_notice("Reloaded configuration from disk; staged changes discarded")
        else:
            self._set_notice("Reloaded configuration and dependency state")

    def _quit_flow(self):
        if self._dirty():
            choice = self._prompt.confirm(
                "Discard staged configuration changes?", [("cancel", "Cancel"), ("discard", "Discard")],
                default="cancel", dangerous=True)
            if choice != "discard":
                return False
        return True

    # -- actions ----------------------------------------------------------

    def _activate_entry(self, entry):
        payload = entry.get("payload") or {}
        kind = payload.get("kind")
        if kind == "clean-item":
            self._toggle_entry(entry)
        elif kind == "feature":
            self._toggle_feature(payload["id"])
        elif kind == "language":
            self.expanded_languages ^= {payload["id"]}
        elif kind == "component":
            self._toggle_component(payload["id"], payload["role"])
        elif kind == "package":
            self.detail = {"kind": "package", "name": payload["name"]}
            self.mode = "detail"
            self._set_notice("")
        elif kind == "python":
            self.detail = {"kind": "python"}
            self.mode = "detail"
            self._set_notice("")
        elif kind == "action":
            self._run_action(payload)
        elif kind == "package-operation":
            self._start_operation_review(payload.get("request"), payload.get("title"))
        elif kind == "clean-item":
            pass

    def _toggle_entry(self, entry):
        payload = entry.get("payload") or {}
        kind = payload.get("kind")
        if kind == "feature":
            self._toggle_feature(payload["id"])
        elif kind == "language":
            self._toggle_language(payload["id"])
        elif kind == "component":
            self._toggle_component(payload["id"], payload["role"])
        elif kind == "package":
            self._cycle_policy(payload["name"])
        elif kind == "python":
            self.detail = {"kind": "python"}
            self.mode = "detail"
        elif kind == "clean-item":
            path = payload.get("path")
            selected = set(self._clean_selected or ())
            if path in selected:
                selected.remove(path)
            else:
                selected.add(path)
            self._clean_selected = selected
        elif kind == "action":
            self._activate_entry(entry)

    def _run_action(self, payload):
        action = payload.get("action")
        if action == "personal":
            self._set_notice(renorm_settings_ui.personal_configuration(self.app, self._prompt))
        elif action == "restore-personal":
            self._set_notice(renorm_settings_ui.restore_personal(self.app, self._prompt))
        elif action == "back":
            self.detail = None
            self.mode = "main"
            self._set_notice("")
        elif action == "select-provider":
            self._stage_policy(payload["name"], payload["policy"])
        elif action == "select-python":
            self._python_picker()
        elif action == "edit-upgrade-target":
            self._upgrade_editing = self._upgrade_input
        elif action == "clean-review":
            self._start_operation_review(
                {"kind": "clean", "paths": sorted(self._clean_selected or ())}, "Clean up")
        elif action == "upgrade-review":
            self._start_upgrade_review()
        elif action == "package-install":
            self._start_operation_review(
                {"kind": "install", "names": [payload["name"]]}, "Install " + payload["name"])
        elif action == "package-repair":
            self._start_operation_review(
                {"kind": "repair", "names": [payload["name"]]}, "Repair " + payload["name"])
        elif action == "package-uninstall":
            self._start_operation_review(
                {"kind": "package-uninstall", "name": payload["name"]},
                "Uninstall " + payload["name"])

    # -- reviewed configuration and operations ----------------------------

    def _start_config_review(self):
        if self.config_error is not None:
            self._set_notice("Configuration is read-only: " + self.config_error, "warning")
            return
        if not self._dirty():
            self._set_notice("No pending changes")
            return
        try:
            plan, error = self._config_plan()
        except renorm_manager.ConfigChanged:
            self.review = None
            self.config_conflict = True
            self.mode = "main"
            self._set_notice("Configuration changed in another session; press r to reload",
                             "warning")
            return
        if error is not None:
            self._show_text("Configuration plan unavailable",
                            [("warning", error)], parent="main")
            return
        lines = []
        changes = plan.get("changes") or {}
        lines.append(("section", "Configuration changes"))
        for item in changes.get("features") or []:
            lines.append(("success" if item["enabled"] else "warning",
                          ("+ " if item["enabled"] else "- ") + item["name"]))
        for item in changes.get("components") or []:
            lines.append(("success" if item["enabled"] else "warning",
                          ("+ " if item["enabled"] else "- ") + item["name"]))
        for item in changes.get("providers") or []:
            lines.append(("body",
                          f"{item['name']}: {str(item['before']).title()} -> "
                          f"{str(item['after']).title()}"))
        python_change = changes.get("python")
        if python_change:
            before, after = python_change["before"], python_change["after"]
            lines.append(("body", "Python: " + str(before.get("mode", "auto")).title()
                          + " -> " + str(after.get("mode", "auto")).title()
                          + ((" " + str(after.get("path"))) if after.get("path") else "")))
        if not any((changes.get("features"), changes.get("components"),
                    changes.get("providers"), python_change)):
            lines.append(("hint", "No configuration changes are staged."))
        warnings = plan.get("warnings") or []
        if warnings:
            lines.append(("section", "Provider Warnings"))
            for warning in warnings:
                lines.append(("error" if warning["severity"] == "error" else "warning",
                              warning["message"]))
        lines.append(("section", "Apply"))
        lines.append(("body", plan.get("output") or ""))
        for blocker in plan.get("blockers") or []:
            lines.append(("warning", "Blocked: " + str(blocker)))
        value = {
            "version": renorm_manager.PLAN_VERSION,
            "kind": "config",
            "base": plan.get("base"),
            "config": json.loads(json.dumps(self.stage)),
            "output": plan.get("output"),
            "digest": plan.get("digest"),
        }
        self.review = {
            "title": "Review & Apply Configuration",
            "subtitle": "Review the complete configuration change before saving. "
                        "No packages are installed or removed.",
            "lines": lines,
            "can_apply": not plan.get("blockers"),
            "kind": "config",
            "value": value,
            "parent_mode": "main",
            "scroll": 0,
        }
        self.mode = "review"

    def _start_operation_review(self, request, title):
        if request is None:
            return
        if request.get("kind") != "clean" and self._dirty():
            self._set_notice("Apply or discard staged configuration changes before package operations",
                             "warning")
            return
        try:
            plan = renorm_manager.build_operation_plan(self.app, request)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            self._show_text(title, [("warning", "Plan unavailable: " + str(error))], parent="main")
            return
        lines = renorm_manager.operation_review_lines(plan)
        problems = renorm_manager.operation_problems(plan)
        value = {
            "version": renorm_manager.PLAN_VERSION,
            "kind": request.get("kind"),
            "request": request,
            "expect": renorm_manager.plan_digest(plan),
        }
        self.review = {
            "title": title,
            "subtitle": ("Only the selected items below will be removed." if request["kind"] == "clean"
                         else "Review the complete plan and Additional Installations before applying."),
            "lines": lines,
            "can_apply": not problems,
            "kind": "operation",
            "value": value,
            "request": request,
            "plan": plan,
            "dangerous": request.get("kind") == "package-uninstall",
            "parent_mode": "main",
            "scroll": 0,
        }
        self.mode = "review"

    def _start_upgrade_review(self):
        if self._dirty():
            self._set_notice("Apply or discard staged configuration changes before Upgrade",
                             "warning")
            return
        self._cleanup_upgrade()
        if self._screen is not None:
            self._set_notice("Preparing and verifying the upgrade plan...")
            self._draw()
            self._screen.refresh()
        try:
            prepared = renorm_manager.prepare_upgrade(
                self.app, self._upgrade_input.strip() or None)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            self._show_text("Upgrade plan unavailable",
                            [("warning", str(error))], parent="main")
            return
        finally:
            self._set_notice("")
        self._upgrade_prepared = prepared
        plan = prepared["plan"]
        problems = renorm_manager.operation_problems(plan)
        self.review = {
            "title": "Application Upgrade",
            "subtitle": "Review the complete upgrade plan and Additional Installations before applying.",
            "lines": renorm_manager.operation_review_lines(plan),
            "can_apply": not problems,
            "kind": "operation",
            "value": {
                "version": renorm_manager.PLAN_VERSION,
                "kind": "upgrade",
                "request": prepared["request"],
                "expect": renorm_manager.plan_digest(plan),
            },
            "request": prepared["request"],
            "plan": plan,
            "dangerous": False,
            "parent_mode": "main",
            "scroll": 0,
        }
        self.mode = "review"

    def _apply_review(self):
        data = self.review or {}
        value = data.get("value")
        title = data.get("title") or "Apply"
        if value is None:
            return
        before = (self.base_config, self.stage, self.config_source)
        code, output = self._run_plan(value, title, concise=data.get("kind") == "config")
        is_upgrade = (data.get("request") or {}).get("kind") == "upgrade"
        if is_upgrade:
            self._cleanup_upgrade()
        self.review = None
        if is_upgrade and code == 0:
            self._exit_after_upgrade = True
            return
        if data.get("kind") == "config":
            if code == renorm_manager.PLAN_CHANGED:
                self._reload_config()
                self.mode = "main"
                self._set_notice("The plan changed; review the configuration again", "warning")
                return
            if code == renorm_manager.CONFIG_CHANGED:
                self._invalidate()
                self.config_conflict = True
                self.mode = "main"
                self._set_notice("Configuration changed in another session; press r to reload", "warning")
                return
            if code == 0:
                self._reload_config()
                self.mode = "main"
                self._set_notice("Configuration applied", "title")
                return
            self._invalidate()
            self._show_text(title + " failed",
                            [("warning", f"Exit status {code}")]
                            + [("body", line) for line in output.splitlines()],
                            parent="main")
            return
        if code == renorm_manager.PLAN_CHANGED:
            self._invalidate()
            self.mode = "main"
            self._set_notice("The operation plan changed; review it again", "warning")
            return
        self._invalidate()
        try:
            self._reload_config()
        except (OSError, RuntimeError, ValueError) as error:
            self._set_notice("Configuration reload failed: " + str(error), "warning")
        if code == 0:
            self._show_text(title + " completed",
                            [("success", "Completed")]
                            + [("body", line) for line in output.splitlines()],
                            parent="main")
            self._set_notice("Completed: " + title, "title")
        else:
            self._show_text(title + " failed",
                            [("warning", f"Exit status {code}"),
                             ("body", "State was reloaded from the real records.")]
                            + [("body", line) for line in output.splitlines()],
                            parent="main")
            self._set_notice(f"{title} failed (exit {code})", "warning")

    def _run_plan(self, value, title, concise=False):
        path = renorm_manager.write_plan(self.app, value)
        argv = renorm_manager.renorm_argv(self.app, "_manager-run", str(path))
        try:
            return self._system(argv, title, concise=concise)
        finally:
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    def _system(self, argv, title, concise=False):
        if self._screen is None:
            return 1, ""
        if self._mouse_input:
            self._mouse_input.enable(False)
        curses.def_prog_mode()
        curses.endwin()
        output = []
        code = 1
        try:
            print(f"\n{title}…\n", flush=True)
            try:
                process = sp.Popen(argv, stdin=sp.DEVNULL, stdout=sp.PIPE,
                                   stderr=sp.STDOUT, text=True, errors="replace", bufsize=1)
                if process.stdout is not None:
                    for line in iter(process.stdout.readline, ""):
                        output.append(line)
                        if not concise or line.rstrip() in renorm_manager.APPLY_MILESTONES:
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
            return code, "".join(output)
        finally:
            curses.reset_prog_mode()
            self._screen.clear()
            self._screen.refresh()
            if self._mouse_input:
                self._mouse_input.enable(True)

    def _show_text(self, title, lines, parent="main"):
        self.text = {"title": title, "subtitle": "", "lines": list(lines), "scroll": 0}
        self.text_parent = parent
        self.mode = "text"

    def _show_help(self):
        self._show_text("RenormTerm Manager keys", [
            ("section", "Navigation"),
            ("body", "↑↓ Enter  choose a page, Esc returns to the menu"),
            ("body", "←→ / Tab  switch tabs within a page"),
            ("body", "Click     open a page, tab or package, expand a language or toggle a feature"),
            ("body", "1–4       preview a page, Enter or click to open"),
            ("body", "↑↓ / j k  move selection; PgUp/PgDn scroll; Home/End jump"),
            ("body", "Enter     expand a language, activate or open the selected row"),
            ("body", "Space     toggle feature/component or cycle staged Provider"),
            ("body", "Esc       return from details or cancel an operation"),
            ("body", "/         filter Packages by name, Provider or status"),
            ("body", "a         review and apply staged configuration changes"),
            ("body", "r         reload configuration and dependency state"),
            ("body", "?         show this help; q quits"),
            ("section", "Language support"),
            ("body", "Packages lists installations. Features controls built-in defaults and shows tool readiness."),
            ("body", "Personal tools.lua can change which servers run. Use :checkhealth vim.lsp in the file to check."),
            ("section", "Standalone Manager"),
            ("body", "Manager runs only from `renorm manage`. It does not require a workspace, "
                     "Neovim, Zellij, tmux, Git, Node or any optional dependency."),
        ], parent="main")
