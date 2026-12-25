local M = {}

local config_file
local catalog_file
local config_cache = {}
local catalog_cache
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

-- RenormTerm sets NVIM_APPNAME=renormterm/nvim, so stdpath("config") is the
-- authoritative XDG configuration. RENORM_CONFIG remains the application config
-- directory used for lazy-lock.json, shortcuts.json and plugin assets.
local function config_path()
  if config_file then return config_file end
  local directory = vim.fn.fnamemodify(vim.fn.stdpath("config"), ":h")
  config_file = directory .. "/config.json"
  return config_file
end

-- Return (value, state), where state is "ok", "missing" or "invalid".
-- A missing file is a legacy installation and keeps the historical
-- all-enabled behaviour. A damaged file must not silently enable everything.
local function invalid(path)
  if not warned then
    warned = true
    vim.notify("RenormTerm configuration is invalid: " .. path
      .. "\nComponent features are disabled until it is repaired.", vim.log.levels.WARN)
  end
  return nil, "invalid"
end

local function read_json(path)
  local stat, stat_error = vim.uv.fs_stat(path)
  if not stat then
    if stat_error and not stat_error:match("ENOENT") and not stat_error:match("ENOTDIR") then
      return invalid(path)
    end
    return nil, "missing"
  end
  local stamp = tostring(stat.mtime.sec) .. ":" .. tostring(stat.mtime.nsec) .. ":" .. tostring(stat.size)
  if config_cache[path] and config_cache[path].stamp == stamp then
    return config_cache[path].value, "ok"
  end
  local ok, value = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end)
  if not ok or type(value) ~= "table" then
    return invalid(path)
  end
  config_cache[path] = { stamp = stamp, value = value }
  return value, "ok"
end

local function config()
  return read_json(config_path())
end

local function catalog()
  if catalog_cache then return catalog_cache end
  local path = (vim.env.RENORM_ROOT or "") .. "/deps/catalog.json"
  local value = read_json(path)
  catalog_cache = type(value) == "table" and value or false
  return catalog_cache or nil
end

function M.config_status()
  local _, state = config()
  return state
end

function M.config_path()
  return config_path()
end

local validation_cache
local validation_stamp
local function stat_stamp(path)
  local stat = vim.uv.fs_stat(path)
  if not stat then return "missing" end
  return tostring(stat.mtime.sec) .. ":" .. tostring(stat.mtime.nsec) .. ":" .. tostring(stat.size)
end

local function validation()
  local state = vim.env.RENORM_STATE
  if not state or state == "" then
    validation_cache = false
    return nil
  end
  local expected = vim.env.RENORM_VALIDATION_CONTEXT
  if not expected or expected == "" then
    validation_cache = false
    return nil
  end
  local path = state .. "/validation/" .. expected .. ".json"
  local stamp = stat_stamp(path) .. "|" .. stat_stamp(config_path())
  if validation_cache ~= nil and validation_stamp == stamp then
    return validation_cache or nil
  end
  validation_stamp = stamp
  local ok, value = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end)
  if not ok or type(value) ~= "table" or value.version ~= 3
      or type(value.context) ~= "string" or type(value.environment) ~= "table"
      or type(value.targets) ~= "table" or type(value.approved) ~= "table"
      or type(value.features) ~= "table" or type(value.components) ~= "table" then
    validation_cache = false
    return nil
  end
  if expected ~= value.context then
    validation_cache = false
    return nil
  end
  validation_cache = value
  return value
end

local function validated(kind, identifier, role)
  local value, state = config()
  if state == "missing" then return true end
  if state == "invalid" then return false end
  if type(value.version) ~= "number" or value.version ~= 3 then return false end
  local data = validation()
  if not data then return false end
  local activation = data.activation
  if type(activation) ~= "table" then return false end
  local providers = (value.dependencies or {}).providers or {}
  if not vim.deep_equal(providers, activation.providers or {}) then return false end
  if kind == "feature" then
    local applied = (activation.features or {})[identifier]
    local configured = (value.features or {})[identifier]
    if configured == nil then configured = true end
    if applied == nil or (configured == true) ~= (applied == true) then return false end
    return data.features[identifier] == true
  end
  local applied_language = (activation.components or {})[identifier]
  local configured_language = (value.languages or {})[identifier] or {}
  if type(applied_language) ~= "table" then return false end
  local configured = configured_language[role]
  if configured == nil then configured = true end
  local applied = applied_language[role]
  if applied == nil or (configured == true) ~= (applied == true) then return false end
  local language = data.components[identifier]
  return type(language) == "table" and language[role] == true
end

function M.enabled(identifier)
  local value, state = config()
  if state == "missing" then return true end
  if state == "invalid" then return false end
  local features = type(value.features) == "table" and value.features or {}
  local enabled = features[identifier]
  if enabled == nil then enabled = true end
  return enabled == true and validated("feature", identifier)
end

function M.language(identifier, role)
  local value, state = config()
  if state == "missing" then return true end
  if state == "invalid" then return false end
  local languages = type(value.languages) == "table" and value.languages or {}
  local language = languages[identifier]
  if type(language) ~= "table" then return validated("component", identifier, role) end
  local enabled = language[role]
  if enabled == nil then enabled = true end
  return enabled == true and validated("component", identifier, role)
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

-- A language component may exist for only some of the language's filetypes.
-- BibTeX, for example, reuses TexLab for language services but is not a
-- tex-fmt/ChkTeX target.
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
  if not data then return true end
  local _, state = config()
  if state == "missing" then return true end
  if state == "invalid" then return false end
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
  local value, state = config()
  if state == "invalid" then return {} end
  local data = catalog()
  if not data then return nil end
  if state == "missing" then return nil end
  local servers = {}
  local mason = data.mason or {}
  -- Feature tools only describe installed packages. Preview features that also
  -- ship an LSP (Tinymist) acquire that service on demand instead of activating
  -- it for every buffer when the feature is enabled.
  for _, language in ipairs(data.languages or {}) do
    local roles = value.languages and value.languages[language.id]
    if type(roles) == "table" then
      for _, role in ipairs({ "lsp", "linter" }) do
        if roles[role] and validated("component", language.id, role) then
          for _, tool in ipairs((language.components or {})[role] or {}) do
            local lsp = mason[tool] and mason[tool].lsp
            if lsp then servers[lsp] = true end
          end
        end
      end
    end
  end
  return vim.tbl_keys(servers)
end

function M.feature_name(identifier)
  return names[identifier] or identifier
end

local executable_cache = {}

local function unquote(value)
  if value:sub(1, 1) == "'" and value:sub(-1) == "'" then
    return (value:sub(2, -2):gsub("'\\''", "'"))
  end
  return value
end

local function wrapper_target(path)
  local ok, lines = pcall(vim.fn.readfile, path)
  if not ok then return nil end
  for _, line in ipairs(lines) do
    local value = line:match("^target=(.+)$")
    if value then
      value = vim.trim(value)
      local relative = '"${0%/*}/../"'
      if value:sub(1, #relative) == relative then
        return vim.env.RENORM_DATA .. "/" .. unquote(value:sub(#relative + 1))
      end
      return unquote(value)
    end
  end
  return nil
end

local function wrapper_name(name)
  local info = ((catalog() or {}).mason or {})[name]
  return (info and info.executable) or name
end

local function binding_stamp(name, approved, seen)
  local root = vim.env.RENORM_DATA
  if type(root) ~= "string" or root == "" then return name end
  seen = seen or {}
  if seen[name] then return name end
  seen[name] = true
  local wrapper = wrapper_name(name)
  local path = root .. "/commands/" .. wrapper
  local stat = vim.uv.fs_stat(path)
  local parts = { wrapper, approved[name] or "",
    stat and tostring(stat.mtime.sec) or "missing",
    stat and tostring(stat.mtime.nsec) or "",
    stat and tostring(stat.size) or "" }
  local info = ((catalog() or {}).mason or {})[name]
  for _, prerequisite in ipairs((info or {}).runtime or {}) do
    parts[#parts + 1] = binding_stamp(prerequisite, approved, seen)
  end
  return table.concat(parts, "|")
end

-- Managed calls use the checked wrapper, never a mutable target path or PATH
-- fallback. Mason packages also require their checked runtime wrappers.
function M.executable(name)
  local data = validation()
  if not data or type(data.approved) ~= "table" then return nil end
  local approved = data.approved[name]
  local root = vim.env.RENORM_DATA
  if type(approved) ~= "string" or approved == ""
      or type(root) ~= "string" or root == "" then
    return nil
  end
  local path = root .. "/commands/" .. wrapper_name(name)
  local stat = vim.uv.fs_stat(path)
  local key = binding_stamp(name, data.approved)
  if executable_cache[key] ~= nil then
    return executable_cache[key] or nil
  end
  if not stat or vim.fn.executable(path) ~= 1
      or wrapper_target(path) ~= approved then
    executable_cache[key] = false
    return nil
  end
  local info = ((catalog() or {}).mason or {})[name]
  if info then
    for _, prerequisite in ipairs(info.runtime or {}) do
      if not M.executable(prerequisite) then
        executable_cache[key] = false
        return nil
      end
    end
  end
  executable_cache[key] = path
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
  local value, state = config()
  if state == "missing" then return true end
  if state == "invalid" then return false end
  local enabled = (value.features or {})[identifier]
  if enabled == nil then enabled = true end
  return enabled == true
end

local function with_alternative(reason, result)
  local alternative = type(result) == "table" and result.alternative or nil
  if type(alternative) ~= "table" or alternative.ok ~= true
      or alternative.unverified or alternative.source == result.provider then
    return reason
  end
  local source = tostring(alternative.source or "")
  local label = source:sub(1, 1):upper() .. source:sub(2)
  return reason .. "; " .. label .. " is compatible — switch it in Manager"
end

function M.reason(identifier)
  local data = validation()
  if not data then return "compatibility has not been checked" end
  local reasons = data.reasons or {}
  local feature
  for _, item in ipairs((catalog() or {}).features or {}) do
    if item.id == identifier then feature = item break end
  end
  if feature then
    for _, tool in ipairs(feature.tools or {}) do
      local result = (data.tools or {})[tool]
      if reasons[tool] then return with_alternative(reasons[tool], result) end
      if not result or result.ok ~= true then
        return with_alternative(
          tool .. ": " .. ((result and result.error) or "unavailable"), result)
      end
    end
    for _, required in ipairs(feature.requires or {}) do
      if not M.configured(required) then
        return M.feature_name(required) .. " is off"
      end
    end
  end
  return "a dependency is unavailable"
end

function M.notify(identifier)
  if not M.configured(identifier) then
    vim.notify(M.feature_name(identifier)
      .. " is off. Enable it in RenormTerm Manager.", vim.log.levels.INFO)
  else
    vim.notify(M.feature_name(identifier)
      .. " is unavailable: " .. M.reason(identifier)
      .. ". Install or activate it in Packages.", vim.log.levels.WARN)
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
