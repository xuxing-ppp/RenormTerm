local M = {}
local api = vim.api
local settings = require("renorm.settings")

local styled = { "BufferLineBuffer", "BufferLineBufferVisible", "BufferLineBufferSelected",
  "RenormTabDrag", "RenormTabDragIndicator" }
local variants = {}

local function normalized(path)
  return vim.fs.normalize(path)
end

local function canonical(path)
  return vim.uv.fs_realpath(path) or normalized(path)
end

local function listed(path)
  local buf = vim.fn.bufnr(path)
  if buf > 0 and api.nvim_buf_is_valid(buf) and vim.bo[buf].buflisted
    and canonical(api.nvim_buf_get_name(buf)) == canonical(path) then return buf end
end

-- A named, listed buffer alone does not prove the edit succeeded. Require a
-- loaded regular file buffer for the exact path.
local function opened(path, buf)
  return type(buf) == "number" and api.nvim_buf_is_valid(buf) and api.nvim_buf_is_loaded(buf)
    and vim.bo[buf].buflisted and vim.bo[buf].buftype == ""
    and require("renorm.terminals").file_buffer(buf)
    and canonical(api.nvim_buf_get_name(buf)) == canonical(path)
    and vim.fn.filereadable(path) == 1
end

local function temporary(buf)
  return type(buf) == "number" and api.nvim_buf_is_valid(buf)
    and vim.b[buf].renorm_preview == true
end

function M.temporary(buf)
  return temporary(buf)
end

local function watch(buf)
  if vim.b[buf].renorm_preview_watch then return end
  api.nvim_buf_attach(buf, false, {
    on_lines = function()
      vim.schedule(function()
        if temporary(buf) and api.nvim_buf_is_valid(buf) and vim.bo[buf].modified then
          M.promote(buf)
        end
      end)
    end,
  })
  -- nvim_buf_attach() refuses a second attachment for the same buffer, so the
  -- flag only records that this buffer has already been offered to it.
  vim.b[buf].renorm_preview_watch = true
end

local function mark(buf)
  vim.b[buf].renorm_preview = true
  watch(buf)
end

local function first_temporary()
  for _, buf in ipairs(api.nvim_list_bufs()) do
    if temporary(buf) and vim.bo[buf].buflisted and vim.bo[buf].buftype == "" then return buf end
  end
end

function M.promote(buf, redraw)
  if not temporary(buf) then return false end
  vim.b[buf].renorm_preview = nil
  if redraw ~= false then vim.cmd.redrawtabline() end
  return true
end

function M.promote_all()
  local changed = false
  for _, buf in ipairs(api.nvim_list_bufs()) do
    if M.promote(buf, false) then changed = true end
  end
  if changed then vim.cmd.redrawtabline() end
end

-- Promotion is separate from file opening: previews call this only after the
-- requested source has actually opened successfully.
function M.promote_path(path)
  if not path or path == "" then return false end
  local name = canonical(path)
  for _, buf in ipairs(api.nvim_list_bufs()) do
    if temporary(buf) and vim.bo[buf].buflisted and vim.bo[buf].buftype == ""
      and canonical(api.nvim_buf_get_name(buf)) == name then
      return M.promote(buf)
    end
  end
  return false
end

local function eligible(options)
  return settings.file_tabs() == "preview"
    and vim.env.RENORM_WORKSPACE and not vim.env.RENORM_BROWSE_RESULT
    and not (options and options.permanent)
end

function M.open(path, edit, options)
  if not path or path == "" or not eligible(options) then return edit() end

  -- An already-open file keeps its own temporary/permanent status.
  if listed(path) then return edit() end

  local old = first_temporary()
  if not old then
    edit()
    local buf = listed(path)
    if opened(path, buf) and not vim.bo[buf].modified then
      mark(buf)
      vim.cmd.redrawtabline()
    end
    return
  end

  -- A failed or cancelled open must leave the current preview tab untouched.
  if vim.fn.filereadable(path) ~= 1 or vim.fn.isdirectory(path) == 1 then
    return edit()
  end

  edit()
  local buf = listed(path)
  if buf == old or not opened(path, buf) then return end
  -- Never turn a buffer that already carries edits into a temporary preview.
  if vim.bo[buf].modified then return end

  -- Revalidate immediately before touching the old buffer. A preview that
  -- became modified is promoted, never discarded.
  if not temporary(old) then return end
  if vim.bo[old].modified then
    M.promote(old)
    return
  end

  -- A pending preview for this source cannot outlive the buffer it watches.
  local preview = package.loaded["renorm.preview"]
  if preview and preview.cancel_pending_for_path then
    preview.cancel_pending_for_path(vim.api.nvim_buf_get_name(old))
  end

  if require("renorm.terminals").replace_file_tab(old, buf) then
    mark(buf)
    vim.cmd.redrawtabline()
  else
    M.promote(old)
  end
end

local function variant(group)
  if variants[group] then return variants[group] end
  local ok, attrs = pcall(api.nvim_get_hl, 0, { name = group, link = false })
  if not ok or type(attrs) ~= "table" or vim.tbl_isempty(attrs) then return end
  attrs.default = nil
  attrs.italic = true
  local cterm = type(attrs.cterm) == "table" and attrs.cterm or {}
  attrs.cterm = vim.tbl_extend("force", cterm, { italic = true })
  local name = "RenormPreview" .. group:gsub("[^%w]", "")
  if not pcall(api.nvim_set_hl, 0, name, attrs) then return end
  variants[group] = name
  return name
end

function M.styles()
  for _, group in ipairs(styled) do variant(group) end
end

-- Only preview buffers are decorated, and only inside their click-delimited
-- Bufferline span. No general tabline parsing is involved.
function M.decorate(line)
  local found
  for _, buf in ipairs(api.nvim_list_bufs()) do
    if temporary(buf) then found = true; break end
  end
  if not found then return line end
  local state = require("bufferline.state")
  local cursor, parts, changed = 1, {}, false
  for _, component in ipairs(state.visible_components) do
    local id = component.id
    if temporary(id) then
      local click = ("%%%d@v:lua.___bufferline_private.handle_click@"):format(id)
      local _, start = line:find(click, cursor, true)
      local finish, last
      if start then finish, last = line:find(click, start + 1, true) end
      if finish then
        local body = line:sub(start + 1, finish - 1)
        local updated = body
        for _, group in ipairs(styled) do
          local target = variant(group)
          if target then updated = updated:gsub("%%#" .. group .. "#", "%%#" .. target .. "#") end
        end
        if updated ~= body then changed = true end
        parts[#parts + 1] = line:sub(cursor, start) .. updated
        cursor = last + 1
      end
    end
  end
  if not changed then return line end
  parts[#parts + 1] = line:sub(cursor)
  return table.concat(parts)
end

function M.setup()
  local group = api.nvim_create_augroup("RenormFileTabs", { clear = true })
  local function promote_modified(buf)
    if api.nvim_buf_is_valid(buf) and vim.bo[buf].modified then M.promote(buf) end
  end
  api.nvim_create_autocmd("BufModifiedSet", { group = group, callback = function(event)
    if vim.bo[event.buf].modified then M.promote(event.buf) end
  end })
  api.nvim_create_autocmd({ "TextChanged", "TextChangedI" }, {
    group = group, callback = function(event) promote_modified(event.buf) end,
  })
  local function clear(buf)
    if not api.nvim_buf_is_valid(buf) then return end
    if not vim.b[buf].renorm_preview and not vim.b[buf].renorm_preview_watch then return end
    vim.b[buf].renorm_preview = nil
    vim.b[buf].renorm_preview_watch = nil
    vim.cmd.redrawtabline()
  end
  -- :bd keeps the buffer object while unlisting it, so its marker would
  -- otherwise survive after it is no longer a tab.
  api.nvim_create_autocmd({ "BufDelete", "BufWipeout" }, {
    group = group, callback = function(event) clear(event.buf) end,
  })
  api.nvim_create_autocmd("BufUnload", {
    group = group,
    callback = function(event)
      if api.nvim_buf_is_valid(event.buf) and not vim.bo[event.buf].buflisted then clear(event.buf) end
    end,
  })
  local function reset()
    variants = {}
    vim.cmd.redrawtabline()
  end
  api.nvim_create_autocmd("ColorScheme", { group = group, callback = reset })
  api.nvim_create_autocmd("OptionSet", { group = group, pattern = "background", callback = reset })
end

return M
