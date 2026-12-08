local M = {}

local scheduled = false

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

-- vim.lsp.enable starts a client on FileType but does not stop it when the last
-- matching buffer closes. Keep Tinymist only while an editor buffer or a live
-- preview still needs it.
function M.cleanup()
  if preview_required() or editing_buffer() then return end
  for _, client in ipairs(vim.lsp.get_clients({ name = "tinymist" })) do
    if not (client.is_stopped and client:is_stopped()) then
      pcall(function() client:stop(1000) end)
    end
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
