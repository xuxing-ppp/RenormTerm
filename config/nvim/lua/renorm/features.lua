local M = {}

local config_file
local catalog_file
local config_cache = {}
local catalog_cache
local warned = false

local names = {
  pdf_preview = "PDF Preview",
  image_preview = "Image Preview",
  typst_preview = "Typst Preview",
  document_preview = "Extended Document Preview",
  git = "Git Integration",
  github = "GitHub Integration",
}

local function config_path()
  if config_file then return config_file end
  local directory = vim.fn.fnamemodify(vim.env.RENORM_CONFIG or vim.fn.stdpath("config"), ":h")
  config_file = directory .. "/config.json"
  return config_file
end

local function read_json(path)
  local stat = vim.uv.fs_stat(path)
  if not stat then return nil end
  local stamp = tostring(stat.mtime.sec) .. ":" .. tostring(stat.mtime.nsec) .. ":" .. tostring(stat.size)
  if config_cache[path] and config_cache[path].stamp == stamp then
    return config_cache[path].value
  end
  local ok, value = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end)
  if not ok or type(value) ~= "table" then
    if not warned then
      warned = true
      vim.notify("RenormTerm configuration could not be read: " .. path, vim.log.levels.WARN)
    end
    return nil
  end
  config_cache[path] = { stamp = stamp, value = value }
  return value
end

local function config()
  local value = read_json(config_path())
  return type(value) == "table" and value or nil
end

local function catalog()
  if catalog_cache then return catalog_cache end
  local path = (vim.env.RENORM_ROOT or "") .. "/deps/catalog.json"
  local value = read_json(path)
  catalog_cache = type(value) == "table" and value or false
  return catalog_cache or nil
end

function M.enabled(identifier)
  local value = config()
  if not value then return true end
  return type(value.features) == "table" and value.features[identifier] == true
end

function M.language(identifier, role)
  local value = config()
  if not value then return true end
  local languages = type(value.languages) == "table" and value.languages or {}
  local language = type(languages[identifier]) == "table" and languages[identifier] or {}
  return language[role] == true
end

function M.component(filetype, role)
  local data = catalog()
  if not data then return true end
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
  local value = config()
  local data = catalog()
  if not value or not data then return nil end
  local servers = {}
  local mason = data.mason or {}
  for _, feature in ipairs(data.features or {}) do
    if type(value.features) == "table" and value.features[feature.id] then
      for _, tool in ipairs(feature.tools or {}) do
        local lsp = mason[tool] and mason[tool].lsp
        if lsp then servers[lsp] = true end
      end
    end
  end
  for _, language in ipairs(data.languages or {}) do
    local roles = value.languages and value.languages[language.id]
    if type(roles) == "table" then
      for _, role in ipairs({ "lsp", "linter" }) do
        if roles[role] then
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

function M.notify(identifier)
  vim.notify(M.feature_name(identifier)
    .. " is disabled. Enable it in RenormTerm Manager.", vim.log.levels.INFO)
  return false
end

function M.require_features(...)
  for _, identifier in ipairs({ ... }) do
    if not M.enabled(identifier) then return M.notify(identifier) end
  end
  return true
end

return M
