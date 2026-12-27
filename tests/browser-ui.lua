local api, uv = vim.api, vim.uv

local function explorer()
  return Snacks.picker.get({ source = "explorer" })[1]
end

local function lines(win)
  return table.concat(api.nvim_buf_get_lines(api.nvim_win_get_buf(win), 0, -1, false), "\n")
end

function BUI_ready()
  local picker = explorer()
  return picker ~= nil and not picker.closed and picker.list.win:valid()
    and api.nvim_get_current_win() == picker.list.win.win
    and api.nvim_get_mode().mode == "n"
end

function BUI_sidebar_ready()
  local picker = explorer()
  return picker ~= nil and not picker.closed and picker.list.win:valid()
end

function BUI_focus_sidebar()
  require("renorm.files").focus()
  return true
end

function BUI_list_normal()
  local picker = explorer()
  return picker ~= nil and not picker.closed
    and api.nvim_get_current_win() == picker.list.win.win
    and api.nvim_get_mode().mode == "n"
end

function BUI_current_path()
  local picker = explorer()
  local item = picker and picker:current()
  return item and item.file or ""
end

function BUI_cwd()
  local picker = explorer()
  return picker and picker:cwd() or ""
end

function BUI_visible(path)
  local picker = explorer()
  if not picker then return false end
  for item in picker:iter() do
    if item.file == path then return true end
  end
  return false
end

function BUI_result_text(path)
  local picker = explorer()
  for item in picker:iter() do
    if item.file == path then return item.text end
  end
  return ""
end

function BUI_is_dialog()
  local picker = explorer()
  if not picker then return false end
  local win = api.nvim_get_current_win()
  if win == picker.list.win.win or win == picker.input.win.win then return false end
  return api.nvim_win_get_config(win).relative == "editor"
end

function BUI_assert_dialog_above()
  local picker = explorer()
  local dialog = api.nvim_get_current_win()
  assert(dialog ~= picker.list.win.win and dialog ~= picker.input.win.win, "dialog is not focused")
  local config = api.nvim_win_get_config(dialog)
  local zindex = config.zindex or 0
  assert(config.relative == "editor" and zindex > 0, "dialog is not floating")
  assert(config.border and config.border ~= "none", "dialog border is missing")
  assert(zindex > (api.nvim_win_get_config(picker.list.win.win).zindex or 0), "dialog sits under explorer list")
  for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
    if win ~= dialog then
      assert((api.nvim_win_get_config(win).zindex or 0) < zindex,
        ("dialog z=%d is not above window %d"):format(zindex, win))
    end
  end
  local text = lines(dialog)
  assert(text:find("Move to system Trash?", 1, true), "dialog contents are missing")
  assert(text:find("Move to Trash [y]", 1, true) and text:find("Cancel [c]", 1, true),
    "dialog choices are missing")
  assert(config.row >= 0 and config.col >= 0 and config.row + config.height + 2 <= vim.o.lines
    and config.col + config.width + 2 <= vim.o.columns, "dialog is outside the editor")
  local buf = api.nvim_win_get_buf(dialog)
  assert(vim.b[buf].renorm_modal, "dialog is not marked modal")
  local mouse = vim.fn.getmousepos
  for _, key in ipairs({ "<RightMouse>", "<ScrollWheelUp>", "<MiddleMouse>" }) do
    local mapped = assert(vim.fn.maparg(key, "n", false, true).callback, "protected " .. key)
    vim.fn.getmousepos = function() return { winid = dialog } end
    assert(mapped() == key)
    vim.fn.getmousepos = function() return { winid = picker.list.win.win } end
    assert(mapped() == "<Ignore>")
  end
  vim.fn.getmousepos = mouse
  return true
end

function BUI_dialog_click(text)
  local dialog = api.nvim_get_current_win()
  local buf_lines = api.nvim_buf_get_lines(api.nvim_win_get_buf(dialog), 0, -1, false)
  local row
  for index, line in ipairs(buf_lines) do
    if line:find(text, 1, true) then row = index; break end
  end
  assert(row, "dialog option missing: " .. text)
  local pos = vim.fn.screenpos(dialog, row, 1)
  assert(pos.row > 0 and pos.col > 0, "dialog option is off screen")
  api.nvim_input_mouse("left", "press", "", 0, pos.row - 1, pos.col - 1)
  return true
end

function BUI_input_focused()
  local picker = explorer()
  return picker ~= nil and api.nvim_get_current_win() == picker.input.win.win
    and api.nvim_get_mode().mode:sub(1, 1) == "i"
end

function BUI_search_ready(text)
  local picker = explorer()
  return picker ~= nil and api.nvim_get_current_win() == picker.input.win.win
    and api.nvim_get_mode().mode:sub(1, 1) == "i"
    and picker.input:get() == text
    and picker.input.filter.pattern == text
    and picker.input.filter.meta.searching == true
end

function BUI_assert_search_text(text)
  local picker = explorer()
  assert(api.nvim_get_current_win() == picker.input.win.win, "search input is not focused")
  assert(api.nvim_get_mode().mode:sub(1, 1) == "i", "search input is not in insert mode")
  assert(picker.input:get() == text, "search text was not editable: " .. picker.input:get())
  assert(picker.input.filter.pattern == text, "search filter does not match input")
  assert(picker.input.filter.meta.searching == true, "search filter is not active")
  return true
end

function BUI_search_cleared()
  local picker = explorer()
  return picker ~= nil and not picker.closed
    and api.nvim_get_current_win() == picker.list.win.win
    and api.nvim_get_mode().mode == "n"
    and picker.input:get() == ""
    and picker.input.filter.pattern == ""
    and picker.input.filter.meta.searching ~= true
end

function BUI_assert_search_cleared()
  assert(BUI_search_cleared(), "search was not cleared or list focus/mode was not restored")
  return true
end

function BUI_all_results_directories()
  local picker = explorer()
  if not picker or picker.input.filter.meta.searching ~= true then return false end
  for item in picker:iter() do
    if not item.dir then return false end
  end
  return true
end

function BUI_filtered_search(text)
  local picker = explorer()
  local item = picker and picker:current()
  return picker ~= nil and not picker.closed
    and api.nvim_get_current_win() == picker.list.win.win
    and api.nvim_get_mode().mode == "n"
    and picker.input:get() == text
    and picker.input.filter.pattern == text
    and picker.input.filter.meta.searching == true
    and item ~= nil and item.dir == true
end

function BUI_assert_filtered_search(text)
  local picker = explorer()
  assert(BUI_filtered_search(text), "search input or filtered list was not preserved")
  for item in picker:iter() do
    assert(item.dir == true, "search result is not a directory: " .. item.file)
  end
  return true
end

function BUI_install_linux_trash()
  if uv.os_uname().sysname ~= "Linux" then return true end
  local features = require("renorm.features")
  local saved_executable = features.executable
  features.executable = function(name)
    if name == "gio" then return "gio" end
    return saved_executable(name)
  end
  local system = vim.system
  local sequence = 0
  vim.system = function(command, ...)
    if command[1] ~= "gio" or command[2] ~= "trash" then return system(command, ...) end
    local path = assert(command[4])
    local trash = vim.env.XDG_DATA_HOME .. "/Trash"
    vim.fn.mkdir(trash .. "/files", "p")
    vim.fn.mkdir(trash .. "/info", "p")
    sequence = sequence + 1
    local name = ("fixture-%d-%s"):format(sequence, vim.fs.basename(path))
    assert(uv.fs_rename(path, trash .. "/files/" .. name))
    assert(vim.fn.writefile({ "[Trash Info]", "Path=" .. vim.uri_from_fname(path):sub(8) },
      trash .. "/info/" .. name .. ".trashinfo") == 0)
    return { wait = function() return { code = 0 } end }
  end
  return true
end

function BUI_header()
  local win = explorer().list.win.win
  return api.nvim_eval_statusline(vim.wo[win].winbar, { winid = win, use_winbar = true }).str
end

local function click(button, row, col)
  for _, action in ipairs({ "press", "release" }) do
    api.nvim_input_mouse(button, action, "", 0, row - 1, col - 1)
  end
end

function BUI_toolbar_click(text)
  local header = BUI_header()
  local col = assert(header:find(text, 1, true), "Missing button " .. text)
  for row = 1, 5 do
    if vim.fn.screenstring(row, col) == text:sub(1, 1) then
      click("left", row, col)
      return true
    end
  end
  error("Toolbar not visible: " .. header)
end

function BUI_right_click(path)
  local picker = explorer()
  for item, index in picker:iter() do
    if item.file == path then
      picker.list:view(index)
      vim.cmd.redraw()
      local win = picker.list.win.win
      local pos = vim.fn.screenpos(win, api.nvim_win_get_cursor(win)[1], 1)
      click("right", pos.row, pos.col + 1)
      return true
    end
  end
  error("Missing item: " .. path)
end

function BUI_choose(label)
  assert(vim.bo.filetype == "renorm_context_menu")
  for row, line in ipairs(api.nvim_buf_get_lines(0, 0, -1, false)) do
    if line:match("^ (.-)%s+%S+$") == label then
      local pos = vim.fn.screenpos(0, row, 1)
      click("left", pos.row, pos.col + 1)
      return true
    end
  end
  error("Missing action: " .. label .. " in " .. lines(api.nvim_get_current_win()))
end

function BUI_answer(value)
  assert(vim.bo.filetype == "snacks_input")
  api.nvim_set_current_line(value)
  api.nvim_input("<CR>")
  return true
end

function BUI_selection_count()
  return #explorer():selected()
end
