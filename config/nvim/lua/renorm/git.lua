local M = {}

function M.open()
  local root = vim.fs.root(require("renorm.project").root(), ".git")
  if not root then
    vim.notify("No Git repository for this file", vim.log.levels.WARN)
    return
  end
  local state = vim.fn.stdpath("state") .. "/lazygit"
  vim.fn.mkdir(state, "p", 448)
  Snacks.lazygit({
    cwd = root,
    configure = false,
    env = { CONFIG_DIR = state, LG_CONFIG_FILE = vim.env.RENORM_ROOT .. "/config/lazygit/config.yml" },
    win = { on_close = function()
      vim.schedule(function()
        vim.cmd.checktime()
        require("renorm.files").refresh()
      end)
    end },
  })
end

return M
