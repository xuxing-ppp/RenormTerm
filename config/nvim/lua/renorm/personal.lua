local M = {}
local uv = vim.uv
local parent = vim.fs.dirname(vim.fn.stdpath("config"))
local directory = parent .. "/editor"
local data = vim.fs.dirname(vim.fn.stdpath("data")) .. "/editor"
local entry = directory .. "/init.lua"

-- Publish only a complete directory. A normal rename could replace a user's
-- empty checkout created while the starter plugins were being copied.
local function seed(path, fill)
  local function exists()
    local stat, err, code = uv.fs_lstat(path)
    assert(stat or code == "ENOENT", err)
    return stat ~= nil
  end
  if exists() then return end
  local base = vim.fs.dirname(path)
  vim.fn.mkdir(base, "p", 448)
  local tmp = assert(uv.fs_mkdtemp(base .. "/.editor-XXXXXX"))
  local ok, published = pcall(function()
    fill(tmp)
    local ffi = require("ffi")
    local rc
    if jit.os == "OSX" then
      ffi.cdef("int renamex_np(const char *, const char *, unsigned int);")
      rc = ffi.C.renamex_np(tmp, path, 4) -- RENAME_EXCL
    else
      ffi.cdef("int renameat2(int, const char *, int, const char *, unsigned int);")
      rc = ffi.C.renameat2(-100, tmp, -100, path, 1) -- AT_FDCWD, RENAME_NOREPLACE
    end
    if rc == 0 then return true end
    local errno = ffi.errno()
    assert(exists(), "Could not create " .. path .. " (errno " .. errno .. ")")
  end)
  if not ok or not published then vim.fn.delete(tmp, "rf") end
  if not ok then error(published) end
end

local function copy_plugins(tmp)
  assert(uv.fs_mkdir(tmp .. "/lazy", 448))
  local file = vim.env.RENORM_CONFIG .. "/starter/lazy-lock.json"
  local pins = vim.json.decode(table.concat(vim.fn.readfile(file), "\n"))
  local paths = { "/bin/cp", "-R" }
  for name in pairs(pins) do
    local source = vim.env.RENORM_DATA .. "/lazy/" .. name
    local stat = uv.fs_lstat(source)
    if stat and stat.type == "directory" then paths[#paths + 1] = source end
  end
  if #paths > 2 then
    paths[#paths + 1] = tmp .. "/lazy"
    local result = vim.system(paths, { text = true }):wait(30000)
    assert(result.code == 0, result.stderr)
  end
end

function M.prepare()
  assert(vim.env.NVIM_APPNAME == "renormterm/nvim", "Expected the RenormTerm config directory")
  seed(directory, function(tmp)
    for _, file in ipairs({ "init.lua", "plugins.lua", "tools.lua", "lazy-lock.json" }) do
      local source = file == "init.lua" and "/starter.lua" or "/starter/" .. file
      assert(uv.fs_copyfile(vim.env.RENORM_CONFIG .. source, tmp .. "/" .. file, { excl = true }))
      assert(uv.fs_chmod(tmp .. "/" .. file, 384))
    end
    -- Config is the final step. A retry can reuse a complete download tree.
    if not uv.fs_lstat(directory) then seed(data, copy_plugins) end
  end)
end

function M.open(choice)
  if choice == "directory" then
    Snacks.picker.files({ cwd = directory, hidden = true, title = "Personal configuration" })
    return 1
  end
  if choice == "lazy" then
    if vim.fn.exists(":Lazy") ~= 2 then return 0 end
    vim.cmd.Lazy()
    return 1
  end
  local file = ({ file = "init.lua", plugins = "plugins.lua", tools = "tools.lua" })[choice]
  if not file then return 0 end
  local target = directory .. "/" .. file
  local win = require("renorm.terminals").editor_window()
  if not win then return 0 end
  vim.api.nvim_set_current_win(win)
  require("renorm.files").open_file(target, function()
    local buf = vim.fn.bufnr(target)
    if buf >= 0 and vim.api.nvim_buf_is_loaded(buf) then
      vim.api.nvim_set_current_buf(buf)
    else
      vim.cmd.edit({ args = { target }, magic = { file = false } })
    end
  end, nil, { permanent = true })
  require("renorm.file_tabs").promote_path(target)
  return 1
end

local function check_access(path)
  local dir = assert(uv.fs_stat(directory))
  local file = assert(uv.fs_stat(path))
  local uid = uv.getuid()
  if dir.uid ~= uid or bit.band(dir.mode, 0x12) ~= 0 then
    local hint = "Check ownership and permissions of editor/ (use 700 for your private directory)."
    if vim.g.renorm_personal_restore then M.restore_error = hint end
    error(hint .. " " .. directory)
  end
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
  local restore = vim.g.renorm_personal_restore
  local ok, failure = pcall(function()
    M.prepare()
    if uv.fs_lstat(entry) then
      check_access(entry)
      active = true
      vim.opt.rtp:append(directory)
      vim.opt.rtp:append(directory .. "/after")
    end
  end)
  if not ok then return report(entry, failure) end

  local file = directory .. "/tools.lua"
  ok, failure = pcall(function()
    local extensions = require("renorm.extensions")
    extensions.check_data(data, directory)
    if restore then assert(active, "Missing or unsafe personal init.lua") end
    if restore ~= "EditorRestorePlugins" then
      local tools = require("renorm.tools")
      if active and uv.fs_lstat(file) then
        local loaded, err = pcall(function()
          check_access(file)
          tools.declare(dofile(file))
        end)
        if not loaded then
          if restore then error(err) end
          report(file, err)
        end
      end
      tools.setup(data .. "/mason")
      if restore then return end
    end
    file = directory .. "/plugins.lua"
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
  if not active or vim.g.renorm_personal_restore then return end
  local ok, failure = pcall(require("renorm.tools").start)
  if not ok then report(directory .. "/tools.lua", failure) end
  ok, failure = pcall(dofile, entry)
  if not ok then report(entry, failure) end
end

return M
