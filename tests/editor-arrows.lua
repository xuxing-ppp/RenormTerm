-- Focused checks for Up/Down document-edge movement in ordinary buffers.
local api = vim.api

local function fail(message)
  io.stderr:write("Editor arrow check failed: " .. message .. "\n")
  vim.cmd.cquit()
end

local function check(condition, message)
  if not condition then fail(message) end
end

local function feed(keys)
  api.nvim_feedkeys(api.nvim_replace_termcodes(keys, true, false, true), "x", false)
end

local function reset(lines, cursor)
  vim.cmd("enew!")
  vim.o.columns = 40
  vim.o.lines = 30
  vim.o.wrap = true
  vim.o.number = false
  vim.o.signcolumn = "no"
  vim.o.list = false
  vim.o.scrolloff = 0
  vim.o.sidescrolloff = 0
  api.nvim_buf_set_lines(0, 0, -1, false, lines)
  api.nvim_win_set_cursor(0, cursor)
  vim.cmd("normal! zt")
  vim.cmd("redraw")
end

local function cursor()
  return api.nvim_win_get_cursor(0)
end

local function row(line, col)
  return vim.fn.screenpos(0, line, col + 1).row
end

local function first_row(line)
  return vim.fn.screenpos(0, line, 1).row
end

local function last_row(line)
  return vim.fn.screenpos(0, line, math.max(1, #vim.fn.getline(line))).row
end

local function col_on_row(line, target)
  local text = vim.fn.getline(line)
  for index = 0, vim.fn.strchars(text) - 1 do
    local col = vim.fn.byteidx(text, index)
    if row(line, col) == target then return col end
  end
  fail("no column on display row " .. target .. " for line " .. line
    .. " first=" .. first_row(line) .. " last=" .. last_row(line)
    .. " cursor=" .. vim.inspect(cursor()))
end

local function last_char_col(line)
  local text = vim.fn.getline(line)
  if text == "" then return 0 end
  return vim.fn.byteidx(text, vim.fn.strchars(text) - 1)
end

local long = string.rep("x", 400)

-- Ordinary motions stay native.
reset({ "one", "two", "three", "four", "five" }, { 3, 1 })
feed("<Up>")
check(cursor()[1] == 2 and cursor()[2] == 1, "ordinary Up changed behaviour")
feed("<Down>")
check(cursor()[1] == 3 and cursor()[2] == 1, "ordinary Down changed behaviour")
feed("j")
check(cursor()[1] == 4, "j must keep its native motion")
feed("k")
check(cursor()[1] == 3, "k must keep its native motion")
check(vim.fn.maparg("j", "n") == "" and vim.fn.maparg("k", "n") == "", "j/k must not be mapped")
for _, mode in ipairs({ "x", "o", "t" }) do
  for _, key in ipairs({ "<Up>", "<Down>" }) do
    check(vim.fn.maparg(key, mode) == "", key .. " must not be mapped in " .. mode .. " mode")
  end
end

-- Native whichwrap lets arrow keys cross line edges without mapping them or
-- changing h/l.
local flags = vim.split(vim.o.whichwrap, ",", { plain = true })
for _, flag in ipairs({ "<", ">", "[", "]" }) do
  check(vim.tbl_contains(flags, flag), "whichwrap is missing " .. flag)
end
check(not vim.tbl_contains(flags, "h") and not vim.tbl_contains(flags, "l"),
  "whichwrap must not change h/l")
for _, key in ipairs({ "<Left>", "<Right>" }) do
  for _, mode in ipairs({ "n", "x", "i" }) do
    check(vim.fn.maparg(key, mode) == "", key .. " conflicts with a mapping in " .. mode .. " mode")
  end
end

reset({ "abc", "def" }, { 1, 2 })
feed("<Right>")
check(cursor()[1] == 2 and cursor()[2] == 0, "Normal Right did not cross to the next line")
feed("<Left>")
check(cursor()[1] == 1 and cursor()[2] == 2, "Normal Left did not cross to the previous line")
reset({ "abc", "def" }, { 1, 0 })
feed("h")
check(cursor()[1] == 1 and cursor()[2] == 0, "h changed its line behavior")
reset({ "abc", "def" }, { 1, 2 })
feed("l")
check(cursor()[1] == 1 and cursor()[2] == 2, "l changed its line behavior")

reset({ "abc", "def" }, { 1, 2 })
feed("v$<Right><Esc>")
check(cursor()[1] == 2 and vim.fn.getpos("'<")[2] == 1 and vim.fn.getpos("'>")[2] == 2,
  "Visual Right did not cross to the next line")
reset({ "abc", "def" }, { 2, 0 })
feed("v<Left><Esc>")
check(cursor()[1] == 1 and vim.fn.getpos("'<")[2] == 1 and vim.fn.getpos("'>")[2] == 2,
  "Visual Left did not cross to the previous line")

reset({ "abc", "def" }, { 1, 2 })
feed("a<Right>X<Esc>")
check(vim.fn.getline(1) == "abc" and vim.fn.getline(2) == "Xdef",
  "Insert Right did not insert on the next line")
reset({ "abc", "def" }, { 2, 0 })
feed("i<Left>X<Esc>")
check(vim.fn.getline(1) == "abcX" and vim.fn.getline(2) == "def",
  "Insert Left did not insert on the previous line")

-- Unwrapped document boundaries.
reset({ "one", "two", "three" }, { 1, 2 })
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Up did not reach the document start")
reset({ "one", "two", "three" }, { 3, 0 })
feed("<Down>")
check(cursor()[1] == 3 and cursor()[2] == 4, "Down did not reach the document end")

-- Empty buffers and empty edge lines.
reset({ "" }, { 1, 0 })
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Up changed an empty buffer")
feed("<Down>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Down changed an empty buffer")
reset({ "", "second", "third" }, { 1, 0 })
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Up changed an empty first line")
reset({ "first", "second", "" }, { 3, 0 })
feed("<Down>")
check(cursor()[1] == 3 and cursor()[2] == 0, "Down changed an empty last line")

-- Wrapped first line: walk display rows before the document start.
reset({ long, "second", "third" }, { 1, 0 })
vim.cmd("normal! zt")
local second = first_row(1) + 1
local second_col = col_on_row(1, second)
api.nvim_win_set_cursor(0, { 1, second_col })
feed("<Up>")
check(cursor()[1] == 1 and row(1, cursor()[2]) == first_row(1),
  "Up did not traverse the wrapped first line")
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Up did not stop at the document start")

-- Wrapped last line: walk display rows before the document end.
reset({ "first", "second", long }, { 3, 0 })
vim.cmd("normal! zt")
local before_last = last_row(3) - 1
api.nvim_win_set_cursor(0, { 3, col_on_row(3, before_last) })
feed("<Down>")
check(cursor()[1] == 3 and row(3, cursor()[2]) == last_row(3),
  "Down did not traverse the wrapped last line")
feed("<Down>")
check(cursor()[1] == 3 and cursor()[2] == last_char_col(3),
  "Down did not stop at the document end")

-- Single wrapped line.
reset({ long }, { 1, 0 })
api.nvim_win_set_cursor(0, { 1, col_on_row(1, first_row(1) + 1) })
feed("<Up>")
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Up missed the single wrapped line start")
feed("<Down>")
check(row(1, cursor()[2]) > first_row(1), "Down did not traverse the single wrapped line")
while row(1, cursor()[2]) < last_row(1) do feed("<Down>") end
feed("<Down>")
check(cursor()[1] == 1 and cursor()[2] == last_char_col(1),
  "Down missed the single wrapped line end")

-- Multibyte text, tabs and width changes.
local wide = string.rep("界", 200)
for _, text in ipairs({ long, wide }) do
  reset({ "one", text, "three" }, { 2, 0 })
  local middle = first_row(2) + 2
  local col = col_on_row(2, middle)
  api.nvim_win_set_cursor(0, { 2, col })
  feed("<Down>")
  check(cursor()[1] == 2 and row(2, cursor()[2]) == middle + 1, "Down skipped a screen row")
  feed("<Up>")
  check(cursor()[1] == 2 and row(2, cursor()[2]) == middle, "Up skipped a screen row")
  -- Keep the same cell width so inserting the marker does not reflow the wrap.
  feed(text == wide and "i<Up>甲<Esc>" or "i<Up>X<Esc>")
  check(cursor()[1] == 2 and row(2, cursor()[2]) == middle - 1, "Insert Up skipped a screen row")
  feed(text == wide and "i<Down>乙<Esc>" or "i<Down>Y<Esc>")
  check(cursor()[1] == 2 and row(2, cursor()[2]) == middle, "Insert Down skipped a screen row " .. vim.inspect({cursor(),middle,row(2,cursor()[2]),text:sub(1,3)}))
  feed("j")
  check(cursor()[1] == 3 and api.nvim_buf_line_count(0) == 3, "j must move by logical line")
end
reset({ "\tbegin", wide }, { 1, 1 })
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Up mishandled tabs or indentation")
api.nvim_win_set_cursor(0, { 2, col_on_row(2, last_row(2) - 1) })
feed("<Down>")
feed("<Down>")
check(cursor()[1] == 2 and cursor()[2] == last_char_col(2),
  "Down mishandled multibyte text")
vim.o.columns = 500
vim.cmd("redraw")
api.nvim_win_set_cursor(0, { 2, 3 })
feed("<Down>")
check(cursor()[1] == 2 and cursor()[2] == last_char_col(2),
  "Down failed after a window-width change")
api.nvim_win_set_cursor(0, { 1, 3 })
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Up failed after a window-width change")
vim.o.columns = 40

-- nowrap: every logical line is one display line, even when screenpos()
-- reports row 0 for a horizontally off-screen boundary column.
local verylong = string.rep("y", 2000)
reset({ verylong, "second", verylong }, { 1, 1900 })
vim.o.wrap = false
vim.cmd("normal! zz")
vim.cmd("redraw")
check(vim.fn.screenpos(0, 1, 1).row == 0, "nowrap fixture hid the wrong edge")
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 0, "nowrap Up missed the document start")
api.nvim_win_set_cursor(0, { 3, 1900 })
vim.cmd("normal! zz")
vim.cmd("redraw")
check(vim.fn.screenpos(0, 3, #verylong).row == 0, "nowrap fixture hid the wrong edge")
feed("<Down>")
check(cursor()[1] == 3 and cursor()[2] == last_char_col(3), "nowrap Down missed the document end")
reset({ verylong, "second" }, { 1, 1900 })
vim.o.wrap = false
vim.cmd("normal! zz")
vim.cmd("redraw")
feed("i<Up>X<Esc>")
check(cursor()[1] == 1 and cursor()[2] == 0 and vim.fn.getline(1):sub(1, 1) == "X",
  "nowrap Insert Up missed the document start")
reset({ "first", verylong }, { 2, 1900 })
vim.o.wrap = false
vim.cmd("normal! zz")
vim.cmd("redraw")
feed("i<Down>X<Esc>")
check(cursor()[1] == 2 and cursor()[2] == last_char_col(2)
  and #vim.fn.getline(2) == #verylong + 1 and vim.fn.getline(2):sub(-1) == "X",
  "nowrap Insert Down missed the document end")

-- Counts keep their native meaning; j/k remain native above.
reset({ "line 1", "line 2", "line 3", "line 4", "line 5",
  "line 6", "line 7", "line 8", "line 9", "line 10" }, { 8, 3 })
feed("3<Up>")
check(cursor()[1] == 5, "a count changed the native Up motion")
feed("2<Down>")
check(cursor()[1] == 7, "a count changed the native Down motion")
api.nvim_win_set_cursor(0, { 1, 3 })
feed("3<Up>")
check(cursor()[1] == 1 and cursor()[2] == 3, "a count triggered the document edge")

-- Insert mode stays in Insert and edits at the requested edge.
reset({ long, "second" }, { 1, 0 })
api.nvim_win_set_cursor(0, { 1, col_on_row(1, first_row(1) + 1) })
feed("i<Up><Up>X<Esc>")
check(cursor()[1] == 1 and cursor()[2] == 0, "Insert Up did not reach the document start")
check(vim.fn.getline(1):sub(1, 1) == "X", "Insert Up did not insert at the document start")
reset({ "first", long }, { 2, 0 })
vim.cmd("normal! zt")
api.nvim_win_set_cursor(0, { 2, col_on_row(2, last_row(2) - 1) })
feed("i<Down><Down>X<Esc>")
check(cursor()[1] == 2 and cursor()[2] == last_char_col(2) and #vim.fn.getline(2) == #long + 1,
  "Insert Down did not append at the document end")
check(vim.fn.getline(2):sub(-1) == "X", "Insert Down did not insert at the document end")
reset({ "one" }, { 1, 1 })
feed("i<Down>X<Esc>")
check(vim.fn.getline(1) == "oneX", "Insert Down did not keep Insert semantics")
reset({ "one" }, { 1, 1 })
feed("i<Up>X<Esc>")
check(vim.fn.getline(1) == "Xone", "Insert Up did not keep Insert semantics")
reset({ "" }, { 1, 0 })
feed("i<Down>X<Esc>")
check(vim.fn.getline(1) == "X", "Insert Down did not edit an empty buffer")

-- Guarded mappings stay native in special buffers and terminal buffers.
reset({ "one line", "two line" }, { 1, 3 })
vim.bo.buftype = "nofile"
feed("<Up>")
check(cursor()[1] == 1 and cursor()[2] == 3, "Up interfered with a special buffer")
local terminal = api.nvim_create_buf(false, true)
api.nvim_win_set_buf(0, terminal)
api.nvim_open_term(terminal, {})
check(vim.bo[terminal].buftype == "terminal", "terminal fixture was not created")
local edge = vim.fn.maparg("<Up>", "n", false, true).callback
check(type(edge) == "function" and edge() == "<Up>", "Up mapping escaped the terminal guard")

-- blink.cmp: lazy loading installs its buffer mapping, and its fallback uses
-- the guarded expression mapping when no completion item is selected.
reset({ long, "second" }, { 1, 0 })
feed("i<Esc>")
vim.wait(2000, function() return package.loaded["blink.cmp.completion"] ~= nil end)
vim.wait(100)
check(package.loaded["blink.cmp"], "blink.cmp did not lazy-load on InsertEnter")
feed("i<Esc>")
local blink_map = vim.fn.maparg("<Up>", "i", false, true)
check(blink_map.desc and vim.startswith(blink_map.desc, "blink.cmp: "),
  "blink.cmp did not install its Insert mapping")
api.nvim_win_set_cursor(0, { 1, 3 })
feed("i<Up><Esc>")
check(cursor()[1] == 1 and cursor()[2] == 0,
  "blink.cmp fallback did not reach the document start")
api.nvim_win_set_cursor(0, { 2, 2 })
feed("i<Up><Esc>")
check(cursor()[1] == 1, "blink.cmp fallback changed ordinary Insert Up")
local fallback = require("blink.cmp.keymap.fallback")
api.nvim_win_set_cursor(0, { 1, 3 })
check(fallback.wrap("i", "<Up>")() == api.nvim_replace_termcodes("<C-Home>", true, true, true),
  "blink.cmp fallback did not use the document-start mapping")
api.nvim_win_set_cursor(0, { 1, 3 })
check(fallback.wrap("i", "<Down>")() == api.nvim_replace_termcodes("<C-o>gj", true, true, true),
  "blink.cmp fallback did not move by display row")

print("Editor arrow checks passed.")
vim.cmd("qa!")
