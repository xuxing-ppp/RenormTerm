local source = debug.getinfo(1, "S").source:sub(2)
local config = vim.fn.fnamemodify(source, ":p:h")
vim.opt.rtp:prepend(config)
local bootstrap = vim.env.RENORM_BOOTSTRAP
vim.g.mapleader = " "
vim.g.maplocalleader = "\\"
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
local core = require("renorm.plugins")
local options = {
  local_spec = false,
  pkg = { enabled = false },
  install = { missing = false },
  checker = { enabled = false },
  change_detection = { enabled = false },
  rocks = { enabled = false },
  performance = { rtp = { reset = false } },
}
if bootstrap == "1" then
  options.spec = core.install()
  options.root = data .. "/lazy"
  options.lockfile = vim.env.RENORM_PLUGIN_LOCK or (config .. "/lazy-lock.json")
  require("lazy").setup(options)
  return
end

core.start()
if not bootstrap then require("renorm.personal").setup(options, core.lock) end
require("renorm.editor").setup()
if not bootstrap then require("renorm.personal").load() end
