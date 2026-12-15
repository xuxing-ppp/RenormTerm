-- Prepare the test-owned validation context and checked bindings before
-- init.lua loads renorm.plugins. The runtime assets are shared read-only; only
-- the wrappers, status record and temporary directory belong to this test.
local runtime = assert(vim.env.RENORM_DATA, "RENORM_DATA must name the verified runtime")
local temp = vim.env.TMPDIR or "/tmp"
temp = temp:gsub("/$", "")
local data = assert(vim.uv.fs_mkdtemp(temp .. "/rt-features-XXXXXX"))
for _, name in ipairs({ "lazy", "site", "mason" }) do
  local source = runtime .. "/" .. name
  if vim.uv.fs_stat(source) then
    assert(vim.uv.fs_symlink(source, data .. "/" .. name))
  end
end
vim.fn.mkdir(data .. "/commands", "p", 448)

local context = "features-config-test"
local status_path = (vim.env.RENORM_STATE or "") .. "/validation/" .. context .. ".json"
vim.fn.mkdir(vim.fn.fnamemodify(status_path, ":h"), "p", 448)

local function unquote(value)
  if value:sub(1, 1) == "'" and value:sub(-1) == "'" then
    return (value:sub(2, -2):gsub("'\\''", "'"))
  end
  return value
end

local function wrapper_target(path)
  for _, line in ipairs(vim.fn.readfile(path)) do
    local value = line:match("^target=(.+)$")
    if value then
      value = vim.trim(value)
      local relative = '"${0%/*}/../"'
      if value:sub(1, #relative) == relative then
        return data .. "/" .. unquote(value:sub(#relative + 1))
      end
      return unquote(value)
    end
  end
end

-- Reuse the deployment's selected execution bindings so Shared and Private
-- Ruff/Taplo configurations are both authorized without installing anything.
local approved = {}
for _, name in ipairs({ "ruff", "taplo" }) do
  local binding = runtime .. "/commands/" .. name
  assert(vim.fn.executable(binding) == 1,
    "selected " .. name .. " execution binding is unavailable: " .. binding)
  local wrapper = data .. "/commands/" .. name
  assert(pcall(vim.uv.fs_copyfile, binding, wrapper),
    "selected " .. name .. " execution binding could not be copied: " .. wrapper)
  vim.fn.setfperm(wrapper, "rwxr-xr-x")
  approved[name] = assert(wrapper_target(wrapper),
    "selected " .. name .. " execution binding has no target")
end
vim.env.RENORM_TEST_BINDINGS = vim.json.encode(approved)
vim.fn.writefile({ vim.json.encode({
  version = 3,
  context = context,
  environment = {},
  targets = {},
  approved = approved,
  reasons = {},
  platform = vim.uv.os_uname().sysname == "Darwin" and "darwin" or "linux",
  features = {},
  components = {},
  activation = { features = {}, components = {}, overrides = {} },
}) }, status_path)

vim.env.RENORM_VALIDATION_CONTEXT = context
vim.env.RENORM_DATA = data
vim.env.RENORM_FEATURES_DATA = data
