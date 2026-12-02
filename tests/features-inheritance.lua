-- Standalone Neovim smoke test driven by tests/configuration.py.
local root, fixture = vim.env.RENORM_ROOT, arg[1]
local function load_features()
  return dofile(root .. "/config/nvim/lua/renorm/features.lua")
end

local features = load_features()
local path = features.config_path()
vim.fn.mkdir(vim.fn.fnamemodify(path, ":h"), "p", 448)
local function write_config(value)
  vim.fn.writefile({ vim.json.encode(value) }, path)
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
  assert(not features.language("c", "formatter"), "missing metadata supplies no inherited setting")
  assert(features.config_status() == "ok", "Catalog failure changed config status")
  assert(features.component("c", "formatter"), "filetype lookup keeps its no-Catalog default")

  vim.fn.delete(path)
  assert(features.language("c", "formatter"), "missing config keeps the historical default")
  assert(features.config_status() == "missing")
end
