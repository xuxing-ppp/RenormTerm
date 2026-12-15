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
local approved = {}
for _, name in ipairs({ "ruff", "taplo" }) do
  local target = data .. "/mason/bin/" .. name
  assert(vim.fn.executable(target) == 1,
    "selected Private " .. name .. " is unavailable: " .. target)
  local wrapper = data .. "/commands/" .. name
  vim.fn.writefile({ "#!/bin/sh", "target=" .. target, 'exec "$target" "$@"' }, wrapper)
  vim.fn.setfperm(wrapper, "rwxr-xr-x")
  approved[name] = target
end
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
