local lock = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/lazy-lock.json"), "\n"))
local features = require("renorm.features")
local project = require("renorm.project")
local toolcfg = require("renorm.toolcfg")
local function search_confirm(...)
  return require("renorm.files").search_confirm(...)
end

local markdownlint_config = toolcfg.public_file("markdownlint-cli2", "markdownlint-cli2.jsonc")
local function markdownlint_lint_args()
  local args = {}
  if markdownlint_config then vim.list_extend(args, { "--config", markdownlint_config }) end
  vim.list_extend(args, { "--no-globs", "-" })
  return args
end

-- A disabled formatter must not fall back to an LSP formatter. Per-filetype
-- format options let us return no formatter while explicitly disabling that
-- fallback, without changing unrelated languages.
local formatter_commands = {
  ruff_format = "ruff",
  ["markdownlint-cli2"] = "markdownlint-cli2",
  shfmt = "shfmt",
  stylua = "stylua",
  taplo = "taplo",
  ["tex-fmt"] = "tex-fmt",
}

local formatter_overrides = {
  ["markdownlint-cli2"] = {
    args = function(_, ctx)
      local args = {}
      if markdownlint_config then vim.list_extend(args, { "--config", markdownlint_config }) end
      vim.list_extend(args, { "--fix", "--no-globs", ":" .. ctx.filename })
      return args
    end,
    cwd = function() return project.root() end,
    tmpfile_format = vim.fs.dirname(vim.fn.tempname()) .. "/.conform.$RANDOM.$FILENAME",
  },
}

-- Conform requires formatter names in formatters_by_ft. Checked executable
-- overrides belong in the formatter definitions so built-in arguments remain.
local formatters = {}
for name, executable in pairs(formatter_commands) do
  local command = features.executable(executable)
  if command then
    formatters[name] = vim.tbl_extend("force",
      formatter_overrides[name] or {}, { command = command })
  end
end

local function formatters_for(filetype, names)
  return function()
    local spec = { lsp_format = "never" }
    if features.component(filetype, "formatter") then
      local index = 1
      for _, name in ipairs(names) do
        if formatters[name] then
          spec[index] = name
          index = index + 1
        end
      end
    end
    return spec
  end
end

local function lsp_formatters_for(filetype)
  return function()
    if not features.component(filetype, "formatter") then
      return { lsp_format = "never" }
    end
    for _, required in ipairs(features.component_requires(filetype, "formatter")) do
      if not features.component(filetype, required) then
        return { lsp_format = "never" }
      end
    end
    return { lsp_format = "fallback" }
  end
end

local formatters_by_ft = {
  python = formatters_for("python", { "ruff_format" }),
  markdown = formatters_for("markdown", { "markdownlint-cli2" }),
  sh = formatters_for("sh", { "shfmt" }),
  lua = formatters_for("lua", { "stylua" }),
  toml = formatters_for("toml", { "taplo" }),
  tex = formatters_for("tex", { "tex-fmt" }),
  plaintex = formatters_for("plaintex", { "tex-fmt" }),
  -- BibTeX remains LSP-only; never let TexLab formatting bypass the
  -- LaTeX Formatter component when it is disabled.
  bib = formatters_for("bib", {}),
}
for _, filetype in ipairs(features.component_filetypes("formatter", "lsp")) do
  formatters_by_ft[filetype] = lsp_formatters_for(filetype)
end

local plugins = {
  { "folke/lazy.nvim" },
  { "folke/snacks.nvim", priority = 1000, lazy = false, opts = {
    explorer = { enabled = true, replace_netrw = false },
    input = { expand = false },
    styles = { input = require("renorm.dialog").input_style },
    picker = { enabled = true, sources = {
      files = { hidden = true, exclude = { ".git" }, confirm = search_confirm },
      grep = { hidden = true, exclude = { ".git" }, confirm = search_confirm },
    } },
    image = { enabled = false },
  } },
  { "nvim-treesitter/nvim-treesitter", lazy = false, opts = {
    install_dir = vim.env.RENORM_DATA .. "/site",
  } },
  { "nvim-tree/nvim-web-devicons" },
  { "neovim/nvim-lspconfig", lazy = false },
  { "mason-org/mason.nvim", cmd = { "Mason", "MasonInstall" }, opts = {
    install_root_dir = vim.env.RENORM_DATA .. "/mason",
    PATH = "skip",
  } },
  { "saghen/blink.cmp", event = "InsertEnter", opts = {
    keymap = { preset = "default" },
    fuzzy = { implementation = "lua" },
    sources = { default = { "lsp", "path", "snippets", "buffer" } },
  } },
  { "stevearc/conform.nvim", cmd = "ConformInfo", opts = {
    formatters = formatters,
    formatters_by_ft = formatters_by_ft,
    default_format_opts = { lsp_format = "fallback" },
  } },
  { "mfussenegger/nvim-lint", ft = { "markdown", "tex", "plaintex" }, config = function()
    local lint = require("lint")
    if features.language("markdown", "linter") then
      local command = features.executable("markdownlint-cli2")
      local linter = lint.linters["markdownlint-cli2"]
      if command and linter then
        linter.cmd = command
        linter.args = markdownlint_lint_args()
        linter.cwd = project.root()
        lint.linters_by_ft.markdown = { "markdownlint-cli2" }
        vim.api.nvim_create_autocmd({ "BufEnter", "BufWritePost" }, {
          pattern = "*.md",
          callback = function() lint.try_lint() end,
        })
      end
    end
    if features.language("latex", "linter") then
      local command = features.executable("chktex")
      local linter = lint.linters.chktex
      if command and linter then
        linter.cmd = command
        lint.linters_by_ft.tex = { "chktex" }
        lint.linters_by_ft.plaintex = { "chktex" }
        vim.api.nvim_create_autocmd({ "BufEnter", "BufWritePost" }, {
          pattern = "*.tex",
          callback = function() lint.try_lint() end,
        })
      end
    end
  end },
  { "linux-cultist/venv-selector.nvim", ft = "python", opts = function()
    local opts = {
      options = { picker = "snacks", enable_cached_venvs = true, cached_venv_automatic_activation = true },
      search = {},
    }
    local conda = vim.env.CONDA_EXE or vim.fn.exepath("conda")
    if conda ~= "" then
      local base = vim.fs.dirname(vim.fs.dirname(vim.fn.resolve(conda)))
      for name, location in pairs({ base = base .. "/bin", envs = base .. "/envs" }) do
        if vim.fn.isdirectory(location) == 1 then
          opts.search["conda_install_" .. name] = {
            command = "$FD '(^|/)python$' " .. vim.fn.shellescape(location)
              .. " --full-path --max-depth 3 --color never",
            type = "anaconda",
          }
        end
      end
    end
    return opts
  end },
  { "MeanderingProgrammer/render-markdown.nvim", ft = "markdown", config = function()
    require("renorm.markdown").setup(false)
  end },
  { "nvim-mini/mini.pairs", event = "InsertEnter", opts = {
    -- Only pair before whitespace (including EOL), closing brackets or punctuation.
    mappings = {
      ["("] = { neigh_pattern = "^[^\\].*[%s%)%]%},;:]$" },
      ["["] = { neigh_pattern = "^[^\\].*[%s%)%]%},;:]$" },
      ["{"] = { neigh_pattern = "^[^\\].*[%s%)%]%},;:]$" },
    },
  } },
  { "lewis6991/gitsigns.nvim", event = { "BufReadPre", "BufNewFile" }, opts = {} },
  { "akinsho/bufferline.nvim", event = "VimEnter", config = function(_, opts)
    require("bufferline").setup(opts)
    if vim.env.RENORM_WORKSPACE then
      vim.o.tabline = "%!v:lua.require'renorm.terminals'.tabline()"
    end
  end, opts = {
    options = {
      show_buffer_icons = true,
      persist_buffer_sort = false,
      show_buffer_close_icons = true,
      -- RenormTerm fits every tab label to a display-width budget so the type
      -- indicator survives; Bufferline's own truncation would cut
      -- them or drop the file extension. Its duplicate-name prefixes are
      -- derived from fitted labels, so duplicate file basenames are
      -- disambiguated in tab_label instead.
      truncate_names = false,
      show_duplicate_prefix = false,
      name_formatter = function(buf) return require("renorm.terminals").tab_label(buf.bufnr) or buf.name end,
      get_element_icon = function(opts) return require("renorm.terminals").tab_icon(opts) end,
      sort_by = function(a, b) return require("renorm.terminals").sort(a, b) end,
      custom_areas = {
        right = function()
          local terminals = package.loaded["renorm.terminals"]
          local indicator = terminals and terminals.zoom_indicator()
          return indicator and { indicator } or {}
        end,
      },
      close_command = function(buf)
        require("renorm.menu").close()
        require("renorm.terminals").close(buf)
      end,
      right_mouse_command = function(buf)
        require("renorm.terminals").menu(buf, vim.fn.getmousepos())
      end,
      left_mouse_command = function(buf)
        local tabs = require("renorm.terminals")
        if vim.env.RENORM_WORKSPACE then tabs.press(buf) else tabs.click(buf) end
      end,
    },
  } },
  { "folke/which-key.nvim", opts = {
    delay = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/../shortcuts.json"), "\n")).delay,
    triggers = { { "<Space>", mode = "n" } },
    icons = { group = "", mappings = false },
  } },
}
for _, spec in ipairs(plugins) do
  local name = spec[1]:match("[^/]+$")
  local pinned = assert(lock[name], name)
  spec.branch, spec.commit = pinned.branch, pinned.commit
  if vim.env.RENORM_BOOTSTRAP == "1" then spec.lazy = true end
end
return plugins
