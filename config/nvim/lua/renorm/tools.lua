-- Personal Mason packages never enter PATH or the workspace execution plan.
local M = {}
local uv = vim.uv
local features = require("renorm.features")
local root
local declared = {}

local function identifier(value)
  return type(value) == "string" and value:match("^[%w_][%w_.+%-]*$")
end

function M.declare(specs)
  local servers = {}
  for name, spec in pairs(specs) do
    assert(identifier(name) and type(spec) == "table", "Invalid package: " .. tostring(name))
    assert(identifier(spec.bin or name), "Invalid executable for " .. name)
    assert(name ~= "tinymist" and spec.bin ~= "tinymist" and spec.lsp ~= "tinymist",
      "Tinymist is reserved for RenormTerm")
    assert((spec.managed == true and not spec.version) or
      (not spec.managed and (spec.version == nil or identifier(spec.version))), "Choose managed or an exact version for " .. name)
    for _, dep in ipairs(spec.requires or {}) do assert(identifier(dep), "Invalid prerequisite: " .. name) end
    if spec.lsp then
      assert(identifier(spec.lsp) and not servers[spec.lsp], "Invalid or duplicate server: " .. tostring(spec.lsp))
      servers[spec.lsp] = true
    end
  end
  declared = specs
end

local function prerequisite(spec)
  for _, dep in ipairs(spec.requires or {}) do
    if vim.fn.executable(dep) ~= 1 then return "missing " .. dep end
  end
end

local function receipt_matches(package, name, spec, path)
  local file = package .. "/mason-receipt.json"
  local receipt = require("mason-core.receipt").InstallReceipt.from_json(
    vim.json.decode(table.concat(vim.fn.readfile(file), "\n")))
  local target = receipt.install_options.target
  local link = receipt.links.bin[spec.bin or name]
  local version = receipt:get_installed_package_version()
  return receipt.name == name and identifier(version) and (not spec.version or version == spec.version)
    and (not target or require("mason-core.platform").is[target])
    and link and uv.fs_realpath(package .. "/" .. link) == path
end

function M.command(name)
  local spec = declared[name]
  if not spec then return end
  if spec.managed then return features.executable(name) end
  local reason = prerequisite(spec)
  if reason then return nil, reason end
  local bin = root .. "/bin/" .. (spec.bin or name)
  local package = root .. "/packages/" .. name
  local path = uv.fs_realpath(bin)
  local base = uv.fs_realpath(root)
  if not base or not path or not vim.startswith(path, base .. "/packages/" .. name .. "/")
      or vim.fn.executable(bin) ~= 1 then return nil, "missing or unsafe executable" end
  local ok, matches = pcall(receipt_matches, package, name, spec, path)
  if not ok or not matches then return nil, "incompatible version, platform or receipt" end
  return bin
end

function M.enabled(name, ft, role)
  if name == "tinymist" then return features.component(ft, role) end
  local spec = declared[name]
  return spec and (not spec.managed or features.component(ft, role))
end

function M.start()
  local managed = features.lsp_servers()
  local missing = {}
  for name, spec in pairs(declared) do
    local server = spec.lsp
    local cmd, reason = M.command(name)
    if reason then missing[#missing + 1] = name .. ": " .. reason end
    if cmd and server and (not spec.managed or vim.tbl_contains(managed, server)) then
      local defaults = vim.lsp.config[server] or {}
      local args = spec.args or (type(defaults.cmd) == "table" and vim.list_slice(defaults.cmd, 2) or {})
      local config = vim.deepcopy(spec.config or {})
      config.cmd = vim.list_extend({ cmd }, args)
      vim.lsp.config(server, config)
      vim.lsp.enable(server)
    end
  end
  if #missing > 0 then
    vim.notify(table.concat(missing, "\n") .. "\nReview with :EditorRestoreTools", vim.log.levels.WARN)
  end
end

-- No registry lookup until the user has seen and accepted the list.
local function restore()
  local pending, review = {}, {}
  for _, name in ipairs(vim.fn.sort(vim.tbl_keys(declared))) do
    local spec = declared[name]
    if not spec.managed then
      local command, reason = M.command(name)
      if not command then
        local blocked = prerequisite(spec)
        review[#review + 1] = (blocked and "Skip " or "Install ") .. name .. "@" .. (spec.version or "latest") .. " (" .. reason .. ")"
        if not blocked then pending[#pending + 1] = name end
      end
    end
  end
  if #pending == 0 then
    return vim.notify(#review == 0 and "No personal tools need installation." or table.concat(review, "\n"))
  end
  if vim.fn.confirm(table.concat(review, "\n"), "&Install\n&Cancel", 2) ~= 1 then return end
  local registry = require("mason-registry")
  registry.refresh(function(ready)
    if not ready then return vim.notify("Cannot refresh Mason registry. Check connectivity and retry.", vim.log.levels.WARN) end
    for _, name in ipairs(pending) do
      local ok, err = pcall(function()
        registry.get_package(name):install({ version = declared[name].version }, vim.schedule_wrap(function(success, failure)
          local cmd, reason = M.command(name)
          if success and cmd then
            vim.notify(name .. " installed. Reopen the workspace to activate.")
          else
            vim.notify(name .. ": " .. tostring(failure or reason), vim.log.levels.WARN)
          end
        end))
      end)
      if not ok then vim.notify(name .. ": " .. tostring(err), vim.log.levels.WARN) end
    end
  end)
end

function M.setup(directory)
  root = directory
  require("mason").setup({ install_root_dir = root, PATH = "skip" })
  vim.api.nvim_create_user_command("EditorRestoreTools", restore, {})
end

return M
