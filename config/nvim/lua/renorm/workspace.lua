local M = {}

function M.available()
  return vim.env.RENORM_ENTRY and (vim.env.ZELLIJ or vim.env.RENORM_WORKSPACE)
end

function M.action(args)
  if not M.available() then return nil end
  local command = { vim.env.RENORM_ENTRY, "_zellij" }
  if not vim.env.ZELLIJ then vim.list_extend(command, { "--session", vim.env.RENORM_WORKSPACE }) end
  command[#command + 1] = "action"
  return vim.system(vim.list_extend(command, args), { text = true }):wait()
end

local function panes()
  local result = M.action({ "list-panes", "--json" })
  if not result or result.code ~= 0 then return nil end
  local ok, list = pcall(vim.json.decode, result.stdout)
  if ok and type(list) == "table" and vim.islist(list) then return list end
end

local function terminal_id(pane)
  if not pane.is_plugin then return pane.pane_id or ("terminal_" .. tostring(pane.id)) end
end

local function find_pane(list, id)
  if not id then return false end
  for _, pane in ipairs(list) do
    if terminal_id(pane) == id and not pane.exited then return pane end
  end
  return false
end

function M.pane(id)
  local list = panes()
  if list then return find_pane(list, id) end
end

local function client_pane(preferred)
  local clients = M.action({ "list-clients" })
  if not clients or clients.code ~= 0 then return end
  local first
  for line in clients.stdout:gmatch("[^\n]+") do
    local id = line:match("^%s*%*?%s*%d+%*?%s+(terminal_%d+)")
    if id and id == preferred then return id end
    first = first or id
  end
  return first
end

local function direction(source, target)
  if source.pane_y + source.pane_rows <= target.pane_y then return "down" end
  if target.pane_y + target.pane_rows <= source.pane_y then return "up" end
  if source.pane_x + source.pane_columns <= target.pane_x then return "right" end
  if target.pane_x + target.pane_columns <= source.pane_x then return "left" end
end

function M.focus(id, from)
  local list = panes()
  if not list then return nil, "Could not list workspace panes" end
  local target = find_pane(list, id)
  if not target then return false end
  local focused = client_pane(from or ("terminal_" .. (vim.env.ZELLIJ_PANE_ID or "")))
  if focused == id then return true end
  local source = find_pane(list, focused)
  -- Directional actions reach the attached client. In Zellij 0.46 an
  -- ID-based focus on a visible pane can instead update only the CLI client.
  local command = { "focus-pane-id", id }
  if source and source.tab_id == target.tab_id then
    local move = direction(source, target)
    if move then
      command = { "move-focus", move }
    elseif source.is_fullscreen and not source.is_floating and not target.is_floating then
      local selectable = vim.tbl_filter(function(pane)
        return pane.tab_id == source.tab_id and pane.is_selectable
          and not pane.is_suppressed and not pane.is_floating
      end, list)
      if #selectable == 2 then command = { "focus-next-pane" } end
    end
  end
  local result = M.action(command)
  if result and result.code == 0 then return true end
  if M.pane(id) == false then return false end
  return nil, result and vim.trim(result.stderr) or "Could not focus the preview pane"
end

function M.open(name, args, opts)
  local replaced = opts.replace and M.pane(opts.replace)
  local command = { "new-pane", "--name", name, "--close-on-exit", "--cwd", opts.cwd }
  if opts.replace then
    vim.list_extend(command, { "--in-place", "--close-replaced-pane", "--pane-id", opts.replace })
  else
    vim.list_extend(command, { "--direction", opts.direction or "right", "--near-current-pane" })
  end
  local result = M.action(vim.list_extend(command, vim.list_extend({ "--", vim.env.RENORM_ENTRY }, args)))
  if not result or result.code ~= 0 then
    return nil, (result and vim.trim(result.stderr) or "Start RenormTerm from a terminal")
  end
  local id = result.stdout:match("terminal_%d+")
  if not id and opts.replace then
    -- Zellij 0.46 replaces the pane in place but does not print its new ID.
    vim.wait(500, function()
      for _, pane in ipairs(panes() or {}) do
        if not pane.exited and pane.title == name and terminal_id(pane) ~= opts.replace
          and (not replaced or pane.tab_id == replaced.tab_id) then
          id = terminal_id(pane)
          if id then return true end
        end
      end
      return false
    end, 25)
  end
  return id, "Could not identify the preview pane"
end

return M
