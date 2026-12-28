local M = {}

local catalog_cache
local plan_cache
local plan_stamp
local warned = false

local names = {
  pdf_preview = "PDF Preview",
  image_preview = "Image Preview",
  typst_static_preview = "Typst Static Preview",
  typst_preview = "Typst Live Preview",
  document_preview = "Extended Document Preview",
  git = "Git Integration",
  github = "GitHub Integration",
}

local function invalid(path)
  if not warned then
    warned = true
    vim.notify("RenormTerm execution plan is unavailable: " .. path
      .. "\nDependency-backed features are disabled until a workspace is reopened.", vim.log.levels.WARN)
  end
  return nil
end

local function read_json(path)
  local stat = vim.uv.fs_stat(path)
  if not stat then return nil end
  local stamp = tostring(stat.mtime.sec) .. ":" .. tostring(stat.mtime.nsec) .. ":" .. tostring(stat.size)
  if plan_cache and plan_stamp == stamp then return plan_cache end
  local ok, value = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end)
  if not ok or type(value) ~= "table" then
    plan_cache = nil
    plan_stamp = stamp
    return nil
  end
  plan_cache = value
  plan_stamp = stamp
  return value
end

local function catalog()
  if catalog_cache ~= nil then return catalog_cache or nil end
  local path = (vim.env.RENORM_ROOT or "") .. "/deps/catalog.json"
  local ok, value = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end)
  catalog_cache = ok and type(value) == "table" and value or false
  return catalog_cache or nil
end

local function plan_path()
  if type(vim.env.RENORM_PLAN) == "string" and vim.env.RENORM_PLAN ~= "" then
    return vim.env.RENORM_PLAN
  end
  if type(vim.env.RENORM_STATE) == "string" and vim.env.RENORM_STATE ~= "" then
    return vim.env.RENORM_STATE .. "/execution-plan.json"
  end
  return nil
end

local function plan()
  local path = plan_path()
  if not path then return nil end
  local value = read_json(path)
  if type(value) ~= "table" or value.schema ~= 6
      or type(value.tools) ~= "table" or type(value.commands) ~= "table"
      or type(value.aliases) ~= "table" or type(value.features) ~= "table"
      or type(value.components) ~= "table"
      or type(value.configured_features) ~= "table"
      or type(value.configured_components) ~= "table"
      or type(value.reasons) ~= "table" then
    return invalid(path)
  end
  return value
end

function M.config_status()
  local path = plan_path()
  if not path then return "missing" end
  if plan() then return "ok" end
  return vim.uv.fs_stat(path) and "invalid" or "missing"
end

function M.config_path()
  local directory = vim.fn.fnamemodify(vim.stdpath("config"), ":h")
  return directory .. "/config.json"
end

function M.enabled(identifier)
  local data = plan()
  if not data then return false end
  return data.configured_features[identifier] == true
    and data.features[identifier] == true
end

-- The launcher and Settings both derive this table from the same fixed plan.
-- Keep it local to this editor, including when starting nested processes.
local editor_components
if vim.env.RENORM_EDITOR_COMPONENTS then
  editor_components = vim.json.decode(vim.env.RENORM_EDITOR_COMPONENTS)
  vim.env.RENORM_EDITOR_COMPONENTS = nil
end

function M.set_editor_components(components)
  editor_components = components
end

function M.language(identifier, role)
  local data = plan()
  if not data then return false end
  if editor_components then
    return (editor_components[identifier] or {})[role] == true
  end
  local configured = data.configured_components[identifier]
  local components = data.components[identifier]
  return type(configured) == "table" and configured[role] == true
    and type(components) == "table" and components[role] == true
end

function M.has_component(filetype, role)
  local data = catalog()
  if not data then return false end
  for _, language in ipairs(data.languages or {}) do
    for _, value in ipairs(language.filetypes or {}) do
      if value == filetype then
        return type(language.components) == "table"
          and language.components[role] ~= nil
      end
    end
  end
  return false
end

local function language_for(filetype)
  local data = catalog()
  if not data then return nil end
  for _, language in ipairs(data.languages or {}) do
    for _, value in ipairs(language.filetypes or {}) do
      if value == filetype then return language end
    end
  end
  return nil
end

function M.component_meta(filetype, role)
  local language = language_for(filetype)
  if not language then return {} end
  return ((language.component_meta or {})[role]) or {}
end

function M.supports_component(filetype, role)
  local language = language_for(filetype)
  if not language or not (language.components or {})[role] then return false end
  local supported = M.component_meta(filetype, role).filetypes
  if supported == nil then return true end
  for _, value in ipairs(supported) do
    if value == filetype then return true end
  end
  return false
end

function M.component_backend(filetype, role)
  return M.component_meta(filetype, role).backend or "cli"
end

function M.component_requires(filetype, role)
  return M.component_meta(filetype, role).requires or {}
end

function M.component_filetypes(role, backend)
  local data = catalog()
  local result = {}
  if not data then return result end
  for _, language in ipairs(data.languages or {}) do
    if (language.components or {})[role] ~= nil then
      local meta = ((language.component_meta or {})[role]) or {}
      if backend == nil or (meta.backend or "cli") == backend then
        for _, filetype in ipairs(language.filetypes or {}) do
          result[#result + 1] = filetype
        end
      end
    end
  end
  return result
end

function M.component(filetype, role)
  local data = catalog()
  if not data then return false end
  for _, language in ipairs(data.languages or {}) do
    for _, value in ipairs(language.filetypes or {}) do
      if value == filetype then
        return M.language(language.id, role)
      end
    end
  end
  return true
end

function M.lsp_servers()
  local data = plan()
  if not data then return {} end
  local info = catalog()
  if not info then return {} end
  local servers = {}
  local mason = info.mason or {}
  for _, language in ipairs(info.languages or {}) do
    for _, role in ipairs({ "lsp", "linter" }) do
      if M.language(language.id, role) then
        for _, tool in ipairs((language.components or {})[role] or {}) do
          local lsp = mason[tool] and mason[tool].lsp
          if lsp then servers[lsp] = true end
        end
      end
    end
  end
  return vim.tbl_keys(servers)
end

function M.feature_name(identifier)
  return names[identifier] or identifier
end

local function command_entry(data, name)
  local tool = data.tools[name]
  if type(tool) ~= "table" or tool.available ~= true then return nil end
  local info = ((catalog() or {}).mason or {})[name]
  local executable = info and info.executable or nil
  if executable and executable ~= name and type(data.aliases[executable]) == "table" then
    return data.aliases[executable].entry
  end
  return tool.command
end

-- Managed calls consume only the global execution plan command entry. The
-- wrapper fails if its fixed target disappeared; no Provider re-selection or
-- capability probing happens during normal execution.
function M.executable(name)
  local data = plan()
  if not data then return nil end
  local path = command_entry(data, name)
  if type(path) ~= "string" or path == "" or vim.fn.executable(path) ~= 1 then
    return nil
  end
  return path
end

function M.lsp_command(server)
  local data = catalog()
  if not data then return nil end
  for tool, info in pairs(data.mason or {}) do
    if info.lsp == server then
      return M.executable(tool)
    end
  end
  return nil
end

function M.configured(identifier)
  local data = plan()
  if not data then return false end
  return data.configured_features[identifier] == true
end

function M.reason(identifier)
  local data = plan()
  if not data then return "the execution plan is unavailable" end
  local info = catalog() or {}
  local feature
  for _, item in ipairs(info.features or {}) do
    if item.id == identifier then feature = item break end
  end
  if feature then
    for _, tool in ipairs(feature.tools or {}) do
      local record = data.tools[tool]
      if type(record) ~= "table" or record.available ~= true then
        return tool .. ": " .. (data.reasons[tool] or (record and record.error) or "unavailable")
      end
    end
    for _, required in ipairs(feature.requires or {}) do
      if data.configured_features[required] ~= true then
        return M.feature_name(required) .. " is off"
      end
    end
  end
  return "a dependency is unavailable in the execution plan"
end

function M.notify(identifier)
  if not M.configured(identifier) then
    vim.notify(M.feature_name(identifier)
      .. " is off. Close workspaces and run renorm manage install --feature " .. identifier .. "=on",
      vim.log.levels.INFO)
  else
    vim.notify(M.feature_name(identifier)
      .. " is unavailable: " .. M.reason(identifier)
      .. ". Close all workspaces and reopen to review the execution plan.", vim.log.levels.WARN)
  end
  return false
end

function M.require_features(...)
  for _, identifier in ipairs({ ... }) do
    if not M.enabled(identifier) then return M.notify(identifier) end
  end
  return true
end

return M
