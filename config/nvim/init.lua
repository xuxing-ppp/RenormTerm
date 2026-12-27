local source = debug.getinfo(1, "S").source:sub(2)
local config = vim.fn.fnamemodify(source, ":p:h")
vim.opt.rtp:prepend(config)
local bootstrap = vim.env.RENORM_BOOTSTRAP
local usercfg = not bootstrap and require("renorm.usercfg")
if usercfg then usercfg.start() end
vim.g.mapleader = " "
vim.g.maplocalleader = "\\"
vim.opt.number = true
vim.opt.cursorline = true
vim.opt.signcolumn = "yes"
vim.opt.splitright = true
vim.opt.splitbelow = true
vim.opt.mouse = "a"
vim.opt.timeoutlen = 350
vim.opt.whichwrap:append({ "<", ">", "[", "]" })
vim.opt.backupdir:remove(".")

require("renorm.clipboard").setup()

local data = vim.env.RENORM_DATA or (vim.fn.stdpath("data") .. "/runtime")
vim.env.RENORM_DATA = data
vim.env.RENORM_CONFIG = config
require("renorm.settings").load()
vim.opt.rtp:prepend(data .. "/site")
require("renorm.palette").setup()

if vim.env.RENORM_BROWSE_RESULT then
  vim.opt.rtp:prepend(data .. "/lazy/snacks.nvim")
  require("snacks").setup({
    explorer = { enabled = true, replace_netrw = false },
    input = { expand = false },
    styles = { input = require("renorm.dialog").input_style },
  })
  vim.api.nvim_create_autocmd("VimEnter", {
    once = true,
    callback = function() require("renorm.files").browse(vim.env.RENORM_BROWSE_START) end,
  })
  return
end

vim.opt.rtp:prepend(data .. "/lazy/lazy.nvim")
require("lazy").setup({
  spec = require("renorm.plugins"),
  local_spec = not bootstrap,
  root = data .. "/lazy",
  lockfile = vim.env.RENORM_PLUGIN_LOCK or (config .. "/lazy-lock.json"),
  install = { missing = false },
  checker = { enabled = false },
  change_detection = { enabled = false },
  rocks = { enabled = false },
  performance = { rtp = { reset = false } },
})
if bootstrap ~= "1" then
  require("renorm.editor").setup()
end
if usercfg then
  local ok, failure = pcall(usercfg.finish)
  if not ok then
    vim.notify("RenormTerm user configuration could not be loaded: " .. tostring(failure), vim.log.levels.WARN)
  end
  usercfg.setup_ftplugin()
end
