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
print("Typst synchronization coordinate checks passed.")
