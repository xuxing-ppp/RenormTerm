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

-- Mason launches require every checked runtime prerequisite wrapper.
local approved = { typst = target }
for _, name in ipairs({ "node", "npm", "pyright" }) do
  local prerequisite = vim.env.RENORM_DATA .. "/tools/" .. name .. "/" .. name
  vim.fn.mkdir(vim.fn.fnamemodify(prerequisite, ":h"), "p", 448)
  vim.fn.writefile({ "fixture" }, prerequisite)
  local path = commands .. "/" .. name
  vim.fn.writefile({ "#!/bin/sh", "target=" .. prerequisite,
    'exec "$target" "$@"' }, path)
  vim.fn.setfperm(path, "rwxr-xr-x")
  approved[name] = prerequisite
end
status({ pdf_preview = true, typst_preview = true },
  { python = { lsp = true } }, { approved = approved })
reload()
assert(features.lsp_command("pyright") == commands .. "/pyright",
  "checked Mason wrapper was not used")
vim.fn.delete(commands .. "/node")
assert(features.lsp_command("pyright") == nil,
  "missing runtime prerequisite still launched the language server")
