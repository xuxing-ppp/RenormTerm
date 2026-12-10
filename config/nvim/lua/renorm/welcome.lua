local M = {}
local api = vim.api
local placeholder, page, ready, scheduled
local entries

local function scratch(name)
  local buf = api.nvim_create_buf(false, true)
  api.nvim_buf_set_name(buf, "renorm-ui://" .. name)
  vim.bo[buf].bufhidden = "hide"
  vim.bo[buf].modifiable = false
  return buf
end

function M.empty()
  if not placeholder or not api.nvim_buf_is_valid(placeholder) then placeholder = scratch("empty") end
  return placeholder
end

function M.is_aux(buf)
  return buf == page or buf == placeholder
end

function M.pristine(buf)
  return api.nvim_buf_is_valid(buf) and vim.bo[buf].buftype == "" and not vim.bo[buf].modified
    and api.nvim_buf_get_name(buf) == "" and api.nvim_buf_line_count(buf) == 1
    and api.nvim_buf_get_lines(buf, 0, 1, false)[1] == ""
end

function M.retire(buf)
  if not M.pristine(buf) then return end
  vim.bo[buf].buflisted = false
  vim.bo[buf].bufhidden = "wipe"
end

local function make_page()
  if page and api.nvim_buf_is_valid(page) then return page end
  page = scratch("welcome")
  vim.b[page].snacks_main = true
  vim.bo[page].filetype = "renorm_welcome"
  local lines = { "RenormTerm", "", "Edit project files and keep terminals running across reconnects.", "" }
  local actions = {}
  for _, entry in ipairs(entries) do
    lines[#lines + 1] = entry.desc .. "  ·  " .. entry.label()
    actions[#lines] = entry.run
  end
  vim.bo[page].modifiable = true
  api.nvim_buf_set_lines(page, 0, -1, false, lines)
  vim.bo[page].modifiable = false
  vim.bo[page].modified = false
  local ns = api.nvim_create_namespace("RenormWelcome")
  api.nvim_buf_set_extmark(page, ns, 0, 0, { line_hl_group = "Title" })
  for line in pairs(actions) do
    api.nvim_buf_set_extmark(page, ns, line - 1, 0, { line_hl_group = "Underlined" })
  end
  local function activate(line)
    if actions[line] then vim.schedule(actions[line]) end
  end
  vim.keymap.set("n", "<CR>", function() activate(api.nvim_win_get_cursor(0)[1]) end, { buffer = page })
  vim.keymap.set("n", "<LeftRelease>", function()
    local mouse = vim.fn.getmousepos()
    if actions[mouse.line] and api.nvim_win_is_valid(mouse.winid) and api.nvim_win_get_buf(mouse.winid) == page then
      local first = vim.fn.screenpos(mouse.winid, mouse.line, 1)
      local last = vim.fn.screenpos(mouse.winid, mouse.line, #lines[mouse.line])
      if mouse.screenrow < first.row or mouse.screenrow > last.row
        or (mouse.screenrow == first.row and mouse.screencol < first.col)
        or (mouse.screenrow == last.row and mouse.screencol > last.endcol) then
        return
      end
      activate(mouse.line)
    end
  end, { buffer = page })
  return page
end

local function actual(buf)
  local bo = vim.bo[buf]
  return bo.buflisted and (vim.b[buf].renorm_terminal_id or bo.buftype == "terminal"
    or (bo.buftype == "" and (api.nvim_buf_get_name(buf) ~= "" or bo.modified)))
end

local function reconcile()
  if not ready or vim.v.exiting ~= vim.NIL then return end
  local has_tabs = vim.iter(api.nvim_list_bufs()):any(actual)
  local current = api.nvim_get_current_win()
  local target
  local shown = page and vim.fn.win_findbuf(page) or {}
  if not has_tabs then
    target = api.nvim_win_get_buf(current) == placeholder and api.nvim_win_get_config(current).relative == ""
      and current or shown[1]
    if not target then
      for _, win in ipairs(api.nvim_tabpage_list_wins(0)) do
        if api.nvim_win_get_config(win).relative == "" and api.nvim_win_get_buf(win) == placeholder then
          target = win
          if win == current then break end
        end
      end
    end
  end
  for _, win in ipairs(shown) do
    if win ~= target then api.nvim_win_set_buf(win, M.empty()) end
  end
  if target and api.nvim_win_get_buf(target) ~= page then
    api.nvim_win_set_buf(target, make_page())
    local opts = vim.wo[target][0]
    opts.number = false
    opts.relativenumber = false
    opts.signcolumn = "no"
    opts.wrap = true
    opts.linebreak = true
    opts.statusline = " RenormTerm "
  end
end

function M.update()
  if scheduled then return end
  scheduled = true
  vim.schedule(function()
    scheduled = false
    reconcile()
  end)
end

function M.recovered()
  ready = true
  M.update()
end

function M.setup(actions)
  if not vim.env.RENORM_WORKSPACE then return end
  entries = actions
  require("renorm.files").setup()
  local group = api.nvim_create_augroup("RenormWelcome", { clear = true })
  api.nvim_create_autocmd("VimEnter", { group = group, once = true, callback = function()
    if vim.fn.argc() == 0 and M.pristine(api.nvim_get_current_buf()) then
      M.retire(api.nvim_get_current_buf())
      api.nvim_win_set_buf(0, M.empty())
    end
  end })
  api.nvim_create_autocmd({ "BufEnter", "BufAdd", "BufWinEnter", "WinClosed", "WinEnter", "WinNew", "TabEnter" },
    { group = group, callback = M.update })
  api.nvim_create_autocmd("OptionSet", { group = group, pattern = "modified", callback = M.update })
  api.nvim_create_autocmd({ "BufDelete", "BufWipeout" }, { group = group, callback = function(ev)
    if not actual(ev.buf) then return end
    local wins = vim.fn.win_findbuf(ev.buf)
    if #wins == 0 then wins = { api.nvim_get_current_win() } end
    vim.schedule(function()
      if not ready or vim.v.exiting ~= vim.NIL then return end
      for _, win in ipairs(wins) do
        if api.nvim_win_is_valid(win) then
          local buf = api.nvim_win_get_buf(win)
          local terminals = require("renorm.terminals")
          if M.pristine(buf) and terminals.is_main(win) then
            M.retire(buf)
            terminals.fill_view(win)
          end
        end
      end
      M.update()
    end)
  end })
end

return M
