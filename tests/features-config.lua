-- Exercise the execution plan independently of Manager preferences.
local features = require("renorm.features")
local config_path = vim.fn.stdpath("state") .. "/features-test.json"
assert(vim.env.RENORM_PLAN == config_path)
local catalog_path = vim.env.RENORM_ROOT .. "/deps/catalog.json"
local catalog = vim.json.decode(table.concat(vim.fn.readfile(catalog_path), "\n"))
local tools = {}
for _, name in ipairs({ "ruff", "taplo" }) do
  local path = vim.fn.exepath(name)
  assert(path ~= "", name .. " is required for the formatting test")
  tools[name] = { available = true, command = path }
end
local serial = 0

local function base_config()
  local config = { features = {}, languages = {} }
  for _, feature in ipairs(catalog.features or {}) do
    config.features[feature.id] = false
  end
  for _, language in ipairs(catalog.languages or {}) do
    config.languages[language.id] = {}
    for role in pairs(language.components or {}) do
      config.languages[language.id][role] = false
    end
  end
  return config
end

local function write(config)
  serial = serial + 1
  local plan = config and {
    schema = 6, serial = serial, tools = tools, commands = {}, aliases = {}, reasons = {},
    features = config.features, configured_features = config.features,
    components = config.languages, configured_components = config.languages,
  }
  vim.fn.writefile({ plan and vim.json.encode(plan) or "{ invalid" }, config_path)
end

local function status()
  return features.config_status()
end

local function contains(list, value)
  for _, item in ipairs(list or {}) do
    if item == value then return true end
  end
  return false
end

assert(not vim.uv.fs_stat(config_path), "fixture config must start absent")
assert(status() == "missing", "missing config must be reported as missing")
assert(not features.enabled("pdf_preview") and not features.language("python", "lsp"))
assert(not features.component("python", "formatter") and vim.tbl_isempty(features.lsp_servers()))
assert(not features.executable("ruff") and not features.executable("taplo"))

local disabled = base_config()
write(disabled)
assert(status() == "ok", "valid config must be reported as ok")
assert(features.executable("ruff") == tools.ruff.command and features.executable("taplo") == tools.taplo.command)
assert(features.enabled("pdf_preview") == false, "disabled feature remained enabled")
assert(features.language("python", "lsp") == false, "disabled language component remained enabled")
assert(vim.tbl_isempty(features.lsp_servers() or {}), "disabled components enabled LSP servers")

write(nil)
assert(status() == "invalid", "damaged config must be reported as invalid")
assert(features.enabled("pdf_preview") == false, "damaged config silently enabled features")
assert(features.language("python", "linter") == false, "damaged config silently enabled languages")
assert(features.component("python", "formatter") == false, "damaged config silently enabled components")
assert(vim.tbl_isempty(features.lsp_servers() or {}), "damaged config silently enabled all servers")

vim.fn.delete(config_path)
assert(status() == "missing", "missing config was not restored")
assert(not features.enabled("pdf_preview"), "missing plan enabled preview")

-- Representative preview features are consumed through the same config.
local preview = require("renorm.preview")
local pdf_on = base_config()
pdf_on.features.pdf_preview = true
write(pdf_on)
assert(preview.allowed("/tmp/renorm-feature.pdf", "pdf") == true,
  "enabled PDF preview was not allowed")
write(disabled)
assert(preview.allowed("/tmp/renorm-feature.pdf", "pdf") == false,
  "disabled PDF preview was still allowed")

-- Static and live Typst previews use independent gates and packages.
local typst_file = vim.fn.tempname() .. ".typ"
vim.fn.writefile({ "= Fixture" }, typst_file)
local static_on = base_config()
static_on.features.typst_static_preview = true
write(static_on)
assert(preview.allowed(typst_file, "pdf") == true, "static Typst preview was not allowed")
assert(preview.allowed(typst_file, "live") == false, "live Typst preview ignored its gate")
local live_on = base_config()
live_on.features.typst_preview = true
write(live_on)
assert(preview.allowed(typst_file, "live") == true, "live Typst preview was not allowed")
assert(preview.allowed(typst_file, "pdf") == false, "static Typst preview ignored its gate")
-- PDF Preview does not gate either Typst feature.
static_on.features.pdf_preview = false
write(static_on)
assert(preview.allowed(typst_file, "pdf") == true, "static Typst preview depended on PDF Preview")

-- The Typst Compiler is independent of the language server and previews.
local compiler_on = base_config()
compiler_on.languages.typst.compiler = true
write(compiler_on)
assert(features.component("typst", "compiler") == true, "Compiler component was not enabled")
assert(features.component("typst", "lsp") == false, "Compiler enabled the Typst language server")
assert(preview.allowed(typst_file, "pdf") == false, "Compiler enabled static preview")
assert(features.has_component("typst", "compiler"))
assert(features.component_backend("typst", "compiler") == "cli")
assert(not contains(features.lsp_servers() or {}, "tinymist"),
  "Compiler enabled the Typst language server")

-- Component independence: Ruff lint without Pyright, then Pyright without Ruff.
local lint_only = base_config()
lint_only.languages.python.linter = true
write(lint_only)
local lint_servers = features.lsp_servers() or {}
assert(contains(lint_servers, "ruff"), "ruff lint server was not enabled")
assert(not contains(lint_servers, "pyright"), "pyright was enabled without its LSP component")

local lsp_only = base_config()
lsp_only.languages.python.lsp = true
write(lsp_only)
local lsp_servers = features.lsp_servers() or {}
assert(contains(lsp_servers, "pyright"), "pyright LSP was not enabled")
assert(not contains(lsp_servers, "ruff"), "ruff lint server was enabled without the linter component")

local preview_only = base_config()
preview_only.features.typst_preview = true
write(preview_only)
assert(not contains(features.lsp_servers() or {}, "tinymist"),
  "Typst Preview eagerly enabled the language server")
preview_only.languages.typst.lsp = true
write(preview_only)
assert(contains(features.lsp_servers() or {}, "tinymist"),
  "Typst Language Server did not enable Tinymist")

local latex_lsp = base_config()
latex_lsp.languages.latex.lsp = true
write(latex_lsp)
assert(contains(features.lsp_servers() or {}, "texlab"),
  "TexLab was not enabled by LaTeX Language Server")

-- Formatter gating must also disable Conform's LSP fallback for that filetype.
local python_file = vim.fn.tempname() .. ".py"
vim.fn.writefile({ "def add( a,b ):", "    return a+b" }, python_file)
vim.cmd.edit(python_file)
vim.bo.filetype = "python"
require("lazy").load({ plugins = { "conform.nvim" } })
local conform = require("conform")
assert(vim.tbl_isempty(conform.list_formatters(0)), "disabled formatter was still registered")
local no_fallback = conform.formatters_by_ft.python()
assert(type(no_fallback) == "table" and no_fallback.lsp_format == "never",
  "disabled formatter did not disable the LSP fallback")

local formatter_on = base_config()
formatter_on.languages.python.formatter = true
write(formatter_on)
assert(features.language("python", "formatter"), "formatter config was not read after rewrite")
assert(vim.tbl_contains(conform.list_formatters_for_buffer(0), "ruff_format"),
  "enabled formatter was not registered for the buffer")
assert(#conform.list_formatters(0) > 0, "enabled formatter was not resolved")

-- TOML has an explicit Formatter component backed by Taplo. The real `cf`
-- action must format it, and disabling the component must not fall back to
-- the Taplo LSP formatter.
local legacy_toml = base_config()
legacy_toml.languages.toml = { lsp = true }
write(legacy_toml)
assert(not features.language("toml", "formatter"), "missing TOML formatter was enabled")
legacy_toml.languages.toml = { lsp = true, formatter = false }
write(legacy_toml)
assert(not features.language("toml", "formatter"), "explicit TOML formatter false was overridden")

for _, identifier in ipairs({ "c", "json", "typst" }) do
  local legacy = base_config()
  legacy.languages[identifier] = { lsp = true }
  write(legacy)
  assert(not features.language(identifier, "formatter"), "missing " .. identifier .. " formatter was enabled")
  legacy.languages[identifier].formatter = false
  write(legacy)
  assert(not features.language(identifier, "formatter"),
    "explicit " .. identifier .. " formatter false was overridden")
end

assert(features.has_component("toml", "formatter"))
assert(features.has_component("c", "formatter"))
assert(features.has_component("cpp", "formatter"))
assert(features.has_component("json", "formatter"))
assert(features.has_component("typst", "formatter"))
assert(features.component_backend("c", "formatter") == "lsp")
assert(features.component_requires("c", "formatter")[1] == "lsp")
assert(features.component_backend("typst", "formatter") == "lsp")
assert(features.component_requires("typst", "formatter")[1] == "lsp")
assert(features.component_backend("toml", "formatter") == "cli")
assert(features.component_backend("tex", "formatter") == "cli")
assert(#features.component_requires("tex", "formatter") == 0)
assert(features.has_component("tex", "linter"))
assert(features.supports_component("tex", "formatter"))
assert(features.supports_component("plaintex", "formatter"))
assert(not features.supports_component("bib", "formatter"))
assert(not features.supports_component("bib", "linter"))
assert(features.supports_component("bib", "lsp"))

local function remove(path)
  local buffer = vim.fn.bufnr(path)
  if buffer ~= -1 then vim.api.nvim_buf_delete(buffer, { force = true }) end
  vim.fn.delete(path)
end

local function toml_case(enabled)
  local config = base_config()
  config.languages.toml.lsp = not enabled
  config.languages.toml.formatter = enabled
  write(config)
  local file = vim.fn.tempname() .. ".toml"
  vim.fn.writefile({ "[section]", "key=1" }, file)
  vim.cmd.edit(file)
  vim.bo.filetype = "toml"
  if not enabled then
    assert(vim.tbl_isempty(conform.list_formatters_for_buffer(0)))
    assert(conform.formatters_by_ft.toml().lsp_format == "never")
  end
  local before = table.concat(vim.api.nvim_buf_get_lines(0, 0, -1, false), "\n")
  local notices = {}
  local previous_notify = vim.notify
  vim.notify = function(message) notices[#notices + 1] = message end
  require("renorm.keys").run("format")
  vim.notify = previous_notify
  local after = table.concat(vim.api.nvim_buf_get_lines(0, 0, -1, false), "\n")
  remove(file)
  return before, after, notices
end

local before, after, warnings = toml_case(true)
assert(before ~= after, "cf did not format enabled TOML " .. vim.inspect(warnings))
assert(after:find("key = 1", 1, true), "Taplo formatter output was not applied")
local before_off, after_off, notices = toml_case(false)
assert(before_off == after_off, "disabled TOML formatter fell back to LSP")
assert(#notices > 0 and notices[1]:find("RenormTerm Manager", 1, true),
  "disabled TOML formatter did not explain the Manager option")

-- The Markdown linter is registered only while its component is enabled.
local markdown_file = vim.fn.tempname() .. ".md"
vim.fn.writefile({ "# Test" }, markdown_file)
local linter_off = base_config()
linter_off.languages.python.formatter = true
write(linter_off)
vim.cmd.edit(markdown_file)
vim.bo.filetype = "markdown"
require("lazy").load({ plugins = { "nvim-lint" } })
local lint = require("lint")
assert(not vim.tbl_contains(lint.linters_by_ft.markdown or {}, "markdownlint-cli2"),
  "disabled Markdown linter was registered")

for _, client in ipairs(vim.lsp.get_clients()) do
  client:stop()
end
vim.wait(1000, function() return #vim.lsp.get_clients() == 0 end, 100)
remove(config_path)
remove(python_file)
remove(markdown_file)
remove(typst_file)
print("features config checks passed")
vim.cmd("qa!")
