local M = {}
local api = vim.api
local current

function M.close(restore)
  local menu = current
  if not menu then return end
  current = nil
  if api.nvim_win_is_valid(menu.win) then api.nvim_win_close(menu.win, true) end
  if restore and menu.mode == "t" and api.nvim_get_current_win() == menu.source then vim.cmd.startinsert() end
end

function M.open(entries, mouse)
  if #entries == 0 then return end
  local source = current and current.source or api.nvim_get_current_win()
  local mode = current and current.mode or api.nvim_get_mode().mode
  M.close()
  mouse = mouse or vim.fn.getmousepos()
  local width = 1
  for _, entry in ipairs(entries) do width = math.max(width, vim.fn.strdisplaywidth(entry.label .. "  " .. entry.key) + 2) end
  width = math.min(width, math.max(1, vim.o.columns - 2))
  local rows = math.max(1, vim.o.lines - vim.o.cmdheight)
  local height = math.max(1, math.min(#entries, rows - 2))
  local row = mouse.screenrow or 1
  if row + height + 2 > rows then row = math.max(0, row - height - 3) end
  local col = math.max(0, math.min((mouse.screencol or 1) - 1, vim.o.columns - width - 2))
  local buf = api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  vim.bo[buf].filetype = "renorm_context_menu"
  if mode == "t" or mode == "i" then vim.cmd.stopinsert() end
  local win = api.nvim_open_win(buf, true, {
    relative = "editor", row = row, col = col, width = width, height = height,
    style = "minimal", border = "single", zindex = 150,
  })
  local menu = { win = win, source = source, mode = mode }
  current = menu
  local lines = {}
  for _, entry in ipairs(entries) do
    local label = " " .. entry.label
    local space = width - vim.fn.strdisplaywidth(entry.key) - 2
    while vim.fn.strdisplaywidth(label) > math.max(1, space) do
      label = vim.fn.strcharpart(label, 0, vim.fn.strchars(label) - 1)
    end
    lines[#lines + 1] = label .. string.rep(" ", math.max(1, space - vim.fn.strdisplaywidth(label) + 1)) .. entry.key
  end
  api.nvim_buf_set_lines(buf, 0, -1, false, lines)
  local namespace = api.nvim_create_namespace("renorm_context_menu")
  for index, entry in ipairs(entries) do
    if entry.disabled then
      api.nvim_buf_set_extmark(buf, namespace, index - 1, 0, { line_hl_group = "Comment" })
    end
  end
  vim.bo[buf].modifiable = false
  vim.wo[win].cursorline = true
  vim.wo[win].wrap = false
  vim.wo[win].winhighlight = "NormalFloat:RenormFloat,FloatBorder:RenormFloatBorder"
  local function select(index)
    local entry = entries[index]
    if current ~= menu or not entry or entry.disabled then return end
    M.close()
    vim.schedule(entry.run)
  end
  local function map(key, rhs, expr)
    vim.keymap.set("n", key, rhs, { buffer = buf, nowait = true, expr = expr, silent = true })
  end
  map("<Esc>", function() M.close(true) end)
  map("<CR>", function() select(api.nvim_win_get_cursor(win)[1]) end)
  map("<LeftMouse>", function()
    local pos = vim.fn.getmousepos()
    if pos.winid ~= win then
      vim.schedule(function() if current == menu then M.close() end end)
      return "<LeftMouse>"
    end
    return "<Ignore>"
  end, true)
  map("<LeftRelease>", function()
    local pos = vim.fn.getmousepos()
    if pos.winid ~= win then return "<LeftRelease>" end
    vim.schedule(function() select(pos.line) end)
    return "<Ignore>"
  end, true)
  for _, key in ipairs({ "<Down>", "j", "<Up>", "k" }) do
    local step = (key == "j" or key == "<Down>") and 1 or -1
    map(key, function()
      api.nvim_win_set_cursor(win, { (api.nvim_win_get_cursor(win)[1] - 1 + step) % #entries + 1, 0 })
    end)
  end
  for index, entry in ipairs(entries) do map(entry.key, function() select(index) end) end
  api.nvim_create_autocmd({ "WinLeave", "FocusLost", "VimResized" }, {
    buffer = buf, callback = function()
      vim.schedule(function() if current == menu then M.close() end end)
    end,
  })
end

return M
