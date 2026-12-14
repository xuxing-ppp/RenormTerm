local M = {}
local api = vim.api
local mouse_keys = {
  "<LeftMouse>", "<LeftDrag>", "<LeftRelease>",
  "<RightMouse>", "<RightDrag>", "<RightRelease>",
  "<MiddleMouse>", "<MiddleDrag>", "<MiddleRelease>",
  "<2-LeftMouse>", "<2-LeftRelease>", "<3-LeftMouse>", "<3-LeftRelease>",
  "<4-LeftMouse>", "<4-LeftRelease>",
  "<ScrollWheelUp>", "<ScrollWheelDown>", "<ScrollWheelLeft>", "<ScrollWheelRight>",
}

local function window_id(win)
  if type(win) == "table" then win = win.win end
  if type(win) ~= "number" or not api.nvim_win_is_valid(win) then return end
  return win
end

local function modal_target(win, zindex)
  local mouse = vim.fn.getmousepos()
  local target = mouse.winid
  if target == win then return true end
  local ok, config = pcall(api.nvim_win_get_config, target)
  -- Completion and documentation floats sit above the modal input.
  return ok and config.relative ~= "" and (config.zindex or 0) > zindex
end

function M.protect(win, opts)
  win = window_id(win)
  if not win then return end
  opts = opts or {}
  local buf = api.nvim_win_get_buf(win)
  local zindex = api.nvim_win_get_config(win).zindex or 0
  vim.b[buf].renorm_modal = true
  for _, mode in ipairs({ "n", "i", "v" }) do
    for _, key in ipairs(mouse_keys) do
      if not (opts.left == false and key == "<LeftMouse>") then
        vim.keymap.set(mode, key, function()
          if modal_target(win, zindex) then return key end
          return "<Ignore>"
        end, {
          buffer = buf, expr = true, replace_keycodes = true, noremap = true, silent = true, nowait = true,
        })
      end
    end
  end
end

function M.is_modal()
  return vim.b.renorm_modal == true
end

function M.input(opts, on_confirm)
  local win = Snacks.input(opts, on_confirm)
  M.protect(win)
  return win
end

M.input_style = {
  relative = "editor",
  row = function(win)
    return math.max(0, math.floor((win:parent_size().height - 1) / 2) - win:border_size().top)
  end,
  width = function() return math.max(1, math.min(60, vim.o.columns - 2)) end,
}

function M.choose(message, choices, callback, opts)
  local api = vim.api
  local details = vim.split(message, "\n", { plain = true })
  local preferred_width = vim.fn.strdisplaywidth("↑↓/Tab  Enter  Esc")
  for _, line in ipairs(details) do preferred_width = math.max(preferred_width, vim.fn.strdisplaywidth(line)) end
  for _, choice in ipairs(choices) do
    preferred_width = math.max(preferred_width, vim.fn.strdisplaywidth("› " .. choice[1] .. " [" .. choice[2] .. "]"))
  end
  -- Snacks ignores windows at zindex >= 100 when stacking new layouts.
  local zindex = math.max(Snacks and Snacks.win and Snacks.win.zindex() or 50, 100)
  local function geometry(width, height)
    local rows, cols = math.max(1, vim.o.lines - vim.o.cmdheight), vim.o.columns
    local frame = rows >= 3 and cols >= 3 and 2 or 0
    width = math.max(1, math.min(width, cols - frame))
    height = math.max(1, math.min(height, rows - frame))
    return {
      relative = "editor", width = width, height = height,
      row = math.floor((rows - height - frame) / 2),
      col = math.floor((cols - width - frame) / 2),
      border = frame == 2 and "rounded" or "none",
      title = frame == 2 and width >= 10 and " Confirm " or nil,
      style = "minimal", zindex = zindex,
    }
  end
  local buf = api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  local width_limit = math.min(preferred_width, 64)
  local win = api.nvim_open_win(buf, true, geometry(width_limit, 1))
  M.protect(win, { left = false })
  local selected = #choices
  local finished = false
  local first
  local function render()
    local lines = {}
    local width = geometry(width_limit, 1).width
    for _, line in ipairs(details) do
      while vim.fn.strdisplaywidth(line) > width do
        local count = vim.fn.strchars(line)
        while count > 1 and vim.fn.strdisplaywidth(vim.fn.strcharpart(line, 0, count)) > width do
          count = count - 1
        end
        lines[#lines + 1] = vim.fn.strcharpart(line, 0, count)
        line = vim.fn.strcharpart(line, count)
      end
      lines[#lines + 1] = line
    end
    local config = geometry(width_limit, math.min(16, #lines + #choices + 1))
    api.nvim_win_set_config(win, config)
    local height = config.height
    local max_details = math.max(0, height - #choices - 1)
    if #lines > max_details then
      if max_details > 0 then lines[max_details] = "…" end
      for i = #lines, max_details + 1, -1 do lines[i] = nil end
    end
    first = #lines + 1
    for i, choice in ipairs(choices) do
      lines[#lines + 1] = (i == selected and "› " or "  ") .. choice[1] .. " [" .. choice[2] .. "]"
    end
    lines[#lines + 1] = "↑↓/Tab  Enter  Esc"
    vim.bo[buf].modifiable = true
    api.nvim_buf_set_lines(buf, 0, -1, false, lines)
    vim.bo[buf].modifiable = false
    api.nvim_win_set_cursor(win, { first + selected - 1, 0 })
  end
  local function finish(choice)
    if finished then return end
    finished = true
    if api.nvim_win_is_valid(win) then api.nvim_win_close(win, true) end
    vim.schedule(function() callback(choice) end)
  end
  local function map(key, fn)
    vim.keymap.set("n", key, fn, { buffer = buf, silent = true, nowait = true })
  end
  for code = 32, 126 do
    local char = string.char(code)
    map(char == "<" and "<lt>" or char == " " and "<Space>" or char, "<Nop>")
  end
  for _, key in ipairs({ "<Down>", "<Right>", "<Tab>", "<Up>", "<Left>", "<S-Tab>" }) do
    local step = (key == "<Down>" or key == "<Right>" or key == "<Tab>") and 1 or -1
    map(key, function()
      selected = (selected + step - 1) % #choices + 1
      render()
    end)
  end
  for _, choice in ipairs(choices) do
    map(choice[2], function() finish(choice[1]) end)
    map(choice[2]:upper(), function() finish(choice[1]) end)
  end
  map("<Esc>", function() finish(nil) end)
  map("<CR>", function() finish(choices[selected][1]) end)
  map("<LeftMouse>", function()
    local mouse = vim.fn.getmousepos()
    local row = mouse.line - first + 1
    if mouse.winid == win and row >= 1 and row <= #choices then
      selected = row
      if opts and opts.click_to_choose then finish(choices[row][1]) else render() end
    end
  end)
  api.nvim_create_autocmd("VimResized", { buffer = buf, callback = function()
    if api.nvim_win_is_valid(win) then render() end
  end })
  vim.wo[win].wrap = false
  render()
end

function M.confirm(message, callback)
  M.choose(message, { { "Yes", "y" }, { "No", "n" } }, function(value)
    if value == "Yes" then callback() end
  end)
end

return M
