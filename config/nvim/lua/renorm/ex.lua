local M = {}
local api = vim.api
local terminals = require("renorm.terminals")
local files = require("renorm.files")

local function buffer_targets(cmd)
  local targets, seen = {}, {}
  local function add(buf)
    if not api.nvim_buf_is_valid(buf) then return false end
    if not seen[buf] then
      targets[#targets + 1] = buf
      seen[buf] = true
    end
    return true
  end

  local range = cmd.range
  if #range == 2 then
    for _, buf in ipairs(api.nvim_list_bufs()) do
      if buf >= range[1] and buf <= range[2] and vim.bo[buf].buflisted then add(buf) end
    end
  elseif #range == 1 and range[1] > 0 then
    if not add(range[1]) then return nil end
  elseif #cmd.args == 0 then
    add(api.nvim_get_current_buf())
  end
  for _, arg in ipairs(cmd.args) do
    local buf = arg:match("^%d+$") and tonumber(arg) or vim.fn.bufnr(arg)
    if not add(buf) then return nil end
  end
  return targets
end

local function window_target(cmd)
  local range = cmd.range
  if #range == 0 then return api.nvim_get_current_win() end
  local number = math.max(1, math.min(range[#range], vim.fn.winnr("$")))
  return vim.fn.win_getid(number)
end

local function handler(line)
  local ok, cmd = pcall(api.nvim_parse_cmd, line, {})
  if not ok or (cmd.nextcmd or "") ~= "" then return end
  cmd.range = cmd.range or {}
  local name = cmd.cmd
  if vim.tbl_contains({ "edit", "view", "split", "vsplit", "tabedit", "drop" }, name)
    and #cmd.args == 1 and cmd.args[1]:sub(1, 2) ~= "++" then
    local path = vim.fn.expand(cmd.args[1])
    local filetype = require("renorm.filetype")
    if vim.fn.isdirectory(path) == 0 and not filetype.editable(filetype.classify(path)) then
      return function() files.open_file(path, function() end) end
    end
  elseif name == "quit" or name == "close" or name == "only" then
    local win = window_target(cmd)
    if terminals.is_main(win) then
      return function() terminals.merge(name == "only", win) end
    end
    if name ~= "only" and files.is_sidebar(win) then return files.close_sidebar end
  elseif name == "wq" and terminals.is_main(api.nvim_get_current_win()) then
    -- Keep the original Ex arguments. Structured nvim_cmd arguments treat
    -- ++options as part of the filename.
    for first, last in line:gmatch("()wq()") do
      local parsed, prefix = pcall(api.nvim_parse_cmd, line:sub(1, last - 1), {})
      if parsed and prefix.cmd == "wq" and #prefix.args == 0 then
        local write = line:sub(1, first - 1) .. "write" .. line:sub(last)
        return function()
          local win, buf = api.nvim_get_current_win(), api.nvim_get_current_buf()
          local saved, err = terminals.write_file(buf, write, #cmd.args > 0 or #cmd.range > 0)
          if not saved then return vim.notify(err, vim.log.levels.ERROR) end
          if terminals.is_main(win) and api.nvim_win_get_buf(win) == buf then terminals.merge(false, win) end
        end
      end
    end
  elseif name == "bdelete" then
    local targets = buffer_targets(cmd)
    if not targets then
      return function() vim.notify("Invalid or ambiguous buffer target.", vim.log.levels.ERROR) end
    end
    local file_tabs, terminal_tabs = {}, {}
    for _, buf in ipairs(targets) do
      if terminals.file_buffer(buf) then
        file_tabs[#file_tabs + 1] = buf
      elseif terminals.terminal_id(buf) then
        terminal_tabs[#terminal_tabs + 1] = buf
      end
    end
    if #file_tabs + #terminal_tabs == 0 then return end
    if #file_tabs + #terminal_tabs ~= #targets then
      return function() vim.notify("Close editor tabs and special buffers separately.", vim.log.levels.WARN) end
    end
    local function detach()
      for _, buf in ipairs(terminal_tabs) do
        if terminals.terminal_id(buf) then terminals.hide_terminal(buf) end
      end
    end
    if #file_tabs == 0 then return detach end
    return function() terminals.close_files(file_tabs, cmd.bang, detach) end
  end
end

local function dispatch(line)
  return ("lua require('renorm.ex').run(%q)"):format(line)
end

function M.run(line)
  if vim.fn.histget(":", -1) == dispatch(line) then
    vim.fn.histdel(":", -1)
    vim.fn.histadd(":", line)
  end
  local action = handler(line)
  if action then action() end
end

function M.setup()
  local group = api.nvim_create_augroup("RenormEx", { clear = true })
  api.nvim_create_autocmd("CmdlineLeave", { group = group, pattern = ":", callback = function()
    if vim.v.event.abort or vim.v.event.cmdlevel ~= 1 or vim.fn.getcmdwintype() ~= "" then return end
    local line = vim.fn.getcmdline()
    if handler(line) then
      vim.fn.setcmdline(dispatch(line))
    end
  end })
end

return M
