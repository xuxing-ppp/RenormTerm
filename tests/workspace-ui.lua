local api, uv = vim.api, vim.uv
local function wait(description, predicate)
  assert(vim.wait(4000, predicate), description)
end

local function assert_tree_filters(picker)
  assert(picker.opts.hidden == false and picker.opts.ignored == true)
  assert(picker.opts.win.list.keys.I == "toggle_ignored" and picker.opts.win.list.keys.H == "toggle_hidden")
  assert(picker.opts.win.list.keys.i == "renorm_normal")
end

local function assert_protected(win, outside, left)
  assert(vim.b.renorm_modal)
  local mouse = vim.fn.getmousepos
  local keys = {
    "<LeftMouse>", "<LeftDrag>", "<LeftRelease>", "<RightMouse>", "<RightDrag>", "<RightRelease>",
    "<MiddleMouse>", "<MiddleDrag>", "<MiddleRelease>", "<2-LeftMouse>", "<2-LeftRelease>",
    "<3-LeftMouse>", "<3-LeftRelease>", "<4-LeftMouse>", "<4-LeftRelease>",
    "<ScrollWheelUp>", "<ScrollWheelDown>", "<ScrollWheelLeft>", "<ScrollWheelRight>",
  }
  for _, mode in ipairs({ "n", "i", "v" }) do
    for _, key in ipairs(keys) do
      if not (left == false and key == "<LeftMouse>") then
        local mapped = assert(vim.fn.maparg(key, mode, false, true).callback, mode .. " " .. key)
        vim.fn.getmousepos = function() return { winid = win } end
        assert(mapped() == key, mode .. " " .. key)
        vim.fn.getmousepos = function() return { winid = outside } end
        assert(mapped() == "<Ignore>", mode .. " " .. key)
      end
    end
  end
  vim.fn.getmousepos = mouse
end

local function answer_input(value)
  assert(vim.bo.filetype == "snacks_input")
  if value then api.nvim_buf_set_lines(0, 0, -1, false, { value }) end
  local key = value and "<CR>" or "<Esc><Esc>"
  api.nvim_feedkeys(api.nvim_replace_termcodes(key, true, false, true), "mx", false)
  wait("input prompt closed", function() return vim.bo.filetype ~= "snacks_input" end)
end

local function select_path(picker, path)
  wait("visible tree item " .. path, function()
    for item, index in picker:iter() do
      if item.file == path then
        picker.list:view(index)
        return picker:current() and picker:current().file == path
      end
    end
  end)
end

local function trash_roundtrip(picker, path)
  select_path(picker, path)
  local features = require("renorm.features")
  local saved_executable = features.executable
  features.executable = function(name)
    if name == "gio" then return "gio" end
    return saved_executable(name)
  end
  -- GIO rejects trashing files on some temporary mounts. Use the same Trash
  -- structure under this run's XDG directory to test the real undo path.
  local system = vim.system
  if uv.os_uname().sysname == "Linux" then vim.system = function(command, ...)
    if command[1] ~= "gio" or command[2] ~= "trash" then return system(command, ...) end
    assert(command[4] == path)
    local trash = vim.env.XDG_DATA_HOME .. "/Trash"
    vim.fn.mkdir(trash .. "/files", "p")
    vim.fn.mkdir(trash .. "/info", "p")
    assert(uv.fs_rename(path, trash .. "/files/fixture"))
    assert(vim.fn.writefile({ "[Trash Info]", "Path=" .. vim.uri_from_fname(path):sub(8) },
      trash .. "/info/fixture.trashinfo") == 0)
    return { wait = function() return { code = 0 } end }
  end end
  picker:action("renorm_trash")
  api.nvim_feedkeys("y", "mx", false)
  wait("item moved to Trash", function() return not uv.fs_lstat(path) end)
  vim.system = system
  picker:action("renorm_undo_delete")
  wait("item restored from Trash", function() return uv.fs_lstat(path) ~= nil end)
  features.executable = saved_executable
  select_path(picker, path)
end

local function tab_drag_feedback(terminals)
  -- Workspace startup opens the file tree asynchronously. Its window switch
  -- cancels an in-flight tab press, so settle and close it before dragging.
  local files = require("renorm.files")
  wait("initial file tree opened", function()
    local picker = Snacks.picker.get({ source = "explorer" })[1]
    return picker ~= nil and picker.list.win:valid()
  end)
  files.close_sidebar()
  wait("file tree closed before tab drag", function() return files.root_window() == nil end)
  vim.cmd.edit("drag-a.txt")
  vim.cmd.badd("drag-b.txt")
  vim.cmd.badd("drag-c.txt")
  local state = require("bufferline.state")
  local function snapshot()
    return api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true, highlights = true })
  end
  local function column(view, label)
    local first = assert(view.str:find(label, 1, true), label)
    return vim.fn.strdisplaywidth(view.str:sub(1, first - 1)) + 1
  end
  local function highlight(view, col)
    local result
    local byte = vim.fn.byteidx(view.str, col - 1)
    for _, item in ipairs(view.highlights) do
      if item.start > byte then break end
      result = item.group
    end
    return result
  end
  local baseline = snapshot()
  local entries = vim.tbl_map(function(tab) return tab.id end, state.visible_components)
  assert(#entries == 3)
  api.nvim_set_current_buf(entries[1])
  baseline = snapshot()
  local labels, starts = {}, {}
  local start = state.left_offset_size + 1
  for i, tab in ipairs(state.visible_components) do
    labels[i] = vim.fn.fnamemodify(api.nvim_buf_get_name(tab.id), ":t")
    starts[i] = start
    start = start + tab.length
  end
  local mouse = vim.fn.getmousepos
  local pos = {}
  vim.fn.getmousepos = function() return pos end
  local function point(col, row)
    pos = { screenrow = row or 1, screencol = col }
  end
  local function event(key, col, row)
    point(col, row)
    api.nvim_feedkeys(api.nvim_replace_termcodes(key, true, false, true), "mx", false)
  end
  local function begin(i)
    point(column(baseline, labels[i]))
    terminals.press(entries[i])
  end
  local function feedback(i, col, marker)
    event("<LeftDrag>", col)
    local view
    wait("tab drag feedback", function()
      view = snapshot()
      return highlight(view, column(view, labels[i])) == "RenormTabDrag"
        and (not marker or highlight(view, marker) == "RenormTabDrop")
    end)
    assert(view.width == baseline.width)
    for _, label in ipairs(labels) do assert(column(view, label) == column(baseline, label)) end
    assert(api.nvim_get_current_buf() == entries[1])
    if not marker then
      for _, item in ipairs(view.highlights) do assert(item.group ~= "RenormTabDrop") end
    end
    return view
  end

  begin(3)
  feedback(3, column(baseline, labels[3]) + 2)
  feedback(3, column(baseline, labels[1]), starts[1])
  event("<LeftRelease>", column(baseline, labels[1]), 3)
  wait("outside release clears feedback", function() return vim.deep_equal(snapshot(), baseline) end)

  begin(1)
  local middle = feedback(1, column(baseline, labels[2]), starts[3])
  assert(highlight(middle, starts[1]) == "RenormTabDragIndicator")
  feedback(1, column(baseline, labels[3]), start - 1)
  api.nvim_exec_autocmds("FocusLost", {})
  assert(vim.g.renorm_editor_focused == false)
  assert(vim.wo.winhighlight:find("WinSeparator:RenormSplitInactive", 1, true))
  api.nvim_exec_autocmds("FocusGained", {})
  assert(vim.deep_equal(snapshot(), baseline))

  local columns = vim.o.columns
  vim.o.columns = starts[3] + 6
  local narrow = snapshot()
  assert(#state.visible_components == 2 and not narrow.str:find(labels[3], 1, true))
  begin(1)
  local target_col = column(narrow, labels[2])
  event("<LeftDrag>", target_col)
  wait("drop marker uses truncation padding", function()
    local view = snapshot()
    return highlight(view, starts[3] - 1) == "RenormTabDrop"
      and column(view, labels[2]) == target_col
      and view.width == narrow.width
      and view.str:gsub(require("bufferline.config").options.indicator.icon, " ", 2)
        == narrow.str:gsub(require("bufferline.config").options.indicator.icon, " ", 1)
  end)
  api.nvim_exec_autocmds("FocusLost", {})
  api.nvim_exec_autocmds("FocusGained", {})
  assert(vim.deep_equal(snapshot(), narrow))
  vim.o.columns = columns
  -- Bufferline publishes the narrow visible set until the resize settles.
  -- Pressing a tab that is still hidden would make the drag a no-op.
  wait("full tabline restored after resize", function()
    local current = vim.tbl_map(function(tab) return tab.id end, state.visible_components)
    return vim.deep_equal(current, entries)
  end)
  snapshot()

  begin(3)
  feedback(3, column(baseline, labels[1]), starts[1])
  event("<LeftRelease>", column(baseline, labels[1]))
  wait("drop matches preview", function()
    local view = snapshot()
    return column(view, labels[3]) < column(view, labels[1])
      and highlight(view, column(view, labels[3])) ~= "RenormTabDrag"
  end)
  assert(api.nvim_get_current_buf() == entries[1])
  local moved = snapshot()
  point(column(moved, labels[3]))
  terminals.press(entries[3])
  event("<LeftDrag>", column(moved, labels[2]))
  wait("rightward drop previews the last position", function()
    local view = snapshot()
    return highlight(view, start - 1) == "RenormTabDrop"
  end)
  event("<LeftRelease>", column(moved, labels[2]))
  wait("rightward drop restores the original order", function() return vim.deep_equal(snapshot(), baseline) end)
  vim.fn.getmousepos = mouse

  local function press(keys)
    api.nvim_feedkeys(api.nvim_replace_termcodes(keys, true, false, true), "mxt", false)
  end
  local function order()
    return vim.tbl_map(function(tab)
      return vim.fn.fnamemodify(api.nvim_buf_get_name(tab.id), ":t")
    end, state.visible_components)
  end
  api.nvim_set_current_buf(entries[2])
  press(" bp")
  wait("b p moves the current tab left", function()
    return vim.deep_equal(order(), { "drag-b.txt", "drag-a.txt", "drag-c.txt" })
  end)
  api.nvim_set_current_buf(entries[1])
  press(" bn")
  wait("b n moves the current tab right", function()
    return vim.deep_equal(order(), { "drag-b.txt", "drag-c.txt", "drag-a.txt" })
  end)
  press(" bn")
  vim.wait(100)
  assert(vim.deep_equal(order(), { "drag-b.txt", "drag-c.txt", "drag-a.txt" }),
    "b n must not move the last tab past the end")
  api.nvim_set_current_buf(entries[2])
  press(" bp")
  vim.wait(100)
  assert(vim.deep_equal(order(), { "drag-b.txt", "drag-c.txt", "drag-a.txt" }),
    "b p must not move the first tab past the start")
end

local function reload_clipboard()
  vim.g.loaded_clipboard_provider = nil
  vim.cmd("runtime autoload/provider/clipboard.vim")
  vim.fn["provider#clipboard#Executable"]()
end

local function assert_visual_clipboard_mappings()
  for _, key in ipairs({ "<D-c>", "<C-S-c>" }) do
    assert(vim.fn.maparg(key, "x") ~= "", key .. " visual mapping")
    for _, mode in ipairs({ "n", "i", "t" }) do
      assert(vim.fn.maparg(key, mode) == "", key .. " must not map in " .. mode .. " mode")
    end
  end
  local original = api.nvim_get_current_buf()
  local old_clipboard = vim.g.clipboard
  local copied
  vim.g.clipboard = {
    name = "test",
    copy = {
      ["+"] = function(lines) copied = table.concat(lines, "\n") end,
      ["*"] = function() end,
    },
    paste = {
      ["+"] = function() return 0 end,
      ["*"] = function() return 0 end,
    },
  }
  reload_clipboard()
  require("renorm.clipboard").setup_mappings()
  local function check(key)
    copied = nil
    vim.cmd("enew!")
    api.nvim_buf_set_lines(0, 0, -1, false, { "abcdef" })
    vim.cmd("normal! gg0v$")
    api.nvim_feedkeys(api.nvim_replace_termcodes(key, true, false, true), "x", false)
    assert(copied == "abcdef", key .. " copies the Visual selection")
    assert(vim.deep_equal(api.nvim_buf_get_lines(0, 0, -1, false), { "abcdef" }),
      key .. " must not edit the buffer")
  end
  check("<D-c>")
  check("<C-S-c>")
  local notes = 0
  local old_notify = vim.notify
  vim.notify = function(message)
    assert(message:match("Clipboard read unavailable"), "system paste notice")
    notes = notes + 1
  end
  vim.cmd("enew!")
  api.nvim_buf_set_lines(0, 0, -1, false, { "AAA", "BBB" })
  vim.cmd("normal! gg0yy")
  local function attempt(keys, expected, label)
    notes = 0
    api.nvim_feedkeys(api.nvim_replace_termcodes(keys, true, false, true), "x", false)
    assert(vim.deep_equal(api.nvim_buf_get_lines(0, 0, -1, false), expected), label)
    assert(notes == 1, label .. " notice")
  end
  attempt('"+p', { "AAA", "BBB" }, '"+p must not paste')
  attempt('"+p', { "AAA", "BBB" }, 'repeated "+p must not paste')
  attempt('"+2p', { "AAA", "BBB" }, '"+2p must not paste')
  attempt('"+gp', { "AAA", "BBB" }, '"+gp must not paste')
  attempt('"+P', { "AAA", "BBB" }, '"+P must not paste')
  attempt('"*p', { "AAA", "BBB" }, '"*p must not paste')
  attempt('"*P', { "AAA", "BBB" }, '"*P must not paste')
  attempt('"+100p', { "AAA", "BBB" }, '"+100p must not paste')
  attempt('100"+p', { "AAA", "BBB" }, '100"+p must not paste')
  attempt('"*100gp', { "AAA", "BBB" }, '"*100gp must not paste')
  attempt('"+[p', { "AAA", "BBB" }, '"+[p must not paste')
  attempt('"+]p', { "AAA", "BBB" }, '"+]p must not paste')
  api.nvim_feedkeys("p", "x", false)
  assert(vim.deep_equal(api.nvim_buf_get_lines(0, 0, -1, false), { "AAA", "AAA", "BBB" }),
    "plain p must paste the unnamed register")
  vim.cmd("enew!")
  api.nvim_buf_set_lines(0, 0, -1, false, { "AAA", "BBB" })
  vim.cmd("normal! gg0v$")
  attempt('"+p', { "AAA", "BBB" }, 'visual "+p must not delete the selection')
  vim.cmd("normal! gg0v$")
  attempt('"+2p', { "AAA", "BBB" }, 'visual "+2p must not delete the selection')
  vim.cmd("normal! gg0v$")
  attempt('"+100p', { "AAA", "BBB" }, 'visual "+100p must not delete the selection')
  require("renorm.clipboard").setup_provider()
  reload_clipboard()
  vim.cmd("enew!")
  api.nvim_buf_set_lines(0, 0, -1, false, { "AAA", "BBB" })
  vim.cmd("normal! gg0yy")
  notes = 0
  local ok = pcall(vim.cmd, "put +")
  assert(not ok, ":put + must fail")
  assert(vim.deep_equal(api.nvim_buf_get_lines(0, 0, -1, false), { "AAA", "BBB" }),
    ":put + must not paste")
  api.nvim_feedkeys(":registers\r", "x", false)
  assert(notes == 0, ":registers must not notify")
  vim.notify = old_notify
  vim.cmd("enew!")
  api.nvim_buf_set_lines(0, 0, -1, false, { "abcdef" })
  vim.cmd("normal! gg0v$")
  api.nvim_feedkeys("c", "x", false)
  assert(vim.deep_equal(api.nvim_buf_get_lines(0, 0, -1, false), { "" }),
    "plain c must still change the selection")
  api.nvim_feedkeys(api.nvim_replace_termcodes("<Esc>", true, false, true), "x", false)
  vim.cmd("bwipeout!")
  api.nvim_win_set_buf(0, original)
  vim.g.clipboard = old_clipboard
  reload_clipboard()
end

local function native_checks(terminals)
  local function wait_for(description, predicate)
    wait(description, predicate)
  end
  -- Pure truncation helpers: exact suffix, wide characters and width.
  local truncate = require("renorm.truncate")
  assert(truncate.suffix("abcdefghij", 3) == "hij")
  assert(truncate.suffix("abcdefghij", 0) == "")
  assert(truncate.suffix("", 4) == "")
  assert(truncate.suffix("日本", 2) == "本")
  assert(truncate.suffix("日本", 1) == "")
  assert(truncate.suffix("a日本", 2) == "本")
  assert(truncate.suffix("a日本", 4) == "日本")
  assert(truncate.prefix("abcdefghij", 3) == "abc")
  assert(truncate.prefix("日本", 3) == "日")
  assert(truncate.prefix("日本", 1) == "")
  assert(truncate.file("short.typ", 13) == "short.typ")
  assert(truncate.file("abcdefghij.typ", 13) == "abcde…hij.typ")
  assert(truncate.file("abcdefghijklmnop", 13) == "abcdefgh…mnop")
  assert(truncate.file("日本語日本語.typ", 13) == "日本…語.typ")
  assert(vim.fn.strdisplaywidth(truncate.file("日本語日本語.typ", 13)) <= 13)
  local function current_terminal()
    local buf = api.nvim_get_current_buf()
    if vim.bo[buf].buflisted and vim.bo[buf].buftype == "terminal" then return buf end
  end
  local function native_count()
    local count = 0
    for _, candidate in ipairs(api.nvim_list_bufs()) do
      if vim.b[candidate].renorm_native and not vim.b[candidate].renorm_closed then
        count = count + 1
      end
    end
    return count
  end
  local function alive(buf)
    local channel = vim.bo[buf].channel
    return channel and channel > 0 and vim.fn.jobwait({ channel }, 0)[1] == -1
  end
  local function create()
    terminals.action("terminal")
    local buf
    wait_for("native terminal created", function()
      buf = current_terminal()
      return buf ~= nil
    end)
    return buf
  end
  local function output(buf, text)
    wait_for("terminal output contains " .. text, function()
      local lines = api.nvim_buf_get_lines(buf, 0, -1, false)
      -- Terminal output wraps at the pane width, so match across the joined text.
      if table.concat(lines, ""):find(text, 1, true) then return true end
      for _, line in ipairs(lines) do
        if line:find(text, 1, true) then return true end
      end
    end)
  end
  local function layout()
    local path = vim.env.RENORM_WORKSPACE_STATE .. "/layout.json"
    if vim.fn.filereadable(path) ~= 1 then return {} end
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end
  local function placeholder(id)
    local buf = vim.fn.bufnr("renorm-terminal://" .. id)
    return buf > 0 and buf or nil
  end
  local function notify_once(action)
    local notices, notify = {}, vim.notify
    vim.notify = function(message) notices[#notices + 1] = message end
    local ok, err = pcall(action)
    vim.notify = notify
    assert(ok, err)
    return notices
  end

  terminals.refresh()
  wait_for("terminal state refreshed", function() return terminals.save_layout() end)

  -- Default creation: a plain Neovim terminal tab in the project directory.
  local buf = create()
  assert(vim.bo[buf].buflisted and vim.bo[buf].buftype == "terminal")
  assert(not vim.b[buf].renorm_terminal_id and not vim.b[buf].renorm_client)
  assert(vim.b[buf].renorm_native == true)
  assert(vim.bo[buf].scrollback == 10000)
  assert(vim.bo[buf].bufhidden == "hide")
  assert(alive(buf))
  assert(native_count() == 1)
  api.nvim_chan_send(vim.bo[buf].channel, "pwd\n")
  output(buf, vim.fn.getcwd())
  api.nvim_chan_send(vim.bo[buf].channel, "printf 'renorm-root=%s\\n' \"$RENORM_ROOT\"\n")
  output(buf, "renorm-root=" .. vim.env.RENORM_ROOT)
  assert(not table.concat(api.nvim_buf_get_lines(buf, 0, -1, false), "\n")
    :find("init.bash: No such file", 1, true), "native shell did not load RenormTerm startup")

  -- Auxiliary terminals are unlisted and stay out of the tab model.
  local aux = api.nvim_create_buf(false, true)
  api.nvim_buf_call(aux, function() vim.fn.termopen({ "sleep", "5" }) end)
  assert(not vim.bo[aux].buflisted and vim.bo[aux].buftype == "terminal")
  assert(terminals.tab_label(aux) == nil)
  assert(native_count() == 1)
  api.nvim_buf_delete(aux, { force = true })

  -- Display names: manual > OSC title > stable default.
  assert(terminals.name(buf) == "Terminal")
  vim.b[buf].renorm_name = "Manual name"
  assert(terminals.name(buf) == "Manual name")
  vim.b[buf].renorm_name = nil
  vim.b[buf].term_title = "OC | RenormTerm navigation integration plan"
  assert(terminals.name(buf) == "OC | RenormTerm navigation integration plan")
  vim.b[buf].term_title = "\027bad\nname" .. string.rep("x", 120)
  local sanitized = terminals.name(buf)
  assert(not sanitized:find("[%c]") and vim.fn.strdisplaywidth(sanitized) <= 64, sanitized)
  vim.b[buf].term_title = "term://" .. vim.fn.getcwd() .. "//1:/bin/bash"
  assert(terminals.name(buf) == "Terminal")
  vim.b[buf].term_title = vim.uv.os_gethostname()
  assert(terminals.name(buf) == "Terminal")
  vim.b[buf].term_title = nil
  api.nvim_chan_send(vim.bo[buf].channel, "printf '\\033]0;Native Title\\007'\n")
  wait_for("native title from OSC", function() return terminals.name(buf) == "Native Title" end)
  vim.b[buf].renorm_name = "Manual again"
  assert(terminals.name(buf) == "Manual again")
  vim.b[buf].renorm_name = nil
  assert(terminals.name(buf) == "Native Title")

  -- Menu: shared actions, no Pin.
  terminals.menu(buf)
  wait_for("native tab menu", function() return vim.bo.filetype == "renorm_context_menu" end)
  local menu = table.concat(api.nvim_buf_get_lines(0, 0, -1, false), "\n")
  assert(menu:find("Rename", 1, true) and menu:find("History", 1, true))
  assert(menu:find("Move to Split", 1, true) and menu:find("Close", 1, true))
  assert(not menu:find("Pin", 1, true) and not menu:find("Working Directory", 1, true))
  api.nvim_feedkeys(api.nvim_replace_termcodes("<Esc>", true, false, true), "mx", false)
  wait_for("native tab menu closed", function() return vim.bo.filetype ~= "renorm_context_menu" end)
  assert(api.nvim_get_current_buf() == buf and vim.b[buf].renorm_browsing == nil)

  -- History enters native browsing without a popup.
  terminals.action("history")
  assert(vim.b[buf].renorm_browsing == true)
  assert(vim.bo.filetype ~= "renorm_history")

  -- Rename callbacks ignore a terminal that exits while the dialog is open.
  local doomed = create()
  terminals.rename(doomed)
  wait_for("rename dialog for a native terminal", function() return vim.bo.filetype == "snacks_input" end)
  terminals.close(doomed)
  wait_for("native terminal closed while its dialog was open", function()
    return not api.nvim_buf_is_valid(doomed)
  end)
  answer_input("Cannot apply")
  wait_for("rename dialog closed after the terminal vanished", function()
    return vim.bo.filetype ~= "snacks_input"
  end)
  local renamed = create()
  terminals.rename(renamed)
  wait_for("rename dialog for a live native terminal", function() return vim.bo.filetype == "snacks_input" end)
  answer_input("Renamed live")
  wait_for("live native rename applied", function() return vim.b[renamed].renorm_name == "Renamed live" end)
  vim.b[renamed].renorm_name = nil
  terminals.close(renamed)
  wait_for("renamed terminal closed", function() return not api.nvim_buf_is_valid(renamed) end)

  -- File-tree focus restores the terminal view and clears browsing so the
  -- deferred resume can return to input.
  local tree = require("renorm.files")
  if not tree.root_window() then tree.toggle("") end
  wait_for("file tree opened beside the native terminal", function() return tree.root_window() ~= nil end)
  tree.focus()
  wait_for("file tree focused", function() return tree.focused() end)
  tree.toggle("")
  wait_for("file tree closed and the native terminal focused", function()
    return tree.root_window() == nil and api.nvim_get_current_buf() == buf
  end)
  wait_for("native terminal resumed after the tree", function() return vim.b[buf].renorm_browsing == nil end)

  -- Hiding and moving keep the process.
  terminals.hide_terminal(buf)
  assert(#vim.fn.win_findbuf(buf) == 0 and alive(buf))
  terminals.click(buf)
  wait_for("hidden native terminal reopened", function() return api.nvim_get_current_buf() == buf end)
  vim.b[buf].renorm_browsing = nil
  terminals.action("tab_move")
  api.nvim_feedkeys("b", "mx", false)
  wait_for("native terminal moved to a new split", function() return #vim.fn.win_findbuf(buf) > 0 end)
  assert(alive(buf))
  assert(terminals.name(buf) == "Native Title")
  terminals.merge(true)
  wait_for("splits merged around the native terminal", function() return api.nvim_get_current_buf() == buf end)
  assert(alive(buf))

  -- Switching to a live terminal clears the explicit browsing flag.
  local file = vim.fn.fnamemodify("native-layout.txt", ":p")
  vim.fn.writefile({ "seed" }, file)
  vim.cmd.edit({ args = { file } })
  local file_buf = api.nvim_get_current_buf()
  assert(file_buf ~= buf)
  terminals.click(buf)
  wait_for("native terminal selected again", function() return api.nvim_get_current_buf() == buf end)
  assert(vim.b[buf].renorm_browsing == nil)

  -- Layout stores each temporary terminal identity and manual name, then
  -- restores a fresh shell in the same position.
  local file = vim.fn.fnamemodify("native-layout.txt", ":p")
  vim.fn.writefile({ "seed" }, file)
  vim.b[buf].renorm_name = "Persisted"
  local native_id = vim.b[buf].renorm_native_id
  local old_channel = vim.bo[buf].channel
  vim.cmd.edit({ args = { file } })
  terminals.click(buf)
  assert(terminals.save_layout())
  local saved = layout()
  local encoded = vim.json.encode(saved)
  assert(encoded:find(native_id, 1, true), encoded)
  assert(encoded:find("Persisted", 1, true), encoded)
  assert(encoded:find('"native"', 1, true), encoded)
  api.nvim_buf_delete(buf, { force = true })
  wait_for("saved native terminal removed for close emulation", function() return not api.nvim_buf_is_valid(buf) end)
  vim.fn.writefile({ vim.json.encode(saved) }, vim.env.RENORM_WORKSPACE_STATE .. "/layout.json")
  for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
    if api.nvim_win_get_config(win).relative == "" then
      api.nvim_set_current_win(win)
      break
    end
  end
  vim.cmd.enew()
  terminals.load_layout()
  local restored
  wait_for("fresh temporary shell restored in the saved layout", function()
    for _, candidate in ipairs(api.nvim_list_bufs()) do
      if vim.b[candidate].renorm_native_id == native_id and vim.bo[candidate].buftype == "terminal" then
        restored = candidate
        return alive(candidate)
      end
    end
  end)
  assert(restored and vim.bo[restored].channel ~= old_channel)
  assert(terminals.name(restored) == "Persisted")
  assert(#vim.fn.win_findbuf(restored) > 0)
  buf = restored

  -- Background temporary tabs keep their identity in tab_order without a
  -- split reference.
  terminals.hide_terminal(buf)
  assert(terminals.save_layout())
  saved = layout()
  assert(#saved.tabs == 0, vim.json.encode(saved))
  assert(vim.json.encode(saved):find(native_id, 1, true))
  local hidden
  for _, candidate in ipairs(api.nvim_list_bufs()) do
    if vim.b[candidate].renorm_native_id == native_id then hidden = candidate; break end
  end
  assert(hidden and alive(hidden))
  buf = hidden

  -- Explicit close kills the process and removes the tab once.
  terminals.close(buf)
  wait_for("native terminal closed", function() return not api.nvim_buf_is_valid(buf) end)
  assert(native_count() == 0)

  -- Natural shell exit removes a RenormTerm-created terminal tab.
  for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
    vim.w[win].snacks_layout = nil
    if api.nvim_win_get_config(win).relative == "" then
      api.nvim_set_current_win(win)
    end
  end
  vim.cmd.enew()
  buf = create()
  api.nvim_chan_send(vim.bo[buf].channel, "exit\n")
  wait_for("native terminal removed after shell exit", function() return not api.nvim_buf_is_valid(buf) end)
  assert(native_count() == 0)

  -- Raw :terminal keeps Neovim's own behavior after the process exits.
  vim.cmd.terminal({ args = { "/bin/sh" } })
  local raw = api.nvim_get_current_buf()
  wait_for("raw terminal started", function() return vim.bo[raw].buftype == "terminal" end)
  assert(not vim.b[raw].renorm_native)
  assert(terminals.name(raw) == "Terminal" or terminals.name(raw) == vim.uv.os_gethostname())
  api.nvim_chan_send(vim.bo[raw].channel, "exit\n")
  wait_for("raw terminal process exited", function() return vim.b[raw].renorm_closed == true end)
  assert(api.nvim_buf_is_valid(raw) and vim.bo[raw].buflisted)
  assert(terminals.prepare_tree_resume(api.nvim_get_current_win(), raw) == nil)
  terminals.close(raw)
  wait_for("raw terminal closed explicitly", function() return not api.nvim_buf_is_valid(raw) end)

  -- Repeated creation and cleanup.
  for _ = 1, 2 do
    buf = create()
    assert(native_count() == 1)
    terminals.close(buf)
    wait_for("repeated native close", function() return not api.nvim_buf_is_valid(buf) end)
  end
  assert(native_count() == 0)

  -- Mixed persistent and native terminals share the tab model but not state.
  local legacy, dynamic = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "cccccccccccccccccccccccccccccccc"
  vim.fn.writefile({ vim.json.encode({
    { id = legacy, name = "My Task", created = 1 },
    { id = dynamic, name = "Terminal 2", default_name = "Terminal 2", name_auto = true, created = 2 },
  }) }, vim.env.RENORM_WORKSPACE_STATE .. "/terminals.json")
  terminals.select(legacy, true)
  wait_for("persistent terminal attached", function()
    return vim.b[api.nvim_get_current_buf()].renorm_terminal_id == legacy
  end)
  local legacy_buf = api.nvim_get_current_buf()
  vim.b[legacy_buf].term_title = "Should not win"
  api.nvim_exec_autocmds("TermRequest", {
    buffer = legacy_buf, data = { sequence = "\27]0;Should not win" },
  })
  vim.wait(200)
  assert(terminals.name(legacy_buf) == "My Task")
  terminals.select(dynamic, true)
  wait_for("second persistent terminal attached", function()
    return vim.b[api.nvim_get_current_buf()].renorm_terminal_id == dynamic
  end)
  local dynamic_buf = api.nvim_get_current_buf()
  vim.b[dynamic_buf].term_title = "OC | Persistent"
  api.nvim_exec_autocmds("TermRequest", {
    buffer = dynamic_buf, data = { sequence = "\27]0;OC | Persistent" },
  })
  vim.wait(200)
  assert(terminals.name(dynamic_buf) == "OC | Persistent")

  terminals.menu(dynamic_buf)
  wait_for("persistent tab menu", function() return vim.bo.filetype == "renorm_context_menu" end)
  local persistent_menu = table.concat(api.nvim_buf_get_lines(0, 0, -1, false), "\n")
  assert(not persistent_menu:find("Pin", 1, true) and persistent_menu:find("Working Directory", 1, true))
  api.nvim_feedkeys(api.nvim_replace_termcodes("<Esc>", true, false, true), "mx", false)
  wait_for("persistent tab menu closed", function() return vim.bo.filetype ~= "renorm_context_menu" end)

  buf = create()
  assert(native_count() == 1)
  wait_for("persistent tab parked beside the native terminal", function()
    return placeholder(dynamic) ~= nil
  end)
  dynamic_buf = placeholder(dynamic)
  assert(dynamic_buf)
  assert(terminals.name(buf) ~= terminals.name(dynamic_buf))

  -- The bundled icon provider is locked and resolvable.
  local lock = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/lazy-lock.json"), "\n"))
  assert(lock["nvim-web-devicons"] and lock["nvim-web-devicons"].commit)
  local devicons = require("nvim-web-devicons")
  assert(devicons.get_icon("probe.lua", nil, { default = true }))

  -- Tab icons are enabled by default and remain a persisted setting.
  local settings = require("renorm.settings")
  local function stored()
    local ok, value = pcall(function()
      return vim.json.decode(table.concat(vim.fn.readfile(settings.path()), "\n"))
    end)
    return ok and value or {}
  end
  assert(vim.g.renorm_tab_icons == true)
  assert(settings.set(false))
  assert(stored().tab_icons == false)
  assert(not (vim.g.renorm_tab_icons == true or vim.g.renorm_tab_icons == 1))
  assert(settings.set(true))
  assert(vim.g.renorm_tab_icons == true)
  assert(stored().tab_icons == nil)
  settings.command({ args = "" })
  assert(not (vim.g.renorm_tab_icons == true or vim.g.renorm_tab_icons == 1))
  assert(stored().tab_icons == false)
  settings.command({ args = "on" })
  assert(vim.g.renorm_tab_icons == true)
  assert(stored().tab_icons == nil)

  -- Text fallback remains available and terminal tabs are distinguishable.
  vim.g.renorm_tab_icons = false
  assert(terminals.tab_label(buf) == terminals.name(buf))
  assert(terminals.tab_label(dynamic_buf):sub(1, 4) == "[P] ")
  assert(not terminals.name(dynamic_buf):find("[P]", 1, true))
  assert(terminals.tab_icon({ type = "" }) == "")
  assert(terminals.tab_icon({ type = "terminal" }) == "")

  -- Icon mode reserves exactly one type icon, including for hidden tabs.
  vim.g.renorm_tab_icons = true
  local native_icon = terminals.tab_label(buf)
  assert(native_icon:sub(1, #"\u{f120} ") == "\u{f120} ", native_icon)
  local persistent_icon = terminals.tab_label(dynamic_buf)
  assert(persistent_icon:sub(1, #"\u{f233} ") == "\u{f233} ", persistent_icon)
  assert(not persistent_icon:find("[P]", 1, true))
  assert(terminals.tab_icon({ type = "terminal" }) == "")
  assert(terminals.tab_icon({ bufnr = buf }) == "")
  assert(terminals.tab_icon({ bufnr = dynamic_buf }) == "")
  assert(terminals.tab_icon({ path = "renorm-terminal://" .. dynamic, type = "nofile" }) == "")
  terminals.hide_terminal(dynamic_buf)
  assert(terminals.tab_icon({ bufnr = dynamic_buf }) == "")
  assert(terminals.tab_icon({ path = "renorm-terminal://" .. dynamic, type = "nofile" }) == "")
  vim.cmd.redrawtabline()
  local rendered = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).str
  assert(rendered:find("\u{f233} ", 1, true), rendered)

  -- Long titles do not hide type icons or truncation.
  local long_title = "OC | Navigation integration with a very long plan title"
  vim.b[dynamic_buf].term_title = long_title
  api.nvim_exec_autocmds("TermRequest", {
    buffer = dynamic_buf, data = { sequence = "\27]0;" .. long_title },
  })
  vim.fn.writefile({ vim.json.encode({
    { id = legacy, name = "My Task", created = 1 },
    { id = dynamic, name = "Terminal 2", default_name = "Terminal 2", name_auto = true, created = 2 },
  }) }, vim.env.RENORM_WORKSPACE_STATE .. "/terminals.json")
  terminals.refresh()
  wait_for("persistent terminal refreshed", function()
    return terminals.name(dynamic_buf) ~= nil
  end)
  vim.g.renorm_tab_icons = true
  local fitted = terminals.tab_label(dynamic_buf)
  assert(fitted:sub(1, #"\u{f233} ") == "\u{f233} ", fitted)
  assert(fitted:find("…", 1, true) and vim.fn.strdisplaywidth(fitted) <= 60, fitted)
  -- Rename prompts show the stored name, never presentation markers.
  legacy_buf = placeholder(legacy)
  assert(legacy_buf)
  terminals.rename(legacy_buf)
  wait_for("rename dialog for the persistent terminal", function()
    return vim.bo.filetype == "snacks_input"
  end)
  local rename_value = api.nvim_buf_get_lines(0, 0, 1, false)[1]
  assert(rename_value == "My Task", rename_value)
  answer_input(nil)

  -- Files use the bundled provider's icon ahead of the fitted name.
  local icon_path = vim.fn.fnamemodify("icon-check.lua", ":p")
  vim.cmd.badd({ args = { icon_path } })
  local icon_file_buf = vim.fn.bufnr(icon_path)
  vim.cmd.redrawtabline()
  rendered = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).str
  local file_icon = devicons.get_icon("icon-check.lua", nil, { default = true })
  assert(file_icon and rendered:find(file_icon, 1, true), rendered)
  api.nvim_buf_delete(icon_file_buf, { force = true })
  vim.g.renorm_tab_icons = nil

  -- Files keep their clean text name unless an icon provider is enabled.
  vim.cmd.edit({ args = { file } })
  local tab_file = api.nvim_get_current_buf()
  assert(terminals.tab_label(tab_file) == "native-layout.txt")
  assert(terminals.tab_icon({ type = "", directory = true }) == "")
  terminals.close(tab_file)
  wait_for("file tab closed after presentation checks", function()
    return not vim.bo[tab_file].buflisted
  end)

  terminals.select(dynamic, true)
  wait_for("persistent terminal reattached for history", function()
    return vim.b[api.nvim_get_current_buf()].renorm_terminal_id == dynamic
  end)
  dynamic_buf = api.nvim_get_current_buf()
  terminals.action("history")
  wait_for("persistent history uses the existing viewer", function()
    return vim.bo.filetype == "renorm_history"
  end)
  vim.api.nvim_feedkeys("q", "mx", false)
  wait_for("persistent history closed", function() return vim.bo.filetype ~= "renorm_history" end)

  -- The layout keeps both the persistent and temporary terminal references.
  assert(terminals.save_layout())
  saved = layout()
  local mixed = vim.json.encode(saved)
  assert(mixed:find(dynamic, 1, true))
  assert(mixed:find(vim.b[buf].renorm_native_id, 1, true))
  assert(not mixed:find("term://", 1, true))
  for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
    if api.nvim_win_get_config(win).relative == "" then
      api.nvim_set_current_win(win)
      break
    end
  end
  vim.cmd.enew()
  terminals.load_layout()
  local restored_persistent
  wait_for("persistent terminal restored", function()
    for _, candidate in ipairs(api.nvim_list_bufs()) do
      if vim.b[candidate].renorm_terminal_id == dynamic then
        restored_persistent = candidate
        return true
      end
    end
  end)
  dynamic_buf = restored_persistent
  local restored_name = terminals.name(dynamic_buf)
  assert(restored_name:find("OC | Navigation integration", 1, true), restored_name)
  assert(alive(buf))
  terminals.close(buf)
  wait_for("native terminal closed after the mixed check", function()
    return not api.nvim_buf_is_valid(buf)
  end)
  terminals.close(dynamic_buf)
  wait_for("persistent fixture closed", function() return terminals.name(dynamic_buf) == nil end)
  vim.fn.delete(file)
  vim.fn.writefile({ "[]" }, vim.env.RENORM_WORKSPACE_STATE .. "/terminals.json")

  -- Truncation: file middles keep the extension, the active tab gets room,
  -- and terminal metadata survives a narrow bar.
  local trunc_names = { "short.txt", "refined_villain_gradient_flow.typ",
    "another_extremely_long_descriptive_name_for_testing.typ", "日本語のとても長いファイル名.typ" }
  for _, name in ipairs(trunc_names) do
    vim.fn.writefile({ "x" }, name)
    vim.cmd.badd({ args = { vim.fn.fnamemodify(name, ":p") } })
  end
  local file_bufs = {}
  for index, name in ipairs(trunc_names) do
    file_bufs[index] = vim.fn.bufnr(vim.fn.fnamemodify(name, ":p"))
    assert(file_bufs[index] > 0, name)
  end
  local columns = vim.o.columns
  vim.o.columns = 80
  local short, long_a, long_b, wide = file_bufs[1], file_bufs[2], file_bufs[3], file_bufs[4]
  assert(terminals.tab_label(short) == "short.txt")
  api.nvim_set_current_buf(long_a)
  local active_first = terminals.tab_label(long_a)
  local inactive_first = terminals.tab_label(long_b)
  assert(active_first:find("…", 1, true) and vim.endswith(active_first, ".typ"), active_first)
  assert(inactive_first:find("…", 1, true) and vim.endswith(inactive_first, ".typ"), inactive_first)
  local function retained(label)
    return label:match("…([^.]*)%.[%w]+$")
  end
  local first_tail = retained(active_first)
  assert(first_tail and first_tail ~= ""
    and vim.endswith("refined_villain_gradient_flow", first_tail), active_first)
  local second_tail = retained(inactive_first)
  assert(second_tail and second_tail ~= ""
    and vim.endswith("another_extremely_long_descriptive_name_for_testing", second_tail), inactive_first)
  assert(active_first:sub(1, 7) == "refined", active_first)
  assert(vim.fn.strdisplaywidth(active_first) > vim.fn.strdisplaywidth(inactive_first))
  assert(vim.fn.strdisplaywidth(active_first) <= 60)
  api.nvim_set_current_buf(long_b)
  assert(vim.fn.strdisplaywidth(terminals.tab_label(long_b)) == vim.fn.strdisplaywidth(active_first))
  assert(vim.fn.strdisplaywidth(terminals.tab_label(long_a)) == vim.fn.strdisplaywidth(inactive_first))
  local wide_label = terminals.tab_label(wide)
  assert(wide_label:find("…", 1, true) and vim.endswith(wide_label, ".typ"), wide_label)
  local wide_tail = retained(wide_label)
  assert(wide_tail and wide_tail ~= ""
    and vim.endswith("日本語のとても長いファイル名", wide_tail), wide_label)
  assert(vim.fn.strdisplaywidth(wide_label) <= 18, wide_label)
  assert(vim.fn.strchars(wide_label) < vim.fn.strchars(trunc_names[4]))
  vim.cmd.redrawtabline()
  local narrow = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).str
  assert(narrow:find(terminals.tab_label(long_b), 1, true), narrow)
  vim.o.columns = 14
  assert(type(terminals.tab_label(long_a)) == "string")
  vim.cmd.redrawtabline()
  assert(api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).str ~= "")
  vim.o.columns = columns
  for _, name in ipairs(trunc_names) do
    vim.fn.delete(name)
    local stale = vim.fn.bufnr(vim.fn.fnamemodify(name, ":p"))
    if stale > 0 then api.nvim_buf_delete(stale, { force = true }) end
  end

  -- Duplicate basenames stay distinguishable from their real paths, while
  -- Bufferline's fitted-name prefixes stay off so terminals are not treated
  -- as paths and truncation cannot add unrelated ancestor segments.
  vim.o.columns = 80
  for _, directory in ipairs({ "a", "b" }) do
    vim.fn.mkdir(directory, "p")
    vim.fn.writefile({ "x" }, directory .. "/main.py")
    vim.cmd.badd({ args = { vim.fn.fnamemodify(directory .. "/main.py", ":p") } })
  end
  local first = vim.fn.bufnr(vim.fn.fnamemodify("a/main.py", ":p"))
  local second = vim.fn.bufnr(vim.fn.fnamemodify("b/main.py", ":p"))
  assert(first > 0 and second > 0)
  assert(terminals.tab_label(first) == "a/main.py", terminals.tab_label(first))
  assert(terminals.tab_label(second) == "b/main.py", terminals.tab_label(second))
  vim.cmd.redrawtabline()
  local view = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true, highlights = true })
  assert(view.str:find("a/main.py", 1, true) and view.str:find("b/main.py", 1, true), view.str)
  for _, item in ipairs(view.highlights) do
    assert(item.group ~= "BufferLineDuplicate", "duplicate file labels use the path prefix")
  end

  local first_term = create()
  local second_term = create()
  vim.b[first_term].renorm_name = "Same"
  vim.b[second_term].renorm_name = "Same"
  assert(terminals.tab_label(first_term) == "Same")
  assert(terminals.tab_label(second_term) == "Same")
  vim.cmd.redrawtabline()
  view = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true, highlights = true })
  assert(select(2, view.str:gsub("Same", "")) == 2, view.str)
  for _, item in ipairs(view.highlights) do
    assert(item.group ~= "BufferLineDuplicate", "terminal titles were treated as paths")
  end
  terminals.close(first_term)
  terminals.close(second_term)
  wait_for("duplicate-name terminals closed", function()
    return not api.nvim_buf_is_valid(first_term) and not api.nvim_buf_is_valid(second_term)
  end)
  vim.fn.delete("a", "rf")
  vim.fn.delete("b", "rf")
end

-- Confirmed quit paths run in their own process so qa can actually exit.
local function native_quit_check(terminals, mode)
  local function create()
    terminals.action("terminal")
    local buf
    wait("native terminal created", function()
      buf = api.nvim_get_current_buf()
      return vim.bo[buf].buftype == "terminal"
    end)
    return buf
  end
  terminals.refresh()
  wait("terminal state refreshed", function() return terminals.save_layout() end)
  create()
  local options = { modified = terminals.modified(), discard = true }
  assert(terminals.quit(vim.json.encode(options)) == 1)
  vim.wait(5000, function() return false end)
  io.stderr:write("confirmed quit did not exit the editor\n")
  vim.cmd.cquit()
end

local function file_tab_checks(terminals)
  local files = require("renorm.files")
  local file_tabs = require("renorm.file_tabs")
  local settings = require("renorm.settings")
  local root = vim.fn.getcwd()
  local function write(name, lines)
    local path = root .. "/" .. name
    vim.fn.writefile(lines or { "line" }, path)
    return path
  end
  local function open(path)
    local win = terminals.editor_window()
    assert(win)
    api.nvim_set_current_win(win)
    files.open_file(path, function()
      vim.cmd.edit({ args = { path }, magic = { file = false } })
    end)
  end
  local function temporary(buf)
    return buf and file_tabs.temporary(buf)
  end
  local function one_temporary()
    local found
    for _, buf in ipairs(api.nvim_list_bufs()) do
      if temporary(buf) then
        assert(not found, "more than one temporary file tab")
        found = buf
      end
    end
    return found
  end
  local function rendered()
    vim.cmd.redrawtabline()
    return api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).str
  end
  local function tab_span(id)
    local line = terminals.tabline()
    local click = ("%%%d@v:lua.___bufferline_private.handle_click@"):format(id)
    local first = assert(line:find(click, 1, true))
    local last = first
    local scan = first + #click
    while true do
      local found = line:find(click, scan, true)
      if not found then break end
      last, scan = found, found + #click
    end
    return line:sub(first, last + #click - 1)
  end
  local function component(id)
    local state = require("bufferline.state")
    local first = state.left_offset_size + 1
    for _, item in ipairs(state.visible_components) do
      if item.id == id then return first, item.length end
      first = first + item.length
    end
  end

  settings.set_file_tabs("preview")
  local a, b, c, d = write("a-tab.txt"), write("b-tab.txt"), write("c-tab.txt"), write("d-tab.txt")
  open(a)
  local buf_a = api.nvim_get_current_buf()
  assert(buf_a > 0 and temporary(buf_a) and one_temporary() == buf_a)
  vim.cmd.redrawtabline()
  local view = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true, highlights = true })
  local label = terminals.tab_label(buf_a)
  local column = assert(view.str:find(label, 1, true))
  local byte = vim.fn.byteidx(view.str, column - 1)
  local group
  for _, item in ipairs(view.highlights) do
    if item.start > byte then break end
    group = item.group
  end
  assert(group and vim.api.nvim_get_hl(0, { name = group }).italic, "temporary title is not italic")
  assert(view.str:find("◇", 1, true), "temporary title has no status indicator")
  local columns = vim.o.columns
  vim.o.columns = 48
  assert(rendered():find("◇", 1, true), "temporary indicator missing in a narrow tab bar")
  vim.o.columns = columns
  rendered()
  local first_a = component(buf_a)
  assert(first_a)
  local order_a = vim.fn.index(vim.tbl_map(function(tab) return tab.id end,
    require("bufferline.state").visible_components), buf_a)
  local cancelled
  local preview_stub = { cancel_pending_for_path = function(path) cancelled = path end }
  local saved_preview = package.loaded["renorm.preview"]
  package.loaded["renorm.preview"] = preview_stub
  open(b)
  package.loaded["renorm.preview"] = saved_preview
  assert(cancelled == a, "temporary source replacement did not cancel its pending preview")
  local buf_b = api.nvim_get_current_buf()
  assert(buf_b ~= buf_a and temporary(buf_b) and one_temporary() == buf_b)
  assert(not api.nvim_buf_is_valid(buf_a), "temporary predecessor was kept")
  local order_b = vim.fn.index(vim.tbl_map(function(tab) return tab.id end,
    require("bufferline.state").visible_components), buf_b)
  assert(order_a == order_b, "temporary tab position changed")

  -- An existing permanent tab and an existing temporary tab keep their state.
  api.nvim_set_current_win(terminals.editor_window())
  vim.cmd.edit({ args = { c }, magic = { file = false } })
  local buf_c = api.nvim_get_current_buf()
  assert(not temporary(buf_c))
  open(b)
  assert(temporary(buf_b))
  open(c)
  assert(api.nvim_get_current_buf() == buf_c and not temporary(buf_c))
  assert(temporary(buf_b), "opening a permanent tab changed the temporary tab")

  -- Modification promotes irreversibly.
  api.nvim_set_current_win(terminals.editor_window())
  vim.cmd.edit({ args = { a }, magic = { file = false } })
  local modified = api.nvim_get_current_buf()
  api.nvim_buf_set_lines(modified, 0, -1, false, { "changed" })
  assert(not temporary(modified), "modification did not promote")
  vim.cmd.undo()
  assert(not temporary(modified), "undo restored temporary status")

  -- Keep Tab menu.
  open(b)
  local buf_keep = api.nvim_get_current_buf()
  assert(temporary(buf_keep))
  local menu = require("renorm.menu")
  local menu_open, keep = menu.open, nil
  menu.open = function(entries)
    for _, entry in ipairs(entries) do
      if entry.label == "Keep Tab" then keep = entry.run end
    end
  end
  terminals.menu(buf_keep)
  wait("Keep Tab menu", function() return keep ~= nil end)
  menu.open = menu_open
  keep()
  assert(not temporary(buf_keep))
  assert(not rendered():find("◇", 1, true), "promotion left the temporary indicator")

  -- Double-click promotes a completed click pair; a drag does not.
  local click_path = write("click-tab.txt")
  open(click_path)
  local click_buf = api.nvim_get_current_buf()
  assert(temporary(click_buf), "precondition: click target was not temporary")
  local start, length = component(click_buf)
  local mouse = vim.fn.getmousepos
  local pos = {}
  vim.fn.getmousepos = function() return pos end
  local function release()
    api.nvim_feedkeys(api.nvim_replace_termcodes("<LeftRelease>", true, false, true), "mx", false)
  end
  local function click()
    pos = { screenrow = 1, screencol = start + math.floor(length / 2) }
    terminals.press(click_buf)
    release()
    vim.wait(50)
  end
  click()
  click()
  assert(not temporary(click_buf), "double-click did not promote")
  local drag_path = write("drag-tab.txt")
  open(drag_path)
  local drag_buf = api.nvim_get_current_buf()
  assert(temporary(drag_buf), "precondition: drag target was not temporary")
  local drag_start, drag_length = component(drag_buf)
  pos = { screenrow = 1, screencol = drag_start + 1 }
  terminals.press(drag_buf)
  pos = { screenrow = 2, screencol = drag_start + 3 }
  api.nvim_feedkeys(api.nvim_replace_termcodes("<LeftDrag>", true, false, true), "mx", false)
  release()
  vim.wait(100)
  vim.fn.getmousepos = mouse
  assert(temporary(drag_buf), "drag promoted a temporary tab")

  -- A hidden temporary buffer is still replaced throughout the workspace.
  api.nvim_set_current_win(terminals.editor_window())
  vim.cmd.only()
  local hidden_path = write("hidden-tab.txt")
  local hidden_next = write("hidden-next.txt")
  open(hidden_path)
  local hidden = api.nvim_get_current_buf()
  local hidden_win = terminals.editor_window()
  api.nvim_win_set_buf(hidden_win, require("renorm.welcome").empty())
  assert(temporary(hidden) and #vim.fn.win_findbuf(hidden) == 0)
  open(hidden_next)
  assert(not api.nvim_buf_is_valid(hidden) and temporary(api.nvim_get_current_buf()))

  -- Replacement across two splits preserves the layout and both views.
  vim.cmd.only()
  local split_path = write("split-tab.txt")
  local split_next = write("split-next.txt")
  open(split_path)
  local split_buf = api.nvim_get_current_buf()
  local win = terminals.split("right")
  assert(win)
  api.nvim_win_set_buf(win, split_buf)
  wait("temporary shown in two splits", function() return #vim.fn.win_findbuf(split_buf) == 2 end)
  local layout = string.gsub(vim.inspect(vim.fn.winlayout()), "%s+", "")
  open(split_next)
  local replacement = api.nvim_get_current_buf()
  wait("temporary replaced in both splits", function()
    return #vim.fn.win_findbuf(replacement) == 2 and not api.nvim_buf_is_valid(split_buf)
  end)
  assert(string.gsub(vim.inspect(vim.fn.winlayout()), "%s+", "") == layout)

  -- Modified tab is never discarded; failed opens keep the old temporary tab.
  vim.cmd.only()
  local protected_path = write("protected-tab.txt")
  open(protected_path)
  local protected = api.nvim_get_current_buf()
  assert(temporary(protected), "precondition: fresh file was not temporary")
  api.nvim_buf_set_lines(protected, 0, -1, false, { "modified" })
  assert(vim.wait(500, function() return not temporary(protected) end),
    "precondition: modified preview was promoted")
  local modified_bar = rendered()
  assert(modified_bar:find("●", 1, true) and not modified_bar:find("◇", 1, true),
    "modified tab status is incorrect")
  assert(terminals.tabline():find(("%%%d@v:lua.___bufferline_private.handle_close@"):format(protected), 1, true),
    "modified tab lost its close control")
  vim.b[protected].renorm_preview = true
  local after_modified = write("after-modified-tab.txt")
  open(after_modified)
  assert(api.nvim_buf_is_valid(protected) and temporary(protected) == false)

  vim.cmd.only()
  local status_tab = write("status-tab.txt")
  api.nvim_set_current_win(terminals.editor_window())
  vim.cmd.edit({ args = { status_tab }, magic = { file = false } })
  api.nvim_buf_set_lines(0, 0, -1, false, { "changed" })
  wait("permanent modified tab", function()
    return rendered():find("●", 1, true) ~= nil
  end)
  local status_buf = api.nvim_get_current_buf()
  assert(tab_span(status_buf):find("●", 1, true), "modified tab status is missing")
  vim.cmd.write()
  wait("saved tab cleared its modified indicator", function()
    return tab_span(status_buf):find("●", 1, true) == nil
  end)

  vim.cmd.only()
  local failed_path = write("failed-tab.txt")
  open(failed_path)
  local failed_old = api.nvim_get_current_buf()
  local unreadable = write("unreadable-tab.txt")
  vim.uv.fs_chmod(unreadable, 0)
  if vim.uv.getuid() ~= 0 then
    open(unreadable)
    assert(api.nvim_buf_is_valid(failed_old) and temporary(failed_old), "failed open dropped the preview")
  end
  vim.uv.fs_chmod(unreadable, 420)

  -- A new buffer that already carries edits is never marked temporary.
  vim.cmd.only()
  local modified_old_path = write("modified-old-tab.txt")
  local modified_new_path = write("modified-new-tab.txt")
  open(modified_old_path)
  local modified_old = api.nvim_get_current_buf()
  assert(temporary(modified_old), "precondition: old tab was not temporary")
  file_tabs.open(modified_new_path, function()
    vim.cmd.edit({ args = { modified_new_path }, magic = { file = false } })
    api.nvim_buf_set_lines(api.nvim_get_current_buf(), 0, -1, false, { "already edited" })
  end)
  local modified_new = api.nvim_get_current_buf()
  assert(not temporary(modified_new), "a modified new buffer was marked temporary")
  assert(temporary(modified_old), "a modified new buffer disturbed the old preview")
  api.nvim_buf_delete(modified_new, { force = true })

  -- A failed open that leaves no requested buffer is not marked temporary.
  vim.cmd.only()
  file_tabs.promote_all()
  local untouched = api.nvim_get_current_buf()
  local never_path = root .. "/never-opened-tab.txt"
  vim.fn.delete(never_path)
  file_tabs.open(never_path, function() end)
  assert(api.nvim_get_current_buf() == untouched and not temporary(untouched),
    "a failed open was marked temporary")

  -- :bd unlists the buffer object; its marker must not survive.
  vim.cmd.only()
  local bd_path = write("bd-tab.txt")
  open(bd_path)
  local bd_buf = api.nvim_get_current_buf()
  assert(temporary(bd_buf), "precondition: :bd target was not temporary")
  vim.cmd.bdelete({ args = { bd_buf }, bang = false })
  assert(not file_tabs.temporary(bd_buf), "temporary marker survived :bd")
  if api.nvim_buf_is_valid(bd_buf) then
    assert(vim.b[bd_buf].renorm_preview == nil, "temporary variable survived :bd")
  end

  -- If deletion fails, both tabs stay in the membership and ordering lists.
  vim.cmd.only()
  local stale_old_path = write("delete-fail-old-tab.txt")
  local stale_new_path = write("delete-fail-new-tab.txt")
  open(stale_old_path)
  local stale_old = api.nvim_get_current_buf()
  local saved_delete = api.nvim_buf_delete
  api.nvim_buf_delete = function() error("simulated deletion failure") end
  local replaced, replace_error = pcall(open, stale_new_path)
  api.nvim_buf_delete = saved_delete
  assert(replaced, replace_error)
  local stale_new = api.nvim_get_current_buf()
  assert(stale_new ~= stale_old and api.nvim_buf_is_valid(stale_old),
    "a failed deletion dropped the old tab")
  assert(not temporary(stale_old) and not temporary(stale_new),
    "a failed deletion left a temporary marker")
  assert(terminals.save_layout())
  local recovered = vim.json.decode(table.concat(vim.fn.readfile(
    vim.env.RENORM_WORKSPACE_STATE .. "/layout.json"), "\n"))
  local ordered = {}
  for _, ref in ipairs(recovered.tab_order or {}) do
    if ref.file then ordered[ref.file] = true end
  end
  assert(ordered[stale_old_path] and ordered[stale_new_path],
    "a failed deletion lost a tab from the ordering")
  api.nvim_buf_delete(stale_old, { force = true })
  api.nvim_buf_delete(stale_new, { force = true })

  -- Internal split zoom is visible only while active, reserves its width,
  -- and leaves both Bufferline overflow markers intact.
  vim.cmd.only()
  local zoom_a = write("zoom-a.txt")
  open(zoom_a)
  local zoom_win = terminals.editor_window()
  api.nvim_set_current_win(zoom_win)
  local zoom_split = terminals.split("right")
  assert(zoom_split)
  local extra_bufs = {}
  for index = 1, 12 do
    local name = write("zoom-tab-" .. index .. ".txt")
    vim.cmd.badd({ args = { name } })
    extra_bufs[index] = vim.fn.bufnr(name)
    vim.fn.delete(name)
  end
  api.nvim_set_current_buf(extra_bufs[10])
  local columns = vim.o.columns
  vim.o.columns = 60
  local keys = require("renorm.keys")
  keys.run("zoom_local")
  local bar = terminals.tabline()
  assert(bar:find("Split Zoom · lz", 1, true), "split zoom indicator missing")
  local options = require("bufferline.config").options
  assert(bar:find(options.left_trunc_marker, 1, true), "left overflow counter missing")
  assert(bar:find(options.right_trunc_marker, 1, true), "right overflow counter missing")
  local width = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).width
  assert(width <= 60, "tabline exceeds the terminal width: " .. width)
  keys.run("zoom_local")
  assert(not terminals.tabline():find("Split Zoom · lz", 1, true), "split zoom indicator remained")
  vim.o.columns = columns
  for _, buf in ipairs(extra_bufs) do
    if api.nvim_buf_is_valid(buf) then api.nvim_buf_delete(buf, { force = true }) end
  end

  -- Directional split resize uses native separators/statuslines and does not
  -- leak the transient keys into normal mappings.
  vim.cmd.only()
  local resize_a = write("resize-a.txt")
  open(resize_a)
  local win_a = terminals.editor_window()
  api.nvim_set_current_win(win_a)
  local win_b = assert(terminals.split("right"))
  local function width(win) return api.nvim_win_get_width(win) end
  local function height(win) return api.nvim_win_get_height(win) end
  local function feed(keys)
    -- "t" marks the input as typed, so on_key sees the pre-mapping key.
    api.nvim_feedkeys(api.nvim_replace_termcodes(keys, true, false, true), "mxt", false)
  end
  local function active_resize()
    return terminals.tabline():find("Split Resize", 1, true) ~= nil
  end
  api.nvim_set_current_win(win_a)
  terminals.action("resize_split")
  assert(active_resize(), "split resize indicator missing")
  terminals.action("resize_split")
  assert(active_resize(), "repeated entry lost split resize")
  assert(terminals.tabline():find("hjkl/HJKL", 1, true), "split resize keys missing")
  local before = width(win_a)
  local mapped = 0
  vim.keymap.set("n", "l", function() mapped = mapped + 1 end, { buffer = 0 })
  feed("l")
  wait("rightward split resize", function() return width(win_a) > before end)
  assert(mapped == 0, "a buffer-local mapping ran during split resize")
  assert(vim.fn.maparg("l", "n", false, true).callback, "buffer-local mapping was removed")
  pcall(vim.keymap.del, "n", "l", { buffer = 0 })
  before = width(win_a)
  feed("L")
  wait("leftward split shrink", function() return width(win_a) < before end)
  feed("i")
  assert(active_resize(), "a non-resize key leaked out of split resize")
  assert(not vim.bo.modified and vim.fn.mode() == "n", "split resize leaked an edit")
  local retained = width(win_a)
  feed("q")
  wait("q closed split resize", function() return not active_resize() end)
  assert(width(win_a) == retained, "q discarded the adjusted split size")
  api.nvim_set_current_win(win_b)
  terminals.action("resize_split")
  before = width(win_b)
  feed("h")
  wait("left split boundary resize", function() return width(win_b) > before end)
  before = width(win_b)
  feed("l")
  vim.wait(80)
  assert(width(win_b) == before, "outer screen edge moved the split")
  feed("<Esc>")
  wait("split resize closed", function() return not active_resize() end)
  -- Height resizing on a nested vertical split.
  api.nvim_set_current_win(win_a)
  local win_c = assert(terminals.split("below"))
  api.nvim_set_current_win(win_a)
  terminals.action("resize_split")
  before = height(win_a)
  feed("j")
  wait("downward split resize", function() return height(win_a) > before end)
  feed("<Esc>")
  wait("height resize closed", function() return not active_resize() end)
  api.nvim_set_current_win(win_c)
  terminals.action("resize_split")
  mapped = 0
  vim.keymap.set("n", "K", function() mapped = mapped + 1 end)
  before = height(win_c)
  feed("K")
  wait("uppercase K resized the upper boundary", function() return height(win_c) < before end)
  assert(mapped == 0, "an uppercase K mapping ran during split resize")
  assert(vim.fn.maparg("K", "n", false, true).callback, "uppercase K mapping was removed")
  pcall(vim.keymap.del, "n", "K")
  before = height(win_c)
  feed("k")
  wait("uppercase boundary expanded", function() return height(win_c) > before end)
  feed("<Esc>")
  wait("vertical resize closed", function() return not active_resize() end)
  api.nvim_set_current_win(win_b)
  terminals.action("resize_split")
  assert(active_resize())
  api.nvim_set_current_win(win_a)
  wait("focus change leaves split resize", function() return not active_resize() end)
  api.nvim_set_current_win(win_c)
  terminals.action("resize_split")
  local cmdheight = vim.o.cmdheight
  local heights = { height(win_a), height(win_c) }
  local right_width = width(win_b)
  local function assert_bottom_geometry()
    assert(vim.o.cmdheight == cmdheight, "bottom edge changed the command-line height")
    assert(height(win_a) == heights[1] and height(win_c) == heights[2],
      "bottom edge changed unrelated window heights")
    assert(width(win_b) == right_width, "bottom edge changed unrelated geometry")
  end
  feed("j")
  vim.wait(80)
  assert_bottom_geometry()
  feed("J")
  vim.wait(80)
  assert_bottom_geometry()
  feed("<Esc>")
  wait("bottom edge resize closed", function() return not active_resize() end)
  -- Narrow terminals use the short indicator.
  local columns_before = vim.o.columns
  vim.o.columns = 60
  api.nvim_set_current_win(win_a)
  terminals.action("resize_split")
  assert(terminals.tabline():find("Split Resize · q/Esc", 1, true), "short resize indicator missing")
  assert(not terminals.tabline():find("hjkl/HJKL", 1, true), "full resize hint kept on a narrow bar")
  local tab_width = api.nvim_eval_statusline(vim.o.tabline, { use_tabline = true }).width
  assert(tab_width <= 60, "resize indicator exceeds the terminal width: " .. tab_width)
  feed("<Esc>")
  vim.o.columns = columns_before
  wait("narrow resize closed", function() return not active_resize() end)
  -- Split Zoom refuses split resize.
  terminals.action("zoom_local")
  local notices = {}
  local notify, notify_options = vim.notify, vim.notify_opts
  vim.notify = function(message) notices[#notices + 1] = message end
  terminals.action("resize_split")
  vim.notify = notify
  assert(not active_resize(), "split resize entered while split zoom was active")
  assert(#notices > 0 and notices[#notices]:find("Split Zoom", 1, true), "missing split zoom refusal")
  terminals.action("zoom_local")
  for _, win in ipairs({ win_b, win_c }) do
    if api.nvim_win_is_valid(win) then pcall(api.nvim_win_close, win, true) end
  end
  vim.cmd.only()

  -- The visible file tree is a layout-resizable boundary, both from the tree
  -- and from the adjacent editor split.
  local files = require("renorm.files")
  files.toggle("")
  wait("file tree opened", function() return files.root_window() ~= nil end)
  local tree_win = files.root_window()
  files.focus()
  terminals.action("resize_split")
  assert(active_resize(), "the file tree could not enter split resize")
  local tree_width = width(tree_win)
  feed("l")
  wait("file tree expanded", function() return width(tree_win) > tree_width end)
  tree_width = width(tree_win)
  feed("L")
  wait("file tree shrank", function() return width(tree_win) < tree_width end)
  feed("h")
  assert(active_resize(), "a no-op tree direction left split resize")
  feed("q")
  wait("tree resize closed", function() return not active_resize() end)
  assert(files.snapshot().width == width(tree_win), "file tree width was not persisted")
  api.nvim_set_current_win(terminals.editor_window())
  terminals.action("resize_split")
  assert(active_resize(), "the adjacent editor could not resize the file tree")
  tree_width = width(tree_win)
  feed("H")
  wait("editor shrank the shared boundary", function() return width(tree_win) > tree_width end)
  tree_width = width(tree_win)
  feed("h")
  wait("editor expanded the shared boundary", function() return width(tree_win) < tree_width end)
  feed("q")
  wait("shared boundary resize closed", function() return not active_resize() end)
  files.toggle("")
  wait("file tree closed", function()
    if files.root_window() ~= nil then return false end
    for _, win in ipairs(api.nvim_list_wins()) do
      if api.nvim_win_get_config(win).relative ~= "" then return false end
    end
    return true
  end)
  api.nvim_set_current_win(terminals.editor_window())
  terminals.action("resize_split")
  assert(not active_resize(), "a hidden file tree remained a resize target")

  -- Persistent mode promotes the current preview; Preview mode resumes.
  settings.set_file_tabs("persistent")
  assert(not temporary(failed_old))
  local persistent = write("persistent-tab.txt")
  open(persistent)
  assert(not temporary(api.nvim_get_current_buf()))
  settings.set_file_tabs("preview")
  local restore_path = write("restore-tab.txt")
  open(restore_path)
  assert(temporary(api.nvim_get_current_buf()))

  -- Renaming keeps the marker on the same buffer; workspace save restores it permanent.
  local renamed = root .. "/renamed-tab.txt"
  local renamed_buf = api.nvim_get_current_buf()
  api.nvim_buf_set_name(renamed_buf, renamed)
  assert(temporary(renamed_buf))
  assert(terminals.save_layout())
  local saved = vim.json.decode(table.concat(vim.fn.readfile(
    vim.env.RENORM_WORKSPACE_STATE .. "/layout.json"), "\n"))
  assert(vim.tbl_contains(saved.files, renamed))
  api.nvim_buf_delete(renamed_buf, { force = true })
  terminals.load_layout()
  wait("restored file tab", function()
    local buf = vim.fn.bufnr(renamed)
    return buf > 0 and vim.bo[buf].buflisted
  end)
  assert(not temporary(vim.fn.bufnr(renamed)), "restored tab was temporary")

  for _, path in ipairs({ a, b, c, d, persistent, unreadable, renamed, click_path, drag_path,
    hidden_path, hidden_next, split_path, split_next, protected_path, failed_path, restore_path,
    after_modified, modified_old_path, modified_new_path, bd_path, stale_old_path, stale_new_path }) do
    vim.fn.delete(path)
  end
  print("Temporary file tab checks passed.")
end

local function test()
  -- Tab layout assertions assume a conventional editor width; a headless run
  -- inherits the calling terminal's size.
  vim.o.columns = math.max(80, vim.o.columns)
  vim.o.lines = math.max(24, vim.o.lines)
  -- Production editors inherit RENORM_ROOT; keep the same environment so an
  -- empty termopen env table is exercised.
  vim.env.RENORM_ROOT = vim.env.RENORM_ROOT
    or vim.fs.dirname(vim.fs.dirname(vim.env.RENORM_CONFIG))
  local terminals = require("renorm.terminals")
  if vim.env.RENORM_TEST_QUIT and vim.env.RENORM_TEST_QUIT ~= "" then
    return native_quit_check(terminals, vim.env.RENORM_TEST_QUIT)
  end
  if vim.env.RENORM_TEST_TAB_DRAG == "1" then return tab_drag_feedback(terminals) end
  if vim.env.RENORM_TEST_NATIVE == "1" then return native_checks(terminals) end
  if vim.env.RENORM_TEST_FILE_TABS == "1" then return file_tab_checks(terminals) end
  local preview_defaults = require("renorm.preview_settings")
  preview_defaults.reset_all()
  local function welcome() return vim.bo.filetype == "renorm_welcome" end
  local function explorer() return Snacks.picker.get({ source = "explorer" })[1] end
  if vim.env.RENORM_BROWSE_RESULT then
    wait("shell browser", function() return explorer() and explorer().list.win:valid() end)
    local picker = explorer()
    assert_tree_filters(picker)
    if vim.env.RENORM_BROWSE_MODE == "folder" then
      for _, key in ipairs({ "r", "m", "d", "u", "y", "Y", "p", "q" }) do
        assert(picker.opts.win.list.keys[key] == false, key)
      end
      local dir = picker:cwd() .. "/browser folder"
      wait("folder visible", function()
        for item, index in picker:iter() do
          if item.file == dir then picker.list:view(index); return true end
        end
      end)
      picker:action(picker.opts.win.list.keys["."])
      wait("directory entered", function() return picker:cwd() == dir end)
      wait("child directory visible", function()
        for item, index in picker:iter() do
          if item.file == dir .. "/child" then picker.list:view(index); return true end
        end
      end)
      picker:action(picker.opts.win.list.keys[vim.env.RENORM_TEST_BROWSER_KEY])
      return
    end
    local header = require("renorm.files").browse_header()
    assert(header:find("o open project", 1, true), "browse project hint is stale")
    assert(header:find("a New File%%T   %%2@.-@A New Folder%%T"))
    local win = picker.list.win.win
    local visible = api.nvim_eval_statusline(vim.wo[win].winbar, { winid = win, use_winbar = true }).str
    assert(visible:find("a New File   A New Folder", 1, true), visible)
    local office = picker:cwd() .. "/rb fixture.docx"
    vim.fn.writefile({ "office fixture" }, office)
    picker:action("explorer_update")
    select_path(picker, office)
    assert(picker.opts.win.list.keys.P == "renorm_normal")
    preview_defaults.set(office, "markdown")
    picker:action("renorm_open")
    assert(vim.fn.bufnr(office) == -1 and not picker.closed)
    preview_defaults.reset_all()
    vim.fn.delete(office)
    local function create_with(key, name)
      picker:action(picker.opts.win.list.keys[key][1])
      answer_input(name)
    end
    local dir = picker:cwd() .. "/browser folder"
    create_with("A", "browser folder")
    wait("rb expanded the new folder", function()
      local item = picker:current()
      return item and item.file == dir and item.open
    end)
    create_with("a", "browser.txt")
    wait("rb revealed the new file", function()
      local item = picker:current()
      return item and item.file == dir .. "/browser.txt"
    end)
    assert(uv.fs_stat(dir .. "/browser.txt") and api.nvim_buf_get_name(0) ~= dir .. "/browser.txt")
    vim.g.clipboard = {
      name = "test", copy = { ["+"] = function() end, ["*"] = function() end },
      paste = { ["+"] = function() return { {} } end, ["*"] = function() return { {} } end },
    }
    picker:action("renorm_copy_path")
    assert(vim.fn.getreg('"') == dir .. "/browser.txt")
    vim.env.RENORM_PROJECT_ROOT = vim.fs.dirname(picker:cwd())
    picker:action("renorm_copy_relative")
    assert(vim.fn.getreg('"') == "browser folder/browser.txt")
    picker:action("renorm_rename")
    assert(api.nvim_get_current_line() == "browser.txt")
    answer_input("renamed.txt")
    wait("file renamed in the independent browser", function()
      return picker:current() and picker:current().file == dir .. "/renamed.txt"
    end)
    picker:action("renorm_move")
    assert(api.nvim_get_current_line() == dir .. "/renamed.txt")
    answer_input(dir .. "/browser.txt")
    wait("file moved in the independent browser", function()
      return picker:current() and picker:current().file == dir .. "/browser.txt"
    end)
    trash_roundtrip(picker, dir .. "/browser.txt")
    local key = vim.env.RENORM_TEST_BROWSER_KEY or "q"
    assert(picker:cwd() ~= dir, "selection changed the browsing directory")
    for item, index in picker:iter() do if item.file == dir then picker.list:view(index); break end end
    local start = picker:cwd()
    picker:action(picker.opts.win.list.keys["."])
    assert(picker:cwd() == dir)
    picker:action(picker.opts.win.list.keys["<BS>"])
    picker:action(picker.opts.win.list.keys["<BS>"])
    assert(picker:cwd() == vim.fs.dirname(start))
    picker:action(picker.opts.win.list.keys.R)
    assert(picker:cwd() == start)
    picker:action(picker.opts.win.list.keys[key])
    return
  end
  if vim.env.RENORM_TEST_TREE_STATE == "1" then
    local files = require("renorm.files")
    local directory = vim.fn.getcwd() .. "/saved tree"
    wait("selected path restored after tree results render", function()
      return explorer() and files.snapshot().selected == directory .. "/selected.txt"
    end)
    local snapshot = files.snapshot()
    assert(snapshot.visible and snapshot.width == 31 and snapshot.cwd == directory)
    assert(vim.tbl_contains(snapshot.expanded, directory))
    assert(api.nvim_win_get_width(explorer().layout.root.win) == 31)
    local picker = explorer()
    local function browse(key)
      picker:action(picker.opts.win.list.keys[key])
    end
    local root = vim.fn.getcwd()
    browse(".")
    assert(picker:cwd() == directory and picker.title == "Tree · saved tree")
    browse("<BS>")
    assert(picker:cwd() == root and picker.title == "Tree · .")
    browse("<BS>")
    assert(picker:cwd() == root)
    assert(uv.fs_symlink(vim.fs.dirname(root), root .. "/external"))
    vim.cmd.IdeFiles(root .. "/external")
    assert(picker:cwd() == root)
    vim.cmd.IdeFiles({ args = { directory } })
    assert(picker:cwd() == directory)
    browse("R")
    assert(picker:cwd() == root and vim.fn.getcwd() == root and require("renorm.project").root() == root)
    files.suspend()
    files.restore({ visible = true, cwd = vim.fs.dirname(vim.fn.getcwd()) })
    wait("saved outside directory falls back to project root", function()
      return explorer() and explorer():cwd() == vim.fn.getcwd()
    end)
    return
  end
  if vim.env.RENORM_TEST_SWAP == "1" then
    local swapped = vim.fn.fnamemodify("swapped.txt", ":p")
    local normal = vim.fn.fnamemodify("normal.txt", ":p")
    wait("normal file restored around the swap conflict", function()
      local buf = vim.fn.bufnr(normal)
      return buf > 0 and #vim.fn.win_findbuf(buf) > 0
    end)
    local failed = vim.fn.bufnr(swapped)
    assert(failed > 0 and vim.bo[failed].buflisted, "swap-conflicted file lost its tab")
    assert(vim.env.RENORM_TEST_SWAP_FILE and vim.uv.fs_stat(vim.env.RENORM_TEST_SWAP_FILE),
      "the test swap file was deleted")
    assert(terminals.save_layout())
    local saved = table.concat(vim.fn.readfile(
      vim.env.RENORM_WORKSPACE_STATE .. "/layout.json"), "\n")
    assert(saved:find(swapped, 1, true), "pending split reference was dropped")
    assert(saved:find('"cursor":[5,2]', 1, true), "pending cursor was dropped")
    assert(saved:find(normal, 1, true), "successful split was dropped")
    api.nvim_buf_delete(failed, { force = true })
    assert(terminals.save_layout())
    saved = table.concat(vim.fn.readfile(vim.env.RENORM_WORKSPACE_STATE .. "/layout.json"), "\n")
    assert(not saved:find(swapped, 1, true), "explicitly removed pending split remained")
    -- A file shown in another split must not invalidate the pending leaf.
    local multi = vim.fn.fnamemodify("pending-multi.txt", ":p")
    vim.fn.writefile({ "one", "two", "three" }, multi)
    local layout_path = vim.env.RENORM_WORKSPACE_STATE .. "/layout.json"
    vim.fn.writefile({ vim.json.encode({ version = 4, tabs = { { "row", {
      { "leaf", { file = multi, cursor = { 3, 1 } }, 40, 20, true },
      { "leaf", { file = multi } },
    } } }, files = {} }) }, layout_path)
    local original_set = api.nvim_win_set_buf
    local failed_once = false
    api.nvim_win_set_buf = function(win, buf)
      if api.nvim_buf_get_name(buf) == multi and not failed_once then
        failed_once = true
        error("simulated leaf failure")
      end
      return original_set(win, buf)
    end
    terminals.load_layout()
    api.nvim_win_set_buf = original_set
    assert(terminals.save_layout())
    local multi_saved = vim.json.decode(table.concat(vim.fn.readfile(layout_path), "\n"))
    local leaves = {}
    local function collect(node)
      if node[1] == "leaf" then leaves[#leaves + 1] = node[2]; return end
      for _, child in ipairs(node[2]) do collect(child) end
    end
    collect(multi_saved.tabs[1])
    assert(#leaves == 2, "multi-split pending layout lost a leaf")
    assert(leaves[1].file == multi and leaves[2].file == multi,
      "pending multi-split reference was dropped")
    assert(leaves[1].cursor and leaves[1].cursor[1] == 3,
      "pending cursor was not preserved")
    -- A global restoration failure must not overwrite the saved layout.
    local layout = vim.env.RENORM_WORKSPACE_STATE .. "/layout.json"
    vim.fn.writefile({ '{"version":4,"tabs":[["row",1]],"files":[]}' }, layout)
    local original = table.concat(vim.fn.readfile(layout), "\n")
    terminals.load_layout()
    assert(terminals.layout_protected(), "global restore failure did not protect the layout")
    assert(not terminals.save_layout(), "protected layout was written")
    assert(table.concat(vim.fn.readfile(layout), "\n") == original,
      "global restore failure overwrote the saved layout")
    vim.fn.writefile({ "{not json" }, layout)
    original = table.concat(vim.fn.readfile(layout), "\n")
    terminals.load_layout()
    assert(terminals.layout_protected(), "malformed layout was not protected")
    assert(not terminals.save_layout(), "malformed layout was overwritten")
    assert(table.concat(vim.fn.readfile(layout), "\n") == original,
      "malformed layout was overwritten")
    return
  end
  if vim.env.RENORM_TEST_RESTORE == "1" then
    wait("restore before welcome", function() return vim.fn.expand("%:t") == "restored.txt" end)
    wait("tree shown for legacy layout", function() return explorer() and explorer().list.win:valid() end)
    for _, buf in ipairs(api.nvim_list_bufs()) do
      assert(vim.bo[buf].filetype ~= "renorm_welcome")
    end
    return
  end
  wait("welcome page", welcome)
  local page = api.nvim_get_current_buf()
  assert(not vim.bo[page].buflisted and not vim.bo[page].modifiable)
  assert(vim.fn.maparg("<Space>tt", "n") ~= "", "welcome workspace key absent")
  local welcome_win = api.nvim_get_current_win()
  vim.cmd.IdeHelp()
  assert(vim.bo.filetype == "renorm_help")
  assert(vim.fn.maparg("<Space>wp", "n") ~= "", "help workspace key absent")
  assert_protected(api.nvim_get_current_win(), welcome_win)
  local windows = #api.nvim_list_wins()
  require("renorm.keys").run("help")
  assert(#api.nvim_list_wins() == windows, "workspace shortcut bypassed help")
  vim.api.nvim_win_close(0, true)
  wait("default file tree", function() return explorer() and explorer().list.win:valid() end)
  assert(welcome(), "opening the sidebar stole focus")
  local picker = explorer()
  assert_tree_filters(picker)
  local root = vim.fn.getcwd()
  local function create(kind, name)
    local input = Snacks.input
    Snacks.input = function(_, callback) callback(name) end
    local ok, err = pcall(picker.action, picker, "renorm_new_" .. kind)
    Snacks.input = input
    assert(ok, err)
  end
  local folder = root .. "/测试 folder"
  create("folder", "测试 folder")
  wait("created directory expanded and selected", function()
    local item = picker:current()
    return item and item.file == folder and item.open
  end)
  local path = folder .. "/new.txt"
  create("file", "new.txt")
  wait("new file opened", function() return api.nvim_buf_get_name(0) == path end)
  vim.fn.writefile({ "original" }, path)
  local file_index
  wait("tree refreshed", function()
    for item, index in picker:iter() do
      if item.file == path then
        file_index = index
        picker.list:view(index)
        return true
      end
    end
  end)
  local renamed = folder .. "/renamed.txt"
  local function rename_action()
    local menu = require("renorm.menu")
    local open, mouse = menu.open, vim.fn.getmousepos
    local rename
    menu.open = function(entries)
      for _, entry in ipairs(entries) do
        if entry.label == "Rename" then rename = entry.run end
      end
    end
    vim.fn.getmousepos = function()
      return { winid = picker.list.win.win, line = picker.list:idx2row(file_index) }
    end
    vim.fn.maparg("<RightMouse>", "n", false, true).callback()
    vim.fn.getmousepos = mouse
    wait("file rename present in context menu", function() return rename end)
    menu.open = open
    return rename
  end
  local rename = rename_action()
  rename()
  answer_input(nil)
  assert(uv.fs_stat(path) and not uv.fs_stat(renamed))
  local original_buf = api.nvim_get_current_buf()
  rename()
  assert(api.nvim_get_current_line() == "new.txt")
  answer_input("renamed.txt")
  assert(api.nvim_buf_get_name(original_buf) == renamed)
  wait("file renamed", function()
    for item, index in picker:iter() do
      if item.file == renamed then picker.list:view(index); return true end
    end
  end)
  assert(not uv.fs_stat(path))
  Snacks.input.enable()
  picker:action("renorm_move")
  answer_input(vim.fn.fnamemodify(path, ":."))
  Snacks.input.disable()
  wait("single item move reused the rename prompt", function()
    for item, index in picker:iter() do
      if item.file == path then picker.list:view(index); return true end
    end
  end)
  local moved_folder = root .. "/moved folder"
  select_path(picker, folder)
  picker:action("renorm_move")
  answer_input(moved_folder)
  select_path(picker, moved_folder)
  assert(api.nvim_buf_get_name(original_buf) == moved_folder .. "/new.txt")
  picker:action("renorm_move")
  answer_input(folder)
  select_path(picker, folder)
  if not picker:current().open then picker:action("renorm_open") end
  select_path(picker, path)
  assert(api.nvim_buf_get_name(original_buf) == path)
  local disposable = folder .. "/retire.txt"
  vim.fn.writefile({ "Trash fixture" }, disposable)
  picker:action("explorer_update")
  trash_roundtrip(picker, disposable)
  select_path(picker, path)
  create("file", "new.txt")
  assert(vim.deep_equal(vim.fn.readfile(path), { "original" }))
  assert(uv.fs_symlink("missing", folder .. "/dangling"))
  create("file", "dangling")
  assert(uv.fs_lstat(folder .. "/dangling").type == "link")
  if uv.getuid() ~= 0 then
    assert(uv.fs_chmod(folder, 365))
    create("file", "denied")
    assert(not uv.fs_stat(folder .. "/denied"))
    assert(uv.fs_chmod(folder, 493))
  end
  create("file", "../invalid")
  create("file", nil)
  assert(not uv.fs_stat(root .. "/invalid"))

  vim.fn.writefile({ ".ignored-folder/", "ignored.txt" }, root .. "/.gitignore")
  vim.fn.writefile({ "ignored fixture" }, root .. "/ignored.txt")
  vim.fn.writefile({ "hidden fixture" }, root .. "/.hidden.txt")
  require("renorm.files").refresh()
  wait("ignored file visible by default", function()
    for item in picker:iter() do
      if item.file == root .. "/ignored.txt" then return true end
    end
  end)
  for item in picker:iter() do
    assert(item.file ~= root .. "/.hidden.txt", "dotfiles hidden by default")
  end
  local current_item = picker.current
  picker.current = function() return nil end
  create("folder", ".ignored-folder")
  picker.current = current_item
  wait("hidden ignored folder revealed at project root", function()
    local item = picker:current()
    return item and item.file == root .. "/.ignored-folder" and item.open
  end)

  local pdf = root .. "/sample file.PDF"
  vim.fn.writefile({ "%PDF-1.7" }, pdf)
  require("renorm.files").refresh()
  local index
  wait("PDF visible in the tree", function()
    for item, row in picker:iter() do
      if item.file == pdf then
        index = row
        picker.list:view(row)
        return picker:current() and picker:current().file == pdf
      end
    end
  end)
  local preview = require("renorm.preview")
  local preview_open = preview.open
  local opened, opened_mode
  preview.open = function(file, mode) opened, opened_mode = file, mode end
  for _, key in ipairs({ "<CR>", "<2-LeftMouse>" }) do
    opened = nil
    picker:action(picker.opts.win.list.keys[key])
    assert(opened == pdf, key)
  end
  local search = Snacks.picker.files({ cwd = root, pattern = "sample file" })
  wait("PDF visible in file search", function()
    return search:current() and Snacks.picker.util.path(search:current()) == pdf
  end)
  opened = nil
  search:action("confirm")
  assert(search.closed and opened == pdf)

  local menu = require("renorm.menu")
  local menu_open, getmousepos = menu.open, vim.fn.getmousepos
  local actions, action_keys = {}, {}
  menu.open = function(entries)
    for _, entry in ipairs(entries) do
      actions[entry.label] = entry.run
      action_keys[entry.label] = entry.key
    end
  end
  vim.fn.getmousepos = function()
    return { winid = picker.list.win.win, line = picker.list:idx2row(index) }
  end
  assert(vim.fn.maparg("<RightMouse>", "n", false, true).callback() == "<Ignore>")
  vim.fn.getmousepos = getmousepos
  wait("PDF context menu", function() return actions["View as Text"] end)
  menu.open = menu_open
  assert(action_keys["View as Text"] == "e")
  assert(action_keys["Edit"] == nil)
  assert(action_keys["Preview as PDF"] == nil)
  assert(action_keys["Preview as Markdown"] == nil)
  assert(menu.key_label("<CR>") == "Enter" and menu.key_label("<BS>") == "Backspace")
  assert(picker.opts.win.list.keys.e == "renorm_edit_source")
  assert(picker.opts.win.list.keys.o == "renorm_normal")
  local context_keys = {}
  for _, key in pairs(action_keys) do
    assert(not context_keys[key], "duplicate context key " .. key)
    context_keys[key] = true
  end
  opened, opened_mode = nil, nil
  actions["Preview as PDF"]()
  assert(opened == pdf and opened_mode == "pdf")
  opened = nil
  local editor = terminals.editor_window()
  local previous = api.nvim_win_get_buf(editor)
  actions["View as Text"]()
  assert(opened == nil and api.nvim_get_current_win() == editor and api.nvim_buf_get_name(0) == pdf)
  assert(vim.bo.readonly and not vim.bo.modifiable and vim.bo.buflisted)
  assert(api.nvim_get_current_line() == "%PDF-1.7")
  local raw = api.nvim_get_current_buf()
  api.nvim_win_set_buf(editor, previous)
  api.nvim_buf_delete(raw, {})
  local keys = require("renorm.keys")
  picker:focus("list")
  select_path(picker, pdf)
  opened, opened_mode = nil, nil
  keys.run("preview_pdf")
  assert(opened == pdf and opened_mode == "pdf")
  keys.run("preview_markdown")
  assert(opened == pdf and opened_mode == "markdown")
  api.nvim_set_current_win(editor)
  vim.cmd.edit(vim.fn.fnameescape(path))
  opened, opened_mode = nil, nil
  keys.run("preview_markdown")
  assert(opened == path and opened_mode == "markdown")
  preview.open = preview_open

  local workspace = require("renorm.workspace")
  workspace.layout_direction = function() return nil end
  local action = workspace.action
  local panes_async = workspace.panes_async
  local close_pane_async = workspace.close_pane_async
  local panes, created, focused, moves = {}, 0, nil, {}
  workspace.panes_async = function(callback)
    vim.schedule(function() callback(vim.deepcopy(vim.tbl_values(panes))) end)
  end
  workspace.action = function(args)
    local result = { code = 0, stdout = "", stderr = "" }
    if args[1] == "list-panes" then
      result.stdout = vim.json.encode(vim.tbl_values(panes))
    elseif args[1] == "list-clients" then
      result.stdout = "CLIENT_ID  ZELLIJ_PANE_ID RUNNING_COMMAND\n"
    elseif args[1] == "new-pane" then
      assert(not vim.tbl_contains(args, "--in-place"), "preview used --in-place")
      created = created + 1
      local id = "terminal_" .. created
      local title
      for index, value in ipairs(args) do
        if value == "--name" then title = args[index + 1] end
      end
      local resource = args[#args]
      if resource and vim.fn.isdirectory(resource) == 1 then
        vim.fn.writefile({}, resource .. "/ready")
      end
      panes[id] = { pane_id = id, id = created, title = title, is_plugin = false,
        exited = false, is_suppressed = false }
      result.stdout = id
    elseif args[1] == "focus-pane-id" then
      focused = args[2]
      assert(panes[focused])
    elseif args[1] == "move-pane" then
      local id
      for index, value in ipairs(args) do
        if value == "--pane-id" then id = args[index + 1] end
      end
      moves[#moves + 1] = { id = id, direction = args[#args] }
      assert(panes[id])
    elseif args[1] == "close-pane" then
      panes[args[3]] = nil
    elseif args[1] == "rename-pane" then
      local id = args[3]
      assert(panes[id])
      panes[id].title = args[4]
    elseif args[1] == "write" or args[1] == "write-chars" then
      assert(panes[args[3]])
    else
      error("Unexpected workspace action: " .. vim.inspect(args))
    end
    return result
  end
  workspace.close_pane_async = function(id)
    return workspace.action({ "close-pane", "--pane-id", id })
  end
  select_path(picker, pdf)
  for _ = 1, 2 do picker:action(picker.opts.win.list.keys["<2-LeftMouse>"]) end
  assert(created == 1 and focused == "terminal_1")
  local function settle()
    vim.wait(400)
  end
  local function pin(pane)
    local notify = vim.notify
    vim.notify = function() end
    local pinned = vim.wait(2000, function() return preview.pin(pane) end, 20)
    vim.notify = notify
    assert(pinned, "preview did not become pinnable")
    vim.wait(100)
  end
  settle()
  local image = root .. "/preview.png"
  vim.fn.writefile({ "fixture" }, image)
  preview.open(image)
  settle()
  assert(created == 2 and panes.terminal_2 and panes.terminal_1 == nil)
  assert(#moves == 1 and moves[1].id == "terminal_2", "replacement did not move into place")
  preview.open(image)
  assert(created == 2 and focused == "terminal_2")
  -- A viewer's q/Esc exits its pane. Reopening must recreate it even
  -- before the close watcher has run.
  panes.terminal_2 = nil
  preview.open(image)
  settle()
  assert(created == 3 and panes.terminal_3)
  pin("terminal_3")
  assert(panes.terminal_3.title:find("⚑", 1, true))

  local markdown = root .. "/inline.md"
  vim.fn.writefile({ "# Preview", "", "Text" }, markdown)
  local active_buffer = api.nvim_get_current_buf()
  preview.open(markdown)
  settle()
  assert(created == 4 and panes.terminal_3 and panes.terminal_4)
  assert(panes.terminal_3.title:find("⚑", 1, true))
  preview.open(markdown, "markdown")
  assert(created == 4 and api.nvim_get_current_buf() == active_buffer and focused == "terminal_4")
  pin("terminal_3")
  assert(not panes.terminal_3.title:find("⚑", 1, true))
  assert(panes.terminal_4.title:find("⚑", 1, true))
  pin("terminal_4")
  assert(panes.terminal_3.title:find("⚑", 1, true))
  assert(not panes.terminal_4.title:find("⚑", 1, true))
  preview.open(pdf, "pdf")
  settle()
  assert(created == 5 and panes.terminal_4 == nil and panes.terminal_5 and panes.terminal_3)
  pin("terminal_5")
  assert(panes.terminal_5.title:find("⚑", 1, true))
  pin("terminal_3")
  assert(not panes.terminal_3.title:find("⚑", 1, true))
  assert(panes.terminal_5.title:find("⚑", 1, true))
  vim.fn.delete(markdown)

  local files = require("renorm.files")
  local classify = require("renorm.filetype")
  local office, slides, sheet = root .. "/report.docx", root .. "/slides.pptx", root .. "/data.xlsx"
  local legacy, html = root .. "/legacy.ppt", root .. "/page.html"
  local binary, plain = root .. "/data.unknown", root .. "/text.unknown"
  for _, path in ipairs({ office, slides, sheet, legacy, html }) do
    vim.fn.writefile({ "placeholder" }, path)
  end
  local fd = assert(uv.fs_open(binary, "w", 384))
  assert(uv.fs_write(fd, "sample\0bytes", 0))
  uv.fs_close(fd)
  vim.fn.writefile({ "ordinary text" }, plain)
  assert(classify.classify(office) == "document" and classify.classify(slides) == "document")
  assert(classify.classify(sheet) == "spreadsheet" and classify.classify(legacy) == "binary")
  assert(classify.classify(binary) == "binary" and classify.classify(plain) == "text")
  assert(classify.classify(html) == "text")
  assert(classify.preview(office, "auto") == "pdf")
  assert(classify.preview(office, "pdf") == "pdf")
  assert(classify.preview(office, "markdown") == "markdown")
  assert(classify.preview(slides, "auto") == "pdf")
  assert(classify.preview(sheet, "auto") == "markdown")
  assert(classify.preview(sheet, "pdf") == "pdf")
  assert(classify.preview(html, "auto") == "markdown")
  assert(classify.preview(html, "pdf") == "pdf")
  assert(classify.preview(image, "pdf") == nil)
  assert(classify.preview(image, "auto") == "image")
  assert(classify.preview(plain, "auto") == nil)
  assert(classify.preview(legacy, "auto") == nil)

  local formats = {}
  for _, format in ipairs(classify.formats()) do formats[format.ext] = format end
  assert(formats.docx and formats.docx.modes.pdf and formats.docx.modes.markdown and not formats.docx.modes.edit)
  assert(formats.xlsx and formats.xlsx.modes.pdf and formats.xlsx.modes.markdown and not formats.xlsx.modes.edit)
  assert(formats.md.modes.pdf and formats.md.modes.markdown and not formats.md.modes.edit)
  assert(formats.csv.modes.pdf and formats.csv.modes.markdown and not formats.csv.modes.edit)
  assert(formats.typ.modes.pdf and formats.typ.modes.live and formats.typ.modes.markdown
    and not formats.typ.modes.edit)
  assert(not formats.docx.modes.live and not formats.md.modes.live)
  assert(formats.docx.default == "pdf" and formats.xlsx.default == "markdown")
  assert(formats.md.default == "markdown" and formats.csv.default == "markdown" and formats.typ.default == "live")
  assert(not formats.png and not formats.pdf and not formats.zip)
  assert(not classify.modes("zip"))
  local rejected, reason = preview_defaults.set(office, "edit")
  assert(not rejected and reason:find("unavailable", 1, true))

  local dialog = require("renorm.dialog")
  local dialog_confirm = dialog.confirm
  local confirmed, confirm_message
  dialog.confirm = function(message, callback)
    confirm_message, confirmed = message, callback
  end
  local filetype_select = Snacks.picker.select
  local first, second
  Snacks.picker.select = function(items, opts, callback)
    local entry = { items = items, callback = callback, prompt = opts.prompt, opts = opts }
    if not first then first = entry else second = entry end
  end
  local function find_entry(items, needle, field)
    for _, item in ipairs(items) do
      if field then
        if item[field] == needle then return item end
      elseif item.label:find(needle, 1, true) then
        return item
      end
    end
  end
  preview_defaults.pick()
  assert(first and first.prompt == "Preview Settings")
  local docx_entry = find_entry(first.items, ".docx")
  assert(docx_entry and docx_entry.label:find("Word", 1, true))
  assert(docx_entry.label:find("PDF (default)", 1, true))
  local typst_entry = find_entry(first.items, ".typ")
  assert(typst_entry and typst_entry.label:find("Typst", 1, true))
  assert(typst_entry.label:find("Live PDF (default)", 1, true))
  first.callback(docx_entry)
  assert(second)
  assert(not find_entry(second.items, "edit", "value"))
  assert(find_entry(second.items, "pdf", "value").label:find("PDF (default)", 1, true))
  assert(not find_entry(second.items, false, "value"))
  second.callback(find_entry(second.items, "markdown", "value"))
  assert(preview_defaults.get(office) == "markdown")
  first, second = nil, nil
  preview_defaults.pick()
  docx_entry = find_entry(first.items, ".docx")
  assert(docx_entry.label:find("Markdown", 1, true) and not docx_entry.label:find("(default)", 1, true))
  first.callback(docx_entry)
  second.callback(find_entry(second.items, "pdf", "value"))
  assert(preview_defaults.get(office) == nil)

  first, second = nil, nil
  preview_defaults.pick()
  first.callback(find_entry(first.items, ".typ"))
  for _, value in ipairs({ "pdf", "live", "markdown", "disabled" }) do
    assert(find_entry(second.items, value, "value"), value)
  end
  assert(not find_entry(second.items, "edit", "value"))
  assert(find_entry(second.items, "live", "value").label:find("Live PDF (default)", 1, true))
  assert(find_entry(second.items, "pdf", "value").label == "PDF")
  assert(not find_entry(second.items, false, "value"))
  second.callback(find_entry(second.items, "markdown", "value"))
  assert(preview_defaults.get("x.typ") == "markdown")
  first, second = nil, nil
  preview_defaults.pick()
  first.callback(find_entry(first.items, ".typ"))
  local viewed
  local fake = {
    closed = false,
    iter = function()
      local index = 0
      return function()
        index = index + 1
        local item = second.items[index]
        if item then return { item = item }, index end
      end
    end,
    list = { view = function(_, index) viewed = index end },
  }
  second.opts.snacks.on_show(fake)
  assert(vim.wait(300, function() return viewed ~= nil end))
  assert(viewed == 3)
  second.callback(find_entry(second.items, "live", "value"))
  assert(preview_defaults.get("x.typ") == nil)

  preview_defaults.set(office, "markdown")
  preview_defaults.set("x.typ", "markdown")
  first, second, confirm_message, confirmed = nil, nil, nil, nil
  preview_defaults.pick()
  first.callback(find_entry(first.items, "Restore all defaults", "label"))
  assert(confirm_message and confirm_message:find("Restore all preview defaults?", 1, true))
  assert(preview_defaults.get(office) == "markdown")
  confirmed()
  assert(preview_defaults.get(office) == nil and preview_defaults.get("x.typ") == nil)

  preview_defaults.set(office, "markdown")
  preview_defaults.set("x.typ", "markdown")
  local settings_path = preview_defaults.path()
  local stored = vim.json.decode(table.concat(vim.fn.readfile(settings_path), "\n"))
  assert(stored.preview_defaults.docx == "markdown" and stored.preview_defaults.typ == "markdown")
  stored.preview_defaults.docx = "pdf"
  stored.preview_defaults.typ = "edit"
  stored.preview_defaults.csv = "pdf"
  vim.fn.writefile({ vim.json.encode(stored) }, settings_path)
  assert(preview_defaults.get(office) == nil and preview_defaults.get("x.csv") == "pdf")
  assert(preview_defaults.get("x.typ") == nil, "legacy Edit is the default preview")
  stored.preview_defaults = { csv = "pdf" }
  vim.fn.writefile({ vim.json.encode(stored) }, settings_path)
  first, second = nil, nil
  preview_defaults.pick()
  docx_entry = find_entry(first.items, ".docx")
  assert(docx_entry.label:find("PDF (default)", 1, true))
  assert(find_entry(first.items, ".typ").label:find("Live PDF (default)", 1, true))
  assert(preview_defaults.set(html, "pdf"))
  assert(preview_defaults.get("x.csv") == "pdf" and preview_defaults.get("x.typ") == nil
    and preview_defaults.get(html) == "pdf")
  assert(vim.fn.glob(vim.fs.dirname(settings_path) .. "/.renorm-settings-*", false, true)[1] == nil)
  preview_defaults.reset_all()
  Snacks.picker.select = filetype_select
  dialog.confirm = dialog_confirm

  local edits = 0
  local function edit() edits = edits + 1 end
  local features = require("renorm.features")
  local saved_executable = features.executable
  local fake
  local unavailable = {}
  features.executable = function(name)
    if name == "pandoc" or name == "typst" or name == "tinymist" then
      if unavailable[name] or not fake then return nil end
      local path = fake .. "/" .. name
      if uv.fs_stat(path) and vim.fn.executable(path) == 1 then return path end
      return nil
    end
    return saved_executable(name)
  end
  local notify = vim.notify
  local notices = {}
  vim.notify = function(message) notices[#notices + 1] = message end
  files.open_file(office, edit)
  preview.open(sheet)
  assert(created == 5 and edits == 0)
  assert(vim.tbl_contains(notices, "Preview unavailable: Pandoc is not installed."))
  files.open_file(binary, edit)
  local browse = vim.env.RENORM_BROWSE_RESULT
  vim.env.RENORM_BROWSE_RESULT = "fixture"
  files.open_file(pdf, edit)
  assert(edits == 0 and created == 5)
  files.open_file(plain, edit)
  vim.env.RENORM_BROWSE_RESULT = browse
  assert(edits == 1)
  local policy_open = preview.open
  preview.open = function(file, mode) opened, opened_mode = file, mode end
  local setting_saved, setting_error = preview_defaults.set(office, "markdown")
  assert(setting_saved, setting_error)
  opened, opened_mode = nil, nil
  files.open_file(office, edit)
  assert(opened == office and opened_mode == "markdown" and edits == 1)
  preview_defaults.set(html, "pdf")
  opened, opened_mode = nil, nil
  files.open_file(html, edit)
  assert(opened == nil and edits == 2)
  preview_defaults.set(html, "disabled")
  opened, opened_mode = nil, nil
  files.open_file(html, edit)
  assert(opened == nil and edits == 3)
  preview_defaults.set(office, "disabled")
  notices = {}
  files.open_file(office, edit)
  assert(edits == 3 and vim.iter(notices):any(function(message)
    return message:find("Opening is disabled for .docx files.", 1, true)
  end))
  opened, opened_mode = nil, nil
  preview.open_preferred(office)
  assert(opened == nil and vim.iter(notices):any(function(message)
    return message:find("Preview is disabled", 1, true)
  end))
  preview_defaults.reset_all()
  preview_defaults.set(html, "pdf")
  opened, opened_mode = nil, nil
  preview.open_preferred(html)
  assert(opened == html and opened_mode == "pdf")
  preview_defaults.set(html, "disabled")
  opened, opened_mode = nil, nil
  preview.open_preferred(html)
  assert(opened == nil and vim.iter(notices):any(function(message)
    return message:find("Preview is disabled", 1, true)
  end))
  preview_defaults.reset_all()
  api.nvim_set_current_win(editor)
  vim.cmd.enew()
  notices = {}
  opened = nil
  require("renorm.keys").run("preview_pdf")
  assert(opened == nil and vim.iter(notices):any(function(message)
    return message == "Select a saved file to preview"
  end))
  preview.open = policy_open
  vim.cmd.edit(vim.fn.fnameescape(path))
  vim.notify = notify

  fake = root .. "/fake-bin"
  vim.fn.mkdir(fake, "p")
  local function script(name, lines)
    local path = fake .. "/" .. name
    assert(vim.fn.writefile(lines, path) == 0)
    assert(uv.fs_chmod(path, 493))
  end
  script("pandoc", {
    "#!/bin/sh",
    'case "$1" in --list-input-formats) printf "docx\\ntypst\\n"; exit 0;; esac',
    "out=''; to=''; last=''; prev=''",
    'for arg in "$@"; do',
    '  case "$prev" in --output) out="$arg";; --to) to="$arg";; esac',
    '  prev="$arg"; last="$arg"',
    "done",
    'case "$last" in',
    '  *broken.docx) printf "fake pandoc failure\\n" >&2; exit 1;;',
    '  *slow.docx) printf "%s\\n" "$$" > "$TMPDIR/pandoc.pid"; exec sleep 30;;',
    "esac",
    'if [ "$to" = "gfm-raw_html" ]; then',
    '  mkdir -p media; printf asset > media/pixel.png; printf asset > inline.png',
    "  printf '# Converted\\n\\n| A | B |\\n| --- | --- |\\n| 1 | 2 |\\n' > \"$out\"",
    'elif [ "$to" = "typst" ]; then',
    '  mkdir -p media; printf asset > media/pixel.png; printf asset > inline.png',
    "  printf '#set page(width: 10cm, height: 10cm)\\nConverted\\n' > \"$out\"",
    "else",
    "  exit 1",
    "fi",
  })
  script("typst", {
    "#!/bin/sh",
    "last=''",
    'for arg in "$@"; do last="$arg"; done',
    "printf '%%PDF-1.4\\n' > \"$last\"",
  })
  script("tinymist", { "#!/bin/sh", "exit 0" })

  local office_text = table.concat(vim.fn.readfile(office), "\n")
  local docx_pdf = preview.open(office)
  wait("DOCX default PDF conversion", function() return docx_pdf.pane ~= nil end)
  local docx_pdf_pane = docx_pdf.pane
  pin(docx_pdf_pane)
  assert(uv.fs_stat(docx_pdf.dir .. "/preview.pdf") and uv.fs_stat(docx_pdf.dir .. "/converted.typ"))
  assert(uv.fs_stat(docx_pdf.dir .. "/media/pixel.png") and uv.fs_stat(docx_pdf.dir .. "/inline.png"))
  local docx_markdown = preview.open(office, "markdown")
  wait("DOCX Markdown conversion", function() return docx_markdown.pane ~= nil
    and docx_markdown.pane ~= docx_pdf_pane end)
  pin(docx_markdown.pane)
  assert(uv.fs_stat(docx_markdown.dir .. "/converted.md") and uv.fs_stat(docx_markdown.dir .. "/media/pixel.png")
    and uv.fs_stat(docx_markdown.dir .. "/inline.png"))
  assert(vim.fn.bufnr(office) == -1)
  assert(preview.source_for_pane(docx_pdf.pane) == office and preview.source_for_pane(docx_markdown.pane) == office)
  local real_open = preview.open
  local remote_file, remote_mode
  preview.open = function(file, mode) remote_file, remote_mode = file, mode end
  assert(keys.remote(vim.json.encode({ id = "preview_markdown", token = "client",
    source_pane = docx_pdf.pane })) == 1)
  assert(vim.wait(1000, function() return remote_file ~= nil end))
  assert(remote_file == office and remote_mode == "markdown")
  local remote_notices = {}
  vim.notify = function(message) remote_notices[#remote_notices + 1] = message end
  remote_file = nil
  assert(keys.remote(vim.json.encode({ id = "preview_markdown", token = "client",
    source_pane = "terminal_404" })) == 1)
  assert(vim.wait(1000, function() return #remote_notices > 0 end))
  assert(remote_file == nil and vim.iter(remote_notices):any(function(message)
    return message:find("Preview source is unavailable", 1, true)
  end))
  vim.notify = notify
  preview.open = real_open
  local slides_pdf = preview.open(slides)
  wait("PPTX default PDF conversion", function() return slides_pdf.pane ~= nil end)
  local sheet_markdown = preview.open(sheet)
  wait("XLSX default Markdown conversion", function() return sheet_markdown.pane ~= nil end)
  local html_markdown = preview.open(html)
  wait("HTML default Markdown conversion", function() return html_markdown.pane ~= nil end)
  pin(html_markdown.pane)
  local html_pdf = preview.open(html, "pdf")
  wait("HTML explicit PDF conversion", function() return html_pdf.pane ~= nil end)
  local pandoc_created = created

  do
  -- Pandoc previews reconvert on save and keep the previous artifacts on failure.
  local function write_source(path, lines)
    local buffer = vim.fn.bufadd(path)
    vim.fn.bufload(buffer)
    vim.api.nvim_buf_set_lines(buffer, 0, -1, false, lines)
    vim.api.nvim_buf_call(buffer, function() vim.cmd.write() end)
    return buffer
  end
  local html_buffer = write_source(html, { "<p>changed</p>" })
  local converted = html_markdown.dir .. "/converted.md"
  local first_converted = assert(uv.fs_stat(converted))
  wait("Pandoc Markdown reconverted after save", function()
    local stat = uv.fs_stat(converted)
    return stat and not vim.deep_equal(stat.mtime, first_converted.mtime)
  end)
  assert(created == pandoc_created, "Pandoc refresh opened another pane")
  local pandoc_notices = {}
  local saved_notify = vim.notify
  vim.notify = function(message) pandoc_notices[#pandoc_notices + 1] = message end
  unavailable.pandoc = true
  local valid_converted = assert(uv.fs_stat(converted))
  write_source(html, { "<p>broken</p>" })
  wait("Pandoc refresh failure kept the previous conversion", function()
    return vim.iter(pandoc_notices):any(function(message)
      return message:find("Preview refresh failed for page.html", 1, true)
    end)
  end)
  assert(html_markdown.pane and not html_markdown.closed)
  assert(vim.deep_equal(uv.fs_stat(converted).mtime, valid_converted.mtime))
  unavailable.pandoc = nil
  vim.notify = saved_notify
  write_source(html, { "<p>recovered</p>" })
  wait("Pandoc Markdown recovered", function()
    local stat = uv.fs_stat(converted)
    return stat and not vim.deep_equal(stat.mtime, valid_converted.mtime)
  end)
  assert(uv.fs_stat(html_markdown.dir .. "/inline.png"), "Pandoc auxiliary image was not published")
  if vim.api.nvim_buf_is_valid(html_buffer) then
    vim.api.nvim_buf_delete(html_buffer, { force = true })
  end
  end

  local typst_doc = root .. "/live.typ"
  vim.fn.writefile({ "= Live", "", "Text" }, typst_doc)
  assert(classify.classify(typst_doc) == "watch")
  assert(classify.preview(typst_doc, "auto") == "watch")
  assert(classify.preview(typst_doc, "markdown") == "markdown")
  assert(classify.preview(typst_doc, "pdf") == "pdf")
  assert(classify.preview(typst_doc, "live") == "watch")
  assert(classify.pandoc_typst())
  local edits_before = edits
  files.open_file(typst_doc, edit)
  assert(edits == edits_before + 1)
  local typst_markdown = preview.open(typst_doc, "markdown")
  wait("Typst Markdown conversion", function() return typst_markdown.pane ~= nil end)
  pin(typst_markdown.pane)
  assert(uv.fs_stat(typst_markdown.dir .. "/converted.md"))
  assert(preview.source_for_pane(typst_markdown.pane) == typst_doc)

  -- Static Typst preview uses the Typst CLI and never requests Pandoc.
  local pandoc_path = fake .. "/pandoc"
  assert(uv.fs_rename(pandoc_path, pandoc_path .. ".off"))
  local typst_static = preview.open(typst_doc, "pdf")
  wait("Typst static preview", function() return typst_static.pane ~= nil end)
  pin(typst_static.pane)
  assert(uv.fs_stat(typst_static.dir .. "/preview.pdf"))
  assert(uv.fs_rename(pandoc_path .. ".off", pandoc_path))

  do
  -- Static Typst recompiles on save and keeps the previous PDF on failure.
  local refresh_source = root .. "/refresh.typ"
  vim.fn.writefile({ "= Refresh" }, refresh_source)
  local refresh_preview = preview.open(refresh_source, "pdf")
  wait("Static refresh preview", function() return refresh_preview.pane ~= nil end)
  local refresh_pdf = refresh_preview.dir .. "/preview.pdf"
  local refresh_created = created
  local initial = assert(uv.fs_stat(refresh_pdf))
  local refresh_buffer = vim.fn.bufadd(refresh_source)
  vim.fn.bufload(refresh_buffer)
  local function save_refresh(lines)
    vim.api.nvim_buf_set_lines(refresh_buffer, 0, -1, false, lines)
    vim.api.nvim_buf_call(refresh_buffer, function() vim.cmd.write() end)
  end
  save_refresh({ "= Refresh updated" })
  wait("Static Typst recompiled after save", function()
    local stat = uv.fs_stat(refresh_pdf)
    return stat and not vim.deep_equal(stat.mtime, initial.mtime)
  end)
  assert(created == refresh_created, "static refresh opened another pane")
  local failure_notices = {}
  local saved_notify = vim.notify
  vim.notify = function(message) failure_notices[#failure_notices + 1] = message end
  unavailable.typst = true
  local valid = assert(uv.fs_stat(refresh_pdf))
  save_refresh({ "= Broken refresh" })
  wait("Static refresh failure kept the previous PDF", function()
    return vim.iter(failure_notices):any(function(message)
      return message:find("Preview refresh failed for refresh.typ", 1, true)
    end)
  end)
  assert(refresh_preview.pane and not refresh_preview.closed)
  assert(vim.deep_equal(uv.fs_stat(refresh_pdf).mtime, valid.mtime))
  unavailable.typst = nil
  vim.notify = saved_notify
  save_refresh({ "= Refresh recovered" })
  wait("Static refresh recovered", function()
    local stat = uv.fs_stat(refresh_pdf)
    return stat and not vim.deep_equal(stat.mtime, valid.mtime)
  end)
  panes[refresh_preview.pane] = nil
  wait("Static refresh preview closed", function() return refresh_preview.closed end)
  if vim.api.nvim_buf_is_valid(refresh_buffer) then
    vim.api.nvim_buf_delete(refresh_buffer, { force = true })
  end
  vim.fn.delete(refresh_source)
  end

  do
  -- With the Typst LSP disabled, live preview starts a scoped client and
  -- releases it (and its hidden buffer) with the last pane.
  local feature_language = require("renorm.features").language
  require("renorm.features").language = function(identifier, role)
    if identifier == "typst" and role == "lsp" then return false end
    return feature_language(identifier, role)
  end
  vim.lsp.enable("tinymist", false)
  local lsp_start, lsp_get_clients, lsp_get_client_by_id =
    vim.lsp.start, vim.lsp.get_clients, vim.lsp.get_client_by_id
  local started, stopped = false, false
  local fake_client = { id = 9001 }
  function fake_client:request(_, _, callback)
    if self.error then callback(self.error); return true end
    if self.output then vim.fn.writefile({ "%PDF-1.4" }, self.output) end
    callback(nil)
    return true
  end
  function fake_client:stop() stopped = true end
  vim.lsp.start = function() started = true; return fake_client.id end
  vim.lsp.get_clients = function() return (started and not stopped) and { fake_client } or {} end
  vim.lsp.get_client_by_id = function(id)
    if id == fake_client.id then return fake_client end
  end
  local live = preview.open(typst_doc, "live")
  assert(live and live.source)
  fake_client.output = live.output
  wait("Live preview acquired a scoped Tinymist client", function() return started end)
  wait("Live preview opened its pane", function() return live.pane ~= nil end)
  local live_source = live.source

  -- Language-server errors are multiline and can exceed the window width.
  local error_source = root .. "/live-error.typ"
  vim.fn.writefile({ "= Broken" }, error_source)
  local error_buffer = vim.fn.bufadd(error_source)
  vim.fn.bufload(error_buffer)
  local live_notices = {}
  local saved_live_notify = vim.notify
  vim.notify = function(message) live_notices[#live_notices + 1] = message end
  fake_client.error = { message = "compile failed\n"
    .. string.rep("wide 汉字 ", 60) .. "\nlast line" }
  vim.api.nvim_buf_set_lines(error_buffer, 0, -1, false, { "= Changed" })
  vim.api.nvim_buf_call(error_buffer, function() vim.cmd.write() end)
  wait("Live refresh reported a multiline Tinymist error", function()
    return vim.iter(live_notices):any(function(message)
      return message:find("Live preview refresh failed for live.typ", 1, true)
    end)
  end)
  local live_error
  for _, message in ipairs(live_notices) do
    if message:find("Live preview refresh failed for live.typ", 1, true) then
      live_error = message
      break
    end
  end
  assert(live_error)
  assert(not live_error:find("\n", 1, true), "live error notification contains a newline")
  assert(live_error:find("compile failed", 1, true), "live error notification lost the detail")
  assert(vim.fn.strdisplaywidth(live_error) <= math.max(20, vim.o.columns - 12),
    "live error notification is wider than the clipped display width")
  assert(live_error:sub(-3) == "...", "overlong live error notification was not clipped")
  fake_client.error = nil
  vim.notify = saved_live_notify
  if vim.api.nvim_buf_is_valid(error_buffer) then
    vim.api.nvim_buf_delete(error_buffer, { force = true })
  end
  vim.fn.delete(error_source)

  panes[live.pane] = nil
  wait("Live preview released its preview-only client", function() return live.closed and stopped end)
  wait("Preview-owned hidden buffer removed", function() return not vim.api.nvim_buf_is_valid(live_source) end)
  vim.lsp.start, vim.lsp.get_clients, vim.lsp.get_client_by_id =
    lsp_start, lsp_get_clients, lsp_get_client_by_id
  require("renorm.features").language = feature_language
  end

  -- A missing Tinymist is reported before a live preview instance is created.
  unavailable.tinymist = true
  notices = {}
  vim.notify = function(message) notices[#notices + 1] = message end
  assert(preview.open(typst_doc, "live") == nil)
  assert(vim.iter(notices):any(function(message)
    return message:find("Live preview unavailable: Tinymist is not installed.", 1, true)
  end))
  unavailable.tinymist = nil
  vim.notify = notify

  local snapshot = preview.snapshot()
  local saved = {}
  for _, entry in ipairs(snapshot) do saved[entry.kind .. "\0" .. entry.path] = entry end
  assert(saved["pdf\0" .. office] and saved["markdown\0" .. office])
  assert(saved["markdown\0" .. typst_doc] and saved["pdf\0" .. typst_doc])
  assert(table.concat(vim.fn.readfile(office), "\n") == office_text)

  -- Compilation writes one persistent PDF beside the source and opens no pane.
  local compile = require("renorm.compile")
  local compiled = root .. "/live.pdf"
  vim.fn.delete(compiled)
  local compile_panes = created
  local editor_buffer = api.nvim_win_get_buf(editor)
  api.nvim_set_current_win(editor)
  vim.cmd.edit(vim.fn.fnameescape(typst_doc))
  assert(vim.fn.bufnr(typst_doc) ~= -1)
  compile.compile(typst_doc)
  wait("Typst compilation produced a persistent PDF", function() return uv.fs_stat(compiled) end)
  assert(created == compile_panes, "compilation opened a preview pane")

  -- Failed compilation keeps the previous valid output and removes its temporary file.
  local dialog = require("renorm.dialog")
  local dialog_choose = dialog.choose
  local compile_notices = {}
  local saved_notify = vim.notify
  vim.notify = function(message) compile_notices[#compile_notices + 1] = message end
  dialog.choose = function(_message, _choices, callback) callback("Replace") end
  vim.fn.writefile({ "%PDF-existing" }, compiled)
  script("typst", { "#!/bin/sh", "printf 'compile failed\\n' >&2", "exit 1" })
  compile.compile(typst_doc)
  wait("Compilation failure reported", function()
    return vim.iter(compile_notices):any(function(message)
      return message:find("Typst compilation failed", 1, true)
    end)
  end)
  assert(table.concat(vim.fn.readfile(compiled), "\n") == "%PDF-existing")
  assert(vim.fn.glob(root .. "/.live.renorm-*", false, true)[1] == nil)

  -- A modified buffer is saved before compiling.
  script("typst", {
    "#!/bin/sh",
    "last=''",
    'for arg in "$@"; do last="$arg"; done',
    "printf '%%PDF-1.4\\n' > \"$last\"",
  })
  api.nvim_buf_set_lines(vim.fn.bufnr(typst_doc), 0, -1, false, { "= Saved before compile" })
  assert(vim.bo.modified)
  dialog.choose = function(message, _choices, callback)
    callback(message:find("Replace existing", 1, true) and "Replace" or "Save and Compile")
  end
  compile.compile(typst_doc)
  wait("Modified source was saved before compiling", function() return not vim.bo.modified end)
  wait("Compilation replaced the output after saving", function()
    return vim.fn.filereadable(compiled) == 1
      and table.concat(vim.fn.readfile(compiled), "\n") == "%PDF-1.4"
  end)
  -- Concurrent jobs are rejected and workspace shutdown removes temporary output.
  script("typst", {
    "#!/bin/sh",
    "last=''",
    'for arg in "$@"; do last="$arg"; done',
    "printf 'partial' > \"$last\"",
    "sleep 2",
    "printf '%%PDF-1.4\\n' > \"$last\"",
  })
  vim.fn.delete(compiled)
  compile_notices = {}
  dialog.choose = function(_message, _choices, callback) callback("Replace") end
  compile.compile(typst_doc)
  compile.compile(typst_doc)
  wait("Concurrent compilation was rejected", function()
    return vim.iter(compile_notices):any(function(message)
      return message:find("already running", 1, true)
    end)
  end)
  wait("Compilation wrote its temporary output", function()
    return vim.fn.glob(root .. "/.live.renorm-*", false, true)[1] ~= nil
  end)
  api.nvim_exec_autocmds("VimLeavePre", { group = "RenormCompileLifecycle" })
  assert(vim.fn.glob(root .. "/.live.renorm-*", false, true)[1] == nil)
  assert(uv.fs_stat(compiled) == nil)

  script("typst", {
    "#!/bin/sh",
    "last=''",
    'for arg in "$@"; do last="$arg"; done',
    "printf '%%PDF-1.4\\n' > \"$last\"",
  })
  dialog.choose = dialog_choose
  vim.notify = saved_notify
  api.nvim_win_set_buf(editor, editor_buffer)
  api.nvim_buf_delete(vim.fn.bufnr(typst_doc), { force = true })

  local restore_doc, restore_image = root .. "/restore.docx", root .. "/restore.png"
  local restore_typ = root .. "/restore.typ"
  vim.fn.writefile({ "restore" }, restore_doc)
  vim.fn.writefile({ "image" }, restore_image)
  vim.fn.writefile({ "= Restore", "", "Text" }, restore_typ)
  local restore_count = created
  vim.env.ZELLIJ_PANE_ID = "editor"
  preview.restore({
    { path = restore_doc, kind = "pdf" },
    { path = restore_doc, kind = "markdown" },
    { path = restore_image, kind = "image" },
    { path = restore_typ, kind = "markdown" },
    { path = restore_typ, kind = "pdf" },
  })
  wait("saved conversions and image restored by type", function() return created == restore_count + 5 end)
  local restored = preview.snapshot()
  local restored_kinds = {}
  for _, entry in ipairs(restored) do restored_kinds[entry.kind .. "\0" .. entry.path] = true end
  assert(restored_kinds["pdf\0" .. restore_doc] and restored_kinds["markdown\0" .. restore_doc])
  assert(restored_kinds["image\0" .. restore_image])
  assert(restored_kinds["markdown\0" .. restore_typ])
  assert(restored_kinds["pdf\0" .. restore_typ])
  vim.env.ZELLIJ_PANE_ID = nil

  local broken = root .. "/broken.docx"
  vim.fn.writefile({ "broken" }, broken)
  local failures = {}
  vim.notify = function(message) failures[#failures + 1] = message end
  local failed = preview.open(broken)
  assert(failed and not failed.pane)
  wait("conversion failure cleaned its preview", function() return failed.closed and not uv.fs_stat(failed.dir) end)
  assert(vim.iter(failures):any(function(message) return message:find("Preview conversion failed for broken.docx", 1, true) end))
  vim.notify = notify

  local typst_dir = typst_markdown.dir
  local slow = root .. "/slow.docx"
  vim.fn.writefile({ "slow" }, slow)
  local slow_current = preview.open(slow)
  wait("slow conversion started", function() return uv.fs_stat(slow_current.stage .. "/pandoc.pid") end)
  local slow_created = created
  preview.open(slow)
  assert(created == slow_created)
  local pid = tonumber(table.concat(vim.fn.readfile(slow_current.stage .. "/pandoc.pid"), ""))
  assert(pid)
  local function alive(process)
    return uv.kill(process, 0) == 0
  end
  local function wait_for(description, predicate)
    assert(vim.wait(5000, predicate, 20), description)
  end
  for _, path in ipairs({ office, slides, sheet, legacy, html, binary, plain, restore_doc, restore_image,
    restore_typ, typst_doc, broken, slow }) do
    vim.fn.delete(path)
  end
  for _, path in ipairs({ fake .. "/pandoc", fake .. "/typst" }) do vim.fn.delete(path) end
  vim.fn.delete(fake, "rf")
  features.executable = saved_executable

  picker:focus("list")
  for _, key in ipairs({ "i", "R", "v", "V", "<C-v>" }) do
    api.nvim_feedkeys(api.nvim_replace_termcodes(key, true, false, true), "mx", false)
    assert(api.nvim_get_mode().mode == "n", key)
  end
  api.nvim_feedkeys(api.nvim_replace_termcodes("<Tab>", true, false, true), "mx", false)
  assert(#picker:selected() == 1)
  picker.list:set_selected()
  api.nvim_set_current_win(editor)

  api.nvim_exec_autocmds("VimLeavePre", { group = "RenormPreviewLifecycle" })
  assert(vim.tbl_isempty(panes))
  assert(not uv.fs_stat(vim.fs.dirname(preview.export_dir())))
  wait_for("conversion directory removed on exit", function() return not uv.fs_stat(slow_current.dir) end)
  wait_for("Typst conversion directory removed on exit", function() return not uv.fs_stat(typst_dir) end)
  wait_for("conversion child reaped after exit", function() return not alive(pid) end)
  workspace.action = action
  workspace.panes_async = panes_async
  workspace.close_pane_async = close_pane_async
  vim.fn.delete(image)

  picker:close()
  terminals.close()
  wait("welcome returned", welcome)
  assert(not explorer(), "closed file tree reopened")
  vim.cmd.vsplit()
  wait("single welcome page", function() return #vim.fn.win_findbuf(page) == 1 end)
  assert(#api.nvim_tabpage_list_wins(0) == 2)
  local current = api.nvim_get_current_win()
  require("renorm.dialog").choose("Review the selected path", { { "Apply", "a" }, { "Cancel", "c" } }, function() end)
  local modal = api.nvim_get_current_win()
  assert_protected(modal, current, false)
  local function check_center()
    local config = api.nvim_win_get_config(modal)
    assert(config.relative == "editor")
    assert(math.abs(2 * config.col + config.width + 2 - vim.o.columns) <= 1)
    assert(math.abs(2 * config.row + config.height + 2 - (vim.o.lines - vim.o.cmdheight)) <= 1)
  end
  check_center()
  local cols, lines = vim.o.columns, vim.o.lines
  vim.o.columns, vim.o.lines = 36, 13
  api.nvim_exec_autocmds("VimResized", {})
  check_center()
  vim.o.columns, vim.o.lines = cols, lines
  api.nvim_win_close(modal, true)
  assert(api.nvim_get_current_win() == current)
  for _ = 1, 3 do
    vim.cmd.edit({ args = { path } })
    vim.cmd.wincmd("w")
    vim.cmd.wincmd("w")
    assert(api.nvim_buf_get_name(0) == path, vim.inspect(vim.fn.getbufinfo()))
    terminals.close()
    assert(vim.fn.buflisted(path)==0, vim.inspect(vim.fn.getbufinfo({buflisted=1})))
    wait("welcome returned after closing the tab", function() return #vim.fn.win_findbuf(page) == 1 end)
    assert(api.nvim_get_current_win() == current and not explorer())
  end

  local state = vim.env.RENORM_WORKSPACE_STATE
  terminals.save_layout()
  local function read_layout()
    return vim.json.decode(table.concat(vim.fn.readfile(state .. "/layout.json")))
  end
  assert(#read_layout().tabs == 1 and #read_layout().files == 0 and read_layout().tree.visible == false)

  vim.cmd.edit({ args = { path } })
  terminals.save_layout()
  terminals.load_layout()
  wait("restored file takes precedence", function()
    return api.nvim_buf_get_name(0) == path and #vim.fn.win_findbuf(page) == 0
  end)
  local files = require("renorm.files")
  terminals.merge(true)
  local main = api.nvim_get_current_win()
  if explorer() then files.close_sidebar() end
  files.toggle("")
  wait("sidebar opened and focused", function()
    return explorer() and explorer().layout:valid() and files.focused()
  end)
  local sidebar = explorer().layout.root.win
  local normal_width = api.nvim_win_get_width(sidebar)
  explorer():action("renorm_fullscreen")
  assert(api.nvim_win_get_width(sidebar) > normal_width)
  assert(files.snapshot().width == normal_width)
  explorer():action("renorm_fullscreen")
  assert(api.nvim_win_get_width(sidebar) == normal_width)
  assert(files.focused())
  wait("the focused tree uses an accent background", function()
    local list = explorer().list.win.win
    return vim.wo[list].winhighlight:find("WinBar:RenormStatusActive", 1, true)
  end)
  local active = api.nvim_get_hl(0, { name = "RenormStatusActive" })
  local inactive = api.nvim_get_hl(0, { name = "RenormStatusInactive" })
  assert(active.bg and inactive.bg and active.bg ~= inactive.bg)
  terminals.action("close_object")
  terminals.merge(true)
  assert(files.focused() and api.nvim_win_is_valid(sidebar))
  local right = assert(terminals.split("right"))
  assert(main ~= right and vim.fn.win_screenpos(sidebar)[2] == 1)
  local below = assert(terminals.split("below"))
  local original = vim.fn.winlayout()
  terminals.action("zoom_local")
  assert(api.nvim_win_get_config(right).hide and api.nvim_win_get_config(main).hide)
  assert(api.nvim_win_get_width(sidebar) == normal_width)
  terminals.save_layout()
  assert(read_layout().tabs[1][1] == "row" and read_layout().tree.visible)
  files.toggle("")
  terminals.action("zoom_local")
  assert(api.nvim_get_current_win() == below and not api.nvim_win_get_config(right).hide)
  wait("sidebar closed after zoom", function() return not api.nvim_win_is_valid(sidebar) end)
  assert(not explorer())
  terminals.merge(true)
  assert(#api.nvim_tabpage_list_wins(0) == 1 and api.nvim_get_current_win() == below)
  assert(original[1] == "row")
  terminals.action("tab_menu")
  wait("file tab menu visible", function()
    return table.concat(api.nvim_buf_get_lines(0, 0, -1, false), "\n"):find("Move to Split", 1, true)
  end)
  require("renorm.menu").close()
  local file_tab = api.nvim_get_current_buf()
  local original_win = api.nvim_get_current_win()
  api.nvim_buf_set_lines(file_tab, 0, -1, false, { "unsaved across splits" })
  terminals.action("tab_move")
  api.nvim_feedkeys("b", "mx", false)
  wait("file moved to new lower split", function()
    return api.nvim_get_current_win() ~= original_win and api.nvim_get_current_buf() == file_tab
  end)
  assert(vim.bo[file_tab].modified and api.nvim_win_get_buf(original_win) ~= file_tab)
  terminals.action("tab_move")
  api.nvim_feedkeys("1", "mx", false)
  wait("file moved back to existing split", function() return api.nvim_get_current_win() == original_win end)
  assert(api.nvim_get_current_buf() == file_tab and vim.bo[file_tab].modified)
  vim.cmd.edit({ bang = true })
  terminals.merge(true)
  local columns, lines = vim.o.columns, vim.o.lines
  vim.o.columns, vim.o.lines = 27, 9
  vim.cmd.redraw()
  require("renorm.menu").open({
    { key = "a", label = "A menu label too long for this view", run = function() end },
    { key = "b", label = "Second choice", run = function() vim.g.renorm_menu_selected = true end },
  }, { screenrow = 8, screencol = 27 })
  local config = api.nvim_win_get_config(0)
  assert(config.col + config.width + 2 <= vim.o.columns)
  assert(config.row + config.height + 2 <= vim.o.lines - vim.o.cmdheight)
  api.nvim_feedkeys("j" .. api.nvim_replace_termcodes("<CR>", true, false, true), "mx", false)
  wait("keyboard selected the narrow menu item", function() return vim.g.renorm_menu_selected end)
  local input_source = api.nvim_get_current_win()
  require("renorm.dialog").input({ prompt = "Narrow input" }, function() end)
  local input_win = api.nvim_get_current_win()
  local prompt = api.nvim_win_get_config(input_win)
  assert(prompt.col + prompt.width + 2 <= vim.o.columns)
  assert(prompt.row + prompt.height + 2 <= vim.o.lines)
  assert_protected(input_win, input_source)
  answer_input(nil)
  assert(api.nvim_get_current_win() == input_source)
  vim.o.columns, vim.o.lines = columns, lines
  local id = "0123456789"
  vim.fn.writefile({ vim.json.encode({ { id = id, name = "Test terminal", created = 1 } }) }, state .. "/terminals.json")
  terminals.select(id, true)
  wait("terminal selected", function() return vim.b.renorm_terminal_id == id end)
  vim.cmd.stopinsert()
  assert(vim.fn.maparg("<Space>tt", "t") == "", "workspace prefix invaded terminal buffer")
  local history_source = api.nvim_get_current_win()
  local function history_width()
    local source_info = vim.fn.getwininfo(history_source)[1]
    local source_width = api.nvim_win_get_width(history_source) - (source_info and source_info.textoff or 0)
    return math.min(math.max(1, vim.o.columns - 2),
      math.max(1, math.max(math.floor(vim.o.columns * 0.9) - 2, source_width)))
  end
  terminals.action("history")
  wait("terminal history opened", function() return vim.bo.filetype == "renorm_history" end)
  local history_window = api.nvim_get_current_win()
  assert(api.nvim_win_get_width(history_window) == history_width())
  assert(not vim.wo[history_window].wrap)
  assert_protected(history_window, history_source)
  local history_columns, history_lines = vim.o.columns, vim.o.lines
  vim.o.columns, vim.o.lines = 44, 15
  api.nvim_exec_autocmds("VimResized", {})
  assert(api.nvim_win_get_width(history_window) == history_width())
  vim.o.columns, vim.o.lines = history_columns, history_lines
  api.nvim_exec_autocmds("VimResized", {})
  api.nvim_feedkeys("q", "mx", false)
  wait("history closed and restored the terminal", function()
    return api.nvim_get_current_win() == history_source and vim.bo.filetype ~= "renorm_history"
  end)
  terminals.menu(api.nvim_get_current_buf())
  wait("terminal tab menu exposes background and close actions", function()
    local text = table.concat(api.nvim_buf_get_lines(0, 0, -1, false), "\n")
    return text:find("Hide to Background", 1, true) and text:find("Close", 1, true)
  end)
  api.nvim_feedkeys(api.nvim_replace_termcodes("<Esc>", true, false, true), "mx", false)
  wait("Escape returned from the terminal menu", function() return vim.b.renorm_terminal_id == id end)
  terminals.close()
  wait("remaining file selected", function() return api.nvim_buf_get_name(0) == path end)
  terminals.close()
  wait("welcome after terminal and file closed", welcome)
  vim.cmd.enew()
  api.nvim_buf_set_lines(0, 0, -1, false, { "unsaved draft" })
  assert(terminals.modified() ~= "[]")
  vim.cmd.bwipeout({ bang = true })
  wait("welcome after draft closed", welcome)

  local markdown = root .. "/sample.md"
  vim.fn.writefile({ "# Heading", "", "Paragraph" }, markdown)
  vim.cmd.edit(vim.fn.fnameescape(markdown))
  api.nvim_win_set_cursor(0, { 3, 0 })
  wait("Markdown renders in the current buffer", function()
    local namespace = api.nvim_get_namespaces()["render-markdown.nvim"]
    return namespace and #api.nvim_buf_get_extmarks(0, namespace, 0, -1, {}) > 0
  end)
  assert(require("render-markdown.api").preview == nil)
  assert(vim.fn.maparg("<Space>pm", "n") ~= "")
  assert(vim.fn.maparg("<Space>ps", "n") ~= "")
  assert(vim.fn.maparg("<Space>,", "n") ~= "")

  local function input(keys)
    api.nvim_feedkeys(api.nvim_replace_termcodes(keys, true, false, true), "mxt", false)
  end
  local work = api.nvim_get_current_win()
  input(":q!<Esc>")
  assert(api.nvim_get_current_win() == work and api.nvim_buf_get_name(0) == markdown)
  input(":qui!<CR>")
  assert(vim.fn.histget(":", -1) == "qui!")
  assert(api.nvim_get_current_win() == work and api.nvim_buf_get_name(0) == markdown)
  input(" lr")
  local split = api.nvim_get_current_win()
  assert(split ~= work)
  local other = root .. "/other.txt"
  vim.cmd.edit(vim.fn.fnameescape(other))
  local other_buf = api.nvim_get_current_buf()
  api.nvim_buf_set_lines(0, 0, -1, false, { "renorm write" })
  local wrote = 0
  api.nvim_create_autocmd("BufWritePost", { buffer = other_buf, callback = function() wrote = wrote + 1 end })
  local errors, notify = {}, vim.notify
  vim.notify = function(message) errors[#errors + 1] = message end
  api.nvim_set_current_win(work)
  input(" bl")
  assert(api.nvim_get_current_win() == work and api.nvim_buf_get_name(0) == markdown)
  assert(api.nvim_win_get_buf(split) == other_buf)
  api.nvim_set_current_win(split)
  vim.bo.readonly = true
  input(":wq<CR>")
  assert(api.nvim_get_current_win() == split and vim.bo.modified and wrote == 0)
  vim.bo.readonly = false
  input(":wq ++ff=unix<CR>")
  assert(api.nvim_get_current_win() == work and not api.nvim_win_is_valid(split) and wrote == 1)
  assert(vim.fn.readfile(other)[1] == "renorm write" and vim.bo[other_buf].buflisted)

  input(" bl")
  assert(api.nvim_get_current_win() == work and api.nvim_get_current_buf() == other_buf)
  input(" bh")
  assert(api.nvim_get_current_win() == work and api.nvim_buf_get_name(0) == markdown)
  local markdown_buf = api.nvim_get_current_buf()
  api.nvim_buf_set_lines(markdown_buf, 0, -1, false, { "readonly changes" })
  vim.bo[markdown_buf].readonly = true
  api.nvim_buf_set_lines(other_buf, 0, -1, false, { "hidden write" })
  vim.cmd.enew()
  local unnamed = api.nvim_get_current_buf()
  api.nvim_buf_set_lines(0, 0, -1, false, { "draft write" })
  input(" ba")
  assert(vim.fn.readfile(other)[1] == "hidden write" and vim.bo[unnamed].modified)
  assert(errors[#errors]:find("2 still unsaved", 1, true) and vim.bo[markdown_buf].modified)
  vim.bo[markdown_buf].readonly = false
  assert(terminals.write_file(markdown_buf))
  local draft = root .. "/named draft.txt"
  input(" bs")
  answer_input(draft)
  wait("Save as wrote the draft", function() return uv.fs_stat(draft) end)
  assert(vim.fn.readfile(draft)[1] == "draft write" and not vim.bo.modified)
  assert(api.nvim_buf_get_name(0) == draft)
  api.nvim_buf_set_lines(0, 0, -1, false, { "unsaved" })
  input(":bd<CR>")
  input("c")
  wait("cancel file close", function() return api.nvim_get_current_win() == work end)
  assert(vim.bo.modified and vim.bo[unnamed].buflisted)
  vim.bo.readonly = true
  input(" bc")
  input("s")
  wait("save failure reported", function() return errors[#errors]:find("E45:", 1, true) end)
  assert(vim.bo.modified and vim.bo[unnamed].buflisted)
  input(":bdel! " .. unnamed .. "<CR>")
  assert(not vim.bo[unnamed].buflisted and api.nvim_get_current_win() == work)
  vim.notify = notify

  files.toggle("")
  wait("tree visible for Ex commands", function() return files.root_window() end)
  vim.cmd.IdeFiles({ args = { folder } })
  local saved_tree = files.snapshot()
  files.focus()
  input(":clo<CR>")
  wait("Ex closed the file tree", function() return not files.root_window() end)
  assert(not files.snapshot().visible and files.snapshot().cwd == saved_tree.cwd)
  files.toggle("")
  wait("tree visible before split merge", function() return files.root_window() end)
  api.nvim_set_current_win(work)
  input(" lb")
  local retained = api.nvim_get_current_win()
  input(":q!<Esc>")
  assert(api.nvim_win_is_valid(retained) and api.nvim_win_is_valid(work))
  local active = api.nvim_get_current_buf()
  api.nvim_buf_set_lines(active, 0, -1, false, { "modified before merge" })
  input(":on!<CR>")
  assert(api.nvim_win_is_valid(retained) and not api.nvim_win_is_valid(work) and files.root_window())
  assert(vim.bo[active].modified)
  input(":wq<CR>")
  assert(api.nvim_get_current_win() == retained and not vim.bo[active].modified)
  local sidebar_before = files.root_window()
  local width_before = api.nvim_win_get_width(sidebar_before)
  input(":q!<CR>")
  assert(api.nvim_get_current_win() == retained and api.nvim_win_is_valid(retained))
  api.nvim_win_close(retained, true)
  wait("direct window close recovers the editing area", function() return terminals.editor_window() end)
  assert(files.root_window() == sidebar_before and api.nvim_win_get_width(sidebar_before) == width_before)
  assert(files.snapshot().cwd == saved_tree.cwd)
  input(" bc")
  input(" bc")
  wait("welcome after the final tab closes", welcome)
  assert(not vim.fn.getbufinfo({ buflisted = 1 })[1])
  assert(vim.fn.maparg("<Space>rx", "n") == "" and vim.fn.maparg("<Space>l<Right>", "n") ~= "")
  assert_visual_clipboard_mappings()
  preview_defaults.reset_all()
  vim.fn.delete(preview_defaults.path())
  vim.fn.delete(preview_defaults.path() .. ".lock", "rf")

end

api.nvim_create_autocmd("VimEnter", { once = true, callback = function()
  vim.schedule(function()
    local ok, err = xpcall(test, debug.traceback)
    if not ok then io.stderr:write(err, "\n"); vim.cmd.cquit() end
    print("Workspace UI checks passed.")
    if vim.env.RENORM_BROWSE_RESULT then
      -- The browser publishes its result from the normal exit callback.
      vim.defer_fn(function()
        io.stderr:write("Browser did not exit after the requested action\n")
        vim.cmd.cquit()
      end, 4000)
    else
      vim.cmd("qa!")
    end
  end)
end })
