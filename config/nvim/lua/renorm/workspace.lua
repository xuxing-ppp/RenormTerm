local M = {}
local shell_pane, shell_tab

function M.action(args)
  if not vim.env.ZELLIJ or not vim.env.RENORM_ENTRY then return nil end
  return vim.system(vim.list_extend({ vim.env.RENORM_ENTRY, "_zellij", "action" }, args), { text = true }):wait()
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

function M.shell()
  if M.pane(shell_pane) then
    if shell_tab then M.action({ "go-to-tab-name", shell_tab }) end
    M.action({ "focus-pane-id", shell_pane })
    return
  end
  local env = package.loaded["venv-selector"]
  local path = env and env.venv()
  local args = { "_workspace-shell" }
  if path then args[2] = path end
  local cwd = require("renorm.project").root()
  if vim.o.columns < 105 and vim.env.RENORM_ENTRY then
    shell_tab = "Project shell"
    local quoted = vim.tbl_map(vim.json.encode, args)
    local layout = table.concat({
      "layout {",
      "  pane command=" .. vim.json.encode(vim.env.RENORM_ENTRY) .. " {",
      "    args " .. table.concat(quoted, " "),
      "    close_on_exit true",
      "  }",
      "}",
    }, "\n")
    local result = M.action({ "new-tab", "--name", shell_tab, "--cwd", cwd, "--layout-string", layout })
    if result and result.code == 0 then
      local tab = tonumber(vim.trim(result.stdout))
      for _, pane in ipairs(panes()) do
        if pane.tab_id == tab and terminal_id(pane) then
          shell_pane = terminal_id(pane)
          break
        end
      end
      vim.defer_fn(function() M.action({ "go-to-tab-name", shell_tab }) end, 100)
      return
    end
  end
  shell_tab = nil
  local pane, err = M.open("Project shell", args, { cwd = cwd, direction = "down" })
  shell_pane = pane
  if not pane then vim.notify(err, vim.log.levels.ERROR) end
end

return M
