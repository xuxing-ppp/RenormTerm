-- Your RenormTerm Neovim configuration. Edit freely, then reopen the workspace.
-- Split this file with require("options") in lua/options.lua, or add
-- filetype overrides in after/ftplugin/python.lua. Only use code you trust.
-- RenormTerm already starts the plugin manager and owns the Space menu.

-- Edit plugins.lua to change pairs, completion, Git signs, formatting or lint.
-- Edit tools.lua to add language servers. After reopening, review downloads
-- with :EditorRestorePlugins and :EditorRestoreTools. Save lazy-lock.json in Git.

-- Display and window defaults
vim.opt.number = true
vim.opt.cursorline = true
vim.opt.signcolumn = "yes"
vim.opt.splitright = true
vim.opt.splitbelow = true
vim.opt.mouse = "a"
vim.opt.timeoutlen = 350

-- Allow arrow keys to cross lines without changing h and l.
vim.opt.whichwrap:append({ "<", ">", "[", "]" })

-- Show diagnostics without inline messages while editing.
vim.diagnostic.config({ update_in_insert = false, virtual_text = false })
vim.api.nvim_create_autocmd("LspAttach", {
  callback = function(event)
    vim.keymap.set("n", "gd", vim.lsp.buf.definition, { buffer = event.buf, desc = "Definition" })
  end,
})

-- Arrows move by screen row, including soft wraps. Keep j/k and counts native.
-- At the first or last screen row, move to the document edge.
local function vertical_edge(insert, down)
  return function()
    local native = down and "<Down>" or "<Up>"
    if vim.v.count > 0 or vim.bo.buftype ~= "" then return native end
    local win = vim.api.nvim_get_current_win()
    local cursor = vim.api.nvim_win_get_cursor(win)
    local step = native
    if vim.wo.wrap then step = (insert and "<C-o>" or "") .. (down and "gj" or "gk") end
    if not down then
      if cursor[1] > 1 then return step end
      if vim.wo.wrap then
        local row = vim.fn.screenpos(win, cursor[1], cursor[2] + 1).row
        if row ~= vim.fn.screenpos(win, 1, 1).row then return step end
      end
      return insert and "<C-Home>" or "gg0"
    end
    local last = vim.api.nvim_buf_line_count(0)
    if cursor[1] < last then return step end
    if vim.wo.wrap then
      local row = vim.fn.screenpos(win, cursor[1], cursor[2] + 1).row
      local lastrow = vim.fn.screenpos(win, last, math.max(1, #vim.fn.getline(last))).row
      if row ~= lastrow then return step end
    end
    return "<C-End>"
  end
end

local map = vim.keymap.set
map("x", "<D-c>", '"+y', { desc = "Copy to system clipboard" })
map("x", "<C-S-c>", '"+y', { desc = "Copy to system clipboard" })
for _, insert in ipairs({ false, true }) do
  map(insert and "i" or "n", "<Up>", vertical_edge(insert, false), { expr = true })
  map(insert and "i" or "n", "<Down>", vertical_edge(insert, true), { expr = true })
end
