local M = {}
local shell_pane

function M.action(args)
  if not vim.env.ZELLIJ or not vim.env.RENORM_ENTRY then return nil end
  return vim.system(vim.list_extend({ vim.env.RENORM_ENTRY, "_zellij", "action" }, args), { text = true }):wait()
end

function M.pane(id)
  if not id then return false end
  local result = M.action({ "list-panes", "--json" })
  if not result or result.code ~= 0 then return false end
  local ok, panes = pcall(vim.json.decode, result.stdout)
  if not ok or type(panes) ~= "table" then return false end
  for _, pane in ipairs(panes) do
    if pane.pane_id == id or (not pane.is_plugin and "terminal_" .. tostring(pane.id) == id) then return true end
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

function M.shell()
  if M.pane(shell_pane) then
    M.action({ "focus-pane-id", shell_pane })
    return
  end
  local env = package.loaded["venv-selector"]
  local path = env and env.venv()
  local args = { "_workspace-shell" }
  if path then args[2] = path end
  local pane, err = M.open("Project shell", args, {
    cwd = require("renorm.project").root(), direction = "down",
  })
  shell_pane = pane
  if not pane then vim.notify(err, vim.log.levels.ERROR) end
end

return M
