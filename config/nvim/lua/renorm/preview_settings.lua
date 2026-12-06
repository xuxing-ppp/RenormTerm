local M = {}

local filetype = require("renorm.filetype")
local notify_options = vim.fn.has("nvim-0.12") == 1 and { _truncate = true } or nil
local labels = { edit = "Edit", pdf = "PDF", live = "Live PDF", markdown = "Markdown", disabled = "Disabled" }
local valid = { edit = true, pdf = true, live = true, markdown = true, disabled = true }
local sequence = 0

local function notify(message, level)
  vim.notify(message, level, notify_options)
end

local function extension(path)
  return vim.fn.fnamemodify(path, ":e"):lower()
end

function M.path()
  return vim.fn.stdpath("state") .. "/preview-settings.json"
end

local function decode(path)
  if vim.fn.filereadable(path) ~= 1 then return {} end
  local ok, data = pcall(function() return vim.json.decode(table.concat(vim.fn.readfile(path), "\n")) end)
  if not ok or type(data) ~= "table" then return {} end
  local values = {}
  for ext, value in pairs(data) do
    if type(ext) == "string" and valid[value] then values[ext:lower()] = value end
  end
  return values
end

local function lock_path()
  return M.path() .. ".lock"
end

local function acquire()
  local deadline = vim.uv.now() + 1000
  while true do
    if vim.uv.fs_mkdir(lock_path(), 448) then return true end
    local stat = vim.uv.fs_stat(lock_path())
    if stat and stat.mtime.sec * 1000 < vim.uv.now() - 2000 then
      vim.uv.fs_rmdir(lock_path())
    elseif vim.uv.now() >= deadline then
      return false
    else
      vim.wait(10)
    end
  end
end

local function write(values)
  local path = M.path()
  vim.fn.mkdir(vim.fs.dirname(path), "p")
  sequence = sequence + 1
  local temp = path .. ".tmp." .. vim.fn.getpid() .. "." .. sequence
  local ok = pcall(vim.fn.writefile, { vim.json.encode(values) }, temp)
  if not ok then
    vim.fn.delete(temp)
    return nil, "Could not write preview settings"
  end
  if not vim.uv.fs_rename(temp, path) then
    vim.fn.delete(temp)
    return nil, "Could not replace preview settings"
  end
  return true
end

local function update(mutate)
  vim.fn.mkdir(vim.fs.dirname(M.path()), "p")
  if not acquire() then return nil, "Preview settings are busy. Try again." end
  local ok, saved, err = pcall(function()
    local values = decode(M.path())
    mutate(values)
    return write(values)
  end)
  vim.uv.fs_rmdir(lock_path())
  if not ok then return nil, saved end
  return saved, err
end

local function set_ext(ext, mode)
  if not ext or ext == "" or not valid[mode] then return nil, "Unknown preview setting" end
  local modes = filetype.modes(ext)
  if not modes or (mode ~= "disabled" and not modes[mode]) then
    return nil, "This option is unavailable for ." .. ext
  end
  local default = filetype.default_mode(ext)
  return update(function(values)
    if mode == default then
      values[ext] = nil
    else
      values[ext] = mode
    end
  end)
end

local function reset_ext(ext)
  return update(function(values) values[ext] = nil end)
end

function M.get(path)
  if not path or path == "" then return end
  local ext = extension(path)
  if ext == "" then return end
  local value = decode(M.path())[ext]
  if value and value ~= "edit" and value ~= filetype.default_mode(ext) then return value end
end

function M.set(path, mode)
  return set_ext(extension(path), mode)
end

function M.reset(path)
  return reset_ext(extension(path))
end

function M.reset_all()
  return update(function(values)
    for ext in pairs(values) do values[ext] = nil end
  end)
end

function M.preview_mode(path)
  local value = M.get(path)
  if value == "pdf" or value == "live" or value == "markdown" then
    if filetype.preview(path, value) then return value end
  end
  return "auto"
end

local function label(format, value)
  return labels[value] .. (value == format.default and " (default)" or "")
end

local function effective(format, value)
  if value == nil or value == "edit" or value == format.default then return format.default end
  return value
end

function M.pick()
  local values = decode(M.path())
  local entries = {}
  for _, format in ipairs(filetype.formats()) do
    local value = effective(format, values[format.ext])
    entries[#entries + 1] = { format = format,
      label = "." .. format.ext .. "  ·  " .. format.name .. "  ·  " .. label(format, value) }
  end
  entries[#entries + 1] = { reset_all = true, label = "Restore all defaults" }
  Snacks.picker.select(entries, {
    prompt = "Preview Settings",
    format_item = function(entry) return entry.label end,
  }, function(entry)
    if not entry then return end
    if entry.reset_all then
      return require("renorm.dialog").confirm("Restore all preview defaults?", function()
        local saved, err = M.reset_all()
        if saved then return notify("Preview settings restored to defaults.") end
        notify(err or "Could not restore preview settings.", vim.log.levels.WARN)
      end)
    end
    local format = entry.format
    local options = {}
    local function add(value)
      options[#options + 1] = { value = value, label = label(format, value) }
    end
    if format.modes.pdf then add("pdf") end
    if format.modes.live then add("live") end
    if format.modes.markdown then add("markdown") end
    add("disabled")
    local current = effective(format, values[format.ext])
    local target = 1
    for index, option in ipairs(options) do
      if option.value == current then target = index end
    end
    local attempts = 0
    local function focus_current(picker)
      if picker.closed then return end
      for item, index in picker:iter() do
        if item.item == options[target] then return picker.list:view(index) end
      end
      attempts = attempts + 1
      if attempts <= 20 then vim.defer_fn(function() focus_current(picker) end, 10) end
    end
    Snacks.picker.select(options, {
      prompt = "Default open · ." .. format.ext .. " · " .. format.name,
      format_item = function(option) return option.label end,
      snacks = { on_show = function(picker)
        vim.defer_fn(function() focus_current(picker) end, 0)
      end },
    }, function(option)
      if not option then return end
      local saved, err = set_ext(format.ext, option.value)
      if not saved then return notify(err or "Could not update preview settings.", vim.log.levels.WARN) end
      notify("Preview default for ." .. format.ext .. ": " .. option.label)
    end)
  end)
end

return M
