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

function M.panes()
  local result = M.action({ "list-panes", "--json" })
  if not result or result.code ~= 0 then return nil end
  local ok, list = pcall(vim.json.decode, result.stdout)
  if ok and type(list) == "table" and vim.islist(list) then return list end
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

-- Focus without blocking Neovim. Used where the caller only needs the pane to
-- become visible and must not delay editor updates or socket replies.
function M.reveal_async(id)
  if not M.available() then return end
  local list = command({ "action", "list-panes", "--json" })
  if not list then return end
  vim.system(list, { text = true }, vim.schedule_wrap(function(result)
    local suppressed = false
    if result and result.code == 0 then
      local ok, panes = pcall(vim.json.decode, result.stdout or "")
      if ok and type(panes) == "table" then
        for _, pane in ipairs(panes) do
          if (pane.pane_id or ("terminal_" .. tostring(pane.id))) == id then
            suppressed = pane.is_suppressed
            break
          end
        end
      end
    end
    if suppressed then M.toggle_editor() end
    local focus = command({ "action", "focus-pane-id", id })
    if focus then vim.system(focus, { text = true }, function() end) end
  end))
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
  local no_focus = opts.background or #clients() > 1
  local suffix = args[#args] and (" " .. args[#args]) or nil
  local function existing()
    if not suffix then return end
    for _, pane in ipairs(M.panes() or {}) do
      local command = pane.terminal_command
      if not pane.is_plugin and not pane.exited and type(command) == "string"
        and command:sub(-#suffix) == suffix then
        return "terminal_" .. pane.id
      end
    end
  end
  local function split(direction)
    -- A repeated or acknowledgement-delayed new-pane must reuse the pane it
    -- already created instead of allocating a second owner of the same
    -- preview resource directory.
    local found = existing()
    if found then return found end
    local command
    if opts.replace then
      command = { "new-pane", "--name", name, "--cwd", opts.cwd,
        "--in-place", "--close-replaced-pane", "--pane-id", opts.replace }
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
  local function editor_tab()
    local editor = M.pane("terminal_" .. (vim.env.ZELLIJ_PANE_ID or ""))
    return editor and editor.tab_id or nil
  end
  local tab = editor_tab()
  local function floating_visible()
    if tab == nil then return false end
    local result = M.action({ "are-floating-panes-visible", "--tab-id", tostring(tab) })
    return result ~= nil and result.code == 0 and (result.stdout or ""):find("true", 1, true) ~= nil
  end
  local hidden = false
  if tab ~= nil and floating_visible() then
    hidden = M.action({ "hide-floating-panes", "--tab-id", tostring(tab) }) ~= nil
  end
  local direction = opts.direction or "right"
  local id = split(direction)
  if not id and not opts.replace and direction ~= "down" then
    direction = "down"
    id = split(direction)
  end
  if hidden then
    M.action({ "show-floating-panes", "--tab-id", tostring(tab) })
  end
  return id, "Could not open another preview pane.", direction
end

return M
