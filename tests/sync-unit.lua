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

local waiting = { sync = { forward = {} } }
sync.on_jump(waiting, {})
assert(waiting.sync.forward, "a stale mapping event cleared a waiting request")

local original = vim.lsp.get_client_by_id
local socket_dir = assert(vim.uv.fs_mkdtemp((vim.env.TMPDIR or "/tmp"):gsub("/$", "")
  .. "/renorm-sync-XXXXXX"))
local features = require("renorm.features")
local previous = {
  schedule = vim.schedule, defer = vim.defer_fn, echo = vim.api.nvim_echo,
  new_pipe = vim.uv.new_pipe, stat = vim.uv.fs_stat, send = vim.fn.chansend,
  executable = features.executable, system = vim.system,
  sockets = vim.env.RENORM_SOCKETS, jobstop = vim.fn.jobstop,
  get_client = original, pane = vim.env.ZELLIJ_PANE_ID,
  entry = vim.env.RENORM_ENTRY, workspace = vim.env.RENORM_WORKSPACE,
}
local function restore_mocks()
  vim.schedule, vim.defer_fn, vim.api.nvim_echo = previous.schedule, previous.defer, previous.echo
  vim.uv.new_pipe, vim.uv.fs_stat, vim.fn.chansend = previous.new_pipe, previous.stat, previous.send
  features.executable, vim.system, vim.env.RENORM_SOCKETS =
    previous.executable, previous.system, previous.sockets
  vim.fn.jobstop = previous.jobstop
  vim.lsp.get_client_by_id = previous.get_client
  vim.env.ZELLIJ_PANE_ID, vim.env.RENORM_ENTRY, vim.env.RENORM_WORKSPACE =
    previous.pane, previous.entry, previous.workspace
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
  local focused, transfers = "terminal_2", 0
  vim.env.ZELLIJ_PANE_ID, vim.env.RENORM_ENTRY, vim.env.RENORM_WORKSPACE = "42", "fixture", "test"
  vim.system = function(argv)
    if argv[#argv] == "list-clients" then
      return { wait = function() return { code = 0, stdout = "7 " .. focused .. "\n" } end }
    elseif vim.tbl_contains(argv, "renorm-focus-pane") then
      assert(argv[#argv] == "42" and vim.tbl_contains(argv, "client=7"))
      transfers = transfers + 1
    end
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
      pane = "terminal_" .. id, order = id, backend = "watch", source = vim.fn.bufadd(path),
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
  local fixture = assert(vim.uv.fs_realpath(socket_dir)) .. "/fixture"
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
  local highlight_timeout = deadlines[#deadlines]
  local timers_before_click = #deadlines
  local sent = #writes
  click(a)
  assert(#mappings == 2 and #writes == sent, "a blank click blocked mapping during highlight")
  assert(#deadlines == timers_before_click, "a reverse mapping armed a timeout")
  vim.lsp.handlers["window/showDocument"](nil,
    { uri = vim.uri_from_fname(path), selection = { start = { line = 3, character = 0 } } },
    { client_id = 1 })
  click(b)
  source(b, 1)
  assert(transfers == 1, "a successful jump to an empty line did not focus the editor")
  table.remove(schedules, #schedules)()
  assert(vim.api.nvim_win_get_cursor(0)[1] == 2, "a superseded callback moved the cursor")
  source(a, 3)
  assert(vim.api.nvim_win_get_cursor(0)[1] == 2, "wrong client moved the cursor")
  source(b, 2)
  assert(vim.api.nvim_win_get_cursor(0)[1] == 3, "a previous result consumed the latest context")
  assert(transfers == 1, "a duplicate or superseded response reclaimed focus")
  event(b, { event = "stale" })

  sync.jump(path)
  sync.on_jump(a, {})
  assert(not sync.message())
  sync.jump(path)
  assert(#requests == 2 and #mappings == 3)
  requests[1].callback("late error")
  sent = #writes
  sync.on_jump(a, position)
  assert(#writes == sent, "overlapped TermPDF commands")
  event(a, { event = "highlight" })
  highlight_timeout.callback()
  assert(writes[#writes].command == "goto" and writes[#writes].indicator_color)
  local old_goto = deadlines[#deadlines]
  event(a, { event = "error", message = "unknown indicator" })
  assert(writes[#writes].command == "goto" and not writes[#writes].indicator_color)
  old_goto.callback()
  assert(not a.sync.failed)
  sync.jump(path)
  sync.on_jump(a, position)
  sync.on_jump(a, { { page = 1, x = 42, y = 50 } })
  event(a, { event = "goto" })
  assert(writes[#writes].x == 42, "viewer acknowledgement lost the latest destination")
  event(a, { event = "error", message = "navigation unavailable" })
  assert(sync.message():find("rejected"))

  sync.jump(path)
  click(a)
  assert(#mappings == 4 and #requests == 4 and not a.sync.forward)
  event(a, { event = "highlight" })
  sync.jump(path)
  source(a, 3)
  assert(vim.api.nvim_win_get_cursor(0)[1] == 3, "reverse reply overrode forward input")
  a.revision = 2
  sent = #writes
  sync.on_jump(a, position)
  assert(#writes == sent, "outdated forward mapping moved the viewer")
  a.exported_revision = 2
  click(a)
  event(a, { event = "highlight" })
  a.revision, a.exported_revision = 3, 3
  source(a, 3)
  assert(vim.api.nvim_win_get_cursor(0)[1] == 3, "outdated reverse mapping moved the cursor")

  assert(transfers == 1, "forward or stale navigation changed focus")
  a.pdf_digest = "new"
  event(a, { event = "reload", generation = "new" })
  sync.jump(path)
  local waiting = a.sync.forward
  sync.jump(path)
  assert(a.sync.forward ~= waiting and not a.sync.forward.generation and #requests == 5)
  click(a)
  assert(#mappings == 5)
  state(a, "new", 500)
  assert(#requests == 6)
  sync.on_jump(a, position)
  assert(writes[#writes].y == 460 and writes[#writes].expected_generation == "new")
  event(a, { event = "goto" })
  sync.jump(path)
  assert(#requests == 7)
  sync.on_jump(a, position)
  local missing_goto = deadlines[#deadlines]
  assert(missing_goto.ms == 1200)
  missing_goto.callback()
  assert(a.sync.failed and not a.sync.viewer_command and not a.sync.forward)
  event(a, { event = "goto" })
  assert(a.sync.failed)

  click(b)
  event(b, { event = "highlight" })
  click(b)
  assert(#mappings == 7 and not sync.message())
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
  assert(closing_forward.sync.forward and closing_forward.sync.forward.generation == "pdf")
  local late_mapping = requests[#requests]
  local before_close = #writes
  closing_forward.close_requested = true
  sync.stop(closing_forward)
  local forward_fallback = deadlines[#deadlines]
  sync.on_jump(closing_forward, position)
  assert(#writes == before_close, "closing preview sent a late goto")
  late_mapping.callback("late error")
  assert(not closing_forward.sync.failed and closing_forward.sync.forward == nil,
    "a late mapping reply changed a closing preview")

  -- Close during reverse mapping: source callbacks are obsolete.
  local closing_reverse = setup(path, 24)
  state(closing_reverse, "pdf", 400)
  click(closing_reverse)
  closing_reverse.close_requested = true
  sync.stop(closing_reverse)
  local reverse_fallback = deadlines[#deadlines]
  local before_source = vim.api.nvim_win_get_cursor(0)[1]
  source(closing_reverse, 3)
  assert(vim.api.nvim_win_get_cursor(0)[1] == before_source and not closing_reverse.sync.failed, "a reverse callback changed a closing preview")
  forward_fallback.callback()
  reverse_fallback.callback()

  local interrupted = { sync = { forward = { generation = "pdf" } } }
  sync.export_failed(interrupted, "broken")
  assert(not interrupted.sync.forward)

  local unicode = fixture .. "-unicode.typ"
  vim.fn.writefile({ "a中😀é文字测试xyz", "tail" }, unicode)
  local u = setup(unicode, 30)
  state(u, "pdf", 400)
  focused = u.pane
  local function selection(start, finish)
    vim.lsp.handlers["window/showDocument"](nil, { uri = vim.uri_from_fname(unicode),
      selection = { start = start, ["end"] = finish } }, { client_id = 30 })
    table.remove(schedules, #schedules)()
  end
  local function marks()
    return vim.api.nvim_buf_get_extmarks(u.source, vim.api.nvim_get_namespaces().renormterm_sync_source,
      0, -1, { details = true })
  end
  local count = transfers
  click(u)
  selection({ 2, 0 })
  selection({ 0, 15 })
  assert(transfers == count, "invalid coordinates changed focus")
  local pos = { line = 0, character = 5 }
  selection(pos, pos)
  assert(transfers == count + 1 and vim.api.nvim_win_get_cursor(0)[2] == #"a中😀é")
  local mark = marks()[1]
  assert(mark[3] == #"a" and mark[4].end_col == #"a中😀é文字测试" and mark[4].end_row == 0)
  assert(mark[4].hl_group == "RenormSyncSourceLine" and not mark[4].line_hl_group)
  local old = deadlines[#deadlines]
  assert(old.ms == 1000)
  click(u)
  selection({ 0, 2 }, { 0, 3 })
  old.callback()
  mark = marks()[1]
  assert(#marks() == 1 and mark[3] == #"a中" and mark[4].end_col == #"a中😀")
  click(u)
  selection(pos, { 1, 2 })
  mark = marks()[1]
  assert(mark[3] == #"a中😀é" and mark[4].end_row == 1 and mark[4].end_col == 2)
  focused = "terminal_99"
  click(u)
  selection({ 1, 3 }, { 1, 1 })
  assert(transfers == count + 3, "navigation stole focus from another pane")
  mark = marks()[1]
  assert(mark[3] == 0 and mark[4].end_col == 4)
  deadlines[#deadlines].callback()
  assert(#marks() == 0)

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
  assert(reopened.sync.forward.generation == "pdf")
  missing_goto.callback()
  assert(not reopened.sync.failed)
  click(reopened)
  sync.jump(path)
  sync.on_jump(reopened, position)
  local before_ack = #writes
  reopened.pdf_digest = "changed"
  event(reopened, { event = "highlight" })
  assert(#writes == before_ack and not reopened.sync.forward, "a stale destination survived a PDF change")
  state(reopened, "changed", 400)
  sync.jump(path)
  local requested, timers = #requests, #deadlines
  sync.jump(path)
  assert(#requests == requested + 1 and #deadlines == timers and not sync.message())
  requests[#requests].callback("transport failed")
  assert(reopened.sync.failed and sync.message():find("Tinymist"))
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
