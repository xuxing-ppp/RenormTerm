local M = {}
local uv = vim.uv
local join = vim.fs.joinpath
local system = uv.os_uname().sysname

local function native(...)
  local result = vim.system({ join(vim.env.RENORM_DATA, "native/renorm-macos"), ... }, { text = true }):wait()
  if result.code ~= 0 then return nil, vim.trim(result.stderr) end
  return result.stdout
end

local function same_file(a, b)
  return a and b and a.dev == b.dev and a.ino == b.ino
end

local function original_path(info, mount)
  local file = io.open(info, "rb")
  if not file then return end
  local path = file:read("*a"):match("\nPath=([^\n]+)")
  file:close()
  if not path then return end
  path = vim.uri_decode(path)
  return mount and path:sub(1, 1) ~= "/" and join(mount, path) or path
end

-- GIO stores local items in the freedesktop Trash. Read its metadata directly
-- so undo also works in SSH sessions without a GVfs trash:// backend.
local function matching_entries(path, stat)
  local entries = {}
  local function scan(directory, mount)
    local files = join(directory, "files")
    local handle = uv.fs_scandir(files)
    if not handle then return end
    while true do
      local name = uv.fs_scandir_next(handle)
      if not name then break end
      local file = join(files, name)
      local info = join(directory, "info", name .. ".trashinfo")
      if same_file(stat, uv.fs_lstat(file)) and original_path(info, mount) == path then
        entries[file] = { file = file, info = info, mount = mount, path = path, stat = stat }
      end
    end
  end

  scan(join(vim.env.XDG_DATA_HOME or join(uv.os_homedir(), ".local/share"), "Trash"))
  local uid = tostring(uv.getuid())
  local directory = vim.fs.dirname(path)
  while directory do
    scan(join(directory, ".Trash", uid), directory)
    scan(join(directory, ".Trash-" .. uid), directory)
    if directory == "/" then break end
    directory = vim.fs.dirname(directory)
  end
  return entries
end

function M.put(path, stat)
  if system == "Darwin" then
    local result, err = native("trash", path, stat.dev .. ":" .. stat.ino)
    if not result then return nil, err end
    local entry = vim.json.decode(result)
    if entry.warning then return false, entry.warning end
    entry.path = path
    return entry
  end
  if system ~= "Linux" then return nil, "System Trash is unavailable on this platform." end
  local gio = require("renorm.features").executable("gio")
  if not gio then return nil, "System Trash is unavailable (gio not available)." end
  local before = matching_entries(path, stat)
  local result = vim.system({ gio, "trash", "--", path }, { text = true }):wait()
  if result.code ~= 0 then
    return nil, vim.trim(result.stderr ~= "" and result.stderr or "Could not move to Trash: " .. path)
  end
  local entry
  for file, candidate in pairs(matching_entries(path, stat)) do
    if not before[file] then
      if entry then return false, "Could not identify the Trash entry for " .. path end
      entry = candidate
    end
  end
  return entry or false, "Could not identify the Trash entry for " .. path
end

function M.restore(entry)
  if system == "Darwin" then
    local result, err = native("restore", entry.file, entry.path, entry.identity, entry.parent)
    return result ~= nil, err
  end
  if system ~= "Linux" then return nil, "System Trash is unavailable on this platform." end
  if uv.fs_lstat(entry.path) then return nil, "Original path already exists: " .. entry.path end
  if not same_file(entry.stat, uv.fs_lstat(entry.file)) or original_path(entry.info, entry.mount) ~= entry.path then
    return nil, "Trash entry is no longer available: " .. entry.path
  end
  local parent = vim.fs.dirname(entry.path)
  if uv.fs_realpath(parent) ~= parent then return nil, "Original directory is unavailable: " .. parent end

  local result = vim.system({ "mv", "--no-clobber", "--no-target-directory", "--", entry.file, entry.path },
    { text = true }):wait()
  if result.code ~= 0 or not same_file(entry.stat, uv.fs_lstat(entry.path)) or uv.fs_lstat(entry.file) then
    return nil, vim.trim(result.stderr ~= "" and result.stderr or "Could not restore " .. entry.path)
  end
  local ok, err = uv.fs_unlink(entry.info)
  return true, not ok and err or nil
end

return M
