local M = {}
local uv = vim.uv
local parent = vim.fs.dirname(vim.fn.stdpath("config"))
local directory = parent .. "/editor"
local entry = directory .. "/init.lua"

-- Only the creator of the directory may seed it. An existing directory,
-- including an empty checkout or a symlink, belongs entirely to the user.
function M.prepare()
  assert(vim.env.NVIM_APPNAME == "renormterm/nvim", "Expected the RenormTerm config directory")
  if uv.fs_lstat(directory) then return end
  vim.fn.mkdir(parent, "p", 448)
  local created, failure, code = uv.fs_mkdir(directory, 448)
  if not created and code == "EEXIST" then return end
  assert(created, failure)
  assert(uv.fs_copyfile(vim.env.RENORM_CONFIG .. "/starter.lua", entry, { excl = true }))
  assert(uv.fs_chmod(entry, 384))
end

function M.open(choice)
  if choice == "directory" then
    Snacks.picker.files({ cwd = directory, hidden = true, title = "Personal configuration" })
    return 1
  end
  local win = require("renorm.terminals").editor_window()
  if not win then return 0 end
  vim.api.nvim_set_current_win(win)
  require("renorm.files").open_file(entry, function()
    local buf = vim.fn.bufnr(entry)
    if buf >= 0 and vim.api.nvim_buf_is_loaded(buf) then
      vim.api.nvim_set_current_buf(buf)
    else
      vim.cmd.edit({ args = { entry }, magic = { file = false } })
    end
  end, nil, { permanent = true })
  require("renorm.file_tabs").promote_path(entry)
  return 1
end

local function check_access()
  local dir = assert(uv.fs_stat(directory))
  local file = assert(uv.fs_stat(entry))
  local uid = uv.getuid()
  assert(dir.uid == uid and bit.band(dir.mode, 0x12) == 0,
    "Use a directory you own without group or other write access: " .. directory)
  -- With umask 002 a new file can have group write permission even inside
  -- a private directory. That protection cannot be assumed for linked files.
  local private = bit.band(dir.mode, 0x3f) == 0 and file.nlink == 1 and uv.fs_lstat(entry).type == "file"
  assert(file.type == "file" and file.uid == uid and bit.band(file.mode, private and 2 or 0x12) == 0,
    "Use a regular file you own without external write access: " .. entry)
end

function M.load()
  local ok, failure = pcall(function()
    M.prepare()
    if not uv.fs_lstat(entry) then return end
    check_access()
    vim.opt.rtp:append(directory)
    vim.opt.rtp:append(directory .. "/after")
    dofile(entry)
  end)
  if not ok then
    vim.notify("Cannot load " .. entry .. "\n" .. tostring(failure)
      .. "\nOpen Personal configuration in Settings to repair it.", vim.log.levels.WARN)
  end
end

return M
