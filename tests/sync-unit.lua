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
print("Typst synchronization coordinate checks passed.")
