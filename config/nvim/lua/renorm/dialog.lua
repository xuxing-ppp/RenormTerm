local M = {}

function M.choose(message, choices, callback, opts)
  local api = vim.api
  local width = math.max(1, math.min(vim.o.columns - 4, 64))
  local height = math.max(1, math.min(vim.o.lines - 4, 12))
  local buf = api.nvim_create_buf(false, true)
  vim.bo[buf].bufhidden = "wipe"
  local win = api.nvim_open_win(buf, true, {
    relative = "editor", width = width, height = height,
    row = math.max(0, math.floor((vim.o.lines - height) / 2) - 1),
    col = math.max(0, math.floor((vim.o.columns - width) / 2)),
    style = "minimal", border = "rounded", title = " Confirm ",
  })
  local selected = #choices
  local finished = false
  local first
  local function render()
    local lines = {}
    for _, line in ipairs(vim.split(message, "\n", { plain = true })) do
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
  render()
end

function M.confirm(message, callback)
  M.choose(message, { { "Yes", "y" }, { "No", "n" } }, function(value)
    if value == "Yes" then callback() end
  end)
end

return M
