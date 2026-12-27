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
  if reason then return nil, reason, true end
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

local function configure(server, spec, cmd)
  local defaults = vim.lsp.config[server] or {}
  local args = spec.args or (type(defaults.cmd) == "table" and vim.list_slice(defaults.cmd, 2) or {})
  local config = vim.deepcopy(spec.config or {})
  config.cmd = vim.list_extend({ cmd }, args)
  vim.lsp.config(server, config)
  return config.cmd
end

-- Only servers started from managed declarations belong to Settings.
local managed_commands = {}

function M.start()
  local managed = features.lsp_servers()
  local missing = {}
  for name, spec in pairs(declared) do
    local server = spec.lsp
    local cmd, reason = M.command(name)
    if reason then missing[#missing + 1] = name .. ": " .. reason end
    if cmd and server and (not spec.managed or vim.tbl_contains(managed, server)) then
      local command = configure(server, spec, cmd)
      if spec.managed then managed_commands[server] = command end
      vim.lsp.enable(server)
    end
  end
  if #missing > 0 then
    vim.notify(table.concat(missing, "\n") .. "\nReview with :EditorRestoreTools", vim.log.levels.WARN)
  end
end

local function switch_server(name, spec, enable)
  local server = spec.lsp
  local owned = managed_commands[server]
  if enable then
    if vim.lsp.is_enabled(server) then return end
    local cmd = M.command(name)
    if not cmd then return false end
    managed_commands[server] = configure(server, spec, cmd)
    vim.lsp.enable(server)
  elseif owned then
    -- Disabling by name stops every client of that name. Leave overrides alone.
    if not vim.deep_equal(vim.lsp.config[server].cmd, owned) then return false end
    for _, client in ipairs(vim.lsp.get_clients({ name = server, _uninitialized = true })) do
      if not vim.deep_equal(client.config.cmd, owned) then return false end
    end
    vim.lsp.enable(server, false)
    managed_commands[server] = nil
  end
end

function M.apply_languages(json)
  local before = features.lsp_servers()
  features.set_editor_components(vim.json.decode(json))
  local after = features.lsp_servers()
  local success = true
  for name, spec in pairs(declared) do
    if spec.managed and spec.lsp then
      local enable = vim.tbl_contains(after, spec.lsp)
      if enable ~= vim.tbl_contains(before, spec.lsp) then
        local ok, result = pcall(switch_server, name, spec, enable)
        if not ok or result == false then success = false end
      end
    end
  end
  local typst = vim.tbl_contains(after, "tinymist")
  if typst ~= vim.tbl_contains(before, "tinymist") then
    require("renorm.tinymist").set_enabled(typst)
  end
  vim.api.nvim_exec_autocmds("User", { pattern = "RenormLanguagesChanged", modeline = false })
  return success and 1 or 0
end

-- No registry lookup until the user has seen and accepted the list.
local function restore()
  local pending, review, skipped = {}, {}, {}
  for _, name in ipairs(vim.fn.sort(vim.tbl_keys(declared))) do
    local spec = declared[name]
    if spec.managed then
      skipped[#skipped + 1] = "Skip " .. name .. " (managed by Manager → Packages)"
    else
      local command, reason, blocked = M.command(name)
      if command or blocked then
        skipped[#skipped + 1] = "Skip " .. name .. " (" .. (reason or "already installed") .. ")"
      else
        pending[#pending + 1] = name
        review[#review + 1] = name .. "@" .. (spec.version or "latest") .. " (" .. reason .. ")"
      end
    end
  end
  local done = require("renorm.restore").review("Install personal language tools", review, skipped)
  if not done then return end
  local registry = require("mason-registry")
  registry.refresh(function(ready)
    for _, name in ipairs(pending) do
      local ok, err = pcall(function()
        assert(ready, "Cannot refresh Mason registry. Check connectivity and retry.")
        local opts = { version = declared[name].version }
        registry.get_package(name):install(opts, vim.schedule_wrap(function(success, failure)
          local cmd, reason = M.command(name)
          if success and cmd then
            done(name)
          else
            done(name, failure or reason or "Check :MasonLog and retry.")
          end
        end))
      end)
      if not ok then done(name, err) end
    end
  end)
end

function M.setup(directory)
  root = directory
  require("mason").setup({ install_root_dir = root, PATH = "skip" })
  vim.api.nvim_create_user_command("EditorRestoreTools", restore, {})
end

return M
