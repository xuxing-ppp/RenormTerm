local M = {}

function M.available()
  return vim.env.RENORM_ENTRY and vim.env.RENORM_WORKSPACE
end

local function command(args)
  if not M.available() then return nil end
  local command = { vim.env.RENORM_ENTRY, "_zellij" }
  if not vim.env.ZELLIJ then vim.list_extend(command, { "--session", vim.env.RENORM_WORKSPACE }) end
  return vim.list_extend(command, args)
end

function M.action(args, env)
  local argv = command(vim.list_extend({ "action" }, args))
  if not argv then return end
  local options = { text = true }
  if env then
    local values = vim.fn.environ()
    for key, value in pairs(env) do values[key] = value end
    options.env = values
  end
  return vim.system(argv, options):wait(3000)
end

-- Zellij exposes the active swap layout name in TabInfo. Read all tabs so the
-- query does not depend on a client's current-tab context.
local function layout_direction()
  local result = M.action({ "list-tabs", "--layout", "--json" })
  if result and result.code == 0 then
    local ok, tabs = pcall(vim.json.decode, result.stdout or "")
    if ok and type(tabs) == "table" then
      local selected
      for _, tab in ipairs(tabs) do
        if type(tab) == "table" and tab.active then selected = tab; break end
      end
      selected = selected or tabs[1]
      local name = selected and selected.active_swap_layout_name
      if name == "columns" or name == "rows" then return name end
    end
  end
end

M.layout_direction = layout_direction

local pane_args = { "list-panes", "--json" }

local function panes_command()
  return command(vim.list_extend({ "action" }, pane_args))
end

local function decode_panes(result)
  if not result or result.code ~= 0 then return nil end
  local ok, list = pcall(vim.json.decode, result.stdout or "")
  if ok and type(list) == "table" and vim.islist(list) then return list end
end

function M.panes()
  return decode_panes(M.action(pane_args))
end

-- Bounded pane listing for callers that must not block the editor. nil means
-- the pane state is unknown; a valid empty list confirms that no pane exists.
-- Returns the process handle so observation owners can terminate it.
function M.panes_async(callback, timeout)
  local argv = panes_command()
  if not argv then
    vim.schedule(function() callback(nil) end)
    return nil
  end
  local ok, job = pcall(vim.system, argv, { text = true, timeout = timeout or 1000 },
    vim.schedule_wrap(function(result) callback(decode_panes(result)) end))
  if not ok then
    vim.schedule(function() callback(nil) end)
    return nil
  end
  return job
end

-- Ordinary panes are removed by a normal close. Keep the command asynchronous;
-- callers retain ownership until an observer confirms the pane is absent.
function M.close_pane_async(id)
  if not M.available() or not id then return end
  local argv = command({ "action", "close-pane", "--pane-id", id })
  if not argv then return end
  local ok, job = pcall(vim.system, argv, { text = true, timeout = 3000 }, function() end)
  if ok then return job end
end

function M.move_pane(id, direction)
  if not M.available() or not id then return end
  return M.action({ "move-pane", "--pane-id", id, direction })
end

function M.pane(id)
  local list = M.panes()
  if not list then return end
  for _, pane in ipairs(list) do
    if not pane.is_plugin and not pane.exited and (pane.pane_id or ("terminal_" .. tostring(pane.id))) == id then
      return pane
    end
  end
  return false
end

local function parse_clients(result)
  local list = {}
  if not result or result.code ~= 0 then return list end
  for line in result.stdout:gmatch("[^\n]+") do
    local id, pane = line:match("^%s*%*?%s*(%d+)%*?%s+(terminal_%d+)")
    if id then list[#list + 1] = { id = id, pane = pane } end
  end
  return list
end

local function clients()
  return parse_clients(M.action({ "list-clients" }))
end


local function editor_pane()
  return "terminal_" .. (vim.env.ZELLIJ_PANE_ID or "")
end

function M.shared_editor_focus(callback)
  if not vim.env.ZELLIJ_PANE_ID then return end
  local argv = command({ "action", "list-clients" })
  if not argv then return end
  vim.system(argv, { text = true, timeout = 1200 }, vim.schedule_wrap(function(result)
    local attached = parse_clients(result)
    if #attached > 1 then
      callback(vim.iter(attached):all(function(entry) return entry.pane == editor_pane() end))
    end
  end))
end

local function send(name, client, pane)
  local argv = command({ "pipe", "--name", name, "--args", "client=" .. client,
    "--", pane:match("^terminal_(%d+)$") })
  if argv then return vim.system(argv, { text = true }):wait(1000) end
end

-- A late preview response must never redirect a client that has moved on.
-- Explicit focus commands below also support detached and single-client fallback.
function M.focus_editor_from(pane)
  if not vim.env.ZELLIJ_PANE_ID then return end
  for _, entry in ipairs(clients()) do
    if entry.pane == pane then
      send("renorm-focus-pane", entry.id, editor_pane())
      return
    end
  end
end

function M.focus(id, from)
  local target = M.pane(id)
  if target == false then return false end
  if not target then return nil, "Could not list workspace panes" end
  local attached = clients()
  from = from or editor_pane()
  for _, entry in ipairs(attached) do
    if entry.pane == from or #attached == 1 then
      if entry.pane == id then return true end
      send("renorm-focus-pane", entry.id, id)
      if vim.wait(600, function()
        return vim.iter(clients()):any(function(row) return row.id == entry.id and row.pane == id end)
      end, 50) then return true end
      if M.pane(id) == false then return false end
      return nil, "Could not focus the requested pane"
    end
  end
  -- Allow a detached editor to place the pane for the next attach.
  if #attached == 0 then
    local result = M.action({ "focus-pane-id", id })
    if result and result.code == 0 then return true end
  end
  if vim.iter(attached):any(function(entry) return entry.pane == id end) then return true end
  return nil, "Could not identify the client to focus the requested pane"
end

function M.toggle_editor()
  if not M.available() then return end
  local editor = editor_pane()
  local pane = M.pane(editor)
  if not pane then return end
  if not vim.iter(M.panes() or {}):any(function(entry)
    return entry.tab_id == pane.tab_id and not entry.exited and not entry.is_suppressed
      and not entry.is_plugin and (entry.terminal_command or ""):find(" _view ", 1, true)
  end) then
    return vim.notify("Open a preview before hiding Neovim.", vim.log.levels.INFO)
  end
  for _, entry in ipairs(clients()) do
    if entry.pane == editor then
      send("renorm-toggle-editor", entry.id, editor)
      return
    end
  end
end

function M.open(name, args, opts)
  -- One fresh pane list decides the editor tab and the first duplicate check.
  local panes = opts.panes or M.panes()
  local no_focus = opts.background or #clients() > 1
  local suffix = args[#args] and (" " .. args[#args]) or nil
  local function existing(list)
    if not suffix then return end
    for _, pane in ipairs(list or M.panes() or {}) do
      local command = pane.terminal_command
      if not pane.is_plugin and not pane.exited and type(command) == "string"
        and command:sub(-#suffix) == suffix then
        return "terminal_" .. pane.id
      end
    end
  end
  local near_env
  local function split(direction, list)
    -- A repeated or acknowledgement-delayed new-pane must reuse the pane it
    -- already created instead of allocating a second owner of the same
    -- preview resource directory.
    local found = existing(list)
    if found then return found, direction end
    local command = { "new-pane", "--name", name, "--cwd", opts.cwd,
      "--direction", direction, "--near-current-pane" }
    if no_focus then command[#command + 1] = "--no-focus" end
    vim.list_extend(command, { "--", vim.env.RENORM_ENTRY })
    local result = M.action(vim.list_extend(command, args), near_env)
    if result and result.code == 0 then
      local id = result.stdout:match("terminal_%d+")
      if id then return id, direction end
    end
    -- Zellij can create the pane before its acknowledgement arrives. Poll
    -- for the uniquely owned command instead of creating a duplicate.
    for _ = 1, 20 do
      found = existing()
      if found then return found, direction end
      vim.wait(50)
    end
  end
  -- Zellij cannot split a tiled pane while floating panes are visible.
  -- Hide them for the split, then restore their visibility.
  local tab
  local editor = editor_pane()
  for _, pane in ipairs(panes or {}) do
    if not pane.is_plugin
      and (pane.pane_id or ("terminal_" .. tostring(pane.id))) == editor then
      tab = pane.tab_id
      break
    end
  end
  local near
  if opts.near then
    if not panes then return nil, "Could not list workspace panes" end
    for _, pane in ipairs(panes) do
      if not pane.is_plugin
        and (pane.pane_id or ("terminal_" .. tostring(pane.id))) == opts.near then
        near = pane
        break
      end
    end
    if not near then return nil, "Could not locate the pane to split." end
    if near.is_plugin or near.exited or near.is_floating or near.is_suppressed
      or (tab ~= nil and near.tab_id ~= nil and near.tab_id ~= tab) then
      return nil, "Could not use the pane to split."
    end
    -- Zellij places --near-current-pane relative to the command's origin pane
    -- from ZELLIJ_PANE_ID, not merely the focused client pane.
    near_env = { ZELLIJ_PANE_ID = opts.near:match("^terminal_(%d+)$") or tostring(near.id) }
  end
  local function floating_visible()
    if tab == nil then return false end
    local result = M.action({ "are-floating-panes-visible", "--tab-id", tostring(tab) })
    return result ~= nil and result.code == 0 and (result.stdout or ""):find("true", 1, true) ~= nil
  end
  local hidden = false
  if tab ~= nil and floating_visible() then
    hidden = M.action({ "hide-floating-panes", "--tab-id", tostring(tab) }) ~= nil
  end
  local direction = opts.direction == "down" and "down" or "right"
  local placed = direction
  local id, used = split(direction, panes)
  if used then placed = used end
  if not id then
    -- An unacknowledged split may already own the preview resource directory;
    -- reconcile it before starting a second allocation.
    id = existing()
    if not id then
      local alternate = direction == "down" and "right" or "down"
      id, used = split(alternate, {})
      if used then placed = used end
    end
  end
  if hidden then
    M.action({ "show-floating-panes", "--tab-id", tostring(tab) })
  end
  return id, "Could not open another preview pane.", placed
end

return M
