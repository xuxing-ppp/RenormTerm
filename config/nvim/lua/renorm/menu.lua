local M = {}
local api = vim.api
local current
local key_labels = {
  ["<CR>"] = "Enter", ["<BS>"] = "Backspace", ["<Tab>"] = "Tab", ["<Esc>"] = "Esc",
}

function M.key_label(key)
  return key and key_labels[key] or key
end

function M.close(restore)
  local menu = current
  if not menu then return end
  current = nil
  if api.nvim_win_is_valid(menu.win) then api.nvim_win_close(menu.win, true) end
  if restore then M.restore(menu.context) end
end

function M.restore(context)
  vim.schedule(function()
    if not current and context.mode == "t" and api.nvim_get_current_win() == context.source
      and api.nvim_get_current_buf() == context.buf and vim.bo[context.buf].buftype == "terminal"
      and not vim.b[context.buf].renorm_browsing then
      vim.cmd.startinsert()
    end
  end)
end

function M.open(entries, mouse, context)
  if #entries == 0 then return end
  context = context or (current and current.context) or {
    source = api.nvim_get_current_win(), buf = api.nvim_get_current_buf(), mode = api.nvim_get_mode().mode,
  }
  M.close()
  if not mouse then
    local position = vim.fn.win_screenpos(context.source)
    mouse = { screenrow = position[1], screencol = position[2] }
  end
  local width = 1
  for _, entry in ipairs(entries) do
    local key = M.key_label(entry.key)
    width = math.max(width, vim.fn.strdisplaywidth(entry.label .. (key and ("  " .. key) or "")) + 2)
  end
  width = math.min(width, math.max(1, vim.o.columns - 2))
  local rows = math.max(1, vim.o.lines - vim.o.cmdheight)
  local height = math.max(1, math.min(#entries, rows - 2))
  local row = mouse.screenrow or 1
  if row + height + 2 > rows then row = math.max(0, row - height - 3) end
  local col = math.max(0, math.min((mouse.screencol or 1) - 1, vim.o.columns - width - 2))
  local buf = api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  vim.bo[buf].filetype = "renorm_context_menu"
  if context.mode == "t" or context.mode == "i" then require("renorm.terminals").stop_input() end
  local win = api.nvim_open_win(buf, true, {
    relative = "editor", row = row, col = col, width = width, height = height,
    style = "minimal", border = "single", zindex = 150,
  })
  local menu = { win = win, context = context }
  current = menu
  local lines = {}
  for _, entry in ipairs(entries) do
    local label = " " .. entry.label
    local key = M.key_label(entry.key)
    local space = width - (key and vim.fn.strdisplaywidth(key) + 2 or 0)
    while vim.fn.strdisplaywidth(label) > math.max(1, space) do
      label = vim.fn.strcharpart(label, 0, vim.fn.strchars(label) - 1)
    end
    if key then
      lines[#lines + 1] = label .. string.rep(" ", math.max(1, space - vim.fn.strdisplaywidth(label) + 1)) .. key
    else
      lines[#lines + 1] = label
    end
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
    vim.schedule(function()
      if current then return end
      entry.run(menu.context, mouse)
      M.restore(menu.context)
    end)
  end
  local function map(key, rhs, expr)
    vim.keymap.set("n", key, rhs, { buffer = buf, nowait = true, expr = expr, silent = true })
  end
  map("<Esc>", function() M.close(true) end)
  map("<CR>", function() select(api.nvim_win_get_cursor(win)[1]) end)
  local pressed
  for _, prefix in ipairs({ "", "2-", "3-", "4-" }) do
    map("<" .. prefix .. "LeftMouse>", function()
      local pos = vim.fn.getmousepos()
      pressed = pos.winid == win and pos.line > 0 and pos.line or nil
      if pos.winid ~= win then
        vim.schedule(function() if current == menu then M.close(true) end end)
        return "<Ignore>"
      end
      return "<Ignore>"
    end, true)
    map("<" .. prefix .. "LeftRelease>", function()
      local pos = vim.fn.getmousepos()
      local index = pressed
      pressed = nil
      if index and pos.winid == win and pos.line == index then
        vim.schedule(function() select(index) end)
      end
      return "<Ignore>"
    end, true)
  end
  for _, key in ipairs({ "<Down>", "j", "<Up>", "k" }) do
    local step = (key == "j" or key == "<Down>") and 1 or -1
    map(key, function()
      api.nvim_win_set_cursor(win, { (api.nvim_win_get_cursor(win)[1] - 1 + step) % #entries + 1, 0 })
    end)
  end
  for index, entry in ipairs(entries) do
    if entry.key then map(entry.key, function() select(index) end) end
  end
  api.nvim_create_autocmd({ "WinLeave", "FocusLost", "VimResized" }, {
    buffer = buf, callback = function()
      vim.schedule(function() if current == menu then M.close(true) end end)
    end,
  })
end

return M
