-- Focused lifecycle test for the editor-owned Tinymist client.
-- Run from tests/workspace-ui.sh with a clean Neovim runtime.

local tinymist = require("renorm.tinymist")
local preview = require("renorm.preview")
local tmp = vim.fn.tempname()
vim.fn.mkdir(tmp, "p")

local function wait(description, predicate)
  assert(vim.wait(2000, predicate, 20), description)
end

local function settle()
  vim.wait(100, function() return false end, 10)
end

local clients, starts, stops = {}, 0, 0
local function running()
  return vim.tbl_filter(function(client) return not client:is_stopped() end, clients)
end

local function fake_start(config)
  for _, client in ipairs(running()) do
    if client.name == config.name and client.root_dir == config.root_dir then
      return client.id
    end
  end
  starts = starts + 1
  local client = { id = 9000 + starts, name = config.name, root_dir = config.root_dir }
  -- Match Neovim: is_stopped() is true as soon as shutdown starts, while the
  -- RPC transport only reports closing once the process has actually exited.
  client.rpc = { is_closing = function() return client.exited == true end }
  function client:is_stopped() return self.exited == true or self.stopping == true end
  function client:stop(force)
    stops = stops + 1
    if force then
      self.forced, self.exited = true, true
    else
      self.graceful, self.stopping, self.exited = true, true, true
    end
  end
  clients[#clients + 1] = client
  return client.id
end

local saved = {
  start = vim.lsp.start,
  get_clients = vim.lsp.get_clients,
  get_client_by_id = vim.lsp.get_client_by_id,
  requires = preview.requires_tinymist,
}
vim.lsp.enable("tinymist", false)
vim.lsp.config("tinymist", {
  cmd = { "sh" },
  filetypes = { "typst" },
  root_dir = tmp,
})
vim.lsp.start = fake_start
vim.lsp.get_clients = function(filter)
  if filter and filter.name == "tinymist" then return clients end
  return saved.get_clients(filter)
end
vim.lsp.get_client_by_id = function(id)
  for _, client in ipairs(clients) do
    if client.id == id then return client end
  end
end
vim.lsp.enable("tinymist", true)
tinymist.setup()

local function edit(name)
  local path = tmp .. "/" .. name
  vim.fn.writefile({ "= " .. name }, path)
  local buf = vim.fn.bufadd(path)
  vim.bo[buf].buflisted = true
  vim.fn.bufload(buf)
  vim.api.nvim_set_current_buf(buf)
  vim.bo[buf].filetype = "typst"
  return buf
end

local first = edit("first.typ")
wait("the first Typst buffer starts Tinymist", function() return #running() == 1 and starts == 1 end)
local client = running()[1]

local second = edit("second.typ")
assert(#running() == 1 and starts == 1, "a second buffer did not reuse the client")
vim.api.nvim_set_current_buf(first)
settle()
assert(#running() == 1, "switching buffers stopped Tinymist")

vim.api.nvim_buf_delete(second, { force = true })
settle()
assert(#running() == 1, "closing one of two Typst buffers stopped Tinymist")

vim.api.nvim_buf_delete(first, { force = true })
wait("closing the last Typst buffer stops Tinymist", function() return #running() == 0 end)
assert(client.forced == nil and stops == 1, "Tinymist did not use graceful LSP shutdown")
tinymist.cleanup()
assert(stops == 1, "duplicate cleanup sent another stop request")

local slow = { id = 8999 }
slow.rpc = { is_closing = function() return slow.exited == true end }
function slow:is_stopped() return self.exited == true or self.stopping == true end
function slow:stop(force)
  if force then
    self.exited, self.forced = true, true
  else
    self.graceful, self.stopping = true, true
  end
end
tinymist.shutdown_client(slow)
tinymist.shutdown_client(slow)
assert(slow.graceful and not slow.forced, "shutdown did not start gracefully")
assert(slow:is_stopped() and not slow.rpc.is_closing(),
  "the fake did not model a shutdown still in progress")
assert(vim.wait(1500, function() return slow.exited end), "forced shutdown fallback did not run")
assert(slow.forced, "shutdown fallback did not force a live server")
assert(client.forced == nil and stops == 1, "the fallback forced an already exited client")

local restarted = edit("restarted.typ")
wait("reopening a Typst buffer starts Tinymist again", function()
  return #running() == 1 and starts == 2
end)

local preview_active = false
preview.requires_tinymist = function() return preview_active end
preview_active = true
vim.api.nvim_buf_delete(restarted, { force = true })
settle()
assert(#running() == 1, "an active live preview released Tinymist without an editing buffer")

preview_active = false
tinymist.cleanup()
assert(#running() == 0 and stops == 2, "the last live preview did not release Tinymist")

local rapid = edit("rapid-a.typ")
local replacement = edit("rapid-b.typ")
wait("rapid replacement keeps Tinymist running", function() return #running() == 1 end)
local active = running()[1]
local starts_before = starts
vim.api.nvim_buf_delete(rapid, { force = true })
settle()
assert(#running() == 1 and starts == starts_before and running()[1] == active,
  "replacing one Typst buffer restarted Tinymist")

local closer = edit("rapid-c.typ")
local replacement_path = tmp .. "/rapid-d.typ"
vim.fn.writefile({ "= rapid-d.typ" }, replacement_path)
vim.api.nvim_buf_delete(closer, { force = true })
local next_buffer = vim.fn.bufadd(replacement_path)
vim.bo[next_buffer].buflisted = true
vim.fn.bufload(next_buffer)
vim.api.nvim_set_current_buf(next_buffer)
vim.bo[next_buffer].filetype = "typst"
settle()
assert(#running() == 1 and starts == starts_before and running()[1] == active,
  "a close/reopen race restarted Tinymist")

for _, buf in ipairs(vim.api.nvim_list_bufs()) do
  if vim.api.nvim_buf_is_valid(buf) and vim.bo[buf].filetype == "typst" then
    vim.api.nvim_buf_delete(buf, { force = true })
  end
end
wait("cleanup removes Tinymist after the final buffer", function() return #running() == 0 end)

preview.requires_tinymist = saved.requires
vim.lsp.start, vim.lsp.get_clients, vim.lsp.get_client_by_id =
  saved.start, saved.get_clients, saved.get_client_by_id
vim.lsp.enable("tinymist", false)
vim.fn.delete(tmp, "rf")
print("Tinymist editor lifetime checks passed.")
