-- Focused regression checks for preview startup verification, pending
-- concurrency, pinning and persistence. A stubbed workspace keeps every pane
-- state deterministic without a real Zellij session.
local api = vim.api

-- The settings-visible preview metadata is shared with the Python settings
-- store; keep the Lua view identical to the pre-extraction behavior.
local filetype = require("renorm.filetype")
local expected_formats = {
  csv = { "CSV table", "markdown", { "pdf", "markdown" } },
  docx = { "Word document", "pdf", { "pdf", "markdown" } },
  epub = { "EPUB book", "pdf", { "pdf", "markdown" } },
  htm = { "HTML document", "markdown", { "pdf", "markdown" } },
  html = { "HTML document", "markdown", { "pdf", "markdown" } },
  md = { "Markdown document", "markdown", { "pdf", "markdown" } },
  markdown = { "Markdown document", "markdown", { "pdf", "markdown" } },
  odt = { "OpenDocument text", "pdf", { "pdf", "markdown" } },
  org = { "Org document", "markdown", { "pdf", "markdown" } },
  pptx = { "PowerPoint presentation", "pdf", { "pdf", "markdown" } },
  rst = { "reStructuredText document", "markdown", { "pdf", "markdown" } },
  rtf = { "Rich Text document", "markdown", { "pdf", "markdown" } },
  tex = { "LaTeX document", "markdown", { "pdf", "markdown" } },
  typ = { "Typst document", "live", { "pdf", "live", "markdown" } },
  xlsx = { "Excel spreadsheet", "markdown", { "pdf", "markdown" } },
}
local formats = filetype.formats()
assert(#formats == 15, "preview format count")
for _, format in ipairs(formats) do
  local expected = assert(expected_formats[format.ext], format.ext)
  assert(format.name == expected[1] and format.default == expected[2], format.ext)
  assert(format.modes.disabled, format.ext)
  for _, mode in ipairs(expected[3]) do assert(format.modes[mode], format.ext .. " " .. mode) end
  for mode in pairs(format.modes) do
    if mode ~= "disabled" then
      assert(vim.tbl_contains(expected[3], mode), format.ext .. " " .. mode)
    end
  end
end

local cache = vim.fn.tempname()
vim.fn.mkdir(cache, "p")
vim.env.RENORM_CACHE = cache
vim.env.RENORM_WORKSPACE = "test"
vim.env.RENORM_ENTRY = "/bin/true"

local alive = {}
local exited_panes = {}
local next_pane = 0
local promoted = {}
local focus_result = true
local focus_calls = 0
local focus_panes = {}
local panes_async_fail = false
local close_requests = {}
local deferred_close = {}
local move_requests = {}
local move_result = true
local opened_opts = {}
local workspace = {}
local layout_direction
local pane_geometry = {}
local editor_pane_geometry
function workspace.available() return true end
function workspace.layout_direction() return layout_direction end
function workspace.action() return { code = 0, stdout = "", stderr = "" } end
function workspace.panes()
  local list = {}
  if editor_pane_geometry then
    list[#list + 1] = { pane_id = "terminal_0", id = 0,
      is_plugin = false, exited = false, is_suppressed = false,
      is_floating = false, tab_id = 0,
      pane_columns = editor_pane_geometry.columns, pane_rows = editor_pane_geometry.rows }
  end
  for id, value in pairs(alive) do
    if value then
      local geometry = pane_geometry[id] or {}
      list[#list + 1] = { pane_id = id, id = tonumber(id:match("%d+")),
        is_plugin = false, exited = exited_panes[id] == true,
        is_suppressed = false, is_floating = false, tab_id = 0,
        pane_columns = geometry.columns, pane_rows = geometry.rows }
    end
  end
  return list
end
function workspace.panes_async(callback)
  vim.schedule(function()
    if panes_async_fail then return callback(nil) end
    local list = {}
    for id, value in pairs(alive) do
      if value then
        list[#list + 1] = { pane_id = id, id = tonumber(id:match("%d+")), is_plugin = false,
          exited = exited_panes[id] == true, is_suppressed = false,
          is_floating = false, is_fullscreen = false }
      end
    end
    callback(list)
  end)
end
function workspace.pane(id)
  local value = alive[id]
  if value == false then return false end
  if value and not exited_panes[id] then return { pane_id = id } end
end
function workspace.open(_name, _args, opts)
  next_pane = next_pane + 1
  local id = "terminal_" .. next_pane
  alive[id] = true
  exited_panes[id] = false
  opened_opts[#opened_opts + 1] = opts
  local placed = opts.direction or "right"
  return id, nil, placed
end
function workspace.focus(pane)
  focus_calls = focus_calls + 1
  focus_panes[#focus_panes + 1] = pane
  return focus_result
end
function workspace.close_pane_async(id)
  close_requests[#close_requests + 1] = id
  if alive[id] and not deferred_close[id] then alive[id] = false end
end
function workspace.move_pane(id, direction)
  move_requests[#move_requests + 1] = { id = id, direction = direction }
  if move_result == false then return { code = 1, stdout = "", stderr = "move failed" } end
  return { code = 0, stdout = "", stderr = "" }
end

package.loaded["renorm.workspace"] = workspace
package.loaded["renorm.filetype"] = {
  preview = function(path)
    if path:match("%.png$") then return "image", nil, "image" end
  end,
}
package.loaded["renorm.features"] = {
  enabled = function() return true end,
  language = function() return true end,
  notify = function() end,
}
package.loaded["renorm.preview_settings"] = { get = function() return "auto" end }
local stopped = {}
local disconnected = {}
package.loaded["renorm.sync"] = {
  stop = function(current) stopped[#stopped + 1] = current end,
  disconnected = function(current) disconnected[#disconnected + 1] = current end,
  prepare = function() end, start = function() end,
  viewer_ready = function() end, exported = function() end, export_failed = function() end,
  shutting_down = function() return false end,
}
package.loaded["renorm.project"] = {
  contains = function() return false end,
  root = function() return vim.fn.getcwd() end,
}
package.loaded["renorm.file_tabs"] = {
  promote_path = function(path) promoted[#promoted + 1] = path; return true end,
}
package.loaded["renorm.tinymist"] = {
  cleanup = function() end,
  shutdown_client = function() end,
}

local preview = require("renorm.preview")

local function write(name)
  local path = cache .. "/" .. name
  vim.fn.writefile({ "fixture" }, path)
  return path
end

local function opened(path, record)
  local current = preview.open(path, nil, record)
  assert(type(current) == "table", "preview did not open: " .. path)
  return current
end

local function ready(current)
  vim.fn.writefile({}, current.dir .. "/ready")
end

local function wait(description, check, timeout)
  assert(vim.wait(timeout or 3000, check, 20), description)
end

local function snapshot()
  local result = {}
  for _, item in ipairs(preview.snapshot()) do result[item.path] = item end
  return result
end

local function live_list()
  local list = {}
  for id, value in pairs(alive) do
    if value then
      list[#list + 1] = { pane_id = id, id = tonumber(id:match("%d+")), is_plugin = false,
        exited = exited_panes[id] == true }
    end
  end
  return list
end

-- A single content pane is stateless: ignore any native swap name and choose
-- from the target pane's aspect ratio.
vim.env.ZELLIJ_PANE_ID = "0"
layout_direction = "columns"
editor_pane_geometry = { columns = 50, rows = 30 }
local tall_path = write("tall-editor.png")
local tall = opened(tall_path)
local tall_options = opened_opts[#opened_opts]
assert(tall_options.near == "terminal_0" and tall_options.direction == "down",
  "aspect-tall single pane did not adapt downward: " .. vim.inspect(tall_options))
preview.cancel_pending_for_path(tall_path)
alive[tall.pane] = false
wait("tall adaptive preview was not disposed", function() return tall.closed end)
layout_direction = nil
editor_pane_geometry = { columns = 60, rows = 30 }
local wide_path = write("wide-editor.png")
local wide = opened(wide_path)
local wide_options = opened_opts[#opened_opts]
assert(wide_options.near == "terminal_0" and wide_options.direction == "right",
  "aspect-wide single pane did not adapt rightward: " .. vim.inspect(wide_options))
preview.cancel_pending_for_path(wide_path)
alive[wide.pane] = false
wait("wide adaptive preview was not disposed", function() return wide.closed end)
vim.env.ZELLIJ_PANE_ID = nil
editor_pane_geometry = nil
layout_direction = "columns"

-- Restoration still has to prove the viewer is alive and must never promote a
-- source tab.
local restored_path = write("restored.png")
local restored = opened(restored_path, {
  path = restored_path, kind = "image", pinned = false,
})
assert(restored.restored and not restored.started, "restored preview started before readiness")
assert(#promoted == 0, "restoration promoted a source tab")
ready(restored)
wait("restored preview was not verified", function() return restored.started end)
assert(#promoted == 0, "restoration promoted a source tab")

-- An unverified pending preview cannot be pinned and is not persisted.
local pending_path = write("pending.png")
local pending = opened(pending_path)
assert(pending.starting and not pending.started)
assert(pending.predecessor == restored, "pending preview did not select the previous one")
assert(restored.superseded, "pending replacement did not mark its predecessor")
assert(preview.pin(pending.pane) == false, "an unverified pending preview was pinned")
assert(not pending.pinned)
local pending_snapshot = snapshot()
assert(pending_snapshot[restored_path] and not pending_snapshot[pending_path],
  "snapshot persisted an unverified pending preview")

-- A ready marker on a dead pane is not success and must not dispose its
-- predecessor.
ready(pending)
alive[pending.pane] = false
wait("dead pending preview was not rejected", function() return pending.closed end)
assert(not restored.closed and restored.started, "a dead ready pane disposed its predecessor")
assert(not restored.superseded, "a failed pending preview left its predecessor superseded")
assert(#promoted == 0, "a failed startup promoted its source tab")

-- A committed pinned preview is never reused as a replacement target.
assert(preview.pin(restored.pane) == true)
assert(restored.pinned)
local pinned_path = write("pinned-new.png")
local pinned_new = opened(pinned_path)
assert(pinned_new.predecessor == nil, "a pinned preview was used as a replacement target")
local pinned_options = opened_opts[#opened_opts]
assert(pinned_options.near == restored.pane and pinned_options.direction == "right",
  "ordinary preview did not split the pinned preview: " .. vim.inspect(pinned_options))
ready(pinned_new)
wait("pinned preview was not verified", function() return pinned_new.started end)
assert(not restored.closed and restored.pinned)
assert(not vim.tbl_contains(close_requests, restored.pane),
  "opening beside a pinned preview closed it")

-- Pin/Unpin exchanges the flag between committed previews, and the newest
-- Pin becomes the split target; a valid native direction is followed there.
assert(preview.pin(restored.pane) == true)
assert(not restored.pinned and pinned_new.pinned, "Pin exchange selected the wrong preview")
assert(pinned_new.pin_order and restored.pin_order
  and pinned_new.pin_order > restored.pin_order,
  "Pin transfer did not update the in-memory pin order")
assert(preview.pin(restored.pane) == true)
layout_direction = "rows"
local latest_path = write("pinned-latest.png")
local latest = opened(latest_path)
local latest_options = opened_opts[#opened_opts]
assert(latest.predecessor == nil, "a preview beside pinned targets replaced one")
assert(latest_options.near == restored.pane and latest_options.direction == "down",
  "the newest Pin/global direction was not used: " .. vim.inspect(latest_options))
ready(latest)
wait("latest pinned neighbor was not verified", function() return latest.started end)
assert(not restored.closed and not pinned_new.closed)
layout_direction = "columns"
assert(preview.mark_close_request(latest.pane))
wait("latest pinned neighbor did not close", function() return latest.closed end)
assert(preview.pin(restored.pane) == true)
assert(not restored.pinned, "restored preview did not unpin for replacement checks")

-- Rapid requests replace the pending candidate and preserve the predecessor
-- until the final viewer is verified.
local rapid_one_path = write("rapid-one.png")
local rapid_one = opened(rapid_one_path)
assert(rapid_one.predecessor == restored)
assert(restored.superseded, "pending replacement did not mark its predecessor")
assert(preview.pin(rapid_one.pane) == false, "an unverified pending replacement was pinned")
assert(preview.pin(pinned_new.pane) == false, "Unpin was allowed during a pending replacement")
assert(pinned_new.pinned, "a rejected Unpin changed the pinned preview")
local rapid_two_path = write("rapid-two.png")
local rapid_two = opened(rapid_two_path)
assert(rapid_two.predecessor == restored)
wait("the older pending replacement did not close", function() return rapid_one.closed end)
assert(not restored.closed, "cancelling disposed the previous preview")
assert(restored.superseded, "the latest replacement did not mark its predecessor")
assert(not vim.tbl_contains(close_requests, restored.pane),
  "cancelling the pending replacement closed the predecessor")
ready(rapid_two)
wait("latest replacement was not verified", function() return rapid_two.started end)
assert(move_requests[#move_requests].id == rapid_two.pane
  and move_requests[#move_requests].direction == "left",
  "verified replacement did not move into the predecessor cell")
assert(vim.tbl_contains(close_requests, restored.pane),
  "verified replacement did not close its predecessor")
wait("verified replacement did not release its predecessor", function() return restored.closed end)
assert(vim.fn.isdirectory(restored.dir) == 0, "retired predecessor left preview resources")

-- An unreadable pane observation at the deadline is ambiguous, not verified
-- success, and the previous preview stays available.
promoted = {}
local ambiguous_path = write("ambiguous.png")
local ambiguous = opened(ambiguous_path)
assert(ambiguous.predecessor == rapid_two)
ready(ambiguous)
panes_async_fail = true
local real_now = vim.uv.now
local base = real_now()
local patched = pcall(function() vim.uv.now = function() return base + 7000 end end)
if not patched then
  wait("ambiguous startup was not rejected", function() return ambiguous.close_requested end, 7000)
else
  local ok, err = pcall(wait, "ambiguous startup was not rejected",
    function() return ambiguous.close_requested end)
  vim.uv.now = real_now
  assert(ok, err)
end
assert(not ambiguous.started, "an ambiguous startup was committed")
assert(not rapid_two.closed, "an ambiguous startup disposed the previous preview")
assert(not rapid_two.superseded, "an ambiguous startup left its predecessor superseded")
panes_async_fail = false
wait("ambiguous candidate was not disposed after observation recovered",
  function() return ambiguous.closed end)
assert(#promoted == 0, "an ambiguous startup promoted its source tab")

-- An explicit close outranks committing the pending preview; closing the
-- temporary preview slot closes the pending candidate and its predecessor.
local closing_path = write("closing.png")
local closing = opened(closing_path)
assert(closing.predecessor == rapid_two)
ready(closing)
assert(preview.mark_close_request(closing.pane))
wait("explicit close did not end the pending preview", function() return closing.closed end)
wait("explicit close left the predecessor behind", function() return rapid_two.closed end)
local closed_snapshot = snapshot()
assert(not closed_snapshot[closing_path] and not closed_snapshot[rapid_two_path],
  "a closed replacement was persisted")

-- Reopening a committed preview promotes its temporary source tab only when
-- workspace.focus() explicitly confirms success. An ambiguous focus result
-- must neither promote nor dispose the preview.
local focus_path = write("focus.png")
local focus = opened(focus_path)
ready(focus)
wait("focus preview was not verified", function() return focus.started end)
promoted = {}
focus_result = nil
preview.open(focus_path)
assert(#promoted == 0, "an ambiguous focus promoted the source tab")
assert(not focus.closed and focus.started, "an ambiguous focus disposed the preview")
focus_result = true
preview.open(focus_path)
assert(#promoted == 1 and promoted[1] == focus_path, "confirmed focus did not promote the source tab")
assert(preview.pin(focus.pane), "committed preview could not be pinned")

-- A close command that succeeds while the pane is still present must keep
-- ownership until the observer confirms actual disappearance.
local query_old_path = write("query-old.png")
local query_old = opened(query_old_path)
ready(query_old)
wait("query predecessor was not verified", function() return query_old.started end)
local query_new_path = write("query-new.png")
local query_new = opened(query_new_path)
assert(query_new.predecessor == query_old)
deferred_close[query_old.pane] = true
ready(query_new)
wait("replacement with a delayed pane removal was not verified",
  function() return query_new.started end)
assert(vim.tbl_contains(close_requests, query_old.pane),
  "predecessor close was not requested after verification")
assert(not query_old.closed and query_old.close_requested,
  "command success disposed a pane that was still present")
assert(vim.fn.isdirectory(query_old.dir) == 1,
  "predecessor resources were deleted before pane disappearance")
alive[query_old.pane] = false
wait("delayed predecessor cleanup did not run", function() return query_old.closed end)
assert(vim.fn.isdirectory(query_old.dir) == 0, "retired predecessor resources survived disappearance")

-- A failed native move leaves the predecessor in place and cleans up only the
-- new preview.
local move_old_path = write("move-old.png")
local move_old = opened(move_old_path)
ready(move_old)
wait("move predecessor was not verified", function() return move_old.started end)
pane_geometry[move_old.pane] = { columns = 8, rows = 20 }
local move_new_path = write("move-new.png")
local move_new = opened(move_new_path)
assert(move_new.predecessor == move_old)
assert(opened_opts[#opened_opts].direction == "down",
  "narrow predecessor did not flip the replacement split axis")
assert(opened_opts[#opened_opts].near == move_old.pane,
  "replacement changed its near target")
ready(move_new)
move_result = false
wait("move failure did not clean up the new preview", function() return move_new.closed end)
assert(not move_old.closed and move_old.started and not move_old.superseded,
  "a failed move retired or superseded the predecessor")
assert(not vim.tbl_contains(close_requests, move_old.pane),
  "a failed move closed the predecessor")
assert(move_requests[#move_requests].id == move_new.pane
  and move_requests[#move_requests].direction == "up",
  "move failure did not attempt to place the new preview in the placed axis")
assert(snapshot()[move_old_path] and not snapshot()[move_new_path],
  "a failed move corrupted persistence")
move_result = true
pane_geometry[move_old.pane] = nil

-- If both split axes fail to allocate, the old unpinned preview is untouched.
local saved_open = workspace.open
workspace.open = function() return nil, "Could not open another preview pane.", "right" end
local failed_alloc_path = write("failed-allocation.png")
local failed_alloc = opened(failed_alloc_path)
assert(failed_alloc.closed, "a failed allocation stayed owned")
assert(not move_old.closed and move_old.started and not move_old.superseded,
  "a failed allocation retired its predecessor")
workspace.open = saved_open

-- A user preview opened while saved previews are still queued takes the single
-- unpinned slot; the queued restoration is kept pinned.
vim.env.ZELLIJ_PANE_ID = "0"
local restore_path = write("restore-during.png")
preview.restore({ { path = restore_path, kind = "image", pinned = false } })
local user_path = write("user-during-restore.png")
local user = opened(user_path)
assert(not user.pinned)
local restore_snapshot = snapshot()
assert(restore_snapshot[restore_path] and restore_snapshot[restore_path].pinned,
  "queued restoration kept an unpinned slot beside a new preview")

-- A preview awaiting confirmed closure cannot be focused, pinned, used as a
-- replacement target, or persisted as active.
local closing_path = write("closing.png")
local closing = opened(closing_path)
ready(closing)
wait("closing preview was not verified", function() return closing.started end)
closing.close_requested = true
assert(preview.pin(closing.pane) == false, "a closing preview could be pinned")
assert(snapshot()[closing_path] == nil, "a closing preview was persisted")
local closing_pane = closing.pane
local focus_before = #focus_panes
preview.open(closing_path)
for index = focus_before + 1, #focus_panes do
  assert(focus_panes[index] ~= closing_pane, "workspace.focus() was called for a closing preview")
end

-- A reply captured before an explicit close must not commit the candidate it
-- would otherwise verify.
local real_async = workspace.panes_async
local dispatched = {}
workspace.panes_async = function(callback) dispatched[#dispatched + 1] = callback end
local stale_path = write("stale-reply.png")
local stale = opened(stale_path)
local stale_pane = stale.pane
ready(stale)
wait("stale-reply sample was not dispatched", function() return #dispatched > 0 end)
local stale_reply = table.remove(dispatched, 1)
assert(preview.mark_close_request(stale_pane))
stale_reply(live_list())
assert(not stale.started, "a stale reply committed a closed candidate")
assert(snapshot()[stale_path] == nil, "a stale reply persisted a closed preview")
workspace.panes_async = real_async
wait("a stale reply survived its close request", function() return stale.closed end)

-- A ready marker that appears only after a sample was requested cannot verify
-- that sample.
local race_path = write("ready-race.png")
local race = opened(race_path)
vim.wait(1600)
assert(not race.started, "a preview without a ready marker was committed")
ready(race)
wait("the next sample verified the ready preview", function() return race.started end)

-- An unreadable sample neither commits the candidate nor releases its
-- predecessor or resources.
dispatched = {}
workspace.panes_async = function(callback) dispatched[#dispatched + 1] = callback end
local unread_path = write("unread-sample.png")
local unread = opened(unread_path)
local unread_predecessor = unread.predecessor
ready(unread)
wait("unread sample was not dispatched", function() return #dispatched > 0 end)
local unread_reply = table.remove(dispatched, 1)
unread_reply(nil)
vim.wait(100)
assert(not unread.started and not unread.closed, "an unreadable sample changed the candidate")
if unread_predecessor then
  assert(not unread_predecessor.closed,
    "an unreadable sample released the predecessor: " .. unread_predecessor.path)
end
workspace.panes_async = real_async
wait("a readable sample verified the unread candidate", function() return unread.started end)

-- Confirmed external closure disposes the record, so the next save omits it.
local gone_path = write("external-close.png")
local gone = opened(gone_path)
ready(gone)
wait("external-close preview was not verified", function() return gone.started end)
assert(snapshot()[gone_path], "a verified preview was not persisted")
alive[gone.pane] = false
wait("external closure was not observed", function() return gone.closed end)
assert(snapshot()[gone_path] == nil, "an externally closed preview stayed persisted")

-- Closing a synchronization-capable preview stops it before the viewer exits
-- and produces no later warning. External viewer exit before verification is
-- closure, not a startup failure.
local saved_notify = vim.notify
local notices = {}
vim.notify = function(message) notices[#notices + 1] = message; return true end
local function reset_closure()
  notices, stopped, disconnected = {}, {}, {}
end
-- Separate background restoration warnings from the closing instance under test.
local function unexpected(path)
  local name = vim.fn.fnamemodify(path, ":t")
  return vim.iter(notices):filter(function(message)
    return message:find(name, 1, true) or message:find("TermPDF", 1, true)
  end):totable()
end

reset_closure()
local close_idle_path = write("close-idle-sync.png")
local close_idle = opened(close_idle_path)
ready(close_idle)
wait("idle synchronization preview was not verified", function() return close_idle.started end)
assert(preview.mark_close_request(close_idle.pane))
assert(stopped[#stopped] == close_idle, "explicit close did not stop synchronization")
wait("explicit close did not release the idle preview", function() return close_idle.closed end)
assert(vim.fn.isdirectory(close_idle.dir) == 0, "explicit close left preview resources")
assert(#unexpected(close_idle_path) == 0,
  "explicit close notified: " .. table.concat(unexpected(close_idle_path), ", "))

reset_closure()
local vanished_path = write("vanished-pending.png")
local vanished = opened(vanished_path)
assert(not vanished.started)
-- A viewer that exits before readiness is indistinguishable from an external
-- close: both remove the pane. Confirmed pane loss is therefore closure, not a
-- startup failure. Genuine ambiguity still expires with feedback below.
alive[vanished.pane] = false
wait("an externally closed pending preview stayed owned", function() return vanished.closed end)
assert(#unexpected(vanished_path) == 0,
  "pending closure reported a startup failure: " .. table.concat(unexpected(vanished_path), ", "))

reset_closure()
local unverified_path = write("unverified-startup.png")
local unverified = opened(unverified_path)
local real_now = vim.uv.now
local base_now = real_now()
local patched = pcall(function() vim.uv.now = function() return base_now + 7000 end end)
panes_async_fail = true
if patched then
  local ok, err = pcall(wait, "an unverified startup was not rejected",
    function() return unverified.close_requested end)
  vim.uv.now = real_now
  assert(ok, err)
else
  wait("an unverified startup was not rejected", function() return unverified.close_requested end, 7000)
end
assert(not unverified.started, "an unverified startup was committed")
panes_async_fail = false
wait("unverified startup candidate was not disposed",
  function() return unverified.closed end)
local unverified_notices = unexpected(unverified_path)
assert(#unverified_notices == 1 and unverified_notices[1]:find("startup could not be verified", 1, true),
  "an unverified startup lost its feedback: " .. table.concat(unverified_notices, ", "))

reset_closure()
local reopen_path = write("rapid-reopen.png")
local reopen_first = opened(reopen_path)
ready(reopen_first)
wait("rapid reopen fixture was not verified", function() return reopen_first.started end)
assert(preview.mark_close_request(reopen_first.pane))
local reopen_second = preview.open(reopen_path)
assert(type(reopen_second) == "table" and reopen_second ~= reopen_first,
  "rapid reopen did not create a fresh preview")
ready(reopen_second)
wait("the reopened preview was not verified", function() return reopen_second.started end)
wait("the replaced preview stayed owned", function() return reopen_first.closed end)
assert(vim.fn.isdirectory(reopen_first.dir) == 0, "rapid close left preview resources")
assert(#unexpected(reopen_path) == 0,
  "rapid close and reopen notified: " .. table.concat(unexpected(reopen_path), ", "))

reset_closure()
local cancel_old_path = write("cancel-old.png")
local cancel_old = opened(cancel_old_path)
ready(cancel_old)
wait("cancellation predecessor was not verified", function() return cancel_old.started end)
local cancel_new_path = write("cancel-new.png")
local cancel_new = opened(cancel_new_path)
assert(cancel_new.predecessor == cancel_old and cancel_old.superseded)
preview.cancel_pending_for_path(cancel_new_path)
wait("cancelled pending replacement did not close", function() return cancel_new.closed end)
assert(not cancel_old.closed and cancel_old.started and not cancel_old.superseded,
  "cancelling a pending replacement damaged its predecessor")
assert(vim.tbl_contains(close_requests, cancel_new.pane)
  and not vim.tbl_contains(close_requests, cancel_old.pane),
  "cancellation closed the wrong pane")
assert(#unexpected(cancel_old_path) == 0 and #unexpected(cancel_new_path) == 0,
  "cancelling a pending replacement notified")

reset_closure()
local exited_path = write("natural-exit.png")
local exited = opened(exited_path)
ready(exited)
wait("natural-exit preview was not verified", function() return exited.started end)
local close_before = #close_requests
exited_panes[exited.pane] = true
wait("exited ordinary pane was not closed", function() return exited.closed end)
assert(#close_requests > close_before and close_requests[#close_requests] == exited.pane,
  "natural viewer exit did not request an ordinary close")
assert(vim.fn.isdirectory(exited.dir) == 0, "natural exit left preview resources")
assert(#unexpected(exited_path) == 0,
  "natural viewer exit notified: " .. table.concat(unexpected(exited_path), ", "))

reset_closure()
local recover_path = write("recoverable-predecessor.png")
local recover = opened(recover_path)
ready(recover)
wait("recoverable predecessor was not verified", function() return recover.started end)
local failed_path = write("failed-replacement.png")
local failed = opened(failed_path)
local predecessor = failed.predecessor
assert(predecessor and predecessor.superseded, "the replacement did not mark a predecessor")
assert(not vim.tbl_contains(stopped, predecessor),
  "a superseded predecessor had its synchronization stopped")
alive[failed.pane] = false
wait("the failed replacement stayed owned", function() return failed.closed end)
assert(not predecessor.closed and not predecessor.superseded,
  "a failed replacement did not restore its predecessor")
assert(not vim.tbl_contains(stopped, predecessor),
  "a failed replacement stopped the predecessor's synchronization")
assert(preview.pin(predecessor.pane), "a recovered predecessor could not be pinned")
assert(predecessor.pinned, "the recovered predecessor was not pinned")
assert(#unexpected(failed_path) == 0,
  "a failed replacement notified: " .. table.concat(unexpected(failed_path), ", "))

reset_closure()
local pinned_keep_path = write("pinned-keep.png")
local pinned_keep = opened(pinned_keep_path)
ready(pinned_keep)
wait("pinned keep preview was not verified", function() return pinned_keep.started end)
assert(preview.pin(pinned_keep.pane))
local pinned_close_path = write("pinned-close.png")
local pinned_close = opened(pinned_close_path)
ready(pinned_close)
wait("pinned close preview was not verified", function() return pinned_close.started end)
assert(preview.mark_close_request(pinned_close.pane))
wait("the unpinned sibling did not close", function() return pinned_close.closed end)
assert(not pinned_keep.closed and pinned_keep.pinned, "closing one preview removed a pinned preview")
assert(vim.fn.isdirectory(pinned_close.dir) == 0, "closing a sibling left preview resources")
assert(not vim.tbl_contains(stopped, pinned_keep), "closing one preview stopped another")
assert(#unexpected(pinned_close_path) == 0,
  "closing a sibling preview notified: " .. table.concat(unexpected(pinned_close_path), ", "))
vim.notify = saved_notify

-- A checkpoint observation belongs to that quit attempt. An aborted quit
-- must not omit previews opened later from the next finalization.
local quit_first_path = write("quit-first.png")
local quit_first = opened(quit_first_path)
ready(quit_first)
wait("first quit preview was not verified", function() return quit_first.started end)
assert(preview.pin(quit_first.pane), "quit fixture could not be pinned")
preview.checkpoint()
local quit_second_path = write("quit-second.png")
local quit_second = opened(quit_second_path)
ready(quit_second)
wait("second quit preview was not verified", function() return quit_second.started end)
local final = preview.finalize()
local final_paths = {}
for _, item in ipairs(final) do final_paths[item.path] = true end
assert(final_paths[quit_first_path] and final_paths[quit_second_path],
  "a stale quit checkpoint omitted a later preview: " .. vim.inspect(final))

vim.fn.delete(cache, "rf")
print("Preview startup, pinning, concurrency and persistence checks passed.")
