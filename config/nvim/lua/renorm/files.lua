local M = {}
local tree, full, root, open_sidebar, suspend_pending
local state = { visible = true }
local deleted = {}
local pending_browse = setmetatable({}, { __mode = "k" })
local api = vim.api
local project = require("renorm.project")
local filetype = require("renorm.filetype")
local preview_defaults = require("renorm.preview_settings")
local creation = {
  { key = "a", action = "renorm_new_file", label = "New File" },
  { key = "A", action = "renorm_new_folder", label = "New Folder", directory = true },
}

local function parent(item)
  return item and (item.dir and item.file or vim.fs.dirname(item.file))
    or root or require("renorm.project").root()
end

local function single_name(name)
  return name and not (name:match("^%s*$") or name == "." or name == ".." or name:find("[/\\%c]"))
end

local function create(picker, base, entry, shell)
  require("renorm.dialog").input({ prompt = entry.label .. " in " .. vim.fn.fnamemodify(base, ":~") }, function(name)
    if not name then return end
    if not single_name(name) then
      vim.notify("Enter a single file or folder name.", vim.log.levels.ERROR)
      return
    end
    local path = vim.fs.joinpath(base, name)
    local ok, err, code
    if entry.directory then
      ok, err, code = vim.uv.fs_mkdir(path, 493)
    else
      local fd
      fd, err, code = vim.uv.fs_open(path, "wx", 438)
      if fd then ok, err, code = vim.uv.fs_close(fd) end
    end
    if not ok then
      vim.notify(code == "EEXIST" and ("Already exists: " .. path) or (err or "Could not create " .. path),
        vim.log.levels.ERROR)
      return
    end
    local function reveal(ignored)
      if picker.closed then return end
      if name:sub(1, 1) == "." then picker.opts.hidden = true end
      if ignored then picker.opts.ignored = true end
      local explorer = require("snacks.explorer.tree")
      if shell and not explorer:in_cwd(picker:cwd(), path) then picker:set_cwd(base) end
      explorer:refresh(base)
      explorer:open(entry.directory and path or base)
      require("snacks.explorer.actions").update(picker, { target = path, refresh = true })
    end
    if not picker.opts.ignored and Snacks.git.get_root(base) then
      vim.system({ "git", "check-ignore", "-q", "--", name }, { cwd = base }, function(result)
        vim.schedule(function() reveal(result.code == 0) end)
      end)
    else
      reveal(false)
    end
    if not shell and not entry.directory then
      local win = require("renorm.terminals").editor_window()
      if win and vim.api.nvim_win_is_valid(win) then
        vim.api.nvim_set_current_win(win)
        local ok_open, err_open = pcall(vim.cmd.edit, { args = { path } })
        if not ok_open then vim.notify(err_open, vim.log.levels.ERROR) end
      end
    end
  end)
end

function M.toolbar(index, _, button)
  if not creation[index] or button ~= "l" or not tree or tree.closed
    or vim.fn.getmousepos().winid ~= tree.list.win.win then return end
  local picker = tree
  local base = parent(picker:current())
  vim.schedule(function()
    if not picker.closed then create(picker, base, creation[index], vim.env.RENORM_BROWSE_RESULT ~= nil) end
  end)
end

local function request_save()
  if package.loaded["renorm.terminals"] then require("renorm.terminals").schedule_save() end
end

local function sidebar_width()
  local columns = vim.o.columns
  local normal = state.width or math.min(40, math.max(24, math.floor(columns * 0.36)))
  local reserve = 1
  for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
    if api.nvim_win_get_config(win).relative == "" and not vim.w[win].snacks_layout then
      reserve = reserve + math.max(2, vim.o.winminwidth + 1)
    end
  end
  return math.max(1, math.min(full and math.floor(columns * 0.7) or normal, columns - reserve))
end

local function sidebar()
  local width = sidebar_width()
  return { preset = "sidebar", preview = false, layout = { width = width, min_width = 1 } }
end

local function capture(picker)
  if not picker or picker.closed or not picker.list.win:valid() or picker.list:count() == 0 then return end
  state.cwd = picker:cwd()
  if not full and picker.layout:valid() then
    local actual = api.nvim_win_get_width(picker.layout.root.win)
    if actual ~= sidebar_width() and actual < vim.o.columns - 4 then state.width = actual end
  end
  if pending_browse[picker] or picker.input.filter.meta.searching then return end
  local current, top = picker:current(), picker.list:get(picker.list.top)
  state.selected = current and current.file
  state.top = top and top.file
  state.top_index = picker.list.top
  state.expanded = {}
  for path, node in pairs(require("snacks.explorer.tree").nodes) do
    if node.dir and node.open and (path == state.cwd or vim.startswith(path, state.cwd:gsub("/$", "") .. "/")) then
      table.insert(state.expanded, path)
    end
  end
  table.sort(state.expanded)
end

function M.snapshot()
  if not suspend_pending then capture(tree) end
  return vim.deepcopy(state)
end

function M.suspend()
  if tree and not tree.closed then
    capture(tree)
    suspend_pending = true
    tree:close()
    suspend_pending = false
  end
end

local update_title

local function resize()
  if not tree or tree.closed or not tree.layout:valid() then return end
  local win = tree.layout.root.win
  local width = sidebar_width()
  if api.nvim_win_get_width(win) ~= width then api.nvim_win_set_width(win, width) end
  if update_title then update_title(tree) end
end

local fullscreen = {
  preview = false,
  layout = { box = "vertical", width = 0, height = 0, border = "none",
    { win = "input", height = 1 },
    { win = "list" },
  },
}

local function browse_exit(action, directory)
  local function quit(discard)
    local publish
    if directory then
      publish = vim.api.nvim_create_autocmd("VimLeavePre", {
        once = true,
        callback = function()
          local file = assert(io.open(vim.env.RENORM_BROWSE_RESULT, "wb"))
          assert(file:write(action, "\0", directory, "\0"))
          assert(file:close())
        end,
      })
    end
    local ok, err = pcall(vim.cmd, discard and "qall!" or "qall")
    if publish then pcall(vim.api.nvim_del_autocmd, publish) end
    if not ok then vim.notify(err, vim.log.levels.ERROR) end
  end
  vim.schedule(function()
    local changed = {}
    for _, buf in ipairs(vim.api.nvim_list_bufs()) do
      if vim.bo[buf].modified then changed[buf] = vim.api.nvim_buf_get_changedtick(buf) end
    end
    if not next(changed) then return quit(false) end
    require("renorm.dialog").choose("Unsaved files in the browser",
      { { "Save", "s" }, { "Discard", "d" }, { "Cancel", "c" } }, function(choice)
        if choice ~= "Save" and choice ~= "Discard" then return end
        for _, buf in ipairs(vim.api.nvim_list_bufs()) do
          if vim.bo[buf].modified and changed[buf] ~= vim.api.nvim_buf_get_changedtick(buf) then
            return vim.notify("Files changed. Review them before exiting.", vim.log.levels.WARN)
          end
        end
        if choice == "Save" then
          local ok, err = pcall(vim.cmd.wall)
          if not ok then return vim.notify(err, vim.log.levels.ERROR) end
        end
        quit(choice == "Discard")
      end)
  end)
end

local function modified_under(paths)
  for _, buf in ipairs(vim.api.nvim_list_bufs()) do
    if vim.bo[buf].modified then
      local name = vim.api.nvim_buf_get_name(buf)
      for _, path in ipairs(paths) do
        if name == path or vim.startswith(name, path .. "/") then return name end
      end
    end
  end
end

local function can_change(picker, paths)
  paths = paths or vim.tbl_map(Snacks.picker.util.path, picker:selected({ fallback = true }))
  local modified = modified_under(paths)
  if modified then
    vim.notify("Save this buffer first: " .. modified, vim.log.levels.WARN)
    return
  end
  return paths
end

local function protects_root(path)
  for _, protected in ipairs({ project.root(), root or project.root() }) do
    for _, directory in ipairs({ protected, vim.uv.fs_realpath(protected) or protected }) do
      if path == directory or vim.startswith(directory, path:gsub("/$", "") .. "/") then return true end
    end
  end
end

local function trash_target(item)
  if type(item and item.file) ~= "string" or item.file == "" then return end
  local path = Snacks.picker.util.path(item)
  if not path or path:sub(1, 1) ~= "/" or path:find("%z") then return end
  local base = vim.fs.basename(path)
  if base == "" or base == "." or base == ".." then return end
  local directory = vim.uv.fs_realpath(vim.fs.dirname(path))
  if not directory then return end
  local target = vim.fs.joinpath(directory, base)
  local stat = vim.uv.fs_lstat(target)
  if not stat then return end
  if protects_root(path) or protects_root(target) then return end
  return target, stat
end

local function trash(picker, item)
  local path, stat = trash_target(item)
  if not path or not can_change(picker, { path }) then return end
  require("renorm.dialog").choose("Move to system Trash?\n" .. vim.fn.strtrans(path),
    { { "Move to Trash", "y" }, { "Cancel", "c" } }, function(choice)
      if choice ~= "Move to Trash" or picker.closed then return end
      local target, current = trash_target(item)
      if target ~= path or current.dev ~= stat.dev or current.ino ~= stat.ino then
        return vim.notify("The deletion target changed: " .. path, vim.log.levels.ERROR)
      end
      if not can_change(picker, { path }) then return end
      local entry, err = require("renorm.trash").put(path, stat)
      if entry then deleted[#deleted + 1] = entry end
      if not entry then vim.notify(err, vim.log.levels.ERROR) end
      if entry ~= nil then
        Snacks.bufdelete({ file = path, force = false })
        picker:action("explorer_update")
      end
    end, { click_to_choose = true })
end

local function undo_delete(picker)
  local entry = deleted[#deleted]
  if not entry then return end
  local ok, err = require("renorm.trash").restore(entry)
  if err then vim.notify(err, vim.log.levels.ERROR) end
  if ok then
    deleted[#deleted] = nil
    picker:action("explorer_update")
  end
end

local function relative_path(base, path)
  local from = vim.split(vim.fs.normalize(base), "/", { trimempty = true })
  local to = vim.split(vim.fs.normalize(path), "/", { trimempty = true })
  local shared = 0
  while from[shared + 1] and from[shared + 1] == to[shared + 1] do shared = shared + 1 end
  local parts = {}
  for _ = shared + 1, #from do parts[#parts + 1] = ".." end
  for index = shared + 1, #to do parts[#parts + 1] = to[index] end
  return #parts > 0 and table.concat(parts, "/") or "."
end

local function tree_title(cwd, columns)
  local path = relative_path(project.root(), cwd)
  local title = "Tree · " .. vim.fn.strtrans(path)
  local width = math.max(1, columns - 4)
  if vim.fn.strdisplaywidth(title) <= width then return title end
  path = vim.fn.strtrans(path)
  while vim.fn.strdisplaywidth(path) >= width do
    path = vim.fn.strcharpart(path, 1)
  end
  return "…" .. path
end

update_title = function(picker)
  local width = picker.layout:valid() and api.nvim_win_get_width(picker.layout.root.win) or sidebar_width()
  picker.title = tree_title(picker:cwd(), width)
  picker:update_titles()
end

local function browse_here(picker, path, target)
  local directory = project.browse_directory(path)
  if not directory then
    vim.notify("Browse to a directory inside the project", vim.log.levels.WARN)
    return
  end
  local changed = picker:cwd() ~= directory
  if changed then
    picker:set_cwd(directory)
    state.cwd, state.selected, state.top, state.top_index, state.expanded = directory, nil, nil, nil, nil
    update_title(picker)
  end
  if changed or target then
    local pending = pending_browse[picker]
    pending_browse[picker] = { target = target }
    if not pending then
      vim.schedule(function()
        local request = pending_browse[picker]
        pending_browse[picker] = nil
        if picker.closed then return end
        if request.target then
          require("snacks.explorer.tree"):show(request.target)
          require("snacks.explorer.actions").update(picker, { target = request.target, refresh = true })
        else
          picker.list:set_target(1, 1, { force = true })
          if picker.input.filter.meta.searching then picker.input:set("", "") end
          picker:find()
        end
      end)
    end
  end
  request_save()
  return directory
end

local function copy_path(item, relative)
  if not item then return end
  local base = vim.env.RENORM_BROWSE_RESULT and root or project.root()
  local path = relative and relative_path(base, item.file) or item.file
  vim.fn.setreg('"', path)
  vim.fn.setreg("+", path)
  vim.notify("Copied " .. path)
end

local function same_path_entry(path, previous)
  local current = vim.uv.fs_lstat(path)
  if not current or not previous then return current == previous end
  return current.dev == previous.dev and current.ino == previous.ino
    and vim.deep_equal(current.mtime, previous.mtime)
end

local function canonical_entry(path)
  local parent_path = vim.fs.dirname(path)
  if not parent_path or parent_path == path then return path end
  local real = vim.uv.fs_realpath(parent_path)
  if real then return vim.fs.joinpath(real, vim.fs.basename(path)) end
  return vim.fs.joinpath(canonical_entry(parent_path), vim.fs.basename(path))
end

local function change_paths(picker, moves, target_dir)
  local paths, conflicts = {}, {}
  for _, move in ipairs(moves) do
    local from, to = canonical_entry(move.from), canonical_entry(move.to)
    if protects_root(move.from) or protects_root(from) or protects_root(move.to) or protects_root(to)
      or from == to or vim.startswith(to, from .. "/") then
      return vim.notify("Invalid move: " .. move.from .. " → " .. move.to, vim.log.levels.WARN)
    end
    move.source, move.target = vim.uv.fs_lstat(move.from), vim.uv.fs_lstat(move.to)
    move.real_from, move.real_to = from, to
    if not move.source then return end
    if move.target then conflicts[#conflicts + 1] = move.to end
    vim.list_extend(paths, { move.from, move.to, from, to })
  end
  if #moves == 0 or not can_change(picker, paths) then return end
  local function apply()
    if picker.closed or not can_change(picker, paths) then return end
    for _, move in ipairs(moves) do
      if canonical_entry(move.from) ~= move.real_from or canonical_entry(move.to) ~= move.real_to
        or not same_path_entry(move.from, move.source) or not same_path_entry(move.to, move.target) then
        return vim.notify("A path changed. Review the move and try again.", vim.log.levels.WARN)
      end
    end
    local explorer = require("snacks.explorer.tree")
    local target
    local cwd = picker:cwd()
    for _, move in ipairs(moves) do
      local node = explorer:node(move.from)
      local parent_path = vim.fs.dirname(move.to)
      local ok, err = pcall(vim.fn.mkdir, parent_path, "p")
      if ok then
        Snacks.rename.on_rename_file(move.from, move.to, function()
          if not can_change(picker, { move.to, move.real_to }) then
            ok, err = false, "The destination has unsaved changes."
            return
          end
          ok, err = vim.uv.fs_rename(move.from, move.to)
          if not ok then return end
          for _, buf in ipairs(api.nvim_list_bufs()) do
            local name = api.nvim_buf_is_valid(buf) and api.nvim_buf_get_name(buf) or ""
            local old = move.from
            if name == move.real_from or vim.startswith(name, move.real_from .. "/") then old = move.real_from end
            if name ~= "" and vim.bo[buf].buftype == "" and (name == old or vim.startswith(name, old .. "/")) then
              local new = move.to .. name:sub(#old + 1)
              local replaced = vim.fn.bufnr(new)
              if replaced > 0 and replaced ~= buf then
                if vim.env.RENORM_WORKSPACE and not vim.env.RENORM_BROWSE_RESULT then
                  require("renorm.terminals").replace_file_tab(replaced, buf)
                else
                  for _, win in ipairs(vim.fn.win_findbuf(replaced)) do api.nvim_win_set_buf(win, buf) end
                  api.nvim_buf_delete(replaced, { force = true })
                end
              end
              api.nvim_buf_set_name(buf, new)
            end
          end
        end)
      end
      if not ok then
        vim.notify(tostring(err), vim.log.levels.ERROR)
        break
      end
      explorer:refresh(vim.fs.dirname(move.from))
      explorer:refresh(parent_path)
      if node and node.open and move.source.type == "directory" then explorer:open(move.to) end
      if cwd == move.from or vim.startswith(cwd, move.from .. "/") then
        cwd = move.to .. cwd:sub(#move.from + 1)
      end
      if explorer:in_cwd(cwd, move.to) then target = move.to end
    end
    picker.list:set_selected()
    if cwd ~= picker:cwd() then
      if vim.env.RENORM_BROWSE_RESULT then
        picker:set_cwd(cwd)
      else
        browse_here(picker, project.browse_directory(cwd) or project.root())
      end
    end
    require("snacks.explorer.actions").update(picker, { target = target, refresh = true })
  end
  if #conflicts > 0 then
    require("renorm.dialog").confirm("Replace " .. #conflicts .. " existing path(s):\n" .. table.concat(conflicts, "\n"), apply)
  elseif target_dir then
    require("renorm.dialog").confirm("Move " .. #moves .. " selected path(s) to " .. target_dir .. "?", apply)
  else
    apply()
  end
end

local function destination(value)
  local path = vim.fs.normalize(value)
  if not vim.startswith(path, "/") then
    path = vim.fs.joinpath(vim.env.RENORM_BROWSE_RESULT and root or project.root(), path)
  end
  return vim.fs.normalize(path)
end

local function prompt_change(picker, item, moving)
  if not item then return end
  local from = Snacks.picker.util.path(item)
  if not from or protects_root(from) then
    return vim.notify("Cannot change the starting directory or its parents.", vim.log.levels.WARN)
  end
  if not can_change(picker, { from }) then return end
  require("renorm.dialog").input({
    prompt = moving and "Move to folder or full path" or "Rename",
    default = moving and from or vim.fs.basename(from),
    completion = moving and "file" or nil,
  }, function(value)
    if not value or value == "" or value:find("%z") then return end
    if not moving and not single_name(value) then
      return vim.notify("Enter a single file or folder name.", vim.log.levels.WARN)
    end
    local to = moving and destination(value) or vim.fs.joinpath(vim.fs.dirname(from), value)
    if moving and to ~= from and (vim.fn.isdirectory(to) == 1 or value:sub(-1) == "/") then
      to = vim.fs.joinpath(to, vim.fs.basename(from))
    end
    if to == from then return vim.notify("The path is unchanged.") end
    change_paths(picker, { { from = from, to = to } })
  end)
end

local function move(picker, item)
  local selected = picker:selected()
  if #selected == 0 then return prompt_change(picker, item, true) end
  local sources = {}
  for _, entry in ipairs(selected) do
    local from = Snacks.picker.util.path(entry)
    local covered = vim.iter(selected):any(function(other)
      local ancestor = Snacks.picker.util.path(other)
      return other.dir and vim.startswith(from, ancestor .. "/")
    end)
    if not covered then sources[#sources + 1] = { path = from, item = entry } end
  end

  local function move_into(target)
    local moves, destinations = {}, {}
    for _, source in ipairs(sources) do
      local to = vim.fs.joinpath(target, vim.fs.basename(source.path))
      if destinations[to] then
        return vim.notify("Multiple paths have the same destination: " .. to, vim.log.levels.WARN)
      end
      destinations[to] = true
      if to ~= source.path then moves[#moves + 1] = { from = source.path, to = to } end
    end
    if #moves == 0 then return vim.notify("Already in " .. target) end
    change_paths(picker, moves, target)
  end

  -- A click on the selection identifies the source, not the destination.
  local target = parent(item)
  local here = vim.iter(sources):any(function(source)
    return source.path == target or (item and source.path == item.file)
      or vim.startswith(target, source.path .. "/")
  end)
  if here or vim.iter(sources):all(function(source) return vim.fs.dirname(source.path) == target end) then
    if #sources == 1 then return prompt_change(picker, sources[1].item, true) end
    return require("renorm.dialog").input({
      prompt = "Move " .. #sources .. " items to folder", completion = "dir",
    }, function(value)
      if value and value ~= "" and not value:find("%z") then move_into(destination(value)) end
    end)
  end
  move_into(target)
end

local function movable(item)
  return item and item.file and not protects_root(item.file)
end

local node_actions = {
  { key = "y", id = "renorm_copy_relative", label = "Copy Relative Path", run = function(_, item) copy_path(item, true) end },
  { key = "Y", id = "renorm_copy_path", label = "Copy Absolute Path", run = function(_, item) copy_path(item, false) end },
  { key = "r", id = "renorm_rename", label = "Rename", enabled = movable, run = function(picker, item) prompt_change(picker, item, false) end },
  { key = "m", id = "renorm_move", label = "Move", run = move,
    enabled = function(item, picker) return movable(item) or #picker:selected() > 0 end },
  { key = "d", id = "renorm_trash", label = "Move to Trash", run = trash, enabled = trash_target },
  { key = "u", id = "renorm_undo_delete", label = "Undo Delete", run = undo_delete,
    enabled = function() return #deleted > 0 end },
}

local navigation = {
  { key = ".", id = "renorm_browse_here", label = "Browse Here" },
  { key = "<BS>", id = "renorm_browse_parent", label = "Browse Parent" },
  { key = "R", id = "renorm_browse_root", label = "Reset to Initial Root" },
}

local function navigate(picker, path)
  if not path then return end
  if vim.env.RENORM_BROWSE_RESULT then
    if picker:cwd() == path then return end
    picker:set_cwd(path)
    picker.list:set_target(1, 1, { force = true })
    if picker.input.filter.meta.searching then picker.input:set("", "") end
    picker:find()
  else
    browse_here(picker, path)
  end
end

local function file_path(item)
  return item and not item.dir and Snacks.picker.util.path(item) or nil
end

local function media(kind)
  return kind == "image" or kind == "pdf"
end

local function previewable(kind)
  return media(kind) or kind == "document" or kind == "spreadsheet"
end

local function edit_file(path, as_text)
  local win = require("renorm.terminals").editor_window()
  if not win then return end
  api.nvim_set_current_win(win)
  local ok, err
  if as_text then
    ok, err = pcall(vim.cmd.view, { args = { path }, mods = { noautocmd = true }, magic = { file = false } })
    if ok then
      vim.bo.readonly = true
      vim.bo.modifiable = false
      api.nvim_exec_autocmds("BufEnter", { buffer = api.nvim_get_current_buf() })
    end
  else
    ok, err = pcall(vim.cmd.edit, { args = { path }, magic = { file = false } })
  end
  if not ok then vim.notify(err, vim.log.levels.ERROR) end
end

function M.open_file(path, edit, before_preview, options)
  local kind = path and filetype.classify(path)
  local editable = kind and filetype.editable(kind)
  local choice = path and not editable and not vim.env.RENORM_BROWSE_RESULT
    and preview_defaults.get(path) or nil
  if choice == "disabled" then
    return vim.notify("Opening is disabled for ." .. vim.fn.fnamemodify(path, ":e"):lower() .. " files.",
      vim.log.levels.INFO)
  elseif choice == "pdf" or choice == "markdown" then
    local allowed, feature = require("renorm.preview").allowed(path, choice)
    if not allowed then return require("renorm.features").notify(feature) end
    if before_preview then before_preview() end
    return require("renorm.preview").open(path, choice)
  end
  if previewable(kind) and not vim.env.RENORM_BROWSE_RESULT then
    local allowed, feature = require("renorm.preview").allowed(path, "auto")
    if not allowed then return require("renorm.features").notify(feature) end
    if before_preview then before_preview() end
    require("renorm.preview").open(path)
  elseif path and not filetype.editable(kind) then
    vim.notify("This file cannot be opened as text.", vim.log.levels.INFO)
  else
    require("renorm.file_tabs").open(path, edit, options)
  end
end

local function edit_source(path)
  if not path then return end
  edit_file(path, not filetype.editable(filetype.classify(path)))
end

local function protect_finder_close(picker)
  local finder = picker.finder
  local close = finder.close
  -- Older finder callbacks share the task slot. Leave it observably aborted
  -- after closing, when the picker releases its matcher.
  function finder:close()
    close(self)
    self.task = setmetatable({ aborted = function() return true end }, { __index = self.task })
  end
end

function M.search_confirm(picker, item, action)
  local selected = picker:selected({ fallback = true })
  local path = file_path(selected[1])
  if #selected > 1 then
    for _, entry in ipairs(selected) do
      local selected_path = file_path(entry)
      if selected_path and not filetype.editable(filetype.classify(selected_path)) then
        return vim.notify("Select preview and binary files individually.", vim.log.levels.INFO)
      end
    end
  end
  M.open_file(path, function()
    Snacks.picker.actions.jump(picker, item, action)
  end, function()
    protect_finder_close(picker)
    picker:close()
  end, { permanent = #selected > 1 or (action and action.cmd ~= nil) })
end

local function context_actions(picker, item, mouse)
  if picker.closed then return end
  local entries = {}
  local function add(key, label, run)
    entries[#entries + 1] = { key = key, label = label, run = function()
      if not picker.closed then run() end
    end }
  end
  local path = file_path(item)
  local kind = path and filetype.classify(path)
  if item.dir then
    add("<CR>", "Expand / Collapse", function() picker.opts.actions.renorm_open(picker, item) end)
  elseif path then
    if vim.env.RENORM_BROWSE_RESULT then
      add("<CR>", "Open", function() picker.opts.actions.renorm_open(picker, item) end)
    else
      add("e", filetype.editable(kind) and "Edit" or "View as Text", function() edit_source(path) end)
    end
  end
  if path and not vim.env.RENORM_BROWSE_RESULT then
    add("P", "Preview", function() picker.opts.actions.renorm_preview(picker, item) end)
    local preview = require("renorm.preview")
    if filetype.preview(path, "pdf") then
      add(nil, "Preview as PDF", function() preview.open(path, "pdf") end)
    end
    if filetype.preview(path, "markdown") then
      add(nil, "Preview as Markdown", function() preview.open(path, "markdown") end)
    end
    if filetype.preview(path, "live") then
      add(nil, "Live Preview", function() preview.open(path, "live") end)
    end
    if vim.fn.fnamemodify(path, ":e"):lower() == "typ" then
      add(nil, "Compile", function() require("renorm.compile").compile(path) end)
    end
  end
  for _, entry in ipairs(creation) do
    add(entry.key, entry.label, function() create(picker, parent(item), entry, vim.env.RENORM_BROWSE_RESULT ~= nil) end)
  end
  for _, entry in ipairs(node_actions) do
    if not entry.enabled or entry.enabled(item, picker) then
      add(entry.key, entry.label, function() entry.run(picker, item) end)
    end
  end
  local boundary = vim.env.RENORM_BROWSE_RESULT and "/" or project.root()
  for _, entry in ipairs(navigation) do
    if (entry.key == "." and item.dir and item.file ~= picker:cwd())
      or (entry.key == "R" and picker:cwd() ~= root)
      or (entry.key == "<BS>" and picker:cwd() ~= boundary) then
      add(entry.key, entry.label, function()
        picker.opts.actions[entry.id](picker, item)
        picker:focus("list")
      end)
    end
  end
  if vim.env.RENORM_BROWSE_RESULT then
    add("o", "Open as Project", function() browse_exit("open", parent(item)) end)
  end
  require("renorm.menu").open(entries, mouse)
end

function M.copy(path, relative)
  copy_path({ file = path }, relative)
end

function M.shortcut_lines()
  if not vim.env.RENORM_WORKSPACE then return {} end
  local lines = { "Enter / l    Open or expand", "e    Edit source / view raw text", "P    Preview",
    "Tab / Shift-Tab / Ctrl-a    Select items",
    "Ctrl-y / c / p    Collect paths / Copy files / Paste files" }
  for _, entries in ipairs({ creation, node_actions, navigation }) do
    for _, entry in ipairs(entries) do lines[#lines + 1] = entry.key .. " in tree    " .. entry.label end
  end
  return lines
end

local function button(index, text)
  return "%" .. index .. "@v:lua.require'renorm.files'.toolbar@" .. text .. "%T"
end

function M.browse_header()
  local width = vim.o.columns
  local hint, gap = "q cd   o open project   Esc cancel", "   "
  local labels = { "New File", "New Folder" }
  if width < 64 then
    hint, gap, labels = "q cd  o open  Esc cancel", "  ", { "file", "folder" }
  end
  if width < 44 then
    hint, gap, labels = "q cd o open Esc", " ", { "file", "dir" }
  end
  if width < 30 then hint, labels = "q o Esc", {} end
  local remaining = width - #hint
  for i, entry in ipairs(creation) do
    local text = entry.key .. (labels[i] and " " .. labels[i] or "")
    hint = hint .. gap .. button(i, text)
    remaining = remaining - #gap - #text
  end
  for _, action in ipairs({ "/ search", "r rename", "m move", "d trash", "u undo", "Tab select", ". enter", "R reset" }) do
    remaining = remaining - #gap - #action
    if remaining < 0 then break end
    hint = hint .. gap .. action
  end
  return hint
end

function M.setup(directory)
  root = directory or require("renorm.project").root()
  -- A right-click can hit the tree while the editor still has focus.
  for _, key in ipairs({ "<RightMouse>", "<2-RightMouse>", "<3-RightMouse>", "<4-RightMouse>" }) do
    vim.keymap.set({ "n", "i", "t" }, key, function()
      local mouse = vim.fn.getmousepos()
      local picker = tree
      if vim.env.RENORM_BROWSE_MODE == "folder" or not picker or picker.closed
        or mouse.winid ~= picker.list.win.win then return key end
      local index = mouse.line > 0 and picker.list:row2idx(mouse.line)
      local item = index and picker.list:get(index)
      if item then
        vim.schedule(function()
          if not picker.closed then
            picker.list:view(index)
            context_actions(picker, item, mouse)
          end
        end)
      end
      return "<Ignore>"
    end, { expr = true, desc = "File tree context menu" })
  end
  local group = api.nvim_create_augroup("RenormSidebar", { clear = true })
  api.nvim_create_autocmd({ "ModeChanged", "WinEnter" }, { group = group, callback = function()
    if not tree or tree.closed or api.nvim_get_current_win() ~= tree.list.win.win then return end
    local mode = api.nvim_get_mode().mode:sub(1, 1)
    if mode == "i" or mode == "R" then
      vim.cmd.stopinsert()
    elseif mode == "v" or mode == "V" or mode == "\22" or mode == "s" or mode == "S" or mode == "\19" then
      vim.cmd.normal({ args = { "\27" }, bang = true })
    end
  end })
  if not vim.env.RENORM_WORKSPACE then return end
  api.nvim_create_autocmd("TabLeave", { group = group, callback = M.suspend })
  api.nvim_create_autocmd("TabEnter", { group = group, callback = function()
    vim.schedule(function() if state.visible and open_sidebar then open_sidebar(false) end end)
  end })
  api.nvim_create_autocmd("VimResized", { group = group, callback = function() vim.schedule(resize) end })
  api.nvim_create_autocmd("WinResized", { group = group, callback = function()
    if full or not tree or tree.closed or not tree.layout:valid() then return end
    local win = tree.layout.root.win
    if not vim.tbl_contains(vim.v.event.windows or {}, win) then return end
    local width = api.nvim_win_get_width(win)
    update_title(tree)
    if width ~= sidebar_width() and width < vim.o.columns - 4 then
      state.width = width
      request_save()
    end
  end })
end

local function options(cwd, shell)
  local keys = {
    ["<CR>"] = "renorm_open",
    ["<2-LeftMouse>"] = "renorm_open",
    l = "renorm_open",
    P = not shell and "renorm_preview" or false,
    ["<a-p>"] = false,
    ["<S-CR>"] = "renorm_pick_window",
    ["<c-s>"] = "renorm_open_split",
    ["<c-v>"] = "renorm_normal",
    F = not shell and "renorm_fullscreen" or false,
    q = "renorm_close",
    ["<Esc>"] = "renorm_cancel",
    D = false,
    o = "renorm_normal",
    ["<c-t>"] = false,
  }
  for _, key in ipairs({ "i", "a", "A", "o", "O", "s", "S", "c", "C", "R", "gR", "gi",
    "gI", "gv", "v", "V", "<C-v>", "<Insert>", "<LeftDrag>", "<MiddleMouse>", "P" }) do
    if keys[key] == nil then keys[key] = "renorm_normal" end
  end
  if shell then keys.P = "renorm_normal" end
  local folder = shell and vim.env.RENORM_BROWSE_MODE == "folder"
  local standalone = shell and not folder
  local function focus_main()
    local win = require("renorm.terminals").editor_window()
    if win then api.nvim_set_current_win(win) end
  end
  local actions = {}
  local toolbar = {}
  if shell or vim.env.RENORM_WORKSPACE then
    for i, entry in ipairs(creation) do
      keys[entry.key] = { entry.action, desc = entry.label }
      actions[entry.action] = function(picker, item) create(picker, parent(item), entry, shell) end
      if not shell then toolbar[i] = button(i, entry.label) end
    end
  end
  for _, entry in ipairs(node_actions) do
    if entry.id then
      keys[entry.key] = { entry.id, desc = entry.label }
      actions[entry.id] = entry.run
    end
  end
  for _, entry in ipairs(navigation) do keys[entry.key] = entry.id end
  keys["<C-y>"] = { "explorer_yank", mode = { "n", "x" }, desc = "Collect paths for Paste" }
  if shell then
    keys.q = not folder and "renorm_browse_cd" or false
    keys.Q = "renorm_cancel"
    keys.o = "renorm_browse_project"
  else
    keys["<leader>/"] = "renorm_project_grep"
    keys.e = "renorm_edit_source"
  end
  if folder then
    for _, key in ipairs({ "a", "A", "P", "d", "u", "r", "m", "c", "p", "y", "Y", "<C-y>", "X", "<leader>/" }) do keys[key] = false end
    for _, key in ipairs({ "a", "A", "P", "c" }) do keys[key] = "renorm_normal" end
    toolbar = {}
  end
  local header = table.concat(toolbar, "   ")
  if shell then
    header = folder and "o open   Esc cancel" or "%{%v:lua.require'renorm.files'.browse_header()%}"
  end
  local tree_options = shell and { follow_file = false, hidden = false, ignored = true }
    or require("renorm.settings").explorer()
  return {
    cwd = cwd,
    title = not shell and tree_title(cwd, sidebar_width()) or (folder and "Browse" or "Files"),
    transform = function(item, ctx)
      if folder then return item.dir == true end
      if standalone and ctx.filter.meta.searching then
        if not item.dir then return false end
        item.text = vim.fs.basename(item.file)
        return item
      end
    end,
    follow_file = tree_options.follow_file,
    diagnostics = not shell,
    git_status = not shell,
    watch = not shell,
    hidden = tree_options.hidden,
    ignored = tree_options.ignored,
    layout = shell and fullscreen or sidebar,
    on_change = not shell and function() request_save() end or nil,
    on_close = function(picker)
      protect_finder_close(picker)
      if not shell and not suspend_pending then
        capture(picker)
        state.visible = false
        full = false
        request_save()
      end
    end,
    win = {
      list = { keys = keys, wo = header ~= "" and { winbar = header } or nil },
      input = { keys = {
        ["<CR>"] = { "renorm_open", mode = { "n", "i" } },
        ["<Esc>"] = { "renorm_cancel", mode = { "n", "i" } },
      } },
    },
    actions = vim.tbl_extend("force", actions, {
      renorm_open = function(picker, item)
        if folder and (not item or not item.dir) then return end
        local path = file_path(item)
        M.open_file(path, function()
          if path and not shell and not picker.input.filter.meta.searching then
            edit_file(path)
          else
            require("snacks.explorer.actions").actions.confirm(picker, item)
          end
        end)
      end,
      renorm_open_split = function(picker, item)
        if not folder and file_path(item) then M.search_confirm(picker, item, { cmd = "split" }) end
      end,
      renorm_pick_window = function(picker, item, action)
        local path = file_path(item)
        if folder or not path then return end
        M.open_file(path, function()
          if not Snacks.picker.actions.pick_win(picker, item, action) then
            M.search_confirm(picker, item, action)
          end
        end, nil, { permanent = true })
      end,
      renorm_normal = function() end,
      renorm_preview = function(_, item)
        if shell then return end
        local path = file_path(item)
        if path then require("renorm.preview").open_preferred(path) end
      end,
      renorm_edit_source = function(_, item)
        if shell then return end
        edit_source(file_path(item))
      end,
      renorm_fullscreen = function(picker)
        if shell then return end
        full = not full
        resize()
      end,
      renorm_close = function(picker) if shell then picker:close() else focus_main() end end,
      renorm_browse_here = function(picker, item)
        if item and item.dir then navigate(picker, Snacks.picker.util.path(item)) end
      end,
      renorm_browse_parent = function(picker)
        if shell or picker:cwd() ~= project.root() then navigate(picker, vim.fs.dirname(picker:cwd())) end
      end,
      renorm_browse_root = function(picker) navigate(picker, shell and root or project.root()) end,
      renorm_project_grep = function() require("renorm.keys").run("grep") end,
      renorm_browse_cd = function(picker)
        browse_exit("cd", picker:cwd())
      end,
      renorm_browse_project = function(picker)
        browse_exit("open", picker:cwd())
      end,
      renorm_cancel = function(picker)
        if api.nvim_get_current_win() == picker.input.win.win then
          if standalone then
            picker:focus("list")
          elseif picker.input.filter.meta.searching then
            require("snacks.explorer.actions").update(picker)
          else
            picker.input:set("", "")
            picker:focus("list")
          end
        elseif standalone and picker.input.filter.meta.searching then
          require("snacks.explorer.actions").update(picker)
        elseif shell then
          browse_exit()
        else
          focus_main()
        end
      end,
    }),
  }
end

open_sidebar = function(focus, reveal)
  if tree and not tree.closed then return tree end
  local cwd = project.browse_directory(state.cwd) or project.root()
  state.cwd = cwd
  state.width = state.width or math.min(40, math.max(24, math.floor(vim.o.columns * 0.36)))
  local opts = options(cwd, false)
  opts.focus = focus and "list" or false
  local saved = vim.deepcopy(state)
  local nodes = require("snacks.explorer.tree")
  if opts.follow_file and not reveal and vim.bo.buftype == "" then
    local file = api.nvim_buf_get_name(0)
    if nodes:in_cwd(cwd, file) and project.contains(file) then saved.selected = file end
  end
  for _, path in ipairs(saved.expanded or {}) do
    if type(path) == "string" and nodes:in_cwd(cwd, path) and project.browse_directory(path) then
      nodes:find(path).open = true
    end
  end
  opts.on_show = function(picker)
    vim.schedule(function()
      if picker.closed then return end
      picker:find({ on_done = function()
        if picker.closed then return end
        local indexes = {}
        for item, index in picker:iter() do indexes[item.file] = index end
        local path = saved.selected
        while path and not indexes[path] and path ~= "/" do path = vim.fs.dirname(path) end
        picker.list:view(indexes[path] or 1, indexes[saved.top] or saved.top_index)
      end })
    end)
  end
  state.visible = true
  tree = Snacks.explorer(opts)
  return tree
end

function M.restore(saved)
  state = { visible = true }
  full = false
  if type(saved) == "table" then
    for _, key in ipairs({ "cwd", "selected", "top" }) do
      if type(saved[key]) == "string" and vim.startswith(saved[key], "/") then state[key] = saved[key] end
    end
    state.cwd = project.browse_directory(state.cwd) or project.root()
    for _, key in ipairs({ "width", "top_index" }) do
      if type(saved[key]) == "number" and saved[key] > 0 then state[key] = math.floor(saved[key]) end
    end
    if type(saved.expanded) == "table" then state.expanded = saved.expanded end
    state.visible = saved.visible ~= false
  end
  if state.visible then open_sidebar(false) end
end

function M.toggle(cwd)
  if tree and not tree.closed then
    if cwd and cwd ~= "" then
      if browse_here(tree, cwd) then tree:focus("list") end
    else
      if vim.env.RENORM_WORKSPACE and M.focused() and tree.layout:valid() then
        local source = api.nvim_get_current_win()
        local close = tree.layout.opts.on_close
        local resume
        -- The layout's close callback runs after the picker destroys its windows and buffers.
        tree.layout.opts.on_close = function(layout)
          if close then close(layout) end
          if resume then resume() end
        end
        tree:close()
        local win, buf = api.nvim_get_current_win(), api.nvim_get_current_buf()
        if win ~= source then resume = require("renorm.terminals").prepare_tree_resume(win, buf) end
      else
        tree:close()
      end
    end
  else
    if cwd and cwd ~= "" then
      local directory = project.browse_directory(cwd)
      if not directory then return vim.notify("Browse to a directory inside the project", vim.log.levels.WARN) end
      state.cwd = directory
    end
    open_sidebar(true)
  end
  request_save()
end

function M.reveal(path)
  local real = project.contains(path)
  if not real then return vim.notify("This file is outside the project tree", vim.log.levels.INFO) end
  local nodes = require("snacks.explorer.tree")
  local project_root = project.root()
  if not nodes:in_cwd(project_root, path) then path = real end
  local cwd = project.browse_directory(state.cwd) or project_root
  if not nodes:in_cwd(cwd, path) then cwd = project_root end
  if tree and not tree.closed then
    browse_here(tree, cwd, path)
    tree:focus("list")
  else
    state.cwd, state.selected = cwd, path
    nodes:show(path)
    open_sidebar(true, true)
  end
end

function M.browse(cwd)
  vim.opt.laststatus = 0
  vim.opt.showtabline = 0
  vim.opt.shadafile = "NONE"
  M.setup(vim.fs.normalize(vim.fn.fnamemodify(cwd or ".", ":p")))
  tree = Snacks.explorer(options(root, true))
end

function M.root_window()
  if tree and not tree.closed and tree.layout:valid() then return tree.layout.root.win end
end

function M.close_sidebar()
  if tree and not tree.closed then tree:close() end
end

function M.is_sidebar(win)
  return tree and not tree.closed and
    (win == M.root_window() or win == tree.list.win.win or win == tree.input.win.win)
end

function M.focus()
  if M.root_window() then tree:focus("list") end
end

function M.restore_width()
  resize()
end

function M.resize_width(delta)
  if not tree or tree.closed or not tree.layout:valid() or full then return false end
  local win = tree.layout.root.win
  local before = api.nvim_win_get_width(win)
  state.width = before + delta
  resize()
  local after = api.nvim_win_get_width(win)
  state.width = after
  request_save()
  return after ~= before
end

function M.focused()
  if not tree or tree.closed then return false end
  return M.is_sidebar(api.nvim_get_current_win())
end

function M.selected_path()
  if not tree or tree.closed then return end
  local item = tree:current()
  if not item or item.dir then return end
  local path = Snacks.picker.util.path(item)
  if path and path:sub(1, 1) == "/" then return path end
end

function M.refresh()
  if tree and not tree.closed then tree:action("explorer_update") end
end

return M
