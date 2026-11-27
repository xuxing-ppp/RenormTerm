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
  if not result or result.code ~= 0 then return {} end
  local ok, list = pcall(vim.json.decode, result.stdout)
  return ok and type(list) == "table" and list or {}
end

local function terminal_id(pane)
  if not pane.is_plugin then return pane.pane_id or ("terminal_" .. tostring(pane.id)) end
end

function M.pane(id)
  if not id then return false end
  for _, pane in ipairs(panes()) do
    if terminal_id(pane) == id then return true end
  end
  return false
end

function M.open(name, args, opts)
  local command = { "new-pane", "--name", name, "--close-on-exit", "--cwd", opts.cwd }
  if opts.narrow then
    vim.list_extend(command, { "--in-place" })
  else
    vim.list_extend(command, { "--direction", opts.direction or "right", "--near-current-pane" })
  end
  local result = M.action(vim.list_extend(command, vim.list_extend({ "--", vim.env.RENORM_ENTRY }, args)))
  if not result or result.code ~= 0 then
    return nil, (result and vim.trim(result.stderr) or "Start RenormTerm from a terminal")
  end
  return result.stdout:match("terminal_%d+"), result.stdout
end

return M
