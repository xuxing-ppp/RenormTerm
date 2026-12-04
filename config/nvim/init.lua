local source = debug.getinfo(1, "S").source:sub(2)
local config = vim.fn.fnamemodify(source, ":p:h")
vim.opt.rtp:prepend(config)
vim.g.mapleader = " "
vim.g.maplocalleader = "\\"
vim.opt.number = true
vim.opt.cursorline = true
vim.opt.signcolumn = "yes"
vim.opt.splitright = true
vim.opt.splitbelow = true
vim.opt.mouse = "a"
vim.opt.timeoutlen = 350
vim.opt.backupdir:remove(".")

if vim.env.SSH_CONNECTION then
  local osc52 = require("vim.ui.clipboard.osc52")
  local allowed = vim.env.RENORM_CLIPBOARD_READ == "1"
  local notified = false
  local function paste(register)
    if allowed then
      return osc52.paste(register)
    end
    return function()
      if not notified then
        notified = true
        vim.notify(
          "Remote clipboard read is off for safety.\n"
            .. "Use Cmd+V (macOS), Ctrl+Shift+V (Linux), or your terminal's Paste action.\n"
            .. "To enable it, open RenormTerm Manager > Overview > Allow Remote Clipboard Read, then restart the workspace.\n"
            .. "The terminal client must also allow OSC 52 reads. Enabling lets other programs read sensitive clipboard contents.",
          vim.log.levels.WARN
        )
      end
      return 0
    end
  end
  vim.g.clipboard = {
    name = "OSC 52",
    copy = { ["+"] = osc52.copy("+"), ["*"] = osc52.copy("*") },
    paste = { ["+"] = paste("+"), ["*"] = paste("*") },
  }
end

local data = vim.env.RENORM_DATA or (vim.fn.stdpath("data") .. "/runtime")
vim.env.RENORM_DATA = data
vim.env.RENORM_CONFIG = config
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
  root = data .. "/lazy",
  lockfile = vim.env.RENORM_PLUGIN_LOCK or (config .. "/lazy-lock.json"),
  install = { missing = false },
  checker = { enabled = false },
  change_detection = { enabled = false },
  rocks = { enabled = false },
  performance = { rtp = { reset = false } },
})
if vim.env.RENORM_BOOTSTRAP ~= "1" then
  local overrides = vim.fn.fnamemodify(vim.fn.stdpath("config"), ":h") .. "/local.lua"
  if vim.fn.filereadable(overrides) == 1 then dofile(overrides) end
  require("renorm.editor").setup()
end
