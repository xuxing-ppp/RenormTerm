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

print("Typst synchronization unit checks passed.")
