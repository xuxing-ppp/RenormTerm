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

local before = vim.uv.now()
local current = { sync = {
  forward = { token = "request" },
  forward_attempt = { token = "request" },
  goto_pending = { token = "request" },
  pending_kind = "goto",
} }
local echo = vim.api.nvim_echo
vim.api.nvim_echo = function() end
sync.export_failed(current, "broken")
vim.api.nvim_echo = echo
assert(current.sync.forward == nil, "export failure clears the queued request")
assert(current.sync.forward_attempt == nil, "export failure clears the in-flight attempt")
assert(current.sync.goto_pending == nil, "export failure clears the pending goto")
assert(current.sync.pending_kind == nil, "export failure clears the pending command")
assert(current.sync.forward_retry_at and current.sync.forward_retry_at >= before,
  "export failure preserves the retry window for an abandoned mapping")

local requests = 0
local original = vim.lsp.get_client_by_id
vim.lsp.get_client_by_id = function()
  return { request = function() requests = requests + 1; return true end }
end
local state = {
  revision = 1,
  exported_revision = 1,
  pdf_digest = "digest",
  compile_failed = false,
  sync = {
    forward = { page = 1, x = 1, y = 1, path = "doc.typ", line = 0,
      character = 0, revision = 1 },
    connected = true,
    generation = "digest",
    client_id = 1,
    task_id = "task",
    bridge_ready = true,
  },
}
state.sync.forward_attempt = state.sync.forward
sync.exported(state)
assert(requests == 0, "an in-flight mapping is not duplicated")
state.sync.forward_attempt = nil
sync.exported(state)
assert(requests == 1, "the control case issues one mapping request")
vim.lsp.get_client_by_id = original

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
