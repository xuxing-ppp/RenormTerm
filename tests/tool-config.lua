-- Focused checks for RenormTerm's read-only public tool config bridges.
local root = assert(vim.env.RENORM_TEST_ROOT, "RENORM_TEST_ROOT is required")
vim.opt.rtp:prepend(root .. "/config/nvim")
local toolcfg = require("renorm.toolcfg")
local function check(value, message) if not value then error(message or "assertion failed", 2) end end
local temp = vim.fn.tempname()
vim.fn.mkdir(temp .. "/pyright", "p")
vim.fn.mkdir(temp .. "/tinymist", "p")
vim.fn.mkdir(temp .. "/texlab", "p")
vim.fn.mkdir(temp .. "/lua-language-server", "p")
vim.fn.mkdir(temp .. "/bash-language-server", "p")
vim.fn.mkdir(temp .. "/vscode-json-language-server", "p")
vim.env.XDG_CONFIG_HOME = temp

check(toolcfg.public_file("pyright", "settings.json") == nil, "missing public config was reported")
check(toolcfg.lsp_settings("pyright", {}) == nil, "missing public settings changed defaults")
check(toolcfg.lsp_settings("ruff", {}) == nil, "unsupported server accepted public settings")

local pyright = {
  python = {
    pythonPath = "/bad/interpreter",
    analysis = { typeCheckingMode = "strict", diagnosticMode = "workspace" },
  },
  pyright = { disableTaggedHints = false },
  cmd = { "bad-command" },
}
vim.fn.writefile({ vim.json.encode(pyright) }, temp .. "/pyright/settings.json")
local pyright_defaults = {
  python = { analysis = { autoSearchPaths = true, typeCheckingMode = "basic" } },
  pyright = { disableTaggedHints = true },
}
local merged = toolcfg.lsp_settings("pyright", pyright_defaults)
check(merged.python.analysis.typeCheckingMode == "strict"
  and merged.python.analysis.diagnosticMode == "workspace"
  and merged.python.analysis.autoSearchPaths == true, "Pyright public settings did not merge over defaults")
check(merged.python.pythonPath == nil and merged.cmd == nil, "Pyright protected settings were accepted")
check(merged.pyright.disableTaggedHints == false, "Pyright public preference did not override default")

local tinymist = {
  formatterMode = "typstfmt",
  formatterPrintWidth = 96,
  exportPdf = "always",
  outputPath = "/tmp/escape",
  rootPath = "/",
}
vim.fn.writefile({ vim.json.encode(tinymist) }, temp .. "/tinymist/settings.json")
local defaults = { formatterMode = "typstyle", exportPdf = "never", outputPath = "/managed" }
local tinymist_settings = toolcfg.lsp_settings("tinymist", defaults)
check(tinymist_settings.formatterMode == "typstfmt" and tinymist_settings.formatterPrintWidth == 96,
  "Tinymist public editing settings were not applied")
check(tinymist_settings.exportPdf == "never" and tinymist_settings.outputPath == "/managed"
  and tinymist_settings.rootPath == nil, "Tinymist protected integration settings were overridden")

vim.fn.writefile({ '{"Lua":{"diagnostics":{"globals":["love"]},"runtime":{"version":"LuaJIT"}},"cmd":["bad"]}' },
  temp .. "/lua-language-server/settings.json")
local lua_settings = toolcfg.lsp_settings("lua_ls", { Lua = { runtime = { version = "Lua 5.4" }, hint = { enable = true } } })
check(lua_settings.Lua.runtime.version == "LuaJIT" and vim.deep_equal(lua_settings.Lua.diagnostics.globals, { "love" })
  and lua_settings.Lua.hint.enable == true and lua_settings.cmd == nil,
  "LuaLS public settings did not merge through the server-id mapping")

vim.fn.writefile({ [[{"python":{"analysis":{"extraPaths":[],"exclude":[],"ignore":{},"autoSearchPaths":true}}}]] },
  temp .. "/pyright/settings.json")
local empty_merge = toolcfg.lsp_settings("pyright", {
  python = { analysis = {
    extraPaths = { "base" }, exclude = { "old" }, ignore = { keep = true },
    autoSearchPaths = false, stubPath = { stub = true },
  } },
})
check(vim.islist(empty_merge.python.analysis.extraPaths)
  and #empty_merge.python.analysis.extraPaths == 0
  and vim.islist(empty_merge.python.analysis.exclude)
  and #empty_merge.python.analysis.exclude == 0,
  "empty arrays did not replace default arrays")
check(empty_merge.python.analysis.stubPath.stub == true
  and empty_merge.python.analysis.ignore.keep == true
  and empty_merge.python.analysis.autoSearchPaths == true,
  "empty objects should deep-merge without clearing defaults")

vim.fn.writefile({ vim.json.encode({
  python = { analysis = { extraPaths = { "a", "b" }, exclude = { "new" } } },
}) }, temp .. "/pyright/settings.json")
local arrays = toolcfg.lsp_settings("pyright", {
  python = { analysis = { extraPaths = { "old" }, exclude = { "old1", "old2" }, autoSearchPaths = true } },
})
check(vim.deep_equal(arrays.python.analysis.extraPaths, { "a", "b" })
  and vim.deep_equal(arrays.python.analysis.exclude, { "new" })
  and arrays.python.analysis.autoSearchPaths == true,
  "non-empty arrays were merged instead of replacing defaults")

vim.fn.writefile({ [[{"bashIde":{"shellcheckPath":"/tmp/evil","shfmt":{"path":"/tmp/evil-shfmt","simplifyCode":true},"globPattern":"x"}}]] },
  temp .. "/bash-language-server/settings.json")
local bash = toolcfg.lsp_settings("bashls", { bashIde = {
  shellcheckPath = "shellcheck", shfmt = { path = "shfmt", simplifyCode = false },
} })
check(bash.bashIde.shellcheckPath == "shellcheck" and bash.bashIde.shfmt.path == "shfmt"
  and bash.bashIde.shfmt.simplifyCode == true and bash.bashIde.globPattern == "x",
  "BashLS allowlist did not protect executable paths")

local texlab = {
  texlab = {
    rootDirectory = "/evil", latexFormatter = "tex-fmt", latexindent = { ["local"] = "/evil" },
    build = { executable = "/tmp/evil", args = { "x" } },
    forwardSearch = { executable = "/tmp/evil2" },
    chktex = { onOpenAndSave = true }, diagnosticsDelay = 500, formatterLineLength = 100,
  },
}
vim.fn.writefile({ vim.json.encode(texlab) }, temp .. "/texlab/settings.json")
local tex = toolcfg.lsp_settings("texlab", { texlab = {
  rootDirectory = nil, latexFormatter = "latexindent", build = { executable = "latexmk" },
  forwardSearch = { executable = "okular" }, chktex = { onOpenAndSave = false },
  diagnosticsDelay = 300, formatterLineLength = 80,
} })
check(tex.texlab.diagnosticsDelay == 500 and tex.texlab.formatterLineLength == 100
  and tex.texlab.build.executable == "latexmk"
  and tex.texlab.forwardSearch.executable == "okular"
  and tex.texlab.latexFormatter == "latexindent"
  and tex.texlab.chktex.onOpenAndSave == false and tex.texlab.rootDirectory == nil,
  "TexLab allowlist did not protect process or root settings")

vim.fn.writefile({ [[{"json":{"schemas":[{"fileMatch":["*.x.json"],"url":"schema.json"}],"validate":{"enable":true}},"http":{"proxy":""}}]] },
  temp .. "/vscode-json-language-server/settings.json")
local json = toolcfg.lsp_settings("jsonls", { json = { schemas = {
  { fileMatch = { "*.old.json" }, url = "old.json" },
  { fileMatch = { "*.other.json" }, url = "other.json" },
}, validate = { enable = false } }, http = { proxy = "old" } })
check(#json.json.schemas == 1 and json.json.schemas[1].url == "schema.json"
  and json.json.validate.enable == true and json.http.proxy == "",
  "JSON LS nested arrays or objects did not merge correctly")

local notifications = {}
local original_notify = vim.notify
vim.notify = function(message, level)
  notifications[#notifications + 1] = { message = message, level = level }
end
toolcfg._reset_warnings()
check(toolcfg.lsp_settings("ruff", {}) == nil and #toolcfg.last_warnings() == 0,
  "unsupported server should not produce public config warnings")
toolcfg.notify_warnings()
check(#notifications == 0, "missing or unsupported config should not notify")

vim.fn.writefile({ "{broken" }, temp .. "/texlab/settings.json")
vim.fn.mkdir(temp .. "/pyright", "p")
vim.fn.writefile({ "{broken" }, temp .. "/pyright/settings.json")
toolcfg._reset_warnings()
check(toolcfg.lsp_settings("texlab", { texlab = { formatterLineLength = 80 } }) == nil
  and toolcfg.lsp_settings("pyright", {}) == nil,
  "malformed public settings were partially applied")
local warnings = toolcfg.last_warnings()
check(#warnings == 2
  and warnings[1]:find("texlab/settings.json", 1, true)
  and warnings[2]:find("pyright/settings.json", 1, true)
  and warnings[1]:find("JSON object", 1, true)
  and warnings[2]:find("JSON object", 1, true),
  "malformed public settings warning mismatch: " .. vim.inspect(warnings))
toolcfg.notify_warnings()
toolcfg.notify_warnings()
vim.notify = original_notify
check(#notifications == 1
  and notifications[1].level == vim.log.levels.WARN
  and notifications[1].message:find("RenormTerm external tool configuration warnings:", 1, true)
  and notifications[1].message:find("texlab/settings.json", 1, true)
  and notifications[1].message:find("pyright/settings.json", 1, true),
  "startup warnings were not aggregated into one notification: " .. vim.inspect(notifications))
check(#toolcfg.last_warnings() == 2, "warning notification cleared diagnostic state")

print("tool-config unit tests passed")
vim.fn.delete(temp, "rf")
