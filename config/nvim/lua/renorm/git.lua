local M = {}

local function restore(buf, win)
  if not vim.api.nvim_win_is_valid(win)
    or vim.api.nvim_win_get_buf(win) ~= buf
    or vim.api.nvim_get_current_win() ~= win
    or vim.fn.mode() ~= "n" then
    return
  end
  vim.cmd.startinsert()
end

-- Return to Terminal mode after a Visual yank in the Lazygit buffer.
local function attach(term)
  vim.api.nvim_create_autocmd("TextYankPost", {
    buffer = term.buf,
    callback = function()
      if not vim.v.event.visual then
        return
      end
      local buf = vim.api.nvim_get_current_buf()
      local win = vim.api.nvim_get_current_win()
      vim.schedule(function() restore(buf, win) end)
    end,
  })
end

M.attach = attach

function M.open()
  local features = require("renorm.features")
  if not features.enabled("git") then
    return features.notify("git")
  end
  if not features.executable("lazygit") then
    vim.notify("Git Integration is not installed. Install or activate it in RenormTerm Manager.", vim.log.levels.WARN)
    return
  end
  local root = vim.fs.root(require("renorm.project").root(), ".git")
  if not root then
    vim.notify("No Git repository for this file", vim.log.levels.WARN)
    return
  end
  local config = vim.env.RENORM_ROOT .. "/config/lazygit/config.yml"
  if vim.env.SSH_CONNECTION then
    config = config .. "," .. vim.env.RENORM_ROOT .. "/config/lazygit/ssh.yml"
  end
  local state = vim.fn.stdpath("state") .. "/lazygit"
  vim.fn.mkdir(state, "p", 448)
  Snacks.lazygit({
    cwd = root,
    configure = false,
    env = { CONFIG_DIR = state, LG_CONFIG_FILE = config },
    win = {
      on_buf = attach,
      on_close = function()
        vim.schedule(function()
          vim.cmd.checktime()
          require("renorm.files").refresh()
        end)
      end,
    },
  })
end

return M
