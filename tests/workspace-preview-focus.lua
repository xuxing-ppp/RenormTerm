-- Preview placement, local split fallback and floating-pane handling against a
-- stubbed Zellij.
local root = assert(vim.env.RENORM_ROOT)
package.path = root .. "/config/nvim/lua/?.lua;" .. root .. "/config/nvim/lua/?/init.lua;" .. package.path
local workspace = require("renorm.workspace")

vim.env.RENORM_ENTRY = root .. "/bin/renorm"
vim.env.RENORM_WORKSPACE = "renormterm-test"
vim.env.ZELLIJ_PANE_ID = "1"

local panes = {
  { id = 1, is_plugin = false, exited = false, is_floating = false,
    tab_id = 0, pane_x = 0, pane_y = 0, pane_columns = 120, pane_rows = 28,
    terminal_command = root .. "/bin/renorm _edit" },
  { id = 2, is_plugin = false, exited = false, is_floating = true,
    is_focused = true, is_suppressed = false, tab_id = 0, title = "RenormTerm Manager" },
}
local commands = {}
local action_envs = {}
local tab_info_output = ""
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

workspace.action = function(args, env)
  commands[#commands + 1] = vim.deepcopy(args)
  action_envs[#action_envs + 1] = env and vim.deepcopy(env) or nil
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "list-tabs" then
    return { code = 0, stdout = tab_info_output, stderr = "" }
  end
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
  for _, entry in ipairs(commands) do
    if entry[1] == name then total = total + 1 end
  end
  return total
end

local function new_panes()
  return vim.tbl_filter(function(entry) return entry[1] == "new-pane" end, commands)
end

local function direction(command)
  for index, value in ipairs(command) do
    if value == "--direction" then return command[index + 1] end
  end
end

-- Native direction comes only from Zellij's TabInfo; other swap layout names
-- and unreadable replies are unavailable.
tab_info_output = vim.json.encode({ { active = true, active_swap_layout_name = "columns" } })
assert(workspace.layout_direction() == "columns")
tab_info_output = vim.json.encode({
  { active = false, active_swap_layout_name = "rows" },
  { active = true, active_swap_layout_name = "rows" },
})
assert(workspace.layout_direction() == "rows")
tab_info_output = vim.json.encode({ { active = true, active_swap_layout_name = "BASE" } })
assert(workspace.layout_direction() == nil)
tab_info_output = vim.json.encode({ { active = true, active_swap_layout_name = vim.NIL } })
assert(workspace.layout_direction() == nil)
tab_info_output = "{broken"
assert(workspace.layout_direction() == nil)

-- A focused floating pane must not make preview splitting fail. Floating
-- panes are hidden for each split and restored afterwards.
local id, err, placed = workspace.open("Preview", { "_view", "pdf", "/tmp/preview.pdf" },
  { cwd = "/tmp", direction = "right" })
assert(id == "terminal_5", tostring(id) .. " " .. tostring(err))
assert(placed == "right")
local first = assert(new_panes()[1], "new-pane was not issued")
assert(direction(first) == "right", "requested direction was not used: " .. direction(first))
local order = {}
for _, command in ipairs(commands) do order[#order + 1] = command[1] end
assert(vim.tbl_contains(order, "hide-floating-panes")
  and vim.tbl_contains(order, "show-floating-panes"),
  "floating panes were not hidden and restored: " .. vim.inspect(commands))
local hide_index, new_index, show_index
for index, name in ipairs(order) do
  if name == "hide-floating-panes" then hide_index = index end
  if name == "new-pane" then new_index = index end
  if name == "show-floating-panes" then show_index = index end
end
assert(hide_index < new_index and new_index < show_index,
  "floating visibility was not scoped around new-pane: " .. vim.inspect(order))
assert(not vim.tbl_contains(first, "--in-place"), "near split used --in-place")
assert(not vim.tbl_contains(first, "--no-focus"), "normal focus behavior changed")
assert(list_calls == 1, "allocation read the pane list more than once: " .. tostring(list_calls))

-- No visible floating pane: no hide/show actions; an explicit direction is
-- used without deriving placement from editor width.
visible = false
panes[2].is_suppressed = true
commands, action_envs = {}, {}
local columns = vim.o.columns
vim.o.columns = 200
local narrow, narrow_err, narrow_placed = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/narrow.pdf" }, { cwd = "/tmp", direction = "down" })
vim.o.columns = columns
assert(narrow == "terminal_5", tostring(narrow) .. " " .. tostring(narrow_err))
assert(narrow_placed == "down")
assert(direction(assert(new_panes()[1])) == "down")
for _, command in ipairs(commands) do
  assert(command[1] ~= "hide-floating-panes" and command[1] ~= "show-floating-panes",
    "unexpected floating visibility action: " .. vim.inspect(command))
end

-- An existing pane for the same resource directory prevents allocation.
local duplicate_pane = { id = 6, is_plugin = false, exited = false, is_floating = false,
  is_suppressed = false, tab_id = 0, pane_x = 120, pane_y = 0,
  pane_columns = 40, pane_rows = 28,
  terminal_command = root .. "/bin/renorm _view pdf /tmp/duplicate.pdf" }
panes[#panes + 1] = duplicate_pane
commands = {}
local duplicate_id = workspace.open("Preview", { "_view", "pdf", "/tmp/duplicate.pdf" },
  { cwd = "/tmp", direction = "right" })
assert(duplicate_id == "terminal_6")
assert(#new_panes() == 0, "a duplicate preview pane was allocated")
table.remove(panes)

-- A delayed acknowledgement from the first allocation is reused before any
-- fallback attempt can allocate a second pane.
local late = { id = 7, is_plugin = false, exited = false, is_floating = false,
  is_suppressed = false, tab_id = 0, pane_x = 120, pane_y = 0,
  pane_columns = 40, pane_rows = 28,
  terminal_command = root .. "/bin/renorm _view pdf /tmp/late.pdf" }
late_pane, late_from = late, 3
commands, action_envs = {}, {}
list_calls = 0
workspace.action = function(args, env)
  commands[#commands + 1] = vim.deepcopy(args)
  action_envs[#action_envs + 1] = env and vim.deepcopy(env) or nil
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then return { code = 1, stdout = "" } end
  return { code = 0, stdout = "" }
end
local delayed_id, delayed_err, delayed_placed = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/late.pdf" }, { cwd = "/tmp", direction = "right" })
assert(delayed_id == "terminal_7", tostring(delayed_id) .. " " .. tostring(delayed_err))
assert(delayed_placed == "right", "delayed allocation lost its actual direction: " .. tostring(delayed_placed))
assert(count("new-pane") == 1,
  "an ambiguous allocation started a second pane: " .. vim.inspect(commands))
late_pane, late_from = nil, nil

-- A late acknowledgement observed before the fallback check must still prevent
-- the alternate-axis retry from allocating a duplicate.
late_pane = { id = 7, is_plugin = false, exited = false, is_floating = false,
  is_suppressed = false, tab_id = 0, pane_x = 120, pane_y = 0,
  pane_columns = 40, pane_rows = 28,
  terminal_command = root .. "/bin/renorm _view pdf /tmp/late-before-fallback.pdf" }
late_from = 22
commands, action_envs = {}, {}
list_calls = 0
workspace.action = function(args, env)
  commands[#commands + 1] = vim.deepcopy(args)
  action_envs[#action_envs + 1] = env and vim.deepcopy(env) or nil
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then return { code = 1, stdout = "" } end
  return { code = 0, stdout = "" }
end
local retry_id, retry_err, retry_placed = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/late-before-fallback.pdf" },
  { cwd = "/tmp", direction = "right" })
assert(retry_id == "terminal_7", tostring(retry_id) .. " " .. tostring(retry_err))
assert(retry_placed == "right",
  "fallback acknowledgement lost its actual direction: " .. tostring(retry_placed))
assert(count("new-pane") == 1,
  "pre-fallback acknowledgement started an alternate split: " .. vim.inspect(commands))
late_pane, late_from = nil, nil

-- A failed preferred axis retries the other axis once and returns the actual
-- placed direction. The near target stays fixed through both attempts.
commands, action_envs = {}, {}
workspace.action = function(args, env)
  commands[#commands + 1] = vim.deepcopy(args)
  action_envs[#action_envs + 1] = env and vim.deepcopy(env) or nil
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" and direction(args) == "right" then
    return { code = 2, stdout = "", stderr = "No room for a new pane\n" }
  end
  if args[1] == "new-pane" then return { code = 0, stdout = "terminal_5" } end
  return { code = 0, stdout = "" }
end
local fallback_id, fallback_err, fallback_placed = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/fallback.pdf" },
  { cwd = "/tmp", direction = "right", near = "terminal_1" })
assert(fallback_id == "terminal_5", tostring(fallback_id) .. " " .. tostring(fallback_err))
assert(fallback_placed == "down",
  "fallback did not return the actual placed direction: " .. tostring(fallback_placed))
local tries = new_panes()
assert(#tries == 2, "fallback did not make exactly two attempts: " .. vim.inspect(commands))
assert(direction(tries[1]) == "right" and direction(tries[2]) == "down",
  "fallback order was wrong: " .. vim.inspect(tries))
local near_envs = vim.tbl_filter(function(env) return env and env.ZELLIJ_PANE_ID end, action_envs)
assert(#near_envs == 2 and near_envs[1].ZELLIJ_PANE_ID == "1" and near_envs[2].ZELLIJ_PANE_ID == "1",
  "fallback changed the near target: " .. vim.inspect(near_envs))
assert(not vim.tbl_contains(tries[2], "--in-place"), "fallback used --in-place")

-- The reverse fallback (rows preferred, right succeeds) also works.
commands, action_envs = {}, {}
workspace.action = function(args, env)
  commands[#commands + 1] = vim.deepcopy(args)
  action_envs[#action_envs + 1] = env and vim.deepcopy(env) or nil
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" and direction(args) == "down" then
    return { code = 2, stdout = "", stderr = "No room for a new pane\n" }
  end
  if args[1] == "new-pane" then return { code = 0, stdout = "terminal_5" } end
  return { code = 0, stdout = "" }
end
local reverse_id, _, reverse_placed = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/reverse.pdf" }, { cwd = "/tmp", direction = "down" })
assert(reverse_id == "terminal_5" and reverse_placed == "right",
  "reverse fallback did not return right: " .. tostring(reverse_placed))
local reverse_tries = new_panes()
assert(#reverse_tries == 2 and direction(reverse_tries[1]) == "down"
  and direction(reverse_tries[2]) == "right", vim.inspect(reverse_tries))

-- Both axes failing returns the original error without creating another pane.
commands, action_envs = {}, {}
workspace.action = function(args, env)
  commands[#commands + 1] = vim.deepcopy(args)
  action_envs[#action_envs + 1] = env and vim.deepcopy(env) or nil
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then
    return { code = 2, stdout = "", stderr = "No room for a new pane\n" }
  end
  return { code = 0, stdout = "" }
end
local failed_id, failed_err = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/failed.pdf" },
  { cwd = "/tmp", direction = "right", near = "terminal_1" })
assert(failed_id == nil and failed_err, "failed near split still allocated a pane")
local failed_tries = new_panes()
assert(#failed_tries == 2 and direction(failed_tries[1]) == "right"
  and direction(failed_tries[2]) == "down", "failed below fallback direction: " .. vim.inspect(failed_tries))
assert(count("focus-pane-id") == 0,
  "near allocation focused a pane instead of splitting the near target")

-- Missing and unusable near targets are rejected before allocation.
commands = {}
workspace.action = function(args)
  commands[#commands + 1] = vim.deepcopy(args)
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  return { code = 0, stdout = "" }
end
local near_panes = {
  { id = 1, is_plugin = false, exited = false, is_floating = false, tab_id = 0,
    pane_columns = 120, pane_rows = 28, terminal_command = root .. "/bin/renorm _edit" },
  { id = 8, is_plugin = false, exited = false, is_floating = false, tab_id = 0,
    pane_columns = 40, pane_rows = 28, title = "Preview · old",
    terminal_command = root .. "/bin/renorm _view pdf /tmp/old" },
}
workspace.panes = function() return vim.deepcopy(near_panes) end
local missing_id, missing_err = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/new" }, { cwd = "/tmp", direction = "right", near = "terminal_99" })
assert(missing_id == nil and missing_err == "Could not locate the pane to split.",
  tostring(missing_err))
assert(count("new-pane") == 0, "missing near target still allocated a pane")
near_panes[2].is_suppressed = true
local unusable_id, unusable_err = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/new" }, { cwd = "/tmp", direction = "right", near = "terminal_8" })
assert(unusable_id == nil and unusable_err == "Could not use the pane to split.",
  tostring(unusable_err))
assert(count("new-pane") == 0, "unusable near target still allocated a pane")

-- Saved and supplied directions are respected instead of editor width.
near_panes[2].is_suppressed = false
commands = {}
workspace.action = function(args)
  commands[#commands + 1] = vim.deepcopy(args)
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then return { code = 0, stdout = "terminal_5" } end
  return { code = 0, stdout = "" }
end
workspace.panes = function() return vim.deepcopy(near_panes) end
local saved, saved_err, saved_placed = workspace.open(
  "Preview", { "_view", "pdf", "/tmp/saved.pdf" },
  { cwd = "/tmp", direction = "down", near = "terminal_8" })
assert(saved == "terminal_5" and saved_placed == "down",
  tostring(saved) .. " " .. tostring(saved_placed) .. " " .. tostring(saved_err))
assert(direction(assert(new_panes()[1])) == "down")

print("preview placement regression passed")
