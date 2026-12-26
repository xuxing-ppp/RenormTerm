local M = {}

-- Up/Down keep their native motion until the first/last display line, then
-- traverse any remaining wrapped rows before moving to the document edge.
local function vertical_edge(insert, down)
  return function()
    local native = down and "<Down>" or "<Up>"
    if vim.v.count > 0 or vim.bo.buftype ~= "" then return native end
    local win = vim.api.nvim_get_current_win()
    local cursor = vim.api.nvim_win_get_cursor(win)
    if not down then
      if cursor[1] > 1 then return native end
      if vim.wo.wrap then
        local row = vim.fn.screenpos(win, cursor[1], cursor[2] + 1).row
        if row ~= vim.fn.screenpos(win, 1, 1).row then return insert and "<C-o>gk" or "gk" end
      end
      return insert and "<C-Home>" or "gg0"
    end
    local last = vim.api.nvim_buf_line_count(0)
    if cursor[1] < last then return native end
    if vim.wo.wrap then
      local row = vim.fn.screenpos(win, cursor[1], cursor[2] + 1).row
      local lastrow = vim.fn.screenpos(win, last, math.max(1, #vim.fn.getline(last))).row
      if row ~= lastrow then return insert and "<C-o>gj" or "gj" end
    end
    return "<C-End>"
  end
end

function M.setup()
  local map = vim.keymap.set
  local terminals = require("renorm.terminals")
  map("x", "<D-c>", '"+y', { desc = "Copy to system clipboard" })
  map("x", "<C-S-c>", '"+y', { desc = "Copy to system clipboard" })
  for _, insert in ipairs({ false, true }) do
    map(insert and "i" or "n", "<Up>", vertical_edge(insert, false), { expr = true })
    map(insert and "i" or "n", "<Down>", vertical_edge(insert, true), { expr = true })
  end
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
  local public_defaults = {
    formatterMode = "typstyle",
    exportPdf = "never",
    outputPath = require("renorm.preview").export_dir() .. "/$dir/$name",
  }
  local toolcfg = require("renorm.toolcfg")
  vim.lsp.config("tinymist", {
    root_dir = require("renorm.project").root(),
    settings = toolcfg.lsp_settings("tinymist", public_defaults) or public_defaults,
  })
  for _, server in ipairs({
    "pyright", "lua_ls", "bashls", "jsonls", "texlab",
  }) do
    local current = vim.lsp.config[server]
    local defaults = type(current) == "table" and type(current.settings) == "table"
      and current.settings or {}
    local settings = toolcfg.lsp_settings(server, defaults)
    if settings then vim.lsp.config(server, { settings = settings }) end
  end
  toolcfg.notify_warnings()
  vim.lsp.config("ruff", { on_attach = function(client) client.server_capabilities.hoverProvider = false end })
  vim.lsp.config("clangd", { filetypes = { "c", "cpp", "objc", "objcpp", "cuda" },
    cmd = { "clangd", "--enable-config" } })
  local features = require("renorm.features")
  local servers = features.lsp_servers() or { "bashls", "clangd", "jsonls", "lua_ls", "marksman", "pyright",
    "ruff", "taplo", "tinymist" }
  local enabled = {}
  for _, server in ipairs(servers) do
    local cmd = features.lsp_command(server)
    if cmd then
      local current = vim.lsp.config[server] or {}
      local arguments = type(current.cmd) == "table" and current.cmd or {}
      local extra = server == "jsonls" and { "--stdio" } or vim.list_slice(arguments, 2)
      vim.lsp.config(server, { cmd = vim.list_extend({ cmd }, extra) })
      enabled[#enabled + 1] = server
    end
  end
  vim.lsp.enable(enabled)
  require("renorm.tinymist").setup()

  vim.api.nvim_create_autocmd("FileType", {
    pattern = { "bash", "sh", "c", "cpp", "cuda", "diff", "json", "lua", "markdown", "python", "toml", "typst" },
    callback = function(ev)
      pcall(vim.treesitter.start, ev.buf, ev.match == "cuda" and "cpp" or nil)
    end,
  })
end

return M
