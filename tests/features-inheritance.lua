-- The editor consumes the execution plan, never historical config defaults.
local root, fixture = vim.env.RENORM_ROOT, arg[1]
local function load_features()
  return dofile(root .. "/config/nvim/lua/renorm/features.lua")
end

local cases = vim.json.decode(table.concat(vim.fn.readfile(fixture .. "/cases.json"), "\n"))
local plan = {
  schema = tonumber(vim.env.RENORM_SCHEMA), commands = {}, aliases = {}, tools = {},
  features = {}, configured_features = {}, reasons = {}, components = {},
}
for index, configured in ipairs(cases) do
  plan.configured_components = configured
  for id, roles in pairs(configured) do
    plan.components[id] = vim.tbl_map(function() return true end, roles)
  end
  vim.fn.writefile({ vim.json.encode(plan) }, vim.env.RENORM_PLAN)
  local features = load_features()
  assert(features.config_status() == "ok")
  for id, roles in pairs(configured) do
    for role, expected in pairs(roles) do
      assert(features.language(id, role) == expected,
        ("Python/Lua mismatch for case %d, %s.%s"):format(index, id, role))
    end
  end
end

vim.env.RENORM_ROOT = fixture
vim.fn.mkdir(fixture .. "/deps", "p", 448)
for _, contents in ipairs({ "", "{ invalid" }) do
  if contents ~= "" then vim.fn.writefile({ contents }, fixture .. "/deps/catalog.json") end
  plan.configured_components.json.formatter = false
  plan.configured_components.c.formatter = nil
  vim.fn.writefile({ vim.json.encode(plan) }, vim.env.RENORM_PLAN)
  local features = load_features()
  assert(features.language("toml", "formatter"))
  assert(not features.language("json", "formatter"))
  assert(not features.language("c", "formatter"), "omitted components cannot authorize execution")
  assert(features.config_status() == "ok")
  assert(not features.component("c", "formatter"), "missing Catalog cannot authorize formatting")
  vim.fn.delete(vim.env.RENORM_PLAN)
  assert(not features.language("toml", "formatter") and features.config_status() == "missing")
end
