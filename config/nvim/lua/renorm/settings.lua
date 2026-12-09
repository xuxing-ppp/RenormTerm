local M = {}

-- Tab icons are a display preference stored next to the other RenormTerm
-- settings. The runtime source stays vim.g.renorm_tab_icons.
local function path()
  return vim.fs.dirname(vim.fn.stdpath("config")) .. "/tab-icons"
end

local function apply(value)
  vim.g.renorm_tab_icons = value or nil
end

function M.path()
  return path()
end

function M.load()
  if vim.g.renorm_tab_icons ~= nil then return end
  apply(true)
  local file = path()
  if vim.fn.filereadable(file) ~= 1 then return end
  local value = vim.trim(table.concat(vim.fn.readfile(file), " ")):lower()
  if value == "on" or value == "true" or value == "1" then
    apply(true)
  elseif value == "off" or value == "false" or value == "0" then
    apply(false)
  end
end

function M.set(value)
  apply(value)
  local file = path()
  vim.fn.mkdir(vim.fs.dirname(file), "p", 448)
  local temp = file .. ".tmp." .. vim.fn.getpid()
  if not pcall(vim.fn.writefile, { value and "on" or "off" }, temp, "s") then
    vim.fn.delete(temp)
    return nil, "Could not write the tab icon setting"
  end
  if not vim.uv.fs_rename(temp, file) then
    vim.fn.delete(temp)
    return nil, "Could not replace the tab icon setting"
  end
  vim.cmd.redrawtabline()
  return true
end

function M.command(opts)
  local argument = vim.trim(opts.args or ""):lower()
  local enabled = vim.g.renorm_tab_icons == true or vim.g.renorm_tab_icons == 1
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
