"""Standalone RenormTerm Manager curses interface.

Only presentation, input handling and temporary draft state live here.
Dependency resolution, health checks, warnings, operation planning and
transactions are provided by ``renorm_manager`` and the shared maintenance,
install and clean cores.
"""

import curses
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess as sp
import sys

import renorm_config
import renorm_manager
from renorm_display import clip, display_width, graphemes, wrap
from renorm_prompt import (ESCAPE, PALETTES, MouseInput, Prompt, clean,
                           printable_input, terminal_ui, wheel_delta)


PAGES = (("overview", "Overview"), ("features", "Features"),
         ("packages", "Packages"), ("maintenance", "Maintenance"))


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
        self._rows_cache = []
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
        self._upgrade_input = ""
        self._upgrade_editing = False
        self._upgrade_prepared = None
        self._exit_after_upgrade = False
        self._exit_message = ("Application upgraded successfully. "
                              "Reopen RenormTerm Manager to continue.")

    # -- lifecycle and configuration --------------------------------------

    def _read_config(self):
        config, source = renorm_config.load_or_default(
            self.app, self.catalog, self.platform)
        return config, source, renorm_config.snapshot(self.app)

    def _adopt_config(self, config, source, snapshot):
        self.base_config = config
        self.config_source = source
        self.base_snapshot = snapshot
        self.stage = json.loads(json.dumps(config))
        self.config_error = None

    def _load_initial_config(self):
        try:
            self._adopt_config(*self._read_config())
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
            loaded = self._read_config()
        except (OSError, RuntimeError, ValueError) as error:
            self.config_error = str(error)
            return False
        self._adopt_config(*loaded)
        if staged is not None:
            self.stage = staged
        self.config_conflict = False
        self.review = None
        self._invalidate()
        return True

    def _invalidate(self):
        self._status_cache.clear()
        self._availability_cache.clear()
        self._inventory_cache.clear()
        self._overview_cache = None
        self._plan_cache.clear()
        self._clean_plan = None
        self._clean_selected = None
        self._rows_cache.clear()

    def _after_edit(self):
        self._invalidate()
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
        try:
            result = terminal_ui(self._main)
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

    def _main(self, screen):
        self._screen = screen
        self._init_styles(screen)
        screen.keypad(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self._mouse_input = MouseInput(screen)
        self._mouse_input.enable(True)
        self._prompt = Prompt(screen, "dark", mouse=self._mouse_input)
        try:
            while True:
                self._draw()
                try:
                    key = self._get_key()
                except (KeyboardInterrupt, EOFError):
                    break
                if key == curses.KEY_RESIZE:
                    self._draw()
                    continue
                try:
                    if self._handle(key) or self._exit_after_upgrade:
                        break
                except Exception as error:  # noqa: BLE001 - keep the TUI usable
                    self._set_notice(error.__class__.__name__ + ": " + str(error),
                                     "warning")
        finally:
            self._mouse_input.enable(False)
            self._cleanup_upgrade()

    def _get_key(self):
        return self._mouse_input.read() if self._mouse_input else self._screen.get_wch()

    def _set_notice(self, text, role="hint"):
        self.notice = text or ""
        self.notice_role = role

    def _glyph(self, unicode_value, ascii_value):
        return ascii_value if self.ascii else unicode_value

    # -- services and caches ----------------------------------------------

    def _status_for(self, config=None):
        key = ("base" if config == self.base_config else renorm_manager.canonical(config))
        if key not in self._status_cache:
            try:
                self._status_cache[key] = (renorm_manager.status_report(self.app, config), None)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._status_cache[key] = (None, str(error))
        return self._status_cache[key]

    def _overview(self):
        if self._overview_cache is None:
            try:
                self._overview_cache = (renorm_manager.overview(self.app), None)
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
                    renorm_manager.inventory(self.app, self.stage, self.base_config), None)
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
        if self.mode == "clean":
            return ("clean",)
        if self.mode == "upgrade":
            return ("upgrade",)
        return ("main", self.page)

    def _overview_entries(self):
        report, error = self._overview()
        if error is not None:
            return [{"kind": "text", "role": "error",
                     "text": "Overview unavailable: " + error}]
        status = report["status"]
        source = report["source"]
        deployment = report["deployment"]
        python = status.get("python") or {}
        effective = python.get("effective") or {}
        configured = python.get("configuration") or {}
        entries = []
        overall_role = "error" if any(item["severity"] == "error"
                                      for item in report["warnings"]) else (
            "warning" if report["warnings"] else "success")
        overall = ("Runtime incomplete" if overall_role == "error" else
                   "Runtime ready with attention" if overall_role == "warning" else
                   "Runtime ready")
        entries.append({"kind": "heading", "text": "Status"})
        entries.append({"kind": "text", "role": overall_role, "text": overall})
        if report["warnings"]:
            entries.append({"kind": "heading", "text": "Attention"})
            for warning in report["warnings"]:
                entries.append({"kind": "text",
                                "role": "error" if warning["severity"] == "error" else
                                        "warning" if warning["severity"] == "warning" else "hint",
                                "text": warning["message"]})
        else:
            entries.append({"kind": "text", "role": "hint", "text": "No attention items"})
        entries.append({"kind": "heading", "text": "Installation"})
        entries.append({"kind": "text", "text": "Version  " + str(source.get("version") or "Unknown")})
        entries.append({"kind": "text", "text": "Revision  " + str(source.get("summary") or "Unknown")})
        entries.append({"kind": "text", "text": "Ownership  " + str(deployment.get("owner") or "unknown")})
        entries.append({"kind": "text", "text": "Root  " + str(deployment.get("root") or "Unknown")})
        entries.append({"kind": "text", "text": "Platform  " + self.platform})
        entries.append({"kind": "text", "text": "Configuration  "
                        + str(status.get("configuration", {}).get("path") or "")})
        entries.append({"kind": "heading", "text": "Python Runtime"})
        if effective:
            entries.append({"kind": "text", "role": "success" if effective.get("compatible") else "warning",
                            "text": "Effective  " + "  ·  ".join(filter(None, (
                                effective.get("version"), effective.get("path"),
                                effective.get("source"),
                                "maintenance fallback" if effective.get("fallback") else None)))})
        else:
            entries.append({"kind": "text", "role": "error", "text": "Effective  Unavailable"
                            + ("  " + str(python.get("error")) if python.get("error") else "")})
        entries.append({"kind": "text", "text": "Policy  " + str(configured.get("mode", "auto")).title()
                        + (("  " + str(configured.get("selected"))) if configured.get("selected") else "")})
        if python.get("configured_error"):
            entries.append({"kind": "text", "role": "warning",
                            "text": "Maintenance fallback  " + str(python["configured_error"])})
        if python.get("environment"):
            entries.append({"kind": "text", "role": "warning",
                            "text": "RENORM_PYTHON override  " + str(python["environment"])})
        evidence = report.get("evidence")
        if evidence:
            entries.append({"kind": "heading", "text": "Preserved Evidence"})
            entries.append({"kind": "text", "role": "error",
                            "text": "Unfinished installation transaction  "
                                    + str(evidence.get("state") or "unreadable")})
            entries.append({"kind": "text", "text": "Journal  " + str(evidence.get("journal"))})
            if evidence.get("root"):
                entries.append({"kind": "text", "text": "Staging/backups  " + str(evidence.get("root"))})
        if self._dirty():
            entries.append({"kind": "text", "role": "warning",
                            "text": "Configuration edits are staged; press a to review and apply."})
        if self.config_conflict:
            entries.append({"kind": "text", "role": "warning",
                            "text": "Configuration changed in another session; press r to reload."})
        return entries

    def _feature_entries(self):
        if self.config_error is not None:
            return [{"kind": "text", "role": "error",
                     "text": "Configuration unavailable: " + self.config_error}]
        availability, error = self._availability(self.stage)
        if error is not None:
            availability = None
        entries = [{"kind": "heading", "text": "Language Support"}]
        for identifier, language in self.catalog.languages.items():
            roles = list(language.get("components", {}))
            enabled = [bool(self.stage["languages"].get(identifier, {}).get(role))
                       for role in roles]
            state = ("on" if roles and all(enabled) else
                     "off" if not any(enabled) else "mixed")
            detail = f"{sum(enabled)}/{len(roles)} on"
            entries.append({"kind": "row", "id": "language:" + identifier,
                            "payload": {"kind": "language", "id": identifier},
                            "state": state, "label": language["name"], "detail": detail})
            for role in roles:
                tools = list(language.get("components", {}).get(role, []))
                value = bool(self.stage["languages"].get(identifier, {}).get(role))
                if value and availability is not None:
                    available = bool((availability["components"].get(identifier) or {}).get(role))
                    right = "Available" if available else "Unavailable"
                else:
                    right = "Available" if value else "Off"
                entries.append({
                    "kind": "row", "id": f"component:{identifier}:{role}",
                    "payload": {"kind": "component", "id": identifier, "role": role},
                    "state": "on" if value else "off",
                    "indent": 2,
                    "label": role.upper(),
                    "detail": ", ".join(tools) + "  ·  " + right,
                    "role": "warning" if value and right == "Unavailable" else "body",
                })
        for group_id, title in (("preview", "Preview & Docs"),
                                ("integrations", "Integrations")):
            entries.append({"kind": "heading", "text": title})
            for identifier, feature in self.catalog.features.items():
                if (feature.get("group") != group_id
                        or not self.catalog.feature_applies(feature, self.platform)):
                    continue
                value = bool(self.stage["features"].get(identifier))
                if value and availability is not None:
                    available = bool(availability["features"].get(identifier))
                    right = "Available" if available else "Unavailable"
                else:
                    right = "Available" if value else "Off"
                entries.append({
                    "kind": "row", "id": "feature:" + identifier,
                    "payload": {"kind": "feature", "id": identifier},
                    "state": "on" if value else "off",
                    "label": feature["name"],
                    "detail": ", ".join(feature.get("tools", [])) + "  ·  " + right,
                    "role": "warning" if value and right == "Unavailable" else "body",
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
        if self._package_search:
            entries.append({"kind": "text", "role": "hint",
                            "text": "Filter: " + self._package_search})
        if not records:
            return entries + [{"kind": "text", "role": "hint",
                               "text": "No packages match the current filter."}]
        for record in records:
            if record.get("kind") == "python":
                detail = "  ·  ".join(filter(None, (
                    record["provider"], record["status_label"],
                    record.get("version"))))
                entries.append({"kind": "row", "id": "package:python-runtime",
                                "payload": {"kind": "python"},
                                "label": record["label"], "detail": detail,
                                "role": "warning" if not record["installed"] else "body"})
                continue
            name = record["name"]
            provider = str(record.get("provider") or "").title()
            detail = "  ·  ".join(filter(None, (
                provider, record.get("status_label"), record.get("version"))))
            status = record.get("status")
            role = "warning" if status in ("uninstalled", "incompatible", "unsupported",
                                           "not-checked", "activation") else "body"
            entries.append({"kind": "row", "id": "package:" + name,
                            "payload": {"kind": "package", "name": name},
                            "label": record.get("label") or name,
                            "detail": detail, "role": role})
        return entries

    def _maintenance_entries(self):
        report, error = self._overview()
        if error is not None:
            return [{"kind": "text", "role": "error", "text": "Installation details unavailable: " + error}]
        source = report["source"]
        deployment = report["deployment"]
        entries = [
            {"kind": "heading", "text": "Deployment"},
            {"kind": "text", "text": "Version  " + str(source.get("version") or "Unknown")},
            {"kind": "text", "text": "Revision  " + str(source.get("summary") or "Unknown")},
            {"kind": "text", "text": "Ownership  " + str(deployment.get("owner") or "unknown")},
            {"kind": "text", "text": "Root  " + str(deployment.get("root") or "Unknown")},
        ]
        evidence = report.get("evidence")
        if evidence:
            entries.append({"kind": "heading", "text": "Preserved Installation Evidence"})
            entries.append({"kind": "text", "role": "error",
                            "text": "State  " + str(evidence.get("state") or "unreadable")})
            entries.append({"kind": "text", "text": "Journal  " + str(evidence.get("journal"))})
            entries.append({"kind": "text", "role": "hint",
                            "text": "Manager keeps this evidence and does not run unverified recovery."})
        entries.append({"kind": "heading", "text": "Maintenance"})
        entries.append({"kind": "text", "role": "hint",
                        "text": "Close running RenormTerm work before maintenance operations."})
        entries.append({"kind": "action", "id": "action:open-clean",
                        "label": "Clean Up", "detail": "Review disposable resources and residual directories",
                        "payload": {"kind": "action", "action": "open-clean"}})
        entries.append({"kind": "action", "id": "action:open-upgrade",
                        "label": "Application Upgrade", "detail": "Review a complete shared upgrade plan",
                        "payload": {"kind": "action", "action": "open-upgrade"}})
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
            {"kind": "text", "text": "Compatibility  "
             + ("Compatible" if effective.get("compatible") else "Unavailable")},
        ]
        if pending != configured:
            entries.append({"kind": "text", "role": "warning",
                            "text": "Pending selection  "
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
            {"kind": "heading", "text": "Provider"},
            {"kind": "text", "text": "Configured  " + str(record.get("provider") or "").title()},
            {"kind": "text", "text": "Evidence  " + str(record.get("status_label") or "")},
        ]
        if record.get("error"):
            entries.append({"kind": "text", "role": "warning", "text": "Detail  " + str(record["error"])})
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
        actions = renorm_manager.package_operation_actions(self.app, name)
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

    def _entries(self):
        if self.mode == "detail":
            return self._detail_entries()
        if self.mode == "clean":
            return self._clean_entries()
        if self.mode == "upgrade":
            return self._upgrade_entries()
        if self.page == "overview":
            return self._overview_entries()
        if self.page == "features":
            return self._feature_entries()
        if self.page == "packages":
            return self._package_entries()
        return self._maintenance_entries()

    def _clean_entries(self):
        if self._clean_plan is None:
            try:
                self._clean_plan = renorm_manager.clean_plan(self.app)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                return [{"kind": "text", "role": "error", "text": "Clean plan unavailable: " + str(error)},
                        {"kind": "action", "id": "action:back", "label": "Back",
                         "payload": {"kind": "action", "action": "back"}}]
        plan = self._clean_plan
        available = {item["path"] for item in plan.get("items") or []
                     if not item.get("blocked")}
        if self._clean_selected is None:
            self._clean_selected = set(plan.get("default_selection") or ())
        self._clean_selected = {path for path in self._clean_selected if path in available}
        entries = [
            {"kind": "heading", "text": "Clean Up"},
            {"kind": "text", "role": "hint",
             "text": "Disposable resources start selected. Residual Private directories are "
                     "never selected automatically; recorded installations are never removed."},
        ]
        if plan.get("blocked"):
            entries.append({"kind": "text", "role": "warning",
                            "text": "Blocked: " + str(plan["blocked"])})
        for notice in plan.get("notices") or ():
            entries.append({"kind": "text", "role": "hint", "text": str(notice)})
        if not plan.get("items"):
            entries.append({"kind": "text", "role": "hint", "text": "Nothing cleanable was found."})
        for item in plan.get("items") or ():
            path = item["path"]
            label = item.get("name") or Path(path).name
            detail = "  ·  ".join(str(value) for value in (
                renorm_manager.clean_category_label(item),
                human_size(item.get("size")), item.get("description")) if value)
            if item.get("blocked"):
                entries.append({"kind": "text", "role": "warning",
                                "text": "Keep " + label + ": " + str(item["blocked"])})
            else:
                entries.append({
                    "kind": "row", "id": "clean:" + path,
                    "payload": {"kind": "clean-item", "path": path},
                    "state": "on" if path in self._clean_selected else "off",
                    "label": label, "detail": detail,
                })
        entries.append({"kind": "action", "id": "action:clean-review",
                        "label": "Review selected cleanup",
                        "detail": f"{len(self._clean_selected)} selected",
                        "payload": {"kind": "action", "action": "clean-review"}})
        entries.append({"kind": "action", "id": "action:back", "label": "Back",
                        "payload": {"kind": "action", "action": "back"}})
        return entries

    def _upgrade_entries(self):
        report, error = self._overview()
        entries = [{"kind": "heading", "text": "Application Upgrade"}]
        if error is None:
            source = report["source"]
            entries.append({"kind": "text", "text": "Active  "
                            + str(source.get("version") or "Unknown") + "  ·  "
                            + str(source.get("summary") or "Unknown")})
        target = self._upgrade_input.strip()
        entries.extend([
            {"kind": "text", "role": "hint",
             "text": "Enter a verified application archive (.tar.gz with .sha256), a release "
                     "version, or leave empty for the latest stable GitHub Release."},
            {"kind": "action", "id": "action:edit-upgrade-target",
             "label": "Upgrade target  " + self._glyph("✎", "edit"),
             "detail": target or "latest stable release",
             "payload": {"kind": "action", "action": "edit-upgrade-target"}},
            {"kind": "action", "id": "action:upgrade-review",
             "label": "Review Upgrade",
             "detail": "Complete plan and Additional Installations",
             "payload": {"kind": "action", "action": "upgrade-review"}},
            {"kind": "action", "id": "action:back", "label": "Back",
             "payload": {"kind": "action", "action": "back"}},
        ])
        return entries

    # -- drawing ----------------------------------------------------------

    def _init_styles(self, screen):
        palette = PALETTES.get("dark", PALETTES["dark"])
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
        self.styles["button"] = self.styles["selected"]
        self.styles["button_warning"] = self.styles["selected_warning"]
        self.styles["button_disabled"] = self.styles["selected"] | curses.A_DIM
        self.styles["section"] = self.styles["title"]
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
            try:
                curses.init_pair(len(palette) + 3, palette["title"][0],
                                 palette["selected"][1])
                self.styles["selected_title"] = curses.color_pair(len(palette) + 3)
            except curses.error:
                self.styles["selected_title"] = self.styles["selected"]
            for offset, (name, foreground) in enumerate((
                    ("button_disabled", palette["hint"][0]),
                    ("selected_success", success), ("selected_error", error),
                    ("selected_hint", palette["hint"][0])), 4):
                try:
                    curses.init_pair(len(palette) + offset, foreground, palette["selected"][1])
                    self.styles[name] = curses.color_pair(len(palette) + offset)
                except curses.error:
                    self.styles[name] = self.styles["button" if name == "button_disabled"
                                                     else "selected"]
        for name in ("selected_success", "selected_error", "selected_hint", "selected_title"):
            self.styles.setdefault(name, self.styles["selected"])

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
                text = self._glyph("▸ ", "> ") + entry.get("label", "")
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
        if not selectable:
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
        self._put(0, 2, clip(renorm_manager.MANAGER_TITLE, max(1, width - 4)), "title")
        if self.mode == "main":
            x = 2
            for index, (page, label) in enumerate(PAGES, 1):
                active = page == self.page
                text = ("[" + str(index) + " " + label + "]") if active else (" " + str(index) + " " + label + " ")
                role = "selected" if active else "body"
                if x + display_width(text) >= width - 1:
                    break
                self._put(1, x, text, role)
                x += display_width(text) + 2
        else:
            title = {"detail": (self.detail or {}).get("name") or self.detail.get("kind")
                     if self.detail else "", "clean": "Clean Up", "upgrade": "Application Upgrade"}.get(
                self.mode, self.mode.title())
            self._put(1, 2, clip(self._glyph("› ", "> ") + str(title), max(1, width - 4)), "title")
        self._put(2, 2, clip(self.notice, max(1, width - 4)),
                  self.notice_role if self.notice_role in self.styles else "hint")
        self._line(3, 0, width)
        entries = self._entries()
        visual = self._visual_lines(entries, width)
        selectable = self._selectable_ids(entries)
        selected_id = None
        if selectable:
            index = self._current_index(selectable)
            selected_id = selectable[index]
        selected_visual = next((i for i, (text, role, key) in enumerate(visual)
                                if selected_id is not None and key == selected_id), None)
        body_start = 4
        room = max(1, height - 7)
        key = self._view_key()
        scroll = self.scroll.get(key, 0)
        if selected_visual is not None:
            if selected_visual < scroll:
                scroll = selected_visual
            elif selected_visual >= scroll + room:
                scroll = selected_visual - room + 1
        scroll = max(0, min(scroll, max(0, len(visual) - room)))
        self.scroll[key] = scroll
        for row, index in enumerate(range(scroll, min(len(visual), scroll + room)), body_start):
            text, role, entry_key = visual[index]
            active = selected_id is not None and entry_key == selected_id
            self._put(row, 2, clip(text, max(1, width - 4)),
                      self._selected_role(role) if active else role)
        self._line(height - 3, 0, width)
        if self.mode == "detail":
            hints = "↑↓ Move  Enter Activate  Esc Back  r Reload  q Quit"
        elif self.mode == "clean":
            hints = "↑↓ Move  Space Select  Enter Review  Esc Back"
        elif self.mode == "upgrade":
            hints = "↑↓ Move  Enter Activate  Esc Back"
        elif self.page == "packages":
            hints = "↑↓ Move  Enter Open  Space Provider  / Search  a Review  r Reload  q Quit"
        elif self.page == "features":
            hints = "↑↓ Move  Enter/Space Toggle  a Review  r Reload  q Quit"
        else:
            hints = "1-4 Pages  a Review  r Reload  ? Help  q Quit"
        if self._dirty():
            hints = "Staged changes  " + hints
        self._put(height - 2, 2, clip(hints, max(1, width - 4)), "hint")
        if height >= 20:
            self._put(height - 1, 2, clip("Standalone Manager: viewing and maintenance do not require a workspace",
                                          max(1, width - 4)), "hint")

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
                self._rows_cache.clear()
                return False
            if printable_input(key) and key not in ("\t",):
                self._package_search += key
                self._rows_cache.clear()
            return False
        if getattr(self, "_upgrade_editing", False) and self.mode == "upgrade":
            if key in ("\x1b", ESCAPE, "\n", "\r", curses.KEY_ENTER):
                self._upgrade_editing = False
                self._set_notice("Upgrade target set; select Review Upgrade to review the plan")
                return False
            if key in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
                self._upgrade_input = "".join(list(graphemes(self._upgrade_input))[:-1])
                return False
            if printable_input(key) and key not in ("\t",):
                self._upgrade_input += key
            return False
        if key != curses.KEY_RESIZE and self.notice:
            self.notice = ""
        if key == curses.KEY_RESIZE:
            self._rows_cache.clear()
            return False
        if self.mode == "review":
            return self._handle_review(key)
        if self.mode == "text":
            return self._handle_text(key)
        if key in ("q", "Q"):
            return self._quit_flow()
        if key in ("\x1b", ESCAPE):
            if self.mode in ("detail", "clean", "upgrade"):
                if self.mode == "upgrade":
                    self._cleanup_upgrade()
                self.mode = "main"
                self.detail = None
                return False
            return False
        if self.mode == "main":
            if isinstance(key, str) and key in ("1", "2", "3", "4"):
                self.page = PAGES[int(key) - 1][0]
                self.detail = None
                self._rows_cache.clear()
                self._set_notice("")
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
            if entry:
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
        height, width = self._screen.getmaxyx()
        if event & curses.BUTTON1_CLICKED and self.mode == "main" and y == 1:
            cursor = 2
            for index, (page, label) in enumerate(PAGES, 1):
                text = ("[" + str(index) + " " + label + "]") if page == self.page else (
                    " " + str(index) + " " + label + " ")
                width_text = display_width(text)
                if cursor <= x < cursor + width_text:
                    self.page = page
                    self.detail = None
                    self._set_notice("")
                    return
                cursor += width_text + 2
        if delta := wheel_delta(event):
            self._move(delta)

    def _get_mouse(self):
        return self._mouse_input.getmouse() if self._mouse_input else curses.getmouse()

    def _reload_action(self):
        self._cleanup_upgrade()
        self.review = None
        try:
            disk_snapshot = renorm_config.snapshot(self.app)
        except (OSError, RuntimeError, ValueError) as error:
            self.config_error = str(error)
            self._set_notice("Configuration reload failed: " + str(error), "warning")
            return
        unchanged = (renorm_manager.snapshot_digest(disk_snapshot)
                     == renorm_manager.snapshot_digest(self.base_snapshot))
        had_draft = self._dirty() or self.config_conflict
        if not self._reload_config(keep_stage=unchanged):
            self._set_notice("Configuration reload failed: " + self.config_error,
                             "warning")
            return
        if unchanged:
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
            self._toggle_language(payload["id"])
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
        if action == "back":
            if self.mode == "upgrade":
                self._cleanup_upgrade()
            self.detail = None
            self.mode = "main"
            self._set_notice("")
        elif action == "select-provider":
            self._stage_policy(payload["name"], payload["policy"])
        elif action == "select-python":
            self._python_picker()
        elif action in ("open-clean", "open-upgrade"):
            self.mode = "clean" if action == "open-clean" else "upgrade"
            self._set_notice("")
        elif action == "edit-upgrade-target":
            self._upgrade_editing = True
            self._set_notice("Editing upgrade target: Enter keep, Esc finish, leave empty for latest stable")
        elif action == "clean-toggle":
            path = payload.get("path")
            selected = set(self._clean_selected or ())
            if path in selected:
                selected.remove(path)
            else:
                selected.add(path)
            self._clean_selected = selected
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
                        "No packages are installed or activated.",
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
            "subtitle": "Review the complete plan and Additional Installations before applying.",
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
        try:
            prepared = renorm_manager.prepare_upgrade(
                self.app, self._upgrade_input.strip() or None)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            self._show_text("Upgrade plan unavailable",
                            [("warning", str(error))], parent="upgrade")
            return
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
            "parent_mode": "upgrade",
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
            ("body", "1–4       switch primary page: Overview, Features, Packages, Maintenance"),
            ("body", "↑↓ / j k  move selection; PgUp/PgDn scroll; Home/End jump"),
            ("body", "Enter     activate or open the selected row"),
            ("body", "Space     toggle feature/component or cycle staged Provider"),
            ("body", "Esc       return from details or cancel an operation"),
            ("body", "/         filter Packages by name, Provider or status"),
            ("body", "a         review and apply staged configuration changes"),
            ("body", "r         reload configuration and dependency state"),
            ("body", "?         show this help; q quits"),
            ("section", "Standalone Manager"),
            ("body", "Manager runs only from `renorm manage`. It does not require a workspace, "
                     "Neovim, Zellij, tmux, Git, Node or any optional dependency."),
        ], parent="main")
