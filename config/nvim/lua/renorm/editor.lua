local M = {}

function M.setup()
  local map = vim.keymap.set
  local terminals = require("renorm.terminals")
  map("x", "<D-c>", '"+y', { desc = "Copy to system clipboard" })
  map("x", "<C-S-c>", '"+y', { desc = "Copy to system clipboard" })
  terminals.setup()
  require("renorm.file_tabs").setup()
  require("renorm.sync").setup()
  if vim.env.RENORM_WORKSPACE then require("renorm.ex").setup() end
  local function create(name, callback, opts)
    vim.api.nvim_create_user_command("Ide" .. name, callback, opts or {})
  end
  create("Files", function(opts) require("renorm.files").toggle(opts.args) end, { nargs = "?", complete = "dir" })
  for name, mode in pairs({ Preview = "auto", PdfPreview = "pdf", LivePreview = "live",
    MarkdownPreview = "markdown" }) do
    create(name, function(opts) require("renorm.preview").command(opts.args, mode) end,
      { nargs = "?", complete = "file" })
  end
  create("Compile", function(opts) require("renorm.compile").compile(opts.args) end,
    { nargs = "?", complete = "file" })
  create("Git", function() require("renorm.git").open() end)
  create("TerminalRename", terminals.rename)
  create("TerminalPersistent", function() terminals.action("terminal_persistent") end)
  create("TabIcons", require("renorm.settings").command, { nargs = "?" })
  create("FileTabs", require("renorm.settings").file_tabs_command, { nargs = "?" })
  create("PreviewPin", function(opts) require("renorm.preview").pin_command(opts.args) end, { nargs = "?" })
  require("renorm.welcome").setup(require("renorm.keys").setup())
  vim.diagnostic.config({ update_in_insert = false, virtual_text = false })
  vim.api.nvim_create_autocmd("LspAttach", {
    callback = function(ev)
      map("n", "gd", vim.lsp.buf.definition, { buffer = ev.buf, desc = "Definition" })
      local client = vim.lsp.get_client_by_id(ev.data.client_id)
      if client and client.name == "tinymist" then
        vim.diagnostic.config({ update_in_insert = false, virtual_text = false }, vim.lsp.diagnostic.get_namespace(client.id))
      end
    end,
  })
  vim.lsp.config("tinymist", {
    root_dir = require("renorm.project").root(),
    settings = {
      formatterMode = "typstyle",
      exportPdf = "never",
      outputPath = require("renorm.preview").export_dir() .. "/$dir/$name",
    },
  })
  vim.lsp.config("ruff", { on_attach = function(client) client.server_capabilities.hoverProvider = false end })
  vim.lsp.config("clangd", { filetypes = { "c", "cpp", "objc", "objcpp", "cuda" } })
  local servers = require("renorm.features").lsp_servers()
  vim.lsp.enable(servers or { "bashls", "clangd", "jsonls", "lua_ls", "marksman", "pyright",
    "ruff", "taplo", "tinymist" })
  require("renorm.tinymist").setup()

  vim.api.nvim_create_autocmd("FileType", {
    pattern = { "bash", "sh", "c", "cpp", "cuda", "diff", "json", "lua", "markdown", "python", "toml", "typst" },
    callback = function(ev)
      pcall(vim.treesitter.start, ev.buf, ev.match == "cuda" and "cpp" or nil)
    end,
  })
end

return M
