-- A focused floating pane (the Manager) must not make preview splitting fail.
local root = assert(vim.env.RENORM_ROOT)
package.path = root .. "/config/nvim/lua/?.lua;" .. root .. "/config/nvim/lua/?/init.lua;" .. package.path
local workspace = require("renorm.workspace")

vim.env.RENORM_ENTRY = root .. "/bin/renorm"
vim.env.RENORM_WORKSPACE = "renormterm-test"
vim.env.ZELLIJ_PANE_ID = "1"

local panes = {
  { id = 1, is_plugin = false, exited = false, is_floating = false,
    is_focused = false, tab_id = 0, terminal_command = root .. "/bin/renorm _edit" },
  { id = 2, is_plugin = false, exited = false, is_floating = true,
    is_focused = true, is_suppressed = false, tab_id = 0, title = "RenormTerm Manager" },
}
local commands = {}
local visible = true

workspace.action = function(args)
  commands[#commands + 1] = vim.deepcopy(args)
  if args[1] == "list-clients" then return { code = 0, stdout = "" } end
  if args[1] == "list-panes" then
    return { code = 0, stdout = vim.json.encode(panes) }
  end
  if args[1] == "are-floating-panes-visible" then
    return visible and { code = 0, stdout = "true\n" } or { code = 2, stdout = "" }
  end
  if args[1] == "hide-floating-panes" then visible = false; return { code = 0, stdout = "" } end
  if args[1] == "show-floating-panes" then visible = true; return { code = 0, stdout = "" } end
  if args[1] == "new-pane" then return { code = 0, stdout = "terminal_5" } end
  return { code = 0, stdout = "" }
end

local id, err = workspace.open("Preview", { "_view", "pdf", "/tmp/preview.pdf" },
  { cwd = "/tmp", direction = "right" })
assert(id == "terminal_5", tostring(id) .. " " .. tostring(err))

local new_pane
for _, command in ipairs(commands) do
  if command[1] == "new-pane" then new_pane = command end
end
assert(new_pane, "new-pane was not issued")
local order = {}
for _, command in ipairs(commands) do order[#order + 1] = command[1] end
assert(vim.tbl_contains(order, "hide-floating-panes"),
  "floating panes were not hidden before splitting: " .. vim.inspect(order))
assert(vim.tbl_contains(order, "show-floating-panes"),
  "floating panes were not restored after splitting: " .. vim.inspect(order))
local hide_index, new_index, show_index
for i, name in ipairs(order) do
  if name == "hide-floating-panes" then hide_index = i end
  if name == "new-pane" then new_index = i end
  if name == "show-floating-panes" then show_index = i end
end
assert(hide_index < new_index and new_index < show_index,
  "floating visibility was not scoped around new-pane: " .. vim.inspect(order))
assert(not vim.tbl_contains(new_pane, "--no-focus"),
  "normal focus behavior changed: " .. vim.inspect(new_pane))

-- No visible floating pane: no hide/show actions.
visible = false
panes[2].is_suppressed = true
commands = {}
local normal, normal_err = workspace.open("Preview", { "_view", "pdf", "/tmp/normal.pdf" },
  { cwd = "/tmp", direction = "right" })
assert(normal == "terminal_5", tostring(normal) .. " " .. tostring(normal_err))
for _, command in ipairs(commands) do
  assert(command[1] ~= "hide-floating-panes" and command[1] ~= "show-floating-panes",
    "unexpected floating visibility action: " .. vim.inspect(command))
end
print("preview focus regression passed")
