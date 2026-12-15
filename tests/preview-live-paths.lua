-- Focused regression checks for live Typst preview export paths and request ownership.
local api, uv = vim.api, vim.uv
local cache = vim.fn.tempname()
vim.fn.mkdir(cache, "p")
vim.env.RENORM_CACHE = cache
local workspace_root = cache .. "/workspace"
local external_root = cache .. "/external"
vim.fn.mkdir(workspace_root .. "/sub/deep", "p")
vim.fn.mkdir(workspace_root .. "/other/sub", "p")
vim.fn.mkdir(external_root .. "/sub/deep", "p")
vim.fn.mkdir(external_root .. "/other", "p")
for _, path in ipairs({
  workspace_root .. "/root.typ",
  workspace_root .. "/sub/a.typ",
  workspace_root .. "/sub/deep/a.typ",
  workspace_root .. "/other/a.typ",
  workspace_root .. "/other/sub/a.typ",
  workspace_root .. "/sub/ownership.typ",
  external_root .. "/sub/deep/a.typ",
  external_root .. "/other/a.typ",
}) do
  vim.fn.writefile({ "= Fixture" }, path)
end
local link_entry = workspace_root .. "/linkdir"
assert(uv.fs_symlink(external_root, link_entry))

local alive, created = {}, 0
local ready, started, focused = {}, {}, {}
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
    local list = {}
    for id, value in pairs(alive) do
      if value then
        list[#list + 1] = { pane_id = id, id = tonumber(id:match("%d+")),
          is_plugin = false, exited = false, is_suppressed = false,
          is_floating = false, is_fullscreen = false }
      end
    end
    callback(list)
  end)
end
function workspace.pane(id) if alive[id] then return { pane_id = id } end end
function workspace.open(_name, args, opts)
  created = created + 1
  local id = "terminal_" .. created
  local resource = args and args[#args]
  if resource and vim.fn.isdirectory(resource) == 1 then
    vim.fn.writefile({}, resource .. "/ready")
    ready[resource] = true
  end
  alive[id] = true
  return id, nil, opts.direction or "right"
end
function workspace.focus(pane)
  focused[#focused + 1] = pane
  return true
end
function workspace.close_pane_async(id) alive[id] = false end
function workspace.move_pane() return { code = 0, stdout = "", stderr = "" } end

local lsp_enabled = false
local features = {
  enabled = function() return true end,
  language = function(identifier, role)
    if identifier == "typst" and role == "lsp" then return lsp_enabled end
    return true
  end,
  executable = function(name) if name == "tinymist" then return "/fixture/tinymist" end end,
  notify = function() end,
}
package.loaded["renorm.workspace"] = workspace
package.loaded["renorm.filetype"] = {
  preview = function(path)
    if path:match("%.typ$") then return "watch", nil, "watch" end
  end,
}
package.loaded["renorm.features"] = features
package.loaded["renorm.preview_settings"] = { get = function() return "auto" end }
package.loaded["renorm.settings"] = { typst_save_only = function() return false end }
package.loaded["renorm.sync"] = {
  stop = function() end, disconnected = function() end, prepare = function() end,
  start = function() end, viewer_ready = function() end, exported = function() end,
  export_failed = function() end, shutting_down = function() return false end,
}
package.loaded["renorm.project"] = {
  root = function() return workspace_root end,
  contains = function(path)
    local root = uv.fs_realpath(workspace_root) or workspace_root
    local target = uv.fs_realpath(path)
    if target and (target == root or vim.startswith(target, root .. "/")) then return target end
  end,
}
package.loaded["renorm.file_tabs"] = { promote_path = function() end }
package.loaded["renorm.tinymist"] = {
  cleanup = function() end, shutdown_client = function(client)
    if client then client.stopped = true end
  end,
}

local clients = {}
local next_id = 0
local function add_client(root_dir, buffer)
  next_id = next_id + 1
  local client = { id = next_id, name = "tinymist", root_dir = root_dir,
    buffer = buffer, flags = { allow_incremental_sync = true },
    server_capabilities = {}, attached_buffers = {}, requests = {}, callbacks = {} }
  function client:supports_method() return false end
  function client:notify() end
  function client:request(_, params, callback)
    self.requests[#self.requests + 1] = params
    self.callbacks[#self.callbacks + 1] = callback
    return true
  end
  function client:stop() self.stopped = true end
  function client:is_stopped() return self.stopped == true end
  function client:_on_detach() end
  clients[#clients + 1] = client
  return client
end
local function set_clients(list)
  clients = list or {}
end
vim.lsp.config["tinymist"] = {
  cmd = { "/fixture/tinymist" }, filetypes = { "typst" },
  root_dir = workspace_root,
  settings = { outputPath = require("renorm.preview").export_dir() .. "/$dir/$name" },
}
vim.lsp.start = function(config, opts)
  return add_client(config.root_dir, opts and opts.bufnr).id
end
vim.lsp.get_clients = function(filter)
  local result = {}
  for _, client in ipairs(clients) do
    if (not filter or not filter.name or client.name == filter.name)
        and (not filter or not filter.bufnr or client.buffer == filter.bufnr) then
      result[#result + 1] = client
    end
  end
  return result
end
vim.lsp.get_client_by_id = function(id)
  for _, client in ipairs(clients) do if client.id == id then return client end end
end
local notifications = {}
vim.notify = function(message) notifications[#notifications + 1] = message end

local preview = require("renorm.preview")
local function wait(ms, predicate)
  return vim.wait(ms, predicate, 20)
end
local function tinymist_path(root_dir, path)
  local relative = type(root_dir) == "string" and vim.fs.relpath(root_dir, path)
  if not relative or relative == "" then relative = vim.fn.fnamemodify(path, ":t") end
  local directory = vim.fs.dirname(relative)
  local name = vim.fn.fnamemodify(relative, ":t"):gsub("%.typ$", "")
  local prefix = directory ~= "." and directory ~= "" and ("/" .. directory) or ""
  return preview.export_dir() .. prefix .. "/" .. name .. ".pdf"
end
local function complete(client, index, fail)
  local callback = table.remove(client.callbacks, index or 1)
  assert(callback, "missing export callback")
  if not fail then
    local output = tinymist_path(client.root_dir, callback.path or client.last_path)
    vim.fn.writefile({ "%PDF-1.4" }, output)
  end
  callback(fail and { message = "compile failed" } or nil)
end
local function export_done(current, client, fail)
  local output = current.output
  if not fail then vim.fn.writefile({ "%PDF-1.4" }, output) end
  local callback = table.remove(client.callbacks, 1)
  assert(callback, "export request was not sent")
  callback(fail and { message = "compile failed" } or nil)
  return output
end
local function fresh_preview(path)
  local current = preview.open(path, "live")
  assert(type(current) == "table", "preview.open failed")
  return current
end
local function drain_requests(client, output)
  while #client.callbacks > 0 do
    local callback = table.remove(client.callbacks, 1)
    vim.fn.writefile({ "%PDF-1.4" }, output)
    callback(nil)
  end
end
local function close_preview(current)
  if not current.closed then
    if current.pane then
      alive[current.pane] = false
      preview.mark_close_request(current.pane)
    end
    wait(1000, function() return current.closed end)
  end
end

-- 1. Root-level document with an existing editor-owned workspace client.
lsp_enabled = true
do
  local current = fresh_preview(workspace_root .. "/root.typ")
  local client = add_client(workspace_root, current.source)
  preview.refresh_live(current)
  assert(current.output == preview.export_dir() .. "/root.pdf", current.output)
  local output = export_done(current, client)
  assert(vim.fn.filereadable(current.pdf) == 1 and not uv.fs_stat(output), "root export failed")
  close_preview(current)
  set_clients({})
end

-- 2. Nested and deep documents with a preview-owned client.
lsp_enabled = false
local function open_owned(path, expected)
  set_clients({})
  local current = fresh_preview(path)
  assert(type(current.live_client_id) == "number", "preview-owned client was not selected")
  local client = vim.lsp.get_client_by_id(current.live_client_id)
  preview.refresh_live(current)
  assert(current.output == expected, current.output .. " ~= " .. expected)
  local output = export_done(current, client)
  assert(vim.fn.filereadable(current.pdf) == 1 and not uv.fs_stat(output), "owned export failed")
  wait(1000, function() return current.started end)
  drain_requests(client, current.output)
  return current
end
do
  local nested = open_owned(workspace_root .. "/sub/deep/a.typ",
    preview.export_dir() .. "/sub/deep/a.pdf")
  close_preview(nested)
end

-- 3. Directory symlink uses the effective client root, not canonical containment.
lsp_enabled = true
do
  local symlink_path = workspace_root .. "/linkdir/sub/deep/a.typ"
  set_clients({})
  local current = fresh_preview(symlink_path)
  local editor = add_client(workspace_root, current.source)
  preview.refresh_live(current)
  assert(current.output == preview.export_dir() .. "/linkdir/sub/deep/a.pdf",
    "editor client output mismatch: " .. tostring(current.output))
  local output = export_done(current, editor)
  assert(vim.fn.filereadable(current.pdf) == 1 and not uv.fs_stat(output),
    "directory symlink export failed")
  close_preview(current)

  -- The same document with a preview-owned client uses the document directory root.
  lsp_enabled = false
  set_clients({})
  local owned = fresh_preview(symlink_path)
  local owned_client = vim.lsp.get_client_by_id(owned.live_client_id)
  preview.refresh_live(owned)
  assert(owned.output == preview.export_dir() .. "/a.pdf",
    "owned client output mismatch: " .. tostring(owned.output))
  local owned_output = export_done(owned, owned_client)
  assert(vim.fn.filereadable(owned.pdf) == 1 and not uv.fs_stat(owned_output),
    "owned directory symlink export failed")
  close_preview(owned)
  set_clients({})
end

-- 4. Same-name documents in different directories keep distinct outputs.
lsp_enabled = false
do
  set_clients({})
  local first = open_owned(workspace_root .. "/sub/a.typ",
    preview.export_dir() .. "/sub/a.pdf")
  local second = open_owned(workspace_root .. "/other/a.typ",
    preview.export_dir() .. "/other/a.pdf")
  assert(first.pane and second.pane, "same-name previews did not both open")
  close_preview(first)
  close_preview(second)
  set_clients({})
end

-- 5. Client replacement re-evaluates output and isolates old callbacks.
lsp_enabled = true
do
  local path = workspace_root .. "/sub/deep/a.typ"
  set_clients({})
  local current = fresh_preview(path)
  local first_client = add_client(workspace_root, current.source)
  preview.refresh_live(current)
  local first_output = current.output
  assert(first_output == preview.export_dir() .. "/sub/deep/a.pdf")
  local first_callback = assert(table.remove(first_client.callbacks, 1))
  -- Replace the selected client with one rooted elsewhere; its output is basename.
  local second_root = cache .. "/other-root"
  local second_client = add_client(second_root, current.source)
  set_clients({ second_client })
  preview.refresh_live(current)
  assert(current.output == preview.export_dir() .. "/a.pdf", tostring(current.output))
  assert(#second_client.callbacks == 1, "replacement client was not exported")
  -- Old callback finishes after the replacement: it must not publish or clear the new lock.
  vim.fn.writefile({ "%PDF-1.4" }, first_output)
  first_callback(nil)
  assert(not uv.fs_stat(first_output), "old client output was not cleaned")
  assert(vim.fn.filereadable(current.pdf) ~= 1, "old callback published a PDF")
  assert(current.output == preview.export_dir() .. "/a.pdf")
  local second_callback = table.remove(second_client.callbacks, 1)
  vim.fn.writefile({ "%PDF-1.4" }, current.output)
  second_callback(nil)
  assert(vim.fn.filereadable(current.pdf) == 1, "replacement export did not publish")
  close_preview(current)
  set_clients({})
end

-- 6. Failed export discards generated output; recovery succeeds on the next request.
lsp_enabled = false
do
  set_clients({})
  local current = fresh_preview(workspace_root .. "/sub/a.typ")
  local client = vim.lsp.get_client_by_id(current.live_client_id)
  preview.refresh_live(current)
  local failed_output = export_done(current, client, true)
  assert(current.compile_failed and not uv.fs_stat(failed_output), "failed export kept output")
  assert(not current.closed and current.pane == nil)
  current.revision = 1
  preview.refresh_live(current)
  local recovered = export_done(current, client)
  assert(vim.fn.filereadable(current.pdf) == 1 and not uv.fs_stat(recovered),
    "live preview did not recover after failure")
  close_preview(current)
  set_clients({})
end

-- 7. Close during an in-flight export discards the result and cleans files.
lsp_enabled = false
do
  set_clients({})
  local current = fresh_preview(workspace_root .. "/other/a.typ")
  local client = vim.lsp.get_client_by_id(current.live_client_id)
  preview.refresh_live(current)
  export_done(current, client)
  local pane = assert(current.pane)
  preview.refresh_live(current)
  local pending_callback = table.remove(client.callbacks, 1)
  assert(pending_callback)
  alive[pane] = false
  preview.mark_close_request(pane)
  local output = current.output
  vim.fn.writefile({ "%PDF-1.4" }, output)
  pending_callback(nil)
  assert(not uv.fs_stat(output), "closed export left generated output")
  wait(1000, function() return current.closed end)
  assert(current.closed and vim.fn.isdirectory(current.dir) == 0,
    "closed export left preview resources")
  set_clients({})
end

-- 8. Output collisions are rejected using the selected client path.
lsp_enabled = false
do
  set_clients({})
  local first = fresh_preview(external_root .. "/sub/deep/a.typ")
  local first_client = vim.lsp.get_client_by_id(first.live_client_id)
  preview.refresh_live(first)
  assert(first.output == preview.export_dir() .. "/a.pdf", tostring(first.output))
  local output = export_done(first, first_client)
  assert(vim.fn.filereadable(first.pdf) == 1 and not uv.fs_stat(output))
  wait(1000, function() return first.started end)
  drain_requests(first_client, first.output)
  notifications = {}
  local second = preview.open(external_root .. "/other/a.typ", "live")
  assert(second == nil, "colliding preview was not rejected")
  assert(vim.iter(notifications):any(function(message)
    return message:find("shares a PDF export path", 1, true)
  end), "collision warning missing")
  close_preview(first)
  set_clients({})
end

-- 9. Preview-owned source buffers survive until every export claim finishes.
lsp_enabled = false
do
  set_clients({})
  local path = workspace_root .. "/sub/ownership.typ"
  local current = fresh_preview(path)
  local source = assert(current.source)
  assert(current.source_owned and not vim.bo[source].modified
    and vim.bo[source].buflisted == false)
  local initial_client = vim.lsp.get_client_by_id(current.live_client_id)
  preview.refresh_live(current)
  export_done(current, initial_client)
  assert(wait(1000, function() return current.started end), "ownership preview did not start")
  drain_requests(initial_client, current.output)
  local pane = assert(current.pane)
  local first_output = current.output
  -- Start one claim under the workspace root.
  preview.refresh_live(current)
  local callback_one = assert(table.remove(initial_client.callbacks, 1))
  -- Replace the selected client with a document-directory root and retain a second claim.
  local second_client = add_client(workspace_root .. "/sub", current.source)
  set_clients({ second_client })
  preview.refresh_live(current)
  local second_output = current.output
  assert(first_output ~= second_output, "different roots did not produce distinct claims")
  local callback_two = assert(table.remove(second_client.callbacks, 1))
  alive[pane] = false
  preview.mark_close_request(pane)
  assert(wait(2000, function() return current.closed end), "preview did not close")
  assert(vim.api.nvim_buf_is_valid(source), "source buffer cleaned while claims were active")
  vim.fn.writefile({ "%PDF-1.4" }, first_output)
  callback_one(nil)
  assert(not uv.fs_stat(first_output), "first claim output was not cleaned")
  assert(vim.api.nvim_buf_is_valid(source), "source buffer cleaned with one claim still active")
  vim.fn.writefile({ "%PDF-1.4" }, second_output)
  callback_two(nil)
  assert(not uv.fs_stat(second_output), "last claim output was not cleaned")
  assert(not vim.api.nvim_buf_is_valid(source), "source buffer survived the final claim")
  set_clients({})
end

-- 10. Refresh-time collisions retain both live viewers and recover after resolution.
lsp_enabled = true
do
  set_clients({})
  local first = fresh_preview(workspace_root .. "/sub/a.typ")
  local first_pane = assert(first.pane == nil)
  local first_client = add_client(workspace_root, first.source)
  preview.refresh_live(first)
  assert(first.output == preview.export_dir() .. "/sub/a.pdf")
  export_done(first, first_client)
  assert(wait(1000, function() return first.started end))
  drain_requests(first_client, first.output)
  first_pane = assert(first.pane)
  assert(preview.pin(first_pane), "first displayed preview did not pin")

  local second = fresh_preview(workspace_root .. "/other/sub/a.typ")
  local second_client = add_client(workspace_root, second.source)
  preview.refresh_live(second)
  local old_second_output = preview.export_dir() .. "/other/sub/a.pdf"
  assert(second.output == old_second_output, tostring(second.output))
  export_done(second, second_client)
  assert(wait(1000, function() return second.started end))
  drain_requests(second_client, second.output)
  local second_pane = assert(second.pane)
  assert(preview.pin(second_pane), "second displayed preview did not pin")

  local conflicting_client = add_client(workspace_root .. "/other", second.source)
  set_clients({ conflicting_client })
  notifications = {}
  preview.refresh_live(second)
  assert(not second.closed and second.pane == second_pane,
    "refresh collision disposed the live viewer")
  assert(second.output == old_second_output,
    "refresh collision replaced the last output: " .. tostring(second.output)
      .. " ~= " .. old_second_output)
  assert(#conflicting_client.callbacks == 0, "colliding export was requested")
  assert(vim.iter(notifications):any(function(message)
    return message:find("shares a PDF export path", 1, true)
  end), "refresh collision warning missing")
  assert(first.pane == first_pane and not first.closed,
    "refresh collision disturbed the unaffected preview")

  -- Confirmed closure of the unaffected preview releases the path for recovery.
  alive[first_pane] = false
  preview.mark_close_request(first_pane)
  assert(wait(2000, function() return first.closed end), "first preview did not close")
  preview.refresh_live(second)
  assert(second.output == preview.export_dir() .. "/sub/a.pdf", tostring(second.output))
  local recovered = assert(table.remove(conflicting_client.callbacks, 1))
  vim.fn.writefile({ "%PDF-1.4" }, second.output)
  recovered(nil)
  assert(not second.closed and second.pane == second_pane,
    "recovered refresh replaced the live viewer")
  assert(vim.fn.filereadable(second.pdf) == 1, "recovered refresh did not publish")
  alive[second_pane] = false
  preview.mark_close_request(second_pane)
  assert(wait(2000, function() return second.closed end), "second preview did not close")
  set_clients({})
end

vim.fn.delete(cache, "rf")
print("Live preview path and request ownership checks passed.")
