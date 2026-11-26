local M = {}

function M.setup()
  local map = vim.keymap.set
  local project = require("renorm.project")
  local function create(name, callback, opts)
    vim.api.nvim_create_user_command("Ide" .. name, callback, opts or {})
  end
  create("Files", function(opts) require("renorm.files").toggle(opts.args) end, { nargs = "?", complete = "dir" })
  create("Preview", function(opts) require("renorm.preview").toggle(opts.args) end, { nargs = "?", complete = "file" })
  create("Git", function() require("renorm.git").open() end)
  create("Workspace", function(opts) project.session(opts.args) end, {
    nargs = 1, complete = function() return { "save", "restore" } end,
  })
  map("n", "<leader>e", "<cmd>IdeFiles<cr>", { desc = "Files" })
  map("n", "<leader>ff", function() Snacks.picker.files({ cwd = project.root() }) end, { desc = "Find files" })
  map("n", "<leader>sg", function() Snacks.picker.grep({ cwd = project.root() }) end, { desc = "Search contents" })
  map("n", "<leader>pp", "<cmd>IdePreview<cr>", { desc = "Toggle preview" })
  map("n", "<leader>gg", "<cmd>IdeGit<cr>", { desc = "Source control" })
  map("n", "<leader>cf", function() require("conform").format() end, { desc = "Format buffer" })
  map("n", "<leader>cv", "<cmd>VenvSelect<cr>", { desc = "Python interpreter" })
  map("n", "<leader>xx", vim.diagnostic.setloclist, { desc = "Diagnostics" })
  map("n", "<leader>ws", "<cmd>IdeWorkspace save<cr>", { desc = "Save editor layout" })
  map("n", "<leader>wr", "<cmd>IdeWorkspace restore<cr>", { desc = "Restore editor layout" })
  map("n", "<leader>wt", function() require("renorm.workspace").shell() end, { desc = "Project shell" })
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
  vim.lsp.config("tinymist", { settings = {
    formatterMode = "typstyle",
    exportPdf = "never",
    outputPath = require("renorm.preview").export_dir() .. "/$name",
  } })
  vim.lsp.config("ruff", { on_attach = function(client) client.server_capabilities.hoverProvider = false end })
  vim.lsp.config("clangd", { filetypes = { "c", "cpp", "objc", "objcpp", "cuda" } })
  vim.lsp.enable({ "bashls", "clangd", "jsonls", "lua_ls", "marksman", "pyright", "ruff", "taplo", "tinymist" })

  vim.api.nvim_create_autocmd("FileType", {
    pattern = { "bash", "sh", "c", "cpp", "cuda", "diff", "json", "lua", "markdown", "python", "toml", "typst" },
    callback = function(ev)
      pcall(vim.treesitter.start, ev.buf, ev.match == "cuda" and "cpp" or nil)
    end,
  })
end

return M
