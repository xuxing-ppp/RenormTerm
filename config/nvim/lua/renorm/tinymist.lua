local M = {}

local scheduled = false
local stopping = setmetatable({}, { __mode = "k" })

local function stopped(client)
  return client.is_stopped and client:is_stopped()
end

-- is_stopped() also reports true while graceful shutdown is still pending, so
-- the fallback must check the RPC transport to see whether the process exited.
local function exited(client)
  local rpc = client.rpc
  return rpc and rpc.is_closing and rpc.is_closing()
end

-- Neovim 0.11 treats a numeric stop() argument as "force now"; newer versions
-- treat it as a timeout. Call stop() without an argument for the graceful path
-- on both, then force only as a bounded fallback.
function M.shutdown_client(client)
  if not client or stopped(client) or stopping[client] then return end
  stopping[client] = true
  local ok = pcall(function() client:stop() end)
  if not ok then
    stopping[client] = nil
    return
  end
  vim.defer_fn(function()
    if not exited(client) then pcall(function() client:stop(true) end) end
    stopping[client] = nil
  end, 1000)
end

local function preview_required()
  local preview = package.loaded["renorm.preview"]
  return preview and preview.requires_tinymist() == true
end

local function editing_buffer()
  for _, buf in ipairs(vim.api.nvim_list_bufs()) do
    if vim.api.nvim_buf_is_valid(buf) and vim.bo[buf].buflisted
      and vim.bo[buf].buftype == "" and vim.bo[buf].filetype == "typst" then
      return true
    end
  end
  return false
end

-- vim.lsp.enable(false) stops even the client used by live preview. Defer
-- that operation until the last preview, export and sync shutdown have ended.
local disable_after_preview = false

function M.set_enabled(enabled)
  disable_after_preview = not enabled and preview_required() or false
  if not disable_after_preview then vim.lsp.enable("tinymist", enabled) end
end

-- vim.lsp.enable starts a client on FileType but does not stop it when the last
-- matching buffer closes. Keep Tinymist only while an editor buffer or a live
-- preview still needs it.
function M.cleanup()
  if preview_required() then return end
  if disable_after_preview then
    M.set_enabled(false)
    return
  end
  if editing_buffer() then return end
  for _, client in ipairs(vim.lsp.get_clients({ name = "tinymist" })) do
    M.shutdown_client(client)
  end
end

function M.setup()
  local group = vim.api.nvim_create_augroup("RenormTinymistLifecycle", { clear = true })
  vim.api.nvim_create_autocmd({ "BufDelete", "BufWipeout" }, {
    group = group,
    callback = function()
      -- Coalesce a close/replace batch before deciding whether the last one is gone.
      if scheduled then return end
      scheduled = true
      vim.schedule(function()
        scheduled = false
        M.cleanup()
      end)
    end,
  })
end

return M
