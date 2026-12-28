"""Offline integration tests with a private XDG home and a local Git remote."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/nvim"
RUNTIME = Path(os.environ.get("RENORM_DATA", Path.home() / ".local/share/renormterm/runtime"))


class Editor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rt-extensions-", dir="/private/tmp" if sys.platform == "darwin" else "/var/tmp")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.editor = self.base / "config/renormterm/editor"
        self.data = self.base / "data/renormterm/editor"
        self.env = {key: value for key, value in os.environ.items() if not key.startswith(("RENORM_", "NVIM_", "XDG_"))}
        for key in ("CONFIG", "DATA", "STATE", "CACHE"):
            self.env["XDG_" + key + "_HOME"] = str(self.base / key.lower())
        self.env.update(HOME=str(self.base), RENORM_DATA=str(RUNTIME), RENORM_ROOT=str(ROOT),
                        NVIM_APPNAME="renormterm/nvim", NVIM_LOG_FILE=str(self.base / "nvim.log"),
                        GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1")

    def run_cmd(self, *cmd):
        result = subprocess.run(cmd, cwd=self.base, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result.stdout.strip()

    def nvim(self, script=""):
        (self.base / "test.lua").write_text('assert(vim.v.errmsg == "", vim.v.errmsg)\n'
            'assert(vim.fn.exists(":IdeFiles") == 2 and Snacks)\n' + script)
        self.run_cmd("nvim", "--headless", "-i", "NONE", "-n", "-u", CONFIG / "init.lua", "-c",
                     '''lua local ok,e=xpcall(dofile,debug.traceback,"test.lua"); if not ok then
                     io.stderr:write(e,"\\n"); vim.cmd.cquit() end''', "-c", "qa!")

    def test_starter_retry(self):
        # Interrupt both the config copy and the offline seed, then relaunch.
        for failure in ("copy", "seed"):
            self.run_cmd("nvim", "--clean", "--headless", "-i", "NONE", "-c", '''
              lua vim.env.RENORM_CONFIG = vim.env.RENORM_ROOT.."/config/nvim"
              local personal = dofile(vim.env.RENORM_CONFIG.."/lua/renorm/personal.lua")
              if "%s" == "copy" then
                local copy = vim.uv.fs_copyfile
                vim.uv.fs_copyfile = function(src, ...)
                  if src:match("plugins.lua$") then error("interrupted") end
                  return copy(src, ...)
                end
              else
                vim.system = function() error("interrupted") end
              end
              local ok, err = pcall(personal.prepare)
              if ok or not tostring(err):find("interrupted") then vim.cmd.cquit() end
            ''' % failure, "-c", "qa!")
            for path in (self.editor, self.data):
                self.assertFalse(path.exists())
                self.assertFalse(list(path.parent.glob(".editor-*")))
        self.nvim()
        self.assertEqual({p.name for p in self.editor.iterdir()},
                         {"init.lua", "plugins.lua", "tools.lua", "lazy-lock.json"})
        (self.editor / "plugins.lua").unlink()
        self.nvim()
        self.assertFalse((self.editor / "plugins.lua").exists())

    def test_starter_cannot_replace_empty_checkout(self):
        self.run_cmd("nvim", "--clean", "--headless", "-i", "NONE", "-c", '''
            lua vim.env.RENORM_CONFIG = vim.env.RENORM_ROOT.."/config/nvim"
            local copy = vim.uv.fs_copyfile
            vim.uv.fs_copyfile = function(src, ...)
              if src:match("plugins.lua$") then
                vim.fn.mkdir(vim.fs.dirname(vim.fn.stdpath("config")).."/editor", "p", 448)
              end
              return copy(src, ...)
            end
            dofile(vim.env.RENORM_CONFIG.."/lua/renorm/personal.lua").prepare()
        ''', "-c", "qa!")
        self.nvim()
        self.assertEqual(list(self.editor.iterdir()), [])

    def test_repair_preserves_unsaved_edits(self):
        self.nvim()
        entry = self.editor / "init.lua"
        entry.write_text("bad lua !")
        self.nvim('''
          local personal = require("renorm.personal")
          assert(vim.fn.execute("messages"):find("Personal configuration", 1, true))
          vim.cmd.edit("draft.txt")
          local buf = vim.api.nvim_get_current_buf()
          vim.api.nvim_set_current_line("unsaved")
          assert(personal.open("file") == 1)
          assert(vim.fn.expand("%:t") == "init.lua")
          vim.api.nvim_set_current_line("vim.g.repaired = true")
          vim.api.nvim_set_current_buf(buf)
          assert(vim.api.nvim_get_current_line() == "unsaved" and vim.bo.modified)
          assert(personal.open("file") == 1)
          assert(vim.bo.modified and vim.api.nvim_get_current_line() == "vim.g.repaired = true")
          vim.cmd.write()
        ''')
        self.nvim("assert(vim.g.repaired)")

    def test_disabled_declarations(self):
        self.nvim()
        (self.editor / "lua").mkdir()
        (self.editor / "lua/disabled.lua").write_text('error("disabled import evaluated")')
        (self.editor / "plugins.lua").write_text('''return {
          {"folke/snacks.nvim", enabled=false},
          {"fake/parent", cond=false, dependencies={"folke/which-key.nvim"}},
          {"fake/group", enabled=false, specs={{import="disabled"}}},
          {import="disabled", enabled=false},
          {url="https://github.com/folke/snacks.nvim.git", name="alias", cond=false},
          {"nvim-mini/mini.pairs"}, {"nvim-mini/mini.pairs", enabled=false},
          {"fake/active", virtual=true, dependencies={{"folke/which-key.nvim", enabled=false}}},
        }''')
        self.nvim('''
          local plugins = require("lazy.core.config").plugins
          assert(vim.g.lazy_did_setup and plugins.active)
          assert(not plugins["snacks.nvim"] and not plugins["which-key.nvim"] and not plugins["mini.pairs"])
          assert(not vim.fn.execute("messages"):find("Missing personal plugins",1,true))
        ''')

    def test_conflicts(self):
        self.nvim()
        (self.editor / "lua").mkdir()
        (self.editor / "lua/good.lua").write_text("vim.g.calls=(vim.g.calls or 0)+1; return {}")
        (self.editor / "plugins.lua").write_text('return {{import="good"}}')
        self.nvim('assert(vim.g.calls == 1 and vim.g.lazy_did_setup)')
        (self.editor / "lua/example.lua").write_text('return {"folke/which-key.nvim"}')
        (self.base / "alias").symlink_to(RUNTIME / "lazy/snacks.nvim")
        for spec, message in [
            ('"folke/which-key.nvim"', "which-key.nvim"),
            ('{"foo/extra",dependencies={{"foo/nested",specs={"folke/which-key.nvim"}}}}', "nested"),
            ('{import="example"}', "example"),
            ('{url="https://github.com/folke/snacks.nvim.git",name="alias"}', "snacks.nvim"),
            ('{dir="alias"}', "Core path conflict"),
            ('{"foo/other",name="../escape"}', "Invalid plugin name"),
        ]:
            with self.subTest(spec=spec):
                text = 'return {' + spec + '}'
                (self.editor / "plugins.lua").write_text(text)
                self.nvim('assert(vim.fn.execute("messages"):find("' + message + '",1,true)); '
                          'assert(not vim.g.lazy_did_setup and vim.o.number)')
                self.assertEqual((self.editor / "plugins.lua").read_text(), text)

    def test_linked_paths(self):
        self.nvim()
        lock = self.editor / "lazy-lock.json"
        saved = lock.read_bytes()
        lock.unlink()
        lock.symlink_to(CONFIG / "lazy-lock.json")
        self.nvim('assert(not vim.g.lazy_did_setup and vim.fn.execute("messages"):find("Unsafe plugin lock",1,true))')
        lock.unlink()
        lock.write_bytes(saved)
        (self.data / "mason").symlink_to(RUNTIME / "mason")
        self.nvim('assert(vim.fn.exists(":Mason") == 0 and not vim.g.lazy_did_setup)')

    def test_core_upgrade_uses_release_commit(self):
        # Neither the installed revision nor the latest remote commit is the target.
        remote = self.base / "demo"
        self.run_cmd("git", "init", "-qb", "main", remote)
        for version in (1, 2, 3):
            self.run_cmd("git", "-C", remote, "-c", "user.name=test", "-c", "user.email=test@example.org",
                         "commit", "--allow-empty", "-qm", str(version))
        target = self.run_cmd("git", "-C", remote, "rev-parse", "HEAD~1")
        self.run_cmd("git", "clone", "-q", remote.as_uri(), "lazy/demo")
        self.run_cmd("git", "-C", "lazy/demo", "checkout", "-q", "--detach", "HEAD~2")
        self.env.update(RELEASE_COMMIT=target, DEMO_URL=remote.as_uri(), RENORM_MASON_TARGETS="{}")
        (self.base / "upgrade.lua").write_text(r"""
          vim.o.loadplugins = true
          vim.opt.rtp:prepend(vim.env.RENORM_DATA .. "/lazy/lazy.nvim")
          vim.opt.rtp:prepend(vim.env.RENORM_ROOT .. "/config/nvim")
          vim.env.RENORM_DATA = vim.uv.cwd()
          local pin = { branch = "main", commit = vim.env.RELEASE_COMMIT }
          package.loaded["renorm.plugins"] = { lock = { demo = pin } }
          local function task() return { wait = function() return true end } end
          package.loaded["nvim-treesitter"] = { install = task, update = task }
          require("lazy").setup({
            root = vim.uv.cwd() .. "/lazy", lockfile = vim.uv.cwd() .. "/scratch.json",
            spec = { { url = vim.env.DEMO_URL, name = "demo", branch = pin.branch, commit = pin.commit } },
            install = { missing = false }, change_detection = { enabled = false },
          })
          require("renorm.bootstrap").sync(true)
        """)
        self.run_cmd("nvim", "--headless", "-i", "NONE", "-n", "-u", "NONE", "-c",
                     r"""lua local ok,e=pcall(dofile,"upgrade.lua"); if not ok then
                     io.stderr:write(e,"\n"); vim.cmd.cquit() end""", "-c", "qa!")
        self.assertEqual(self.run_cmd("git", "-C", "lazy/demo", "rev-parse", "HEAD"), target)

    def test_completion_menu(self):
        # Run in the event loop so lazy loading, rendering and keymaps all run.
        (self.base / "words.txt").write_text("renormCompletionTest\n\n")
        (self.base / "complete.lua").write_text(r"""
          local api = vim.api
          local function fail(reason)
            io.stderr:write(reason, "\n", vim.fn.execute("messages"), "\n")
            vim.cmd.cquit()
          end
          local accepting = false
          local function check()
            if vim.v.errmsg ~= "" then return fail(vim.v.errmsg) end
            local cmp = package.loaded["blink.cmp"]
            if accepting then
              if api.nvim_get_current_line() == "renormCompletionTest" and not cmp.is_menu_visible() then
                vim.cmd("qa!")
                return
              end
            elseif type(cmp) == "table" and cmp.is_menu_visible() then
              local first = cmp.get_items()[1]
              if first and first.label == "renormCompletionTest" then
                accepting = true
                api.nvim_input("<C-y>")
              end
            end
            vim.defer_fn(check, 25)
          end
          api.nvim_create_autocmd("VimEnter", { once = true, callback = function()
            api.nvim_win_set_cursor(0, { 2, 0 })
            api.nvim_input("irenormC")
            vim.defer_fn(check, 25)
            vim.defer_fn(function() fail(accepting and "Item not accepted" or "Menu did not render") end, 5000)
          end })
        """)
        self.run_cmd("nvim", "--headless", "-i", "NONE", "-n", "-u", CONFIG / "init.lua",
                     "words.txt", "-c", "luafile complete.lua")

    def test_plugins(self):
        def snapshot():
            return {p: p.lstat().st_mtime_ns for d in (RUNTIME / "lazy", CONFIG) for p in d.rglob("*")}

        before = snapshot()
        self.nvim('dofile(vim.env.RENORM_ROOT.."/tests/editor-arrows.lua")')
        specs = self.editor / "plugins.lua"
        starter = specs.read_text()
        lock = self.editor / "lazy-lock.json"
        original = lock.read_text()
        specs.write_text(starter.replace('"nvim-mini/mini.pairs",', '"nvim-mini/mini.pairs", enabled=false,'))
        self.nvim('vim.cmd("doautocmd InsertEnter"); assert(not MiniPairs and package.loaded["blink.cmp"])')
        self.run_cmd("git", "init", "-qb", "main", "remote")
        remote = self.base / "remote"
        (remote / "plugin").mkdir()
        for number in (1, 2):
            (remote / "plugin/demo.lua").write_text(f"vim.g.demo = {number}\n")
            self.run_cmd("git", "-C", remote, "add", ".")
            self.run_cmd("git", "-C", remote, "-c", "user.name=test", "-c", "user.email=test@example.org",
                         "commit", "-qm", str(number))
            if number == 1:
                specs.write_text('return {{url="' + remote.as_uri() + '",name="demo",branch="main"}}')
                self.nvim('assert(not vim.g.demo and not package.loaded["blink.cmp"]); '
                          'assert(not require("lazy.core.config").plugins["lazy.nvim"])')
                self.assertFalse((self.data / "lazy/demo").exists())
                self.nvim('require("lazy").install({wait=true,show=false})')
                self.nvim('assert(vim.g.demo == 1); vim.cmd("doautocmd InsertEnter"); assert(not MiniPairs)')
                pin = lock.read_text()
                self.assertEqual(list(json.loads(pin)), ["demo"])
        self.nvim('require("lazy").update({wait=true,show=false})')
        self.nvim('assert(vim.g.demo == 2)')
        lock.write_text(pin)
        restore = 'vim.fn.confirm = function() return 1 end; vim.cmd.EditorRestorePlugins()'
        self.nvim(restore)
        self.assertEqual(lock.read_text(), pin)
        self.nvim('assert(vim.g.demo == 1)')
        shutil.rmtree(self.data / "lazy/demo")
        remote.rename(self.base / "offline")
        self.nvim(restore + '; assert(vim.fn.execute("messages"):find("Could not restore demo",1,true))')
        self.assertEqual(lock.read_text(), pin)
        (self.base / "offline").rename(remote)
        self.nvim(restore)
        self.nvim('vim.fn.confirm = function() error("already restored") end; vim.cmd.EditorRestorePlugins()')
        self.nvim('assert(vim.g.demo == 1)')
        specs.write_text(starter)
        lock.write_text(original)
        self.nvim('require("lazy").clean({wait=true,show=false}); vim.cmd("doautocmd InsertEnter"); assert(MiniPairs)')
        self.assertFalse((self.data / "lazy/demo").exists())
        self.assertEqual(before, snapshot())

    def manager(self, choice, accept=True):
        commands = '''
          vim.fn.confirm = function(message)
            vim.fn.writefile(vim.split(message,"\\n"), "review.txt")
            return %d
          end
          if vim.g.renorm_personal_restore == "EditorRestoreTools" then
            local reg = require("mason-registry")
            reg.sources = require("mason-registry.sources"):new(vim.fn.stdpath("cache") .. "/fixture")
            reg.sources:append("lua:transfer")
            package.preload.transfer = function() return {"server", "utility"} end
            for _, name in ipairs({"server", "utility"}) do
              package.preload[name] = function()
                local cmd = 'curl -fsS --max-time 3 "$TEST_SERVER/' .. name .. '" -o ' .. name .. ' && chmod +x ' .. name
                return {name=name, description=name, homepage="local", languages={}, licenses={}, categories={},
                  source={id="pkg:generic/"..name.."@1.0",build={run=cmd}}, bin={[name]=name}}
              end
            end
          end
        ''' % (1 if accept else 2)
        if choice == "file":
            commands = '''
              if vim.g.executed or vim.fn.expand("%:t") ~= "init.lua" then vim.cmd.cquit() end
              vim.api.nvim_buf_set_lines(0,0,-1,false,{"vim.g.repaired = true"})
              vim.cmd.write()
            '''
        (self.base / "transfer.lua").write_text(commands)
        return self.run_cmd(sys.executable, "-IB", ROOT / "tests/editor-manager.py", choice)

    def test_manager_repairs_without_loading_personal_code(self):
        self.editor.mkdir(mode=0o700, parents=True)
        (self.editor / "init.lua").write_text('vim.g.executed = true; error("broken")')
        self.manager("file")
        self.nvim("assert(vim.g.repaired)")
        self.assertFalse((self.editor / "plugins.lua").exists())

    def test_manager_reports_broken_declarations_separately(self):
        self.editor.mkdir(mode=0o700, parents=True)
        (self.editor / "init.lua").write_text('error("broken")')
        (self.editor / "plugins.lua").write_text('return { "folke/snacks.nvim" }')
        self.assertIn("Restore failed", self.manager("EditorRestorePlugins"))
        self.assertIn("Nothing to restore", self.manager("EditorRestoreTools"))
        (self.editor / "tools.lua").write_text('not valid lua')
        self.assertIn("Restore failed", self.manager("EditorRestoreTools"))
        (self.editor / "plugins.lua").write_text('return {}')
        self.assertIn("Nothing to restore", self.manager("EditorRestorePlugins"))

    def test_personal_transfer(self):
        # Only the four tracked configuration files cross to the second HOME.
        repo = self.base / "original"
        remote = self.base / "remote"
        for directory in (repo, remote):
            self.run_cmd("git", "init", "-qb", "main", directory)

        def commit(directory):
            self.run_cmd("git", "-C", directory, "add", ".")
            self.run_cmd("git", "-C", directory, "-c", "user.name=test", "-c", "user.email=test@localhost",
                         "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
            return self.run_cmd("git", "-C", directory, "rev-parse", "HEAD")

        (remote / "plugin").mkdir()
        (remote / "plugin/demo.lua").write_text("vim.g.transferred = true")
        revision = commit(remote)
        pins = {name: {"branch": "main", "commit": revision} for name in ("demo", "second")}
        files = {
            "init.lua": 'vim.opt.number = true\nvim.keymap.set("n", "gX", "gg")\n',
            "plugins.lua": '''return {
              {"test/demo",branch="main"}, {"test/second",branch="main"}, {"test/unlocked"}
            }''',
            "lazy-lock.json": json.dumps(pins),
            "tools.lua": '''return {
              server={lsp="transfer_server", config={filetypes={"c"},root_markers={".project"}}},
              utility={}, missing={requires={"absent_fixture_command"}}, pyright={managed=true}
            }''',
        }
        for name, value in files.items():
            (repo / name).write_text(value)
        commit(repo)
        (repo / ".secret").write_text("excluded")
        (repo / ".history").touch()
        (repo / "cache").mkdir()
        self.run_cmd("git", "clone", "-q", "--no-local", repo, self.editor)
        self.editor.chmod(0o770)
        self.assertIn("permissions", self.manager("EditorRestorePlugins"))
        self.editor.chmod(0o700)
        settings = self.editor.parent / "settings.json"
        saved = '{"version":1,"tree_hidden":true}'
        settings.write_text(saved)
        (self.base / ".lazy.lua").write_text('error("project executed")')
        self.env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="url." + remote.as_uri() + ".insteadOf",
                        GIT_CONFIG_VALUE_0="https://github.com/test/demo.git",
                        GIT_CONFIG_KEY_1="url." + (self.base/"offline").as_uri() + ".insteadOf",
                        GIT_CONFIG_VALUE_1="https://github.com/test/second.git")
        plugins = "EditorRestorePlugins"
        self.assertIn("cancelled", self.manager(plugins, False))
        self.assertFalse((self.data / "lazy/demo").exists())
        self.assertIn("Restored 1 · Skipped 1 · Failed 1", self.manager(plugins))
        self.assertEqual((self.editor / "lazy-lock.json").read_text(), files["lazy-lock.json"])
        (self.base/"offline").symlink_to(remote)
        self.assertIn("Restored 1 · Skipped 2 · Failed 0", self.manager(plugins))
        self.assertFalse((self.data / "lazy/unlocked").exists())
        self.assertIn("Nothing to restore", self.manager(plugins))
        self.restore_language_tools()
        self.assertEqual(settings.read_text(), saved)
        self.assertEqual({f.name: f.read_text() for f in self.editor.iterdir() if f.name != ".git"}, files)
        self.assertFalse(self.run_cmd("git", "-C", self.editor, "status", "--porcelain"))
        (self.base / ".lazy.lua").unlink()
        (self.base / ".project").touch()
        (self.base / "file.c").write_text("int main(void) { return unknown_identifier; }\n")
        self.nvim('''
          assert(vim.g.transferred and vim.wo.number and vim.fn.maparg("gX","n")=="gg")
          vim.cmd.edit("file.c")
          assert(vim.wait(6000,function()
            return vim.lsp.get_clients({bufnr=0, name="transfer_server"})[1] ~= nil
          end),vim.fn.execute("messages"))
          if vim.env.TEST_CLANGD then
            assert(vim.wait(8000,function()
              for _,d in ipairs(vim.diagnostic.get(0)) do
                if d.message:find("unknown_identifier",1,true) then return true end
              end
            end), vim.inspect(vim.diagnostic.get(0)))
          end
        ''')

    def restore_language_tools(self):
        from functools import partial
        from http.server import HTTPServer, SimpleHTTPRequestHandler
        from threading import Thread

        site = self.base / "packages"
        site.mkdir()
        clangd = shutil.which("clangd")
        if clangd:
            self.env["TEST_CLANGD"] = clangd
            (site / "server").write_text('#!/bin/sh\nexec "$TEST_CLANGD" "$@"\n')
        else:
            shutil.copyfile(ROOT / "tests/editor-lsp.py", site / "server")
        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass  # The test intentionally returns a 404 before retry.

        handler = partial(Handler, directory=str(site))
        self.env["NO_PROXY"] = self.env["no_proxy"] = "127.0.0.1"
        with HTTPServer(("127.0.0.1", 0), handler) as server:
            self.env["TEST_SERVER"] = "http://127.0.0.1:%d" % server.server_port
            worker = Thread(target=server.serve_forever, daemon=True)
            try:
                worker.start()
                tools = "EditorRestoreTools"
                self.assertIn("cancelled", self.manager(tools, False))
                review = (self.base / "review.txt").read_text()
                self.assertIn("missing absent_fixture_command", review)
                self.assertIn("managed by Manager", review)
                self.assertFalse((self.data / "mason/packages/server").exists())
                self.assertIn("Restored 1 · Skipped 2 · Failed 1", self.manager(tools))
                receipt = self.data / "mason/packages/server/mason-receipt.json"
                stamp = receipt.stat().st_mtime_ns
                (site / "utility").write_text("#!/bin/sh\nexit 0\n")
                self.assertIn("Restored 1 · Skipped 3 · Failed 0", self.manager(tools))
                self.assertEqual(receipt.stat().st_mtime_ns, stamp)
                self.assertIn("Nothing to restore", self.manager(tools))
            finally:
                if worker.is_alive():
                    server.shutdown()
                    worker.join(3)

    def test_workspace(self):
        self.nvim()
        self.env.update(RENORM_WORKSPACE="test", RENORM_PROJECT_ROOT=str(self.base),
                        RENORM_STATE=str(self.base / "state"), SHELL="/bin/bash")
        self.run_cmd(sys.executable, "-m", "venv", "--without-pip", "venv")
        (self.editor / "plugins.lua").write_text("return {}")
        (self.editor / "tools.lua").write_text("return {}")
        (self.base / "example.md").write_text("# Heading\n")
        self.nvim('''
          vim.cmd.edit("example.md")
          assert(require("renorm.preview").allowed("example.md", "markdown"))
          assert(package.loaded["render-markdown"] and not package.loaded.lint)
          require("renorm.keys").run("format")
          assert(vim.fn.execute("messages"):find("No formatter configured",1,true))
          vim.cmd.edit("example.py")
          local selector = assert(package.loaded["venv-selector"])
          local expected = vim.uv.cwd() .. "/venv"
          selector.activate_from_path(expected .. "/bin/python", "venv")
          assert(selector.venv() == expected, vim.inspect(selector.venv()))
          vim.env.VIRTUAL_ENV = nil
          require("renorm.terminals").action("terminal")
          local job = assert(vim.b.terminal_job_id)
          vim.fn.chansend(job, 'echo "$VIRTUAL_ENV" > result; exit\\n')
          assert(vim.fn.jobwait({job}, 4000)[1] == 0, "terminal did not exit successfully")
          assert(vim.fn.readfile("result")[1] == expected, vim.inspect({expected, vim.fn.readfile("result")}))
        ''')
        (self.editor / "plugins.lua").write_text('''return {{dir=vim.uv.cwd(), name="custom",
          config=function() vim.api.nvim_create_user_command("EditorFormat",function() vim.g.formatted=true end,{}) end}}''')
        self.nvim('vim.cmd.edit("example.md"); require("renorm.keys").run("format"); assert(vim.g.formatted)')

    def test_tree_preferences(self):
        self.editor.parent.mkdir(parents=True)
        self.env["RENORM_PROJECT_ROOT"] = str(self.base / "project")
        project = self.base / "project"
        project.mkdir()
        for name in ("a.txt", "b.txt", ".hidden"):
            (project / name).touch()
        (self.editor.parent / "settings.json").write_text(json.dumps(dict(
            version=1, tree_follow=True, tree_hidden=True, tree_ignored=False, hint_delay=0)))
        self.nvim('''
          local root = vim.env.RENORM_PROJECT_ROOT
          local files = require("renorm.files")
          assert(require("renorm.settings").hint_delay() == 0)
          local win = vim.api.nvim_get_current_win()
          vim.cmd.edit(root .. "/b.txt")
          files.restore({cwd=root, selected=root.."/a.txt"})
          local function picker() return Snacks.picker.get({source="explorer"})[1] end
          local function selected(path)
            assert(vim.wait(1800, function()
              local item = picker() and picker():current()
              return item and item.file == root .. "/" .. path
            end, 20), vim.inspect(files.snapshot()))
            vim.wait(100)
            assert(picker():current().file == root.."/"..path, vim.inspect(files.snapshot()))
            assert(vim.api.nvim_get_current_win() == win and picker():cwd() == root)
          end
          selected("b.txt")
          assert(picker().opts.hidden and not picker().opts.ignored)
          vim.cmd.edit(root .. "/a.txt")
          selected("a.txt")
          vim.cmd.edit(vim.uv.cwd() .. "/test.lua")
          selected("a.txt")
          picker():action("toggle_hidden")
          assert(not picker().opts.hidden)
          local path = require("renorm.settings").path()
          assert(vim.json.decode(vim.fn.readfile(path)[1]).tree_hidden)
          vim.fn.writefile({'{"version":1,"tree_follow":false,"tree_ignored":true}'},path)
          assert(not picker().opts.ignored)
          files.close_sidebar()
          vim.wait(120)
          files.restore({cwd=root, selected=root.."/a.txt"})
          selected("a.txt")
          vim.cmd.edit(root .. "/b.txt")
          selected("a.txt")
          assert(not picker().opts.hidden and picker().opts.ignored)
          files.close_sidebar()
        ''')

    def test_private_mason_targets(self):
        # Do not contact the registry or install anything into the host runtime.
        self.nvim("""
          local installs = {}
          package.loaded.mason = {setup = function(opts) assert(opts.PATH == "skip") end}
          package.loaded["mason-registry"] = {
            refresh = function(done) done(true) end,
            get_package = function(name)
              return {install = function(_, opts, done)
                installs[name] = opts
                done(true)
              end}
            end,
          }
          vim.env.RENORM_DATA = vim.uv.cwd()
          vim.env.RENORM_MASON_TARGETS = vim.json.encode({new="latest", repair="1.2", tinymist="v0.15.14"})
          require("renorm.bootstrap").sync_mason()
          assert(vim.deep_equal(installs, {new={}, repair={version="1.2"}, tinymist={version="v0.15.14"}}))
        """)

    def test_live_language_services(self):
        self.nvim()
        server = self.base / "server"
        shutil.copyfile(ROOT / "tests/editor-lsp.py", server)
        server.chmod(0o700)
        tools = {k: dict(available=True, command=str(server)) for k in ("pyright", "ruff", "tinymist")}
        tools["markdownlint-cli2"] = dict(available=True, command="/usr/bin/true")
        initial = {"python": {"lsp": False, "linter": False}, "typst": {"lsp": False},
                   "markdown": {"linter": False}}
        plan = dict(schema=6, tools=tools, commands={}, aliases={}, features={"typst_preview": True},
                    configured_features={"typst_preview": True}, reasons={}, components=initial,
                    configured_components=initial)
        self.env["RENORM_PLAN"] = str(self.base / "plan.json")
        (self.base / "plan.json").write_text(json.dumps(plan))
        self.env["RENORM_EDITOR_COMPONENTS"] = json.dumps(dict(initial, python={"lsp": True, "linter": False}))
        (self.base / "pyproject.toml").touch()
        (self.base / "hot.lua").write_text('''
          local tools = require("renorm.tools")
          local preview = require("renorm.preview")
          local function clients(server) return vim.lsp.get_clients({ name = server }) end
          local function wait(server, count)
            assert(vim.wait(2500, function() return #clients(server) == count end),
              server .. " expected " .. count .. " clients: " .. vim.fn.execute("messages"))
          end
          local function apply(python, ruff, typst, lint)
            local value = { python = { lsp = python, linter = ruff }, typst = { lsp = typst },
              markdown = { linter = lint } }
            assert(tools.apply_languages(vim.json.encode(value)) == 1)
          end
          vim.cmd.edit("draft.py")
          vim.api.nvim_buf_set_lines(0, 0, -1, false, { "unsaved" })
          local draft = vim.api.nvim_get_current_buf()
          wait("pyright", 1)
          apply(false, true, false, false)
          wait("pyright", 0)
          wait("ruff", 1)
          apply(true, false, false, false)
          wait("pyright", 1)
          wait("ruff", 0)
          assert(vim.bo[draft].modified and vim.api.nvim_buf_get_lines(draft,0,1,false)[1] == "unsaved")
          vim.cmd.edit("check.md")
          local lint = require("lint")
          local runs = 0
          lint.try_lint = function() runs = runs + 1 end
          local function save() vim.api.nvim_exec_autocmds("BufWritePost", {buffer=0}) end
          save()
          assert(runs == 0)
          apply(true, false, false, true)
          save()
          assert(runs == 1)
          apply(true, false, false, false)
          save()
          assert(runs == 1)
          vim.cmd.edit("preview.typ")
          apply(true, false, true, false)
          wait("tinymist", 1)
          local id = clients("tinymist")[1].id
          local active = true
          preview.requires_tinymist = function() return active end
          apply(true, false, false, false)
          preview.release_service()
          assert(clients("tinymist")[1].id == id)
          apply(true, false, true, false)
          active = false
          preview.release_service()
          assert(clients("tinymist")[1].id == id)
          active = true
          apply(false, false, false, false)
          active = false
          preview.release_service()
          wait("tinymist", 0)
          assert(not vim.lsp.is_enabled("tinymist") and vim.bo.filetype == "typst")
          assert(preview.allowed("preview.typ", "live"))
          assert(require("renorm.personal").open("plugins") == 1)
          assert(require("renorm.personal").open("tools") == 1)
          assert(require("renorm.personal").open("lazy") == 1)
        ''')
        self.run_cmd("nvim", "--headless", "-i", "NONE", "-n", "-u", CONFIG / "init.lua", "-c", '''
          lua vim.api.nvim_create_autocmd("VimEnter", { once=true, callback=function()
            vim.schedule(function()
              local ok, e = xpcall(dofile, debug.traceback, "hot.lua")
              if not ok then io.stderr:write(e, "\\n"); vim.cmd.cquit() end
              vim.cmd("qa!")
            end)
          end })
        ''')

    def test_managed(self):
        self.nvim()
        self.env["RENORM_PLAN"] = str(self.base / "plan.json")
        plan = dict(schema=6, tools={}, commands={}, aliases={}, features={"typst_preview": True},
                    configured_features={"typst_preview": True}, reasons={}, components={}, configured_components={})
        server = self.base / "server"
        shutil.copyfile(ROOT / "tests/editor-lsp.py", server)
        server.chmod(0o700)
        for name in ("ruff", "tinymist", "markdownlint-cli2", "chktex", "pyright"):
            plan["tools"][name] = dict(available=True, command=str(server))
        plan["aliases"]["pyright-langserver"] = dict(entry=str(server))
        plan["tools"]["pyright"]["command"] = "/invalid/non-server"
        for name in ("tinymist", "pyright"):
            public = self.base / "config" / name / "settings.json"
            public.parent.mkdir()
            public.write_text('{"formatterMode":"unsafe","python":{"analysis":{"test":"unsafe"}}}')
        components = dict(python=dict(lsp=True, formatter=False, linter=False), markdown=dict(linter=True),
                          latex=dict(linter=True), typst=dict(lsp=False))
        plan.update(components=components, configured_components=components)
        (self.base / "plan.json").write_text(json.dumps(plan))
        self.nvim('''
          assert(vim.lsp.is_enabled("pyright") and not vim.lsp.is_enabled("ruff"))
          assert(vim.deep_equal(vim.lsp.config.pyright.cmd, {vim.uv.cwd() .. "/server", "--stdio"}))
          assert(not vim.inspect(vim.lsp.config.pyright.settings):find("unsafe"))
          assert(vim.lsp.config.tinymist.settings.formatterMode == "typstyle")
          assert(vim.lsp.config.tinymist.settings.exportPdf == "never")
          assert(not vim.lsp.is_enabled("tinymist") and vim.lsp.config.tinymist.cmd[1] == vim.uv.cwd() .. "/server")
          assert(require("renorm.preview").allowed("file.typ", "live"))
          vim.cmd.edit("example.py")
          local conform = require("conform")
          assert(conform.formatters_by_ft.python().lsp_format == "never" and #conform.list_formatters(0) == 0)
          vim.cmd.edit("example.md")
          local lint = require("lint")
          assert(lint.linters["markdownlint-cli2"].cmd == vim.uv.cwd() .. "/server")
          assert(lint.linters.chktex.cmd == vim.uv.cwd() .. "/server")
        ''')
        plan["tools"]["pyright"]["available"] = False
        components["typst"]["lsp"] = True
        components["python"]["formatter"] = True
        for tool in ("markdownlint-cli2", "chktex"):
            plan["tools"][tool]["available"] = False
        (self.base / "plan.json").write_text(json.dumps(plan))
        self.nvim('''
          vim.cmd.edit("example.typ")
          assert(not vim.lsp.is_enabled("pyright"))
          assert(vim.lsp.is_enabled("tinymist"))
          assert(vim.wait(2500,function() return #vim.lsp.get_clients({name="tinymist", bufnr=0}) == 1 end))
          vim.cmd.edit("example.py")
          assert(#require("conform").list_formatters(0) == 1)
          vim.cmd.edit("example.md")
          local lint = require("lint")
          assert(not lint.linters_by_ft.markdown and not lint.linters_by_ft.tex)
        ''')

    def test_tools(self):
        self.nvim()
        tools = self.editor / "tools.lua"
        declaration = '''return { testserver = { version = "1.0", lsp = "outside_catalog",
          config = { filetypes = {"example"}, root_markers = {".project"} } },
          stylua = { version = "1.0" } }'''
        self.env["TEST_STYLUA"] = shutil.which("stylua") or ""
        if not self.env["TEST_STYLUA"]:
            del self.env["TEST_STYLUA"]
            declaration = declaration.replace('stylua = { version = "1.0" }', '')
        restore = 'dofile(vim.env.RENORM_ROOT.."/tests/editor-mason.lua")'
        tools.write_text('return { testserver = { version = "1.0", lsp = "outside_catalog" } }')
        self.nvim('vim.g.unsupported = true; ' + restore)
        unpinned = declaration.replace('version = "1.0", ', '').replace('version = "1.0"', '')
        tools.write_text(unpinned)
        (self.base / ".project").touch()
        self.nvim('assert(not vim.lsp.is_enabled("outside_catalog")); ' + restore)
        receipt = self.data / "mason/packages/testserver/mason-receipt.json"
        stamp = receipt.stat().st_mtime_ns
        attach = '''
          assert(vim.lsp.is_enabled("outside_catalog"))
          vim.cmd.edit("file.example")
          vim.bo.filetype = "example"
          local function attached() return vim.lsp.get_clients({bufnr=0,name="outside_catalog"})[1] end
          assert(vim.wait(3000, function() return attached() ~= nil end, 20), vim.fn.execute("messages"))
          local original = attached().id
          assert(require("renorm.tools").apply_languages("{}") == 1)
          assert(attached().id == original and vim.lsp.is_enabled("outside_catalog"))
          assert(attached().root_dir == vim.uv.cwd())
          assert(attached().config.cmd[1] == require("renorm.tools").command("testserver"))
          vim.fn.confirm = function() error("unnecessary restore") end
          vim.cmd.EditorRestoreTools()
        '''
        self.nvim(attach)
        self.nvim(attach)
        self.assertEqual(receipt.stat().st_mtime_ns, stamp)
        if "TEST_STYLUA" in self.env:
            self.nvim('''vim.cmd.edit("file.lua")
              vim.api.nvim_set_current_line("local x=1")
              vim.cmd.EditorFormat()
              assert(vim.api.nvim_get_current_line() == "local x = 1", vim.fn.execute("messages"))''')
        tools.write_text(declaration.replace('"1.0"', '"2.0"'))
        self.nvim('assert(not vim.lsp.is_enabled("outside_catalog")); ' + restore)
        tools.write_text(unpinned)
        self.nvim(attach)
        tools.write_text(declaration)
        self.nvim(restore)
        self.nvim(attach)
        tools.write_text("return {}")
        self.nvim('assert(not vim.lsp.is_enabled("outside_catalog")); vim.cmd.EditorRestoreTools()')
        self.assertTrue(receipt.exists())
        tools.write_text(declaration)
        invalid = 'assert(not vim.lsp.is_enabled("outside_catalog") and not require("renorm.tools").command("testserver"))'
        saved = receipt.read_text()
        bad = json.loads(saved)
        bad["install_options"]["target"] = "win_arm64"
        receipt.write_text(json.dumps(bad))
        self.nvim(invalid)
        receipt.write_text(saved)
        binary = self.data / "mason/bin/testserver"
        binary.unlink()
        (self.base / "testserver").symlink_to(sys.executable)
        self.env["PATH"] = str(self.base) + os.pathsep + self.env["PATH"]
        self.nvim(invalid)
        binary.symlink_to(sys.executable)
        self.nvim(invalid)
        tools.write_text('return { other = { version="1.0", lsp="tinymist" } }')
        self.nvim('assert(vim.fn.execute("messages"):find("Tinymist is reserved",1,true)); assert(not vim.lsp.is_enabled("tinymist"))')
        tools.write_text('return { example = {version="1.0", requires={"node"}} }')
        self.nvim('''vim.env.PATH = vim.uv.cwd()
          vim.fn.confirm = function() error("should not install") end
          vim.cmd.EditorRestoreTools()
          assert(vim.fn.execute("messages"):find("missing node",1,true))''')


if __name__ == "__main__":
    unittest.main(verbosity=2)
