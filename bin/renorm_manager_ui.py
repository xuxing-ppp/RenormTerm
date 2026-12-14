"""RenormTerm Manager curses interface.

Only presentation and input handling live here.  Configuration, dependency,
ownership and cleanup decisions are delegated to the same modules used by
the CLI.
"""

from concurrent.futures import Future
import curses
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess as sp
import sys
import time
from threading import Thread
import traceback

import renorm_config
import renorm_deployment
import renorm_deps
import renorm_maintenance
import renorm_managed
import renorm_manager
import renorm_validation
from renorm_display import clip, display_width, graphemes, wrap
from renorm_prompt import (ESCAPE, PALETTES, MouseInput, Prompt, clean, terminal_ui,
                           wheel_delta)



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


class QueryPending(Exception):
    pass


class QueryTimedOut(RuntimeError):
    pass


class ManagerUI:
    QUERY_TIMEOUT = 10.0
    VALIDATE_ALL = ("Validate all discovered installations, including inactive "
                    "and optional packages.")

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
        self._staged_status = {}
        self._python_status = None
        self.sizes = None
        self.plan_cache = {}
        self._capability_cache = {}
        self._dependencies = None
        self.last_output = None
        self.deployment = renorm_deployment.inspect(app)
        self.source = renorm_deployment.revision_info(app, self.deployment)
        self.revision = self.source["summary"]
        self.branch = self.source["branch"]
        self.session = self._session()
        self.ascii = os.environ.get("RENORM_ASCII") == "1"
        self.instance_lock = None
        self._screen = None
        self._mouse_input = None
        self._query = None
        self._query_started = 0.0
        self._abandoned_query = None
        self._query_wake = False
        self._query_timeout_key = None
        self._query_generation = 0
        self._query_after = 0.0
        self._async_reads = False
        self._render_read = False
        self._validation_ready = False
        self.validation = None
        self.validation_error = None
        self._prompt = None
        self._theme = "dark"
        self._rows_cache = {}
        self._row_positions = {}
        self._nav_positions = {}
        self._primary_hits = {}
        self._tab_hits = {}
        self._search_hit = None
        self._status_hit = None
        self._package_search = ""
        self._package_status = "all"
        self._package_editing = False
        self._inventory_cache = None
        self._inventory_key = None
        self._inventory_pending = False
        self._page_pending = False
        self.expanded_languages = set()
        self.nav_last = {}
        self._review_action_hit = None
        self._duplicate_results = {}
        self._duplicate_pending = False
        self._duplicate_request = 0
        self._duplicate_candidates = []
        self._duplicate_kind = None
        self._validate_all_requested = False
        self._duplicate_events = queue.SimpleQueue()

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
        previous = {}

        def stop(signum, _frame):
            raise SystemExit(128 + signum)

        for signum in (signal.SIGTERM, signal.SIGHUP):
            try:
                previous[signum] = signal.signal(signum, stop)
            except (OSError, ValueError):
                pass
        try:
            return terminal_ui(self._main)
        finally:
            for signum, handler in previous.items():
                try:
                    signal.signal(signum, handler)
                except (OSError, ValueError):
                    pass
            self._leave_instance()

    def _validate_context(self, recheck=False):
        validate = getattr(self.app, "startup_validation", None)
        if validate is None:
            return None
        return validate("workspace", recheck=recheck)

    def _renew_validation(self, recheck=False):
        self._validation_ready = False
        self.validation = None
        self.validation_error = None
        try:
            self.validation = self._validate_context(recheck=recheck)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            self.validation_error = str(error)
        else:
            self._validation_ready = self.validation is not None
        return self.validation

    def _recheck_validation(self):
        status = self._renew_validation(recheck=True)
        self.status = None
        self.status_error = None
        if not self._query or self._query[2].done():
            self._query = None
        self._query_timeout_key = None
        self._query_generation += 1
        self._inventory_cache = None
        self._inventory_key = None
        self._rows_cache.clear()
        if status is None:
            self._set_notice("Dependency validation failed; see Diagnostics", "warning")
        else:
            self._set_notice("Dependency validation refreshed", "ok")

    def _enter_instance(self):
        key = self.session or "standalone"
        path = renorm_manager.manager_store(self.app) / f"manager-instance-{key}.lock"
        try:
            self.instance_lock = renorm_manager.file_lock(path, blocking=False)
            self.instance_lock.__enter__()
        except RuntimeError:
            self.instance_lock = None
            record = (renorm_manager.read_record(self.app, self.session)
                      if self.session else None)
            if record and renorm_manager.process_live(record.get("pid")):
                raise RuntimeError(
                    "RenormTerm Manager is already open in this workspace "
                    f"(PID {record['pid']}). If it is unresponsive, terminate "
                    "that process and retry.") from None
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
        screen.keypad(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self._mouse_input = MouseInput(screen)
        self._prompt = Prompt(screen, self._theme, mouse=self._mouse_input)
        self._async_reads = True
        self._refresh(initial=True)
        try:
            self._mouse_input.enable(True)
            self._event_loop(screen)
        finally:
            self._mouse_input.enable(False)

    def _event_loop(self, screen):
        redraw = True
        while True:
            if self._drain_duplicate_events():
                redraw = True
            if self._schedule_duplicate_validation():
                redraw = True
            if self._query_wake:
                self._query_wake = False
                redraw = True
            if redraw:
                try:
                    self._paint(screen)
                except Exception as error:
                    # A rendering fault must not turn into a redraw storm.
                    self._report_exception(error)
                    self._draw_failure(error)
                    redraw = False
                    continue
            try:
                try:
                    if self._query_after:
                        timeout = max(1, int((self._query_after - time.monotonic()) * 1000))
                    else:
                        timeout = 50 if (self._query or self._abandoned_query
                                         or self._query_wake) else -1
                    key = self._mouse_input.read(timeout)
                except curses.error:
                    redraw = self._input_idle()
                    continue
                if key == -1:
                    redraw = self._input_idle()
                    continue
                redraw = True
                previous_view = self._view_key()
                if self._handle(key):
                    break
                if previous_view != self._view_key():
                    self._query_after = time.monotonic() + 0.015
            except KeyboardInterrupt:
                redraw = True
                if self._quit_flow():
                    break
            except (OSError, RuntimeError, ValueError, KeyError, sp.SubprocessError) as error:
                redraw = True
                self._set_notice(str(error) or error.__class__.__name__, "warning")
            except Exception as error:
                redraw = True
                self._report_exception(error)

    def _paint(self, screen):
        finished = self._query if self._query and self._query[2].done() else None
        self._draw()
        if finished is not None and self._query is finished:
            if self._is_duplicate_query(finished) and self._duplicate_pending:
                # Its completion is queued; wake the loop to consume it.
                self._query_wake = True
            self._query = None
        screen.refresh()

    def _report_exception(self, error):
        self.last_output = {"title": "Manager error", "code": 1,
                            "lines": traceback.format_exc().splitlines()}
        self._set_notice(f"{error.__class__.__name__}: {error}", "warning")

    def _draw_failure(self, error):
        """Render a static error frame so the loop can wait for input."""
        if self._screen is None:
            return
        try:
            height, width = self._screen.getmaxyx()
            self._screen.bkgdset(" ", self.styles["body"])
            self._screen.erase()
            self._put(0, 1, "RenormTerm Manager error", "error")
            lines = [f"{error.__class__.__name__}: {error}", "",
                     "Press o for details; Esc to continue."]
            for row, line in enumerate(lines[:max(0, height - 2)], start=2):
                self._put(row, 2, line, "body")
            self._screen.refresh()
        except curses.error:
            pass

    def _input_idle(self):
        """Handle a read timeout the same way for -1 and curses.error."""
        redraw = self._query_expired()
        if not redraw and self._query and self._query[2].done():
            redraw = True
            if self._query[0] != self._query_generation:
                self._query = None
        if self._query_after and time.monotonic() >= self._query_after:
            self._query_after = 0
            redraw = True
        if not self._query and not self._query_after:
            time.sleep(0.05)
        return redraw

    def _query_expired(self):
        if not self._query:
            return False
        generation, key, future = self._query
        if future.done():
            return False
        deadline = self._query_deadline(key)
        if deadline is None or time.monotonic() - self._query_started <= deadline:
            return False
        self._query = None
        self._query_started = 0.0
        self._abandoned_query = future
        future.add_done_callback(self._query_finished)
        self._query_timeout_key = key
        self._query_after = time.monotonic() + 2
        self._set_notice("Manager operation timed out; press r to retry", "warning")
        return True

    @staticmethod
    def _is_duplicate_query(query):
        return bool(query and isinstance(query[1], tuple)
                    and query[1][0] == "duplicates-validation")

    def _query_deadline(self, key):
        if isinstance(key, tuple) and key and key[0] == "duplicates-validation":
            # Individual probes have their own subprocess timeouts; progress is
            # reported while the full sequence runs, so do not cap it at 10s.
            return None
        return self.QUERY_TIMEOUT

    def _read_query(self, key, read, *, background=False):
        if not self._render_read and not background:
            return read()
        self._drain_duplicate_events()
        if (isinstance(key, tuple) and key and key[0] == "duplicates-validation"
                and not self._duplicate_pending):
            # The final event may have completed between scheduling and here.
            return None
        if self._is_duplicate_query(self._query) and self._query[2].done():
            query = self._query
            self._query = None
            if query[1] == key:
                return None
        if key == self._query_timeout_key:
            raise QueryTimedOut("Manager operation timed out; press r to retry")
        if self._abandoned_query is not None:
            if not self._abandoned_query.done():
                raise QueryPending
            self._abandoned_query = None
        if self._query:
            generation, active_key, future = self._query
            if not future.done():
                if self._query_expired():
                    raise QueryTimedOut("Manager operation timed out; press r to retry")
                raise QueryPending
            self._query = None
            if generation == self._query_generation and active_key == key:
                return future.result()
        if self._query_after > time.monotonic():
            raise QueryPending
        self._query_after = 0
        future = Future()

        def run():
            try:
                future.set_result(read())
            except Exception as error:
                future.set_exception(error)

        self._query = self._query_generation, key, future
        self._query_started = time.monotonic()
        Thread(target=run, name="manager-query", daemon=True).start()
        raise QueryPending

    def _schedule_duplicate_validation(self):
        """Start one validation worker for the current request, from any page."""
        if not self._duplicate_pending:
            return False
        key = ("duplicates-validation", self._duplicate_request)
        if self._query:
            # A different query owns the single Manager worker slot. The loop
            # retries after it finishes.
            if not self._is_duplicate_query(self._query):
                return False
            if self._query[1] != key or self._query[2].done():
                return False
        try:
            self._read_query(key, self._validate_duplicate_candidates,
                             background=True)
        except QueryPending:
            return bool(self._query and self._is_duplicate_query(self._query)
                        and self._query[1] == key)
        except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
            self._duplicate_pending = False
            self._set_notice("Candidate validation failed: " + str(error), "warning")
            self._drain_duplicate_events()
            return False
        return True

    def _cancel_duplicate_validation(self):
        self._duplicate_request += 1
        self._duplicate_pending = False
        if self._is_duplicate_query(self._query):
            # The current probe may still finish, but its events belong to an
            # older request and are ignored. Release the UI query slot now.
            self._query = None
            self._query_started = 0.0
            self._query_timeout_key = None
            self._query_after = 0.0
            self._query_wake = True
        self._invalidate_duplicates()

    def _invalidate_duplicates(self):
        self._rows_cache.clear()
        self.status = None
        self.status_error = None
        self._staged_status.clear()
        self._inventory_cache = None
        self._inventory_key = None
        self._inventory_pending = False

    def _drain_duplicate_events(self):
        changed = False
        while True:
            try:
                request, key, result = self._duplicate_events.get_nowait()
            except queue.Empty:
                break
            if request != self._duplicate_request:
                continue
            if key is None:
                self._finish_duplicate_validation(result)
                if self._is_duplicate_query(self._query):
                    # The final event arrives just before the worker future
                    # completes; release the query now so no stale future
                    # survives the page transition.
                    self._query = None
                changed = True
                continue
            self._duplicate_results[key] = result
            changed = True
        if changed:
            self._invalidate_duplicates()
        return changed

    def _query_finished(self, future):
        if self._abandoned_query is future:
            # Wake the loop without starting another worker automatically.
            self._query_wake = True
            self._abandoned_query = None

    def _get_key(self):
        return self._mouse_input.read() if self._mouse_input else self._screen.get_wch()

    def _get_mouse(self):
        return self._mouse_input.getmouse() if self._mouse_input else curses.getmouse()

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
                    "selected_title": curses.A_REVERSE | curses.A_BOLD,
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
        self.styles["configured"] = self.styles["button"]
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
                    ("configured", success), ("button_disabled", palette["hint"][0])), 4):
                try:
                    curses.init_pair(len(palette) + offset, foreground,
                                     palette["selected"][1])
                    self.styles[name] = curses.color_pair(len(palette) + offset)
                except curses.error:
                    self.styles[name] = self.styles["button"]
            for offset, (name, foreground) in enumerate((
                    ("selected_success", success), ("selected_error", error),
                    ("selected_hint", palette["hint"][0])), 6):
                try:
                    curses.init_pair(len(palette) + offset, foreground,
                                     palette["selected"][1])
                    self.styles[name] = curses.color_pair(len(palette) + offset)
                except curses.error:
                    self.styles[name] = self.styles["selected"]
        for name in ("selected_success", "selected_error", "selected_hint"):
            self.styles.setdefault(name, self.styles["selected"])

    # -- notifications and data -------------------------------------------

    def _set_notice(self, text, role="hint"):
        self.notice = text or ""
        self.notice_role = role

    def _refresh(self, initial=False):
        self._dependencies = None
        if self.session:
            self.session = self._session() or self.session
        self._query_generation += 1
        self._query_timeout_key = None
        self.status = None
        self.status_error = None
        self._staged_status.clear()
        self._python_status = None
        self.sizes = None
        self.plan_cache.clear()
        self._capability_cache.clear()
        self._rows_cache.clear()
        self._inventory_cache = None
        self._inventory_key = None
        self._inventory_pending = False
        if self._screen is not None:
            self._renew_validation()
        if not initial:
            self._set_notice("Reloaded configuration and dependency state")

    def _status(self, config=None):
        if config is None or config == self.base_config:
            if self.status is None and self.status_error is None:
                try:
                    self.status = self._read_query("status", lambda: renorm_maintenance.status(self.app))
                except QueryTimedOut:
                    raise
                except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                    self.status_error = str(error)
            return self.status
        key = renorm_manager.canonical(config)
        if key not in self._staged_status:
            try:
                snapshot = json.loads(key)
                self._staged_status[key] = (self._read_query(("status", key),
                    lambda: renorm_maintenance.status(self.app, snapshot)), None)
            except QueryTimedOut:
                raise
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._staged_status[key] = (None, str(error))
        return self._staged_status[key][0]

    def _deps(self):
        if self._dependencies is None:
            self._dependencies = renorm_deps.Dependencies(self.app)
        return self._dependencies

    def _policy_capabilities(self, name):
        if name not in self._capability_cache:
            self._capability_cache[name] = self._deps().policy_capabilities(name)
        return self._capability_cache[name]

    def _policy_options(self, name):
        capabilities = self._policy_capabilities(name)
        return [value for value in ("private", "shared") if capabilities.get(value)]

    def _policy_suggestions(self, config=None):
        config = config or self.stage
        deps = self._deps()
        result = {"overrides": {}, "items": []}
        if not hasattr(deps, "policy_capabilities"):
            return result
        names = getattr(deps, "names", set())
        mason = getattr(deps, "mason", {})
        overrides = (config.get("dependencies") or {}).get("overrides") or {}
        for name in sorted(self._required(config)):
            if name not in names and name not in mason:
                continue
            # Only explicit per-tool policies are preserved and repaired here.
            if name not in overrides:
                continue
            policy = overrides[name]
            if policy not in ("shared", "private"):
                continue
            if self._policy_capabilities(name)[policy]:
                continue
            result["items"].append((name, policy, None))
            result["overrides"][name] = None
        return result

    def _required(self, config):
        return self.catalog.runtime_tools(config, self.platform)

    def _disk_sizes(self):
        if self.sizes is not None:
            return self.sizes

        status = self._status() or {}
        self.sizes = self._read_query("sizes", lambda: self._measure_sizes(status))
        return self.sizes

    def _measure_sizes(self, status):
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
        plugins_size = size(lazy)
        mason_size = size(mason)
        core = max(0, size(runtime) - plugins_size - mason_size - optional)
        shared = 0
        seen = set()
        for item in status.get("shared", []):
            directory = item.get("directory")
            if not directory or directory in seen:
                continue
            seen.add(directory)
            shared += item["size"] if "size" in item else size(Path(directory))
        cache = size(self.app.CACHE)
        totals = {
            "core": core,
            "plugins": plugins_size,
            "mason": mason_size,
            "optional": optional,
            "shared": shared,
            "cache": cache,
        }
        totals["total"] = sum(totals.values())
        return totals

    # -- configuration staging --------------------------------------------

    def _dirty(self):
        return self.stage != self.base_config

    def _pending_changes(self):
        diff = self._config_diff()
        return (len(diff["features"]) + len(diff["components"])
                + len(diff["policies"]) + (1 if diff["python"] else 0))

    def _config_digest(self):
        return renorm_manager.snapshot_digest(self.base_snapshot)

    def _reload_config(self, keep_stage=False):
        config, source = renorm_config.load_or_migrate(
            self.app, self.catalog, self.platform)
        self._query_generation += 1
        self.base_config = config
        self.config_source = source
        self.base_snapshot = renorm_config.snapshot(self.app)
        if not keep_stage:
            self.stage = json.loads(json.dumps(config))
        self.config_conflict = False
        self._rows_cache.clear()
        self.plan_cache.clear()
        self._inventory_cache = None
        self._inventory_key = None

    def _after_edit(self):
        self._query_generation += 1
        self._rows_cache.clear()
        self.plan_cache.clear()
        self._staged_status.clear()
        self._inventory_pending = False
        self._page_pending = False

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
        current = self._deps().configured_policy(self.stage, name)
        if not options:
            self._set_notice("No supported policy is available for " + name, "warning")
            return
        if current not in options:
            target = options[0]
        else:
            target = options[(options.index(current) + 1) % len(options)]
        self._stage_policy(name, target)

    def _stage_policy(self, name, policy):
        default = self._deps().default_policy(name)
        overrides = self.stage["dependencies"]["overrides"]
        if policy == (overrides.get(name) or default):
            self._set_notice(f"{name}: {policy} (unchanged)", "hint")
            return
        base_overrides = self.base_config["dependencies"]["overrides"]
        base = base_overrides.get(name) or default
        if policy == "private" and not self._deps().policy_supported(name, "private"):
            self._set_notice(f"{name}: Private is not provided by RenormTerm", "warning")
            return
        if policy == "shared" and base != "shared":
            decision = self._deps().resolve(name, policy="shared", probe=True)
            if decision["status"] != "compatible":
                self._set_notice(
                    f"{name}: no compatible Shared installation is available; "
                    + decision["error"], "warning")
                return
        if policy == base and base_overrides.get(name) is not None:
            # Restore the original explicit override when reverting a change.
            overrides[name] = policy
        elif policy == default:
            overrides.pop(name, None)
        else:
            overrides[name] = policy
        self._after_edit()
        self._set_notice(f"{name}: {policy} (staged)")

    def _fix_policies(self):
        suggestions = self._policy_suggestions(self.stage)
        if not suggestions["items"]:
            self._set_notice("All configured policies have a supported backend", "hint")
            return
        overrides = self.stage.setdefault("dependencies", {}).setdefault("overrides", {})
        for name in suggestions["overrides"]:
            overrides.pop(name, None)
        self._after_edit()
        self._capability_cache.clear()
        self._set_notice(f"{len(suggestions['items'])} incompatible policy override(s) "
                         "removed to use the default (staged)", "warning")

    def _config_diff(self):
        result = {"features": [], "components": [], "policies": [],
                  "python": None}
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
        base_overrides = self.base_config["dependencies"].get("overrides", {})
        staged_overrides = self.stage["dependencies"].get("overrides", {})
        default_policy = self._deps().default_policy
        for name in sorted(base_overrides.keys() | staged_overrides.keys()):
            before = base_overrides.get(name) or default_policy(name)
            after = staged_overrides.get(name) or default_policy(name)
            if before != after:
                result["policies"].append((name, before, after))
        if self.base_config.get("python") != self.stage.get("python"):
            before = self.base_config.get("python") or {"mode": "auto", "path": None}
            after = self.stage.get("python") or {"mode": "auto", "path": None}
            result["python"] = (before, after)
        return result

    def _nav_staged(self, section):
        page, sub = section
        diff = self._config_diff()
        if page == "features":
            if sub == "language":
                return bool(diff["components"])
            names = {feature["name"] for feature in self.catalog.features.values()
                     if feature.get("group") == sub
                     and feature["name"] in {name for name, _enabled in diff["features"]}}
            return bool(names)
        if page == "packages":
            policy_names = {name for name, _before, _after in diff["policies"]}
            if sub == "all":
                return bool(diff["policies"] or diff["python"])
            if sub == "core":
                return bool(diff["python"] or (policy_names & set(self.catalog.core)))
            if sub == "optional":
                return any(self._package_category(name) == "optional"
                           for name in policy_names)
            if sub == "language-tools":
                return any(self._package_category(name) == "language-tools"
                           for name in policy_names)
        return False

    def _package_category(self, name):
        if name in self.catalog.core:
            return "core"
        if name in self.catalog.mason:
            return "language-tools"
        for language in self.catalog.languages.values():
            for tools in language.get("components", {}).values():
                if name in tools:
                    return "language-tools"
        return "optional"

    def _page_staged(self, page):
        return any(self._nav_staged((page, sub))
                   for sub, _label in self._secondary_tabs(page))

    # -- layout ------------------------------------------------------------

    def _secondary_tabs(self, page):
        if page == "features":
            return [("language", "Language Support"), ("preview", "Preview & Docs"),
                    ("integrations", "Integrations")]
        if page == "packages":
            return [("all", "All"), ("core", "Core"), ("optional", "Optional"),
                    ("language-tools", "Language Tools")]
        if page == "maintenance":
            return [("update", "Runtime Changes"), ("diagnostics", "Diagnostics"),
                    ("duplicates", "Find Duplicates"),
                    ("clean", "Clean Up"), ("uninstall", "Uninstall")]
        return []

    def _nav(self):
        return [
            {"label": "Overview", "page": "overview", "section": ("overview", None)},
            {"label": "Features", "page": "features", "section": ("features", self._nav_sub("features"))},
            {"label": "Packages", "page": "packages", "section": ("packages", self._nav_sub("packages"))},
            {"label": "Maintenance", "page": "maintenance",
             "section": ("maintenance", self._nav_sub("maintenance"))},
        ]

    def _nav_section_index(self, section):
        page = page_of(section)
        for index, item in enumerate(self._nav()):
            if item["page"] == page:
                return index
        return 0

    def _nav_width(self):
        return max(18, min(26, 6 + max(
            (display_width(item["label"]) for item in self._nav()), default=0)))

    def _default_sub(self, page):
        return {"features": "language", "packages": "all",
                "maintenance": "update"}.get(page)

    def _nav_sub(self, page):
        children = {identifier for identifier, _label in self._secondary_tabs(page)}
        sub = self.nav_last.get(page) or self._default_sub(page)
        return sub if sub in children else (self._default_sub(page) or None)

    def _remember_section(self, section):
        page, sub = section
        if sub is not None and self._secondary_tabs(page):
            self.nav_last[page] = sub

    def _narrow_layout(self):
        if self._screen is None:
            return False
        try:
            return not self._wide(self._screen.getmaxyx()[1])
        except curses.error:
            return False

    def _open_page(self, page, narrow=False):
        sub = None if page == "overview" else self._nav_sub(page)
        self.section = (page, sub)
        self._remember_section(self.section)
        self.nav_index = self._nav_section_index(self.section)
        self.detail = None
        self.focus = "content"

    def _top_page(self):
        return page_of(self.section)

    def _wide(self, width):
        return width >= 100

    def _tab_label(self, page, sub):
        return dict(self._secondary_tabs(page)).get(sub)

    def _section_title(self):
        page, sub = self.section
        if self.detail is not None:
            return self._detail_title()
        if page == "overview":
            return "Overview"
        return self._tab_label(page, sub) or page.title()

    def _section_description(self):
        page, sub = self.section
        if self.detail is not None:
            return self._detail_description()
        if page == "overview":
            return "Manage your RenormTerm installation."
        if page == "features":
            return {"language": "Choose language servers, formatters and linters.",
                    "preview": "Choose document and media previews.",
                    "integrations": "Choose Git and GitHub integration."}.get(sub, "")
        if page == "packages":
            return {"all": "All supported and retained packages.",
                    "core": "Required for the RenormTerm runtime.",
                    "optional": "Optional tools and language runtime dependencies.",
                    "language-tools": "Language servers, formatters and linters."}.get(sub, "")
        if page == "maintenance":
            return {
                "update": "Review version, archive, redeploy and synchronization changes.",
                "diagnostics": "Check the health of your installation.",
                "duplicates": "Review tools with multiple installations.",
                "clean": "Reclaim unused storage.",
                "uninstall": "Full uninstall runs from an external terminal.",
            }.get(sub, "")
        return ""

    def _breadcrumb(self):
        page, sub = self.section
        names = {"overview": "Overview", "features": "Features",
                 "packages": "Packages", "maintenance": "Maintenance"}
        title = names.get(page, page.title())
        if self.detail is not None:
            if page == "packages" and self._tab_label(page, sub):
                return (title + " " + self._glyph("›", ">") + " "
                        + self._tab_label(page, sub) + " "
                        + self._glyph("›", ">") + " " + self._detail_title())
            return title + " " + self._glyph("›", ">") + " " + self._detail_title()
        if sub and self._tab_label(page, sub):
            return title + " " + self._glyph("›", ">") + " " + self._tab_label(page, sub)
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
        if kind == "package":
            ident = payload.get("id")
            return ("package", payload.get("name")) if ident is None else (
                "package", payload.get("name"), ident)
        if kind == "python":
            return ("python",)
        if kind == "clean":
            return (kind, (payload.get("item") or {}).get("path")
                    or payload.get("name"))
        if kind == "update":
            return (kind, payload.get("name"))
        if kind == "action":
            return ("action", payload.get("action"), payload.get("sub"),
                    payload.get("name"), payload.get("id"), payload.get("role"),
                    (payload.get("installation") or {}).get("installation"))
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
            for key in ("action", "sub", "name", "id", "role", "installation"):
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
                "linter": "Linter", "debugger": "Debugger",
                "compiler": "Compiler"}.get(role, role.title())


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
        if status:
            missing = set(status.get("missing", []))
            core_missing = sorted(missing & set(self.catalog.core))
            if core_missing:
                items.append(("warning", "Missing core tools: " + ", ".join(core_missing)))
            if status.get("duplicates"):
                duplicates = [
                    item["name"] for item in status["duplicates"]
                    if sum(1 for candidate in item.get("candidates") or ()
                           if candidate.get("ready") and not candidate.get("unverified")) >= 2
                ]
                if duplicates:
                    items.append(("warning", "Duplicate installations: "
                                  + ", ".join(duplicates)))
            validation = status.get("validation")
            if validation:
                if validation.get("status") == "error":
                    items.append(("error", "Dependency validation failed: " + ", ".join(
                        validation.get("core_errors") or [])))
                if validation.get("unavailable"):
                    items.append(("warning", "Unavailable features/components: " + ", ".join(
                        validation["unavailable"])))
            elif (self.base_config.get("version") or 0) >= 2:
                items.append(("warning", "Dependency validation has not run; reopen a workspace"))
            if status.get("unused_private"):
                items.append(("note", "Unused private tools: " + ", ".join(
                    item["name"] for item in status["unused_private"])))
            if status.get("mason", {}).get("manual"):
                manual = [item["name"] for item in status["mason"]["manual"]]
                items.append(("note", f"{len(manual)} retained manual/unknown Mason package(s): "
                                      + ", ".join(manual[:3])
                                      + (" …" if len(manual) > 3 else "")))
            updates = sorted(status.get("update", {}).get("refresh_private", []))
            if updates:
                items.append(("note", f"{len(updates)} runtime component(s) require review: "
                                      + ", ".join(updates)))
            python = status.get("python", {})
            if python.get("configured_error"):
                items.append(("warning", "Python selection fallback: " + python["configured_error"]))
            if python.get("environment"):
                items.append(("note", "RENORM_PYTHON override is active"))
            for item in status.get("shared", []):
                if item.get("legacy"):
                    items.append(("note", f"Legacy shared release: {item['name']}"))
        elif self.status_error:
            items.append(("error", "Dependency status unavailable: " + self.status_error))
        if self.validation_error:
            items.append(("error", "Dependency validation failed: " + self.validation_error))
        evidence = renorm_maintenance.package_transaction_evidence(self.app)
        if evidence:
            state = evidence.get("state") or "unreadable"
            items.append(("error", f"Unfinished package transaction ({state}); "
                                  "maintenance is blocked until it is resolved"))
        return items

    def _attention_blocks(self):
        items = self._attention_items() or [("ok", "No attention items")]
        return [self._block("section", text="Attention")] + [
            self._block("status", text=text, status=role) for role, text in items]

    def _overview_blocks(self):
        if self._render_read and self.status is None and self.status_error is None:
            def read():
                status = renorm_maintenance.status(self.app)
                return status, self._measure_sizes(status)
            try:
                self.status, self.sizes = self._read_query("overview", read)
            except QueryTimedOut:
                raise
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self.status_error = str(error)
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
        elif any(role in ("warning", "error") for role, _text in self._attention_items()):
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
                ("Version", self.source["version"]),
                ("Revision", self.revision),
                ("Platform", platform),
                ("Profile", preset.title()),
                ("Dependency validation",
                 "Validated" if ((status or {}).get("validation") or {}).get("status") == "ok"
                 else "Unverified"),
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
        if self.deployment["owner"] == "renormterm":
            previous = renorm_managed.previous_label(self.app, self.app.manifest())
            if previous:
                blocks.append(self._block("note", text="Previous application " + previous))
        blocks.append(self._block("action", label="View installation details",
                                  detail="Full paths, revision and configuration source.",
                                  action="overview-details"))
        return blocks

    def _feature_state(self, identifier):
        return bool(self.stage["features"].get(identifier))

    def _validation_results(self, config=None):
        config = self.base_config if config is None else config
        if config == self.base_config:
            if self.validation is not None:
                return self.validation.get("tools") or {}
            status = self._status() or {}
        else:
            base_overrides = (self.base_config.get("dependencies") or {}).get("overrides") or {}
            overrides = (config.get("dependencies") or {}).get("overrides") or {}
            base_tools = self.catalog.runtime_tools(self.base_config, self.platform)
            tools = self.catalog.runtime_tools(config, self.platform)
            # Staged evidence is only needed when the proposal needs tools that
            # were outside the previously validated scope.
            if overrides == base_overrides and tools <= base_tools:
                if self.validation is not None:
                    return self.validation.get("tools") or {}
                status = self._status() or {}
            else:
                status = self._status(config) or {}
        return ((status.get("validation") or {}).get("tools") or {})

    def _validation_evidence(self, config=None):
        """Return reusable tool evidence and the tools still being checked."""
        config = self.base_config if config is None else config
        base = self._validation_results(self.base_config)
        if config == self.base_config:
            return base, set()
        base_overrides = (self.base_config.get("dependencies") or {}).get("overrides") or {}
        overrides = (config.get("dependencies") or {}).get("overrides") or {}
        base_tools = self.catalog.runtime_tools(self.base_config, self.platform)
        tools = self.catalog.runtime_tools(config, self.platform)
        if overrides == base_overrides and tools <= base_tools:
            return base, set()
        changed = {name for name in set(base_overrides) | set(overrides)
                   if (base_overrides.get(name) or self._deps().default_policy(name))
                   != (overrides.get(name) or self._deps().default_policy(name))}
        affected = changed | (tools - base_tools)
        try:
            return self._validation_results(config), set()
        except QueryPending:
            self._page_pending = True
            return base, affected

    def _availability(self, config=None, evidence=None):
        config = self.stage if config is None else config
        results, _pending = (self._validation_evidence(config)
                             if evidence is None else evidence)
        if not results:
            return None
        return renorm_validation.feature_status(
            self.catalog, config, results, self.platform)

    def _availability_status(self, available, enabled, tools, required=(),
                             config=None, pending=()):
        config = self.stage if config is None else config
        if not enabled:
            return "Off", "", "hint"
        if set(tools) & set(pending):
            return "Checking", "", "hint"
        if available is None:
            reason = ("Required: " + ", ".join(required) + " is Off") if required else ""
            return "Not checked", reason, "hint"
        if available is True:
            return "Available", "", "success"
        results = self._validation_results(config)
        missing, incompatible, unchecked, activation, alternatives = [], [], [], [], []
        for tool in tools:
            result = results.get(tool)
            if result is None:
                if tool not in unchecked:
                    unchecked.append(tool)
                continue
            if result.get("ok"):
                continue
            alternative = result.get("alternative") or {}
            if (alternative.get("ok") and not alternative.get("unverified")
                    and alternative.get("source") != result.get("provider")):
                label = str(alternative["source"]).title()
                guidance = f"{tool}: {label} is compatible — switch in Packages"
                if guidance not in alternatives:
                    alternatives.append(guidance)
            status = result.get("status")
            if status == "activation":
                bucket = activation
            elif result.get("unverified") or status in ("not-checked", "not_checked",
                                                        "unverified"):
                bucket = unchecked
            elif status in ("missing", "not-installed", "uninstalled"):
                bucket = missing
            else:
                bucket = incompatible
            if tool not in bucket:
                bucket.append(tool)
        if incompatible:
            label = "Unavailable (incompatible)"
        elif missing:
            label = "Unavailable (not installed)"
        elif activation:
            label = "Unavailable (activation pending)"
        elif unchecked:
            label = "Not checked"
        else:
            label = "Unavailable"
        reasons = []
        if required:
            reasons.append("Required: " + ", ".join(required) + " is Off")
        if missing:
            reasons.append("Missing: " + ", ".join(missing))
        if incompatible:
            reasons.append("Incompatible: " + ", ".join(incompatible))
        if activation:
            reasons.append("Activation pending: " + ", ".join(activation))
        if unchecked:
            reasons.append("Not checked: " + ", ".join(unchecked))
        reasons.extend(alternatives)
        return label, "; ".join(reasons), "hint"

    def _feature_blocks(self):
        sub = self.section[1]
        results, pending = self._validation_evidence(self.stage)
        availability = self._availability(self.stage, (results, pending))
        staged_features = {name for name, _enabled in self._config_diff()["features"]}
        staged_components = {name for name, _enabled in self._config_diff()["components"]}
        blocks = []
        if sub == "language":
            for identifier, language in self.catalog.languages.items():
                roles = language.get("components", {})
                enabled = [bool(self.stage["languages"].get(identifier, {}).get(role))
                           for role in roles]
                state = ("on" if roles and all(enabled) else
                         "off" if not any(enabled) else "mixed")
                expanded = identifier in self.expanded_languages
                count = sum(1 for value in enabled if value)
                available_count = 0
                unchecked = 0
                checking = False
                if availability is not None:
                    for role, value in zip(roles, enabled):
                        if not value:
                            continue
                        tools = language.get("components", {}).get(role, [])
                        if set(tools) & pending:
                            unchecked += 1
                            checking = True
                        elif any(tool not in results for tool in tools):
                            unchecked += 1
                        elif availability[1].get(identifier, {}).get(role):
                            available_count += 1
                    if unchecked == count:
                        right = (f"{count}/{len(roles)} on · "
                                 + ("checking" if checking else "not checked"))
                    else:
                        right = (f"{count}/{len(roles)} on · {available_count}/{count} available"
                                 + (f" · {unchecked} " + ("checking" if checking else "not checked")
                                    if unchecked else ""))
                    right_role = "success" if count and available_count == count else "hint"
                else:
                    right = f"{count}/{len(roles)} on · not checked"
                    right_role = "hint"
                blocks.append(self._block(
                    "check", state=state, label=language["name"],
                    prefix=self._glyph("▾", "v") if expanded else self._glyph("▸", ">"),
                    right=right, right_role=right_role,
                    payload={"kind": "language", "id": identifier},
                    staged=any(name.startswith(language["name"] + " ")
                               for name in staged_components)))
                if expanded:
                    for role in roles:
                        tools = language["components"][role]
                        value = bool(self.stage["languages"].get(identifier, {}).get(role))
                        detail = ", ".join(tools)
                        if role == "formatter":
                            backend = self.catalog.component_backend(identifier, role)
                            detail += " (LSP)" if backend == "lsp" else " (CLI)"
                        available = (None if availability is None else
                                     bool((availability[1].get(identifier) or {}).get(role)))
                        required = [
                            language["name"] + " " + self._role_name(required_role)
                            for required_role in self.catalog.component_requires(identifier, role)
                            if not bool(self.stage["languages"].get(identifier, {}).get(required_role, True))
                        ]
                        right, reason, right_role = self._availability_status(
                            available, value, tools, required, pending=pending)
                        if value and reason:
                            detail += " — " + reason
                        blocks.append(self._block(
                            "check", state="on" if value else "off",
                            label=self._role_name(role), detail=detail, right=right,
                            right_role=right_role, indent=2,
                            payload={"kind": "component", "id": identifier, "role": role},
                            staged=f"{language['name']} {role.upper()}" in staged_components))
        else:
            for identifier, feature in self.catalog.features.items():
                if (feature.get("group") != sub
                        or not self.catalog.feature_applies(feature, self.platform)):
                    continue
                enabled = self._feature_state(identifier)
                detail = ", ".join(feature.get("tools", []))
                available = (None if availability is None
                             else bool(availability[0].get(identifier)))
                required = [
                    self.catalog.features[required_id]["name"]
                    for required_id in feature.get("requires", [])
                    if not self._feature_state(required_id)
                ]
                right, reason, right_role = self._availability_status(
                    available, enabled, feature.get("tools", []), required,
                    pending=pending)
                if enabled and reason:
                    detail += " — " + reason
                blocks.append(self._block(
                    "check", state="on" if enabled else "off",
                    label=feature["name"], detail=detail, right=right,
                    right_role=right_role,
                    payload={"kind": "feature", "id": identifier},
                    staged=feature["name"] in staged_features))
        return blocks

    def _inventory(self):
        key = (renorm_manager.canonical(self.stage),
               renorm_manager.canonical(self.base_config))
        self._inventory_pending = False
        if self._inventory_key != key:
            try:
                stage, base = map(json.loads, key)
                self._inventory_cache = self._read_query(("inventory", key),
                    lambda: renorm_maintenance.inventory(self.app, stage, base, observe=True))
                self._inventory_error = None
            except QueryPending:
                if self._inventory_cache is None:
                    raise
                # Keep the last complete inventory visible while the proposed
                # configuration is checked.
                self._inventory_pending = True
                self._page_pending = True
                return self._inventory_cache
            except QueryTimedOut:
                raise
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._inventory_cache = None
                self._inventory_error = str(error)
            self._inventory_key = key
        return self._inventory_cache

    def _python_package_record(self):
        if self.status is not None:
            report = self.status.get("python") or {}
        else:
            if self._python_status is None:
                config = self.base_config
                self._python_status = self._read_query("python",
                    lambda: renorm_maintenance.python_status(self.app, config))
            report = self._python_status
        effective = report.get("effective") or {}
        configured_selection = self.base_config.get("python") or {}
        staged_selection = self.stage.get("python") or {}
        configured = configured_selection.get("mode", "auto")
        pending = staged_selection.get("mode", "auto")
        installed = bool(effective and effective.get("compatible"))
        policy = "Explicit" if pending == "explicit" else "Auto"
        status_name = "installed" if installed else "missing"
        return {
            "name": "python-runtime", "label": "Python Runtime", "kind": "python",
            "category": "core", "supported": True,
            "applied_required": True, "staged_required": True,
            "installed": installed, "compatible": installed, "evidence": installed,
            "source": effective.get("source"), "backend": effective.get("backend"),
            "ownership": effective.get("ownership"), "path": effective.get("path"),
            "version": effective.get("version"), "size": None,
            "policy": {"configured": policy, "effective": policy, "explicit": False,
                       "exception": None, "options": ["private", "shared"], "capabilities": {}},
            "candidates": report.get("candidates", []),
            "runtime_dependencies": [], "dependents": [],
            "used_by": ["RenormTerm launcher"],
            "missing": not installed, "unused": False, "damaged": False,
            "policy_incompatible": False, "needs_update": False, "duplicate": False,
            "needs_attention": not installed,
            "status": status_name, "status_label": "Installed" if installed else "Unavailable",
            "retained_manual": False,
            "search_text": " ".join(["python", "runtime", "python runtime",
                                     str(effective.get("source") or ""),
                                     str(effective.get("version") or ""),
                                     configured, pending]).lower(),
            "staged_python": staged_selection != configured_selection,
        }

    def _package_records(self):
        data = self._inventory()
        if data is None:
            return []
        return list(data["packages"]) + [self._python_package_record()]

    @staticmethod
    def _package_status_options():
        return [("all", "All"), ("installed", "Installed"),
                ("not-installed", "Not Installed"), ("unused", "Unused"),
                ("attention", "Needs Attention")]

    def _package_status_label(self):
        return dict(self._package_status_options()).get(self._package_status, "All")

    def _cycle_package_status(self, delta=1):
        options = [value for value, _label in self._package_status_options()]
        try:
            index = options.index(self._package_status)
        except ValueError:
            index = 0
        self._package_status = options[(index + delta) % len(options)]
        self._rows_cache.clear()
        self._set_notice("Package status filter: " + self._package_status_label())

    def _filtered_packages(self):
        records = self._package_records()
        category = self.section[1]
        if category in ("core", "optional", "language-tools"):
            records = [record for record in records if record["category"] == category]
        query = self._package_search.strip().lower().split()
        if query:
            records = [record for record in records
                       if all(token in record.get("search_text", "").lower() for token in query)]
        status = self._package_status
        if status == "installed":
            records = [record for record in records if record["installed"]]
        elif status == "not-installed":
            records = [record for record in records if record["status"] == "uninstalled"]
        elif status == "unused":
            records = [record for record in records if record["unused"]]
        elif status == "attention":
            records = [record for record in records if record["needs_attention"]]
        return records

    def _package_policy_label(self, record):
        if record.get("kind") == "python":
            return record["policy"]["effective"]
        return str(record.get("provider") or record["policy"].get("configured", "")).title()

    def _package_columns(self):
        return [("Package", 22, 5), ("Provider", 12, 5), ("Status", 18, 4),
                ("Version", 12, 3)]

    def _package_row(self, record):
        name = record["name"]
        staged = False
        staged_field = 1
        if record.get("kind") == "python":
            staged = bool(record.get("staged_python"))
        else:
            default = self._deps().default_policy(name)
            staged = ((self.base_config["dependencies"]["overrides"].get(name) or default)
                      != (self.stage["dependencies"]["overrides"].get(name) or default))
            if record["applied_required"] != record["staged_required"]:
                staged = True
                staged_field = 0
        status = record["status"]
        role = ("warning" if status in ("uninstalled", "incompatible", "unsupported",
                                        "not-checked", "activation")
                else "hint" if status == "uninstalled"
                else "body")
        version = (self._short_version(record.get("version"))
                   if record.get("installed") else "—")
        cells = [record["label"], self._package_policy_label(record),
                 record["status_label"], version]
        payload = ({"kind": "python"} if record.get("kind") == "python"
                   else {"kind": "package", "name": name})
        return self._block("table_row", columns=self._package_columns(), aligned=True,
                           cells=cells, role=role, payload=payload,
                           staged=staged, staged_field=staged_field)

    def _package_blocks(self):
        data = self._inventory()
        if data is None:
            return [self._status_block(
                "Package inventory unavailable: "
                + (getattr(self, "_inventory_error", None) or "unknown"), "error")]
        records = self._filtered_packages()
        blocks = []
        if self._inventory_pending:
            blocks.append(self._status_block("Checking package state…", "note"))
        blocks.append(self._block("table_header", columns=self._package_columns(), sticky=True))
        incompatible = sum(bool(record.get("policy_incompatible") and
                                record.get("staged_required")) for record in data["packages"])
        if incompatible:
            blocks.append(self._block(
                "action", label="Fix incompatible policies",
                detail="Reset unsupported overrides to the supported default.",
                action="fix-policies", right=f"{incompatible} item(s)"))
        for record in records:
            blocks.append(self._package_row(record))
        if not records:
            if self._package_search:
                blocks.append(self._block(
                    "note", text=f"No packages match “{self._package_search}” with "
                                 f"status {self._package_status_label()}."))
            else:
                blocks.append(self._block(
                    "note", text="No packages match the current category and status filter."))
        return blocks

    def _maintenance_blocks(self):
        sub = self.section[1] or "update"
        return getattr(self, "_maintenance_" + sub + "_blocks")()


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
        return renorm_maintenance.update_reason(
            self.app, name, shared, deps=self._deps(),
            installed=self._installed_version(name, shared))

    def _maintenance_update_blocks(self):
        plan, error = self._maintenance_plan("update", lambda: renorm_maintenance.plan_update(self.app))
        if error:
            return [self._status_block("Update plan unavailable: " + error, "error")]
        names = list(plan["refresh_private"])
        selected = getattr(self, "_update_selected", None)
        if selected is None or not set(selected).issubset(set(names)):
            selected = set(names)
        self._update_selected = {name for name in selected if name in names}
        blocks = []
        if self.deployment["owner"] == "renormterm":
            blocks.extend([
                self._block("action", label="Application Upgrade", action="application-lifecycle",
                            sub="upgrade", detail="Review and apply from an external terminal."),
                self._block("action", label="Application Rollback", action="application-lifecycle",
                            sub="rollback",
                            detail="Restore the previous compatible application from an external terminal."),
            ])
        if plan["blocked"]:
            for message in plan["blocked"]:
                blocks.append(self._status_block(message, "warning"))
            blocks.append(self._block("blank"))
        columns = [("Component", 20, 5), ("Change", 16, 4), ("Installed", 12, 4),
                   ("Target", 12, 4)]
        blocks.append(self._block("action", label="Review selected changes",
                                  action="maintenance-action", sub="update", button=True,
                                  right=f"{len(self._update_selected)} selected"))
        blocks.append(self._block("table_header", columns=columns))
        versions = plan.get("versions", {}).get("private", {})
        reasons = plan.get("reasons", {}).get("private", {})
        for name in plan["refresh_private"]:
            blocks.append(self._block(
                "table_row", columns=columns,
                cells=[self._checkbox("on" if name in self._update_selected else "off") + " " + name,
                       renorm_maintenance.update_change_label(reasons.get(name)),
                       versions.get(name, "Unknown"), self._release_version(name)],
                payload={"kind": "update", "name": name}))
        if not names:
            blocks.append(self._block("note", text="No installed components need a refresh."))
        for name in plan["missing_core"]:
            blocks.append(self._status_block("Missing core tool: " + name
                                             + " (run install to repair)", "error"))
        if plan.get("plugins_sync"):
            blocks.append(self._block(
                "status", text="Plugin and Mason synchronization required.", status="warning"))
        for issue in plan.get("provider_issues", []):
            blocks.append(self._status_block(
                issue["name"] + ": " + issue["reason"] + " (policy " + issue["policy"] + ")",
                "warning"))
        return blocks

    def _maintenance_diagnostics_blocks(self):
        if not hasattr(self, "_diagnostics"):
            return [self._status_block("Diagnostics have not been run.", "warning"),
                    self._block("blank"),
                    self._block("action", label="Run Diagnostics",
                                action="diagnostics-run", button=True),
                    self._block("action", label="Recheck Dependencies",
                                action="diagnostics-recheck", button=True),
                    *self._validate_all_blocks()]
        code, output, summary = self._diagnostics
        status = self._status() or {}
        python = status.get("python", {})
        effective = python.get("effective") or {}
        configuration = status.get("configuration", {})
        derived = configuration.get("source") in ("migrated", "default")
        checks = [
            ("Core dependencies", "error" if summary["core"] else "ok",
             ", ".join(summary["core"]) or "All present"),
            ("Optional dependencies", "warning" if summary["optional"] else "ok",
             ", ".join(summary["optional"]) or "All present"),
            ("Python Runtime", "ok" if effective and effective.get("compatible") else "error",
             (effective.get("version") or "Unavailable") if effective else "Unavailable"),
            ("Configuration", "hint" if derived else "ok",
             "Derived / Not saved" if derived else "Saved"),
        ]
        if code != 0:
            checks.append(("Doctor exit", "warning", f"exit {code}"))
        blocks = []
        critical = any(item[1] == "error" for item in checks)
        warned = any(item[1] == "warning" for item in checks)
        if critical:
            overall = ("error", "Critical errors detected")
        elif output.startswith("Doctor failed:"):
            overall = ("error", f"Diagnostics failed (exit {code})")
        elif code != 0:
            overall = ("warning", f"Diagnostics reported problems (exit {code})")
        elif warned:
            overall = ("warning", "Diagnostics passed with warnings")
        else:
            overall = ("ok", "Diagnostics passed")
        blocks.append(self._status_block(overall[1], overall[0]))
        blocks.append(self._block("blank"))
        columns = [("Check", 24, 5), ("Status", 14, 4), ("Detail", 44, 2)]
        blocks.append(self._block("table_header", columns=columns))
        for label, role, detail in checks:
            symbol = {"ok": self._glyph("✓", "+"), "warning": "!",
                      "error": self._glyph("×", "x"), "hint": "i"}.get(role, ".")
            blocks.append(self._block("table_row", columns=columns,
                                      cells=[label, symbol + " " + {
                                          "ok": "Passed", "warning": "Attention",
                                          "error": "Failed", "hint": "Info"}.get(role, "Unknown"),
                                             detail],
                                      role="success" if role == "ok" else role if role in
                                      ("warning", "error", "hint") else "body"))
        blocks.append(self._block("blank"))
        blocks.extend(self._attention_blocks())
        if self.validation_error:
            items.append(("error", "Dependency validation failed: " + self.validation_error))
        evidence = renorm_maintenance.package_transaction_evidence(self.app)
        if evidence:
            blocks.append(self._block("blank"))
            blocks.append(self._status_block(
                "Unfinished package transaction: "
                + (evidence.get("state") or "unreadable"), "error"))
            for label, key in (("Journal", "journal"), ("Install token", "token"),
                               ("Backups", "root")):
                if evidence.get(key):
                    blocks.append(self._block("text", text=f"{label}: {evidence[key]}"))
            if evidence.get("error"):
                blocks.append(self._block("text", text="Error: " + evidence["error"]))
            blocks.append(self._block(
                "note", text="Inspect the preserved evidence before retrying. "
                             "Manager does not offer an unverified automatic recovery."))
        blocks.append(self._block("blank"))
        blocks.append(self._block(
            "note", text="Use Packages to inspect providers, choose Private or Shared, "
                         "and review supported repair actions."))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="View Full Output",
                                  action="diagnostics-output", button=True))
        blocks.append(self._block("action", label="Run Again",
                                  action="diagnostics-run", button=True))
        blocks.append(self._block("action", label="Recheck Dependencies",
                                  action="diagnostics-recheck", button=True))
        blocks.extend(self._validate_all_blocks())
        return blocks

    def _validate_all_blocks(self):
        if self._validate_all_requested and not self._duplicate_pending:
            try:
                self._start_validate_all()
            except QueryPending:
                return [
                    self._status_block("Loading package inventory…", "note"),
                    self._block("note", text=self.VALIDATE_ALL),
                ]
        if self._duplicate_pending:
            if self._duplicate_kind == "all":
                progress = (f"Validating {len(self._duplicate_results)}/"
                            f"{len(self._duplicate_candidates)} installations…")
            else:
                progress = "Another candidate validation is running…"
            return [
                self._status_block(progress, "note"),
                self._block("action", label="Cancel validation",
                            action="maintenance-action", sub="duplicates-cancel",
                            button=True, right="Stops after the current candidate"),
                self._block("note", text=self.VALIDATE_ALL),
            ]
        return [
            self._block("action", label="Validate All",
                        action="maintenance-action", sub="validate-all", button=True),
            self._block("note", text=self.VALIDATE_ALL),
        ]

    def _duplicate_candidate_key(self, deps, name, path):
        identity = renorm_validation.identity(deps, name, Path(path))
        return (name, str(path), json.dumps(identity, sort_keys=True) if identity else None)

    def _duplicate_candidate_status(self, deps, name, candidate):
        path = candidate.get("path")
        if not path:
            return "Not checked", "candidate executable is unavailable"
        key = self._duplicate_candidate_key(deps, name, path)
        result = self._duplicate_results.get(key)
        if result is None:
            result = renorm_validation.cached_candidate(deps, name, Path(path))
        if candidate.get("unverified") and (result is None or result.get("missing")):
            return "Not checked", candidate.get("error") or "complete validation evidence is unavailable"
        if result is not None:
            if result.get("ok"):
                return "Compatible", ""
            if result.get("invalid_private"):
                return "Invalid", result.get("error") or "Private installation evidence failed"
            if result.get("unverified"):
                return "Not checked", result.get("error") or "complete validation evidence is unavailable"
            if result.get("missing"):
                return "Missing", result.get("error") or "installation is missing"
            return "Incompatible", result.get("error") or "behavioral validation failed"
        error = candidate.get("error") or ""
        if candidate.get("unverified") or "unverified" in error.lower():
            return "Not checked", error or "complete validation evidence is unavailable"
        if error:
            return "Incompatible", error
        return "Not checked", "validation evidence is unavailable"

    def _validate_duplicate_candidates(self):
        request = self._duplicate_request
        candidates = list(self._duplicate_candidates)
        results = {}
        try:
            deps = renorm_deps.Dependencies(self.app)
            for name, path in candidates:
                if self._duplicate_request != request:
                    break
                key = self._duplicate_candidate_key(deps, name, path)
                if Path(path).is_file():
                    try:
                        result = renorm_validation.probe_candidate(
                            deps, name, Path(path), recheck=True)
                    except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                        result = {"ok": False, "error": str(error), "cached": False}
                else:
                    result = {"ok": False,
                              "error": "candidate executable is missing or not executable",
                              "cached": False}
                results[key] = result
                self._duplicate_events.put((request, key, result))
            summary = {"checked": len(results), "total": len(candidates),
                       "canceled": self._duplicate_request != request}
        except Exception as error:
            self._duplicate_events.put((request, None, {
                "checked": len(results), "total": len(candidates),
                "error": f"{error.__class__.__name__}: {error}"}))
            raise
        self._duplicate_events.put((request, None, summary))
        return summary

    def _finish_duplicate_validation(self, summary):
        self._duplicate_pending = False
        self._rows_cache.clear()
        summary = summary or {}
        if summary.get("error"):
            self._set_notice("Candidate validation failed: " + summary["error"], "warning")
        else:
            self._set_notice(
                f"Candidate validation finished: "
                f"{summary.get('checked', len(self._duplicate_results))}"
                f"/{summary.get('total', len(self._duplicate_candidates))} checked", "ok")

    def _begin_candidate_validation(self, candidates, notice, *, kind, clear_results):
        self._duplicate_request += 1
        self._duplicate_kind = kind
        self._validate_all_requested = False
        if clear_results:
            self._duplicate_results.clear()
        else:
            deps = self._deps()
            for name, path in candidates:
                self._duplicate_results.pop(
                    self._duplicate_candidate_key(deps, name, path), None)
        self._duplicate_candidates = candidates
        self._query_timeout_key = None
        self._duplicate_pending = bool(candidates)
        self._invalidate_duplicates()
        self._set_notice(notice if candidates
                         else "No candidate installations to validate")
        self._schedule_duplicate_validation()

    def _candidate_validation_busy(self):
        if not self._duplicate_pending:
            return False
        self._set_notice(
            "Candidate validation is already running; cancel it before starting another",
            "warning")
        return True

    def _start_validate_all(self):
        inventory = self._inventory()
        if inventory is None:
            self._validate_all_requested = False
            self._set_notice("Package inventory unavailable", "warning")
            return False
        candidates = [(record["name"], candidate.get("path"))
                      for record in inventory.get("packages", ())
                      if record.get("supported")
                      for candidate in record.get("candidates") or ()
                      if candidate.get("path")]
        self._begin_candidate_validation(
            candidates, "Validating all discovered installations…",
            kind="all", clear_results=True)
        return True

    def _validate_package_providers(self, name):
        if self._candidate_validation_busy():
            return
        data = self._inventory() or {}
        record = (data.get("by_name") or {}).get(name) or {}
        candidates = [(name, candidate.get("path"))
                      for candidate in record.get("candidates") or ()
                      if candidate.get("path")]
        if not candidates:
            self._set_notice("No installed providers to validate for " + name, "warning")
            return
        self._begin_candidate_validation(
            candidates, f"Validating providers for {name}…",
            kind="package", clear_results=False)

    def _maintenance_duplicates_blocks(self):
        inventory = self._inventory()
        if inventory is None:
            return [self._status_block("Package inventory unavailable", "error")]
        matches = inventory["duplicates"]
        if not matches:
            return [self._status_block("No duplicate installations detected.", "ok")]
        if self._duplicate_pending:
            self._schedule_duplicate_validation()
        deps = renorm_deps.Dependencies(self.app)
        columns = [("Tool", 16, 5), ("Source", 10, 4), ("Version", 12, 3),
                   ("State", 9, 3), ("Compatibility", 26, 2)]
        rows = []
        for index, item in enumerate(matches):
            for candidate_index, candidate in enumerate(item["candidates"]):
                status, _reason = self._duplicate_candidate_status(deps, item["name"], candidate)
                rows.append(self._block(
                    "table_row", columns=columns,
                    cells=[item["name"] if candidate_index == 0 else "",
                           str(candidate.get("source") or "unknown").title(),
                           self._short_version(candidate.get("version")),
                           "Active" if candidate.get("active") else "Inactive", status],
                    payload={"kind": "package", "name": item["name"]}
                            if candidate_index == 0 else None,
                    role="warning" if status == "Incompatible" else
                         "hint" if status == "Not checked" else "body"))
            if index + 1 < len(matches):
                rows.append(self._block("blank"))
        blocks = self._table_blocks(columns, rows)
        if self._duplicate_pending:
            if self._duplicate_kind == "duplicates":
                progress = (f"Validating {len(self._duplicate_results)}/"
                            f"{len(self._duplicate_candidates)} candidates…")
            else:
                progress = "Another candidate validation is running…"
            blocks.append(self._status_block(progress, "note"))
            blocks.append(self._block("action", label="Cancel validation",
                                      action="maintenance-action", sub="duplicates-cancel",
                                      button=True,
                                      right="Stops after the current candidate"))
        else:
            blocks.append(self._block("action", label="Validate candidates",
                                      action="maintenance-action", sub="duplicates-validate",
                                      button=True, right="Rechecks every discovered copy"))
        blocks.append(self._block(
            "note", text="Compatible means the version and required behavior checks passed. "
                         "Not checked means complete evidence is unavailable or stale."))
        return blocks

    def _maintenance_clean_blocks(self):
        plan, error = self._maintenance_plan("clean", lambda: renorm_maintenance.plan_clean(self.app))
        if error:
            return [self._status_block("Clean plan unavailable: " + error, "error")]
        if not hasattr(self, "_clean_selected"):
            self._clean_selected = set(plan.get("default_selection", []))
        selected = getattr(self, "_clean_selected", set())
        available = {item["path"] for item in plan["items"] if not item.get("blocked")}
        self._clean_selected = {path for path in selected if path in available}
        columns = [("Item", 28, 5), ("Category", 15, 4), ("Size", 10, 4),
                   ("State", 14, 3), ("Details", 36, 2)]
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
            detail = item.get("description") or ""
            blocks.append(self._block(
                "table_row", columns=columns,
                cells=[self._checkbox("on" if chosen else "off") + " " + name,
                       renorm_maintenance.clean_category_label(item),
                       human_size(item["size"]), state, detail],
                payload={"kind": "clean", "item": item},
                role="warning" if blocked else "body"))
        blocks.append(self._block(
            "note", text="Disposable resources start selected. Inactive copies and unused "
                         "Private packages are never selected automatically; unused does not "
                         "mean unwanted."))
        notices = plan.get("notices", [])
        manual = [notice for notice in notices if notice.startswith("Keep manual")]
        if manual:
            blocks.append(self._block("note", text=f"{len(manual)} manual/unknown Mason packages are "
                                                   "retained (see Packages)."))
        for notice in notices:
            if notice not in manual:
                blocks.append(self._block("note", text=notice))
        if plan.get("blocked"):
            running = plan.get("running") or {}
            workspaces = running.get("workspaces") or []
            if workspaces:
                blocks.append(self._status_block(
                    "Cleanup blocked by active workspaces", "warning"))
                for workspace in workspaces:
                    path = workspace.get("path")
                    if not path:
                        continue
                    label = renorm_maintenance._display_project_path(self.app, path)
                    if workspace.get("current"):
                        label += " (Current)"
                    blocks.append(self._block("text", text="  " + label))
                blocks.append(self._block(
                    "note", text="Close the affected workspaces before proceeding."))
            else:
                blocks.append(self._status_block(
                    "Live components block private and Mason removal: "
                    + plan["blocked"], "warning"))
        if not plan["items"]:
            blocks.append(self._block("note", text="Nothing cleanable was found."))
        return blocks

    def _maintenance_uninstall_blocks(self):
        return [
            self._block("section", text="External Uninstall"),
            self._block("note", text="Full uninstall removes the deployment links, private "
                                     "runtime, caches, editor state, recovery data, user "
                                     "configuration and ownership records."),
            self._block("note", text="Close all RenormTerm workspaces, then review and run "
                                     "the uninstall from an external terminal:"),
            self._block("text", text="  renorm manage uninstall --dry-run"),
            self._block("text", text="  renorm manage uninstall"),
            self._block("note", text="Remove individual packages in Packages. Clean Up keeps "
                                     "routine storage maintenance inside Manager."),
        ]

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

    def _selected_role(self, role):
        mapped = {"button": "selected_title", "button_warning": "selected_warning",
                  "button_disabled": "button_disabled",
                  "configured": "selected_title"}.get(role)
        if mapped is not None:
            return mapped
        candidate = "selected_" + role
        return candidate if candidate in self.styles else "selected"

    def _put_line(self, y, x, line, role, width, active=False):
        if isinstance(line, str):
            self._put(y, x, clip(line, width),
                      self._selected_role(role) if active else role)
            return
        column = 0
        for text, segment_role in line:
            if column >= width:
                break
            shown = clip(str(text), width - column)
            if active:
                segment_role = self._selected_role(segment_role)
            self._put(y, x + column, shown, segment_role)
            column += display_width(shown)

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

    def _display_block(self, block, width, narrow):
        kind = block.get("type")
        role = block.get("role", "body")
        if kind == "blank":
            return [("", "body")]
        if kind == "section":
            title = block.get("text", "")
            if block.get("right"):
                title += "  ·  " + str(block["right"])
            rule = self._glyph("─", "-") * max(0, min(width, 48))
            lines = [(rule, "border"), (title, "title")]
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
            if narrow and not block.get("sticky"):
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
            staged = bool(block.get("staged"))
            field = block.get("staged_field", 0)
            if not isinstance(field, int) or field >= len(cells):
                field = 0
            marker = " " + self._glyph("●", "*")
            if narrow and not block.get("aligned"):
                title = str(cells[0]) if cells else ""
                line = [(title, role)]
                if staged:
                    line.append((marker, "warning"))
                lines = [(line, role)]
                detail = []
                for index, cell in enumerate(cells[1:], 1):
                    if cell in ("", None):
                        continue
                    if detail:
                        detail.append(("  ·  ", "hint"))
                    if staged and index == field:
                        detail.append((str(cell) + marker, "warning"))
                    else:
                        detail.append((str(cell), "hint"))
                if detail:
                    lines.append((detail, "hint"))
                return lines
            active, _starts = self._table_layout(columns, width)
            parts = []
            for index, (_title, size, _priority) in enumerate(active):
                cell = str(cells[index]) if index < len(cells) else ""
                if staged and index == field:
                    content = clip(cell, max(0, size - display_width(marker)))
                    parts.append((content, role))
                    parts.append((marker, "warning"))
                    parts.append((" " * max(0, size - display_width(content)
                                             - display_width(marker)), role))
                else:
                    parts.append((self._pad(cell, size), role))
                if index < len(active) - 1:
                    parts.append(("  ", "body"))
            return [(parts, role)]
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
            right_role = block.get("right_role", "hint")
            staged = bool(block.get("staged"))
            target = min(width, 80)
            if staged:
                segments = [(line, role), (" " + self._glyph("●", "*"), "warning")]
                used = display_width(line) + 2
                if right and used + display_width(right) + 2 <= target:
                    segments.append((" " * (target - used - display_width(right)), role))
                    segments.append((right, right_role))
                elif right:
                    segments = [(line, role), (" " + self._glyph("●", "*"), "warning")]
                lines = [(segments, role)]
                if right and used + display_width(right) + 2 > target:
                    lines.append(([(" " * (block.get("indent", 0) + 6), "body"),
                                   (right, right_role)], right_role))
            else:
                lines = [(line, role)]
                if right:
                    if display_width(line) + display_width(right) + 2 <= target:
                        lines[0] = ([(line + " " * (target - display_width(line)
                                                    - display_width(right)), role),
                                     (right, right_role)], role)
                    else:
                        lines.append(([(" " * (block.get("indent", 0) + 6), "body"),
                                       (right, right_role)], right_role))
            if block.get("detail"):
                prefix = " " * (block.get("indent", 0) + 6)
                lines.extend((prefix + detail_line, "hint") for detail_line in
                             self._word_wrap(block["detail"], max(1, width - len(prefix))))
            return lines
        if kind == "action":
            label = block.get("label", "")
            right = block.get("right") or ""
            indent = " " * block.get("indent", 0)
            lines = []
            if block.get("button") or block.get("action"):
                text = indent + "  " + label + "  "
                segment_role = "button_disabled" if block.get("disabled") else "button"
                if block.get("configured"):
                    text = indent + "  " + self._glyph("✓", "*") + " " + label + "  "
                    segment_role = "configured"
                if right and (display_width(text) + 2 + display_width(right) > width):
                    lines.append(([(text, segment_role)], segment_role))
                    lines.append((indent + "  " + right, "hint"))
                else:
                    segments = [(text, segment_role)]
                    if right:
                        segments.append(("  " + right, "hint"))
                    lines.append((segments, segment_role))
            else:
                lines.append(("  " + label, "hint" if block.get("disabled") else role))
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
        self._primary_hits = {}
        self._tab_hits = {}
        self._search_hit = None
        self._status_hit = None
        if height < 5 or width < 20:
            return
        title = "RenormTerm Manager"
        self._put(0, 1, title, "title")
        breadcrumb = "  " + self._breadcrumb()
        if 2 + display_width(title) + display_width(breadcrumb) < width - 18:
            self._put(0, 2 + display_width(title), clip(breadcrumb, width - 4), "hint")
        self._line(1, 0, width)
        self._review_action_hit = None
        if loading:
            self._put(max(3, height // 2), 2, loading, "hint")
            self._put(height - 1, 2, "q Close", "hint")
            return
        wide = self._wide(width)
        if not wide:
            self._draw_primary_tabs(2, width)
            action_y = 3
            body_top = 5
        else:
            action_y = 2
            body_top = 4
        self._draw_review_action(action_y, width)
        body_bottom = height - 2
        self.nav_index = self._nav_section_index(self.section)
        if wide:
            nav_width = self._nav_width()
            nav_x = 1
            self._draw_nav(body_top, nav_x, nav_width, body_bottom - body_top)
            for y in range(body_top, body_bottom):
                self._put(y, nav_x + nav_width + 1, self._glyph("│", "|"), "border")
            content_x = nav_x + nav_width + 4
            content_width = width - content_x - 2
        else:
            content_x = 2
            content_width = width - 4
        page = self._top_page()
        cursor = body_top
        if self.detail is None and self._secondary_tabs(page):
            cursor += self._draw_secondary_tabs(cursor, content_x, content_width, page)
        if self.detail is not None:
            self._put(cursor, content_x, clip(self._detail_title(), content_width), "title")
            cursor += 2
        elif page == "overview":
            self._put(cursor, content_x, self._section_title(), "title")
            cursor += 1
            description = self._word_wrap(self._section_description(), content_width)[:2]
            for line in description:
                self._put(cursor, content_x, line, "hint")
                cursor += 1
            cursor += 1
        if page == "packages" and self.detail is None:
            cursor = self._draw_package_filters(cursor, content_x, content_width)
        blocks = self._rows()
        self._draw_blocks(cursor, content_x, content_width, body_bottom, blocks)
        if self.notice:
            self._put(height - 2, 2, clip(self.notice, width - 4),
                      self.notice_role if self.notice_role != "hint" else "hint")
        else:
            self._line(height - 2, 0, width)
        self._draw_footer(height - 1, width, blocks)

    def _draw_review_action(self, y, width):
        if self._top_page() == "maintenance" and self.section[1] == "uninstall":
            return
        pending = self._pending_changes()
        derived = self.base_snapshot is None
        if pending:
            label = f"Review & Apply · {pending} change(s)"
            role = "button_warning"
        elif derived:
            label = "Review & Apply · Save configuration"
            role = "button_warning"
        else:
            label = self._review_label()
            role = "button"
        text = "  " + label + "  "
        self._put(y, 2, clip(text, width - 4), role)
        self._review_action_hit = (2, 2 + display_width(text), y)

    def _draw_primary_tabs(self, y, width):
        page = self._top_page()
        labels = [("overview", "1 Overview"), ("features", "2 Features"),
                  ("packages", "3 Packages"), ("maintenance", "4 Maintenance")]
        if width < 56:
            labels = [("overview", "1 Ov"), ("features", "2 Fe"),
                      ("packages", "3 Pa"), ("maintenance", "4 Ma")]
        x = 2
        hits = []
        for identifier, label in labels:
            if x + display_width(label) + 2 > width:
                break
            role = ("selected_title" if self.focus == "nav" and page == identifier
                    else "title" if page == identifier else "hint")
            self._put(y, x, " " + label + " ", role)
            hits.append((x, x + display_width(label) + 2, identifier))
            x += display_width(label) + 3
        self._primary_hits[y] = hits

    def _draw_secondary_tabs(self, y, x, width, page):
        tabs = self._secondary_tabs(page)
        active = next((i for i, (sub, _) in enumerate(tabs) if sub == self.section[1]), 0)
        labels = [" " + label + " " for _, label in tabs]
        lengths = [display_width(label) for label in labels]

        def span(start, stop):
            return sum(lengths[start:stop]) + stop - start - 1

        if span(0, len(tabs)) <= width:
            start, stop = 0, len(tabs)
        else:
            start, stop = active, active + 1
            while stop < len(tabs) and span(start, stop + 1) + 2 * (
                    (start > 0) + (stop + 1 < len(tabs))) <= width:
                stop += 1
            while start > 0 and span(start - 1, stop) + 2 * (
                    (start > 1) + (stop < len(tabs))) <= width:
                start -= 1

        hits = []
        position = x
        if start > 0:
            self._put(y, x, self._glyph("‹", "<"), "title")
            hits.append((x, x + 2, tabs[start - 1][0]))
            position += 2
        end = x + width - (2 if stop < len(tabs) else 0)
        for index in range(start, stop):
            shown = clip(labels[index], max(0, end - position))
            cells = display_width(shown)
            self._put(y, position, shown, "title" if index == active else "hint")
            if index == active:
                self._put(y + 1, position, self._glyph("─", "-") * cells, "title")
            hits.append((position, position + cells, tabs[index][0]))
            position += cells + 1
        if stop < len(tabs):
            self._put(y, x + width - 1, self._glyph("›", ">"), "title")
            hits.append((end, x + width, tabs[stop][0]))
        self._tab_hits[y] = hits
        return 2

    def _draw_package_filters(self, y, x, width):
        status_label = "Status: " + self._package_status_label()
        prefix = "Search: "
        box_width = max(12, min(28, width - display_width(prefix)
                                - display_width(status_label) - 4))
        inner_width = max(1, box_width - 2)
        query = clip(self._package_search, max(1, inner_width - 1)
                     if self._package_editing else inner_width)
        cursor = "_" if self._package_editing else ""
        inner = query + cursor + " " * max(0, inner_width - display_width(query) - len(cursor))
        content = "[" + clip(inner, inner_width) + "]"
        self._put(y, x, prefix, "hint")
        role = "selected" if self._package_editing else ("body" if self._package_search else "hint")
        self._put(y, x + display_width(prefix), content, role)
        search_end = x + display_width(prefix) + display_width(content)
        self._search_hit = (x, min(search_end, x + width), y)
        status_x = search_end + 4
        shown_status = clip(status_label, max(1, x + width - status_x))
        self._put(y, status_x, shown_status, "hint")
        self._status_hit = (status_x, status_x + display_width(shown_status), y)
        self._line(y + 1, x, width, "border")
        return y + 2

    def _draw_nav(self, top, x, width, height):
        items = self._nav()
        page = self._top_page()
        selected = self.nav_index
        offset = 0
        if len(items) > height:
            offset = max(0, min(selected - height // 2, len(items) - height))
        for line, index in enumerate(range(offset, min(len(items), offset + height))):
            item = items[index]
            y = top + line
            active = item["page"] == page
            focused = active and self.focus == "nav"
            if focused:
                self._fill(y, x, width, "selected")
            role = "selected_title" if focused else ("title" if active else "body")
            self._put(y, x, " ", role)
            self._put(y, x + 1, self._glyph("▌", ">") if active else " ", role)
            label = clip(item["label"], max(1, width - 3))
            self._put(y, x + 3, label, role)
            if self._page_staged(item["page"]):
                dot_role = "selected_warning" if focused else "warning"
                self._put(y, x + 3 + display_width(label), " " + self._glyph("●", "*"),
                          dot_role)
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
        if selectable and self.detail is None:
            state["index"] = min(state.get("index", 0), len(blocks) - 1)
            if state["index"] not in selectable:
                state["index"] = self._nearest_selectable(selectable, state["index"])
        narrow = not self._wide(self._screen.getmaxyx()[1])
        rendered = [self._display_block(block, width, narrow) for block in blocks]
        for index in range(len(rendered) - 1):
            if (blocks[index].get("type") == "action"
                    and blocks[index + 1].get("type") == "action"):
                rendered[index].append(("", "body"))
        sticky = next((index for index, block in enumerate(blocks) if block.get("sticky")), None)
        if sticky is not None and top + len(rendered[sticky]) < bottom:
            for line, role in rendered[sticky]:
                self._put_line(top, x, line, role, width)
                top += 1
            rendered[sticky] = []
        elif sticky is not None:
            sticky = None
        heights = list(map(len, rendered))
        available = bottom - top
        if available <= 0 or not blocks:
            return
        if (self.detail is None and state.get("index", 0) == 0
                and 0 not in selectable and sum(heights) <= available and selectable):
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
        while index < len(blocks) and y < bottom:
            block = blocks[index]
            active = self.focus == "content" and index == state.get("index") and block.get("payload")
            lines = rendered[index]
            active_lines = (1 if active and block.get("type") == "action"
                            else len(lines))
            if active:
                if block.get("type") != "action":
                    for offset in range(min(active_lines, bottom - y)):
                        self._fill(y + offset, x, width, "selected")
                if x >= 2:
                    self._put(y, x - 2, self._glyph("›", ">"), "title")
            for offset, (line, role) in enumerate(lines):
                if y + offset >= bottom:
                    break
                self._put_line(y + offset, x, line, role, width,
                               active and offset < active_lines)
                self._row_positions[y + offset] = index
            y += len(lines)
            index += 1

    def _draw_footer(self, y, width, blocks):
        page = self._top_page()
        if self._package_editing:
            hints = "Type to filter   Backspace Delete   Enter/Esc Done"
        elif self.focus == "nav":
            hints = "↑↓ Move   Enter Open   q Close"
        elif self.detail is not None:
            hints = "↑↓ Move   Enter Select   Esc Back   q Close"
        elif page == "overview":
            hints = "↑↓ Move   Enter Details   Esc Nav   / Search   q Close"
        elif page == "features":
            hints = ("↑↓ Move   Enter Expand   Space Toggle   Tab/Shift-Tab Section   "
                     "Esc Nav   q Close")
        elif page == "packages":
            hints = ("↑↓ Move   Enter Details   Tab/Shift-Tab Section   / Search   "
                     "s Status   Space Policy   Esc Nav   q Close")
        elif self.section[1] == "diagnostics":
            hints = ("↑↓ Move   Enter Select   Tab/Shift-Tab Section   r Run Again   "
                     "Esc Nav   q Close")
        elif self.section[1] == "uninstall":
            hints = "Esc Nav   q Close"
        else:
            hints = ("↑↓ Move   Space Select   Enter Review   Tab/Shift-Tab Section   "
                     "Esc Nav   q Close")
        if self.focus == "content" and not any(row.get("payload") for row in blocks):
            hints = "↑↓ Scroll   " + ("Esc Back   " if self.detail is not None else "Esc Nav   ") + "q Close"
        if not self._wide(width):
            short = {
                "overview": "↑↓ Move  Enter  Esc Nav  q",
                "features": "↑↓ Space  Tab  Esc  q",
                "packages": "↑↓ Enter  Tab  / Search  s Status  Esc  q",
                "maintenance": "↑↓ Space  Enter  Tab  Esc  q",
            }.get(page, "↑↓ Move  Enter  Tab  Esc  q")
            if self._package_editing:
                short = "Type to filter  Enter/Esc"
            elif self.focus == "nav":
                short = "↑↓ Move  Enter Open  q"
            elif self.detail is not None:
                short = "↑↓ Move  Enter  Esc  q"
            elif self.section[1] == "uninstall":
                short = "Esc Nav  q"
            hints = short
        if not self._package_editing:
            label = self._review_label()
            if width < 100:
                label = "Review" if label == "Review Maintenance" else "Apply"
            hints = f"a {label}   " + hints
        self._put(y, 2, clip(hints, width - 4), "hint")

    # -- navigation and input ---------------------------------------------

    def _handle(self, key):
        if key != curses.KEY_RESIZE and self.notice:
            self.notice = ""
        if key == curses.KEY_RESIZE:
            self._rows_cache.clear()
            return False
        width = self._screen.getmaxyx()[1]
        page = self._top_page()
        if key == curses.KEY_MOUSE:
            self._mouse()
            return False
        if self._package_editing and page == "packages":
            if key in ("\x1b", ESCAPE, "\n", "\r", curses.KEY_ENTER):
                self._package_editing = False
                self.focus = "content"
                return False
            if key in (curses.KEY_BACKSPACE, "\x7f", "\x08"):
                self._package_search = self._package_search[:-1]
                self._rows_cache.clear()
                return False
            if isinstance(key, str) and key.isprintable() and key not in ("\t",):
                self._package_search += key
                self._rows_cache.clear()
            return False
        if isinstance(key, str) and key in ("1", "2", "3", "4"):
            pages = {"1": "overview", "2": "features", "3": "packages",
                     "4": "maintenance"}
            self._open_page(pages[key])
            self._set_notice("")
            return False
        if key in ("q", "Q"):
            return self._quit_flow()
        if key in ("\x1b", ESCAPE):
            if self.detail is not None:
                self.detail = None
                self.focus = "content"
                return False
            if self.focus == "content":
                self.focus = "nav"
                return False
            return False
        if key == "\t":
            if self.detail is None and self.focus == "content":
                self._switch_tab(1)
            return False
        if key == curses.KEY_BTAB:
            if self.detail is None and self.focus == "content":
                self._switch_tab(-1)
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
            if page == "maintenance" and self.section[1] == "diagnostics":
                self._draw("Running diagnostics…")
                self._screen.refresh()
                self._run_diagnostics()
                self._refresh(initial=True)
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
            if page == "packages" and self.detail is None:
                self.focus = "content"
                self._package_editing = True
                self._set_notice("")
            else:
                self._search()
            return False
        if key == "s" and page == "packages" and self.detail is None:
            self._cycle_package_status()
            return False
        # On the Packages page "k" is the documented retention action, so it
        # must reach the package key handler instead of acting as vim-up.
        if key == curses.KEY_UP or (key == "k"
                                    and not (page == "packages" and self.focus == "content")):
            self._move(-1)
            return False
        if key in (curses.KEY_DOWN, "j"):
            self._move(1)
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
        if page == "packages" and self.focus == "content":
            self._handle_package_key(key)
        return False

    def _switch_tab(self, delta):
        if self.detail is not None:
            return
        tabs = [sub for sub, _label in self._secondary_tabs(self._top_page())]
        if not tabs:
            return
        current = self.section[1]
        index = tabs.index(current) if current in tabs else 0
        self.section = (self._top_page(), tabs[(index + delta) % len(tabs)])
        self._remember_section(self.section)
        self.focus = "content"
        self._rows_cache.clear()
        self._set_notice("")

    def _page(self):
        height, _ = self._screen.getmaxyx()
        return max(1, height - 7)

    def _current_state(self):
        return self.views.setdefault(self._view_key(), {"index": 0, "offset": 0})

    def _rows(self):
        return self._section_rows()

    def _section_rows(self):
        key = (self._view_key() + (self._dirty(), self.config_conflict)
               + (self._package_search, self._package_status))
        if key in self._rows_cache:
            return self._rows_cache[key]
        self._render_read = self._async_reads
        self._page_pending = False
        try:
            if self.detail is not None:
                blocks = self._detail_blocks()
            elif self._top_page() == "overview":
                blocks = self._overview_blocks()
            elif self._top_page() == "features":
                blocks = self._feature_blocks()
            elif self._top_page() == "packages":
                blocks = self._package_blocks()
            else:
                blocks = self._maintenance_blocks()
        except QueryPending:
            return [self._status_block("Loading…", "note")]
        except QueryTimedOut:
            # Never cache the timeout notice as a completed page.
            return [self._status_block(
                "Manager operation timed out; press r to retry", "warning")]
        finally:
            self._render_read = False
        if self._page_pending:
            return blocks
        self._rows_cache[key] = blocks
        return blocks

    def _move(self, delta):
        if self.focus == "nav":
            self.nav_index = max(0, min(len(self._nav()) - 1, self.nav_index + delta))
            self.section = self._nav()[self.nav_index]["section"]
            self._remember_section(self.section)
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
            item = self._nav()[self.nav_index]
            self.section = item["section"]
            self._remember_section(self.section)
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
        if kind in ("feature", "component", "package", "python"):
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
        if kind in ("update", "clean"):
            self._toggle_selection(payload)
            return
        if kind == "detail-action":
            self._detail_action(payload)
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
        elif kind == "package":
            self._cycle_policy(payload["name"])
            self._rows_cache.clear()
        elif kind in ("update", "clean"):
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
        self._rows_cache.clear()

    def _toggle_expansion(self, identifier):
        if identifier in self.expanded_languages:
            self.expanded_languages.remove(identifier)
        else:
            self.expanded_languages.add(identifier)
        self._rows_cache.clear()

    def _run_action(self, payload):
        action = payload.get("action")
        if action == "open-section":
            self.section = (payload.get("sub"), payload.get("name"))
            self._remember_section(self.section)
            self.nav_index = self._nav_section_index(self.section)
            self.detail = None
            self.focus = "content"
            self._rows_cache.clear()
        elif action == "open-package":
            self._open_detail({"kind": "package", "name": payload["name"]})
        elif action == "overview-details":
            status = self._status() or {}
            python = status.get("python", {})
            effective = python.get("effective") or {}
            self._text_view("Installation details", [
                ("title", "Installation details"),
                ("body", "Revision: " + self.revision),
                ("body", "Full revision: " + (self.source["revision"] or "unavailable")),
                ("body", "Application root: " + self.deployment["root"]),
                ("body", "Application ownership: " + self.deployment["owner"]),
                ("body", "Deployment: " + ("registered" if self.deployment["registered"] else "unregistered")),
                *([("body", "Artifact: " + self.deployment["artifact_id"]),
                   ("body", "Build: " + self.source["provenance"]
                    + (" | dirty" if self.source["dirty"] else " | clean"))]
                  if self.deployment["artifact_id"] else []),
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
        elif action == "application-lifecycle":
            if payload.get("sub") == "rollback":
                title = "Application rollback"
                command = "renorm manage rollback --dry-run"
            else:
                title = "Application upgrade"
                command = "renorm manage upgrade --dry-run"
            self._text_view(title, [
                ("body", "Close RenormTerm workspaces and use an external terminal."),
                ("body", command),
                ("body", "Remove --dry-run to apply the reviewed switch."),
            ])
        elif action == "diagnostics-output":
            self._show_diagnostics_output()
        elif action == "diagnostics-recheck":
            self._recheck_validation()
        elif action == "diagnostics-run":
            self._draw("Running diagnostics…")
            self._screen.refresh()
            self._run_diagnostics()
            self._rows_cache.clear()
            self._set_notice("Diagnostics rerun")
        elif action == "fix-policies":
            self._fix_policies()
        elif action == "select-provider":
            self._stage_policy(payload["name"], payload["id"])
        elif action == "validate-providers":
            self._validate_package_providers(payload["name"])
        elif action == "remove-package":
            self._remove_package(payload["name"], payload.get("installation"))
        elif action == "redeploy-package":
            self._redeploy_package(payload["name"])
        elif action == "install-package":
            self._install_package(payload["name"])
        elif action == "repair-package":
            self._repair_package(payload["name"])
        elif action == "activate-package":
            self._activate_package(payload["name"])
        elif action == "select-python":
            self._python_picker()
        elif action == "back":
            self.detail = None
            self.focus = "content"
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

    def _info_current(self):
        rows = self._rows()
        state = self._current_state()
        if not rows or state.get("index", 0) >= len(rows):
            return
        payload = rows[state["index"]].get("payload") or {}
        if payload.get("kind") in ("feature", "component", "language", "package", "python"):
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
            _, x, y, _, event = self._get_mouse()
        except curses.error:
            return
        height, width = self._screen.getmaxyx()
        wide = self._wide(width)
        delta = wheel_delta(event)
        if delta:
            if wide and x < self._nav_width() + 2:
                self.focus = "nav"
                self._move(delta)
            else:
                self.focus = "content"
                self._move(delta)
            return
        if not (event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED)):
            return
        def inside(hit):
            return bool(hit and y == hit[2] and hit[0] <= x < hit[1])

        if inside(self._search_hit):
            self.focus = "content"
            self._package_editing = True
            return
        hit = self._review_action_hit
        if (hit and y == hit[2] and hit[0] <= x < hit[1]
                and event & curses.BUTTON1_CLICKED):
            self._package_editing = False
            self._apply_key()
            return
        if wide and x < self._nav_width() + 2:
            index = self._nav_positions.get(y)
            if index is None:
                return
            self._package_editing = False
            item = self._nav()[index]
            self.nav_index = index
            self.section = item["section"]
            self._remember_section(self.section)
            self.detail = None
            self.focus = "content"
            self._rows_cache.clear()
            return
        for start, end, identifier in self._primary_hits.get(y, []):
            if start <= x < end:
                self._package_editing = False
                self._open_page(identifier)
                return
        for start, end, sub in self._tab_hits.get(y, []):
            if start <= x < end:
                self._package_editing = False
                self.detail = None
                self.focus = "content"
                self.section = (self._top_page(), sub)
                self._remember_section(self.section)
                self._rows_cache.clear()
                return
        if inside(self._status_hit):
            self._package_editing = False
            self._cycle_package_status()
            return
        index = self._row_positions.get(y)
        if index is None:
            return
        rows = self._rows()
        if index >= len(rows) or not rows[index].get("payload"):
            return
        self._package_editing = False
        state = self._current_state()
        action = rows[index]["payload"].get("action")
        if event & curses.BUTTON1_CLICKED and (
                state.get("index") == index or action == "select-provider"):
            state["index"] = index
            state["id"] = self._block_id(rows[index])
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
        if kind == "package":
            name = self.detail.get("name")
            record = (self._inventory_cache or {}).get("by_name", {}).get(name, {})
            return record.get("label") or self.catalog.mason.get(name, {}).get("label") or name or "Package"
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
        return ""

    def _open_detail(self, payload):
        kind = payload.get("kind")
        if kind == "package":
            self.detail = {"kind": "package", "name": payload["name"]}
        elif kind == "python":
            self.detail = {"kind": "python"}
        elif kind == "feature":
            self.detail = {"kind": "feature", "id": payload["id"]}
        elif kind == "component":
            self.detail = {"kind": "component", "id": payload["id"],
                           "role": payload["role"]}
        elif kind == "language":
            self.detail = {"kind": "language", "id": payload["id"]}
        if self.detail is not None:
            self.views[self._view_key()] = {"index": 0, "offset": 0}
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
        return self._package_detail_blocks(detail.get("name"))

    def _display_path(self, value):
        try:
            path = Path(value).expanduser()
            home = Path(self.app.HOME).expanduser()
        except (OSError, RuntimeError, TypeError):
            return str(value)
        if path == home:
            return "~"
        if path.is_relative_to(home):
            return "~/" + str(path.relative_to(home))
        return str(path)

    def _redeploy_package(self, name):
        if self._dirty():
            self._set_notice("Apply or discard staged changes before redeploying a package",
                             "warning")
            return
        self._operation_review({"kind": "update", "only": [name]},
                               "Refresh " + name)

    def _install_package(self, name):
        if self._dirty():
            self._set_notice("Apply or discard staged changes before installing a package",
                             "warning")
            return
        self._operation_review({"kind": "repair", "names": [name], "install": True},
                               "Install " + name)

    def _remove_package(self, name, installation=None):
        if self._dirty():
            self._set_notice("Apply or discard staged changes before removing a package",
                             "warning")
            return
        request = {"kind": "package-uninstall", "name": name}
        if installation is not None:
            request["installation"] = installation
        self._operation_review(request, "Uninstall " + name)

    def _activate_package(self, name):
        self._operation_review({"kind": "repair", "names": [name], "activate": True},
                               "Activate " + name)

    def _repair_package(self, name):
        if self._dirty():
            self._set_notice("Apply or discard staged changes before repairing a package",
                             "warning")
            return
        self._operation_review({"kind": "repair", "names": [name]},
                               "Repair " + name)

    def _package_detail_blocks(self, name):
        data = self._inventory()
        record = ((data or {}).get("by_name") or {}).get(name)
        if record is None:
            return [self._status_block("This package is no longer in the inventory.", "warning")]
        if record.get("kind") == "python":
            return self._python_detail_blocks()
        status = record["status"]
        role = {"incompatible": "error", "unsupported": "warning",
                "activation": "note", "uninstalled": "hint",
                "not-checked": "warning", "compatible": "ok"}.get(status, "hint")
        text = record["status_label"]
        blocks = [self._status_block(text, role)]
        policy = record["policy"]
        configured = str(policy.get("provider") or policy.get("configured")).title()
        provider_status = str(policy.get("status") or "uninstalled").replace("-", " ").title()
        candidates = record.get("candidates") or []
        if record.get("supported", True):
            blocks.append(self._block("section", text="Provider"))
            blocks.append(self._block(
                "text", text=f"  {configured} — {provider_status}", role="title"))
            alternative = policy.get("alternative")
            if (alternative and alternative.get("ok")
                    and not alternative.get("unverified")
                    and alternative.get("source") != policy.get("provider")):
                label = str(alternative["source"]).title()
                blocks.append(self._block(
                    "action", label=f"Switch to {label}", button=True,
                    action="select-provider", name=name, id=alternative["source"],
                    right="Compatible"))
            elif provider_status != "Compatible":
                if policy.get("installable"):
                    blocks.append(self._block(
                        "action", label="Install Private", button=True,
                        action="install-package", name=name,
                        right="Configured provider"))
                elif policy.get("provider") == "shared":
                    blocks.append(self._block(
                        "note", text="Install, update, downgrade, or reorder a compatible "
                                     "Shared installation in PATH, then recheck."))
            if record.get("activation_pending"):
                blocks.append(self._block(
                    "action", label="Activate", button=True,
                    action="activate-package", name=name,
                    right="Apply binding"))
            dependencies = self.base_config["dependencies"]
            applied = dependencies["overrides"].get(name) or self._deps().default_policy(name)
            options = policy.get("options") or ()
            if len(options) > 1:
                blocks.append(self._block("section", text="Configured Provider"))
                for value in options:
                    label = ("Mason (Private)" if value == "private" and name in self.catalog.mason
                             else value.title())
                    current = value == applied
                    staged = value == policy.get("provider") and not current
                    state = "Staged" if staged else "Configured" if current else ""
                    blocks.append(self._block(
                        "action", label=label, button=True,
                        configured=bool(current), action="select-provider",
                        name=name, id=value, right=state))
        if candidates:
            blocks.append(self._block("section", text="Installed Providers"))
            for index, candidate in enumerate(sorted(candidates, key=lambda item: not item.get("active"))):
                if index:
                    blocks.append(self._block("blank"))
                backend = candidate.get("backend") or "Provider"
                source = "Private" if str(candidate.get("source")) == "private" else "Shared"
                deps = self._deps()
                status, reason = self._duplicate_candidate_status(deps, name, candidate)
                title = join(f"{source} ({backend})",
                             "Active" if candidate.get("active") else "",
                             status)
                blocks.append(self._block("text", text=title, role="title"))
                owner = candidate.get("ownership") or "unknown"
                blocks.append(self._block("text", text="  " + join(
                    self._short_version(candidate.get("version")),
                    "Owner " + ("RenormTerm" if owner == "renormterm" else owner.title())), role="hint"))
                if candidate.get("path"):
                    blocks.append(self._block(
                        "text", text="  " + self._display_path(candidate["path"]),
                        role="hint"))
                if (not candidate.get("active")
                        and candidate.get("source") == "private"
                        and candidate.get("ownership") == "renormterm"
                        and candidate.get("ready") and not candidate.get("unverified")):
                    blocks.append(self._block(
                        "action", label="Remove Copy", button=True,
                        action="remove-package", name=name,
                        installation=renorm_maintenance.package_installation(candidate),
                        right="Inactive Private"))
                if reason:
                    blocks.append(self._block("text", text="  " + reason, role="hint"))
            blocks.append(self._block("section", text="Provider Validation"))
            if self._duplicate_pending:
                selected = [(candidate_name, path) for candidate_name, path
                            in self._duplicate_candidates if candidate_name == name]
                if selected:
                    deps = self._deps()
                    done = sum(1 for candidate_name, path in selected
                               if self._duplicate_candidate_key(
                                   deps, candidate_name, path) in self._duplicate_results)
                    blocks.append(self._status_block(
                        f"Validating {done}/{len(selected)} providers…", "note"))
                    blocks.append(self._block(
                        "action", label="Cancel validation", button=True,
                        action="maintenance-action", sub="duplicates-cancel"))
                else:
                    blocks.append(self._status_block(
                        "Another candidate validation is running…", "note"))
            else:
                blocks.append(self._block(
                    "action", label="Validate providers", button=True,
                    action="validate-providers", name=name,
                    detail="Checks every installed provider for this package."))
        else:
            blocks.append(self._block("note", text="No installation is present"))
        if record.get("policy_incompatible"):
            blocks.append(self._status_block(
                "The configured provider has no supported backend. Use Fix incompatible "
                "providers or change this package's provider.", "warning"))
        elif record.get("activation_pending"):
            binding = record.get("binding") or {}
            if binding.get("path") and binding.get("provider") != record.get("provider"):
                blocks.append(self._status_block(
                    f"The applied binding is {str(binding['provider']).title()} "
                    f"({self._display_path(binding['path'])}) but the configured provider is "
                    f"{configured}. Activate the configured provider in Manager.", "warning"))
            else:
                blocks.append(self._status_block(
                    "The configured provider is compatible but its execution binding "
                    "needs activation. Use Review and Apply.", "note"))
        if record.get("damaged") and record.get("error"):
            blocks.append(self._status_block(record["error"], "warning"))
        if record.get("unverified"):
            blocks.append(self._status_block(
                "This Mason package has no verifiable Catalog entry or receipt. "
                "Its installation evidence is shown, but its entry point is unverified.",
                "note"))
        if record.get("needs_update"):
            blocks.append(self._block("section", text="Maintenance"))
            label = record.get("refresh_label") or "Refresh needed"
            reason = record.get("refresh_reason") or ""
            blocks.append(self._block("text", text="  " + label
                                      + ((" — " + reason) if reason else "")))
        used_by = record.get("used_by") or []
        blocks.append(self._block("section", text="Used By"))
        if used_by:
            for label in used_by:
                blocks.append(self._block("text", text="  " + label))
        else:
            blocks.append(self._block("text", text="  Not referenced by the Catalog."))
        dependencies = record.get("runtime_dependencies") or []
        if dependencies:
            blocks.append(self._block("section", text="Dependencies"))
            blocks.append(self._block("text", text="  " + ", ".join(dependencies)))
        dependents = record.get("dependents") or []
        if dependents:
            blocks.append(self._block("section", text="Required By"))
            blocks.append(self._block("text", text="  " + ", ".join(dependents)))
        core = name in self.catalog.core
        external = (record.get("ownership") not in ("renormterm",)
                    and record.get("source") in ("shared", "system"))
        blocks.append(self._block("section", text="Package Actions"))
        if (record.get("needs_update") and name in self._deps().releases
                and not record.get("damaged")
                and record.get("ownership") == "renormterm"):
            label = record.get("refresh_label") or "Redeploy"
            blocks.append(self._block("action", label=label, button=True,
                                      action="redeploy-package", name=name))
        private_backend = name in self._deps().mason or name in self._deps().releases
        if (not record.get("installed") and private_backend
                and record.get("policy", {}).get("installable")):
            blocks.append(self._block("action", label="Install", button=True,
                                      action="install-package", name=name))
        active = record.get("active_candidate") or {}
        if (record.get("installed") and not core
                and active.get("source") == "private"
                and active.get("ownership") == "renormterm"):
            blocks.append(self._block("action", label="Uninstall Package", button=True,
                                      action="remove-package", name=name))
        if record.get("damaged"):
            owned = (record.get("ownership") == "renormterm")
            if owned:
                blocks.append(self._block("action", label="Repair", button=True,
                                          action="repair-package", name=name))
            elif record.get("backend") == "Mason":
                blocks.append(self._block(
                    "note", text="Not RenormTerm-owned; repair it outside RenormTerm."))
        if external:
            blocks.append(self._block(
                "note", text="Managed outside RenormTerm. Change its policy instead of "
                             "removing it here."))
        if core:
            blocks.append(self._block(
                "note", text="The configured runtime-core provider is protected. Inactive "
                             "Private copies can be removed without changing the target."))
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
        tools = feature.get("tools", [])
        enabled = self._feature_state(identifier)
        evidence = self._validation_evidence(self.stage)
        availability = self._availability(self.stage, evidence)
        available = (None if availability is None
                     else bool(availability[0].get(identifier)))
        required = [
            self.catalog.features[required_id]["name"]
            for required_id in feature.get("requires", [])
            if not self._feature_state(required_id)
        ]
        state, reason, role = self._availability_status(
            available, enabled, tools, required, pending=evidence[1])
        blocks = [self._status_block(state, role), self._block("blank")]
        blocks.append(self._block("text", text=feature.get("description", "")))
        if tools:
            blocks.append(self._block("kv_grid", groups=[{"title": "Details", "pairs": [
                ("Tools", ", ".join(tools)),
            ]}]))
        if enabled and reason:
            blocks.append(self._block("text", text=reason, role="hint"))
        if enabled:
            results = self._validation_results(self.stage)
            for tool in tools:
                if (results.get(tool) or {}).get("ok"):
                    continue
                blocks.append(self._block(
                    "action", label=f"Inspect {tool}", button=True,
                    action="open-package", name=tool))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Turn Off" if enabled else "Turn On",
                                  button=True, action="toggle-feature", id=identifier))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _component_detail_blocks(self, identifier, role):
        language = self.catalog.languages[identifier]
        tools = language.get("components", {}).get(role, [])
        enabled = bool(self.stage["languages"].get(identifier, {}).get(role))
        evidence = self._validation_evidence(self.stage)
        availability = self._availability(self.stage, evidence)
        available = (None if availability is None else
                     bool((availability[1].get(identifier) or {}).get(role)))
        required = [
            language["name"] + " " + self._role_name(required_role)
            for required_role in self.catalog.component_requires(identifier, role)
            if not bool(self.stage["languages"].get(identifier, {}).get(required_role, True))
        ]
        state, reason, style = self._availability_status(
            available, enabled, tools, required, pending=evidence[1])
        blocks = [self._status_block(state, style), self._block("blank")]
        if tools:
            blocks.append(self._block("kv_grid", groups=[{"title": "Details", "pairs": [
                ("Tools", ", ".join(tools)),
            ]}]))
        if enabled and reason:
            blocks.append(self._block("text", text=reason, role="hint"))
        if enabled:
            results = self._validation_results(self.stage)
            for tool in tools:
                if (results.get(tool) or {}).get("ok"):
                    continue
                blocks.append(self._block(
                    "action", label=f"Inspect {tool}", button=True,
                    action="open-package", name=tool))
        blocks.append(self._block("blank"))
        blocks.append(self._block("action", label="Turn Off" if enabled else "Turn On",
                                  button=True, action="toggle-component",
                                  id=identifier, role=role))
        blocks.append(self._block("action", label="Back", button=True, action="back"))
        return blocks

    def _language_detail_blocks(self, identifier):
        language = self.catalog.languages[identifier]
        evidence = self._validation_evidence(self.stage)
        availability = self._availability(self.stage, evidence)
        blocks = [self._block("text", text="Filetypes: " + ", ".join(
            language.get("filetypes", [])))]
        blocks.append(self._block("blank"))
        for role, tools in language.get("components", {}).items():
            enabled = bool(self.stage["languages"].get(identifier, {}).get(role))
            available = (None if availability is None else
                         bool((availability[1].get(identifier) or {}).get(role)))
            detail = ", ".join(tools)
            required = [
                language["name"] + " " + self._role_name(required_role)
                for required_role in self.catalog.component_requires(identifier, role)
                if not bool(self.stage["languages"].get(identifier, {}).get(required_role, True))
            ]
            right, reason, right_role = self._availability_status(
                available, enabled, tools, required, pending=evidence[1])
            if enabled and reason:
                detail += " — " + reason
            blocks.append(self._block(
                "check", state="on" if enabled else "off",
                label=self._role_name(role), detail=detail, right=right,
                right_role=right_role,
                payload={"kind": "component", "id": identifier, "role": role}))
        blocks.append(self._block("blank"))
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
                self.plan_cache[key] = (self._read_query(("maintenance", key), builder), None)
            except QueryTimedOut:
                raise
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

    def _handle_package_key(self, key):
        rows = self._rows()
        state = self._current_state()
        if not rows or state.get("index", 0) >= len(rows):
            return
        payload = rows[state["index"]].get("payload") or {}
        name = payload.get("name") if payload.get("kind") == "package" else None
        if key == "p" and name:
            self._open_detail(payload)
            rows = self._rows()
            index = next((i for i, row in enumerate(rows)
                          if (row.get("payload") or {}).get("action") == "select-provider"), None)
            if index is not None:
                self._current_state().update(index=index, id=self._block_id(rows[index]))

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
        elif action == "duplicates-validate":
            if self._candidate_validation_busy():
                return
            inventory = self._inventory() or {}
            candidates = [(item["name"], candidate.get("path"))
                          for item in inventory.get("duplicates", [])
                          for candidate in item["candidates"]
                          if candidate.get("path")]
            self._begin_candidate_validation(
                candidates, "Validating candidate installations…",
                kind="duplicates", clear_results=True)
        elif action == "validate-all":
            if self._candidate_validation_busy():
                return
            self._validate_all_requested = True
            try:
                self._start_validate_all()
            except QueryPending:
                self._set_notice("Loading package inventory…", "note")
        elif action == "duplicates-cancel":
            self._cancel_duplicate_validation()
            self._set_notice("Cancellation requested; the current candidate may still finish",
                             "warning")

    # -- apply flows -------------------------------------------------------

    def _review_label(self):
        if (self._pending_changes() == 0 and self.base_snapshot is not None
                and self.detail is None
                and self.section in (("maintenance", "update"), ("maintenance", "clean"))):
            return "Review Maintenance"
        return "Review & Apply"

    def _apply_key(self):
        if self._review_label() == "Review Maintenance":
            self._maintenance_action(self.section[1])
        else:
            self._config_review()
        return False

    def _config_plan(self):
        key = ("config", renorm_manager.canonical(self.stage))
        if key not in self.plan_cache:
            try:
                self.plan_cache[key] = (renorm_manager.config_plan(
                    self.app, self.stage), None)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self.plan_cache[key] = (None, str(error))
        return self.plan_cache[key]

    def _config_review(self):
        if self.base_snapshot is not None and self._pending_changes() == 0:
            self._set_notice("No pending changes", "hint")
            return

        def applicable(_state):
            if self._pending_changes() == 0 and self.base_snapshot is not None:
                return False
            plan, error = self._config_plan()
            return error is None and not (plan or {}).get("blockers")

        while True:
            result = self._review(
                "Review & Apply",
                lambda state, width: self._config_review_lines(width),
                apply=applicable,
                full_plan=lambda state: (self._config_plan()[0] or {}).get("output", ""))
            if result is None:
                return
            plan, error = self._config_plan()
            if error:
                self._set_notice("Install plan unavailable: " + error, "warning")
                return
            # LSP, formatter and linter activation is bound when the workspace
            # editor starts. Preview feature gates are read on demand, so only
            # language component changes require a fresh workspace.
            restart_required = self.stage["languages"] != self.base_config["languages"]
            value = {
                "version": renorm_manager.PLAN_VERSION,
                "kind": "config",
                "base": self._config_digest(),
                "config": json.loads(json.dumps(self.stage)),
                "output": plan["output"],
                "digest": plan["digest"],
                "clangd": plan.get("clangd"),
            }
            code, _output = self._run_plan(value, "Applying configuration")
            if code == renorm_manager.PLAN_CHANGED:
                self._set_notice("The install plan changed; review the new plan", "warning")
                self.plan_cache.pop(("config", renorm_manager.canonical(self.stage)), None)
                self._refresh(initial=True)
                continue
            if code == renorm_manager.CONFIG_CHANGED:
                self.config_conflict = True
                self._set_notice("Configuration changed in another session; press r to reload", "warning")
                return
            if code == 0:
                self._reload_config()
                self._refresh(initial=True)
                self._set_notice("Configuration applied"
                                 + (". Restart required: close and reopen existing workspaces to reload "
                                    "language tooling; detach and reconnect is not enough."
                                    if restart_required else ""), "title")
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
            elif line.startswith("Remove unrecorded private tools:"):
                remove.append(("Private", line.split(":", 1)[1].strip()))
            elif line.startswith("Remove unrecorded managed Mason packages:"):
                remove.append(("Mason", line.split(":", 1)[1].strip()))
            elif line.startswith("Retained unrecorded private tools:"):
                keep.append(("Private", line.split(":", 1)[1].strip()))
            elif line.startswith("Retained unrecorded managed Mason packages:"):
                keep.append(("Mason", line.split(":", 1)[1].strip()))
            elif line.startswith("Keep manually installed Mason packages:"):
                keep.append(("Manual", line.split(":", 1)[1].strip()))
            elif line.startswith(("Not installed:", "Core dependencies", "Blocked:")):
                notes.append(line)
        return installs, reuse, remove, keep, notes

    def _config_review_lines(self, width):
        diff = self._config_diff()
        table_width = max(24, width - 8)
        pending = self._pending_changes()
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
        if diff["policies"]:
            lines.append(("section", "Installation Policy Changes"))
            table = self._plain_table(
                [("Tool", 22, 5), ("From", 12, 4), ("To", 12, 4)],
                [[name, str(before).title(), str(after).title()]
                 for name, before, after in diff["policies"]], table_width)
            lines.extend(("pre", line) for line in table)
        suggestions = self._policy_suggestions(self.stage)
        if suggestions["items"]:
            lines.append(("section", "Policy Compatibility"))
            lines.append(("warning", "Configured policies without a supported backend: "
                                     + ", ".join(f"{name}={policy}" for name, policy, _suggest
                                                 in suggestions["items"])))
            lines.append(("body", "Open Packages, choose Fix incompatible policies at the "
                                  "top (or select the package and press Space), remove the "
                                  "incompatible override, then review again."))
        if diff["python"]:
            before, after = diff["python"]
            lines.append(("section", "Python Runtime"))
            lines.append(("body", "Selection: " + str(before.get("mode", "auto")).title()
                                  + " -> " + str(after.get("mode", "auto")).title()))
            if after.get("path"):
                lines.append(("body", "Path: " + after["path"]))
        plan, error = self._config_plan()
        blockers = list((plan or {}).get("blockers") or [])
        installs, _reuse, remove, _keep, notes = self._parse_install_plan(
            plan["output"] if plan else "")
        paths = (plan or {}).get("paths", {})
        changed_tools = {name for name, _before, _after in diff["policies"]}
        expected = sorted(changed_tools & paths.keys())
        if expected:
            lines.append(("section", "Expected Provider Paths"))
            lines.extend(("body", f"{name}  {self.app.RUNTIME_DATA / paths[name]}")
                         for name in expected)
        if installs:
            lines.append(("section", "Install Dependencies"))
            table = self._plain_table(
                [("Tool", 20, 5), ("Plan", 54, 3)],
                [[name, detail] for name, detail in installs], table_width)
            lines.extend(("pre", line) for line in table)
        if remove:
            lines.append(("section", "Remove"))
            lines.extend(("warning", f"{category}: {detail}")
                         for category, detail in remove)
        if error:
            lines.append(("warning", "Plan unavailable: " + error))
        if blockers:
            lines.append(("section", "Apply Blocked"))
            for blocker in blockers:
                lines.append(("warning", blocker))
        for note in notes:
            lines.append(("warning", note))
        if not any((diff["features"], diff["components"],
                    diff["policies"], diff["python"])):
            lines.append(("hint", "No configuration changes are staged."))
        return lines

    def _package_provider_label(self, name, method=None, provider=None):
        if provider is None:
            if method in ("private", "mason"):
                provider = "private"
            elif method in ("shared", "shared-refresh"):
                provider = "shared"
        if provider == "private":
            return "Private (Mason)" if name in self._deps().mason else "Private"
        if provider == "shared":
            return "Shared"
        return "Unknown"

    def _operation_full_plan(self, plan):
        output = plan.get("output") or plan.get("plan_output")
        return output or json.dumps(plan, indent=2, sort_keys=True)

    def _operation_review(self, request, title):
        while True:
            try:
                plan = renorm_manager.build_operation_plan(self.app, request)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                self._text_view(title, [("warning", "Plan unavailable: " + str(error))])
                return
            lines = lambda state, width: self._operation_lines(request, plan, width)
            blocked = (plan.get("errors") or plan.get("blockers")
                       or plan.get("blocked") or plan.get("conflicts"))
            result = self._review(title, lines, apply=not bool(blocked),
                                  full_plan=lambda _state: self._operation_full_plan(plan),
                                  dangerous=request["kind"] == "package-uninstall")
            if result is None:
                return
            value = {
                "version": renorm_manager.PLAN_VERSION,
                "kind": request["kind"],
                "request": request,
                "expect": renorm_manager.plan_digest(plan),
            }
            before = renorm_config.snapshot(self.app)
            try:
                code, _output = self._run_plan(value, title)
            except (OSError, RuntimeError, ValueError, sp.SubprocessError) as error:
                code, _output = 1, str(error)
            # Configuration-changing operations may have committed even when the
            # wrapper exits non-zero. Reload the actual disk state instead of
            # reusing a now-stale base/stage snapshot.
            try:
                if renorm_config.snapshot(self.app) != before:
                    self._reload_config()
            except (OSError, RuntimeError, ValueError) as error:
                self._set_notice("Configuration reload failed: " + str(error), "warning")
            if code == renorm_manager.PLAN_CHANGED:
                self._set_notice("The operation plan changed; review it again", "warning")
                continue
            if code == 0:
                self._refresh(initial=True)
                self._set_notice("Completed: " + title, "title")
                return
            self._refresh(initial=True)
            self._set_notice(f"{title} failed (exit {code})", "warning")
            self._show_last_output()
            return

    def _operation_lines(self, request, plan, width):
        kind = request["kind"]
        table_width = max(24, width - 8)
        lines = []
        if kind == "update":
            names = list(plan.get("refresh_private", []))
            lines.append(("section", "Refresh"))
            if names:
                table = self._plain_table(
                    [("Component", 18, 5), ("Installed", 11, 4), ("Target", 11, 4),
                     ("Reason", 38, 3)],
                    [[name, self._installed_version(name),
                      self._release_version(name), self._refresh_reason(name)]
                     for name in names], table_width)
                lines.extend(("pre", line) for line in table)
            else:
                lines.append(("hint", "No components selected."))
            if plan.get("plugins_sync"):
                lines.append(("warning", "Plugin and Mason synchronization required."))
                if plan.get("mason_selection"):
                    lines.append(("body", "Synchronized private Mason selection: "
                                          + ", ".join(plan["mason_selection"])))
                if plan.get("mason_shared"):
                    lines.append(("body", "Shared Mason providers reused: "
                                          + ", ".join(plan["mason_shared"])))
            for name in plan.get("missing_core", []):
                lines.append(("error", "Core missing: " + name))
            for issue in plan.get("provider_issues", []):
                lines.append(("warning", f"{issue['name']}: {issue['reason']} "
                                         f"(policy {issue['policy']})"))
            for message in plan.get("blocked", []):
                lines.append(("warning", "Blocked: " + message))
        elif kind == "clean":
            lines.append(("section", "Selected cleanup"))
            table = self._plain_table(
                [("Item", 30, 5), ("Category", 15, 4), ("Size", 10, 3)],
                [[Path(item["path"]).name,
                  renorm_maintenance.clean_category_label(item),
                  human_size(item["size"])]
                 for item in plan.get("items", [])], table_width)
            lines.extend(("pre", line) for line in table)
            for item in plan.get("items", []):
                if item.get("description"):
                    lines.append(("hint", f"{Path(item['path']).name}: {item['description']}"))
            for notice in plan.get("notices", []):
                lines.append(("hint", notice))
            if plan.get("blocked"):
                lines.append(("warning", "Blocked: " + plan["blocked"]))
        elif kind == "package-uninstall":
            record = plan.get("record") or {}
            lines.append(("section", "Package"))
            lines.append(("body", f"{plan.get('label')} · "
                                  f"{str(record.get('source') or 'unknown').title()} · "
                                  f"{record.get('backend') or 'unknown'} · "
                                  f"{str(record.get('ownership') or 'unknown').title()}"))
            lines.append(("body", "Version " + self._short_version(record.get("version"))))
            if record.get("path"):
                lines.append(("body", str(record["path"])))
            impact = plan.get("impact") or {}
            items = ([("Feature", item) for item in impact.get("features", [])]
                     + [("Component", item) for item in impact.get("components", [])])
            if items:
                lines.append(("section", "Availability After Removal"))
                for kind, item in items:
                    if item.get("available"):
                        detail = (f" via {item['provider']}" if item.get("provider") else "")
                        lines.append(("hint", f"{kind}: {item['name']} remains available"
                                              + detail))
                    elif item.get("available_before"):
                        lines.append(("warning", f"{kind}: {item['name']} becomes unavailable"))
                    else:
                        lines.append(("hint", f"{kind}: {item['name']} was already unavailable"))
            else:
                lines.append(("hint", "No enabled feature or component becomes unavailable."))
            if plan.get("dependents"):
                lines.append(("section", "Affected Packages"))
                lines.append(("body", ", ".join(plan["dependents"])))
            changes = plan.get("changes", {})
            planned = [f"Policy {item['name']}: {item['before'] or 'auto'} -> "
                       f"{item['after'] or 'auto'}"
                       for item in changes.get("policies", [])]
            if planned:
                lines.append(("section", "Planned Changes"))
                for line in planned:
                    lines.append(("body", line))
            removals = plan.get("remove", [])
            if removals:
                lines.append(("section", "Remove"))
                for item in removals:
                    lines.append(("warning", join(item["name"], item["kind"], item.get("ownership"))))
                    if item.get("manual"):
                        lines.append(("warning", "Explicit removal of a manual Mason installation"))
                    path = item.get("path") or item.get("link")
                    if path:
                        lines.append(("body", str(path)))
            if plan.get("plan_providers"):
                targets = {item["name"] for item in plan.get("remove", [])}
                targets |= {item["name"] for item in changes.get("policies", [])}
                targets |= set(plan.get("replacement_names") or ())
                providers = [(name, provider) for name, provider
                             in sorted(plan["plan_providers"].items())
                             if name in targets]
                if providers:
                    lines.append(("section", "Target Providers"))
                    table = self._plain_table(
                        [("Package", 24, 5), ("Provider", 16, 3)],
                        [[name, provider] for name, provider in providers], table_width)
                    lines.extend(("pre", line) for line in table)
            path = (plan.get("install_signature") or {}).get("paths", {}).get(plan.get("name"))
            if path:
                lines.append(("body", "Expected path: " + path))
            if plan.get("retained"):
                lines.append(("section", "Retention"))
                lines.append(("body", "Released: " + ", ".join(plan["retained"])))
            if plan.get("notes"):
                lines.append(("section", "Notes"))
                for note in plan["notes"]:
                    lines.append(("hint", note))
            if plan.get("conflicts"):
                lines.append(("section", "Needs Confirmation"))
                for conflict in plan["conflicts"]:
                    lines.append(("warning", "Staged change would be undone: " + conflict))
            for blocker in plan.get("blockers", []):
                lines.append(("warning", "Blocked: " + blocker))
            for error in plan.get("errors", []):
                lines.append(("error", "Cannot apply: " + error))
        elif kind == "repair":
            signature = plan.get("install_signature") or {}
            actions = signature.get("actions") or {}
            providers = signature.get("providers") or {}
            execution = signature.get("execution") or {}
            changes = {}
            for item in plan.get("items") or []:
                method = item["action"].rsplit("-", 1)[0]
                label = "Install" if item["action"].endswith("-install") else "Repair"
                changes[item["name"]] = [label, method, item.get("reason") or ""]
            for name in plan.get("refresh_private") or []:
                changes.setdefault(name, ["Repair", "private", ""])
            for name, method in actions.items():
                if name in changes:
                    continue
                label = {"private": "Install", "mason": "Install",
                         "shared-refresh": "Update", "shared": "Use Shared",
                         "manual": "Manual"}.get(method, "Install")
                changes[name] = [label, method, "Required dependency"]
            if changes:
                lines.append(("section", "Changes"))
                table = self._plain_table(
                    [("Package", 22, 5), ("Change", 12, 4),
                     ("Provider", 18, 4), ("Reason", 32, 3)],
                    [[name, label, self._package_provider_label(
                        name, method, providers.get(name)), reason]
                     for name, (label, method, reason) in sorted(changes.items())],
                    table_width)
                lines.extend(("pre", line) for line in table)
            else:
                lines.append(("hint", "No package changes are needed."))
            removals = [("Private", name) for name in execution.get("prune_private") or []]
            removals += [("Mason", name) for name in execution.get("prune_mason") or []]
            if removals:
                lines.append(("section", "Remove"))
                lines.extend(("warning", f"{kind}: {name}") for kind, name in removals)
            links = (signature.get("deployment") or {}).get("links") or {}
            if links:
                lines.append(("section", "Application Links"))
                for path, change in sorted(links.items()):
                    lines.append(("warning", f"{path} -> {change[-1]}"))
            if plan.get("conflicts"):
                lines.append(("section", "Needs Confirmation"))
                lines.extend(("warning", "Staged change would be undone: " + conflict)
                             for conflict in plan["conflicts"])
            for blocker in plan.get("blockers", []):
                lines.append(("warning", "Blocked: " + blocker))
            for error in plan.get("errors", []):
                lines.append(("error", "Cannot apply: " + error))
        return lines

    def _run_plan(self, value, title):
        path = renorm_manager.write_plan(self.app, value)
        try:
            argv = renorm_manager.renorm_argv(self.app, "_manager-run", str(path))
            return self._system(argv, title, concise=value["kind"] == "config")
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
            if not concise and sys.stdin.isatty():
                try:
                    input("Press Enter to return to RenormTerm Manager…")
                except (EOFError, KeyboardInterrupt):
                    pass
            self.last_output = {"title": title, "code": code,
                                "lines": "".join(output).splitlines()}
            return code, "".join(output)
        finally:
            curses.reset_prog_mode()
            self._screen.clear()
            self._screen.refresh()
            if self._mouse_input:
                self._mouse_input.enable(True)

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
            key = self._get_key()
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
                    _, mx, my, _, event = self._get_mouse()
                except curses.error:
                    continue
                if event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    for x1, x2, y, index in hitboxes:
                        if y == my and x1 <= mx <= x2:
                            selected = index
                            if event & curses.BUTTON1_CLICKED:
                                return options[selected][0]
                            break

    def _review(self, title, lines, apply=True,
                full_plan=None, dangerous=False):
        state = False
        scroll = 0
        selected = 0 if not apply else 1
        while True:
            applicable = apply(state) if callable(apply) else apply
            if not applicable:
                selected = 0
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
            rule_y = height - 2
            room = max(1, rule_y - body_start)
            scroll = max(0, min(scroll, max(0, len(body) - room)))
            for index, (line, role) in enumerate(body[scroll:scroll + room]):
                self._put(body_start + index, 2, line, role)
            self._line(rule_y, 0, width)
            labels = ([("apply", "Apply"), ("cancel", "Cancel")] if applicable
                      else [("cancel", "Close")])
            x = 2
            hitboxes = []
            for index, (value, label) in enumerate(labels):
                text = ("[" + label + "]") if index == selected else (" " + label + " ")
                role = ("selected_warning" if index == selected else "error") if (
                    dangerous and value == "apply") else ("selected" if index == selected else "body")
                self._put(height - 1, x, text, role)
                hitboxes.append((x, x + display_width(text), height - 1, index))
                x += display_width(text) + 2
            hints = "←→ Select   Enter Confirm   Esc Cancel"
            if full_plan:
                hints += "   v Full plan"
            self._put(height - 1, min(width - display_width(hints) - 2, max(x + 2, 30)),
                      clip(hints, width - 3), "hint")
            self._screen.refresh()
            key = self._get_key()
            if key in ("\x1b", ESCAPE, "\x03", "q"):
                return None
            if key in ("\n", "\r", curses.KEY_ENTER):
                if labels[selected][0] == "apply":
                    return True
                return None
            if key == "v" and full_plan:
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
                    _, mx, my, _, event = self._get_mouse()
                except curses.error:
                    continue
                if delta := wheel_delta(event):
                    scroll += delta
                elif event & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    for x1, x2, y, index in hitboxes:
                        if y == my and x1 <= mx <= x2:
                            selected = index
                            if event & curses.BUTTON1_CLICKED:
                                if labels[selected][0] == "apply":
                                    return True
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
            key = self._get_key()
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
                    _, _mx, _my, _, event = self._get_mouse()
                except curses.error:
                    continue
                scroll += wheel_delta(event)

    def _help(self):
        lines = [
            ("title", "RenormTerm Manager keys"),
            ("body", "1–4       switch primary page"),
            ("body", "↑↓ / jk   move selection"),
            ("body", "Enter     enter content, or activate the selected item"),
            ("body", "Space     toggle selection or staged feature"),
            ("body", "a         review staged changes or selected maintenance work"),
            ("body", "i         show details for the selected item"),
            ("body", "r         reload configuration and dependency state"),
            ("body", "Tab       next secondary tab (content only)"),
            ("body", "Shift-Tab previous secondary tab (content only)"),
            ("body", "/         search packages or the current list"),
            ("body", "s         cycle the package status filter"),
            ("body", "o         show output from the last operation"),
            ("body", "Esc       back one level; content returns to primary navigation"),
            ("body", "q         close Manager"),
            ("section", "Packages"),
            ("body", "p         change Shared / Private policy"),
            ("body", "u / d     review an explicit package uninstall"),
            ("hint", "Outside the Packages content area, j and k keep their normal "
                     "navigation meaning. Targets, ownership, paths and running state are "
                     "rechecked before execution."),
        ]
        self._text_view("Help", lines)
