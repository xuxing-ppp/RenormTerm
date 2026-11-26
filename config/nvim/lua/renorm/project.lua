local M = {}

function M.root(buf)
  local path = vim.api.nvim_buf_get_name(buf or 0)
  if path ~= "" and vim.bo[buf or 0].buftype == "" then
    return vim.fs.root(path, { ".git", "pyproject.toml", "compile_commands.json", "typst.toml" })
      or vim.fs.dirname(path)
  end
  return vim.fs.root(vim.fn.getcwd(), { ".git", "pyproject.toml", "compile_commands.json", "typst.toml" })
    or vim.fn.getcwd()
end

function M.session(action)
  local dir = vim.fn.stdpath("state") .. "/workspaces"
  local file = dir .. "/" .. vim.fn.sha256(vim.fn.getcwd()) .. ".vim"
  if action == "save" then
    vim.fn.mkdir(dir, "p", 448)
    vim.opt.sessionoptions = { "buffers", "curdir", "folds", "tabpages", "winsize" }
    vim.cmd.mksession({ args = { file }, bang = true })
  elseif vim.fn.filereadable(file) == 1 then
    vim.cmd.source({ args = { file } })
  end
end

return M
