local M = {}

-- The Python module is the only writer. This module reads settings.json
-- directly and delegates every change to the non-interactive setter.
local cache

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

local function refresh_theme()
  vim.api.nvim_exec_autocmds("ColorScheme", {})
  vim.cmd.redraw()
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
    for _, name in ipairs({ "tab_icons", "temporary_file_tabs", "typst_save_only" }) do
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

local function environment_theme()
  local value = vim.env.RENORM_MENU_THEME
  return valid_theme(value) and value or nil
end

function M.theme()
  local override = environment_theme()
  if override then return override end
  local data, status = decode()
  if status == "ok" and valid_theme(data.menu_theme) then return data.menu_theme end
  return "dark"
end

function M.apply_theme(value)
  if not valid_theme(value) then return nil, "Unknown theme" end
  vim.o.background = value
  refresh_theme()
  return true
end

function M.load()
  if M.loaded then return end
  M.loaded = true
  M.theme_override = false
  local data, status = decode()
  local theme = M.theme()
  if vim.o.background ~= theme then vim.o.background = theme end
  if status == "malformed" then
    vim.notify("RenormTerm settings are damaged; using defaults. Run RenormTerm Settings to reset them.",
      vim.log.levels.WARN)
  elseif status == "newer" then
    vim.notify("RenormTerm settings were written by a newer version; using defaults.",
      vim.log.levels.WARN)
  end
  if vim.g.renorm_tab_icons ~= nil then
    -- A caller already owns the session value.
    M.tab_icons_override = true
  else
    M.tab_icons_override = false
    apply_icons(bool(data.tab_icons, true))
  end
end

function M.begin_override()
  M.override_pending = true
  M.pre_override_icons = vim.g.renorm_tab_icons
  vim.g.renorm_tab_icons = nil
  M.theme_override = false
  -- local.lua assigns vim.o.background directly, including when the assigned
  -- value equals the persisted preference. Forward option access through this
  -- short-lived proxy so the assignment itself records the override.
  local options = vim.o
  M.override_options = options
  vim.o = setmetatable({}, {
    __index = function(_, key) return options[key] end,
    __newindex = function(_, key, value)
      if M.override_pending and key == "background" then M.theme_override = true end
      options[key] = value
    end,
  })
end

function M.end_override()
  if not M.override_pending then return end
  M.override_pending = false
  if M.override_options then
    vim.o = M.override_options
    M.override_options = nil
  end
  if vim.g.renorm_tab_icons ~= nil then
    M.tab_icons_override = true
  else
    M.tab_icons_override = false
    vim.g.renorm_tab_icons = M.pre_override_icons
  end
  refresh_theme()
end

local function tab_icons_enabled()
  return vim.g.renorm_tab_icons == true or vim.g.renorm_tab_icons == 1
end

function M.typst_save_only()
  local override = vim.g.renorm_typst_save_only
  if override ~= nil then return override and true or false end
  local data, status = decode()
  if status == "ok" then return bool(data.typst_save_only, false) end
  return false
end

function M.effective()
  local data, status = decode()
  local typst_override = vim.g.renorm_typst_save_only ~= nil
  local stored_theme = valid_theme(data.menu_theme) and data.menu_theme or "dark"
  local environment = environment_theme()
  local theme_source
  if M.theme_override then
    theme_source = "local.lua"
  elseif environment then
    theme_source = "environment"
  elseif status ~= "ok" then
    theme_source = "unavailable"
  elseif data.menu_theme ~= nil then
    theme_source = "store"
  else
    theme_source = "default"
  end
  local stored_icons = bool(data.tab_icons, true)
  local stored_typst = bool(data.typst_save_only, false)
  local icon_source
  if M.tab_icons_override then
    icon_source = "local.lua"
  elseif status ~= "ok" then
    icon_source = "unavailable"
  elseif data.tab_icons ~= nil then
    icon_source = "store"
  else
    icon_source = "default"
  end
  local typst_source
  if typst_override then
    typst_source = "local.lua"
  elseif status ~= "ok" then
    typst_source = "unavailable"
  elseif data.typst_save_only ~= nil then
    typst_source = "store"
  else
    typst_source = "default"
  end
  return {
    status = status,
    theme = {
      value = vim.o.background,
      stored = stored_theme,
      source = theme_source,
    },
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
  local override = M.tab_icons_override
  local ok, err = M.set(value)
  if not ok then return vim.notify(err, vim.log.levels.WARN) end
  local message = "Tab icons " .. (value and "enabled" or "disabled") .. "."
  if override then message = message .. " The local.lua override will apply again on the next start." end
  vim.notify(message, vim.log.levels.INFO)
end

return M
