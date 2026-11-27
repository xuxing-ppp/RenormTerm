local M = {}
local initial_directory = vim.fn.getcwd()

function M.root()
  return vim.env.RENORM_PROJECT_ROOT or initial_directory
end

function M.contains(path)
  local root = vim.uv.fs_realpath(M.root()) or vim.fs.normalize(M.root())
  local target = vim.uv.fs_realpath(path)
  if target and (target == root or vim.startswith(target, root:gsub("/$", "") .. "/")) then
    return target
  end
end

function M.browse_directory(path)
  local target = path and M.contains(path)
  if target and vim.fn.isdirectory(target) == 1 then return target end
end

return M
