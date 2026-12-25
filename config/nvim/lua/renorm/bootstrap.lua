local M = {}

local parsers = { "bash", "c", "cpp", "diff", "json", "lua", "markdown", "markdown_inline", "python", "toml", "typst" }

local function receipt(name)
  local path = vim.env.RENORM_DATA .. "/mason/packages/" .. name .. "/mason-receipt.json"
  if vim.fn.filereadable(path) == 1 then
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end
end

local function unavailable_plugins()
  local lock = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/lazy-lock.json"), "\n"))
  local names = {}
  for name, spec in pairs(lock) do
    local result = vim.system({ "git", "-C", vim.env.RENORM_DATA .. "/lazy/" .. name, "rev-parse", "HEAD" },
      { text = true }):wait()
    if result.code ~= 0 or vim.trim(result.stdout) ~= spec.commit
      or vim.fn.filereadable(vim.env.RENORM_DATA .. "/lazy/" .. name .. ".cloning") ~= 0 then
      names[#names + 1] = name
    end
  end
  table.sort(names)
  return names
end

local function check_plugins()
  local names = unavailable_plugins()
  assert(#names == 0, "Locked plugins not available: " .. table.concat(names, ", "))
end

local function pinned_tools()
  local pinned = {}
  for _, file in ipairs({ "deps/mason.txt", "deps/mason-optional.txt" }) do
    local path = vim.env.RENORM_ROOT .. "/" .. file
    if vim.fn.filereadable(path) == 1 then
      for _, item in ipairs(vim.fn.readfile(path)) do
        local name, version = item:match("^(.+)@([^@]+)$")
        if name then pinned[name] = version end
      end
    end
  end
  return pinned
end

local function wanted_tools()
  local names = {}
  if vim.env.RENORM_MASON_NAMES then
    local ok, decoded = pcall(vim.json.decode, vim.env.RENORM_MASON_NAMES)
    if ok and type(decoded) == "table" then
      for _, name in ipairs(decoded) do names[name] = true end
      return names
    end
  end
  -- Private Mason intent comes only from authoritative installation records.
  local path = vim.env.RENORM_STATE .. "/private-installations.json"
  if vim.fn.filereadable(path) == 1 then
    local ok, data = pcall(function()
      return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
    end)
    if ok and type(data) == "table" and type(data.installations) == "table" then
      for name, record in pairs(data.installations) do
        if type(record) == "table" and record.backend == "Mason" then
          names[name] = true
        end
      end
    end
  end
  return names
end

function M.sync_mason(names)
  local selected = wanted_tools()
  if names then
    selected = {}
    for _, name in ipairs(names) do selected[name] = true end
  end
  local update_only = vim.env.RENORM_MASON_UPDATE_ONLY == "1"
  if next(selected) then
    local manager = require("mason")
    local darwin = vim.uv.os_uname().sysname == "Darwin"
    manager.setup({ install_root_dir = vim.env.RENORM_DATA .. "/mason", PATH = "skip",
      max_concurrent_installers = darwin and 8 or 4 })
    local registry = require("mason-registry")
    local wanted, pending, errors = {}, 0, {}
    local pinned = pinned_tools()
    for name in pairs(selected) do
      local version = pinned[name]
      if names then assert(version, "No Mason pin for " .. name) end
      if version then
        local existing = receipt(name)
        local source = existing and (existing.source or existing.primary_source)
        if (existing or not update_only) and (not source or not vim.endswith(source.id, "@" .. version)) then
          wanted[name] = version
        end
      end
    end
    if next(wanted) then
      local ready
      registry.refresh(function() ready = true end)
      assert(vim.wait(120000, function() return ready end, 100), "Mason registry refresh timed out")
      local remaining = {}
      for name, version in pairs(wanted) do
        pending = pending + 1
        remaining[name] = true
        registry.get_package(name):install({ version = version }, function(success, failure)
          if not success then
            errors[#errors + 1] = name .. ": " .. tostring(failure)
          end
          pending = pending - 1
          remaining[name] = nil
          if darwin then io.stderr:write("Mason " .. name .. (success and " installed\n" or " failed\n")) end
        end)
      end
      if not vim.wait(darwin and 1200000 or 300000, function() return pending == 0 end, 100) then
        local names = vim.tbl_keys(remaining)
        table.sort(names)
        error("Mason installation timed out: " .. table.concat(names, ", "))
      end
      assert(#errors == 0, table.concat(errors, "\n"))
    end
  end
end

function M.sync(reconcile)
  local plugins = reconcile and unavailable_plugins() or nil
  if not plugins or #plugins > 0 then
    require("lazy").install({ wait = true, show = false, lockfile = true })
    if plugins then plugins = unavailable_plugins() end
    if not plugins or #plugins > 0 then
      require("lazy").restore({ wait = true, show = false, plugins = plugins })
    end
  end
  check_plugins()
  M.sync_mason()
  require("nvim-treesitter").install(parsers):wait(300000)
end

function M.check()
  check_plugins()
  for _, parser in ipairs(parsers) do
    assert(vim.treesitter.language.add(parser), "Missing parser: " .. parser)
  end
end

return M
