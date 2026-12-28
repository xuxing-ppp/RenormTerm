local lock = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/lazy-lock.json"), "\n"))
local function search_confirm(...)
  return require("renorm.files").search_confirm(...)
end

local plugins = {
  { "folke/lazy.nvim" },
  { "mason-org/mason.nvim" },
  { "folke/snacks.nvim", opts = {
    explorer = { enabled = true, replace_netrw = false },
    input = { expand = false },
    styles = { input = require("renorm.dialog").input_style },
    picker = { enabled = true, sources = {
      files = { hidden = true, exclude = { ".git" }, confirm = search_confirm },
      grep = { hidden = true, exclude = { ".git" }, confirm = search_confirm },
    } },
    image = { enabled = false },
  } },
  { "nvim-treesitter/nvim-treesitter", opts = {
    install_dir = vim.env.RENORM_DATA .. "/site",
  } },
  { "nvim-tree/nvim-web-devicons" },
  { "neovim/nvim-lspconfig" },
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
    delay = require("renorm.settings").hint_delay(),
    triggers = { { "<Space>", mode = "n" } },
    icons = { group = "", mappings = false },
  } },
}

local M = { lock = lock }

-- Only the installer manages core repositories. On a fresh install also
-- download a read-only seed for the first offline start.
function M.install()
  for _, spec in ipairs(plugins) do
    local pinned = assert(lock[spec[1]:match("[^/]+$")])
    spec.branch, spec.commit, spec.lazy = pinned.branch, pinned.commit, true
  end
  if vim.env.RENORM_PLUGIN_LOCK and not vim.uv.fs_lstat(vim.fs.dirname(vim.fn.stdpath("config")) .. "/editor") then
    local dir = vim.env.RENORM_CONFIG .. "/starter/"
    local pins = vim.json.decode(table.concat(vim.fn.readfile(dir .. "lazy-lock.json"), "\n"))
    local function seed(repo)
      local name = repo:match("[^/]+$")
      local pin = assert(pins[name])
      lock[name] = pin
      plugins[#plugins + 1] = { repo, branch = pin.branch, commit = pin.commit, lazy = true }
    end
    for _, spec in ipairs(dofile(dir .. "plugins.lua")) do
      seed(spec[1])
      for _, dependency in ipairs(spec.dependencies or {}) do seed(dependency) end
    end
  end
  return plugins
end

-- Keep core paths out of interactive Lazy, including explicitly targeted
-- update/build commands which can regenerate helptags even for local dirs.
function M.start()
  for _, spec in ipairs(plugins) do
    local name = spec[1]:match("[^/]+$")
    if name ~= "lazy.nvim" then vim.opt.rtp:prepend(vim.env.RENORM_DATA .. "/lazy/" .. name) end
  end
  for _, spec in ipairs(plugins) do
    local function start()
      local opts = type(spec.opts) == "function" and spec.opts() or spec.opts
      if spec.config then
        spec.config(spec, opts)
      elseif opts then
        local module = spec[1]:match("/(.+)$"):gsub("%.nvim$", "")
        require(module).setup(opts)
      end
    end
    if spec.event or spec.ft then
      vim.api.nvim_create_autocmd(spec.event or "FileType", { pattern = spec.ft, once = true, callback = start })
    else
      start()
    end
  end
end

return M
