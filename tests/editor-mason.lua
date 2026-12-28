local registry = require("mason-registry")
registry.sources = require("mason-registry.sources"):new(vim.fn.stdpath("cache") .. "/fixture")
registry.sources:append("lua:fixture")
package.preload.fixture = function() return { "testserver", "stylua" } end
local function package_spec(name, run)
  return {
    name = name, description = name, homepage = "local", languages = {}, licenses = {}, categories = {},
    source = { id = "pkg:generic/" .. name .. "@1.0", build = { run = run } },
    bin = { [name] = name },
  }
end
package.preload.testserver = function()
  local spec = package_spec("testserver", 'cp "$RENORM_ROOT/tests/editor-lsp.py" testserver && chmod +x testserver')
  if vim.g.unsupported then spec.source.supported_platforms = { "win_arm64" } end
  return spec
end
package.preload.stylua = function()
  return package_spec("stylua", 'cp "$TEST_STYLUA" stylua && chmod +x stylua')
end
local confirmed = false
vim.fn.confirm = function(message)
  assert(message:find("testserver@", 1, true) and not message:find("undeclared", 1, true))
  confirmed = true
  return 1
end
local tools = require("renorm.tools")
vim.cmd.EditorRestoreTools()
assert(confirmed)
if vim.g.unsupported then
  assert(vim.wait(3000, function()
    return vim.fn.execute("messages"):find("current platform is unsupported", 1, true)
  end, 40), vim.fn.execute("messages"))
  assert(not tools.command("testserver") and not registry.is_installed("testserver"))
  return
end
assert(vim.wait(4500, function()
  return tools.command("testserver") ~= nil and (not vim.env.TEST_STYLUA or tools.command("stylua") ~= nil)
end, 40), vim.fn.execute("messages") .. "\n" .. vim.inspect(vim.fn.readfile(vim.fn.stdpath("log") .. "/mason.log")))
assert(not registry.is_installed("stylua") or vim.env.TEST_STYLUA)
