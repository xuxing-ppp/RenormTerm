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

-- wait_pane_closed must distinguish confirmed absence, a live pane at timeout
-- and an unreadable pane list.
local source = debug.getinfo(1, "S").source:gsub("^@", "")
local workspace_path = vim.fs.dirname(vim.fs.dirname(source))
  .. "/config/nvim/lua/renorm/workspace.lua"
local workspace_module = assert(loadfile(workspace_path))()
local original_panes = workspace_module.panes
local pane_answers
workspace_module.panes = function() return table.remove(pane_answers, 1) end
pane_answers = { {} }
assert(workspace_module.wait_pane_closed("terminal_1", 1) == true, "absence was not confirmed")
pane_answers = { { { id = 1 } } }
assert(workspace_module.wait_pane_closed("terminal_1", 1) == false, "live pane was reported closed")
pane_answers = { nil }
assert(workspace_module.wait_pane_closed("terminal_1", 1) == nil,
  "failed pane query was reported closed")
workspace_module.panes = original_panes

local alive = {}
local next_pane = 0
local promoted = {}
local focus_result = true
local focus_calls = 0
local focus_panes = {}
local wait_closed_override
local panes_async_fail = false
local workspace = {}
function workspace.available() return true end
function workspace.action() return { code = 0, stdout = "", stderr = "" } end
function workspace.panes()
  local list = {}
  for id, value in pairs(alive) do
    if value then list[#list + 1] = { pane_id = id, is_plugin = false, exited = false } end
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
          exited = false, is_suppressed = false, is_floating = false, is_fullscreen = false }
      end
    end
    callback(list)
  end)
end
function workspace.pane(id)
  local value = alive[id]
  if value == false then return false end
  if value then return { pane_id = id } end
end
function workspace.open(_name, _args, opts)
  next_pane = next_pane + 1
  local id = "terminal_" .. next_pane
  alive[id] = true
  return id, nil, opts.direction or "right"
end
function workspace.focus(pane)
  focus_calls = focus_calls + 1
  focus_panes[#focus_panes + 1] = pane
  return focus_result
end
function workspace.close_pane(id) alive[id] = false end
function workspace.close_pane_forced(id) alive[id] = false end
function workspace.wait_pane_closed(id)
  if wait_closed_override then return wait_closed_override.value end
  return alive[id] == false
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
package.loaded["renorm.sync"] = {
  stop = function() end, prepare = function() end, start = function() end,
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
        exited = false }
    end
  end
  return list
end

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
assert(pending.predecessor == restored, "pending preview did not suppress the previous one")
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
assert(#promoted == 0, "a failed startup promoted its source tab")

-- A committed pinned preview is never reused as a replacement target.
assert(preview.pin(restored.pane) == true)
assert(restored.pinned)
local pinned_path = write("pinned-new.png")
local pinned_new = opened(pinned_path)
assert(pinned_new.predecessor == nil, "a pinned preview was used as a replacement target")
ready(pinned_new)
wait("pinned preview was not verified", function() return pinned_new.started end)
assert(not restored.closed and restored.pinned)

-- Pin/Unpin exchanges the flag between committed previews.
assert(preview.pin(restored.pane) == true)
assert(not restored.pinned and pinned_new.pinned, "Pin exchange selected the wrong preview")

-- Rapid requests keep one pending replacement, restore the predecessor it
-- suppressed, and then release it only after the final viewer is verified.
local rapid_one_path = write("rapid-one.png")
local rapid_one = opened(rapid_one_path)
assert(rapid_one.predecessor == restored)
assert(restored.superseded, "pending replacement did not suppress its predecessor")
assert(preview.pin(rapid_one.pane) == false, "an unverified pending replacement was pinned")
assert(preview.pin(pinned_new.pane) == false, "Unpin was allowed during a pending replacement")
assert(pinned_new.pinned, "a rejected Unpin changed the pinned preview")
local rapid_two_path = write("rapid-two.png")
local rapid_two = opened(rapid_two_path)
assert(rapid_one.closed, "the older pending replacement survived")
assert(not restored.closed, "cancelling disposed the previous preview")
assert(rapid_two.predecessor == restored, "a suppressed predecessor was not selected again")
assert(restored.superseded, "the latest replacement did not suppress its predecessor")
ready(rapid_two)
wait("latest replacement was not verified", function() return rapid_two.started end)
assert(restored.closed, "a verified replacement did not release its predecessor")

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
  wait("ambiguous startup was not rejected", function() return ambiguous.closed end, 7000)
else
  local ok, err = pcall(wait, "ambiguous startup was not rejected",
    function() return ambiguous.closed end)
  vim.uv.now = real_now
  assert(ok, err)
end
panes_async_fail = false
assert(not rapid_two.closed, "an ambiguous startup disposed the previous preview")
assert(#promoted == 0, "an ambiguous startup promoted its source tab")

-- An explicit close outranks committing the pending preview; it must not
-- resurrect the stale predecessor it was replacing.
local closing_path = write("closing.png")
local closing = opened(closing_path)
assert(closing.predecessor == rapid_two)
ready(closing)
assert(preview.mark_close_request(closing.pane))
wait("explicit close did not end the pending preview", function() return closing.closed end)
assert(rapid_two.closed, "explicit close left the suppressed predecessor behind")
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

-- A failed or timed-out close query must not dispose a predecessor that may
-- still exist. The sweep releases it only after the pane is confirmed gone.
local query_old_path = write("query-old.png")
local query_old = opened(query_old_path)
ready(query_old)
wait("query predecessor was not verified", function() return query_old.started end)
local query_new_path = write("query-new.png")
local query_new = opened(query_new_path)
assert(query_new.predecessor == query_old)
wait_closed_override = { value = nil }
ready(query_new)
wait("replacement with an unreadable close query was not verified",
  function() return query_new.started end)
assert(not query_old.closed and query_old.superseded,
  "an unconfirmed close disposed the predecessor")
alive[query_old.pane] = false
wait_closed_override = nil
wait("delayed predecessor cleanup did not run", function() return query_old.closed end)

local timeout_old_path = write("timeout-old.png")
local timeout_old = opened(timeout_old_path)
ready(timeout_old)
wait("timeout predecessor was not verified", function() return timeout_old.started end)
local timeout_new_path = write("timeout-new.png")
local timeout_new = opened(timeout_new_path)
assert(timeout_new.predecessor == timeout_old)
wait_closed_override = { value = false }
ready(timeout_new)
wait("replacement with a close timeout was not verified", function() return timeout_new.started end)
assert(not timeout_old.closed and timeout_old.superseded,
  "a close timeout disposed the predecessor")
alive[timeout_old.pane] = false
wait_closed_override = nil
wait("timed-out predecessor cleanup did not run", function() return timeout_old.closed end)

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
wait("a stale reply survived its close request", function() return stale.closed end)
assert(not stale.started, "a stale reply committed a closed candidate")
assert(snapshot()[stale_path] == nil, "a stale reply persisted a closed preview")
workspace.panes_async = real_async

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
