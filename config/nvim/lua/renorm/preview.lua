local M = {}
local workspace = require("renorm.workspace")
local filetype = require("renorm.filetype")
local features = require("renorm.features")
local settings = require("renorm.preview_settings")
local instances = {}
local exports = {}
local sequence = 0
local sweep
local queued = {}
local finalized
local checkpointed
local mark_command = "renorm-session"
-- Neovim 0.12 can turn a notification into a blocking hit-enter prompt, which
-- stops the event loop while a preview has focus and would freeze conversions.
-- Ask it to truncate the message instead of waiting for a key.
local notify_options = vim.fn.has("nvim-0.12") == 1 and { _truncate = true } or nil
local function notify(message, level)
  vim.notify(message, level, notify_options)
end
M.notify = notify
local conversion_timeout = 120000
local restore_conversion_wait = conversion_timeout + 2000
local live_start_timeout = 10000
local lifecycle = vim.api.nvim_create_augroup("RenormPreviewLifecycle", { clear = true })

local function request_save()
  local terminals = package.loaded["renorm.terminals"]
  if terminals then terminals.schedule_save() end
end

local function read_state(path)
  if vim.fn.filereadable(path) ~= 1 then return end
  local ok, state = pcall(function() return vim.json.decode(table.concat(vim.fn.readfile(path), "\n")) end)
  if ok and type(state) == "table" then return state end
end

local function pdf_command(pane, command)
  local args = { "write", "--pane-id", pane }
  for byte = 1, #command do args[#args + 1] = tostring(command:byte(byte)) end
  args[#args + 1] = "13"
  return workspace.action(args)
end

local function resume_pdf(current, attempts)
  if current.closed or attempts == 0 then return end
  local result = workspace.action({ "dump-screen", "--pane-id", current.pane })
  if result and result.code == 0 and result.stdout:find("NORMAL", 1, true) then
    pdf_command(current.pane, ":jump " .. mark_command)
  else
    vim.defer_fn(function() resume_pdf(current, attempts - 1) end, 150)
  end
end

local function preview_dir()
  local base = vim.env.RENORM_CACHE or vim.fn.stdpath("cache")
  if vim.env.RENORM_WORKSPACE and vim.env.RENORM_WORKSPACE:match("^renormterm%-%x+$") then
    base = base .. "/workspaces/" .. vim.env.RENORM_WORKSPACE
  end
  return base .. "/preview/" .. vim.fn.getpid()
end

function M.export_dir()
  return preview_dir() .. "/exports"
end

local function dispose(current)
  instances[current.key] = nil
  current.closed = true
  if current.job then
    pcall(function() current.job:kill(9) end)
    current.job = nil
  end
  if current.timer then current.timer:stop(); current.timer:close() end
  if current.startup then current.startup:stop(); current.startup:close() end
  if current.group then vim.api.nvim_del_augroup_by_id(current.group) end
  vim.fn.delete(current.dir, "rf")
  if not next(instances) and sweep then sweep:stop(); sweep:close(); sweep = nil end
  request_save()
end

local function live_panes()
  local list = workspace.panes()
  if not list then return end
  local live = {}
  for _, entry in ipairs(list) do
    if not entry.is_plugin and not entry.exited then
      live[entry.pane_id or ("terminal_" .. tostring(entry.id))] = true
    end
  end
  return live
end

function M.snapshot()
  if finalized then return finalized end
  local result, ordered = {}, {}
  local live = next(instances) and live_panes()
  for _, current in pairs(instances) do
    if not live or not current.pane or live[current.pane] then
      ordered[#ordered + 1] = current
    end
  end
  table.sort(ordered, function(a, b) return a.order < b.order end)
  for _, current in ipairs(ordered) do
    result[#result + 1] = { path = current.path, kind = current.backend, direction = current.direction,
      state = read_state(current.dir .. "/state.json") or current.state }
  end
  vim.list_extend(result, queued)
  return result
end

function M.checkpoint(force)
  if checkpointed and not force then return end
  checkpointed = true
  local live = next(instances) and live_panes()
  if not live then return end
  local bookmarks = {}
  for _, current in pairs(instances) do
    if live[current.pane] and (current.backend == "pdf" or current.backend == "watch") then
      local reader = current.dir .. "/reader"
      if vim.uv.os_uname().sysname == "Darwin" then reader = reader .. "/Library/Application Support" end
      local path = reader .. "/termpdf/marks.json"
      local old = vim.uv.fs_stat(path)
      local before = read_state(path)
      workspace.action({ "write", "--pane-id", current.pane, "27" })
      local rc = pdf_command(current.pane, ":mark " .. mark_command)
      if rc and rc.code == 0 then bookmarks[#bookmarks + 1] = { current, path, old, before } end
    end
  end
  if #bookmarks > 0 then
    vim.wait(450, function()
      return vim.iter(bookmarks):all(function(item)
        local stat = vim.uv.fs_stat(item[2])
        return stat and (not item[3] or not vim.deep_equal(stat.mtime, item[3].mtime))
      end)
    end, 30)
    for _, item in ipairs(bookmarks) do
      local current, path = item[1], item[2]
      local data = read_state(path)
      local mark
      local previous = item[4] and item[4].documents or {}
      for key, doc in pairs(data and data.documents or {}) do
        local value = doc.marks and doc.marks[mark_command]
        if value and not vim.deep_equal(doc, previous[key]) then
          mark = value
          break
        end
      end
      if mark then
        current.state = { mark = mark }
        vim.fn.writefile({ vim.json.encode(current.state) }, current.dir .. "/state.json")
      end
    end
  end
end

vim.api.nvim_create_autocmd("VimLeavePre", { group = lifecycle, callback = function()
  M.checkpoint()
  finalized = M.snapshot()
  for _, current in pairs(instances) do
    if current.pane then workspace.action({ "close-pane", "--pane-id", current.pane }) end
    dispose(current)
  end
  vim.fn.delete(preview_dir(), "rf")
end })

local function display(current, path)
  local title = "Preview · " .. vim.fn.fnamemodify(current.path, ":t")
  local width = vim.o.columns
  local editor = workspace.pane("terminal_" .. (vim.env.ZELLIJ_PANE_ID or ""))
  if editor then
    for _, pane in ipairs(workspace.panes() or {}) do
      if pane.tab_id == editor.tab_id and not pane.is_suppressed and not pane.is_floating then
        width = math.max(width, pane.pane_x + pane.pane_columns)
      end
    end
  end
  local direction = current.direction or ((width < 105 or vim.o.columns < 40) and "down" or "right")
  local pane, err, placed = workspace.open(title, { "_view", current.backend, path, current.dir }, {
    cwd = current.root, direction = direction, background = current.restored,
  })
  if not pane then
    dispose(current)
    notify(err, vim.log.levels.WARN)
    return
  end
  current.pane, current.direction = pane, placed or direction
  request_save()
  if not current.restored then
    local _, focus_error = workspace.focus(pane)
    if focus_error then notify(focus_error, vim.log.levels.WARN) end
  elseif current.state and current.state.mark then
    vim.defer_fn(function() resume_pdf(current, 30) end, 150)
  end
  if sweep then return end
  sweep = vim.uv.new_timer()
  local tick
  tick = vim.schedule_wrap(function()
    if not sweep then return end
    local live = live_panes()
    if live then
      for _, instance in pairs(instances) do
        if instance.pane and not live[instance.pane] then dispose(instance) end
      end
    end
    if sweep then sweep:start(750, 0, tick) end
  end)
  sweep:start(750, 0, tick)
end

local function executable(name)
  local path = vim.fn.exepath(name)
  if path == "" then return nil end
  return path
end

local function live_failure(current, reason)
  if current.closed or current.live_failure then return end
  current.live_failure = true
  local name = vim.fn.fnamemodify(current.path, ":t")
  dispose(current)
  vim.schedule(function()
    notify("Live preview is unavailable for " .. name .. ": " .. reason, vim.log.levels.WARN)
  end)
end

local function conversion_message(result)
  local text = result and ((result.stderr or ""):gsub("%s+$", "")) or ""
  if text == "" then text = result and ((result.stdout or ""):gsub("%s+$", "")) or "" end
  return text:match("[^\n]+") or ("exit code " .. tostring(result and result.code or "unknown"))
end

local function clip_display(text, width)
  if vim.fn.strdisplaywidth(text) <= width then return text end
  local limit, clipped = math.max(0, width - 3), ""
  for index = 0, vim.fn.strchars(text) - 1 do
    local character = vim.fn.strcharpart(text, index, 1)
    if vim.fn.strdisplaywidth(clipped .. character) > limit then break end
    clipped = clipped .. character
  end
  return clipped .. "..."
end

local function conversion_failed(current, result)
  if current.closed then return end
  current.job = nil
  current.failed = true
  local detail = conversion_message(result)
  local name = vim.fn.fnamemodify(current.path, ":t")
  dispose(current)
  -- Conversion errors can be longer than the command line. Keep the warning
  -- on one line, measured in screen cells so wide filenames and messages do
  -- not wrap into Neovim's blocking hit-enter prompt.
  local message = "Preview conversion failed for " .. name .. ": " .. detail
  local width = math.max(20, (vim.o.columns or 80) - 12)
  vim.schedule(function() notify(clip_display(message, width), vim.log.levels.WARN) end)
end

local function conversion_remaining(current)
  return math.max(1, current.deadline - vim.uv.now())
end

local function conversion_run(current, args, callback)
  local ok, job = pcall(vim.system, args, {
    cwd = current.dir, env = { TMPDIR = current.dir }, text = true, timeout = conversion_remaining(current),
  }, function(result)
    vim.schedule(function()
      if current.closed then return end
      current.job = nil
      if result.code ~= 0 then return conversion_failed(current, result) end
      callback()
    end)
  end)
  if not ok then return conversion_failed(current, { stderr = tostring(job) }) end
  current.job = job
end

local function conversion_ready(current)
  if vim.fn.filereadable(current.output) ~= 1 then
    return conversion_failed(current, { stderr = "the converter produced no output" })
  end
  display(current, current.output)
end

local function start_conversion(current)
  local format = filetype.pandoc_format(current.path)
  local pandoc = executable("pandoc")
  local typst = current.backend == "pdf" and executable("typst") or nil
  if not format or not pandoc or (current.backend == "pdf" and not typst) then
    return conversion_failed(current, { stderr = "the converter is unavailable" })
  end
  if format == "typst" and not filetype.pandoc_typst() then
    return conversion_failed(current, { stderr = "the installed Pandoc does not support Typst input" })
  end
  current.deadline = vim.uv.now() + conversion_timeout
  local args = { pandoc, "--from", format, "--resource-path", vim.fs.dirname(current.path) }
  if current.backend == "markdown" then
    vim.list_extend(args, { "--to", "gfm-raw_html", "--wrap=none", "--extract-media=.",
      "--output", "converted.md" })
    current.output = current.dir .. "/converted.md"
    args[#args + 1] = current.path
    return conversion_run(current, args, function() conversion_ready(current) end)
  end
  vim.list_extend(args, { "--to", "typst", "--standalone", "--extract-media=.",
    "--output", "converted.typ" })
  args[#args + 1] = current.path
  current.output = current.dir .. "/preview.pdf"
  conversion_run(current, args, function()
    if vim.fn.filereadable(current.dir .. "/converted.typ") ~= 1 then
      return conversion_failed(current, { stderr = "Pandoc produced no Typst source" })
    end
    conversion_run(current, { typst, "compile", "--root", current.dir, "converted.typ", "preview.pdf" },
      function() conversion_ready(current) end)
  end)
end

local function start_typst_static(current)
  local typst = executable("typst")
  if not typst then
    return conversion_failed(current, { stderr = "the Typst compiler is unavailable" })
  end
  current.deadline = vim.uv.now() + conversion_timeout
  current.output = current.dir .. "/preview.pdf"
  conversion_run(current,
    { typst, "compile", "--root", current.root, current.path, "preview.pdf" },
    function() conversion_ready(current) end)
end

local refresh
local function schedule(current, delay)
  if current.closed then return end
  current.timer:start(delay or 300, 0, vim.schedule_wrap(function() refresh(current) end))
end

refresh = function(current)
  if current.closed then return end
  local source = current.source
  local client = vim.lsp.get_clients({ bufnr = source, name = "tinymist" })[1]
  if not client then
    if not executable("tinymist") then
      live_failure(current, "Tinymist is not installed.")
    end
    return
  end
  current.live_attached = true
  local output = current.output
  if exports[output] then
    current.pending = true
    return
  end
  exports[output] = current
  current.pending = false
  vim.fn.delete(output)
  local function ready(error_message)
    exports[output] = nil
    if not current.closed then
      if not error_message and vim.fn.filereadable(output) == 1 and vim.uv.fs_rename(output, current.pdf) then
        current.failed = false
        if not current.pane then display(current, current.pdf) end
      elseif not current.pane and not current.failed then
        current.failed = true
        if type(error_message) == "string" and error_message ~= "" then
          notify("Live preview failed for " .. vim.fn.fnamemodify(current.path, ":t")
            .. ": " .. error_message, vim.log.levels.WARN)
        else
          notify("Live preview is waiting for a valid document.", vim.log.levels.INFO)
        end
      end
    end
    vim.fn.delete(output)
    for _, instance in pairs(instances) do
      if instance.output == output and instance.pending then schedule(instance, 0) end
    end
  end
  -- Keep the shared output locked until Tinymist replies, even if its pane closes.
  local requested = client:request("workspace/executeCommand", {
    command = "tinymist.exportPdf", arguments = { current.path },
  }, ready, source)
  if not requested then ready(true) end
end

local function route(path, mode)
  local backend, message, kind = filetype.preview(path, mode or "auto")
  local typst_static = backend == "pdf" and kind == "watch"
  local convert = (backend == "markdown" and kind ~= "markdown")
    or (backend == "pdf" and kind ~= "pdf" and kind ~= "watch")
  return backend, message, kind, typst_static, convert
end

function M.allowed(path, mode)
  local backend, _, _, typst_static, convert = route(path, mode)
  if not backend then return true end
  local feature
  if backend == "image" then
    feature = "image_preview"
  elseif typst_static then
    feature = "typst_static_preview"
  elseif convert then
    feature = "document_preview"
  elseif backend == "pdf" then
    feature = "pdf_preview"
  elseif backend == "watch" then
    feature = "typst_preview"
  end
  return feature == nil or features.enabled(feature), feature
end

function M.open(path, mode, record)
  if finalized then return end
  if not path or path == "" or vim.fn.filereadable(path) ~= 1 then
    if record then return end
    return notify("Select a saved file to preview", vim.log.levels.WARN)
  end
  path = vim.fn.fnamemodify(path, ":p")
  local backend, message, kind, typst_static, convert = route(path, mode)
  if record and backend ~= record.kind then return end
  if not backend then
    return notify(message or "Preview unavailable for this file type.", vim.log.levels.INFO)
  end
  local allowed, feature = M.allowed(path, mode)
  if not allowed then
    return features.notify(feature)
  end
  if vim.env.RENORM_BROWSE_RESULT or not workspace.available() then
    return notify("Preview requires the RenormTerm workspace.", vim.log.levels.INFO)
  end
  if typst_static and not executable("typst") then
    return notify("Preview unavailable: Typst is not installed.", vim.log.levels.WARN)
  end
  if backend == "watch" and not executable("tinymist") then
    return notify("Live preview unavailable: Tinymist is not installed.", vim.log.levels.WARN)
  end
  if backend == "markdown" then
    if vim.fn.isdirectory(vim.env.RENORM_DATA .. "/lazy/render-markdown.nvim") == 0 then
      return notify("Preview unavailable: Markdown renderer is missing.", vim.log.levels.WARN)
    end
    for _, lang in ipairs({ "markdown", "markdown_inline" }) do
      local ok, loaded = pcall(vim.treesitter.language.add, lang)
      if not ok or not loaded then
        return notify("Preview unavailable: Markdown parser is missing.", vim.log.levels.WARN)
      end
    end
  end
  local key = backend .. "\0" .. (vim.uv.fs_realpath(path) or path)
  local current = instances[key]
  if current then
    if record or not current.pane then return end
    local focused, err = workspace.focus(current.pane)
    if focused ~= false then
      if err then notify(err, vim.log.levels.WARN) end
      return
    end
    dispose(current)
  end
  if convert then
    if not executable("pandoc") then
      return notify("Preview unavailable: Pandoc is not installed.", vim.log.levels.WARN)
    end
    if backend == "pdf" and not executable("typst") then
      return notify("Preview unavailable: Typst is not installed.", vim.log.levels.WARN)
    end
    if not filetype.pandoc_format(path) then
      return notify("Preview unavailable for this file type.", vim.log.levels.INFO)
    end
  end

  sequence = sequence + 1
  current = { key = key, path = path, backend = backend, dir = preview_dir() .. "/" .. sequence,
    root = vim.fs.root(path, ".git") or vim.fs.dirname(path), order = sequence,
    converted = convert or typst_static, restored = record ~= nil,
    direction = record and record.direction, state = record and record.state }
  instances[key] = current
  vim.fn.mkdir(current.dir, "p", 448)
  if current.state then
    vim.fn.writefile({ vim.json.encode(current.state) }, current.dir .. "/state.json")
  end
  if typst_static then
    start_typst_static(current)
    return current
  end
  if convert then
    start_conversion(current)
    return current
  end
  if backend ~= "watch" then
    display(current, path)
    return current
  end

  vim.fn.mkdir(M.export_dir(), "p", 448)
  current.pdf = current.dir .. "/preview.pdf"
  current.output = M.export_dir() .. "/" .. vim.fn.fnamemodify(path, ":t:r") .. ".pdf"
  current.timer = vim.uv.new_timer()
  current.startup = vim.uv.new_timer()
  current.startup:start(live_start_timeout, 0, vim.schedule_wrap(function()
    if current.closed or current.pane or current.live_attached then return end
    live_failure(current, "Tinymist did not start.")
  end))
  current.group = vim.api.nvim_create_augroup("RenormPreview" .. sequence, { clear = true })
  current.source = vim.fn.bufadd(path)
  vim.api.nvim_create_autocmd("LspAttach", { group = current.group, buffer = current.source,
    callback = function() schedule(current) end })
  vim.fn.bufload(current.source)
  local events = { "BufWritePost" }
  if not vim.g.renorm_typst_save_only then vim.list_extend(events, { "TextChanged", "TextChangedI" }) end
  vim.api.nvim_create_autocmd(events, { group = current.group, pattern = "*.typ",
    callback = function(event)
      -- Tinymist resolves imports, but it only exports when asked. Refresh for
      -- this source or any Typst file below the same project root so imported
      -- chapters rebuild their document. The conservative root check may
      -- rebuild unrelated previews, but each instance keeps its own PDF path
      -- and export lock, so their rendered content cannot bleed together.
      if event.buf == current.source or vim.fs.relpath(current.root, vim.api.nvim_buf_get_name(event.buf)) then
        schedule(current)
      end
    end })
  schedule(current)
  return current
end

function M.focused_path()
  local files = package.loaded["renorm.files"]
  if files and files.focused and files.focused() then
    return files.selected_path and files.selected_path()
  end
  local buf = vim.api.nvim_get_current_buf()
  if vim.bo[buf].buftype ~= "" then return end
  local name = vim.api.nvim_buf_get_name(buf)
  if name ~= "" then return name end
end

function M.source_for_pane(pane)
  if not pane then return end
  for _, current in pairs(instances) do
    if not current.closed and current.pane == pane then return current.path end
  end
end

function M.open_preferred(path)
  if not path or path == "" then path = M.focused_path() end
  if not path then return notify("Select a saved file to preview", vim.log.levels.WARN) end
  local value = settings.get(path)
  if value == "disabled" then
    return notify("Preview is disabled for ." .. vim.fn.fnamemodify(path, ":e"):lower() .. " files.",
      vim.log.levels.INFO)
  end
  local mode = "auto"
  if value == "pdf" or value == "live" or value == "markdown" then
    if filetype.preview(path, value) then mode = value end
  end
  return M.open(path, mode)
end

function M.restore(records)
  if not vim.islist(records) or not vim.env.ZELLIJ_PANE_ID then return end
  for _, record in ipairs(records) do
    if type(record) == "table" and type(record.path) == "string" and record.path:sub(1, 1) == "/"
      and type(record.kind) == "string" then
      queued[#queued + 1] = {
        path = record.path, kind = record.kind, state = type(record.state) == "table" and record.state or nil,
        direction = (record.direction == "right" or record.direction == "down") and record.direction or nil,
      }
    end
  end
  local function next_preview()
    if finalized or #queued == 0 then return end
    local record = table.remove(queued, 1)
    local ok, current = pcall(M.open, record.path, record.kind, record)
    if not ok or type(current) ~= "table" then current = nil end
    local started = vim.uv.now()
    local limit = current and current.converted and restore_conversion_wait or 2500
    local function advance()
      if not current or current.pane or current.closed or current.failed or vim.uv.now() - started >= limit then
        request_save()
        vim.schedule(next_preview)
      else
        vim.defer_fn(advance, 100)
      end
    end
    advance()
  end
  vim.schedule(next_preview)
end

function M.command(path, mode)
  if path == nil or path == "" then path = M.focused_path() end
  if not path then return notify("Select a saved file to preview", vim.log.levels.WARN) end
  if mode == nil or mode == "auto" then return M.open_preferred(path) end
  M.open(path, mode)
end

return M
