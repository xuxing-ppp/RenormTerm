local M = {}
local api = vim.api
local dialog = require("renorm.dialog")
local welcome = require("renorm.welcome")
local workspace = vim.env.RENORM_WORKSPACE
local terminal_buffers, native_buffers, records, order = {}, {}, {}, {}
local attach_pending, restoring, zoom
local recent, members = {}, {}
local unzoom, choose_client, reconcile_layout, file_label
local closed_windows = {}
local restore_pending = {}
local layout_protected = false
local refreshed, scheduled = false, false
local save_timer
local pointer, terminal_exit
local tab_press
local last_click
local tab_order = {}
local history_request
local focused_win, focused_buf
local titles = {}
local title_scheduled
local quiet_input

-- The attach client of a persistent terminal is alive in this buffer.
local function persistent(buf)
  return api.nvim_buf_is_valid(buf) and vim.bo[buf].buftype == "terminal"
    and vim.b[buf].renorm_client and not vim.b[buf].renorm_closed
end

-- A user terminal buffer owned directly by Neovim: RenormTerm-created or raw
-- :terminal. Auxiliary terminals are unlisted and stay out of the tab model.
local function native(buf)
  return type(buf) == "number" and api.nvim_buf_is_valid(buf) and vim.bo[buf].buflisted
    and vim.bo[buf].buftype == "terminal" and not vim.b[buf].renorm_terminal_id
end

local function native_id(buf)
  return api.nvim_buf_is_valid(buf) and vim.b[buf].renorm_native_id or nil
end

-- Any live terminal that can accept input. Liveness is tracked from TermClose
-- so input and focus paths need no job-status queries.
local function terminal(buf)
  return api.nvim_buf_is_valid(buf) and vim.bo[buf].buftype == "terminal"
    and not vim.b[buf].renorm_closed and (vim.b[buf].renorm_client or native(buf))
end

local function is_normal(mode)
  return mode == "n" or mode == "nt"
end

local function resume_if_idle(buf, from_click)
  if terminal(buf) and is_normal(api.nvim_get_mode().mode)
    and (from_click or not vim.b[buf].renorm_browsing) then
    if from_click then vim.b[buf].renorm_browsing = nil end
    vim.cmd.startinsert()
  end
end

local function resume_input(win, buf, from_tree)
  vim.schedule(function()
    if api.nvim_get_current_win() ~= win or api.nvim_get_current_buf() ~= buf then return end
    if tab_press then return end
    if from_tree and (pointer or api.nvim_win_get_config(win).relative ~= "") then return end
    resume_if_idle(buf)
  end)
end

function M.prepare_tree_resume(win, buf)
  if pointer or tab_press or api.nvim_win_get_config(win).relative ~= "" or not terminal(buf)
    or not is_normal(api.nvim_get_mode().mode) then return end
  -- Clear browsing from before the focus change. A later Normal-mode request
  -- must survive the deferred resume.
  vim.b[buf].renorm_browsing = nil
  return function() resume_input(win, buf, true) end
end

local function call(args, callback, on_error)
  if not vim.env.RENORM_ENTRY then return end
  local result = vim.system(vim.list_extend({ vim.env.RENORM_ENTRY }, args), { text = true }, function(response)
    vim.schedule(function()
      if response.code ~= 0 then
        if on_error then on_error() end
        vim.notify(vim.trim(response.stderr), vim.log.levels.ERROR)
      elseif callback then
        callback((response.stdout:gsub("\n$", "")))
      end
    end)
  end)
  return result
end

local function visible_windows()
  local windows = {}
  for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
    windows[api.nvim_win_get_buf(win)] = win
  end
  windows[api.nvim_get_current_buf()] = api.nvim_get_current_win()
  return windows
end

local function identifier(buf)
  return api.nvim_buf_is_valid(buf) and vim.b[buf].renorm_terminal_id or nil
end

local function writable_buffer(buf)
  return api.nvim_buf_is_valid(buf) and vim.bo[buf].buftype == "" and not identifier(buf)
end

function M.file_buffer(buf)
  return writable_buffer(buf) and not welcome.pristine(buf)
end

local function is_tab(buf)
  return type(buf) == "number" and api.nvim_buf_is_valid(buf) and vim.bo[buf].buflisted
    and (identifier(buf) or M.file_buffer(buf) or vim.bo[buf].buftype == "terminal")
end

local function main(win)
  if not win or not api.nvim_win_is_valid(win) then return false end
  local buf = api.nvim_win_get_buf(win)
  return api.nvim_win_get_config(win).relative == "" and not vim.w[win].snacks_layout
    and (vim.bo[buf].buftype == "" or vim.bo[buf].buftype == "terminal"
      or identifier(buf) or welcome.is_aux(buf))
end

local function main_windows()
  return vim.tbl_filter(main, api.nvim_tabpage_list_wins(0))
end

local function editor_window()
  local win = api.nvim_get_current_win()
  if main(win) then return win end
  local tab = api.nvim_get_current_tabpage()
  return main(recent[tab]) and recent[tab] or main_windows()[1]
end

M.editor_window = editor_window
M.is_main = main
M.terminal_id = identifier

local function assign(win, buf)
  if not is_tab(buf) then return end
  if identifier(buf) then
    for owner, list in pairs(members) do
      if owner ~= win then
        local index = vim.fn.index(list, buf)
        if index >= 0 then table.remove(list, index + 1) end
      end
    end
  end
  members[win] = members[win] or {}
  if not vim.tbl_contains(members[win], buf) then table.insert(members[win], buf) end
end

local function track(win)
  if not main(win) then return end
  if restore_pending[win] and api.nvim_win_get_buf(win) ~= welcome.empty() then
    restore_pending[win] = nil
  end
  recent[api.nvim_win_get_tabpage(win)] = win
  assign(win, api.nvim_win_get_buf(win))
end

local function split(direction, buf)
  local win = editor_window()
  if not win then return end
  if zoom and not unzoom() then return end
  api.nvim_set_current_win(win)
  buf = buf or api.nvim_win_get_buf(win)
  if not main(win) then return end
  if identifier(buf) and api.nvim_win_get_buf(win) == buf then buf = welcome.empty() end
  local ok, result = pcall(api.nvim_open_win, buf, true, { win = win, split = direction })
  if not ok then vim.notify(tostring(result), vim.log.levels.WARN); return end
  track(result)
  return result
end

M.split = split

local function placeholder(id)
  local buf = api.nvim_create_buf(true, true)
  vim.b[buf].renorm_terminal_id = id
  vim.bo[buf].bufhidden = "hide"
  vim.bo[buf].swapfile = false
  api.nvim_buf_set_name(buf, "renorm-terminal://" .. id)
  terminal_buffers[id] = buf
  return buf
end

local function replacement(win, excluded)
  for _, candidate in ipairs(members[win] or {}) do
    if not excluded[candidate] and is_tab(candidate)
      and (not identifier(candidate) or #vim.fn.win_findbuf(candidate) == 0) then
      return candidate
    end
  end
  for _, candidate in ipairs(api.nvim_list_bufs()) do
    if not excluded[candidate] and is_tab(candidate) and #vim.fn.win_findbuf(candidate) == 0 then
      return candidate
    end
  end
  return welcome.empty()
end

-- Fill a view only when its buffer disappeared or its window was recovered.
function M.fill_view(win)
  if not main(win) then return end
  api.nvim_win_set_buf(win, replacement(win, {}))
end

local function replace_views(buf, excluded, except)
  for _, win in ipairs(vim.fn.win_findbuf(buf)) do
    if win ~= except then api.nvim_win_set_buf(win, replacement(win, excluded)) end
  end
end

local function remove(buf)
  replace_views(buf, { [buf] = true })
  if api.nvim_buf_is_valid(buf) then api.nvim_buf_delete(buf, { force = true }) end
end

local function reset_view(id, buf)
  api.nvim_buf_set_name(buf, "")
  local next_buf = placeholder(id)
  local index = vim.fn.index(tab_order, buf)
  if index >= 0 then tab_order[index + 1] = next_buf end
  for _, list in pairs(members) do
    for index, value in ipairs(list) do
      if value == buf then list[index] = next_buf end
    end
  end
  for _, win in ipairs(vim.fn.win_findbuf(buf)) do api.nvim_win_set_buf(win, next_buf) end
  local job = vim.b[buf].renorm_client
  if job then pcall(vim.fn.jobstop, job) end
  local ok = pcall(api.nvim_buf_delete, buf, { force = true })
  if not ok and api.nvim_buf_is_valid(buf) then
    vim.bo[buf].buflisted = false
    vim.schedule(function() pcall(api.nvim_buf_delete, buf, { force = true }) end)
  end
  return next_buf
end

local function sync_views()
  if restoring or vim.v.exiting ~= vim.NIL then return end
  local current = api.nvim_get_current_buf()
  local windows = visible_windows()
  for id, buf in pairs(terminal_buffers) do
    if api.nvim_buf_is_valid(buf) then
      local job = vim.b[buf].renorm_client
      local win = windows[buf]
      if not win then
        if job then reset_view(id, buf) end
      elseif records[id] and records[id].available ~= false and not job and not vim.b[buf].renorm_closed then
        vim.bo[buf].buftype = ""
        job = api.nvim_buf_call(buf, function()
          return vim.fn.jobstart({ vim.env.RENORM_ENTRY, "_terminal_client", id }, { term = true })
        end)
        if job > 0 then
          vim.b[buf].renorm_client = job
          vim.bo[buf].scrollback = 1
          if buf == current then resume_input(win, buf) end
        else
          vim.bo[buf].buftype = "nofile"
        end
      end
      if win and not api.nvim_win_get_config(win).hide and job and job > 0 and not vim.b[buf].renorm_closed then
        local info = vim.fn.getwininfo(win)[1]
        local width = math.max(1, info.width - info.textoff)
        pcall(vim.fn.jobresize, job, width, info.height)
      end
    end
  end
end

local function sync_later()
  if scheduled then return end
  scheduled = true
  vim.schedule(function()
    scheduled = false
    reconcile_layout()
    sync_views()
  end)
end

local function update(items)
  local old = terminal_buffers
  local new_records, new_order = {}, {}
  for _, row in ipairs(items) do
    new_records[row.id] = row
    new_order[#new_order + 1] = row.id
    if not old[row.id] or identifier(old[row.id]) ~= row.id then placeholder(row.id) end
  end
  records, order = new_records, new_order
  for id, buf in pairs(old) do
    if not new_records[id] then
      old[id] = nil
      titles[id] = nil
      if api.nvim_buf_is_valid(buf) then remove(buf) end
    end
  end
  vim.cmd.redrawtabline()
  welcome.update()
  sync_later()
end

local function refresh(callback)
  if not workspace then return end
  call({ "_terminal_list", workspace }, function(output)
    local ok, items = pcall(vim.json.decode, output)
    if not ok then return end
    update(items)
    if not refreshed then
      refreshed = true
      M.load_layout(true)
      welcome.recovered()
    end
    if callback then callback() end
  end)
end

function M.refresh()
  vim.schedule(refresh)
  return 1
end

-- Sanitize application-provided titles before they reach the statusline.
-- Bufferline escapes "%" itself; this removes control characters and bounds
-- the rendered width.
local function title_text(value)
  if type(value) ~= "string" then return end
  value = vim.trim(value:gsub("%c", " "):gsub("%s+", " "))
  if value == "" then return end
  if #value > 48 and vim.fn.strdisplaywidth(value) > 64 then
    local count = vim.fn.strchars(value)
    while count > 1 and vim.fn.strdisplaywidth(vim.fn.strcharpart(value, 0, count)) > 63 do
      count = count - 1
    end
    value = vim.fn.strcharpart(value, 0, count) .. "…"
  end
  return value
end

-- Default titles are placeholders: term:// URLs and the tmux pane hostname.
local function meaningful(value)
  value = title_text(value)
  if not value or value:sub(1, 7) == "term://" or value == vim.uv.os_gethostname() then return end
  return value
end

local function native_label(buf)
  return title_text(vim.b[buf].renorm_name) or meaningful(vim.b[buf].term_title) or "Terminal"
end

local function dynamic_title(buf)
  local id = identifier(buf)
  if id then return meaningful(titles[id]) end
  return meaningful(vim.b[buf].term_title)
end

-- Manual name, then meaningful dynamic title, then a stable default.
local function display_name(buf)
  local id = identifier(buf)
  if id then
    local row = records[id]
    if not row then return nil end
    local manual = not row.name_auto and title_text(row.name)
    return manual or dynamic_title(buf) or title_text(row.name) or "Terminal"
  end
  if native(buf) then return native_label(buf) end
end

function M.name(buf)
  return display_name(buf)
end

-- Presentation only. The terminal type icon/prefix is never part of the
-- terminal name, records, identifiers or layout references.
local NATIVE_ICON = "\u{f120}"
local PERSISTENT_ICON = "\u{f233}"

local function tab_icons()
  return vim.g.renorm_tab_icons == true or vim.g.renorm_tab_icons == 1
end

local truncate = require("renorm.truncate")

-- Width per tab. The active tab receives what is left after a modest base
-- for the others, so switching tabs swaps budgets without widening the bar.
local function tab_budget(buf)
  local count = 0
  for _, candidate in ipairs(api.nvim_list_bufs()) do
    if is_tab(candidate) then count = count + 1 end
  end
  if count == 0 then return 18 end
  local overhead = tab_icons() and 8 or 6
  local available = vim.o.columns - overhead * count - 4
  local base = math.max(10, math.min(18, math.floor((available - 10) / count)))
  local active = math.max(base, math.min(60, available - base * (count - 1)))
  return api.nvim_get_current_buf() == buf and active or base
end

-- Bufferline groups tabs by their display name. Fitted labels can collide, so
-- its ancestor prefixes would come from unrelated paths (and from term://
-- paths for terminals). Prefixes are disabled; real duplicate file basenames
-- are disambiguated here from their paths instead.
local function file_tabs()
  local files = {}
  for _, candidate in ipairs(api.nvim_list_bufs()) do
    if is_tab(candidate) and not identifier(candidate) and not native(candidate) then
      local name = api.nvim_buf_get_name(candidate)
      if name ~= "" then
        local directory = vim.fn.isdirectory(name) == 1
        files[candidate] = {
          path = name,
          base = vim.fn.fnamemodify(name, ":t") .. (directory and "/" or ""),
        }
      end
    end
  end
  return files
end

local function parent_prefix(path, depth)
  local parts = vim.split(path, "/", { plain = true })
  local start = #parts - depth
  if start < 1 then return end
  local selected = {}
  for index = start, #parts - 1 do selected[#selected + 1] = parts[index] end
  if #selected == 0 then return end
  return table.concat(selected, "/")
end

local function duplicate_prefix(buf, files)
  local info = files[buf]
  if not info then return end
  local rivals = {}
  for other, candidate in pairs(files) do
    if other ~= buf and candidate.base == info.base then rivals[#rivals + 1] = candidate end
  end
  if #rivals == 0 then return end
  for depth = 1, #vim.split(info.path, "/", { plain = true }) - 1 do
    local prefix = parent_prefix(info.path, depth)
    if prefix then
      local unique = vim.iter(rivals):all(function(candidate)
        return parent_prefix(candidate.path, depth) ~= prefix
      end)
      if unique then return prefix .. "/" end
    end
  end
end

function M.tab_label(buf)
  if not is_tab(buf) then return nil end
  local budget = tab_budget(buf)
  local id = identifier(buf)
  if id or native(buf) then
    local label = display_name(buf) or "Terminal"
    local prefix = ""
    if id then
      prefix = tab_icons() and (PERSISTENT_ICON .. " ") or "[P] "
    elseif tab_icons() then
      prefix = NATIVE_ICON .. " "
    end
    local room = math.max(1, budget - vim.fn.strdisplaywidth(prefix))
    return prefix .. truncate.title(label, room)
  end
  local name = api.nvim_buf_get_name(buf)
  local shown = name ~= "" and vim.fn.fnamemodify(name, ":t") or "[No Name]"
  if name ~= "" then
    local prefix = duplicate_prefix(buf, file_tabs())
    if prefix then shown = prefix .. shown end
  end
  if vim.fn.isdirectory(name) == 1 then shown = shown .. "/" end
  local reserve = require("renorm.file_tabs").extra(buf)
  return truncate.file(shown, math.max(1, budget - reserve))
end

-- Terminal glyphs live in the fitted label. Files keep Bufferline's optional
-- icon provider; text-only mode disables icons entirely.
function M.tab_icon(opts)
  if not tab_icons() then return "" end
  if opts.type == "terminal"
      or (type(opts.path) == "string" and opts.path:sub(1, 18) == "renorm-terminal://")
      or (type(opts.bufnr) == "number" and (identifier(opts.bufnr) or native(opts.bufnr))) then
    return ""
  end
end

local function default_sort(a, b)
  local first, second = records[identifier(a.id)], records[identifier(b.id)]
  if first and second then
    return first.created == second.created and a.id < b.id or first.created < second.created
  end
  if first or second then return second ~= nil end
  return a.id < b.id
end

function M.sort(a, b)
  local first, second = vim.fn.index(tab_order, a.id), vim.fn.index(tab_order, b.id)
  if first >= 0 or second >= 0 then
    return first >= 0 and (second < 0 or first < second)
  end
  return default_sort(a, b)
end

local function ordered_tabs()
  local tabs = {}
  for _, buf in ipairs(api.nvim_list_bufs()) do
    if is_tab(buf) then tabs[#tabs + 1] = { id = buf } end
  end
  table.sort(tabs, M.sort)
  return vim.tbl_map(function(tab) return tab.id end, tabs)
end

local function reorder(buf, target)
  local tabs = ordered_tabs()
  local from, to = vim.fn.index(tabs, buf) + 1, vim.fn.index(tabs, target) + 1
  if from < 1 or to < 1 or from == to then return end
  table.insert(tabs, to, table.remove(tabs, from))
  tab_order = tabs
  M.schedule_save()
  vim.cmd.redrawtabline()
end

local function step_tab(step)
  local buf = api.nvim_get_current_buf()
  local tabs = ordered_tabs()
  local index = vim.fn.index(tabs, buf)
  local target = tabs[index + 1 + step]
  if index >= 0 and target then reorder(buf, target) end
end

function M.replace_file_tab(old, buf)
  if not api.nvim_buf_is_valid(old) or vim.bo[old].modified then return false end
  if old == buf then return true end
  local tabs = ordered_tabs()
  local position = vim.fn.index(tabs, old)
  for _, list in pairs(members) do
    local index = vim.fn.index(list, old)
    if index >= 0 then
      if vim.tbl_contains(list, buf) then table.remove(list, index + 1)
      else list[index + 1] = buf end
    end
  end
  for _, win in ipairs(vim.fn.win_findbuf(old)) do api.nvim_win_set_buf(win, buf) end
  if position >= 0 then
    local order, placed = {}, false
    for _, tab in ipairs(tabs) do
      if tab == old then
        if not placed and tab ~= buf then order[#order + 1] = buf end
        placed = true
      elseif tab ~= buf then
        order[#order + 1] = tab
      end
    end
    if not placed then order[#order + 1] = buf end
    tab_order = order
  end
  if not api.nvim_buf_is_valid(old) then return true end
  local ok = pcall(api.nvim_buf_delete, old, {})
  if ok or not api.nvim_buf_is_valid(old) then return true end
  -- Deletion can fail while the buffer object survives. Keep both tabs in every
  -- split membership and ordering list instead of leaving the old tab stranded
  -- outside them while it is still listed.
  for _, list in pairs(members) do
    local index = vim.fn.index(list, buf)
    if index >= 0 and vim.fn.index(list, old) < 0 then table.insert(list, index + 2, old) end
  end
  if position >= 0 then
    local index = vim.fn.index(tab_order, buf)
    if index >= 0 and vim.fn.index(tab_order, old) < 0 then table.insert(tab_order, index + 2, old) end
  end
  vim.cmd.redrawtabline()
  return false
end

function M.select(id, remote)
  if not workspace or vim.v.vim_did_enter == 0 then return 0 end
  if remote then
    attach_pending = id
    refresh(function()
      if attach_pending == id then
        attach_pending = nil
        M.select(id)
      end
    end)
    return 1
  end
  local buf = terminal_buffers[id]
  if not buf or not api.nvim_buf_is_valid(buf) then return 0 end
  if records[id] and records[id].available == false then
    vim.notify("Check tmux in Manager → Packages. If disabled, close workspaces and run "
      .. "renorm manage install --feature persistent_terminals=on",
      vim.log.levels.WARN)
    return 0
  end
  if vim.b[buf].renorm_closed and records[id] then
    buf = reset_view(id, buf)
  end
  local target = vim.iter(vim.fn.win_findbuf(buf)):find(function(win)
    return api.nvim_win_get_tabpage(win) == api.nvim_get_current_tabpage()
  end) or editor_window()
  if not target then return 0 end
  if api.nvim_win_get_config(target).hide then
    local visible = editor_window()
    if not visible then return 0 end
    local previous = api.nvim_win_get_buf(visible)
    api.nvim_win_set_buf(target, previous)
    assign(target, previous)
    target = visible
  end
  api.nvim_set_current_win(target)
  api.nvim_win_set_buf(target, buf)
  if terminal(buf) then
    vim.b[buf].renorm_browsing = nil
    resume_input(target, buf)
  end
  sync_later()
  return 1
end

function M.click(buf)
  if not is_tab(buf) then return end
  local id = identifier(buf)
  if id then M.select(id)
  else
    local target = editor_window()
    if target then
      api.nvim_set_current_win(target)
      api.nvim_win_set_buf(target, buf)
    end
  end
end

local function switch_tab()
  local choices = vim.tbl_map(function(buf)
    local id = identifier(buf)
    local label
    if id then
      local kind = #vim.fn.win_findbuf(buf) > 0 and "Terminal" or "Background terminal"
      label = kind .. " · " .. (M.name(buf) or id)
    elseif native(buf) then
      local kind = #vim.fn.win_findbuf(buf) > 0 and "Terminal" or "Background terminal"
      label = kind .. " · " .. (M.name(buf) or "Terminal")
    else
      label = "File · " .. file_label(buf)
    end
    return { buf = buf, id = id, label = label }
  end, ordered_tabs())
  if #choices == 0 then return end
  local context = M.input_context()
  Snacks.picker.select(choices, {
    prompt = "Switch Tab",
    format_item = function(choice) return choice.label end,
  }, function(choice)
    local buf = choice and (choice.id and terminal_buffers[choice.id] or choice.buf)
    if is_tab(buf) then M.click(buf) else require("renorm.menu").restore(context) end
  end)
end

local function default_shell()
  local shell = vim.env.SHELL
  if not shell or shell == "" then shell = vim.o.shell end
  return shell
end

local function new_terminal(direction)
  if not workspace then
    vim.notify("Open a RenormTerm workspace to start a persistent terminal", vim.log.levels.WARN)
    return
  end
  local target = editor_window()
  local python = package.loaded["venv-selector"]
  local venv = python and python.venv()
  call({ "_terminal_new", workspace, venv or "", default_shell() }, function(id)
    refresh(function()
      local destination = main(target) and target or editor_window()
      if not destination then return end
      api.nvim_set_current_win(destination)
      if direction and not split(direction, welcome.empty()) then return end
      M.select(id)
    end)
  end)
end

local function shell_command()
  local shell = default_shell()
  local config = vim.env.RENORM_CONFIG
  if config then config = vim.uv.fs_realpath(config) or config end
  local root = vim.env.RENORM_ROOT
  if (not root or root == "") and config then
    root = vim.fs.dirname(vim.fs.dirname(config))
  end
  local env = {}
  if root then env.RENORM_ROOT = root end
  local name = vim.fs.basename(shell)
  if name == "bash" and root then
    local rc = root .. "/config/shell/rc.bash"
    if vim.fn.filereadable(rc) == 1 then return { shell, "--rcfile", rc, "-i" }, env end
  elseif name == "zsh" and root then
    env.RENORM_USER_ZDOTDIR = vim.env.ZDOTDIR or ""
    env.RENORM_USER_ZDOTDIR_SET = vim.env.ZDOTDIR and "1" or "0"
    env.ZDOTDIR = root .. "/config/shell/zsh"
  end
  return { shell, "-i" }, env
end

local function next_native_id()
  return "n" .. vim.fn.getpid() .. "-" .. vim.uv.hrtime()
end

local function spawn_native(ref, win, enter)
  local id = ref.native or next_native_id()
  local existing = native_buffers[id]
  if existing and api.nvim_buf_is_valid(existing) then
    if win then api.nvim_win_set_buf(win, existing) end
    if enter then vim.cmd.startinsert() end
    return existing
  end
  local buf = api.nvim_create_buf(true, false)
  vim.b[buf].renorm_native = true
  vim.b[buf].renorm_native_id = id
  vim.b[buf].renorm_name = ref.name
  native_buffers[id] = buf
  vim.bo[buf].bufhidden = "hide"
  vim.bo[buf].scrollback = 10000
  if win then api.nvim_win_set_buf(win, buf) end
  local command, env = shell_command()
  env.RENORM_WORKSPACE = workspace
  local python = package.loaded["venv-selector"]
  local venv = python and python.venv()
  if venv and venv ~= "" then env.RENORM_PYTHON_ENV = venv end
  local options = { cwd = require("renorm.project").root(), env = env }
  local ok, job = pcall(api.nvim_buf_call, buf, function()
    return vim.fn.termopen(command, options)
  end)
  if not ok or type(job) ~= "number" or job <= 0 then
    native_buffers[id] = nil
    if api.nvim_buf_is_valid(buf) then api.nvim_buf_delete(buf, { force = true }) end
    vim.notify(ok and "Could not start the terminal" or tostring(job), vim.log.levels.ERROR)
    return
  end
  if win then track(win) end
  M.schedule_save()
  if enter then vim.cmd.startinsert() end
  return buf
end

local function native_terminal(direction)
  if not workspace then
    vim.notify("Open a RenormTerm workspace to start a terminal", vim.log.levels.WARN)
    return
  end
  local target = editor_window()
  if not target or (zoom and not unzoom()) then return end
  api.nvim_set_current_win(target)
  local win = target
  if direction then
    win = split(direction, welcome.empty())
    if not win then return end
  end
  spawn_native({}, win, true)
end

local close_files

function M.close(buf, token)
  buf = buf or api.nvim_get_current_buf()
  local id = identifier(buf)
  if welcome.is_aux(buf) then return end
  if id then
    call(token and { "_terminal_close", id, token } or { "_terminal_close", id }, function(output)
      if output == "choose-client" then
        choose_client(function(selected) if identifier(buf) == id then M.close(buf, selected) end end)
      else M.refresh() end
    end)
    return
  end
  if M.file_buffer(buf) then close_files({ buf }) else remove(buf) end
end

local function show_history(scroll, entry_mode)
  local source, buf = api.nvim_get_current_win(), api.nvim_get_current_buf()
  local id = identifier(buf)
  if not id then return vim.notify("Terminal history requires a focused terminal", vim.log.levels.INFO) end
  if history_request and history_request.source == source and history_request.buf == buf then return end
  local request = { source = source, buf = buf }
  history_request = request
  local mode = entry_mode or api.nvim_get_mode().mode
  local function clear()
    if history_request ~= request then return false end
    history_request = nil
    return true
  end
  local function unavailable()
    if clear() and mode == "t" then resume_input(source, buf) end
  end
  local job = call({ "_terminal_history", id }, function(output)
    if not clear() then return end
    if api.nvim_get_current_win() ~= source or api.nvim_get_current_buf() ~= buf then return end
    if mode ~= "t" then vim.b[buf].renorm_browsing = true end
    local info = vim.fn.getwininfo(source)[1]
    local source_width = math.max(1, api.nvim_win_get_width(source) - (info and info.textoff or 0))
    local function width()
      if api.nvim_win_is_valid(source) then
        local current = vim.fn.getwininfo(source)[1]
        source_width = math.max(1, api.nvim_win_get_width(source) - (current and current.textoff or 0))
      end
      local limit = math.max(1, vim.o.columns - 2)
      return math.min(limit, math.max(1, math.max(math.floor(vim.o.columns * 0.9) - 2, source_width)))
    end
    local history = Snacks.win({
      title = " Terminal History ", text = vim.split(output, "\n", { plain = true }),
      enter = true, width = width, height = 0.85, border = "rounded",
      wo = {
        wrap = false,
        winhighlight = "NormalFloat:RenormFloat,FloatBorder:RenormFloatBorder,FloatTitle:RenormFloatTitle",
      },
      bo = { modifiable = false, bufhidden = "wipe", filetype = "renorm_history" },
      keys = { q = "close", ["<Esc>"] = "close" },
      on_close = function(self)
        if api.nvim_get_current_win() == self.win and api.nvim_win_is_valid(source)
          and api.nvim_win_get_buf(source) == buf then
          pcall(api.nvim_set_current_win, source)
        end
        if mode == "t" then
          resume_input(source, buf)
        elseif mode:match("^[vV\22]") then
          vim.schedule(function()
            if api.nvim_get_current_win() == source and api.nvim_get_current_buf() == buf
              and is_normal(api.nvim_get_mode().mode) then vim.cmd.normal({ args = { "gv" }, bang = true }) end
          end)
        end
      end,
    })
    dialog.protect(history)
    if scroll and history:valid() then
      local count = api.nvim_buf_line_count(history.buf)
      api.nvim_win_set_cursor(history.win, { math.max(1, count - 3), 0 })
      api.nvim_win_call(history.win, function() vim.cmd.normal({ args = { "zb" }, bang = true }) end)
    end
  end, unavailable)
  if not job then unavailable() end
end

local function native_history()
  local buf = api.nvim_get_current_buf()
  if not native(buf) then return end
  if api.nvim_get_mode().mode == "t" then vim.cmd.stopinsert() end
  vim.b[buf].renorm_browsing = true
  vim.cmd.redrawtabline()
end

local function history(buf, entry_mode)
  buf = buf or api.nvim_get_current_buf()
  if identifier(buf) then return show_history(false, entry_mode) end
  if native(buf) then
    if buf ~= api.nvim_get_current_buf() then M.click(buf) end
    return native_history()
  end
  vim.notify("Terminal history requires a focused terminal", vim.log.levels.INFO)
end

function M.rename(buf)
  buf = type(buf) == "number" and buf or api.nvim_get_current_buf()
  local id = identifier(buf)
  local context = M.input_context()
  if id then
    local row = records[id]
    if not row then return end
    dialog.input({ prompt = "Terminal name", default = not row.name_auto and row.name or "" }, function(name)
      if name ~= nil then call({ "_terminal_rename", id, name }, M.refresh) end
      require("renorm.menu").restore(context)
    end)
    return
  end
  if not native(buf) then return end
  local channel = vim.bo[buf].channel
  dialog.input({ prompt = "Terminal name", default = vim.b[buf].renorm_name or "" }, function(name)
    local current = api.nvim_buf_is_valid(buf) and native(buf) and not vim.b[buf].renorm_closed
      and vim.bo[buf].channel == channel
    if name ~= nil and current then
      name = vim.fn.strcharpart(vim.trim((name:gsub("%c", " "))), 0, 80)
      vim.b[buf].renorm_name = name ~= "" and name or nil
      vim.cmd.redrawtabline()
    end
    require("renorm.menu").restore(context)
  end)
end

file_label = function(buf)
  local name = api.nvim_buf_get_name(buf)
  return name == "" and "[No Name]" or vim.fn.fnamemodify(name, ":~:.")
end

-- An explicit alternate destination or range can leave the source modified.
function M.write_file(buf, command, partial)
  if not writable_buffer(buf) then return nil, "Select a file buffer to save." end
  local previous_error = vim.v.errmsg
  vim.v.errmsg = ""
  local ok, err = pcall(api.nvim_buf_call, buf, function()
    if command then vim.cmd(command) else vim.cmd.write() end
  end)
  local write_error = vim.v.errmsg
  if write_error == "" then vim.v.errmsg = previous_error end
  if not ok then return nil, err end
  if write_error ~= "" then return nil, write_error end
  if not partial and api.nvim_buf_is_valid(buf) and vim.bo[buf].modified then
    return nil, "The file still has unsaved changes."
  end
  vim.cmd.redrawtabline()
  return true
end

local function save_file(buf, callback)
  if not writable_buffer(buf) then return callback(nil, "Select a file buffer to save.") end
  if api.nvim_buf_get_name(buf) ~= "" then return callback(M.write_file(buf)) end
  local tick = api.nvim_buf_get_changedtick(buf)
  dialog.input({ prompt = "Save as", completion = "file" }, function(path)
    if not path or vim.trim(path) == "" then return end
    if not writable_buffer(buf) or api.nvim_buf_get_name(buf) ~= "" or api.nvim_buf_get_changedtick(buf) ~= tick then
      return callback(nil, "The buffer changed. Review it before saving.")
    end
    local target = vim.fn.fnameescape(vim.fn.fnamemodify(path, ":p"))
    callback(M.write_file(buf, "saveas " .. target))
  end)
end

local function save_current()
  if not main(api.nvim_get_current_win()) then return end
  save_file(api.nvim_get_current_buf(), function(ok, err)
    if not ok then vim.notify(err, vim.log.levels.ERROR) end
  end)
end

local function save_all()
  local saved, failures = 0, {}
  for _, buf in ipairs(api.nvim_list_bufs()) do
    if M.file_buffer(buf) and vim.bo[buf].modified then
      local label = file_label(buf)
      if api.nvim_buf_get_name(buf) == "" then
        failures[#failures + 1] = label .. " · Use b s to choose a filename."
      else
        local ok, err = M.write_file(buf)
        if ok then saved = saved + 1 else failures[#failures + 1] = label .. " · " .. tostring(err) end
      end
    end
  end
  local summary = ("Saved %d file(s)."):format(saved)
  if #failures > 0 then
    summary = summary .. (" %d still unsaved.\n"):format(#failures) .. table.concat(failures, "\n")
  end
  vim.notify(summary, #failures > 0 and vim.log.levels.WARN or vim.log.levels.INFO)
end

function M.modified()
  local modified = {}
  for _, buf in ipairs(api.nvim_list_bufs()) do
    if M.file_buffer(buf) and vim.bo[buf].modified then
      modified[#modified + 1] = { buf, api.nvim_buf_get_changedtick(buf), api.nvim_buf_get_name(buf) }
    end
  end
  return vim.json.encode(modified)
end

function M.save(input)
  local expected = vim.json.decode(input)
  if M.modified() ~= expected then return 0 end
  for _, item in ipairs(vim.json.decode(expected)) do
    if not M.write_file(item[1]) then return 0 end
  end
  return 1
end

local function quit_input_unchanged(options)
  return M.modified() == options.modified
end

function M.quit(input)
  local options = vim.json.decode(input)
  local function layout_saved()
    return M.save_layout() or layout_protected
  end
  if not quit_input_unchanged(options) or not layout_saved() then return 0 end
  vim.schedule(function()
    if not quit_input_unchanged(options) then return end
    -- Final persistence performs its own fresh observation in VimLeavePre.
    -- Capturing one here would survive an aborted quit and could omit
    -- previews opened later in this session.
    if not quit_input_unchanged(options) or not layout_saved() then return end
    if options.discard then pcall(vim.cmd, "qa!") else pcall(vim.cmd.qa) end
  end)
  return 1
end

local function layout_file()
  return vim.env.RENORM_WORKSPACE_STATE and (vim.env.RENORM_WORKSPACE_STATE .. "/layout.json")
end

local function prune(node, leaf)
  if node[1] == "leaf" then return leaf(node[2]) end
  local children = {}
  for _, child in ipairs(node[2]) do
    local value = prune(child, leaf)
    if value then children[#children + 1] = value end
  end
  if #children == 1 then return children[1] end
  if #children > 1 then return { node[1], children } end
end

local function reference(buf)
  if not api.nvim_buf_is_valid(buf) or not vim.bo[buf].buflisted then return end
  local id = identifier(buf)
  local name = api.nvim_buf_get_name(buf)
  if id then return { id = id } end
  local native = native_id(buf)
  if native then return { native = native, name = title_text(vim.b[buf].renorm_name) } end
  if name ~= "" and M.file_buffer(buf) then return { file = name } end
end

function M.save_layout()
  local file = layout_file()
  if not file or restoring or not refreshed then return end
  if layout_protected then return false end
  local active_window = editor_window()
  local function leaf(win)
    if not api.nvim_win_is_valid(win) then return end
    local size = zoom and zoom.sizes[win]
    if not size and not main(win) then return end
    local buf = api.nvim_win_get_buf(win)
    local refs = {}
    for _, member in ipairs(members[win] or {}) do
      local ref = reference(member)
      if ref then refs[#refs + 1] = ref end
    end
    local data = reference(buf) or {}
    local pending = restore_pending[win]
    if pending and not data.file then
      if api.nvim_buf_is_valid(pending.buf) and vim.bo[pending.buf].buflisted
          and vim.tbl_contains(members[win] or {}, pending.buf)
          and buf == welcome.empty() then
        data = { file = pending.file, cursor = pending.cursor }
      else
        restore_pending[win] = nil
      end
    elseif pending and data.file then
      restore_pending[win] = nil
    end
    if data.file then
      if pending and buf == welcome.empty() then
        data.cursor = pending.cursor
      else
        data.cursor = api.nvim_win_get_cursor(win)
      end
    end
    data.members = refs
    return { "leaf", data, size and size[1] or api.nvim_win_get_width(win),
      size and size[2] or api.nvim_win_get_height(win), active_window == win }
  end
  local tabs, files = {}, {}
  for _, tab in ipairs(api.nvim_list_tabpages()) do
    local topology = zoom and zoom.tab == tab and zoom.topology or vim.fn.winlayout(api.nvim_tabpage_get_number(tab))
    local node = prune(topology, leaf)
    if node then tabs[#tabs + 1] = node end
  end
  for _, buf in ipairs(api.nvim_list_bufs()) do
    local name = api.nvim_buf_get_name(buf)
    if name ~= "" and M.file_buffer(buf) and vim.bo[buf].buflisted then files[#files + 1] = name end
  end
  vim.fn.mkdir(vim.fs.dirname(file), "p", 448)
  local temp = file .. "." .. vim.fn.getpid()
  local snapshot = { version = 4, tabs = tabs, files = files, tree = require("renorm.files").snapshot(),
    previews = require("renorm.preview").snapshot(), tab_order = {} }
  for _, buf in ipairs(ordered_tabs()) do
    local ref = reference(buf)
    if ref then snapshot.tab_order[#snapshot.tab_order + 1] = ref end
  end
  local ok = vim.fn.writefile({ vim.json.encode(snapshot) }, temp, "s") == 0 and vim.uv.fs_rename(temp, file)
  if not ok then
    vim.uv.fs_unlink(temp)
    vim.notify("Could not save the project layout", vim.log.levels.ERROR)
  end
  return ok
end

function M.layout_protected()
  return layout_protected
end

function M.load_layout(restore_previews)
  local file = layout_file()
  local files = require("renorm.files")
  if not file or vim.fn.filereadable(file) ~= 1 then
    files.restore()
    return
  end
  local ok, info = pcall(function() return vim.json.decode(table.concat(vim.fn.readfile(file), "\n")) end)
  if not ok or type(info) ~= "table" then
    layout_protected = true
    files.restore()
    vim.notify("Could not read the saved editor layout. The saved layout was preserved.",
      vim.log.levels.WARN)
    return
  end
  if zoom then unzoom() end
  files.suspend()
  restoring = true
  layout_protected = false
  restore_pending = {}
  local active_window
  local failed_files = {}
  members = {}
  local filetype = require("renorm.filetype")
  local function restore_file(path)
    if type(path) == "string" and path:sub(1, 1) == "/" and filetype.editable(filetype.classify(path)) then
      local buf = vim.fn.bufadd(path)
      vim.bo[buf].buflisted = true
      return buf
    end
  end
  local function resolve(data)
    if type(data) ~= "table" then return end
    if data.id then return terminal_buffers[data.id] end
    if data.native then
      local buf = native_buffers[data.native]
      if buf and api.nvim_buf_is_valid(buf) then return buf end
      return spawn_native({ native = data.native, name = data.name }, nil, false)
    end
    return restore_file(data.file)
  end
  local function build(node, win, vertically_split)
    api.nvim_set_current_win(win)
    local kind, data = node[1], node[2]
    if kind == "leaf" then
      local buf = resolve(data)
      local load_ok = true
      if buf then
        load_ok = pcall(api.nvim_win_set_buf, win, buf)
      else
        api.nvim_win_set_buf(win, welcome.empty())
      end
      members[win] = {}
      if not load_ok then
        pcall(api.nvim_win_set_buf, win, welcome.empty())
        if type(data) == "table" and type(data.file) == "string" and buf then
          restore_pending[win] = { file = data.file, cursor = data.cursor, buf = buf }
          failed_files[#failed_files + 1] = data.file
          members[win][1] = buf
        end
      end
      for _, ref in ipairs(type(data.members) == "table" and data.members or {}) do
        local member = resolve(ref)
        if member and not vim.tbl_contains(members[win], member) then table.insert(members[win], member) end
      end
      if load_ok and data.cursor and buf then pcall(api.nvim_win_set_cursor, win, data.cursor) end
      if node[3] then pcall(api.nvim_win_set_width, win, node[3]) end
      -- Without a vertical split, setting the window height resizes the command area.
      if vertically_split and node[4] then pcall(api.nvim_win_set_height, win, node[4]) end
      if node[5] then active_window = win end
      return
    end
    if kind ~= "row" and kind ~= "col" then return end
    local wins = { win }
    for i = 2, #data do
      vim.cmd(kind == "row" and "rightbelow vsplit" or "rightbelow split")
      wins[i] = api.nvim_get_current_win()
    end
    for i, child in ipairs(data) do build(child, wins[i], vertically_split or #data > 1 and kind == "col") end
  end
  local loaded, load_error = pcall(function()
    vim.cmd.tabonly()
    vim.cmd.only()
    for _, ref in ipairs(type(info.tab_order) == "table" and info.tab_order or {}) do
      if type(ref) == "table" and ref.native then
        spawn_native({ native = ref.native, name = ref.name }, nil, false)
      end
    end
    for _, name in ipairs(info.files or {}) do restore_file(name) end
    for i, tab in ipairs(info.tabs or {}) do
      if i > 1 then
        vim.cmd.tabnew()
        welcome.retire(api.nvim_get_current_buf())
      end
      build(tab, api.nvim_get_current_win())
    end
    tab_order = {}
    for _, ref in ipairs(type(info.tab_order) == "table" and info.tab_order or {}) do
      local buf = type(ref) == "table" and (ref.id and terminal_buffers[ref.id]
        or ref.native and native_buffers[ref.native]
        or type(ref.file) == "string" and vim.fn.bufnr(ref.file)) or nil
      if buf and buf > 0 and is_tab(buf) and not vim.tbl_contains(tab_order, buf) then
        tab_order[#tab_order + 1] = buf
      end
    end
    if active_window then api.nvim_set_current_win(active_window) end
    vim.cmd.redrawtabline()
  end)
  files.restore(info.tree)
  if restore_previews then require("renorm.preview").restore(info.previews) end
  if not loaded then
    layout_protected = true
  end
  restoring = false
  track(editor_window())
  if failed_files[1] then
    vim.notify("Some saved files could not be opened: " .. table.concat(failed_files, ", ")
      .. ". Their tabs and split positions were kept.", vim.log.levels.WARN)
  end
  if not loaded then
    vim.notify("Could not restore the editor layout: " .. tostring(load_error)
      .. " The saved layout was preserved.", vim.log.levels.WARN)
  end
  welcome.update()
  sync_later()
end

local directions = { left = "h", down = "j", up = "k", right = "l" }

local function contains(node, win)
  if node[1] == "leaf" then return node[2] == win end
  return vim.iter(node[2]):any(function(child) return contains(child, win) end)
end

local function anchor(node)
  return node[1] == "leaf" and node[2] or anchor(node[2][1])
end

unzoom = function()
  local state = zoom
  if not state then return end
  local topology = prune(state.topology, function(win)
    if api.nvim_win_is_valid(win) then return { "leaf", win } end
  end)
  local function restore(node, win)
    if node[1] == "leaf" then return end
    local children = node[2]
    local pivot
    for i, child in ipairs(children) do if contains(child, win) then pivot = i; break end end
    local targets = { [pivot] = win }
    local function attach(i, target, direction)
      targets[i] = anchor(children[i])
      api.nvim_win_set_config(targets[i], { win = target, split = direction, hide = false, focusable = true })
    end
    for i = pivot - 1, 1, -1 do attach(i, targets[i + 1], node[1] == "row" and "left" or "above") end
    for i = pivot + 1, #children do attach(i, targets[i - 1], node[1] == "row" and "right" or "below") end
    for i, child in ipairs(children) do restore(child, targets[i]) end
  end
  if topology then
    local win = api.nvim_win_is_valid(state.win) and state.win or editor_window()
    if win and contains(topology, win) then
      local ok, err = pcall(restore, topology, win)
      if not ok then vim.notify(tostring(err), vim.log.levels.WARN); return false end
    end
  end
  zoom = nil
  vim.cmd.redrawtabline()
  for win, size in pairs(state.sizes) do
    if main(win) and win ~= state.win then
      pcall(api.nvim_win_set_width, win, size[1])
      pcall(api.nvim_win_set_height, win, size[2])
    end
  end
  require("renorm.files").restore_width()
  return true
end

local function local_zoom()
  local win = api.nvim_get_current_win()
  if not main(win) then return end
  if zoom then return unzoom() end
  local wins = main_windows()
  if #wins < 2 then return end
  local topology = prune(vim.fn.winlayout(), function(w)
    if main(w) then return { "leaf", w } end
  end)
  zoom = { topology = topology, tab = api.nvim_get_current_tabpage(), win = win, sizes = {} }
  for _, w in ipairs(wins) do zoom.sizes[w] = { api.nvim_win_get_width(w), api.nvim_win_get_height(w) } end
  for _, w in ipairs(wins) do
    if w ~= win then
      local ok, err = pcall(api.nvim_win_set_config, w, {
        relative = "editor", row = 0, col = 0, width = 1, height = 1, hide = true, focusable = false,
      })
      if not ok then
        vim.notify(tostring(err), vim.log.levels.WARN)
        return unzoom()
      end
    end
  end
  vim.cmd.redrawtabline()
end

local function migrate(source, target)
  local list = members[source] or {}
  members[source] = nil
  for _, buf in ipairs(list) do
    if is_tab(buf) then assign(target, buf) end
  end
end

reconcile_layout = function()
  if not refreshed or restoring or vim.v.exiting ~= vim.NIL then return end
  local tab = api.nvim_get_current_tabpage()
  local win = editor_window()
  local recovered = not win
  if recovered then
    local files = require("renorm.files")
    local anchor_win = files.root_window() or api.nvim_tabpage_get_win(tab)
    local ok
    if zoom and zoom.tab == tab then
      for hidden in pairs(zoom.sizes) do
        if api.nvim_win_is_valid(hidden) then
          ok = pcall(api.nvim_win_set_config, hidden, { win = anchor_win, split = "right", hide = false, focusable = true })
          if ok then
            win, zoom.win = hidden, hidden
            unzoom()
            api.nvim_set_current_win(win)
            break
          end
        end
      end
      if not win then zoom = nil; vim.cmd.redrawtabline() end
    end
    if not win then
      ok, win = pcall(api.nvim_open_win, welcome.empty(), true, { win = anchor_win, split = "right" })
      if not ok then return end
    end
    files.restore_width()
    track(win)
    welcome.update()
  end
  for source, owner in pairs(closed_windows) do
    local target = owner == tab and win or recent[owner]
    if main(target) and api.nvim_win_get_tabpage(target) == owner then
      migrate(source, target)
    elseif not api.nvim_tabpage_is_valid(owner) then
      migrate(source, win)
    end
    if not members[source] then closed_windows[source] = nil end
  end
  if recovered and api.nvim_win_get_buf(win) == welcome.empty() then M.fill_view(win) end
end

function M.merge(only, win)
  local current = api.nvim_get_current_win()
  win = win or current
  if not main(win) or (zoom and not unzoom()) then return end
  local wins = main_windows()
  if #wins < 2 then
    if not only then vim.notify("Cannot close the last editor split. Use :qa to quit.") end
    return
  end
  local target = win
  if not only then
    target = api.nvim_win_call(win, function()
      for _, direction in ipairs({ "h", "l", "j", "k" }) do
        local candidate = vim.fn.win_getid(vim.fn.winnr(direction))
        if candidate ~= win and main(candidate) then return candidate end
      end
      return win
    end)
    if target == win then target = wins[1] == win and wins[2] or wins[1] end
  end
  for _, source in ipairs(wins) do
    if (only and source ~= target) or (not only and source == win) then
      track(source)
      local buf = api.nvim_win_get_buf(source)
      local hidden = vim.bo[buf].bufhidden
      vim.bo[buf].bufhidden = "hide"
      local ok, err = pcall(api.nvim_win_close, source, true)
      if api.nvim_buf_is_valid(buf) then vim.bo[buf].bufhidden = hidden end
      if not ok then vim.notify(tostring(err), vim.log.levels.WARN); break end
      migrate(source, target)
    end
  end
  if not only and current ~= win and api.nvim_win_is_valid(current) then target = current end
  if main(target) then api.nvim_set_current_win(target); track(target) end
  M.schedule_save()
end

local function focused(verb)
  local files = require("renorm.files")
  if directions[verb] then
    if files.focused() then
      local win = editor_window()
      if verb ~= "right" or not win then return "outer" end
      api.nvim_set_current_win(win)
      return "done"
    end
    local before = api.nvim_get_current_win()
    if not main(before) then return "outer" end
    local target = vim.fn.win_getid(vim.fn.winnr(directions[verb]))
    if target ~= before and target == files.root_window() then
      files.focus()
    elseif target ~= before and main(target) then
      api.nvim_set_current_win(target)
    else
      return "outer"
    end
    return "done"
  end
  if files.focused() then return "done" end
  if verb == "close" then
    if vim.tbl_contains({ "renorm_history", "renorm_help" }, vim.bo.filetype) then
      api.nvim_win_close(0, true)
      return "done"
    end
    local id = identifier(api.nvim_get_current_buf())
    if id then return id end
    if main(api.nvim_get_current_win()) then M.close() end
  end
  return "done"
end

choose_client = function(callback)
  call({ "_manage", "shortcut-clients", workspace }, function(output)
    local clients = vim.json.decode(output)
    if #clients == 1 then return callback(clients[1].token) end
    if #clients == 0 then return vim.notify("No verified RenormTerm client", vim.log.levels.WARN) end
    vim.ui.select(clients, { prompt = "Choose target connection (Esc cancels)",
      format_item = function(client) return client.label end,
    }, function(choice) if choice then callback(choice.token) end end)
  end)
end

local function client_action(action, token, argument)
  local function dispatch(selected)
    local args = { "_manage", "queue-selected", workspace, selected, action }
    if argument then args[#args + 1] = argument end
    call(args)
  end
  require("renorm.menu").close()
  if token then dispatch(token) else choose_client(dispatch) end
end

local split_resize_win, split_resize_ns

local function window_box(win)
  if not api.nvim_win_is_valid(win) then return end
  local pos = vim.fn.win_screenpos(win)
  if not pos or pos[1] == 0 then return end
  return { row = pos[1], col = pos[2],
    width = api.nvim_win_get_width(win), height = api.nvim_win_get_height(win) }
end

local function overlaps(first, first_size, second, second_size)
  return first <= second + second_size - 1 and second <= first + first_size - 1
end

local function boundary_window(box, side, tree)
  local best, best_overlap
  for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
    if win ~= split_resize_win and (main(win) or win == tree) then
      local other = window_box(win)
      if other then
        local match, amount
        if side == "left" then
          match = other.col + other.width == box.col - 1
            and overlaps(other.row, other.height, box.row, box.height)
          amount = math.min(other.row + other.height, box.row + box.height)
            - math.max(other.row, box.row)
        elseif side == "up" then
          match = other.row + other.height == box.row - 1
            and overlaps(other.col, other.width, box.col, box.width)
          amount = math.min(other.col + other.width, box.col + box.width)
            - math.max(other.col, box.col)
        elseif side == "down" then
          match = other.row == box.row + box.height + 1
            and overlaps(other.col, other.width, box.col, box.width)
          amount = math.min(other.col + other.width, box.col + box.width)
            - math.max(other.col, box.col)
        end
        if match and (not best or amount > best_overlap) then
          best, best_overlap = win, amount
        end
      end
    end
  end
  return best
end

local function move_boundary(win, kind, amount)
  if not win then return end
  local fn = kind == "separator" and vim.fn.win_move_separator or vim.fn.win_move_statusline
  pcall(fn, win, amount)
end

local resize_keys = { h = true, H = true, j = true, J = true, k = true, K = true, l = true, L = true }

local function resize_split_step(key)
  local files = require("renorm.files")
  if files.is_sidebar(split_resize_win) then
    if key == "l" then files.resize_width(1) end
    if key == "L" then files.resize_width(-1) end
    return true
  end
  local box = window_box(split_resize_win)
  if not box then return false end
  local tree = files.root_window()
  local function left(amount)
    local other = boundary_window(box, "left", tree)
    if other == tree then
      files.resize_width(amount)
    else
      move_boundary(other, "separator", amount)
    end
  end
  if key == "h" then
    left(-1)
  elseif key == "H" then
    left(1)
  elseif key == "l" then
    move_boundary(split_resize_win, "separator", 1)
  elseif key == "L" then
    move_boundary(split_resize_win, "separator", -1)
  elseif key == "k" then
    move_boundary(boundary_window(box, "up", tree), "statusline", -1)
  elseif key == "K" then
    move_boundary(boundary_window(box, "up", tree), "statusline", 1)
  elseif key == "j" then
    if boundary_window(box, "down", tree) then
      move_boundary(split_resize_win, "statusline", 1)
    end
  elseif key == "J" then
    if boundary_window(box, "down", tree) then
      move_boundary(split_resize_win, "statusline", -1)
    end
  else
    return false
  end
  return true
end

local function stop_split_resize()
  if not split_resize_win and not split_resize_ns then return end
  split_resize_win = nil
  if split_resize_ns then
    vim.on_key(nil, split_resize_ns)
    split_resize_ns = nil
  end
  pcall(api.nvim_del_augroup_by_name, "RenormSplitResize")
  vim.cmd.redrawtabline()
end

function M.exit_resize()
  stop_split_resize()
end

local function enter_split_resize()
  local files = require("renorm.files")
  local win = api.nvim_get_current_win()
  local tree = files.root_window()
  local sidebar = files.is_sidebar(win)
  if not sidebar and not main(win) then
    return vim.notify("Focus the file tree or an editor split before resizing.", vim.log.levels.INFO)
  end
  if zoom then
    return vim.notify("Exit Split Zoom before resizing splits.", vim.log.levels.INFO)
  end
  local enough = sidebar and #main_windows() >= 1
    or (not sidebar and (#main_windows() >= 2 or tree ~= nil))
  if not enough then
    return vim.notify("Open another split before resizing.", vim.log.levels.INFO)
  end
  stop_split_resize()
  split_resize_win = win
  local ns = api.nvim_create_namespace("renorm_split_resize")
  split_resize_ns = ns
  local group = api.nvim_create_augroup("RenormSplitResize", { clear = true })
  vim.on_key(function(key, typed)
    if split_resize_ns ~= ns then return end
    -- on_key runs after mappings, so only the pre-mapping input identifies
    -- the key the user pressed. Mapping output and programmatic input are
    -- consumed without acting, so mapped Resize keys cannot perform edits.
    local name = typed ~= "" and vim.fn.keytrans(typed) or nil
    if not name then
      name = vim.fn.keytrans(key)
      if name:find("Mouse", 1, true) or name:find("ScrollWheel", 1, true) then
        stop_split_resize()
        return nil
      end
      return ""
    end
    if name == "<Esc>" or name == "<C-c>" or name == "q" then
      stop_split_resize()
      return ""
    end
    if name:find("Mouse", 1, true) or name:find("ScrollWheel", 1, true) then
      stop_split_resize()
      return nil
    end
    if resize_keys[name] then resize_split_step(name) end
    -- Keep the modal state until q/Esc; do not leak keys into normal mappings.
    return ""
  end, ns)
  api.nvim_create_autocmd({ "WinLeave", "BufLeave", "InsertEnter", "CmdlineEnter" },
    { group = group, callback = stop_split_resize })
  api.nvim_create_autocmd("WinClosed", { group = group, callback = function(event)
    if tonumber(event.match) == split_resize_win then stop_split_resize() end
  end })
  vim.cmd.redrawtabline()
end

local function enter_pane_resize(token)
  if not workspace then
    return vim.notify("Pane resizing requires a RenormTerm workspace.", vim.log.levels.WARN)
  end
  if not vim.env.ZELLIJ_PANE_ID then
    return vim.notify("Pane resizing requires a Zellij pane.", vim.log.levels.WARN)
  end
  stop_split_resize()
  client_action("resize_pane", token)
end

local function cycle(step)
  local target = api.nvim_get_current_win()
  if not main(target) then return end
  local tabs = vim.tbl_filter(function(tab)
    return is_tab(tab.id) and vim.tbl_contains(members[target] or {}, tab.id)
      and (not identifier(tab.id) or api.nvim_win_get_buf(target) == tab.id or #vim.fn.win_findbuf(tab.id) == 0)
  end, require("bufferline").get_elements().elements)
  if #tabs == 0 then return end
  local current, index = api.nvim_win_get_buf(target), step > 0 and 0 or 1
  for i, tab in ipairs(tabs) do
    if tab.id == current then index = i; break end
  end
  local selected = tabs[(index - 1 + step) % #tabs + 1].id
  if api.nvim_buf_is_valid(selected) then M.click(selected) end
end

function M.action(id, token)
  if not workspace then return end
  local commands = {
    terminal = native_terminal,
    terminal_right = function() native_terminal("right") end,
    terminal_below = function() native_terminal("below") end,
    terminal_persistent = new_terminal,
    history = function() history() end,
    split_right = function() split("right") end,
    split_below = function() split("below") end,
    save_file = save_current,
    save_all = save_all,
    next = function() cycle(1) end,
    previous = function() cycle(-1) end,
    switch_tab = switch_tab,
    tab_left = function()
      step_tab(-1)
      require("renorm.menu").restore(M.input_context())
    end,
    tab_right = function()
      step_tab(1)
      require("renorm.menu").restore(M.input_context())
    end,
    tab_move = function() M.move_menu(api.nvim_get_current_buf()) end,
    tab_rename = function() M.rename() end,
    tab_menu = function() M.menu(api.nvim_get_current_buf()) end,
    zoom_local = local_zoom,
    resize_split = enter_split_resize,
    resize_pane = enter_pane_resize,
    close_split = function() M.merge(false) end,
    only_split = function() M.merge(true) end,
    close_object = function()
      local result = focused("close")
      if result ~= "done" then M.close(nil, token) end
    end,
  }
  if commands[id] then
    commands[id]()
  elseif directions[id] then
    if focused(id) == "outer" then client_action(id, token) end
  elseif id == "detach" then
    call({ "_manage", "queue-selected", workspace, token or "", id })
  elseif vim.tbl_contains({ "folder", "recent", "close", "zoom_outer" }, id) then
    client_action(id == "zoom_outer" and "zoom" or id, token)
  end
end

close_files = function(buffers, discard, on_closed)
  local modified, names, excluded = {}, {}, {}
  for _, buf in ipairs(buffers) do
    if M.file_buffer(buf) then
      excluded[buf] = true
      if vim.bo[buf].modified then
        modified[buf] = api.nvim_buf_get_changedtick(buf)
        names[#names + 1] = file_label(buf)
      end
    end
  end
  local function unchanged(buf)
    return not vim.bo[buf].modified or modified[buf] == api.nvim_buf_get_changedtick(buf)
  end
  local function changed()
    vim.notify("Files changed. Review them before closing.", vim.log.levels.WARN)
  end
  local function finish()
    for _, buf in ipairs(buffers) do
      if M.file_buffer(buf) and not unchanged(buf) then return changed() end
    end
    for _, buf in ipairs(buffers) do
      if M.file_buffer(buf) then
        if not unchanged(buf) then return changed() end
        replace_views(buf, excluded)
        if M.file_buffer(buf) and (vim.bo[buf].buflisted or api.nvim_buf_is_loaded(buf)) then
          if not unchanged(buf) then return changed() end
          -- Keep the splits and let Neovim retire the tab from its buffer list.
          local ok, err = pcall(vim.cmd.bdelete, { count = buf, bang = discard or modified[buf] ~= nil })
          if not ok and api.nvim_buf_is_valid(buf) and vim.bo[buf].buflisted then
            return vim.notify(err, vim.log.levels.ERROR)
          end
        end
      end
    end
    vim.cmd.redrawtabline()
    welcome.update()
    M.schedule_save()
    if on_closed then on_closed() end
  end
  local function save_next(index)
    local buf = buffers[index]
    if not buf then return finish() end
    if not M.file_buffer(buf) or not vim.bo[buf].modified then return save_next(index + 1) end
    if not unchanged(buf) then return changed() end
    return save_file(buf, function(ok, err)
      if not ok then return vim.notify(err, vim.log.levels.ERROR) end
      modified[buf] = nil
      return save_next(index + 1)
    end)
  end
  if discard or not next(modified) then return finish() end
  dialog.choose("Unsaved files\n" .. table.concat(names, "\n"),
    { { "Save", "s" }, { "Discard", "d" }, { "Cancel", "c" } }, function(choice)
      if choice == "Discard" then finish() end
      if choice == "Save" then save_next(1) end
    end)
end

M.close_files = close_files

function M.hide_terminal(buf, except)
  replace_views(buf, { [buf] = true }, except)
  sync_later()
end

-- Leave terminal input on purpose: menus and dialogs use this so their
-- internal stopinsert() is not mistaken for the user browsing output.
function M.stop_input()
  quiet_input = true
  local ok, err = pcall(vim.cmd.stopinsert)
  quiet_input = false
  if not ok then error(err) end
end

function M.input_context()
  local buf, win = api.nvim_get_current_buf(), api.nvim_get_current_win()
  local mode = api.nvim_get_mode().mode
  if terminal(buf) and is_normal(mode) and not vim.b[buf].renorm_browsing then mode = "t" end
  return { buf = buf, source = win, mode = mode }
end

local function tab_owner(buf)
  local here = editor_window()
  local wins = main_windows()
  if zoom then
    wins = {}
    for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
      if zoom.sizes[win] or main(win) then wins[#wins + 1] = win end
    end
  end
  local function owns(win)
    return win and (api.nvim_win_get_buf(win) == buf or vim.tbl_contains(members[win] or {}, buf))
  end
  if owns(here) then return here, wins end
  for _, win in ipairs(wins) do
    if api.nvim_win_get_buf(win) == buf then return win, wins end
  end
  for _, win in ipairs(wins) do
    if owns(win) then return win, wins end
  end
  return here, wins
end

function M.move_menu(buf, context, mouse, copy)
  if not is_tab(buf) then return end
  local source, wins = tab_owner(buf)
  if not source then return end
  local id = identifier(buf)
  local function apply(target, direction)
    local selected = id and (terminal_buffers[id] or 0) or buf
    if selected == 0 or not is_tab(selected) or not api.nvim_win_is_valid(source) then return end
    if target and (not api.nvim_win_is_valid(target)
        or api.nvim_win_get_tabpage(target) ~= api.nvim_win_get_tabpage(source)) then return end
    if zoom and not unzoom() then return end
    if direction then
      api.nvim_set_current_win(source)
      target = split(direction, welcome.empty())
    end
    if not main(target) then return end
    if not copy and not id then
      local index = vim.fn.index(members[source] or {}, selected)
      if index >= 0 then table.remove(members[source], index + 1) end
    end
    api.nvim_win_set_buf(target, selected)
    assign(target, selected)
    if not copy and api.nvim_win_get_buf(source) == selected then
      local next_buf = welcome.empty()
      for _, candidate in ipairs(members[source] or {}) do
        if candidate ~= selected and is_tab(candidate) then next_buf = candidate; break end
      end
      api.nvim_win_set_buf(source, next_buf)
    end
    api.nvim_set_current_win(target)
    if terminal(selected) then
      vim.b[selected].renorm_browsing = nil
      resume_input(target, selected)
    end
    sync_later()
    M.schedule_save()
    welcome.update()
  end
  local destinations = {}
  if not copy then
    local digits = #tostring(math.max(1, #wins - 1))
    for _, win in ipairs(wins) do
      if win ~= source then
        local shown = api.nvim_win_get_buf(win)
        local label = M.name(shown) or (is_tab(shown) and file_label(shown) or "Empty")
        local key = ("%0" .. digits .. "d"):format(#destinations + 1)
        destinations[#destinations + 1] = { key = key, label = "Split " .. key .. " · " .. label,
          run = function() apply(win) end }
      end
    end
  end
  destinations[#destinations + 1] = { key = "r", label = "New split right", run = function() apply(nil, "right") end }
  destinations[#destinations + 1] = { key = "b", label = "New split below", run = function() apply(nil, "below") end }
  require("renorm.menu").open(destinations, mouse, context or M.input_context())
end

function M.menu(buf, mouse)
  local context = M.input_context()
  vim.schedule(function()
    if not is_tab(buf) then return end
    local menu = require("renorm.menu")
    local files = require("renorm.files")
    local entries = {}
    local function add(key, label, run)
      entries[#entries + 1] = { key = key, label = label, run = function(...)
        if is_tab(buf) then run(...) end
      end }
    end
    local function move(ctx, anchor) M.move_menu(buf, ctx, anchor) end
    local id = identifier(buf)
    if id and records[id] then
      add("r", "Rename", function() M.rename(buf) end)
      add("Y", "Copy Working Directory", function()
        call({ "_terminal_cwd", id }, function(path) if path ~= "" then files.copy(path, false) end end)
      end)
      add("u", "History", function()
        if buf ~= api.nvim_get_current_buf() then M.click(buf) end
        show_history(false, buf == context.buf and context.mode or "t")
      end)
      add("m", "Move to Split", move)
      if #vim.fn.win_findbuf(buf) > 0 then
        add("h", "Hide to Background", function() M.hide_terminal(buf) end)
      end
      add("x", "Close", function() M.close(buf) end)
    elseif native(buf) then
      add("r", "Rename", function() M.rename(buf) end)
      add("u", "History", function()
        if buf ~= api.nvim_get_current_buf() then M.click(buf) end
        native_history()
      end)
      add("m", "Move to Split", move)
      if #vim.fn.win_findbuf(buf) > 0 then
        add("h", "Hide to Background", function() M.hide_terminal(buf) end)
      end
      add("x", "Close", function() M.close(buf) end)
    elseif M.file_buffer(buf) then
      local path = api.nvim_buf_get_name(buf)
      add("s", "Save", function()
        save_file(buf, function(ok, err) if not ok and err then vim.notify(err, vim.log.levels.ERROR) end end)
      end)
      if require("renorm.file_tabs").temporary(buf) then
        add("k", "Keep Tab", function() require("renorm.file_tabs").promote(buf) end)
      end
      if path ~= "" then
        if require("renorm.project").contains(path) then
          add("f", "Reveal in File Tree", function() files.reveal(path) end)
        end
        add("y", "Copy Relative Path", function() files.copy(path, true) end)
        add("Y", "Copy Absolute Path", function() files.copy(path, false) end)
      end
      add("v", "Open in Split", function(ctx, anchor) M.move_menu(buf, ctx, anchor, true) end)
      add("m", "Move to Split", move)
      add("x", "Close", function() M.close(buf) end)
      local others, right, after = {}, {}, false
      for _, tab in ipairs(ordered_tabs()) do
        if tab == buf then after = true
        elseif M.file_buffer(tab) then
          others[#others + 1] = tab
          if after then right[#right + 1] = tab end
        end
      end
      if #others > 0 then add("o", "Close Other Files", function() close_files(others) end) end
      if #right > 0 then add("l", "Close Files to the Right", function() close_files(right) end) end
    end
    menu.open(entries, mouse, context)
  end)
end

local function tab_at(pos)
  if vim.o.showtabline == 0 or pos.screenrow ~= 1 then return end
  local state = require("bufferline.state")
  local first = state.left_offset_size + 1
  local file_state = require("renorm.file_tabs")
  for _, component in ipairs(state.visible_components) do
    local width = component.length + (file_state.extra(component.id) or 0)
    if pos.screencol >= first and pos.screencol < first + width then return component.id end
    first = first + width
  end
end

function M.zoom_indicator()
  if split_resize_win then
    local text = vim.o.columns >= 80
      and "  Split Resize · hjkl/HJKL · q/Esc " or "  Split Resize · q/Esc "
    return { text = text, link = "RenormStatusInactive" }
  end
  if not zoom then return end
  return { text = "  Split Zoom · lz ", link = "RenormStatusInactive" }
end

-- Decorate the pinned Bufferline renderer's buffer spans in place. Its
-- opening and closing click markers are identical, with a separate close
-- handler inside the span.
function M.tabline()
  local line = _G.nvim_bufferline()
  if vim.g.renorm_editor_focused == false then
    line = line:gsub("%%#BufferLineIndicatorSelected#", "%%#RenormSplitInactive#")
  end
  local press = tab_press
  if not press or not press.dragged then
    return require("renorm.file_tabs").decorate(line)
  end

  local state = require("bufferline.state")
  local icon = require("bufferline.config").options.indicator.icon
  local drop = "%#RenormTabDrop#" .. icon
  local before, after
  if press.target and press.target ~= press.buf then
    local tabs = ordered_tabs()
    local from, to = vim.fn.index(tabs, press.buf), vim.fn.index(tabs, press.target)
    if from >= 0 and to >= 0 then
      if from > to then
        before = press.target
      else
        for i, component in ipairs(state.visible_components) do
          if component.id == press.target then
            local next_tab = state.visible_components[i + 1]
            if next_tab then before = next_tab.id else after = press.target end
            break
          end
        end
      end
    end
  end

  local cursor, parts = 1, {}
  for _, component in ipairs(state.visible_components) do
    local id = component.id
    if id == press.buf or id == before or id == after then
      local click = ("%%%d@v:lua.___bufferline_private.handle_click@"):format(id)
      local _, start = line:find(click, cursor, true)
      local finish, last
      if start then finish, last = line:find(click, start + 1, true) end
      if finish then
        local body = line:sub(start + 1, finish - 1)
        local indicator, rest = body:match("^(%%#[^#]+#)(.*)$")
        local glyph = rest and rest:sub(1, #icon) == icon and icon or " "
        if indicator and rest:sub(1, #glyph) == glyph then
          if id == press.buf then
            body = body:gsub("%%#BufferLine(%w+)#", function(group)
              if group:match("^Separator") then return end
              return group == "IndicatorSelected" and "%#RenormTabDragIndicator#" or "%#RenormTabDrag#"
            end)
          end
          if id == before then
            body = body:gsub("^%%#[^#]+#", "", 1)
            body = drop .. body:sub(#glyph + 1)
          end
        end
        parts[#parts + 1] = line:sub(cursor, start) .. body .. line:sub(finish, last)
        cursor = last + 1
        if id == after then
          local suffix = line:sub(cursor)
          local hl, blank = suffix:match("^(%%#BufferLineTruncMarker#)( )")
          if blank then
            parts[#parts + 1] = drop .. hl
            cursor = cursor + #hl + #blank
          elseif suffix:sub(1, #"%#BufferLineFill#%=") == "%#BufferLineFill#%=" then
            -- The alignment directive supplies the blank cell, if there is room.
            local fill = cursor + #"%#BufferLineFill#"
            local unaligned = line:sub(1, fill - 1) .. line:sub(fill + 2)
            local occupied = api.nvim_eval_statusline(unaligned, { use_tabline = true }).width
            if occupied < vim.o.columns then parts[#parts + 1] = drop end
          end
        end
      end
    end
  end
  parts[#parts + 1] = line:sub(cursor)
  return require("renorm.file_tabs").decorate(table.concat(parts))
end

local function cancel_press()
  local press = tab_press
  tab_press = nil
  last_click = nil
  if press then
    if press.dragged then vim.schedule(vim.cmd.redrawtabline) end
    require("renorm.menu").restore(press.context)
  end
end

function M.press(buf)
  local pos = vim.fn.getmousepos()
  if pos.screenrow ~= 1 or not is_tab(buf) then return end
  require("renorm.menu").close()
  pointer = nil
  tab_press = { buf = buf, column = pos.screencol, context = M.input_context() }
end

function M.schedule_save()
  if save_timer and not save_timer:is_closing() and refreshed and not restoring then
    save_timer:start(500, 0, vim.schedule_wrap(M.save_layout))
  end
end

function M.setup()
  if not workspace then return end
  save_timer = assert(vim.uv.new_timer())
  local keys = vim.api.nvim_create_namespace("renorm_terminal_input")
  vim.on_key(function(key, typed)
    local name = vim.fn.keytrans(key)
    local buf, win = api.nvim_get_current_buf(), api.nvim_get_current_win()
    local mode = api.nvim_get_mode().mode
    local mouse = name:gsub("^<[234]%-", "<")
    terminal_exit = nil
    if mouse == "<LeftMouse>" then
      if tab_press then cancel_press() end
      local pos = vim.fn.getmousepos()
      if terminal(buf) or pos.winid ~= win then
        pointer = pos.winid == 0 and win or pos.winid
      end
      if mode == "t" then terminal_exit = "mouse" end
    elseif tab_press and (mouse == "<LeftDrag>" or mouse == "<LeftRelease>") then
      local press, pos = tab_press, vim.fn.getmousepos()
      press.dragged = press.dragged or pos.screenrow ~= 1 or math.abs(pos.screencol - press.column) >= 2
      local target = tab_at(pos)
      if mouse == "<LeftDrag>" then
        vim.schedule(function()
          if tab_press == press and press.dragged then
            press.target = target
            vim.cmd.redrawtabline()
          end
        end)
      else
        tab_press, pointer = nil, nil
        vim.schedule(function()
          if press.dragged then vim.cmd.redrawtabline() end
          if api.nvim_get_current_win() == press.context.source and api.nvim_get_current_buf() == press.context.buf then
            if press.dragged then
              last_click = nil
              if target then reorder(press.buf, target) end
            elseif target == press.buf then
              local now = vim.uv.now()
              if last_click and last_click.buf == press.buf and now - last_click.time < 500 then
                last_click = nil
                require("renorm.file_tabs").promote(press.buf)
              else
                last_click = { buf = press.buf, time = now }
              end
              M.click(press.buf)
            else
              last_click = nil
            end
          end
          require("renorm.menu").restore(press.context)
        end)
      end
      return ""
    elseif mouse == "<LeftRelease>" then
      local click = pointer
      pointer = nil
      if click == win then resume_if_idle(buf, true) end
    elseif name ~= "<MouseMove>" then
      pointer = nil
    end
    if not persistent(buf) then return end
    if name == "<ScrollWheelUp>" and typed ~= "" then
      local hovered = vim.fn.getmousepos().winid
      if hovered == win or hovered == 0 then
        if mode == "t" then terminal_exit = "wheel"
        elseif is_normal(mode) then show_history(true, mode) end
      end
    elseif mode == "t" and name == "<C-N>" then
      terminal_exit = "browse"
    end
  end, keys)
  api.nvim_create_autocmd("ModeChanged", { callback = function()
    local buf = api.nvim_get_current_buf()
    if not terminal(buf) then return end
    if vim.v.event.new_mode == "t" then
      vim.b[buf].renorm_browsing = nil
    elseif vim.v.event.old_mode == "t" then
      if terminal_exit == "mouse" then
        -- Neovim consumes a left press by leaving Terminal mode when the
        -- program has not requested mouse reporting. The release restores
        -- input unless the gesture becomes a Visual selection.
      elseif persistent(buf) then
        if terminal_exit == "browse" then
          vim.b[buf].renorm_browsing = true
        elseif terminal_exit == "wheel" then
          show_history(true, "t")
        end
      elseif not quiet_input then
        -- Esc and <C-\><C-n> leave a native terminal deliberately.
        vim.b[buf].renorm_browsing = true
      end
    elseif vim.v.event.new_mode:match("^[vV\22]") then
      vim.b[buf].renorm_browsing = true
    end
  end })
  api.nvim_create_autocmd("TermRequest", { callback = function(event)
    local sequence = event.data and event.data.sequence
    if type(sequence) ~= "string" or not sequence:match("^\27%][02];") then return end
    local id = identifier(event.buf)
    if id then titles[id] = vim.b[event.buf].term_title end
    if title_scheduled then return end
    title_scheduled = true
    vim.defer_fn(function()
      title_scheduled = false
      vim.cmd.redrawtabline()
    end, 100)
  end })
  api.nvim_create_autocmd({ "BufEnter", "WinEnter", "TabEnter" }, { callback = function()
    local buf, win = api.nvim_get_current_buf(), api.nvim_get_current_win()
    if tab_press and (tab_press.context.source ~= win or tab_press.context.buf ~= buf) then cancel_press() end
    -- History and menus return to the same view and preserve its browsing mode.
    if api.nvim_win_get_config(win).relative ~= "" then return end
    local switched = win ~= focused_win or buf ~= focused_buf
    focused_win, focused_buf = win, buf
    if terminal(buf) then
      if switched then vim.b[buf].renorm_browsing = nil end
      if not pointer then resume_input(win, buf) end
    end
  end })
  api.nvim_create_autocmd({ "BufEnter", "BufWinEnter", "WinEnter", "TabEnter", "WinClosed", "WinResized", "WinScrolled" }, { callback = function()
    sync_later()
    if not restoring then track(api.nvim_get_current_win()) end
    M.schedule_save()
  end })
  api.nvim_create_autocmd("WinClosed", { callback = function(event)
    local win = tonumber(event.match)
    restore_pending[win] = nil
    if tab_press and tab_press.context.source == win then cancel_press() end
    if not restoring and (main(win) or members[win]) then
      closed_windows[win] = api.nvim_win_get_tabpage(win)
    end
  end })
  api.nvim_create_autocmd({ "FocusLost", "VimResized" }, { callback = cancel_press })
  api.nvim_create_autocmd("OptionSet", { pattern = "modified", callback = function(event)
    if restoring then return end
    for _, win in ipairs(vim.fn.win_findbuf(event.buf)) do
      if main(win) then assign(win, event.buf) end
    end
  end })
  api.nvim_create_autocmd({ "BufDelete", "BufWipeout" }, { callback = function(event)
    for win, pending in pairs(restore_pending) do
      if pending.buf == event.buf then restore_pending[win] = nil end
    end
    local native = native_id(event.buf)
    if native and native_buffers[native] == event.buf then native_buffers[native] = nil end
    local position = vim.fn.index(tab_order, event.buf)
    if position >= 0 then table.remove(tab_order, position + 1) end
    for _, list in pairs(members) do
      local index = vim.fn.index(list, event.buf)
      if index >= 0 then table.remove(list, index + 1) end
    end
    sync_later()
    M.schedule_save()
  end })
  api.nvim_create_autocmd("TermClose", { callback = function(event)
    local buf = event.buf
    if api.nvim_buf_is_valid(buf) and vim.bo[buf].buftype == "terminal" then
      vim.b[buf].renorm_closed = true
    end
    if identifier(buf) then
      refresh()
    elseif vim.b[buf].renorm_native then
      -- RenormTerm-created native terminals end with their shell. Raw
      -- :terminal buffers keep Neovim's own behavior and stay until closed.
      vim.schedule(function()
        if vim.v.exiting ~= vim.NIL or not api.nvim_buf_is_valid(buf) then return end
        if not vim.b[buf].renorm_closed then return end
        remove(buf)
      end)
    end
  end })
  api.nvim_create_autocmd("VimEnter", { once = true, callback = function()
    refresh()
    api.nvim_create_autocmd("FocusGained", { callback = function() refresh() end })
    api.nvim_create_autocmd("VimLeavePre", { once = true, callback = function()
      save_timer:stop()
      save_timer:close()
      -- The final layout must use one fresh observation shared with preview
      -- persistence, before the viewer panes are closed.
      require("renorm.preview").finalize()
      M.save_layout()
    end })
  end })
end

return M
