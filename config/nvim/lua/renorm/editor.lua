local M = {}

local function help()
  Snacks.win({
    title = " RenormTerm 快捷键 ",
    enter = true,
    width = 0.92,
    height = 0.88,
    bo = { modifiable = false, bufhidden = "wipe" },
    wo = { wrap = true, linebreak = true },
    keys = { q = "close", ["<Esc>"] = "close" },
    text = {
      "编辑器普通模式 · 按键依次按",
      "",
      "空格 e       打开或关闭文件树",
      "空格 f f     查找文件",
      "空格 s g     搜索文件内容",
      "空格 g g     打开 Git 面板",
      "空格 p p     打开或关闭排版预览",
      "空格 p m     Markdown 实时文本预览",
      "空格 t       打开或回到项目终端",
      ":bd          关闭当前文件标签",
      "",
      "工作区 · 先按 Ctrl-g",
      "",
      "v / s        在下方 / 右侧新开普通终端",
      "h j k l      在面板之间切换",
      "n / p        切换到下一 / 上一工作区标签",
      "z            切换面板全屏",
      "x            关闭当前面板",
      "d            离开工作区并保留运行中的编辑器和终端",
      "",
      "出现 Waiting to run 时，按 Enter 启动恢复的面板。",
      "按 q 或 Esc 关闭本说明。",
    },
  })
end

function M.setup()
  local map = vim.keymap.set
  local project = require("renorm.project")
  local function create(name, callback, opts)
    vim.api.nvim_create_user_command("Ide" .. name, callback, opts or {})
  end
  create("Files", function(opts) require("renorm.files").toggle(opts.args) end, { nargs = "?", complete = "dir" })
  create("Preview", function(opts) require("renorm.preview").toggle(opts.args) end, { nargs = "?", complete = "file" })
  create("Git", function() require("renorm.git").open() end)
  create("Help", help)
  create("Workspace", function(opts) project.session(opts.args) end, {
    nargs = 1, complete = function() return { "save", "restore" } end,
  })
  map("n", "<leader>?", "<cmd>IdeHelp<cr>", { desc = "快捷键说明" })
  map("n", "<leader>e", "<cmd>IdeFiles<cr>", { desc = "打开或关闭文件树" })
  map("n", "<leader>ff", function() Snacks.picker.files({ cwd = project.root() }) end, { desc = "查找文件" })
  map("n", "<leader>sg", function() Snacks.picker.grep({ cwd = project.root() }) end, { desc = "搜索文件内容" })
  map("n", "<leader>pp", "<cmd>IdePreview<cr>", { desc = "打开或关闭排版预览" })
  map("n", "<leader>gg", "<cmd>IdeGit<cr>", { desc = "打开 Git 面板" })
  map("n", "<leader>cf", function() require("conform").format() end, { desc = "格式化文件" })
  map("n", "<leader>cv", "<cmd>VenvSelect<cr>", { desc = "选择 Python 解释器" })
  map("n", "<leader>xx", vim.diagnostic.setloclist, { desc = "查看诊断" })
  map("n", "<leader>ws", "<cmd>IdeWorkspace save<cr>", { desc = "保存编辑布局" })
  map("n", "<leader>wr", "<cmd>IdeWorkspace restore<cr>", { desc = "恢复编辑布局" })
  local function project_shell() require("renorm.workspace").shell() end
  map("n", "<leader>t", project_shell, { desc = "打开或回到项目终端" })
  map("n", "<leader>wt", project_shell, { desc = "打开或回到项目终端" })
  vim.api.nvim_create_autocmd("FileType", {
    pattern = "markdown",
    callback = function(ev)
      map("n", "<leader>pm", "<cmd>RenderMarkdown preview<cr>", {
        buffer = ev.buf, desc = "Markdown 实时文本预览",
      })
    end,
  })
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
