-- Preview placement and floating-pane handling against a stubbed Zellij.
local root = assert(vim.env.RENORM_ROOT)
package.path = root .. "/config/nvim/lua/?.lua;" .. root .. "/config/nvim/lua/?/init.lua;" .. package.path
local workspace = require("renorm.workspace")

vim.env.RENORM_ENTRY = root .. "/bin/renorm"
vim.env.RENORM_WORKSPACE = "renormterm-test"
vim.env.ZELLIJ_PANE_ID = "1"

local panes = {
  { id = 1, is_plugin = false, exited = false, is_floating = false,
    is_focused = false, tab_id = 0, pane_x = 0, pane_y = 0,
    pane_columns = 120, pane_rows = 28, terminal_command = root .. "/bin/renorm _edit" },
  { id = 2, is_plugin = false, exited = false, is_floating = true,
    is_focused = true, is_suppressed = false, tab_id = 0, title = "RenormTerm Manager" },
}
local commands = {}
local visible = true
local late_pane
local late_from
local list_calls = 0

local function pane_list()
  list_calls = list_calls + 1
  local list = vim.deepcopy(panes)
  if late_pane and list_calls >= late_from then list[#list + 1] = vim.deepcopy(late_pane) end
  return list
end

workspace.panes = pane_list

workspace.action = function(args)
  commands[#commands + 1] = vim.deepcopy(args)
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "are-floating-panes-visible" then
    return visible and { code = 0, stdout = "true\n" } or { code = 2, stdout = "" }
  end
  if args[1] == "hide-floating-panes" then visible = false; return { code = 0, stdout = "" } end
  if args[1] == "show-floating-panes" then visible = true; return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then return { code = 0, stdout = "terminal_5" } end
  return { code = 0, stdout = "" }
end

local function count(name)
  local total = 0
  for _, command in ipairs(commands) do
    if command[1] == name then total = total + 1 end
  end
  return total
end

local function new_pane()
  for _, command in ipairs(commands) do
    if command[1] == "new-pane" then return command end
  end
end

local function direction(command)
  for index, value in ipairs(command) do
    if value == "--direction" then return command[index + 1] end
  end
end

-- A focused floating pane must not make preview splitting fail, and the
-- split must use the automatic side-by-side placement on a wide editor tab.
local id, err = workspace.open("Preview", { "_view", "pdf", "/tmp/preview.pdf" },
  { cwd = "/tmp" })
assert(id == "terminal_5", tostring(id) .. " " .. tostring(err))
local first = assert(new_pane(), "new-pane was not issued")
assert(direction(first) == "right", "wide tab did not place the preview right: " .. direction(first))
local order = {}
for _, command in ipairs(commands) do order[#order + 1] = command[1] end
assert(vim.tbl_contains(order, "hide-floating-panes"),
  "floating panes were not hidden before splitting: " .. vim.inspect(order))
assert(vim.tbl_contains(order, "show-floating-panes"),
  "floating panes were not restored after splitting: " .. vim.inspect(order))
local hide_index, new_index, show_index
for index, name in ipairs(order) do
  if name == "hide-floating-panes" then hide_index = index end
  if name == "new-pane" then new_index = index end
  if name == "show-floating-panes" then show_index = index end
end
assert(hide_index < new_index and new_index < show_index,
  "floating visibility was not scoped around new-pane: " .. vim.inspect(order))
assert(not vim.tbl_contains(first, "--no-focus"),
  "normal focus behavior changed: " .. vim.inspect(first))
-- One fresh pane list drives the editor tab, duplicate check and direction.
assert(list_calls == 1,
  "automatic placement read the pane list more than once: " .. vim.inspect(commands))
-- Layout bars belong to the tab extent exactly as before.
assert(vim.tbl_contains(first, "--direction"), vim.inspect(first))

-- No visible floating pane: no hide/show actions. A narrow tab places the
-- preview below, independently of Neovim's own width.
visible = false
panes[2].is_suppressed = true
panes[1].pane_columns = 100
commands = {}
local columns = vim.o.columns
vim.o.columns = 200
local narrow, narrow_err = workspace.open("Preview", { "_view", "pdf", "/tmp/narrow.pdf" },
  { cwd = "/tmp" })
vim.o.columns = columns
assert(narrow == "terminal_5", tostring(narrow) .. " " .. tostring(narrow_err))
assert(direction(assert(new_pane())) == "down",
  "narrow tab did not place the preview down: " .. vim.inspect(new_pane()))
for _, command in ipairs(commands) do
  assert(command[1] ~= "hide-floating-panes" and command[1] ~= "show-floating-panes",
    "unexpected floating visibility action: " .. vim.inspect(command))
end

-- Saved and predecessor directions take precedence over current geometry.
commands = {}
assert(workspace.open("Preview", { "_view", "pdf", "/tmp/saved.pdf" },
  { cwd = "/tmp", direction = "right" }) == "terminal_5")
assert(direction(assert(new_pane())) == "right",
  "a saved direction did not survive a narrow tab: " .. vim.inspect(new_pane()))

panes[1].pane_columns = 120
commands = {}
assert(workspace.open("Preview", { "_view", "pdf", "/tmp/predecessor.pdf" },
  { cwd = "/tmp", direction = "down" }) == "terminal_5")
assert(direction(assert(new_pane())) == "down",
  "a predecessor direction did not survive a wide tab: " .. vim.inspect(new_pane()))

-- A tiled layout bar participates in the width, a floating pane and another
-- tab do not.
panes[1].pane_columns = 90
vim.list_extend(panes, {
  { id = 3, is_plugin = true, exited = false, is_floating = false,
    tab_id = 0, pane_x = 90, pane_y = 0, pane_columns = 20, pane_rows = 1 },
  { id = 4, is_plugin = false, exited = false, is_floating = true,
    is_suppressed = false, tab_id = 0, pane_x = 0, pane_y = 0,
    pane_columns = 300, pane_rows = 28 },
  { id = 5, is_plugin = false, exited = false, is_floating = false,
    is_suppressed = false, tab_id = 1, pane_x = 0, pane_y = 0,
    pane_columns = 300, pane_rows = 28 },
})
commands = {}
assert(workspace.open("Preview", { "_view", "pdf", "/tmp/layout.pdf" },
  { cwd = "/tmp" }) == "terminal_5")
assert(direction(assert(new_pane())) == "right",
  "the tab extent did not include its layout bar: " .. vim.inspect(new_pane()))
table.remove(panes, 3)

-- Neovim's own width cannot decide placement in either direction.
panes[1].pane_columns = 100
commands = {}
vim.o.columns = 300
assert(workspace.open("Preview", { "_view", "pdf", "/tmp/wide-option.pdf" },
  { cwd = "/tmp" }) == "terminal_5")
vim.o.columns = columns
assert(direction(assert(new_pane())) == "down",
  "Neovim's width overrode narrow tab geometry: " .. vim.inspect(new_pane()))

-- An existing pane for the same resource directory prevents allocation.
local duplicate_pane = { id = 6, is_plugin = false, exited = false, is_floating = false,
  is_suppressed = false, tab_id = 0, pane_x = 120, pane_y = 0,
  pane_columns = 40, pane_rows = 28,
  terminal_command = root .. "/bin/renorm _view pdf /tmp/duplicate.pdf" }
panes[#panes + 1] = duplicate_pane
commands = {}
assert(workspace.open("Preview", { "_view", "pdf", "/tmp/duplicate.pdf" },
  { cwd = "/tmp" }) == "terminal_6")
assert(not new_pane(), "a duplicate preview pane was allocated")

-- A stale allocation that owns the resource directory is reconciled before
-- the right-to-down fallback creates a second pane.
duplicate_pane.terminal_command = root .. "/bin/renorm _edit"
late_pane = { id = 7, is_plugin = false, exited = false, is_floating = false,
  is_suppressed = false, tab_id = 0, pane_x = 120, pane_y = 0,
  pane_columns = 40, pane_rows = 28,
  terminal_command = root .. "/bin/renorm _view pdf /tmp/late.pdf" }
late_from = 22
commands = {}
list_calls = 0
workspace.action = function(args)
  commands[#commands + 1] = vim.deepcopy(args)
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then return { code = 1, stdout = "" } end
  return { code = 0, stdout = "" }
end
assert(workspace.open("Preview", { "_view", "pdf", "/tmp/late.pdf" },
  { cwd = "/tmp" }) == "terminal_7")
assert(count("new-pane") == 1,
  "an ambiguous allocation started a second pane: " .. vim.inspect(commands))

-- Predecessor-relative ordinary allocation focuses the intended pane before
-- splitting and never uses --in-place.
late_pane = nil
late_from = nil
panes = {
  { id = 1, is_plugin = false, exited = false, is_floating = false,
    is_focused = true, tab_id = 0, pane_x = 0, pane_y = 0,
    pane_columns = 120, pane_rows = 28, terminal_command = root .. "/bin/renorm _edit" },
  { id = 8, is_plugin = false, exited = false, is_floating = false,
    is_focused = false, tab_id = 0, pane_x = 120, pane_y = 0,
    pane_columns = 40, pane_rows = 28, title = "Preview · old",
    terminal_command = root .. "/bin/renorm _view pdf /tmp/old" },
}
commands = {}
list_calls = 0
workspace.action = function(args)
  commands[#commands + 1] = vim.deepcopy(args)
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then return { code = 0, stdout = "terminal_5" } end
  return { code = 0, stdout = "" }
end
local near_id, near_err, near_placed = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/new" }, { cwd = "/tmp", direction = "right", near = "terminal_8" })
assert(near_id == "terminal_5", tostring(near_id) .. " " .. tostring(near_err))
assert(near_placed == "right")
local near_split
for _, entry in ipairs(commands) do
  if entry[1] == "focus-pane-id" then
    assert(false, "predecessor focus was still issued: " .. vim.inspect(entry))
  elseif entry[1] == "new-pane" then
    near_split = entry
    assert(not vim.tbl_contains(entry, "--in-place"), "near split used --in-place")
  end
end
assert(near_split, "near allocation did not issue new-pane: " .. vim.inspect(commands))

-- A predecessor that is not present in the tab is rejected before allocation.
commands = {}
local missing_id, missing_err = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/new" }, { cwd = "/tmp", direction = "right", near = "terminal_99" })
assert(missing_id == nil and missing_err == "Could not locate the preview being replaced.")
assert(not vim.tbl_contains(vim.tbl_map(function(entry) return entry[1] end, commands),
  "new-pane"), "missing predecessor still allocated a pane: " .. vim.inspect(commands))

-- A failed predecessor-relative split does not fall back to another split.
commands = {}
workspace.action = function(args)
  commands[#commands + 1] = vim.deepcopy(args)
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then
    return { code = 2, stdout = "", stderr = "No room for a new pane\n" }
  end
  return { code = 0, stdout = "" }
end
local failed_id, failed_err = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/failed" }, { cwd = "/tmp", direction = "right", near = "terminal_8" })
assert(failed_id == nil and failed_err, "failed near split still allocated a pane")
local near_splits = vim.tbl_filter(function(entry) return entry[1] == "new-pane" end, commands)
assert(#near_splits == 1, "failed near split retried another direction: " .. vim.inspect(commands))
assert(direction(near_splits[1]) == "right", "failed near split did not keep requested direction")

print("preview placement regression passed")
