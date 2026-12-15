-- Effective feature availability consumed through the real editor modules.
local root = assert(vim.env.RENORM_ROOT)
package.path = root .. "/config/nvim/lua/?.lua;" .. root .. "/config/nvim/lua/?/init.lua;" .. package.path
local features = require("renorm.features")
local preview = require("renorm.preview")
local function reload()
  for _, name in ipairs({ "renorm.features", "renorm.preview" }) do
    package.loaded[name] = nil
  end
  features = require("renorm.features")
  preview = require("renorm.preview")
end
local path = features.config_path()
local directory = vim.fn.fnamemodify(path, ":h")
vim.fn.mkdir(directory, "p", 448)

vim.env.RENORM_VALIDATION_CONTEXT = "effective-features-test"
local status_path = (vim.env.RENORM_STATE or "") .. "/validation/" .. vim.env.RENORM_VALIDATION_CONTEXT .. ".json"
vim.fn.mkdir(vim.fn.fnamemodify(status_path, ":h"), "p", 448)
local function write(path, value)
  vim.fn.writefile({ vim.json.encode(value) }, path)
end
local function status(features, components, overrides)
  local value = {
    version = 3,
    config = vim.fn.sha256(table.concat(vim.fn.readfile(path), "\n")),
    context = vim.env.RENORM_VALIDATION_CONTEXT,
    environment = {},
    targets = {},
    approved = {},
    reasons = {},
    platform = "darwin",
    features = features,
    components = components,
    activation = {
      features = { pdf_preview = true, typst_preview = true },
      components = { python = { lsp = true } },
      overrides = {},
    },
  }
  for key, item in pairs(overrides or {}) do value[key] = item end
  write(status_path, value)
end

local config = {
  version = 3,
  preset = "custom",
  features = { pdf_preview = true, typst_preview = true },
  languages = { python = { lsp = true } },
  dependencies = { overrides = {} },
  python = { mode = "auto", path = nil },
}
write(path, config)
status({ pdf_preview = false, typst_preview = true },
  { python = { lsp = false } })
reload()

assert(features.enabled("pdf_preview") == false, "unavailable PDF preview stayed enabled")
assert(features.enabled("typst_preview") == true, "available live Typst preview was disabled")
assert(features.language("python", "lsp") == false, "unavailable LSP stayed enabled")
assert(preview.allowed("/tmp/renorm-validation.pdf", "pdf") == false,
  "preview consumer ignored unavailable PDF feature")
local typst = vim.fn.tempname() .. ".typ"
vim.fn.writefile({ "= Fixture" }, typst)
assert(preview.allowed(typst, "live") == true,
  "preview consumer rejected available live Typst feature")

-- Restoring availability recovers without changing the user preference.
status({ pdf_preview = true, typst_preview = true },
  { python = { lsp = true } })
reload()
assert(features.enabled("pdf_preview") == true, "restored availability did not recover")
assert(features.language("python", "lsp") == true, "restored LSP availability did not recover")
assert(preview.allowed("/tmp/renorm-validation.pdf", "pdf") == true,
  "preview consumer ignored restored PDF availability")

-- Unrelated configuration changes do not invalidate usable feature evidence.
local unrelated = vim.deepcopy(config)
unrelated.preset = "full"
unrelated.python = { mode = "explicit", path = "/usr/bin/python3" }
write(path, unrelated)
reload()
assert(features.enabled("pdf_preview") == true,
  "unrelated configuration change invalidated PDF availability")
assert(features.language("python", "lsp") == true,
  "unrelated configuration change invalidated LSP availability")

-- A status record for a different configuration is not reused.
status({ pdf_preview = true, typst_preview = true },
  { python = { lsp = true } }, {
    config = "different-configuration",
    activation = {
      features = { pdf_preview = false, typst_preview = true },
      components = { python = { lsp = false } },
      overrides = {},
    },
  })
reload()
assert(features.enabled("pdf_preview") == false, "stale status enabled a changed feature")
assert(features.language("python", "lsp") == false, "stale status enabled a changed component")

-- Missing or damaged derived status is conservative, not silently enabled.
vim.fn.delete(status_path)
reload()
assert(features.enabled("pdf_preview") == false, "missing status enabled unverified preview")
assert(features.language("python", "lsp") == false, "missing status enabled unverified LSP")
vim.fn.writefile({ "{ invalid" }, status_path)
reload()
assert(features.enabled("pdf_preview") == false, "damaged status enabled unverified preview")
assert(features.language("python", "lsp") == false, "damaged status enabled unverified LSP")

-- A compatible alternative provider is named when the configured one fails.
write(path, config)
status({ pdf_preview = false, typst_preview = true },
  { python = { lsp = true } }, {
    tools = { termpdf = {
      ok = false, status = "uninstalled", provider = "private",
      error = "Private termpdf is not installed; install it in Manager",
      alternative = { ok = true, source = "shared", unverified = false },
    } },
    reasons = { termpdf = "Private termpdf is not installed; install it in Manager" },
  })
reload()
local reason = features.reason("pdf_preview")
assert(reason:find("Shared is compatible", 1, true), reason)

-- Managed launches use the checked wrapper and fail closed once it is stale.
local commands = vim.env.RENORM_DATA .. "/commands"
vim.fn.mkdir(commands, "p", 448)
local target = vim.env.RENORM_DATA .. "/tools/typst/typst"
vim.fn.mkdir(vim.fn.fnamemodify(target, ":h"), "p", 448)
vim.fn.writefile({ "fixture" }, target)
local wrapper = commands .. "/typst"
vim.fn.writefile({ "#!/bin/sh", "target=" .. target, 'exec "$target" "$@"' }, wrapper)
vim.fn.setfperm(wrapper, "rwxr-xr-x")
status({ pdf_preview = true, typst_preview = true },
  { python = { lsp = true } }, { approved = { typst = target } })
reload()
assert(features.executable("typst") == wrapper, "checked wrapper was not used")
vim.fn.delete(wrapper)
assert(features.executable("typst") == nil, "removed wrapper still produced an executable")

-- Mason launches use the Catalog executable alias and checked runtime wrappers.
local function fixture_file(path)
  vim.fn.mkdir(vim.fn.fnamemodify(path, ":h"), "p", 448)
  if vim.fn.filereadable(path) == 0 then
    vim.fn.writefile({ "fixture" }, path)
    vim.fn.setfperm(path, "rwxr-xr-x")
  end
  return path
end
local function wrapper_for(name, target)
  local path = commands .. "/" .. name
  vim.fn.writefile({ "#!/bin/sh", "target=" .. target,
    'exec "$target" "$@"' }, path)
  vim.fn.setfperm(path, "rwxr-xr-x")
  return path
end
local approved = {}
for _, name in ipairs({ "node", "npm" }) do
  local prerequisite = fixture_file(
    vim.env.RENORM_DATA .. "/tools/" .. name .. "/" .. name)
  wrapper_for(name, prerequisite)
  approved[name] = prerequisite
end
local pyright_primary = fixture_file(
  vim.env.RENORM_DATA .. "/mason/bin/pyright-langserver")
local pyright_version = fixture_file(
  vim.env.RENORM_DATA .. "/mason/bin/pyright")
local pyright_wrapper = wrapper_for("pyright-langserver", pyright_primary)
wrapper_for("pyright", pyright_version)
approved.pyright = pyright_primary
status({ pdf_preview = true, typst_preview = true },
  { python = { lsp = true } }, { approved = approved })
reload()
assert(features.lsp_command("pyright") == pyright_wrapper,
  "checked Mason executable wrapper was not used")
assert(features.executable("pyright") == pyright_wrapper,
  "logical tool did not resolve its Catalog executable wrapper")
-- The logical wrapper may target the version CLI; the primary wrapper owns approval.
wrapper_for("pyright-langserver", pyright_version)
assert(features.lsp_command("pyright") == nil,
  "incorrect primary wrapper was accepted")
-- Restoring the wrapper invalidates the cached rejection through its stamp.
wrapper_for("pyright-langserver", pyright_primary)
assert(features.lsp_command("pyright") == pyright_wrapper,
  "restored primary wrapper was not accepted after cache invalidation")
-- Deleting a runtime prerequisite must invalidate the same cached binding.
vim.fn.delete(commands .. "/node")
assert(features.lsp_command("pyright") == nil,
  "missing runtime prerequisite still launched the language server")
wrapper_for("node", approved.node)
assert(features.lsp_command("pyright") == pyright_wrapper,
  "restored runtime prerequisite did not recover the wrapper")

-- A logical tool whose Catalog executable differs uses the same mapping.
local json_primary = fixture_file(
  vim.env.RENORM_DATA .. "/mason/bin/vscode-json-language-server")
local json_wrapper = wrapper_for("vscode-json-language-server", json_primary)
wrapper_for("json-lsp", json_primary)
approved["json-lsp"] = json_primary
status({ pdf_preview = true, typst_preview = true },
  { python = { lsp = true } }, { approved = approved })
reload()
assert(features.lsp_command("jsonls") == json_wrapper,
  "json-lsp did not use its Catalog executable wrapper")
assert(features.executable("json-lsp") == json_wrapper,
  "json-lsp logical lookup ignored its Catalog executable")
wrapper_for("vscode-json-language-server", "/missing/vscode-json-language-server")
assert(features.lsp_command("jsonls") == nil,
  "incorrect json-lsp executable wrapper was accepted")
