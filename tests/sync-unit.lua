local sync = require("renorm.sync")
local state = { pages = { [1] = { x = 10, y = 20, width = 300, height = 400 } } }

local x, y = sync.to_pdf(state, 1, 40, 50)
assert(x == 50 and y == 370, string.format("to_pdf: %s,%s", tostring(x), tostring(y)))

local page, tx, ty = sync.to_source(state, 0, 50, 370, 300, 400)
assert(page == 1 and tx == 40 and ty == 50,
  string.format("to_source: %s,%s,%s", tostring(page), tostring(tx), tostring(ty)))

local no_origin = { pages = { [1] = { x = 0, y = 0, width = 300, height = 400 } } }
x, y = sync.to_pdf(no_origin, 1, 150, 120)
assert(x == 150 and y == 280, "zero-origin conversion")

local lines, pending = sync.feed_lines({ "" }, { '{"event":' })
assert(#lines == 0 and pending[1] == '{"event":', "partial bridge line stays buffered")
lines, pending = sync.feed_lines(pending, { '"ready"}', "" })
assert(#lines == 1 and lines[1] == '{"event":"ready"}', "partial bridge line completes")
lines, pending = sync.feed_lines(pending, { '{"a":1}', '{"b":2}', "" })
assert(#lines == 2 and lines[1] == '{"a":1}' and lines[2] == '{"b":2}',
  "complete bridge lines are split")

-- A stale mapping event only owns the mapping phase. Requests that are still
-- waiting for an export or already navigating to a position must survive it.
local waiting = { sync = { forward = { phase = "waiting" } } }
sync.on_jump(waiting, {})
assert(waiting.sync.forward and waiting.sync.forward.phase == "waiting",
  "a stale mapping event cleared a waiting request")
local navigating = { sync = { forward = { phase = "goto" } } }
sync.on_jump(navigating, {})
assert(navigating.sync.forward and navigating.sync.forward.phase == "goto",
  "a stale mapping event cleared a goto request")
local closing_mapping = { close_requested = true, sync = { forward = { phase = "mapping" } } }
sync.on_jump(closing_mapping, {})
assert(closing_mapping.sync.forward and closing_mapping.sync.forward.phase == "mapping",
  "a stale mapping event cleared a closing request")

local original = vim.lsp.get_client_by_id
local socket_dir = assert(vim.uv.fs_mkdtemp((vim.env.TMPDIR or "/tmp"):gsub("/$", "")
  .. "/renorm-sync-XXXXXX"))
local features = require("renorm.features")
local previous = {
  schedule = vim.schedule, defer = vim.defer_fn, echo = vim.api.nvim_echo,
  new_pipe = vim.uv.new_pipe, stat = vim.uv.fs_stat, send = vim.fn.chansend,
  executable = features.executable, system = vim.system,
  sockets = vim.env.RENORM_SOCKETS, jobstop = vim.fn.jobstop,
  get_client = original,
}
local function restore_mocks()
  vim.schedule, vim.defer_fn, vim.api.nvim_echo = previous.schedule, previous.defer, previous.echo
  vim.uv.new_pipe, vim.uv.fs_stat, vim.fn.chansend = previous.new_pipe, previous.stat, previous.send
  features.executable, vim.system, vim.env.RENORM_SOCKETS =
    previous.executable, previous.system, previous.sockets
  vim.fn.jobstop = previous.jobstop
  vim.lsp.get_client_by_id = previous.get_client
end
local function exercise_requests()
  local schedules, deadlines, requests, writes, mappings = {}, {}, {}, {}, {}
  vim.schedule = function(callback) schedules[#schedules + 1] = callback end
  vim.defer_fn = function(callback, ms)
    deadlines[#deadlines + 1] = { callback = callback, ms = ms }
  end
  vim.api.nvim_echo = function() end
  vim.fn.chansend = function(_, data)
    mappings[#mappings + 1] = vim.json.decode(data)
    return #data
  end
  vim.lsp.get_client_by_id = function()
    return { name = "tinymist", request = function(_, _, params, callback)
      requests[#requests + 1] = { params = params, callback = callback }
      return true
    end }
  end
  vim.env.RENORM_SOCKETS = socket_dir
  features.executable = function(name)
    if name == "termpdf" then return "/fixture/termpdf" end
  end
  vim.system = function()
    return { wait = function() return { code = 0, stdout = "--control-socket" } end }
  end
  vim.uv.fs_stat = function(path)
    if path:match("termpdf%-.+%.sock$") then return { type = "socket" } end
    return previous.stat(path)
  end
  vim.uv.new_pipe = function()
    return {
      connect = function(_, _, done) done() end,
      write = function(_, line)
        writes[#writes + 1] = vim.json.decode(line)
        return true
      end,
      read_start = function(pipe, read) pipe.read = read; return true end,
      close = function() end,
    }
  end
  local setup = function(path, id)
    local current = {
      key = path, path = path, realpath = path, realroot = vim.fs.dirname(path),
      order = id, backend = "watch", source = vim.fn.bufadd(path),
      revision = 1, exported_revision = 1, pdf_digest = "pdf",
    }
    sync.prepare(current)
    current.sync.client_id = id
    current.sync.task_id = "task" .. id
    current.sync.bridge_ready = true
    current.sync.job = id
    sync.viewer_ready(current)
    assert(deadlines[#deadlines].ms == 50)
    deadlines[#deadlines].callback()
    return current
  end
  local function event(current, message)
    current.sync.pipe.read(nil, vim.json.encode(message) .. "\n")
    table.remove(schedules, #schedules)()
  end
  local function state(current, digest, height)
    event(current, { event = "state", generation = digest,
      pages = { { index = 0, x = 0, y = 0, height = height, width = 320 } } })
  end
  local function click(current)
    event(current, { event = "click", generation = current.pdf_digest, page_index = 0, x = 30, y = 360 })
  end
  local function source(current, line)
    vim.lsp.handlers["tinymist/preview/scrollSource"](nil,
      { filepath = current.path, start = { line = line, character = 0 } },
      { client_id = current.sync.client_id })
  end
  local position = { { page = 1, x = 30, y = 40 } }
  -- Reverse navigation requires readable files, and the test suite runs from
  -- an isolated project rather than the checkout.
  local fixture = vim.fn.tempname()
  vim.fn.mkdir(vim.fs.dirname(fixture), "p")
  local path = fixture .. "-sync.typ"
  local another = fixture .. "-lifecycle.typ"
  local recoverable = fixture .. "-recoverable.typ"
  for _, file in ipairs({ path, another, recoverable }) do
    vim.fn.writefile({ "= Fixture", "", "Third line", "Fourth line" }, file)
  end
  local a, b = setup(path, 1), setup(another, 2)
  sync.setup()
  state(a, "pdf", 400)
  state(b, "pdf", 400)
  click(a)
  assert(#mappings == 1 and writes[#writes].command == "highlight" and writes[#writes].indicator_color)
  local reverse_timeout, highlight_timeout = deadlines[#deadlines - 1], deadlines[#deadlines]
  local sent = #writes
  click(a)
  click(b)
  sync.jump(path)
  assert(#mappings == 1 and #writes == sent and #requests == 0, "busy input has no side effects")
  -- Capture a scheduled LSP reply for the first point, then complete that point.
  vim.lsp.handlers["window/showDocument"](nil,
    { uri = vim.uri_from_fname(path), selection = { start = { line = 6, character = 0 } } },
    { client_id = 1 })
  source(a, 1)
  event(a, { event = "highlight" })
  assert(#mappings == 1, "busy clicks are never replayed")
  click(b)
  assert(#mappings == 2, "another preview can map after completion")
  table.remove(schedules, #schedules)()
  reverse_timeout.callback()
  highlight_timeout.callback()
  assert(not a.sync.failed and not b.sync.failed)
  source(b, 2)
  assert(vim.api.nvim_win_get_cursor(0)[1] == 3, "old callback did not consume the new point")
  event(b, { event = "stale" })

  sync.jump(path)
  local old_mapping = deadlines[#deadlines]
  sync.jump(path)
  click(a)
  assert(#requests == 1 and #mappings == 2)
  sync.on_jump(a, position)
  assert(writes[#writes].command == "goto" and writes[#writes].indicator_color)
  local old_goto = deadlines[#deadlines]
  event(a, { event = "error", message = "unknown indicator" })
  assert(writes[#writes].command == "goto" and not writes[#writes].indicator_color)
  old_goto.callback()
  old_mapping.callback()
  requests[1].callback("late error")
  assert(not a.sync.failed and a.sync.forward.phase == "goto")
  event(a, { event = "error", message = "navigation unavailable" })
  assert(not a.sync.forward and sync.message():find("rejected"))

  a.pdf_digest = "new"
  event(a, { event = "reload", generation = "new" })
  sync.jump(path)
  local waiting = a.sync.forward
  sync.jump(path)
  assert(a.sync.forward ~= waiting and a.sync.forward.phase == "waiting" and #requests == 1)
  click(a)
  assert(#mappings == 2)
  state(a, "new", 500)
  assert(#requests == 2)
  sync.on_jump(a, position)
  assert(writes[#writes].y == 460 and writes[#writes].expected_generation == "new")
  event(a, { event = "goto" })
  sync.jump(path)
  assert(#requests == 3)
  sync.on_jump(a, position)
  local missing_goto = deadlines[#deadlines]
  assert(missing_goto.ms == 1200)
  missing_goto.callback()
  assert(a.sync.failed and not a.sync.viewer_command and not a.sync.forward)
  event(a, { event = "goto" })
  assert(a.sync.failed)

  click(b)
  local missing_source = deadlines[#deadlines - 1]
  assert(missing_source.ms == 2000)
  event(b, { event = "highlight" })
  missing_source.callback()
  assert(not b.sync.failed and b.sync.reverse_retry_at and sync.message():find("timed out"))
  click(b)
  assert(#mappings == 3, "cooldown declines clicks without replay")
  b.sync.pipe.read(nil, nil)
  table.remove(schedules, #schedules)()
  -- A socket EOF is ambiguous until the pane observation confirms the viewer
  -- is still displayed.
  assert(not b.sync.failed and b.sync.disconnect_reason, "socket EOF failed before the pane check")
  sync.disconnected(b)
  assert(not b.sync.failed, "a single live sample failed during viewer teardown")
  sync.disconnected(b)
  assert(b.sync.failed and not b.sync.connected and sync.message():find("TermPDF disconnected"))

  -- A viewer that is already closing must not report socket loss or act on
  -- pending work.
  local closing_eof = setup(path, 21)
  state(closing_eof, "pdf", 400)
  closing_eof.close_requested = true
  closing_eof.sync.pipe.read(nil, nil)
  table.remove(schedules, #schedules)()
  sync.disconnected(closing_eof)
  assert(not closing_eof.sync.failed and not closing_eof.sync.disconnect_reason,
    "a closed preview reported a synchronization failure")

  local stopping_eof = setup(path, 22)
  state(stopping_eof, "pdf", 400)
  stopping_eof.sync.stopping = true
  stopping_eof.sync.pipe.read(nil, nil)
  table.remove(schedules, #schedules)()
  sync.disconnected(stopping_eof)
  assert(not stopping_eof.sync.failed, "a stopping preview reported a synchronization failure")

  -- A superseded predecessor stays live until its replacement is verified. If
  -- the replacement fails, both directions must resume on the recovered preview.
  local superseded = setup(recoverable, 25)
  state(superseded, "pdf", 400)
  superseded.superseded = true
  local mapping_count = #mappings
  click(superseded)
  assert(#mappings == mapping_count + 1, "a recoverable predecessor stopped reverse synchronization")
  event(superseded, { event = "highlight" })
  source(superseded, 2)
  local request_count = #requests
  sync.jump(recoverable)
  assert(#requests == request_count + 1 and superseded.sync.forward,
    "a recoverable predecessor stopped forward synchronization")
  superseded.sync.forward = nil

  -- A socket loss on a superseded predecessor waits for the replacement
  -- outcome: silent if it commits, reported if the predecessor is restored.
  superseded.superseded = true
  superseded.sync.pipe.read(nil, nil)
  table.remove(schedules, #schedules)()
  assert(superseded.sync.disconnect_reason, "superseded EOF was not recorded")
  sync.disconnected(superseded)
  sync.disconnected(superseded)
  assert(not superseded.sync.failed, "a superseded predecessor warned before its replacement resolved")
  superseded.superseded = nil
  sync.disconnected(superseded)
  sync.disconnected(superseded)
  assert(superseded.sync.failed and sync.message():find("TermPDF disconnected"),
    "a restored predecessor lost its genuine disconnect report")

  -- Close during forward mapping: the late LSP reply is obsolete.
  local closing_forward = setup(path, 23)
  state(closing_forward, "pdf", 400)
  sync.jump(path)
  assert(closing_forward.sync.forward and closing_forward.sync.forward.phase == "mapping")
  local late_mapping = requests[#requests]
  closing_forward.close_requested = true
  sync.stop(closing_forward)
  local forward_fallback = deadlines[#deadlines]
  late_mapping.callback("late error")
  assert(not closing_forward.sync.failed and closing_forward.sync.forward == nil,
    "a late mapping reply changed a closing preview")

  -- Close during reverse mapping: source and timeout callbacks are obsolete.
  local closing_reverse = setup(path, 24)
  state(closing_reverse, "pdf", 400)
  click(closing_reverse)
  local reverse_deadline = deadlines[#deadlines - 1]
  closing_reverse.close_requested = true
  sync.stop(closing_reverse)
  local reverse_fallback = deadlines[#deadlines]
  reverse_deadline.callback()
  source(closing_reverse, 3)
  assert(not closing_reverse.sync.failed, "a reverse callback changed a closing preview")
  forward_fallback.callback()
  reverse_fallback.callback()

  local interrupted = { sync = { forward = { phase = "mapping" } } }
  sync.export_failed(interrupted, "broken")
  assert(not interrupted.sync.forward and interrupted.sync.forward_retry_at)

  -- Close the failed preview, then establish independent state for a reopened one.
  a.closed = true
  sync.stop(a)
  local stop_fallback = deadlines[#deadlines]
  vim.fn.jobstop = function() end
  stop_fallback.callback()
  vim.fn.jobstop = previous.jobstop
  local reopened = setup(path, 3)
  state(reopened, "pdf", 400)
  sync.jump(path)
  assert(reopened.sync.forward.phase == "mapping")
  missing_goto.callback()
  assert(not reopened.sync.failed)
  deadlines[#deadlines].callback()
  local warning = sync.message()
  assert(warning and warning:find("PDF source mapping timed out", 1, true))
  local requested, sent = #requests, #writes
  sync.jump(path)
  assert(#requests == requested and #writes == sent and not reopened.sync.forward,
    "forward cooldown declines the jump without sending or saving it")
  assert(sync.message() == warning, "forward cooldown leaves the timeout warning alone")

end

local exercise_ok, exercise_error = xpcall(exercise_requests, debug.traceback)
restore_mocks()
vim.fn.delete(socket_dir, "rf")
assert(exercise_ok, exercise_error)

-- Visibility gates both directions without changing any service state.
local preview = require("renorm.preview")
local saved_visible = preview.sync_visible
local gated = { pane = "terminal_42" }
preview.sync_visible = function() return true end
assert(sync.visible(gated), "visible split synchronization was disabled")
preview.sync_visible = function() return false end
assert(not sync.visible(gated), "hidden or fullscreen synchronization was enabled")
preview.sync_visible = saved_visible

-- Preview teardown asks Tinymist to stop the task before closing the bridge.
local saved_defer, saved_chansend, saved_jobstop =
  vim.defer_fn, vim.fn.chansend, vim.fn.jobstop
local saved_release = preview.release_service
local released = 0
preview.release_service = function() released = released + 1 end
local order, fallback, kill_callback = {}, nil, nil
vim.lsp.get_client_by_id = function()
  return {
    request = function(_, _, params, callback)
      order[#order + 1] = params.command
      kill_callback = callback
      return true
    end,
  }
end
vim.fn.chansend = function(_, data)
  order[#order + 1] = "chan:" .. data
  return #data
end
vim.fn.jobstop = function() order[#order + 1] = "jobstop" end
vim.defer_fn = function(callback) fallback = callback end
local closing = {
  key = "shutdown",
  source = 1,
  closed = true,
  sync = { job = 42, client_id = 1, task_id = "task", bridge_ready = true },
}
sync.stop(closing)
assert(order[1] == "tinymist.doKillPreview", "preview kill was not sent first")
assert(#order == 1, "bridge was closed before Tinymist acknowledged the kill")
sync.stop(closing)
assert(#order == 1, "duplicate stop repeated the shutdown sequence")
assert(sync.shutting_down(), "preview shutdown did not remain pending")
kill_callback(nil)
assert(order[2] and order[2]:find('"command":"quit"', 1, true),
  "bridge quit was not requested after the preview kill")
assert(not vim.tbl_contains(order, "jobstop"), "bridge was force-stopped before its fallback")
assert(sync.shutting_down(), "bridge exit did not complete the pending shutdown")
fallback()
assert(not sync.shutting_down(), "shutdown fallback left the preview pending")
assert(vim.tbl_contains(order, "jobstop"), "shutdown fallback did not bound the bridge")
assert(released == 1, "completed preview shutdown did not release the preview service")
vim.defer_fn, vim.fn.chansend, vim.fn.jobstop =
  saved_defer, saved_chansend, saved_jobstop
preview.release_service = saved_release
vim.lsp.get_client_by_id = original

print("Typst synchronization unit checks passed.")
