-- Standalone Neovim smoke test driven by tests/configuration.py.
local root, fixture = vim.env.RENORM_ROOT, arg[1]
local function load_features()
  return dofile(root .. "/config/nvim/lua/renorm/features.lua")
end

local features = load_features()
local path = features.config_path()
vim.fn.mkdir(vim.fn.fnamemodify(path, ":h"), "p", 448)
local status_path = (vim.env.RENORM_STATE or "") .. "/validation/" .. vim.env.RENORM_VALIDATION_CONTEXT .. ".json"
vim.fn.mkdir(vim.fn.fnamemodify(status_path, ":h"), "p", 448)
local catalog = vim.json.decode(table.concat(vim.fn.readfile(root .. "/deps/catalog.json"), "\n"))
local components = {}
for _, language in ipairs(catalog.languages or {}) do
  components[language.id] = {}
  for role in pairs(language.components or {}) do
    components[language.id][role] = true
  end
end
local function write_config(value)
  vim.fn.writefile({ vim.json.encode(value) }, path)
  local activation_features = {}
  for _, feature in ipairs(catalog.features or {}) do
    local configured = (value.features or {})[feature.id]
    activation_features[feature.id] = configured == nil and true or configured
  end
  local activation_components = {}
  for _, language in ipairs(catalog.languages or {}) do
    activation_components[language.id] = {}
    for role in pairs(language.components or {}) do
      local configured = ((value.languages or {})[language.id] or {})[role]
      activation_components[language.id][role] = configured == nil and true or configured
    end
  end
  vim.fn.writefile({ vim.json.encode({
    version = 3,
    config = vim.fn.sha256(table.concat(vim.fn.readfile(path), "\n")),
    context = vim.env.RENORM_VALIDATION_CONTEXT,
    environment = {}, targets = {}, approved = {}, reasons = {}, platform = "darwin",
    features = {}, components = components,
    activation = {
      features = activation_features,
      components = activation_components,
      overrides = ((value.dependencies or {}).overrides or {}),
    },
  }) }, status_path)
end

local cases = vim.json.decode(table.concat(vim.fn.readfile(fixture .. "/cases.json"), "\n"))
for index, case in ipairs(cases) do
  write_config(case.config)
  features = load_features()
  for id, roles in pairs(case.expected) do
    for role, expected in pairs(roles) do
      assert(features.language(id, role) == expected,
        ("Python/Lua mismatch for case %d, %s.%s"):format(index, id, role))
    end
  end
end

vim.env.RENORM_ROOT = fixture
vim.fn.mkdir(fixture .. "/deps", "p", 448)
for _, contents in ipairs({ "", "{ invalid" }) do
  if contents ~= "" then
    vim.fn.writefile({ contents }, fixture .. "/deps/catalog.json")
  end
  write_config({ languages = {
    c = { lsp = true }, json = { lsp = true, formatter = false },
    toml = { lsp = false, formatter = true },
  } })
  features = load_features()
  assert(features.language("toml", "formatter"), "explicit true needs no Catalog")
  assert(not features.language("json", "formatter"), "explicit false needs no Catalog")
  assert(features.language("c", "formatter"), "omitted components default on")
  assert(features.config_status() == "ok", "Catalog failure changed config status")
  assert(features.component("c", "formatter"), "filetype lookup keeps its no-Catalog default")

  vim.fn.delete(path)
  assert(features.language("c", "formatter"), "missing config keeps the historical default")
  assert(features.config_status() == "missing")
end
