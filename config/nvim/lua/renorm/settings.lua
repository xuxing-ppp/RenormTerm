local M = {}

-- The Python module is the only writer. This module reads settings.json
-- directly and delegates every change to the non-interactive setter.
local cache
local config = vim.env.RENORM_CONFIG or vim.fn.fnamemodify(debug.getinfo(1, "S").source:sub(2), ":p:h:h:h")
local shortcuts = vim.json.decode(table.concat(vim.fn.readfile(
  config .. "/../shortcuts.json"), "\n"))
M.shortcuts = shortcuts

local function config_dir()
  return vim.fs.dirname(vim.fn.stdpath("config"))
end

local function state_dir()
  return vim.fs.dirname(vim.fn.stdpath("state"))
end

function M.path()
  return config_dir() .. "/settings.json"
end

local function invalidate()
  cache = nil
end

local function bool(value, default)
  if type(value) == "boolean" then return value end
  return default
end

local function valid_theme(value)
  return value == "dark" or value == "light"
end

local function decode()
  local path = M.path()
  local stat = vim.uv.fs_stat(path)
  if not stat or stat.type ~= "file" then return { version = 1 }, "missing" end
  local key = table.concat({
    stat.ino or 0, stat.size or 0, stat.mtime.sec or 0, stat.mtime.nsec or 0,
  }, ":")
  if cache and cache.key == key then return cache.data, cache.status end
  local ok, data = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end)
  local status = "ok"
  if not ok or type(data) ~= "table" then
    data, status = { version = 1 }, "malformed"
  elseif type(data.version) ~= "number" or math.floor(data.version) ~= data.version then
    data, status = { version = 1 }, "malformed"
  elseif data.version > 1 then
    data, status = { version = 1 }, "newer"
  elseif data.version ~= 1 then
    data, status = { version = 1 }, "malformed"
  else
    local values = { version = 1 }
    if data.menu_theme ~= nil then
      if data.menu_theme ~= "dark" and data.menu_theme ~= "light" then
        values, status = { version = 1 }, "malformed"
      else
        values.menu_theme = data.menu_theme
      end
    end
    if data.workspace_prefix ~= nil and not shortcuts.prefixes[data.workspace_prefix] then status = "malformed" end
    if data.hint_delay ~= nil then
      if vim.tbl_contains(shortcuts.delays, data.hint_delay) then values.hint_delay = data.hint_delay
      else status = "malformed" end
    end
    for _, name in ipairs({ "tab_icons", "temporary_file_tabs", "typst_save_only",
      "tree_follow", "tree_hidden", "tree_ignored" }) do
      if data[name] ~= nil then
        if type(data[name]) ~= "boolean" then
          values, status = { version = 1 }, "malformed"
          break
        end
        values[name] = data[name]
      end
    end
    if status == "ok" and data.preview_defaults ~= nil then
      if type(data.preview_defaults) ~= "table" then
        values, status = { version = 1 }, "malformed"
      else
        values.preview_defaults = data.preview_defaults
      end
    end
    data = values
  end
  cache = { key = key, data = data, status = status }
  return data, status
end

function M.explorer()
  local data, status = decode()
  if status ~= "ok" then data = {} end
  return { follow_file = bool(data.tree_follow, false), hidden = bool(data.tree_hidden, false),
    ignored = bool(data.tree_ignored, true) }
end

function M.hint_delay()
  local data, status = decode()
  return status == "ok" and data.hint_delay or shortcuts.delay
end

function M.preview_defaults()
  local data, status = decode()
  if status ~= "ok" or type(data.preview_defaults) ~= "table" then return {} end
  return data.preview_defaults
end

function M.file_tabs()
  local data, status = decode()
  if status == "ok" and data.temporary_file_tabs == false then return "persistent" end
  return "preview"
end

local function cli(args)
  local root = vim.env.RENORM_ROOT
  if not root or root == "" then
    local app = vim.env.RENORM_CONFIG
    root = app and vim.fs.dirname(vim.fs.dirname(app)) or nil
  end
  local script = root and (root .. "/bin/renorm_settings.py") or nil
  if not script or vim.fn.filereadable(script) ~= 1 then
    return nil, "The RenormTerm settings command is unavailable"
  end
  local python = vim.env.RENORM_PYTHON
  if not python or python == "" then python = vim.fn.exepath("python3") end
  if not python or python == "" then python = "python3" end
  local command = { python, "-B", script, "--config", config_dir(), "--state", state_dir() }
  vim.list_extend(command, args)
  local ok, result = pcall(function()
    return vim.system(command, { text = true, timeout = 3000 }):wait()
  end)
  if not ok then return nil, "Could not run the settings command" end
  if result.code ~= 0 then
    local message = vim.trim(result.stderr or "")
    return nil, message ~= "" and message or "Could not update RenormTerm settings"
  end
  invalidate()
  return true
end

M.write = function(args) return cli(args) end

local function apply_icons(value)
  vim.g.renorm_tab_icons = value and true or false
end

function M.apply_tab_icons(value)
  apply_icons(value)
  vim.cmd.redrawtabline()
end

local function configured_theme()
  local data, status = decode()
  if status == "ok" and valid_theme(data.menu_theme) then return data.menu_theme end
  return "dark"
end

function M.load()
  if M.loaded then return end
  M.loaded = true
  local data, status = decode()
  local theme = configured_theme()
  if vim.o.background ~= theme then vim.o.background = theme end
  if status == "malformed" then
    vim.notify("RenormTerm settings are damaged; using defaults. Run RenormTerm Settings to reset them.",
      vim.log.levels.WARN)
  elseif status == "newer" then
    vim.notify("RenormTerm settings were written by a newer version; using defaults.",
      vim.log.levels.WARN)
  end
  apply_icons(bool(data.tab_icons, true))
end

local function tab_icons_enabled()
  return vim.g.renorm_tab_icons == true or vim.g.renorm_tab_icons == 1
end

function M.typst_save_only()
  local data, status = decode()
  if status == "ok" then return bool(data.typst_save_only, false) end
  return false
end

function M.effective()
  local data, status = decode()
  local stored_icons = bool(data.tab_icons, true)
  local stored_typst = bool(data.typst_save_only, false)
  local icon_source = status ~= "ok" and "unavailable" or data.tab_icons ~= nil and "store" or "default"
  local typst_source = status ~= "ok" and "unavailable" or data.typst_save_only ~= nil and "store" or "default"
  return {
    status = status,
    tab_icons = {
      value = tab_icons_enabled(),
      stored = stored_icons,
      source = icon_source,
    },
    typst_save_only = {
      value = M.typst_save_only(),
      stored = stored_typst,
      source = typst_source,
    },
  }
end

function M.set(value)
  local ok, err = cli({ "set", "tab_icons", value and "on" or "off" })
  if not ok then return nil, err end
  apply_icons(value)
  vim.cmd.redrawtabline()
  return true
end

function M.set_file_tabs(value)
  if value ~= "preview" and value ~= "persistent" then return nil, "Unknown file-tab mode" end
  local ok, err = cli({ "set", "temporary_file_tabs", value == "preview" and "on" or "off" })
  if not ok then return nil, err end
  if value == "persistent" then require("renorm.file_tabs").promote_all() end
  vim.cmd.redrawtabline()
  return true
end

function M.file_tabs_command(opts)
  local argument = vim.trim(opts.args or ""):lower()
  local current = M.file_tabs()
  local value
  if argument == "" then
    value = current == "preview" and "persistent" or "preview"
  elseif argument == "preview" or argument == "persistent" then
    value = argument
  else
    return vim.notify("Use :IdeFileTabs preview, :IdeFileTabs persistent, or no argument to toggle.",
      vim.log.levels.WARN)
  end
  local ok, err = M.set_file_tabs(value)
  if not ok then return vim.notify(err, vim.log.levels.WARN) end
  vim.notify("File tabs open " .. (value == "preview" and "as temporary previews." or "persistently."),
    vim.log.levels.INFO)
end

function M.command(opts)
  local argument = vim.trim(opts.args or ""):lower()
  local enabled = tab_icons_enabled()
  local value
  if argument == "" then
    value = not enabled
  elseif argument == "on" or argument == "true" or argument == "1" then
    value = true
  elseif argument == "off" or argument == "false" or argument == "0" then
    value = false
  else
    return vim.notify("Use :IdeTabIcons on, :IdeTabIcons off, or no argument to toggle.",
      vim.log.levels.WARN)
  end
  local ok, err = M.set(value)
  if not ok then return vim.notify(err, vim.log.levels.WARN) end
  vim.notify("Tab icons " .. (value and "enabled" or "disabled") .. ".", vim.log.levels.INFO)
end

return M
