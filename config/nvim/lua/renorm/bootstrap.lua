local M = {}

local parsers = { "bash", "c", "cpp", "diff", "json", "lua", "markdown", "markdown_inline", "python", "toml", "typst" }

local function receipt(name)
  local path = vim.env.RENORM_DATA .. "/mason/packages/" .. name .. "/mason-receipt.json"
  if vim.fn.filereadable(path) == 1 then
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end
end

local function check_plugins()
  local lock = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/lazy-lock.json"), "\n"))
  for name, spec in pairs(lock) do
    local result = vim.system({ "git", "-C", vim.env.RENORM_DATA .. "/lazy/" .. name, "rev-parse", "HEAD" },
      { text = true }):wait()
    assert(result.code == 0 and vim.trim(result.stdout) == spec.commit
      and vim.fn.filereadable(vim.env.RENORM_DATA .. "/lazy/" .. name .. ".cloning") == 0,
      "Locked plugin not available: " .. name)
  end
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
  local selected = vim.env.RENORM_DATA .. "/mason-selected.txt"
  if vim.fn.filereadable(selected) == 1 then
    local names = {}
    for _, name in ipairs(vim.fn.readfile(selected)) do
      if name ~= "" then names[name] = true end
    end
    return names
  end
  local names = {}
  for _, item in ipairs(vim.fn.readfile(vim.env.RENORM_ROOT .. "/deps/mason.txt")) do
    local name = item:match("^(.+)@([^@]+)$")
    if name then names[name] = true end
  end
  return names
end

function M.sync()
  require("lazy").install({ wait = true, show = false, lockfile = true })
  require("lazy").restore({ wait = true, show = false })
  check_plugins()
  local selected = wanted_tools()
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
  require("nvim-treesitter").install(parsers):wait(300000)
end

function M.prune(names)
  require("mason").setup({ install_root_dir = vim.env.RENORM_DATA .. "/mason", PATH = "skip" })
  local registry = require("mason-registry")
  local pending, errors = #names, {}
  for _, name in ipairs(names) do
    registry.get_package(name):uninstall({}, function(success, failure)
      if not success then errors[#errors + 1] = tostring(failure) end
      pending = pending - 1
    end)
  end
  if not vim.wait(30000, function() return pending == 0 end, 100) or #errors > 0 then
    io.stderr:write(table.concat(errors, "\n"))
    vim.cmd.cquit()
  end
end

function M.check()
  check_plugins()
  for _, parser in ipairs(parsers) do
    assert(vim.treesitter.language.add(parser), "Missing parser: " .. parser)
  end
end

return M
