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
    if spec.import then
      local source = spec.import
      if not imports[source] and spec.enabled ~= false and spec.cond ~= false then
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
    for _, id in pairs({ name, spec[1], spec.url, spec.dir }) do
      local base = id:gsub("/$", ""):gsub("%.git$", ""):match("[^/]+$")
      if lock[base] then error(origin .. " conflicts with core plugin " .. base) end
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
    if not spec.dir and not spec.virtual and spec.enabled ~= false then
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
  local install, update, review = {}, {}, {}
  for name, item in pairs(config.plugins) do
    local pin = pins[name]
    if pin and item.url and not item._.is_local then
      local info = git.info(item.dir)
      if not item._.installed or not info or info.commit ~= pin.commit then
        local batch = item._.installed and update or install
        batch[#batch + 1] = name
        review[#review + 1] = name .. " @ " .. pin.commit:sub(1, 10)
      end
    end
  end
  if #review == 0 then return vim.notify("No locked plugins need restoration. Use :Lazy install for new entries.") end
  if vim.fn.confirm("Restore locked plugins?\n" .. table.concat(review, "\n"), "&Restore\n&Cancel", 2) ~= 1 then return end
  local path = config.options.lockfile
  local temp = vim.fn.tempname()
  config.options.lockfile = temp
  local ok, err = pcall(function()
    for _, batch in ipairs({ update, install }) do
      if #batch > 0 then
        lock.lock = vim.deepcopy(pins)
        local run = batch == install and require("lazy").install or require("lazy").restore
        run({ plugins = batch, wait = true, lockfile = true, show = false })
        for _, name in ipairs(batch) do
          local item = config.plugins[name]
          local info = git.info(item.dir)
          assert(info and info.commit == pins[name].commit and not require("lazy.core.plugin").has_errors(item),
            "Could not restore " .. name .. ". Check :Lazy and retry.")
        end
      end
    end
  end)
  config.options.lockfile = path
  lock.lock = pins
  vim.fn.delete(temp)
  if not ok then return vim.notify(tostring(err), vim.log.levels.WARN) end
  vim.notify("Plugins restored. Reopen the workspace to activate.")
end

return M
