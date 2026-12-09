local M = {}

local notify_options = vim.fn.has("nvim-0.12") == 1 and { _truncate = true } or nil
local registered = {}
local shutdown_pending = {}
local shutdown_fallback_ms = 2000
local reverse_pending
local mouse_timer
local forward_timeout = 1200
local reverse_timeout = 2000
local forward_recovery_ms = 500
local reverse_recovery_ms = 500
local visual = {
  feedback_ms = 1000,
  indicator_opacity = 0.45,
  indicator_px = { relative_to = "cell_height", scale = 2.2, min = 24, max = 64 },
}
local forward_color = "#03A9F4"
local reverse_color = "#E99C26"
local source_namespace = vim.api.nvim_create_namespace("renormterm_sync_source")
local source_highlight = "RenormSyncSourceLine"
vim.api.nvim_set_hl(0, source_highlight, {
  default = true,
  bg = "#ffd54f",
  fg = "#1a1a1a",
  bold = true,
  ctermbg = 221,
  ctermfg = 16,
  cterm = { bold = true },
})
local source_generation = 0
local source_buffer

local sync_message_id = "renorm.sync"
local sync_message_timer
local sync_message_active = false
local sync_message_text

local function stop_sync_timer()
  if sync_message_timer then
    sync_message_timer:stop()
    sync_message_timer:close()
    sync_message_timer = nil
  end
end

local function clear_sync_message()
  stop_sync_timer()
  sync_message_text = nil
  if sync_message_active then
    sync_message_active = false
    pcall(vim.api.nvim_echo, {}, false, { id = sync_message_id })
  end
end

local function notify(message, level, persistent)
  stop_sync_timer()
  local highlight = level == vim.log.levels.ERROR and "ErrorMsg"
    or level == vim.log.levels.WARN and "WarningMsg" or nil
  local chunk = highlight and { message, highlight } or { message }
  local ok = pcall(vim.api.nvim_echo, { chunk }, false, { id = sync_message_id })
  if not ok then
    vim.notify(message, level or vim.log.levels.INFO, notify_options)
    return
  end
  sync_message_active = true
  sync_message_text = message
  if not persistent then
    sync_message_timer = vim.uv.new_timer()
    sync_message_timer:start(2000, 0, vim.schedule_wrap(clear_sync_message))
  end
end

function M.message()
  return sync_message_text
end

local function canonical(path)
  return vim.uv.fs_realpath(path) or path
end

local function available(current)
  return current and current.sync and not current.closed and not current.sync.failed
end

local function synchronization_visible(current)
  local preview = package.loaded["renorm.preview"]
  if preview and preview.sync_visible then return preview.sync_visible(current) end
  return true
end

M.visible = synchronization_visible

local function socket_path(current)
  local root = vim.env.RENORM_SOCKETS
  if not root or root == "" then return end
  local stat = vim.uv.fs_stat(root)
  if not stat or stat.type ~= "directory" then return end
  local random = vim.fn.sha256(tostring(vim.uv.hrtime()) .. current.path):sub(1, 8)
  local path = string.format("%s/termpdf-%d-%d-%s.sock", root, vim.fn.getpid(), current.order, random)
  if #path > 100 then return end
  return path
end

local termpdf_path
local termpdf_capable
local function control_supported()
  local path = vim.fn.exepath("termpdf")
  if path == "" then return false end
  if termpdf_path == path then return termpdf_capable end
  termpdf_path = path
  local ok, result = pcall(function()
    return vim.system({ path, "--help" }, { text = true, timeout = 5000 }):wait()
  end)
  termpdf_capable = ok and result and result.code == 0
    and result.stdout:find("--control-socket", 1, true) ~= nil
  return termpdf_capable
end

local function send(current, message)
  local sync = current and current.sync
  if not sync or not sync.pipe or not sync.connected then return false end
  local ok = pcall(function()
    sync.pipe:write(vim.json.encode(message) .. "\n")
  end)
  if not ok then
    sync.connected = false
  end
  return ok
end

local function fail(current, reason)
  if not current or current.closed then return end
  local sync = current.sync
  if not sync or sync.failed then return end
  sync.failed = true
  sync.reason = reason
  sync.forward = nil
  sync.forward_attempt = nil
  sync.goto_pending = nil
  sync.pending_kind = nil
  if reverse_pending and reverse_pending.current == current then reverse_pending = nil end
  notify("TermPDF synchronization is unavailable: " .. reason, vim.log.levels.WARN, true)
end

local function bridge_send(current, message)
  local sync = current and current.sync
  if not sync or not sync.job or not sync.bridge_ready then return false end
  local ok, sent = pcall(function()
    return vim.fn.chansend(sync.job, vim.json.encode(message) .. "\n")
  end)
  return ok and sent and sent > 0
end

local function visual_fields(message, color)
  message.feedback_ms = visual.feedback_ms
  message.indicator_opacity = visual.indicator_opacity
  message.indicator_px = visual.indicator_px
  message.indicator_color = color
  return message
end

local function to_pdf(sync, page_no, x, y)
  local page = sync.pages[page_no]
  if not page then return end
  return page.x + x, page.y + page.height - y
end

local function to_source(sync, page_index, x, y, width, height)
  local page = sync.pages[page_index + 1]
  if not page then
    if not width or not height then return end
    page = { x = 0, y = 0, width = width, height = height }
  end
  return page_index + 1, x - page.x, page.height - (y - page.y)
end

M.to_pdf = to_pdf
M.to_source = to_source

-- Neovim delivers job output as readfile()-style line lists: the first item
-- may continue the previous partial line, and the last item may be partial.
local function feed_lines(pending, data)
  local lines = pending or { "" }
  lines[#lines] = lines[#lines] .. (data[1] or "")
  for index = 2, #data do lines[#lines + 1] = data[index] end
  local complete = #lines - 1
  local result = {}
  for index = 1, complete do result[#result + 1] = lines[index] end
  return result, complete > 0 and { lines[#lines] } or lines
end
M.feed_lines = feed_lines

local function choose_position(positions, visible)
  local best = positions[1]
  if not best then return end
  local distance = math.abs((best.page - 1) - visible)
  for index = 2, #positions do
    local position = positions[index]
    local candidate = math.abs((position.page - 1) - visible)
    if candidate < distance then
      best, distance = position, candidate
    end
  end
  return best
end

local function refresh_current(current)
  local preview = package.loaded["renorm.preview"]
  if preview and preview.refresh_live then preview.refresh_live(current) end
end

local function ready_for_forward(current)
  return available(current)
    and current.sync.connected
    and current.exported_revision == current.revision
    and current.pdf_digest ~= nil
    and current.sync.generation == current.pdf_digest
    and not current.compile_failed
end

local function clear_forward(current)
  if current.sync then
    current.sync.forward = nil
    current.sync.forward_attempt = nil
    current.sync.goto_pending = nil
    if current.sync.pending_kind == "goto" then current.sync.pending_kind = nil end
  end
end

local function send_goto(current, request, with_visual)
  local sync = current.sync
  if not sync or not sync.connected then return false end
  local message = {
    command = "goto",
    page_index = request.page - 1,
    x = request.x,
    y = request.y,
    expected_generation = sync.generation,
    anchor = 0.40,
    dead_zone = 0.05,
  }
  if with_visual and sync.visual_supported then
    visual_fields(message, forward_color)
  end
  if not send(current, message) then return false end
  sync.pending_kind = "goto"
  return true
end

local function send_highlight(current, point)
  local sync = current.sync
  if not sync or not sync.connected or not sync.highlight_supported then return end
  local message = {
    command = "highlight",
    page_index = point.page_index,
    x = point.x,
    y = point.y,
    expected_generation = point.generation,
  }
  if sync.visual_supported then visual_fields(message, reverse_color) end
  sync.highlight_pending = true
  if not send(current, message) then sync.highlight_pending = false end
end

local function flush_forward(current)
  local sync = current and current.sync
  local request = sync and sync.forward
  if not request or sync.pending_kind or sync.forward_attempt then return end
  if not synchronization_visible(current) then
    clear_forward(current)
    return
  end
  if sync.ready_at and vim.uv.now() < sync.ready_at then
    vim.defer_fn(function() flush_forward(current) end, sync.ready_at - vim.uv.now())
    return
  end
  if not ready_for_forward(current) then
    if current.revision ~= current.exported_revision then refresh_current(current) end
    return
  end
  local client = vim.lsp.get_client_by_id(sync.client_id)
  if not client or not sync.task_id or not sync.bridge_ready then return end
  sync.forward_attempt = request
  local ok, requested = pcall(function()
    return client:request("workspace/executeCommand", {
      command = "tinymist.scrollPreview",
      arguments = {
        sync.task_id,
        {
          event = "panelScrollTo",
          filepath = request.path,
          line = request.line,
          character = request.character,
        },
      },
    }, function(err)
      if err and sync.forward == request then
        clear_forward(current)
        fail(current, "Tinymist could not map the source position.")
      end
    end, current.source)
  end)
  if not ok or not requested then
    clear_forward(current)
    fail(current, "Tinymist could not map the source position.")
    return
  end
  vim.defer_fn(function()
    if current.closed or sync.forward ~= request or sync.forward_attempt ~= request then return end
    clear_forward(current)
    sync.forward_retry_at = vim.uv.now() + forward_recovery_ms
    notify("PDF source mapping timed out. Try again.", vim.log.levels.WARN)
  end, forward_timeout)
end

local start_reverse
start_reverse = function(current, point)
  local sync = current and current.sync
  if not sync or current.closed or not available(current) then return end
  if not synchronization_visible(current) then
    sync.reverse_queued = nil
    return
  end
  if point.generation ~= sync.generation or point.revision ~= current.revision
      or current.revision ~= current.exported_revision then return end
  if sync.forward or sync.pending_kind == "goto" then return end
  if reverse_pending then
    sync.reverse_queued = point
    return
  end
  if sync.reverse_retry_at and vim.uv.now() < sync.reverse_retry_at then
    sync.reverse_queued = point
    vim.defer_fn(function()
      local queued = sync.reverse_queued
      sync.reverse_queued = nil
      if queued then start_reverse(current, queued) end
    end, sync.reverse_retry_at - vim.uv.now())
    return
  end
  if not sync.bridge_ready then return end
  reverse_pending = point
  if not bridge_send(current, { command = "src", page = point.page, x = point.source_x, y = point.source_y }) then
    reverse_pending = nil
    fail(current, "The Tinymist synchronization bridge is unavailable.")
    return
  end
  vim.defer_fn(function()
    if reverse_pending ~= point then return end
    reverse_pending = nil
    sync.reverse_retry_at = vim.uv.now() + reverse_recovery_ms
    notify("PDF link mapping timed out. Click again to retry.", vim.log.levels.WARN)
    local queued = sync.reverse_queued
    sync.reverse_queued = nil
    if queued then
      vim.defer_fn(function() start_reverse(current, queued) end, reverse_recovery_ms)
    end
  end, reverse_timeout)
end

local function finish_reverse(current, path, line, character)
  local point = reverse_pending
  reverse_pending = nil
  if not point or point.current ~= current or not available(current) then return end
  if not synchronization_visible(current) then
    current.sync.reverse_queued = nil
    return
  end
  if point.generation ~= current.sync.generation or point.revision ~= current.revision
      or current.revision ~= current.exported_revision then return end
  local target = vim.fn.fnamemodify(path, ":p")
  if vim.fn.filereadable(target) ~= 1 then return end
  if not vim.fs.relpath(current.realroot, canonical(target)) then return end
  local editor = require("renorm.terminals").editor_window()
  if not editor or not vim.api.nvim_win_is_valid(editor) then
    editor = vim.api.nvim_get_current_win()
  end
  if not vim.api.nvim_win_is_valid(editor) then return end
  local buffer = vim.fn.bufnr(target)
  if buffer == -1 then buffer = vim.fn.bufadd(target) end
  vim.fn.bufload(buffer)
  vim.api.nvim_win_set_buf(editor, buffer)
  local line_count = vim.api.nvim_buf_line_count(buffer)
  line = math.max(1, math.min(line + 1, line_count))
  local text = vim.api.nvim_buf_get_lines(buffer, line - 1, line, false)[1] or ""
  local column = 0
  if character and character > 0 then
    column = vim.str_byteindex(text, character)
    if not column then column = #text end
  end
  vim.api.nvim_win_set_cursor(editor, { line, math.min(column, #text) })
  local ok = pcall(function()
    vim.api.nvim_win_call(editor, function() vim.cmd("normal! zv") end)
  end)
  if ok then
    local height = vim.api.nvim_win_get_height(editor)
    local target_row = math.max(1, math.min(height, math.floor(height * 0.40 + 0.5)))
    local dead_zone = math.max(1, math.floor(height * 0.05 + 0.5))
    local row = vim.api.nvim_win_call(editor, function() return vim.fn.winline() end)
    if math.abs(row - target_row) > dead_zone then
      local max_top = math.max(1, line_count - height + 1)
      local topline = math.max(1, math.min(max_top, line - target_row + 1))
      -- Place the mapped line without scrolling the cursor itself. `normal! N
      -- Ctrl-E/Ctrl-Y` can move the cursor when the line is near an edge, which
      -- would land reverse navigation on a different source line.
      pcall(vim.api.nvim_win_call, editor, function()
        vim.fn.winrestview({ topline = topline, lnum = line, col = math.min(column, #text) })
      end)
    end
  end
  source_generation = source_generation + 1
  local generation = source_generation
  if source_buffer and vim.api.nvim_buf_is_valid(source_buffer) then
    vim.api.nvim_buf_clear_namespace(source_buffer, source_namespace, 0, -1)
  end
  source_buffer = buffer
  vim.api.nvim_buf_set_extmark(buffer, source_namespace, line - 1, 0, {
    line_hl_group = source_highlight,
    priority = 250,
  })
  vim.defer_fn(function()
    if generation ~= source_generation then return end
    if source_buffer and vim.api.nvim_buf_is_valid(source_buffer) then
      vim.api.nvim_buf_clear_namespace(source_buffer, source_namespace, 0, -1)
      source_buffer = nil
    end
  end, 1000)
  current.sync.reverse_retry_at = nil
  clear_sync_message()
  local queued = current.sync.reverse_queued
  current.sync.reverse_queued = nil
  if queued then start_reverse(current, queued) end
end

local function handle_source(params, ctx)
  if not params then return end
  local filepath = params.filepath or (params.uri and vim.uri_to_fname(params.uri))
  if not filepath then return end
  local start = params.start or (params.selection and params.selection.start)
  if not start then return end
  local line = start.line
  local character = start.character
  if line == nil and type(start) == "table" then
    line, character = start[1], start[2]
  end
  local point = reverse_pending
  if not point then return end
  if ctx and ctx.client_id and point.current.sync
      and point.current.sync.client_id ~= ctx.client_id then return end
  finish_reverse(point.current, filepath, line or 0, character or 0)
end

local function handle_term_event(current, message)
  local sync = current.sync
  if not sync then return end
  if message.schema and message.schema ~= "termpdf.control.v1" then return end
  if message.event == "state" or message.event == "reload" then
    sync.generation = message.generation
    sync.page_count = message.page_count or sync.page_count or 0
    if message.pages then
      sync.pages = {}
      for _, page in ipairs(message.pages) do sync.pages[page.index + 1] = page end
    end
    if message.visible_page ~= nil then sync.visible_page = message.visible_page end
    if message.event == "reload" then
      if reverse_pending and reverse_pending.current == current then
        reverse_pending = nil
        sync.reverse_retry_at = vim.uv.now() + reverse_recovery_ms
        notify("The PDF changed before navigation completed. Try again.", vim.log.levels.INFO)
      end
      send(current, { command = "state" })
    end
    flush_forward(current)
  elseif message.event == "click" or message.event == "cursor" then
    if not available(current) or current.compile_failed
        or current.revision ~= current.exported_revision then return end
    if not synchronization_visible(current) then
      if reverse_pending and reverse_pending.current == current then reverse_pending = nil end
      sync.reverse_queued = nil
      return
    end
    clear_sync_message()
    local generation = message.generation or sync.generation
    if not generation or generation ~= sync.generation or generation ~= current.pdf_digest then return end
    local page_no, x, y = to_source(sync, message.page_index, message.x, message.y,
      message.page_width, message.page_height)
    if not page_no then return end
    local point = {
      current = current,
      page_index = message.page_index,
      x = message.x,
      y = message.y,
      page = page_no,
      source_x = x,
      source_y = y,
      generation = generation,
      revision = current.revision,
    }
    -- The orange indicator acknowledges the click, not the source mapping.
    send_highlight(current, point)
    start_reverse(current, point)
  elseif message.event == "goto" then
    sync.pending_kind = nil
    sync.forward = nil
    sync.forward_attempt = nil
    sync.goto_pending = nil
    sync.forward_retry_at = nil
    clear_sync_message()
  elseif message.event == "highlight" then
    sync.highlight_pending = false
  elseif message.event == "stale" then
    if sync.pending_kind == "goto" then
      clear_forward(current)
      sync.forward_retry_at = vim.uv.now() + forward_recovery_ms
      notify("The PDF changed before navigation completed. Try again.", vim.log.levels.INFO)
    end
    sync.highlight_pending = false
  elseif message.event == "error" then
    local text = tostring(message.message or "")
    if text:find("highlight", 1, true) then
      if sync.highlight_pending then sync.highlight_supported = false end
      sync.highlight_pending = false
    elseif sync.pending_kind == "goto" and sync.visual_supported and
        (text:find("indicator", 1, true) or text:find("feedback", 1, true)
         or text:find("unknown", 1, true)) then
      sync.visual_supported = false
      local request = sync.forward
      sync.pending_kind = nil
      if request and not send_goto(current, request, false) then clear_forward(current) end
    elseif sync.pending_kind == "goto" then
      clear_forward(current)
      sync.forward_retry_at = vim.uv.now() + forward_recovery_ms
      notify("TermPDF navigation was rejected: " .. text, vim.log.levels.WARN)
    end
  end
end

function M.setup()
  local default = vim.lsp.handlers["window/showDocument"]
  vim.lsp.handlers["window/showDocument"] = function(err, params, ctx)
    local client = ctx and ctx.client_id and vim.lsp.get_client_by_id(ctx.client_id)
    if not err and client and client.name == "tinymist" then
      local point = reverse_pending
      if point then
        if point.current.sync and point.current.sync.client_id ~= ctx.client_id then
          return { success = true }
        end
        local filepath = params and params.uri and vim.uri_to_fname(params.uri)
        local start = params and params.selection and params.selection.start
        if filepath and start then
          vim.schedule(function()
            finish_reverse(point.current, filepath, start.line or 0, start.character or 0)
          end)
        end
      end
      return { success = true }
    end
    if default then return default(err, params, ctx) end
    return { success = false }
  end
  vim.lsp.handlers["tinymist/preview/scrollSource"] = function(_, params, ctx)
    handle_source(params, ctx)
  end
  vim.api.nvim_create_autocmd("FileType", {
    pattern = "typst",
    callback = function(event)
      vim.keymap.set({ "n", "i" }, "<LeftMouse>",
        "<LeftMouse><Cmd>lua vim.schedule(function() require('renorm.sync').mouse() end)<CR>",
        { buffer = event.buf, noremap = true, silent = true,
          desc = "Follow the Typst live PDF from the source" })
    end,
  })
end

function M.prepare(current)
  if not current or current.backend ~= "watch" or current.sync then return end
  if not control_supported() then
    current.sync_reason = "This TermPDF build does not support the control socket."
    registered[current.key] = current
    return
  end
  current.control_socket = socket_path(current)
  if not current.control_socket then
    current.sync_reason = "The private preview socket directory is unavailable."
    registered[current.key] = current
    return
  end
  current.sync = {
    pages = {},
    visible_page = 0,
    connected = false,
    bridge_ready = false,
    bridge_lines = { "" },
    visual_supported = true,
    highlight_supported = true,
    highlight_pending = false,
  }
  registered[current.key] = current
end

function M.shutting_down()
  return next(shutdown_pending) ~= nil
end

local function finish_shutdown(sync)
  if not shutdown_pending[sync] then return end
  if sync.start_pending or not sync.bridge_done or not sync.kill_done then return end
  shutdown_pending[sync] = nil
  local preview = package.loaded["renorm.preview"]
  if preview and preview.release_service then preview.release_service() end
end

local function quit_bridge(sync)
  local job = sync.job
  if not job then
    sync.bridge_done = true
    return
  end
  local ok, sent = pcall(vim.fn.chansend, job, '{"command":"quit"}\n')
  if not ok or not sent or sent <= 0 then
    pcall(vim.fn.jobstop, job)
    sync.job = nil
    sync.bridge_done = true
  end
end

local function kill_preview(current, sync)
  sync.kill_generation = (sync.kill_generation or 0) + 1
  local generation = sync.kill_generation
  local function done()
    if sync.kill_generation ~= generation then return end
    sync.kill_done = true
    quit_bridge(sync)
    finish_shutdown(sync)
  end
  if not sync.client_id or not sync.task_id then return done() end
  local client = vim.lsp.get_client_by_id(sync.client_id)
  if not client then return done() end
  sync.kill_done = false
  local ok, requested = pcall(function()
    return client:request("workspace/executeCommand", {
      command = "tinymist.doKillPreview", arguments = { sync.task_id },
    }, done, current.source)
  end)
  if not ok or not requested then done() end
end

function M.start(current, client)
  local sync = current and current.sync
  if not sync or not current.control_socket or sync.task_id or not client then return end
  local task_id = string.format("renormterm-%d-%d", vim.fn.getpid(), current.order)
  local args = {
    "--data-plane-host=127.0.0.1:0",
    "--no-open",
    "--task-id=" .. task_id,
    "--partial-rendering=true",
    "--not-primary",
    current.path,
  }
  sync.task_id = task_id
  sync.client_id = client.id
  sync.start_pending = true
  local ok, requested = pcall(function()
    return client:request("workspace/executeCommand", {
      command = "tinymist.doStartPreview", arguments = { args },
    }, function(err, result)
      sync.start_pending = false
      if err then
        fail(current, "Tinymist could not start the synchronization preview.")
        finish_shutdown(sync)
        return
      end
      local port = result and (result.dataPlanePort or result.data_plane_port)
      if not port then
        fail(current, "Tinymist returned no synchronization data-plane port.")
        finish_shutdown(sync)
        return
      end
      if current.closed then
        -- The kill request may have raced ahead of task creation.
        kill_preview(current, sync)
        return
      end
      sync.port = port
      M.start_bridge(current, port)
      finish_shutdown(sync)
    end, current.source)
  end)
  if not ok or not requested then
    sync.start_pending = false
    fail(current, "Tinymist could not start the synchronization preview.")
    finish_shutdown(sync)
  end
end

function M.start_bridge(current, port)
  local sync = current.sync
  if not sync or sync.job or sync.stopping or current.closed then return end
  local root = vim.env.RENORM_ROOT
  local python = vim.env.RENORM_PYTHON or "python3"
  local script = root and (root .. "/bin/renorm_tinymist_sync.py")
  if not script or vim.fn.filereadable(script) ~= 1 then
    fail(current, "The Tinymist synchronization bridge is missing.")
    return
  end
  sync.buffer = ""
  sync.bridge_lines = { "" }
  local function handle_bridge_message(message)
    vim.schedule(function()
      if current.closed then return end
      if message.event == "ready" then
        sync.bridge_ready = true
        sync.ready_at = vim.uv.now() + 500
        vim.defer_fn(function()
          if not current.closed and sync.bridge_ready then flush_forward(current) end
        end, 500)
      elseif message.event == "jump" then
        M.on_jump(current, message.positions or {})
      elseif message.event == "error" then
        fail(current, "Tinymist bridge: " .. tostring(message.message))
      elseif message.event == "closed" then
        sync.bridge_ready = false
      end
    end)
  end
  local job = vim.fn.jobstart({ python, "-B", script, tostring(port) }, {
    stdout_buffered = false,
    on_stdout = function(_, data)
      if not data or (#data == 1 and data[1] == "") then return end
      local lines, pending = feed_lines(sync.bridge_lines or { "" }, data)
      sync.bridge_lines = pending
      for _, line in ipairs(lines) do
        if line ~= "" then
          local ok, message = pcall(vim.json.decode, line)
          if ok and type(message) == "table" then handle_bridge_message(message) end
        end
      end
    end,
    on_stderr = function() end,
    on_exit = function()
      sync.job = nil
      sync.bridge_ready = false
      sync.bridge_done = true
      if not current.closed and not sync.stopping and not sync.failed then
        fail(current, "The Tinymist synchronization bridge stopped.")
      end
      finish_shutdown(sync)
    end,
  })
  if job <= 0 then
    sync.bridge_done = true
    fail(current, "The Tinymist synchronization bridge could not start.")
    finish_shutdown(sync)
    return
  end
  sync.job = job
  sync.bridge_done = false
end

function M.viewer_ready(current)
  local sync = current and current.sync
  if not sync or not current.control_socket or sync.pipe or current.closed then return end
  local stat = vim.uv.fs_stat(current.control_socket)
  if not stat or stat.type ~= "socket" then
    sync.connect_attempts = (sync.connect_attempts or 0) + 1
    if sync.connect_attempts <= 50 then
      vim.defer_fn(function() M.viewer_ready(current) end, 100)
    else
      fail(current, "The TermPDF control socket did not start.")
    end
    return
  end
  local pipe = vim.uv.new_pipe(false)
  sync.pipe = pipe
  local attempts = 0
  local function attempt()
    if current.closed or sync.pipe ~= pipe then return end
    pipe:connect(current.control_socket, function(err)
      if err then
        attempts = attempts + 1
        if attempts <= 50 then
          vim.defer_fn(attempt, 100)
        else
          fail(current, "Could not connect to the TermPDF control socket.")
        end
        return
      end
      sync.connected = true
      local function attach(attempt_number)
        if current.closed or sync.pipe ~= pipe then return end
        local started, read_start_error = pipe:read_start(function(read_err, data)
          if read_err then
            fail(current, "TermPDF control socket error: " .. tostring(read_err))
            return
          end
          if not data then
            sync.connected = false
            return
          end
          sync.buffer = (sync.buffer or "") .. data
          while true do
            local index = sync.buffer:find("\n", 1, true)
            if not index then break end
            local line = sync.buffer:sub(1, index - 1)
            sync.buffer = sync.buffer:sub(index + 1)
            local ok, message = pcall(vim.json.decode, line)
            if ok and type(message) == "table" then
              vim.schedule(function()
                if not current.closed then handle_term_event(current, message) end
              end)
            end
          end
        end)
        if not started then
          if attempt_number < 20 then
            vim.defer_fn(function() attach(attempt_number + 1) end, 100)
          else
            fail(current, "Could not attach to the TermPDF control socket.")
          end
          return
        end
        send(current, { command = "state" })
        for delay = 500, 5000, 500 do
          vim.defer_fn(function()
            if not current.closed and sync.connected and not sync.generation then
              send(current, { command = "state" })
            end
          end, delay)
        end
        flush_forward(current)
      end
      vim.defer_fn(function() attach(1) end, 50)
    end)
  end
  attempt()
end

function M.exported(current)
  if not current or current.closed then return end
  flush_forward(current)
end

function M.export_failed(current, reason)
  local sync = current and current.sync
  if not sync then return end
  if sync.forward or sync.forward_attempt then
    local abandoned = sync.forward_attempt ~= nil
    clear_forward(current)
    if abandoned then
      sync.forward_retry_at = vim.uv.now() + forward_recovery_ms
    end
    notify("PDF synchronization is waiting for a valid document" ..
      (reason and (": " .. reason) or "."), vim.log.levels.INFO)
  end
end

function M.on_jump(current, positions)
  local sync = current and current.sync
  local request = sync and sync.forward
  if not request or not sync.forward_attempt or request ~= sync.forward_attempt then return end
  if not synchronization_visible(current) then
    clear_forward(current)
    return
  end
  if not positions or #positions == 0 then
    sync.forward_attempt = nil
    clear_forward(current)
    sync.forward_retry_at = vim.uv.now() + forward_recovery_ms
    notify("No PDF position was found for the source cursor.", vim.log.levels.INFO)
    return
  end
  sync.forward_attempt = nil
  if current.closed or request.revision ~= current.revision
      or current.revision ~= current.exported_revision
      or not ready_for_forward(current) then
    clear_forward(current)
    sync.forward_retry_at = vim.uv.now() + forward_recovery_ms
    return
  end
  local position = choose_position(positions, sync.visible_page or 0)
  if not position then clear_forward(current); return end
  local x, y = to_pdf(sync, position.page, position.x, position.y)
  if not x then clear_forward(current); return end
  request.page, request.x, request.y = position.page, x, y
  request.attempts = request.attempts or 0
  sync.goto_pending = request
  if not send_goto(current, request, true) then
    clear_forward(current)
    fail(current, "The TermPDF control socket is unavailable.")
  else
    clear_sync_message()
  end
end

local function find_preview(path)
  local target = canonical(path)
  local first
  for _, current in pairs(registered) do
    if not current.closed and current.backend == "watch" then
      if current.realpath == target then return current end
      if not first and vim.fs.relpath(current.realroot, target) then first = current end
    end
  end
  return first
end

function M.jump(path)
  clear_sync_message()
  if not path or path == "" then path = require("renorm.preview").focused_path() end
  if not path then return notify("Select a Typst source to synchronize.", vim.log.levels.WARN) end
  local current = find_preview(path)
  if not current then
    return notify("Open a Typst live preview before using source/PDF synchronization.",
      vim.log.levels.INFO)
  end
  local sync = current.sync
  if not sync then
    return notify(current.sync_reason or "TermPDF synchronization is unavailable.",
      vim.log.levels.INFO)
  end
  if sync.failed then
    return notify(sync.reason or "TermPDF synchronization is unavailable.",
      vim.log.levels.INFO)
  end
  if not synchronization_visible(current) then
    sync.reverse_queued = nil
    return
  end
  local now = vim.uv.now()
  if (sync.forward_retry_at and now < sync.forward_retry_at)
      or (sync.reverse_retry_at and now < sync.reverse_retry_at) then
    return notify("PDF synchronization is waiting for the previous request.",
      vim.log.levels.INFO)
  end
  if sync.pending_kind == "goto" or sync.forward_attempt or reverse_pending then
    return notify("PDF synchronization is waiting for the previous request.",
      vim.log.levels.INFO)
  end
  if current.compile_failed then
    return notify("PDF synchronization is waiting for a valid document.", vim.log.levels.INFO)
  end
  local buffer = vim.fn.bufnr(path)
  local line, byte_column = 1, 0
  local window = vim.api.nvim_get_current_win()
  if vim.api.nvim_win_get_buf(window) == buffer then
    line, byte_column = unpack(vim.api.nvim_win_get_cursor(window))
  elseif buffer ~= -1 then
    local mark = vim.api.nvim_buf_get_mark(buffer, ".")
    line, byte_column = mark[1] > 0 and mark[1] or 1, mark[2] or 0
  end
  local text = ""
  if buffer ~= -1 then
    text = vim.api.nvim_buf_get_lines(buffer, line - 1, line, false)[1] or ""
  end
  local character = select(1, vim.str_utfindex(text, math.min(byte_column, #text)))
  local first = text:find("%S")
  if first and character == 0 then
    character = math.max(1, select(1, vim.str_utfindex(text, first - 1)))
  end
  local request = {
    path = vim.fn.fnamemodify(path, ":p"),
    line = line - 1,
    character = character,
    revision = current.revision,
    attempts = 0,
    token = vim.uv.hrtime(),
  }
  sync.forward = request
  sync.forward_attempt = nil
  if not ready_for_forward(current) then
    refresh_current(current)
    return
  end
  flush_forward(current)
end

function M.mouse()
  if mouse_timer then
    mouse_timer:stop()
    mouse_timer:close()
  end
  mouse_timer = vim.uv.new_timer()
  mouse_timer:start(150, 0, vim.schedule_wrap(function()
    if mouse_timer then mouse_timer:stop(); mouse_timer:close(); mouse_timer = nil end
    local mode = vim.fn.mode()
    if mode ~= "n" and mode ~= "i" then return end
    local buffer = vim.api.nvim_get_current_buf()
    local path = vim.api.nvim_buf_get_name(buffer)
    if path ~= "" and find_preview(path) then M.jump(path) end
  end))
end

function M.stop(current)
  if not current then return end
  registered[current.key] = nil
  if reverse_pending and reverse_pending.current == current then reverse_pending = nil end
  local sync = current.sync
  if not sync or sync.stopping then return end
  sync.stopping = true
  shutdown_pending[sync] = true
  sync.bridge_done = not sync.job
  sync.kill_done = false
  if sync.pipe then
    pcall(function() sync.pipe:close() end)
    sync.pipe = nil
  end
  -- Ask Tinymist to stop the preview first. The bridge learns about the
  -- server-side close without being killed underneath Tinymist's sink.
  kill_preview(current, sync)
  vim.defer_fn(function()
    if not shutdown_pending[sync] then return end
    if sync.job then
      pcall(function() vim.fn.jobstop(sync.job) end)
      sync.job = nil
    end
    sync.start_pending = false
    sync.bridge_done = true
    sync.kill_done = true
    finish_shutdown(sync)
  end, shutdown_fallback_ms)
  if current.control_socket then
    local stat = vim.uv.fs_lstat(current.control_socket)
    if stat and stat.type == "socket" then pcall(vim.uv.fs_unlink, current.control_socket) end
    current.control_socket = nil
  end
  sync.forward = nil
  sync.forward_attempt = nil
  sync.goto_pending = nil
  sync.pending_kind = nil
  sync.reverse_queued = nil
  sync.highlight_pending = false
  clear_sync_message()
end

return M
