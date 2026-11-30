local M = {}

function M.open()
  if not require("renorm.features").enabled("git") then
    return require("renorm.features").notify("git")
  end
  if vim.fn.executable("lazygit") ~= 1 then
    vim.notify("Git Integration is not installed. Install it in RenormTerm Manager.", vim.log.levels.WARN)
    return
  end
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
