local api, uv = vim.api, vim.uv
local function wait(description, predicate)
  assert(vim.wait(4000, predicate), description)
end

local function test()
  local terminals = require("renorm.terminals")
  local function welcome() return vim.bo.filetype == "renorm_welcome" end
  local function explorer() return Snacks.picker.get({ source = "explorer" })[1] end
  if vim.env.RENORM_BROWSE_RESULT then
    wait("shell browser", function() return explorer() and explorer().list.win:valid() end)
    local picker = explorer()
    if vim.env.RENORM_BROWSE_MODE == "folder" then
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
    assert(vim.wo[picker.list.win.win].winbar:find("New File%%T   %%2@"))
    local function create_with(key, name)
      local input = Snacks.input
      Snacks.input = function(_, callback) callback(name) end
      picker:action(picker.opts.win.list.keys[key][1])
      Snacks.input = input
    end
    local dir = picker:cwd() .. "/browser folder"
    create_with("A", "browser folder")
    wait("y expanded the new folder", function()
      local item = picker:current()
      return item and item.file == dir and item.open
    end)
    create_with("a", "browser.txt")
    wait("y revealed the new file", function()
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
    assert(vim.fn.getreg('"') == "project/browser folder/browser.txt")
    local key = vim.env.RENORM_TEST_BROWSER_KEY or "q"
    assert(picker:cwd() ~= dir, "selection changed the browsing directory")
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
  vim.cmd.IdeHelp()
  assert(vim.bo.filetype == "renorm_help")
  assert(vim.fn.maparg("<Space>wp", "n") ~= "", "help workspace key absent")
  vim.api.nvim_win_close(0, true)
  wait("default file tree", function() return explorer() and explorer().list.win:valid() end)
  assert(welcome(), "opening the sidebar stole focus")
  local picker = explorer()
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
  wait("tree refreshed", function()
    for item, index in picker:iter() do
      if item.file == path then picker.list:view(index); return true end
    end
  end)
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

  vim.fn.writefile({ ".ignored-folder/" }, root .. "/.gitignore")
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
  local opened
  preview.open = function(file) opened = file end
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
  local actions = {}
  menu.open = function(entries)
    for _, entry in ipairs(entries) do actions[entry.label] = entry.run end
  end
  vim.fn.getmousepos = function()
    return { winid = picker.list.win.win, line = picker.list:idx2row(index) }
  end
  assert(vim.fn.maparg("<RightMouse>", "n", false, true).callback() == "<Ignore>")
  vim.fn.getmousepos = getmousepos
  wait("PDF context menu", function() return actions["Open as Text"] end)
  menu.open = menu_open
  opened = nil
  actions.Open()
  assert(opened == pdf)
  opened = nil
  local editor = terminals.editor_window()
  local previous = api.nvim_win_get_buf(editor)
  actions["Open as Text"]()
  assert(opened == nil and api.nvim_get_current_win() == editor and api.nvim_buf_get_name(0) == pdf)
  assert(vim.bo.readonly and not vim.bo.modifiable and vim.bo.buflisted)
  assert(api.nvim_get_current_line() == "%PDF-1.7")
  local raw = api.nvim_get_current_buf()
  api.nvim_win_set_buf(editor, previous)
  api.nvim_buf_delete(raw, {})
  preview.open = preview_open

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
  files.toggle("")
  wait("sidebar opened", function() return explorer() and explorer().layout:valid() end)
  local sidebar = explorer().layout.root.win
  local normal_width = api.nvim_win_get_width(sidebar)
  explorer():action("renorm_fullscreen")
  assert(api.nvim_win_get_width(sidebar) > normal_width)
  assert(files.snapshot().width == normal_width)
  explorer():action("renorm_fullscreen")
  assert(api.nvim_win_get_width(sidebar) == normal_width)
  assert(files.focused())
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
  terminals.menu(api.nvim_get_current_buf())
  wait("file tab menu visible", function()
    return table.concat(api.nvim_buf_get_lines(0, 0, -1, false), "\n"):find("Close Other File Tabs", 1, true)
  end)
  require("renorm.menu").close()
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
  vim.o.columns, vim.o.lines = columns, lines
  local id = "0123456789"
  vim.fn.writefile({ vim.json.encode({ { id = id, name = "Test terminal", created = 1 } }) }, state .. "/terminals.json")
  terminals.select(id, true)
  wait("terminal selected", function() return vim.b.renorm_terminal_id == id end)
  vim.cmd.stopinsert()
  assert(vim.fn.maparg("<Space>tt", "t") == "", "workspace prefix invaded terminal buffer")
  terminals.menu(api.nvim_get_current_buf())
  wait("terminal tab menu exposes background and close actions", function()
    local text = table.concat(api.nvim_buf_get_lines(0, 0, -1, false), "\n")
    return text:find("Hide to Background", 1, true) and text:find("Close Terminal", 1, true)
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
  assert(vim.fn.maparg("<Space>pm", "n") == "")

  local function input(keys)
    api.nvim_feedkeys(api.nvim_replace_termcodes(keys, true, false, true), "mxt", false)
  end
  local work = api.nvim_get_current_win()
  input(":q!<Esc>")
  assert(api.nvim_get_current_win() == work and api.nvim_buf_get_name(0) == markdown)
  input(":qui!<CR>")
  assert(vim.fn.histget(":", -1) == "qui!")
  assert(api.nvim_get_current_win() == work and api.nvim_buf_get_name(0) == markdown)
  input(" ls")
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
  input(" bn")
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

  input(" bn")
  assert(api.nvim_get_current_win() == work and api.nvim_get_current_buf() == other_buf)
  input(" bp")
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
  local path_input = Snacks.input
  local draft = root .. "/named draft.txt"
  Snacks.input = function(_, callback) callback(draft) end
  input(" bs")
  Snacks.input = path_input
  assert(vim.fn.readfile(draft)[1] == "draft write" and not vim.bo.modified)
  assert(api.nvim_buf_get_name(0) == draft)
  api.nvim_buf_set_lines(0, 0, -1, false, { "unsaved" })
  input(":bd<CR>")
  input("c")
  wait("cancel file close", function() return api.nvim_get_current_win() == work end)
  assert(vim.bo.modified and vim.bo[unnamed].buflisted)
  vim.bo.readonly = true
  input(" bx")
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
  input(" lv")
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
  input(" bx")
  input(" bx")
  wait("welcome after the final tab closes", welcome)
  assert(not vim.fn.getbufinfo({ buflisted = 1 })[1])
  assert(vim.fn.maparg("<Space>rx", "n") == "" and vim.fn.maparg("<Space>l<Right>", "n") ~= "")

end

api.nvim_create_autocmd("VimEnter", { once = true, callback = function()
  vim.schedule(function()
    local ok, err = xpcall(test, debug.traceback)
    if not ok then io.stderr:write(err, "\n"); vim.cmd.cquit() end
    print("Workspace UI checks passed.")
    vim.cmd.qa()
  end)
end })
