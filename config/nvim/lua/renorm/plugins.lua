local lock = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/lazy-lock.json"), "\n"))
local plugins = {
  { "folke/lazy.nvim" },
  { "folke/snacks.nvim", priority = 1000, lazy = false, opts = {
    explorer = { enabled = true, replace_netrw = false },
    picker = { enabled = true, sources = {
      files = { hidden = true, exclude = { ".git" } },
      grep = { hidden = true, exclude = { ".git" } },
    } },
    image = { enabled = false },
  } },
  { "nvim-treesitter/nvim-treesitter", lazy = false, opts = {
    install_dir = vim.env.RENORM_DATA .. "/site",
  } },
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
    formatters_by_ft = {
      python = { "ruff_format" }, markdown = { "markdownlint-cli2" },
      sh = { "shfmt" }, lua = { "stylua" },
    },
    default_format_opts = { lsp_format = "fallback" },
  } },
  { "mfussenegger/nvim-lint", ft = "markdown", config = function()
    local lint = require("lint")
    lint.linters_by_ft.markdown = { "markdownlint-cli2" }
    vim.api.nvim_create_autocmd({ "BufEnter", "BufWritePost" }, {
      pattern = "*.md",
      callback = function() lint.try_lint() end,
    })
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
  { "MeanderingProgrammer/render-markdown.nvim", ft = "markdown", opts = {} },
  { "nvim-mini/mini.pairs", event = "InsertEnter", opts = {} },
  { "lewis6991/gitsigns.nvim", event = { "BufReadPre", "BufNewFile" }, opts = {} },
  { "akinsho/bufferline.nvim", event = "VimEnter", opts = {
    options = { show_buffer_icons = false, show_buffer_close_icons = false },
  } },
  { "folke/which-key.nvim", event = "VeryLazy", opts = {
    icons = { group = "", mappings = false },
    spec = {
      { "<leader>c", group = "代码与环境" },
      { "<leader>f", group = "文件" },
      { "<leader>g", group = "Git" },
      { "<leader>p", group = "预览" },
      { "<leader>s", group = "搜索" },
      { "<leader>w", group = "工作区" },
      { "<leader>x", group = "诊断" },
    },
  } },
}
for _, spec in ipairs(plugins) do
  local name = spec[1]:match("[^/]+$")
  local pinned = assert(lock[name], name)
  spec.branch, spec.commit = pinned.branch, pinned.commit
  if vim.env.RENORM_BOOTSTRAP == "1" then spec.lazy = true end
end
return plugins
