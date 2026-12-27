local M = {}
local uv = vim.uv
local parent = vim.fs.dirname(vim.fn.stdpath("config"))
local directory = parent .. "/editor"
local data = vim.fs.dirname(vim.fn.stdpath("data")) .. "/editor"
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
  local config = vim.env.RENORM_CONFIG
  for _, file in ipairs({ "init.lua", "plugins.lua", "tools.lua", "lazy-lock.json" }) do
    local source = file == "init.lua" and "/starter.lua" or "/starter/" .. file
    assert(uv.fs_copyfile(config .. source, directory .. "/" .. file, { excl = true }))
    assert(uv.fs_chmod(directory .. "/" .. file, 384))
  end
  -- Never copy into a previous personal installation, even after config removal.
  if uv.fs_lstat(data) then return end
  vim.fn.mkdir(vim.fs.dirname(data), "p", 448)
  assert(uv.fs_mkdir(data, 448))
  assert(uv.fs_mkdir(data .. "/lazy", 448))
  local pins = vim.json.decode(table.concat(vim.fn.readfile(config .. "/starter/lazy-lock.json"), "\n"))
  local paths = { "/bin/cp", "-R" }
  for name in pairs(pins) do
    local source = vim.env.RENORM_DATA .. "/lazy/" .. name
    local stat = uv.fs_lstat(source)
    if stat and stat.type == "directory" then paths[#paths + 1] = source end
  end
  if #paths > 2 then
    paths[#paths + 1] = data .. "/lazy"
    local result = vim.system(paths, { text = true }):wait(30000)
    assert(result.code == 0, result.stderr)
  end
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

local function check_access(path)
  local dir = assert(uv.fs_stat(directory))
  local file = assert(uv.fs_stat(path))
  local uid = uv.getuid()
  assert(dir.uid == uid and bit.band(dir.mode, 0x12) == 0,
    "Use a directory you own without group or other write access: " .. directory)
  -- With umask 002 a new file can have group write permission even inside
  -- a private directory. That protection cannot be assumed for linked files.
  local private = bit.band(dir.mode, 0x3f) == 0 and file.nlink == 1 and uv.fs_lstat(path).type == "file"
  assert(file.type == "file" and file.uid == uid and bit.band(file.mode, private and 2 or 0x12) == 0,
    "Use a regular file you own without external write access: " .. path)
end

local function report(path, failure)
  vim.notify("Cannot load " .. path .. "\n" .. tostring(failure)
    .. "\nOpen Personal configuration in Settings to repair it.", vim.log.levels.WARN)
end

local active = false
function M.setup(options, lock)
  local ok, failure = pcall(function()
    M.prepare()
    if uv.fs_lstat(entry) then
      check_access(entry)
      active = true
      vim.opt.rtp:append(directory)
      vim.opt.rtp:append(directory .. "/after")
    end
  end)
  if not ok then report(entry, failure) end

  local file = directory .. "/plugins.lua"
  ok, failure = pcall(function()
    local extensions = require("renorm.extensions")
    extensions.check_data(data, directory)
    local tools = require("renorm.tools")
    tools.setup(data .. "/mason")
    local toolfile = directory .. "/tools.lua"
    if active and uv.fs_lstat(toolfile) then
      local loaded, err = pcall(function()
        check_access(toolfile)
        tools.declare(dofile(toolfile))
      end)
      if not loaded then report(toolfile, err) end
    end
    options.root = data .. "/lazy"
    options.lockfile = directory .. "/lazy-lock.json"
    local specs = {}
    if active and uv.fs_lstat(file) then
      check_access(file)
      specs = assert(dofile(file), "Expected a list of plugins")
    end
    options.spec = extensions.plugins(specs, lock, options.lockfile, options.root)
    if not active then return end
    require("lazy").setup(options)
    vim.api.nvim_create_user_command("EditorRestorePlugins", extensions.restore, {})
  end)
  if not ok then report(file, failure) end
end

function M.load()
  if not active then return end
  local ok, failure = pcall(require("renorm.tools").start)
  if not ok then report(directory .. "/tools.lua", failure) end
  ok, failure = pcall(dofile, entry)
  if not ok then report(entry, failure) end
end

return M
