local M = {}
local uv = vim.uv

local function outside_core(path)
  local real = uv.fs_realpath(path) or vim.fs.normalize(path)
  for _, root in ipairs({ vim.env.RENORM_DATA, vim.env.RENORM_CONFIG }) do
    root = uv.fs_realpath(root) or root
    assert(real ~= root and not vim.startswith(real, root .. "/"), "Core path conflict: " .. path)
  end
end

function M.check_data(data, directory)
  outside_core(vim.fs.dirname(data))
  local repo = uv.fs_realpath(directory)
  if repo and uv.fs_stat(data) then
    local downloads = assert(uv.fs_realpath(data))
    assert(repo ~= downloads and not vim.startswith(repo, downloads .. "/")
        and not vim.startswith(downloads, repo .. "/"),
      "Personal downloads and configuration must be in separate directories")
  end
  for _, path in ipairs({ data, data .. "/lazy", data .. "/mason", data .. "/mason/bin",
    data .. "/mason/packages", data .. "/mason/registries", data .. "/mason/staging" }) do
    local stat = uv.fs_lstat(path)
    assert(not stat or stat.type == "directory", "Expected a private directory: " .. path)
  end
end

-- Expand imports once before Lazy can merge specs. Preserve the origin of
-- dependencies, including aliases which would disappear during normalization.
function M.plugins(specs, lock, lockfile, root)
  outside_core(vim.fs.dirname(lockfile))
  local stat = uv.fs_lstat(lockfile)
  assert(not stat or (stat.type == "file" and stat.nlink == 1), "Unsafe plugin lock: " .. lockfile)
  if stat then
    local pins = vim.json.decode(table.concat(vim.fn.readfile(lockfile), "\n"))
    assert(type(pins) == "table", "Invalid plugin lock: " .. lockfile)
    for name, pin in pairs(pins) do
      assert(type(pin) == "table" and type(pin.commit) == "string" and #pin.commit == 40
        and pin.commit:match("^%x+$"), "Invalid locked commit for " .. name)
    end
  end
  local result = { { "folke/lazy.nvim", enabled = false } }
  local imports, missing = {}, {}
  local plugin = require("lazy.core.plugin").Spec
  local function collect(spec, origin, target)
    if type(spec) == "string" then spec = { spec } end
    assert(type(spec) == "table", "Invalid plugin spec in " .. origin)
    if #spec > 1 or vim.islist(spec) and type(spec[1]) ~= "string" then
      for _, child in ipairs(spec) do collect(child, origin, target) end
      return
    end
    local disabled = spec.enabled == false or spec.cond == false
    if spec.import then
      local source = spec.import
      if not disabled and not imports[source] then
        imports[source] = true
        if type(source) == "function" then
          collect(source(), spec.name or origin, result)
        else
          local files = {}
          require("lazy.core.util").lsmod(source, function(_, file) files[#files + 1] = file end)
          assert(#files > 0, "No plugin specs in " .. source)
          table.sort(files)
          for _, file in ipairs(files) do collect(dofile(file), file, result) end
        end
      end
      spec.import = nil
      if not (spec[1] or spec.url or spec.dir) then return end
    end
    local name = spec.name or plugin.get_name(spec.url or spec.dir or spec[1])
    if spec[1] and not spec.name and not spec[1]:match("^https?://") and not spec[1]:match("^git@") then
      name = spec[1]:match("^[^/]+/(.*)") or spec[1]
    end
    assert(name:match("^[%w_.%-]+$") and name ~= "." and name ~= "..", "Invalid plugin name: " .. name)
    if disabled then
      -- Keep a disabling override for Lazy to merge, without passing paths,
      -- dependencies, hooks or imports from a disabled declaration.
      target[#target + 1] = { name, enabled = spec.enabled, cond = spec.cond }
      missing[name] = nil
      return
    end
    for _, id in pairs({ name, spec[1], spec.url, spec.dir }) do
      local base = id:gsub("/$", ""):gsub("%.git$", ""):match("[^/]+$")
      if lock[base] then
        error(origin .. " → " .. name .. " conflicts with core plugin " .. base
          .. ". Remove or disable this declaration. Personal plugins were skipped.")
      end
    end
    if spec.dir then
      spec.dir = vim.fs.normalize(vim.fn.fnamemodify(spec.dir, ":p"))
      outside_core(spec.dir)
    end
    for _, key in ipairs({ "dependencies", "specs" }) do
      if spec[key] then
        local children = {}
        collect(spec[key], origin .. " → " .. name, children)
        spec[key] = children
      end
    end
    if not spec.dir and not spec.virtual then
      local installed = uv.fs_lstat(root .. "/" .. name)
      assert(not installed or installed.type == "directory", "Unsafe plugin path: " .. name)
      if not installed or uv.fs_lstat(root .. "/" .. name .. ".cloning") then
        missing[name] = true
        spec.lazy, spec.event, spec.ft, spec.keys, spec.cmd, spec.init = true, nil, nil, nil, nil, nil
      end
    end
    target[#target + 1] = spec
  end
  collect(specs, "plugins.lua", result)
  local project = not vim.g.renorm_personal_restore and vim.fs.find(".lazy.lua", { upward = true, type = "file" })[1]
  if project then
    local content = vim.secure.read(project)
    if content then collect(assert(loadstring(content, "@" .. project))(), project, result) end
  end
  if next(missing) then
    vim.notify("Missing personal plugins: " .. table.concat(vim.tbl_keys(missing), ", ")
      .. ". Use :EditorRestorePlugins or :Lazy install for new entries.", vim.log.levels.WARN)
  end
  return result
end

-- Lazy restore alone skips absent plugins. Both native operations rewrite
-- their lock on completion, even on partial failure. Keep the user's pins.
function M.restore()
  local config = require("lazy.core.config")
  local git = require("lazy.manage.git")
  local lock = require("lazy.manage.lock")
  lock.load()
  local pins = vim.deepcopy(lock.lock)
  local install, update, review, skipped = {}, {}, {}, {}
  for name, item in pairs(config.plugins) do
    local pin = pins[name]
    if item._.is_local or not item.url then
      skipped[#skipped + 1] = "Skip " .. name .. " (local)"
    elseif not pin then
      skipped[#skipped + 1] = "Skip " .. name .. " (no lock, use :Lazy install)"
    else
      local info = git.info(item.dir)
      if not item._.installed or not info or info.commit ~= pin.commit then
        local batch = item._.installed and update or install
        batch[#batch + 1] = name
        review[#review + 1] = name .. " @ " .. pin.commit:sub(1, 10)
      else
        skipped[#skipped + 1] = "Skip " .. name .. " (already installed)"
      end
    end
  end
  local done = require("renorm.restore").review("Restore locked plugins", review, skipped)
  if not done then return end
  local path = config.options.lockfile
  local temp = vim.fn.tempname()
  local failures = {}
  config.options.lockfile = temp
  for _, batch in ipairs({ update, install }) do
    if #batch > 0 then
      local ok, err = pcall(function()
        lock.lock = vim.deepcopy(pins)
        local run = batch == install and require("lazy").install or require("lazy").restore
        run({ plugins = batch, wait = true, lockfile = true, show = false })
      end)
      if not ok then
        for _, name in ipairs(batch) do failures[name] = tostring(err) end
      end
    end
  end
  config.options.lockfile = path
  lock.lock = pins
  vim.fn.delete(temp)
  for _, name in ipairs(vim.list_extend(install, update)) do
    local verified, result = pcall(function()
      local item = config.plugins[name]
      local info = git.info(item.dir)
      return info and info.commit == pins[name].commit and not require("lazy.core.plugin").has_errors(item)
    end)
    local failure = failures[name]
    if not verified or not result then failure = failure or "Check :Lazy and retry." end
    done(name, failure)
  end
end

return M
