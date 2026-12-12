local data = vim.env.RENORM_DATA
local config = vim.fn.fnamemodify(debug.getinfo(1, "S").source:sub(2), ":p:h")
vim.opt.runtimepath:prepend(config)
vim.opt.runtimepath:prepend(data .. "/site")
vim.opt.runtimepath:prepend(data .. "/lazy/render-markdown.nvim")
require("renorm.settings").load()
vim.opt.loadplugins = false
vim.opt.modeline = false
vim.opt.swapfile = false
vim.opt.undofile = false
vim.opt.autoread = true
vim.opt.readonly = true
vim.opt.modifiable = false
vim.opt.laststatus = 0
vim.opt.showtabline = 0
vim.opt.mouse = "a"
vim.opt.linebreak = true
vim.opt.signcolumn = "no"

vim.cmd.filetype("plugin on")
vim.cmd.syntax("enable")
require("renorm.markdown").setup(true)
-- The pinned plugin registers its FileType handler in this runtime file.
vim.cmd.runtime("plugin/render-markdown.lua")
local state_path = vim.env.RENORM_PREVIEW_STATE
local function mark_ready()
  if not state_path then return end
  local ready = vim.fs.dirname(state_path) .. "/ready"
  local ok, fd = pcall(io.open, ready, "w")
  if ok and fd then fd:close() end
end
local function save()
  if not state_path then return end
  local state = { view = vim.fn.winsaveview(), search = vim.fn.getreg("/") }
  local temporary = state_path .. ".tmp"
  -- The owning preview can be disposed while this viewer is shutting down.
  -- Missing resources are a normal shutdown condition, not an editor error.
  local ok = pcall(vim.fn.writefile, { vim.json.encode(state) }, temporary)
  if ok and vim.uv.fs_rename(temporary, state_path) then return end
  pcall(vim.fn.delete, temporary)
end
vim.keymap.set("n", "q", "<Cmd>quit<CR>")
vim.keymap.set("n", "<Esc>", "<Cmd>nohlsearch<CR>")
local timer = vim.uv.new_timer()
vim.api.nvim_create_autocmd("VimEnter", { once = true, callback = function()
  vim.bo.filetype = "markdown"
  vim.treesitter.start(0, "markdown")
  vim.wo.conceallevel = 3
  vim.wo.concealcursor = "nvic"
  if state_path and vim.fn.filereadable(state_path) == 1 then
    local ok, state = pcall(function() return vim.json.decode(vim.fn.readfile(state_path)[1]) end)
    if ok and type(state) == "table" then
      if type(state.view) == "table" then pcall(vim.fn.winrestview, state.view) end
      if type(state.search) == "string" then vim.fn.setreg("/", state.search) end
    end
  end
  save()
  mark_ready()
  vim.api.nvim_create_autocmd({ "CursorMoved", "WinScrolled", "CmdlineLeave", "BufReadPost" }, {
    callback = function() vim.schedule(save) end,
  })
  timer:start(500, 500, vim.schedule_wrap(function()
    vim.cmd.checktime()
  end))
end })
vim.api.nvim_create_autocmd("VimLeavePre", { once = true, callback = function()
  save()
  timer:stop()
  timer:close()
end })
