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

function M.action(args)
  local argv = command(vim.list_extend({ "action" }, args))
  if argv then return vim.system(argv, { text = true }):wait(3000) end
end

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

function M.close_pane(id)
  if not M.available() then return end
  return M.action({ "close-pane", "--pane-id", id })
end

function M.wait_pane_closed(id, timeout)
  -- true: confirmed absent. false: last successful query still found it.
  -- nil: the pane list could not be read, so absence is unconfirmed.
  local result = nil
  local deadline = vim.uv.now() + (timeout or 3000)
  repeat
    local list = M.panes()
    if list then
      local found
      for _, pane in ipairs(list) do
        if ("terminal_" .. tostring(pane.id)) == id then found = pane; break end
      end
      if not found then return true end
      -- An exited pane cannot still own the viewer's resources even while
      -- Zellij briefly holds its frame.
      if found.exited then return true end
      result = false
    else
      result = nil
    end
    if vim.uv.now() >= deadline then break end
    vim.wait(50)
  until vim.uv.now() >= deadline
  return result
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

-- A suppressed or held pane is not reliably removed by close-pane alone.
-- Route the same request through the popup plugin, which owns pane cleanup.
function M.close_pane_forced(id)
  if not M.available() then return end
  local result = M.close_pane(id)
  for _, entry in ipairs(clients()) do
    send("renorm-close-pane", entry.id, id)
  end
  return result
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

-- Automatic placement fits the preview beside the visible tiled extent of the
-- editor tab. The attached UI width only covers an unknown tab geometry.
local function automatic_direction(tab, panes)
  local width
  if tab ~= nil then
    for _, pane in ipairs(panes or {}) do
      if pane.tab_id == tab and not pane.is_suppressed and not pane.is_floating
        and not pane.exited
        and type(pane.pane_x) == "number" and type(pane.pane_columns) == "number" then
        width = math.max(width or 0, pane.pane_x + pane.pane_columns)
      end
    end
  end
  if not width then
    local ui = vim.api.nvim_list_uis()[1]
    width = ui and ui.width
  end
  return width and width >= 105 and "right" or "down"
end

function M.open(name, args, opts)
  -- One fresh pane list decides the editor tab, the first duplicate check and
  -- automatic placement for this allocation.
  local panes = M.panes()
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
  local function split(direction, list)
    -- A repeated or acknowledgement-delayed new-pane must reuse the pane it
    -- already created instead of allocating a second owner of the same
    -- preview resource directory.
    local found = existing(list)
    if found then return found end
    local command
    if opts.replace then
      command = { "new-pane", "--name", name, "--cwd", opts.cwd,
        "--in-place", "--pane-id", opts.replace }
    else
      command = { "new-pane", "--name", name, "--cwd", opts.cwd,
        "--direction", direction, "--near-current-pane" }
    end
    if no_focus then command[#command + 1] = "--no-focus" end
    vim.list_extend(command, { "--", vim.env.RENORM_ENTRY })
    local result = M.action(vim.list_extend(command, args))
    if result and result.code == 0 then
      local id = result.stdout:match("terminal_%d+")
      if id then return id end
    end
    -- Zellij can create the pane before its acknowledgement arrives. Poll
    -- for the uniquely owned command instead of creating a duplicate.
    for _ = 1, 20 do
      found = existing()
      if found then return found end
      vim.wait(50)
    end
  end
  -- Zellij cannot split a tiled pane while floating panes are visible.
  -- Hide them for the split, then restore their visibility.
  local tab
  local editor = editor_pane()
  for _, pane in ipairs(panes or {}) do
    if (pane.pane_id or ("terminal_" .. tostring(pane.id))) == editor then
      tab = pane.tab_id
      break
    end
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
  local direction = opts.direction or automatic_direction(tab, panes)
  local id = split(direction, panes)
  if not id and not opts.replace and direction ~= "down" then
    -- An unacknowledged split may already own the preview resource directory;
    -- reconcile it before starting a second allocation.
    id = existing()
    if not id then
      direction = "down"
      id = split(direction, {})
    end
  end
  if hidden then
    M.action({ "show-floating-panes", "--tab-id", tostring(tab) })
  end
  return id, "Could not open another preview pane.", direction
end

return M
