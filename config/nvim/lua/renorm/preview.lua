local M = {}
local workspace = require("renorm.workspace")
local filetype = require("renorm.filetype")
local features = require("renorm.features")
local settings = require("renorm.preview_settings")
local preferences = require("renorm.settings")
local sync = require("renorm.sync")
local instances = {}
local exports = {}
local pane_states = {}
local sequence = 0
local pin_sequence = 0
local queued = {}
local finalized
local mark_command = "renorm-session"
-- Neovim 0.12 can turn a notification into a blocking hit-enter prompt, which
-- stops the event loop while a preview has focus and would freeze conversions.
-- Ask it to truncate the message instead of waiting for a key.
local notify_options = vim.fn.has("nvim-0.12") == 1 and { _truncate = true } or nil
local function notify(message, level)
  vim.notify(message, level, notify_options)
end
M.notify = notify
local conversion_timeout = 120000
local restore_conversion_wait = conversion_timeout + 2000
local live_start_timeout = 10000
local live_export_timeout = 30000
local owned_clients = {}
local lifecycle = vim.api.nvim_create_augroup("RenormPreviewLifecycle", { clear = true })
local stop_sweep
local ensure_sweep

local function request_save()
  local terminals = package.loaded["renorm.terminals"]
  if terminals then terminals.schedule_save() end
end

local function read_state(path)
  if vim.fn.filereadable(path) ~= 1 then return end
  local ok, state = pcall(function() return vim.json.decode(table.concat(vim.fn.readfile(path), "\n")) end)
  if ok and type(state) == "table" then return state end
end

local function file_sha256(path)
  local fd = vim.uv.fs_open(path, "r", 438)
  if not fd then return end
  local stat = vim.uv.fs_fstat(fd)
  local data = stat and vim.uv.fs_read(fd, stat.size, 0)
  vim.uv.fs_close(fd)
  if data then return vim.fn.sha256(data) end
end

local function pdf_command(pane, command)
  local args = { "write", "--pane-id", pane }
  for byte = 1, #command do args[#args + 1] = tostring(command:byte(byte)) end
  args[#args + 1] = "13"
  return workspace.action(args)
end

local function resume_pdf(current, attempts)
  if current.closed or attempts == 0 then return end
  local result = workspace.action({ "dump-screen", "--pane-id", current.pane })
  if result and result.code == 0 and result.stdout:find("NORMAL", 1, true) then
    pdf_command(current.pane, ":jump " .. mark_command)
  else
    vim.defer_fn(function() resume_pdf(current, attempts - 1) end, 150)
  end
end

local function preview_dir()
  local base = vim.env.RENORM_CACHE or vim.fn.stdpath("cache")
  if vim.env.RENORM_WORKSPACE and vim.env.RENORM_WORKSPACE:match("^renormterm%-%x+$") then
    base = base .. "/workspaces/" .. vim.env.RENORM_WORKSPACE
  end
  return base .. "/preview/" .. vim.fn.getpid()
end

function M.export_dir()
  return preview_dir() .. "/exports"
end

local function live_output(root, path)
  local relative = type(root) == "string" and root ~= ""
    and vim.fs.relpath(root, path) or nil
  if not relative or relative == "" then
    relative = vim.fn.fnamemodify(path, ":t")
  end
  local directory = vim.fs.dirname(relative)
  local name = vim.fn.fnamemodify(relative, ":t"):gsub("%.typ$", "")
  local prefix = directory ~= "." and directory ~= "" and ("/" .. directory) or ""
  return M.export_dir() .. prefix .. "/" .. name .. ".pdf"
end

local function live_conflict(current, output)
  for _, other in pairs(instances) do
    if other ~= current and not other.closed and other.backend == "watch"
        and other.output == output and other.realpath ~= current.realpath then
      return other
    end
  end
end

local function select_live_output(current, client)
  local root = client and client.root_dir
  if type(root) ~= "string" or root == "" then root = current.root end
  local output = live_output(root, current.path)
  local other = live_conflict(current, output)
  if other then return nil, nil, other end
  if current.output and current.output ~= output and not exports[current.output] then
    vim.fn.delete(current.output)
  end
  current.output = output
  current.live_client_id = client and client.id or nil
  vim.fn.mkdir(vim.fs.dirname(output), "p", 448)
  return output, client and client.id
end

local function exporting(current)
  for _, claim in pairs(exports) do
    if claim.current == current then return true end
  end
  return false
end

local function cleanup_source(current)
  local buf = current.source
  if not current.source_owned or not buf or not vim.api.nvim_buf_is_valid(buf) then return end
  if vim.bo[buf].modified or vim.fn.buflisted(buf) == 1 or #vim.fn.win_findbuf(buf) > 0 then return end
  pcall(vim.api.nvim_buf_delete, buf, { force = false })
  current.source = nil
end

function M.requires_tinymist()
  local sync = package.loaded["renorm.sync"]
  if sync and sync.shutting_down() then return true end
  for _, current in pairs(instances) do
    if not current.closed and current.backend == "watch" then return true end
  end
  if next(exports) then return true end
  for _, record in ipairs(queued) do
    if record.kind == "watch" then return true end
  end
  return false
end

local function maybe_release_preview_service()
  if M.requires_tinymist() then return end
  -- A language component owns its client; release only preview-scoped clients.
  if not features.language("typst", "lsp") then
    local tinymist = require("renorm.tinymist")
    for id in pairs(owned_clients) do
      local client = vim.lsp.get_client_by_id(id)
      if client then tinymist.shutdown_client(client) end
      owned_clients[id] = nil
    end
  end
  require("renorm.tinymist").cleanup()
end

function M.release_service()
  maybe_release_preview_service()
end

local function displayed_owner()
  for _, current in pairs(instances) do
    if not current.closed and current.pane then return true end
  end
  return false
end

local function dispose(current)
  if instances[current.key] == current then instances[current.key] = nil end
  current.closed = true
  sync.stop(current)
  if current.job then
    pcall(function() current.job:kill(9) end)
    current.job = nil
  end
  if current.timer then current.timer:stop(); current.timer:close() end
  if current.startup then current.startup:stop(); current.startup:close() end
  if current.group then vim.api.nvim_del_augroup_by_id(current.group) end
  if current.backend == "watch" and current.output then vim.fn.delete(current.output) end
  vim.fn.delete(current.dir, "rf")
  if not exporting(current) then cleanup_source(current) end
  if not displayed_owner() then stop_sweep() end
  request_save()
  maybe_release_preview_service()
end

local function live_panes()
  local list = workspace.panes()
  if not list then return end
  local live = {}
  for _, entry in ipairs(list) do
    if not entry.is_plugin and not entry.exited then
      live[entry.pane_id or ("terminal_" .. tostring(entry.id))] = true
    end
  end
  return live
end

local function preview_title(current)
  return "Preview · " .. vim.fn.fnamemodify(current.path, ":t")
    .. (current.pinned and " ⚑" or "")
end

local function rename_preview(current)
  if not current.pane or current.closed then return end
  local pane, title = current.pane, preview_title(current)
  vim.schedule(function()
    if not current.closed and current.pane == pane then
      workspace.action({ "rename-pane", "--pane-id", pane, title })
    end
  end)
end

-- A restored preview was committed by an earlier session. When a user opens
-- something new before restoration finishes, keep at most one unpinned preview
-- by pinning every saved preview that is still queued or already restored.
local function restoring()
  if #queued > 0 then return true end
  for _, current in pairs(instances) do
    if current.restored and not current.closed and not current.started then return true end
  end
  return false
end

local function pin_restored_unpinned()
  if not restoring() then return false end
  local changed = false
  for _, current in pairs(instances) do
    if current.restored and not current.closed and not current.pinned then
      current.pinned = true
      rename_preview(current)
      changed = true
    end
  end
  for _, record in ipairs(queued) do
    if not record.pinned then record.pinned = true; changed = true end
  end
  return changed
end

local function unpinned_instance()
  for _, current in pairs(instances) do
    if not current.closed and not current.pinned then return true end
  end
  return false
end

local function replacement_pending()
  for _, current in pairs(instances) do
    if not current.closed and (current.starting or current.predecessor or current.close_requested) then
      return true
    end
  end
  return false
end

local function committed_unpinned(exclude)
  local selected
  for _, current in pairs(instances) do
    if current ~= exclude and not current.closed and current.started and not current.starting
      and not current.pinned and not current.superseded and not current.close_requested
      and current.pane then
      if not selected or current.order < selected.order then selected = current end
    end
  end
  return selected
end

local function assign_pin_order(current)
  pin_sequence = math.max(pin_sequence, sequence) + 1
  current.pin_order = pin_sequence
end

-- Restored pinned previews already own their pane while their viewer is still
-- starting; they are valid split targets for the following restored record.
local function valid_pinned_preview(current)
  return not current.closed and not current.starting and not current.close_requested
    and not current.superseded and current.pinned and current.pane
    and (current.started or current.restored)
end

local function pane_key(pane)
  return pane.pane_id or ("terminal_" .. tostring(pane.id))
end

local function observed_pane(observed, id)
  for _, pane in ipairs(observed or {}) do
    if not pane.is_plugin and pane_key(pane) == id then return pane end
  end
end

-- Use the most recent Pin while the session is live; restored records retain
-- their existing creation/restore order until pinned again.
local function pinned_target(observed)
  local present = {}
  for _, entry in ipairs(observed) do
    if not entry.is_plugin then present[pane_key(entry)] = entry end
  end
  local editor_id = vim.env.ZELLIJ_PANE_ID and ("terminal_" .. vim.env.ZELLIJ_PANE_ID) or nil
  local editor = editor_id and present[editor_id] or nil
  local tab = editor and editor.tab_id or nil
  local selected, rank, order
  for _, current in pairs(instances) do
    if valid_pinned_preview(current) then
      local pane = present[current.pane]
      if pane and not pane.exited and not pane.is_plugin and not pane.is_floating
        and not pane.is_suppressed and (tab == nil or pane.tab_id == tab) then
        local current_rank = current.pin_order or current.order
        if not selected or current_rank > rank or (current_rank == rank and current.order > order) then
          selected, rank, order = current, current_rank, current.order
        end
      end
    end
  end
  return selected
end

local function content_pane_count(observed, editor)
  local tab = editor and editor.tab_id
  local count = 0
  for _, pane in ipairs(observed or {}) do
    if not pane.is_plugin and not pane.is_floating and not pane.is_suppressed and not pane.exited
      and (tab == nil or pane.tab_id == nil or pane.tab_id == tab) then
      count = count + 1
    end
  end
  return count
end

local has_ffi, ffi = pcall(require, "ffi")
local winsize_request = vim.uv.os_uname().sysname == "Darwin" and 0x40087468 or 0x5413
if has_ffi and not pcall(ffi.typeof, "struct renorm_winsize") then
  pcall(ffi.cdef, [[
    struct renorm_winsize {
      unsigned short ws_row;
      unsigned short ws_col;
      unsigned short ws_xpixel;
      unsigned short ws_ypixel;
    };
    int ioctl(int fd, unsigned long request, ...);
  ]])
end

local function cell_pixel_size()
  if not has_ffi or #vim.api.nvim_list_uis() == 0 then return end
  local winsize = ffi.new("struct renorm_winsize[1]")
  for _, fd in ipairs({ 0, 1, 2 }) do
    local ok, result = pcall(function() return ffi.C.ioctl(fd, winsize_request, winsize) end)
    if ok and result == 0 then
      local columns, rows = tonumber(winsize[0].ws_col), tonumber(winsize[0].ws_row)
      local width, height = tonumber(winsize[0].ws_xpixel), tonumber(winsize[0].ws_ypixel)
      if columns and rows and width and height
        and columns > 0 and rows > 0 and width > 0 and height > 0 then
        return height / rows, width / columns
      end
    end
  end
end

local function adaptive_split_direction(pane)
  local columns = pane and pane.pane_columns
  local rows = pane and pane.pane_rows
  if type(columns) ~= "number" or type(rows) ~= "number" then return "right" end
  local cell_height, cell_width = cell_pixel_size()
  if not cell_height or not cell_width then
    cell_height, cell_width = 2, 1
  end
  if rows * cell_height > columns * cell_width then
    return "down"
  end
  return "right"
end

local function native_split_direction(observed, editor)
  if content_pane_count(observed, editor) <= 1 then return nil end
  local layout = workspace.layout_direction and workspace.layout_direction() or nil
  if layout == "columns" then return "right" end
  if layout == "rows" then return "down" end
  return nil
end

-- Zellij needs at least two minimum terminal cells on the split axis (10).
local MIN_SPLIT_SIZE = 10
local function local_split_direction(pane, preferred)
  preferred = preferred == "down" and "down" or "right"
  local size = pane and (preferred == "down" and pane.pane_rows or pane.pane_columns)
  if type(size) == "number" and size < MIN_SPLIT_SIZE then
    return preferred == "down" and "right" or "down"
  end
  return preferred
end

local function close_pane_now(current)
  if current.closed then return end
  -- Closure owns the instance now: pending replies and the viewer's socket
  -- teardown must not be reported as synchronization failures.
  current.close_requested = true
  current.starting = false
  sync.stop(current)
  if not current.pane then
    dispose(current)
    return
  end
  current.close_attempts = (current.close_attempts or 0) + 1
  workspace.close_pane_async(current.pane)
  if ensure_sweep then ensure_sweep() end
end

local function clear_predecessor(current)
  local old = current.predecessor
  current.predecessor = nil
  if old and not old.closed then old.superseded = nil end
  return old
end

-- Cancelling an unfinished replacement closes only the candidate pane. The
-- committed predecessor stays visible and usable.
local function cancel_pending(current)
  if current.closed then return end
  clear_predecessor(current)
  close_pane_now(current)
end

-- An explicit close of an unfinished replacement closes the whole temporary
-- preview slot, including its predecessor, matching the established action.
local function close_slot(current)
  if current.closed then return end
  local old = clear_predecessor(current)
  close_pane_now(current)
  if old and not old.closed and not old.pinned then close_pane_now(old) end
end

local function fail_started(current, reason)
  if current.closed then return end
  clear_predecessor(current)
  close_pane_now(current)
  if reason then notify("Preview unavailable for " .. vim.fn.fnamemodify(current.path, ":t")
    .. ": " .. reason, vim.log.levels.WARN) end
end

local function finish_started(current)
  if current.closed or current.started then return end
  local old = current.predecessor
  if old and not old.closed and not old.pinned and current.pane then
    local moved = workspace.move_pane(current.pane,
      current.direction == "down" and "up" or "left")
    if not moved or moved.code ~= 0 then
      fail_started(current, "the preview could not be placed")
      return
    end
  end
  current.started = true
  current.starting = false
  current.predecessor = nil
  if old and not old.closed then
    old.superseded = nil
    if not old.pinned then close_pane_now(old) end
  end
  if not current.restored then
    require("renorm.file_tabs").promote_path(current.path)
  end
  request_save()
  maybe_release_preview_service()
end

local observer = { timer = nil, generation = 0, pending = nil, job = nil }

local function visibility(entry)
  if not entry then return end
  return { is_suppressed = entry.is_suppressed == true,
    is_floating = entry.is_floating == true,
    is_fullscreen = entry.is_fullscreen == true }
end

local function apply_observation(batch, list)
  local found = {}
  for _, entry in ipairs(list) do
    if not entry.is_plugin then
      found[entry.pane_id or ("terminal_" .. tostring(entry.id))] = entry
    end
  end
  local states = {}
  local editor = "terminal_" .. (vim.env.ZELLIJ_PANE_ID or "")
  states[editor] = visibility(found[editor])
  for _, item in ipairs(batch) do
    local current, pane = item.current, item.pane
    if not current.closed and instances[current.key] == current and current.pane == pane then
      local present = found[pane]
      local live = present and not present.exited
      states[pane] = visibility(present)
      if current.close_requested then
        if not present then
          dispose(current)
        elseif (current.close_attempts or 0) < 3 then
          -- A delayed close is retried here; ownership remains until Zellij
          -- confirms the pane is gone.
          current.close_attempts = (current.close_attempts or 0) + 1
          workspace.close_pane_async(pane)
        end
      elseif not current.started then
        if item.ready and live then
          finish_started(current)
        elseif not present then
          -- The viewer exited before it was committed. Preserve the old
          -- preview and release this candidate once its pane is confirmed gone.
          clear_predecessor(current)
          dispose(current)
        elseif present.exited then
          fail_started(current)
        elseif vim.uv.now() >= (current.verify_deadline or 0) then
          fail_started(current, "the viewer startup could not be verified")
        end
      elseif not present then
        -- Confirmed external closure releases ownership and persists the
        -- remaining previews through the existing disposal path.
        dispose(current)
      elseif present.exited then
        -- A natural viewer exit can leave an exited ordinary pane behind.
        -- Request its ordinary close and keep ownership until it is absent.
        close_pane_now(current)
      end
      -- A socket loss is only a synchronization failure while its viewer is
      -- still displayed. A pane that went away is an intentional closure or a
      -- viewer exit, which disposal already handles without a warning.
      if live and not current.closed and not current.close_requested
        and instances[current.key] == current and sync.disconnected then
        sync.disconnected(current)
      end
    end
  end
  pane_states = states
end

local sweep_tick

-- A failed observation cannot verify a candidate, but the bounded startup
-- deadline still ends in failure handling; release itself still requires
-- confirmed pane closure before deleting the viewer's files.
local function expire_unverified(batch)
  local now = vim.uv.now()
  for _, item in ipairs(batch) do
    local current = item.current
    if not current.closed and instances[current.key] == current and current.pane == item.pane
      and not current.started and not current.close_requested
      and now >= (current.verify_deadline or 0) then
      fail_started(current, "the viewer startup could not be verified")
    end
  end
end

local function arm_sweep()
  if observer.timer then observer.timer:start(750, 0, vim.schedule_wrap(sweep_tick)) end
end

sweep_tick = function()
  if not observer.timer then return end
  if observer.pending then arm_sweep(); return end
  local batch = {}
  for _, current in pairs(instances) do
    if not current.closed and current.pane then
      batch[#batch + 1] = {
        current = current,
        pane = current.pane,
        ready = vim.fn.filereadable(current.dir .. "/ready") == 1,
      }
    end
  end
  if #batch == 0 then stop_sweep(); return end
  local generation = observer.generation
  observer.pending = generation
  local job
  job = workspace.panes_async(function(list)
    -- Only this observation may release its own in-flight markers.
    if observer.pending == generation then observer.pending = nil end
    if observer.job == job then observer.job = nil end
    -- A stopped or replaced sweep must not apply an older reply.
    if generation ~= observer.generation or not observer.timer then return end
    if list then apply_observation(batch, list) else expire_unverified(batch) end
    if observer.timer then arm_sweep() end
  end, 1200)
  observer.job = job
end

stop_sweep = function()
  observer.generation = observer.generation + 1
  -- Terminate an in-flight query normally; its completion callback reaps it and
  -- only clears markers that still belong to that observation.
  if observer.job then
    pcall(function() observer.job:kill(15) end)
  end
  if observer.timer then
    observer.timer:stop()
    observer.timer:close()
    observer.timer = nil
  end
end

ensure_sweep = function()
  if not observer.timer then observer.timer = vim.uv.new_timer() end
  -- A new owner is sampled promptly; later samples keep the 750 ms cadence.
  if observer.pending then arm_sweep()
  else observer.timer:start(0, 0, vim.schedule_wrap(sweep_tick)) end
end


function M.sync_visible(current)
  local editor = pane_states["terminal_" .. (vim.env.ZELLIJ_PANE_ID or "")]
  local preview = current and current.pane and pane_states[current.pane]
  if editor and (editor.is_suppressed or editor.is_floating) then return false end
  if preview and preview.is_fullscreen then return false end
  return true
end

local function acquire_preview_client(current)
  if features.language("typst", "lsp") then return true end
  if vim.lsp.get_clients({ bufnr = current.source, name = "tinymist" })[1] then return true end
  local config = vim.lsp.config["tinymist"]
  if not config then return nil, "Tinymist is not configured." end
  local existing = {}
  for _, client in ipairs(vim.lsp.get_clients({ name = "tinymist" })) do existing[client.id] = true end
  local resolved = vim.deepcopy(config)
  resolved.root_dir = current.root
  local ok, id = pcall(vim.lsp.start, resolved, { bufnr = current.source })
  if not ok then return nil, tostring(id) end
  if not id then return nil, "Tinymist did not start." end
  if not existing[id] then owned_clients[id] = true end
  return true
end

-- Ordinary saves serialize lifecycle records without querying Zellij. A fresh
-- checkpoint observation may be supplied for the final save; unknown liveness
-- keeps the record.
function M.snapshot(observed)
  if finalized then return finalized end
  local result, ordered = {}, {}
  for _, current in pairs(instances) do
    -- Verified previews persist. A committed predecessor stays recoverable
    -- while an unfinished replacement is pending, but the pending request
    -- itself is not a successfully opened preview. Restored records were
    -- already committed by an earlier session.
    local persistable = not current.closed and not current.starting and not current.close_requested
      and (current.started or current.restored)
    if persistable and (not observed or not current.pane or observed[current.pane]) then
      ordered[#ordered + 1] = current
    end
  end
  table.sort(ordered, function(a, b) return a.order < b.order end)
  for _, current in ipairs(ordered) do
    result[#result + 1] = { path = current.path, kind = current.backend, direction = current.direction,
      pinned = current.pinned == true,
      state = read_state(current.dir .. "/state.json") or current.state }
  end
  vim.list_extend(result, queued)
  return result
end

-- One observation for the finalization that requested it. An abandoned quit
-- attempt must not leave evidence for a later one.
function M.checkpoint()
  local live = next(instances) and live_panes()
  if not live then return nil end
  local bookmarks = {}
  for _, current in pairs(instances) do
    if current.started and not current.starting and current.pane
      and live[current.pane] and (current.backend == "pdf" or current.backend == "watch") then
      local reader = current.dir .. "/reader"
      if vim.uv.os_uname().sysname == "Darwin" then reader = reader .. "/Library/Application Support" end
      local path = reader .. "/termpdf/marks.json"
      local old = vim.uv.fs_stat(path)
      local before = read_state(path)
      workspace.action({ "write", "--pane-id", current.pane, "27" })
      local rc = pdf_command(current.pane, ":mark " .. mark_command)
      if rc and rc.code == 0 then bookmarks[#bookmarks + 1] = { current, path, old, before } end
    end
  end
  if #bookmarks > 0 then
    vim.wait(450, function()
      return vim.iter(bookmarks):all(function(item)
        local stat = vim.uv.fs_stat(item[2])
        return stat and (not item[3] or not vim.deep_equal(stat.mtime, item[3].mtime))
      end)
    end, 30)
    for _, item in ipairs(bookmarks) do
      local current, path = item[1], item[2]
      local data = read_state(path)
      local mark
      local previous = item[4] and item[4].documents or {}
      for key, doc in pairs(data and data.documents or {}) do
        local value = doc.marks and doc.marks[mark_command]
        if value and not vim.deep_equal(doc, previous[key]) then
          mark = value
          break
        end
      end
      if mark then
        current.state = { mark = mark }
        vim.fn.writefile({ vim.json.encode(current.state) }, current.dir .. "/state.json")
      end
    end
  end
  return live
end

-- Final persistence uses one fresh observation shared with the layout save.
function M.finalize()
  if finalized then return finalized end
  finalized = M.snapshot(M.checkpoint())
  return finalized
end

vim.api.nvim_create_autocmd("VimLeavePre", { group = lifecycle, callback = function()
  M.finalize()
  stop_sweep()
  for _, current in pairs(instances) do
    if current.pane then workspace.action({ "close-pane", "--pane-id", current.pane }) end
    dispose(current)
  end
  vim.fn.delete(preview_dir(), "rf")
end })

local function display(current, path)
  if current.closed or current.pane then return end
  local title = preview_title(current)
  local old = not current.restored and committed_unpinned(current) or nil
  local observed = workspace.panes()
  if not observed then
    dispose(current)
    notify("Could not list workspace panes", vim.log.levels.WARN)
    return
  end
  if old and not observed_pane(observed, old.pane) then
    dispose(old)
    old = nil
  end
  local editor_id = vim.env.ZELLIJ_PANE_ID and ("terminal_" .. vim.env.ZELLIJ_PANE_ID) or nil
  local editor = editor_id and observed_pane(observed, editor_id) or nil
  local native = native_split_direction(observed, editor)
  local direction, near
  if old then
    local old_pane = observed_pane(observed, old.pane)
    direction = local_split_direction(old_pane, native or adaptive_split_direction(old_pane))
    near = old.pane
  else
    local target = pinned_target(observed)
    local target_pane = target and observed_pane(observed, target.pane) or editor
    near = target and target.pane or editor_id
    direction = native or adaptive_split_direction(target_pane)
  end
  local pane, err, placed = workspace.open(
    title, { "_view", current.backend, path, current.dir }, {
      cwd = current.root, direction = direction, background = current.restored,
      near = near, panes = observed,
    })
  if not pane then
    dispose(current)
    notify(err, vim.log.levels.WARN)
    return
  end
  current.pane, current.direction = pane, placed or direction
  if old and old.pane ~= pane then
    old.superseded = true
    current.predecessor = old
  end
  if current.control_socket then sync.viewer_ready(current) end
  request_save()
  if current.restored then
    if current.state and current.state.mark then
      vim.defer_fn(function() resume_pdf(current, 30) end, 150)
    end
  else
    local _, focus_error = workspace.focus(pane)
    if focus_error then notify(focus_error, vim.log.levels.WARN) end
  end
  -- Restoration also has to prove the viewer is alive; a pane allocation alone
  -- is not a successful start. finish_started() skips tab promotion for it.
  current.verify_deadline = vim.uv.now() + 6000
  ensure_sweep()
end

local function executable(name)
  return features.executable(name)
end

local function canonical(path)
  return vim.uv.fs_realpath(path) or path
end

local function attach_import(current, buffer)
  if not buffer or not vim.api.nvim_buf_is_valid(buffer) or not vim.api.nvim_buf_is_loaded(buffer) then
    return
  end
  if buffer == current.source or vim.bo[buffer].buftype ~= "" then return end
  local name = vim.api.nvim_buf_get_name(buffer)
  if name:sub(-4) ~= ".typ" or not vim.fs.relpath(current.realroot, canonical(name)) then return end
  local client = vim.lsp.get_clients({ bufnr = current.source, name = "tinymist" })[1]
  if client and not vim.lsp.buf_is_attached(buffer, client.id) then
    pcall(vim.lsp.buf_attach_client, buffer, client.id)
  end
end

local function attach_open_imports(current)
  for _, buffer in ipairs(vim.api.nvim_list_bufs()) do attach_import(current, buffer) end
end

local function live_failure(current, reason)
  if current.closed or current.live_failure then return end
  current.live_failure = true
  local name = vim.fn.fnamemodify(current.path, ":t")
  dispose(current)
  vim.schedule(function()
    notify("Live preview is unavailable for " .. name .. ": " .. reason, vim.log.levels.WARN)
  end)
end

local function retry_live_start(current)
  if current.closed or current.pane then return end
  current.startup:start(live_start_timeout, 0, vim.schedule_wrap(function()
    if current.closed or current.pane or current.compile_failed then return end
    live_failure(current, "Tinymist did not produce a preview.")
  end))
end

local function conversion_message(result)
  local text = result and ((result.stderr or ""):gsub("%s+$", "")) or ""
  if text == "" then text = result and ((result.stdout or ""):gsub("%s+$", "")) or "" end
  return text:match("[^\n]+") or ("exit code " .. tostring(result and result.code or "unknown"))
end

local function clip_display(text, width)
  if vim.fn.strdisplaywidth(text) <= width then return text end
  local limit, clipped = math.max(0, width - 3), ""
  for index = 0, vim.fn.strchars(text) - 1 do
    local character = vim.fn.strcharpart(text, index, 1)
    if vim.fn.strdisplaywidth(clipped .. character) > limit then break end
    clipped = clipped .. character
  end
  return clipped .. "..."
end

-- Language-server errors contain newlines and can exceed the window width;
-- either would turn the warning into a blocking hit-enter prompt.
local function warn_line(message)
  local width = math.max(20, (vim.o.columns or 80) - 12)
  notify(clip_display(message:gsub("%s+", " "), width), vim.log.levels.WARN)
end

local function stage_dir(current)
  current.attempt = (current.attempt or 0) + 1
  local stage = current.dir .. "/stage-" .. current.attempt
  vim.fn.mkdir(stage, "p", 448)
  current.stage = stage
  return stage
end

local function discard_stage(current)
  if current.stage then vim.fn.delete(current.stage, "rf"); current.stage = nil end
end

local function replace_directory(source, destination)
  local backup = destination .. ".previous"
  vim.fn.delete(backup, "rf")
  if vim.fn.isdirectory(destination) == 1 and not vim.uv.fs_rename(destination, backup) then
    return false
  end
  if not vim.uv.fs_rename(source, destination) then
    if vim.fn.isdirectory(backup) == 1 then vim.uv.fs_rename(backup, destination) end
    return false
  end
  vim.fn.delete(backup, "rf")
  return true
end

local function publish(current, names)
  local stage = current.stage
  local required = {}
  for _, name in ipairs(names) do required[name] = true end
  -- Pandoc can emit images beside the converted document instead of under
  -- media/. Move every auxiliary artifact before the document that references
  -- it, then replace the required artifacts.
  for _, name in ipairs(vim.fn.readdir(stage) or {}) do
    if not required[name] and name ~= "pandoc.pid" then
      local source = stage .. "/" .. name
      local destination = current.dir .. "/" .. name
      if vim.fn.isdirectory(source) == 1 then
        if not replace_directory(source, destination) then
          return nil, "could not replace " .. name
        end
      elseif vim.fn.filereadable(source) == 1 and not vim.uv.fs_rename(source, destination) then
        return nil, "could not replace " .. name
      end
    end
  end
  for _, name in ipairs(names) do
    local source = stage .. "/" .. name
    local destination = current.dir .. "/" .. name
    if name == "media" then
      if vim.fn.isdirectory(source) == 1 and not replace_directory(source, destination) then
        return nil, "could not replace extracted media"
      end
    elseif vim.fn.filereadable(source) ~= 1 then
      return nil, "the converter produced no " .. name
    elseif not vim.uv.fs_rename(source, destination) then
      return nil, "could not replace " .. name
    end
  end
  return true
end

local function conversion_failed(current, result)
  if current.closed then return end
  current.job = nil
  discard_stage(current)
  local detail = conversion_message(result)
  local name = vim.fn.fnamemodify(current.path, ":t")
  local message = "Preview conversion failed for " .. name .. ": " .. detail
  if current.pane then
    if current.refresh_failed then return end
    current.refresh_failed = true
    message = "Preview refresh failed for " .. name .. ": " .. detail .. " (keeping the previous preview)"
  else
    current.failed = true
    dispose(current)
  end
  -- Conversion errors can be longer than the command line. Keep the warning
  -- on one line, measured in screen cells so wide filenames and messages do
  -- not wrap into Neovim's blocking hit-enter prompt.
  local width = math.max(20, (vim.o.columns or 80) - 12)
  vim.schedule(function() notify(clip_display(message, width), vim.log.levels.WARN) end)
end

local conversion_done

local function conversion_remaining(current)
  return math.max(1, current.deadline - vim.uv.now())
end

local function conversion_run(current, args, callback, cwd)
  cwd = cwd or current.dir
  local ok, job = pcall(vim.system, args, {
    cwd = cwd, env = { TMPDIR = cwd }, text = true, timeout = conversion_remaining(current),
  }, function(result)
    vim.schedule(function()
      if current.closed then return end
      current.job = nil
      if result.code ~= 0 then
        conversion_failed(current, result)
        return conversion_done(current)
      end
      callback()
    end)
  end)
  if not ok then
    conversion_failed(current, { stderr = tostring(job) })
    return conversion_done(current)
  end
  current.job = job
end

local function conversion_ready(current)
  if vim.fn.filereadable(current.output) ~= 1 then
    return conversion_failed(current, { stderr = "the converter produced no output" })
  end
  current.failed = false
  current.refresh_failed = false
  if not current.pane then display(current, current.output) end
end

local refresh_conversion
local function schedule_conversion(current, delay)
  if current.closed then return end
  current.timer:start(delay or 300, 0, vim.schedule_wrap(function() refresh_conversion(current) end))
end

conversion_done = function(current)
  if current.closed then return end
  if current.pending then
    current.pending = false
    schedule_conversion(current, 0)
  end
end

local function start_conversion(current)
  local format = filetype.pandoc_format(current.path)
  local pandoc = executable("pandoc")
  local typst = current.backend == "pdf" and executable("typst") or nil
  if not format or not pandoc or (current.backend == "pdf" and not typst) then
    return conversion_failed(current, { stderr = "the converter is unavailable" })
  end
  if format == "typst" and not filetype.pandoc_typst() then
    return conversion_failed(current, { stderr = "the installed Pandoc does not support Typst input" })
  end
  current.deadline = vim.uv.now() + conversion_timeout
  local stage = stage_dir(current)
  local args = { pandoc, "--from", format, "--resource-path", vim.fs.dirname(current.path) }
  if current.backend == "markdown" then
    vim.list_extend(args, { "--to", "gfm-raw_html", "--wrap=none", "--extract-media=.",
      "--output", "converted.md" })
    current.output = current.dir .. "/converted.md"
    args[#args + 1] = current.path
    return conversion_run(current, args, function()
      local ok, err = publish(current, { "media", "converted.md" })
      if not ok then return conversion_failed(current, { stderr = err }) end
      discard_stage(current)
      conversion_ready(current)
      conversion_done(current)
    end, stage)
  end
  vim.list_extend(args, { "--to", "typst", "--standalone", "--extract-media=.",
    "--output", "converted.typ" })
  args[#args + 1] = current.path
  current.output = current.dir .. "/preview.pdf"
  conversion_run(current, args, function()
    if vim.fn.filereadable(stage .. "/converted.typ") ~= 1 then
      return conversion_failed(current, { stderr = "Pandoc produced no Typst source" })
    end
    conversion_run(current, { typst, "compile", "--root", stage, "converted.typ", "preview.pdf" },
      function()
        local ok, err = publish(current, { "media", "converted.typ", "preview.pdf" })
        if not ok then return conversion_failed(current, { stderr = err }) end
        discard_stage(current)
        conversion_ready(current)
        conversion_done(current)
      end, stage)
  end, stage)
end

local function start_typst_static(current)
  local typst = executable("typst")
  if not typst then
    return conversion_failed(current, { stderr = "the Typst compiler is unavailable" })
  end
  current.deadline = vim.uv.now() + conversion_timeout
  local stage = stage_dir(current)
  current.output = current.dir .. "/preview.pdf"
  conversion_run(current,
    { typst, "compile", "--root", current.root, current.path, "preview.pdf" },
    function()
      local built = stage .. "/preview.pdf"
      if vim.fn.filereadable(built) ~= 1 then
        return conversion_failed(current, { stderr = "the Typst compiler produced no output" })
      end
      if not vim.uv.fs_rename(built, current.output) then
        return conversion_failed(current, { stderr = "could not replace preview.pdf" })
      end
      discard_stage(current)
      conversion_ready(current)
      conversion_done(current)
    end, stage)
end

refresh_conversion = function(current)
  if current.closed then return end
  if current.job then current.pending = true; return end
  current.pending = false
  if current.typst_static then
    start_typst_static(current)
  elseif current.convert then
    start_conversion(current)
  end
end

local refresh
local function schedule(current, delay)
  if current.closed then return end
  current.timer:start(delay or 300, 0, vim.schedule_wrap(function() refresh(current) end))
end

refresh = function(current)
  if current.closed or current.close_requested then return end
  if current.compile_failed and current.failed_revision == current.revision then return end
  local source = current.source
  local client = vim.lsp.get_clients({ bufnr = source, name = "tinymist" })[1]
  if not client then
    if not executable("tinymist") then
      live_failure(current, "Tinymist is not installed.")
    end
    return
  end
  local output, client_id, conflict = select_live_output(current, client)
  if conflict then
    local message = "shares a PDF export path with "
      .. vim.fn.fnamemodify(conflict.path, ":t") .. "."
    if current.pane then
      warn_line("Live preview refresh failed for "
        .. vim.fn.fnamemodify(current.path, ":t") .. ": " .. message)
    else
      notify("Live preview unavailable: "
        .. vim.fn.fnamemodify(current.path, ":t") .. " " .. message,
        vim.log.levels.WARN)
      dispose(current)
    end
    return
  end
  current.live_attached = true
  attach_open_imports(current)
  sync.start(current, client)
  if exports[output] then
    current.pending = true
    return
  end
  local claim = { current = current, output = output, client_id = client_id }
  exports[output] = claim
  current.pending = false
  local exported_revision = current.revision or 0
  vim.fn.delete(output)
  local finished, export_timer
  local function finish(error_message)
    if finished then return end
    finished = true
    if export_timer then export_timer:stop(); export_timer:close(); export_timer = nil end
    if exports[output] == claim then exports[output] = nil end
    local reason
    if type(error_message) == "string" then reason = error_message
    elseif type(error_message) == "table" then reason = error_message.message or vim.inspect(error_message) end
    if reason == "" then reason = nil end
    local active = not current.closed and not current.close_requested
      and current.output == output and current.live_client_id == client_id
    if active then
      if not error_message and vim.fn.filereadable(output) == 1 and vim.uv.fs_rename(output, current.pdf) then
        current.failed = false
        current.refresh_failed = false
        current.compile_failed = false
        current.failed_revision = nil
        if current.revision == exported_revision then
          current.exported_revision = exported_revision
          current.pdf_digest = file_sha256(current.pdf)
        end
        if not current.pane then display(current, current.pdf) end
        sync.exported(current)
      else
        current.compile_failed = true
        current.failed_revision = exported_revision
        sync.export_failed(current, reason)
        if not current.pane and not current.failed then
          current.failed = true
          if reason then
            warn_line("Live preview failed for " .. vim.fn.fnamemodify(current.path, ":t")
              .. ": " .. reason)
          else
            notify("Live preview is waiting for a valid document.", vim.log.levels.INFO)
          end
        elseif current.pane and reason then
          current.failed = true
          if not current.refresh_failed then
            current.refresh_failed = true
            warn_line("Live preview refresh failed for " .. vim.fn.fnamemodify(current.path, ":t")
              .. ": " .. reason)
          end
        end
      end
    end
    vim.fn.delete(output)
    if current.closed and not exporting(current) then cleanup_source(current) end
    for _, instance in pairs(instances) do
      if instance.output == output and instance.pending then schedule(instance, 0) end
    end
    if active and not current.closed and not current.pane then retry_live_start(current) end
    maybe_release_preview_service()
  end
  export_timer = vim.uv.new_timer()
  export_timer:start(live_export_timeout, 0, vim.schedule_wrap(function()
    finish("Tinymist export timed out.")
  end))
  -- Keep the shared output locked until Tinymist replies, even if its pane closes.
  -- A PDF can include unsaved imports. Omit bufnr so Neovim flushes pending
  -- changes for all attached buffers before requesting the export.
  local ok, requested = pcall(function()
    return client:request("workspace/executeCommand", {
      command = "tinymist.exportPdf", arguments = { current.path },
    }, finish)
  end)
  if not ok then return finish(tostring(requested)) end
  if not requested then finish(true) end
end

local function route(path, mode)
  local backend, message, kind = filetype.preview(path, mode or "auto")
  local typst_static = backend == "pdf" and kind == "watch"
  local convert = (backend == "markdown" and kind ~= "markdown")
    or (backend == "pdf" and kind ~= "pdf" and kind ~= "watch")
  return backend, message, kind, typst_static, convert
end

function M.allowed(path, mode)
  local backend, _, _, typst_static, convert = route(path, mode)
  if not backend then return true end
  local feature
  if backend == "image" then
    feature = "image_preview"
  elseif typst_static then
    feature = "typst_static_preview"
  elseif convert then
    feature = "document_preview"
  elseif backend == "pdf" then
    feature = "pdf_preview"
  elseif backend == "watch" then
    feature = "typst_preview"
  end
  return feature == nil or features.enabled(feature), feature
end

function M.open(path, mode, record)
  if finalized then return end
  if not path or path == "" or vim.fn.filereadable(path) ~= 1 then
    if record then return end
    return notify("Select a saved file to preview", vim.log.levels.WARN)
  end
  path = vim.fn.fnamemodify(path, ":p")
  local backend, message, kind, typst_static, convert = route(path, mode)
  if record and backend ~= record.kind then return end
  if not backend then
    return notify(message or "Preview unavailable for this file type.", vim.log.levels.INFO)
  end
  local allowed, feature = M.allowed(path, mode)
  if not allowed then
    return features.notify(feature)
  end
  if vim.env.RENORM_BROWSE_RESULT or not workspace.available() then
    return notify("Preview requires the RenormTerm workspace.", vim.log.levels.INFO)
  end
  if typst_static and not executable("typst") then
    return notify("Preview unavailable: Typst is not installed.", vim.log.levels.WARN)
  end
  if backend == "watch" and not executable("tinymist") then
    return notify("Live preview unavailable: Tinymist is not installed.", vim.log.levels.WARN)
  end
  if backend == "markdown" then
    if vim.fn.isdirectory(vim.env.RENORM_DATA .. "/lazy/render-markdown.nvim") == 0 then
      return notify("Preview unavailable: Markdown renderer is missing.", vim.log.levels.WARN)
    end
    for _, lang in ipairs({ "markdown", "markdown_inline" }) do
      local ok, loaded = pcall(vim.treesitter.language.add, lang)
      if not ok or not loaded then
        return notify("Preview unavailable: Markdown parser is missing.", vim.log.levels.WARN)
      end
    end
  end
  local key = backend .. "\0" .. (vim.uv.fs_realpath(path) or path)
  local current = instances[key]
  if current then
    if record or not current.pane then return end
    if current.close_requested then
      -- Keep the closing pane owned until absence, but release the path slot
      -- so explicit close followed by reopen can start a fresh preview.
      local closing_key = key .. "\0closing\0" .. tostring(current.order)
      if instances[key] == current then instances[key] = nil end
      current.key = closing_key
      instances[closing_key] = current
      current = nil
    end
  end
  if current then
    local focused, err = workspace.focus(current.pane)
    if focused == true then
      if current.started then require("renorm.file_tabs").promote_path(current.path) end
      return
    elseif focused == nil then
      if err then notify(err, vim.log.levels.WARN) end
      return
    end
    if current.predecessor or current.starting then cancel_pending(current) else dispose(current) end
  end
  if not record then
    local stale = {}
    for other_key, other in pairs(instances) do
      if other_key ~= key and other.starting and not other.pinned and not other.closed then
        stale[#stale + 1] = other
      end
    end
    for _, other in ipairs(stale) do cancel_pending(other) end
    if pin_restored_unpinned() then request_save() end
  end
  if convert then
    if not executable("pandoc") then
      return notify("Preview unavailable: Pandoc is not installed.", vim.log.levels.WARN)
    end
    if backend == "pdf" and not executable("typst") then
      return notify("Preview unavailable: Typst is not installed.", vim.log.levels.WARN)
    end
    if not filetype.pandoc_format(path) then
      return notify("Preview unavailable for this file type.", vim.log.levels.INFO)
    end
  end

  local project = require("renorm.project")
  -- Tinymist expands $dir relative to the client's root_dir, which is the
  -- workspace root configured above. Keep the same root here so both sides
  -- derive one export path for root-level and nested documents.
  local root = project.contains(path) and project.root() or vim.fs.dirname(path)
  sequence = sequence + 1
  current = { key = key, path = path, backend = backend, dir = preview_dir() .. "/" .. sequence,
    root = root, order = sequence,
    converted = convert or typst_static, typst_static = typst_static, convert = convert,
    restored = record ~= nil, direction = record and record.direction, state = record and record.state,
    pinned = record and record.pinned == true or false,
    starting = record == nil, started = false, close_requested = false }
  current.realpath = canonical(current.path)
  current.realroot = canonical(current.root)
  instances[key] = current
  vim.fn.mkdir(current.dir, "p", 448)
  if current.state then
    vim.fn.writefile({ vim.json.encode(current.state) }, current.dir .. "/state.json")
  end
  if typst_static or convert then
    current.timer = vim.uv.new_timer()
    current.group = vim.api.nvim_create_augroup("RenormPreview" .. sequence, { clear = true })
    local typst_scope = typst_static or filetype.pandoc_format(path) == "typst"
    vim.api.nvim_create_autocmd("BufWritePost", {
      group = current.group, pattern = typst_scope and "*.typ" or "*",
      callback = function(event)
        local name = vim.api.nvim_buf_get_name(event.buf)
        if name == "" then return end
        name = canonical(name)
        if name == current.realpath or (typst_scope and vim.fs.relpath(current.realroot, name)) then
          schedule_conversion(current)
        end
      end,
    })
    if typst_static then
      start_typst_static(current)
    else
      start_conversion(current)
    end
    return current
  end
  if backend ~= "watch" then
    display(current, path)
    return current
  end

  current.pdf = current.dir .. "/preview.pdf"
  current.revision = 0
  current.exported_revision = nil
  current.compile_failed = false
  current.failed_revision = nil
  sync.prepare(current)
  if current.control_socket then
    vim.fn.writefile({ current.control_socket }, current.dir .. "/control-socket")
  end
  current.timer = vim.uv.new_timer()
  current.startup = vim.uv.new_timer()
  current.startup:start(live_start_timeout, 0, vim.schedule_wrap(function()
    if current.closed or current.pane or current.live_attached then return end
    live_failure(current, "Tinymist did not start.")
  end))
  current.group = vim.api.nvim_create_augroup("RenormPreview" .. sequence, { clear = true })
  local existing_buffer = vim.fn.bufnr(path)
  current.source = vim.fn.bufadd(path)
  current.source_owned = existing_buffer == -1
  vim.api.nvim_create_autocmd("LspAttach", { group = current.group, buffer = current.source,
    callback = function() schedule(current) end })
  vim.fn.bufload(current.source)
  local acquired, acquire_error = acquire_preview_client(current)
  if not acquired then
    live_failure(current, acquire_error or "Tinymist did not start.")
    return current
  end
  local attached = vim.lsp.get_clients({ bufnr = current.source, name = "tinymist" })[1]
  if attached then
    local _, _, conflict = select_live_output(current, attached)
    if conflict then
      notify("Live preview unavailable: " .. vim.fn.fnamemodify(path, ":t")
        .. " shares a PDF export path with " .. vim.fn.fnamemodify(conflict.path, ":t") .. ".",
        vim.log.levels.WARN)
      dispose(current)
      return nil
    end
  end
  local events = { "BufReadPost", "BufWritePost" }
  if not preferences.typst_save_only() then vim.list_extend(events, { "TextChanged", "TextChangedI" }) end
  vim.api.nvim_create_autocmd(events, { group = current.group, pattern = "*.typ",
    callback = function(event)
      -- Tinymist resolves imports, but it only exports when asked. Refresh for
      -- this source or any Typst file below the same project root so imported
      -- chapters rebuild their document. The conservative root check may
      -- rebuild unrelated previews, but each instance keeps its own PDF path
      -- and export lock, so their rendered content cannot bleed together.
      local name = canonical(vim.api.nvim_buf_get_name(event.buf))
      if event.buf == current.source or vim.fs.relpath(current.realroot, name) then
        attach_import(current, event.buf)
        current.revision = (current.revision or 0) + 1
        if current.failed_revision and current.revision > current.failed_revision then
          current.compile_failed = false
          current.failed_revision = nil
        end
        schedule(current)
      end
    end })
  schedule(current)
  return current
end

function M.focused_path()
  local files = package.loaded["renorm.files"]
  if files and files.focused and files.focused() then
    return files.selected_path and files.selected_path()
  end
  local buf = vim.api.nvim_get_current_buf()
  if vim.bo[buf].buftype ~= "" then return end
  local name = vim.api.nvim_buf_get_name(buf)
  if name ~= "" then return name end
end

local function preview_for_pane(pane)
  for _, current in pairs(instances) do
    if not current.closed and not current.close_requested and current.pane == pane then return current end
  end
end

local function preview_targets()
  local list = {}
  for _, current in pairs(instances) do
    if not current.closed and current.started and not current.starting
      and not current.close_requested and current.pane and not current.superseded then
      list[#list + 1] = current
    end
  end
  table.sort(list, function(a, b) return a.order < b.order end)
  return list
end

function M.pin(pane)
  local current = preview_for_pane(pane)
  if not current then return false end
  if not current.started or current.starting or current.superseded then
    notify("Preview is still starting; pin it after it opens.", vim.log.levels.INFO)
    return false
  end
  if current.pinned then
    if restoring() or replacement_pending() then
      notify("Wait for preview restoration or replacement to finish before unpinning.", vim.log.levels.INFO)
      return false
    end
    local other
    for _, candidate in pairs(instances) do
      if candidate ~= current and not candidate.closed and not candidate.pinned
        and candidate.started and not candidate.starting and not candidate.superseded
        and candidate.pane then
        other = candidate
        break
      end
    end
    if other then other.pinned = true; assign_pin_order(other); rename_preview(other) end
    current.pinned = false
  else
    current.pinned = true
    assign_pin_order(current)
  end
  rename_preview(current)
  request_save()
  return true
end

function M.pin_command(argument)
  local current
  argument = vim.trim(argument or "")
  if argument ~= "" then
    if argument:match("^terminal_%d+$") then
      current = preview_for_pane(argument)
    else
      local name = canonical(argument)
      for _, candidate in pairs(instances) do
        if not candidate.closed and candidate.pane and canonical(candidate.path) == name then
          current = candidate
          break
        end
      end
    end
    if not current then return notify("Preview is not open.", vim.log.levels.INFO) end
    return M.pin(current.pane)
  end

  local source = M.focused_path()
  local name = source and source ~= "" and canonical(source) or nil
  local matches = {}
  if name then
    for _, target in ipairs(preview_targets()) do
      if canonical(target.path) == name then matches[#matches + 1] = target end
    end
  end
  if #matches == 0 then
    return notify("Open a preview for the current file first.", vim.log.levels.INFO)
  end
  if #matches == 1 then return M.pin(matches[1].pane) end
  Snacks.picker.select(matches, {
    prompt = "Pin Preview",
    format_item = function(target)
      return preview_title(target) .. (target.pinned and " (pinned)" or "")
    end,
  }, function(target)
    if target then M.pin(target.pane) end
  end)
end

function M.source_for_pane(pane)
  if not pane then return end
  for _, current in pairs(instances) do
    if not current.closed and current.pane == pane then return current.path end
  end
end

-- A temporary source buffer may be replaced before its asynchronous preview
-- has started. Cancel only that unverified preview; a started preview has
-- already promoted its source tab.
function M.cancel_pending_for_path(path)
  if not path or path == "" then return end
  local name = canonical(path)
  for _, current in pairs(instances) do
    if current.starting and not current.started and not current.closed
      and canonical(current.path) == name then
      cancel_pending(current)
    end
  end
end

function M.mark_close_request(pane)
  for _, current in pairs(instances) do
    if current.pane == pane and not current.closed then
      current.close_requested = true
      -- Closure begins before the viewer exits; stop pending synchronization
      -- instead of letting its socket teardown look like a failure.
      sync.stop(current)
      if current.starting and not current.started then
        vim.schedule(function()
          if not current.closed and current.starting and not current.started then
            close_slot(current)
          end
        end)
      elseif ensure_sweep then
        ensure_sweep()
      end
      return true
    end
  end
  return false
end

function M.open_preferred(path)
  if not path or path == "" then path = M.focused_path() end
  if not path then return notify("Select a saved file to preview", vim.log.levels.WARN) end
  local value = settings.get(path)
  if value == "disabled" then
    return notify("Preview is disabled for ." .. vim.fn.fnamemodify(path, ":e"):lower() .. " files.",
      vim.log.levels.INFO)
  end
  local mode = "auto"
  if value == "pdf" or value == "live" or value == "markdown" then
    if filetype.preview(path, value) then mode = value end
  end
  return M.open(path, mode)
end

function M.restore(records)
  if not vim.islist(records) or not vim.env.ZELLIJ_PANE_ID then return end
  -- A user preview opened before restoration must keep the single unpinned
  -- slot; every saved preview then restores pinned.
  local unpinned = unpinned_instance()
  for _, record in ipairs(records) do
    if type(record) == "table" and type(record.path) == "string" and record.path:sub(1, 1) == "/"
      and type(record.kind) == "string" then
      local pinned = record.pinned == true
      -- Legacy records have no pin field. Keep every saved preview, but only
      -- the first of them remains unpinned.
      if not pinned and unpinned then pinned = true end
      if not pinned then unpinned = true end
      queued[#queued + 1] = {
        path = record.path, kind = record.kind, pinned = pinned,
        state = type(record.state) == "table" and record.state or nil,
        direction = (record.direction == "right" or record.direction == "down") and record.direction or nil,
      }
    end
  end
  local function next_preview()
    if finalized or #queued == 0 then
      maybe_release_preview_service()
      return
    end
    local record = table.remove(queued, 1)
    local ok, current = pcall(M.open, record.path, record.kind, record)
    if not ok or type(current) ~= "table" then current = nil end
    local started = vim.uv.now()
    local limit = current and current.converted and restore_conversion_wait or 2500
    local function advance()
      if not current or current.pane or current.closed or current.failed or vim.uv.now() - started >= limit then
        request_save()
        maybe_release_preview_service()
        vim.schedule(next_preview)
      else
        vim.defer_fn(advance, 100)
      end
    end
    advance()
  end
  vim.schedule(next_preview)
end

function M.command(path, mode)
  if path == nil or path == "" then path = M.focused_path() end
  if not path then return notify("Select a saved file to preview", vim.log.levels.WARN) end
  if mode == nil or mode == "auto" then return M.open_preferred(path) end
  M.open(path, mode)
end

function M.refresh_live(current)
  if current and not current.closed and current.backend == "watch" then refresh(current) end
end

return M
