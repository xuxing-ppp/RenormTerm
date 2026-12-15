-- Managed editor consumers must not enable tools without a checked command.
local root = assert(vim.env.RENORM_ROOT)
package.path = root .. "/config/nvim/lua/?.lua;"
  .. root .. "/config/nvim/lua/?/init.lua;" .. package.path

local features = require("renorm.features")
local config_path = features.config_path()
local config_dir = vim.fn.fnamemodify(config_path, ":h")
vim.fn.mkdir(config_dir, "p", 448)
local status_path = (vim.env.RENORM_STATE or "") .. "/validation/"
  .. vim.env.RENORM_VALIDATION_CONTEXT .. ".json"
vim.fn.mkdir(vim.fn.fnamemodify(status_path, ":h"), "p", 448)

local config = {
  version = 2,
  preset = "custom",
  features = {},
  languages = {
    python = { lsp = true, formatter = false, linter = false },
    markdown = { lsp = false, formatter = false, linter = true },
    latex = { lsp = false, formatter = false, linter = true },
  },
  dependencies = { overrides = {} },
  python = { mode = "auto", path = nil },
}
vim.fn.writefile({ vim.json.encode(config) }, config_path)

local function status(approved)
  local value = {
    version = 3,
    config = vim.fn.sha256(table.concat(vim.fn.readfile(config_path), "\n")),
    context = vim.env.RENORM_VALIDATION_CONTEXT,
    environment = {},
    targets = approved,
    approved = approved,
    reasons = {},
    platform = "linux",
    features = {},
    components = {
      python = { lsp = true, formatter = false, linter = false },
      markdown = { lsp = false, formatter = false, linter = true },
      latex = { lsp = false, formatter = false, linter = true },
    },
    activation = {
      features = {},
      components = {
        python = { lsp = true, formatter = false, linter = false },
        markdown = { lsp = false, formatter = false, linter = true },
        latex = { lsp = false, formatter = false, linter = true },
      },
      overrides = {},
    },
  }
  vim.fn.writefile({ vim.json.encode(value) }, status_path)
end

local commands = vim.env.RENORM_DATA .. "/commands"
vim.fn.mkdir(commands, "p", 448)
local function wrapper(name, target)
  vim.fn.mkdir(vim.fn.fnamemodify(target, ":h"), "p", 448)
  vim.fn.writefile({ "fixture" }, target)
  local path = commands .. "/" .. name
  vim.fn.writefile({ "#!/bin/sh", "target=" .. target, 'exec "$target" "$@"' }, path)
  vim.fn.setfperm(path, "rwxr-xr-x")
  return target
end

for _, name in ipairs({
  "renorm.terminals", "renorm.file_tabs", "renorm.sync", "renorm.ex",
  "renorm.preview", "renorm.compile", "renorm.git", "renorm.settings",
  "renorm.welcome", "renorm.keys", "renorm.tinymist", "renorm.project",
}) do
  package.loaded[name] = {}
end
package.loaded["renorm.terminals"] = {
  setup = function() end, rename = function() end, action = function() end,
}
package.loaded["renorm.file_tabs"] = { setup = function() end }
package.loaded["renorm.sync"] = { setup = function() end }
package.loaded["renorm.ex"] = { setup = function() end }
package.loaded["renorm.preview"] = {
  command = function() end, pin_command = function() end,
  export_dir = function() return "/tmp" end,
}
package.loaded["renorm.compile"] = { compile = function() end }
package.loaded["renorm.git"] = { open = function() end }
package.loaded["renorm.settings"] = {
  command = function() end, file_tabs_command = function() end,
}
package.loaded["renorm.welcome"] = { setup = function() end }
package.loaded["renorm.keys"] = { setup = function() return {} end }
package.loaded["renorm.tinymist"] = { setup = function() end }
package.loaded["renorm.project"] = { root = function() return "/tmp" end }
vim.api.nvim_create_user_command = function() end

local enabled = {}
vim.lsp.enable = function(servers) enabled = servers end

local function load_editor()
  package.loaded["renorm.features"] = nil
  package.loaded["renorm.editor"] = nil
  features = require("renorm.features")
  require("renorm.editor").setup()
end

status({})
load_editor()
assert(#enabled == 0, "unavailable LSP was enabled: " .. vim.inspect(enabled))

local approved = {}
for _, name in ipairs({ "node", "npm" }) do
  approved[name] = wrapper(name, vim.env.RENORM_DATA .. "/tools/" .. name .. "/" .. name)
end
approved.pyright = wrapper("pyright-langserver",
  vim.env.RENORM_DATA .. "/mason/bin/pyright-langserver")
wrapper("pyright", vim.env.RENORM_DATA .. "/mason/bin/pyright")
status(approved)
vim.lsp.config("pyright", { cmd = { "pyright-langserver", "--stdio", "--verbose" } })
load_editor()
assert(vim.tbl_contains(enabled, "pyright"), "checked LSP was not enabled")
local lsp_cmd = vim.lsp.config["pyright"].cmd
assert(lsp_cmd[1] == commands .. "/pyright-langserver" and lsp_cmd[2] == "--stdio"
  and lsp_cmd[3] == "--verbose", "checked LSP command lost its arguments")

local lint = {
  linters_by_ft = {},
  linters = {
    ["markdownlint-cli2"] = { cmd = "markdownlint-cli2" },
    chktex = { cmd = "chktex" },
  },
  try_lint = function() end,
}
package.loaded["lint"] = lint

local function lint_config()
  package.loaded["renorm.features"] = nil
  package.loaded["renorm.plugins"] = nil
  features = require("renorm.features")
  local spec
  for _, item in ipairs(require("renorm.plugins")) do
    if item[1] == "mfussenegger/nvim-lint" then spec = item break end
  end
  assert(spec and spec.config, "nvim-lint spec is missing")
  lint.linters_by_ft = {}
  lint.linters["markdownlint-cli2"].cmd = "markdownlint-cli2"
  lint.linters.chktex.cmd = "chktex"
  spec.config()
end

status({})
lint_config()
assert(lint.linters_by_ft.markdown == nil, "unavailable Markdown linter was enabled")
assert(lint.linters_by_ft.tex == nil, "unavailable TeX linter was enabled")
assert(lint.linters["markdownlint-cli2"].cmd == "markdownlint-cli2",
  "unavailable Markdown linter kept a default command")
assert(lint.linters.chktex.cmd == "chktex",
  "unavailable TeX linter kept a default command")

for _, name in ipairs({ "markdownlint-cli2", "chktex", "node", "npm" }) do
  approved[name] = wrapper(name, vim.env.RENORM_DATA .. "/tools/" .. name .. "/" .. name)
end
status(approved)
lint_config()
assert(vim.deep_equal(lint.linters_by_ft.markdown, { "markdownlint-cli2" }),
  "checked Markdown linter was not enabled")
assert(vim.deep_equal(lint.linters_by_ft.tex, { "chktex" }),
  "checked TeX linter was not enabled")
assert(lint.linters["markdownlint-cli2"].cmd == commands .. "/markdownlint-cli2",
  "Markdown linter did not use the checked wrapper")
assert(lint.linters.chktex.cmd == commands .. "/chktex",
  "TeX linter did not use the checked wrapper")

print("strict-consumers: ok")
