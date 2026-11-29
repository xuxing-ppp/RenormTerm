local M = {}

-- Match the Zellij popup palette in both RGB and indexed-color terminals.
local colors = {
  dark = { surface = 234, text = 255, selection = 24, accent = 159, border = 153, hint = 249, danger = 224 },
  light = { surface = 255, text = 233, selection = 153, accent = 23, border = 24, hint = 241, danger = 88 },
}

local function hex(index)
  if index >= 232 then
    local level = 8 + (index - 232) * 10
    return ("#%02x%02x%02x"):format(level, level, level)
  end
  local function component(level)
    return level > 0 and 55 + level * 40 or 0
  end
  local cube = index - 16
  return ("#%02x%02x%02x"):format(
    component(math.floor(cube / 36)), component(math.floor(cube / 6) % 6), component(cube % 6)
  )
end

function M.setup()
  local function highlights()
    local p = colors[vim.o.background]
    local function set(name, fg, bg, bold)
      vim.api.nvim_set_hl(0, name, {
        fg = hex(fg), bg = bg and hex(bg), ctermfg = fg, ctermbg = bg, bold = bold,
      })
    end
    for _, prefix in ipairs({ "SnacksPicker", "SnacksPickerInput", "SnacksPickerList",
      "SnacksPickerBox", "SnacksPickerPreview", "SnacksInput", "RenormFloat" }) do
      local normal = prefix == "SnacksInput" and prefix .. "Normal" or prefix
      set(normal, p.text, p.surface)
      set(prefix .. "Border", p.border, p.surface)
      set(prefix .. "Title", p.accent, p.surface, true)
      set(prefix .. "Footer", p.hint, p.surface)
    end
    set("SnacksPickerCursorLine", p.text, p.selection)
    set("SnacksPickerListCursorLine", p.text, p.selection)
    set("SnacksPickerInputSearch", p.text)
    set("SnacksPickerPrompt", p.accent, nil, true)
    set("SnacksPickerMatch", p.accent, nil, true)
    set("SnacksPickerIdx", p.accent)
    local dark = vim.o.background == "dark"
    local tint = dark and "#203138" or "#e0eff2"
    local indexed_tint = dark and 236 or 254
    vim.api.nvim_set_hl(0, "RenormTabDrag", {
      fg = hex(p.accent), ctermfg = p.accent, bg = tint, ctermbg = indexed_tint,
    })
    vim.api.nvim_set_hl(0, "RenormTabDragIndicator", {
      fg = "#ffffff", ctermfg = 15, bg = tint, ctermbg = indexed_tint,
    })
    set("RenormTabDrop", p.accent)
    set("RenormDanger", p.danger, nil, true)
    set("RenormSplitActive", p.accent)
    set("RenormSplitInactive", dark and 239 or 250)
    set("RenormStatusActive", dark and 234 or 255, p.border, true)
    set("RenormStatusInactive", p.hint, dark and 236 or 254)
    set("RenormTreeCursorActive", dark and 234 or 255, p.border, true)
    set("RenormTreeCursorInactive", p.text, dark and 236 or 254)
  end

  highlights()
  local group = vim.api.nvim_create_augroup("RenormPalette", { clear = true })
  vim.api.nvim_create_autocmd("ColorScheme", { group = group, callback = highlights })
  vim.api.nvim_create_autocmd("OptionSet", { group = group, pattern = "background", callback = highlights })

  if not vim.env.RENORM_WORKSPACE or vim.env.RENORM_BROWSE_RESULT then return end
  local focused = true
  local focus_generation = 0
  local function update()
    local current = vim.api.nvim_get_current_win()
    local files = package.loaded["renorm.files"]
    local tree_focused = files and files.is_sidebar(current)
    local anchor = tree_focused and files.root_window() or current
    local anchor_pos = vim.api.nvim_win_get_position(anchor)
    local anchor_bottom = anchor_pos[1] + vim.api.nvim_win_get_height(anchor)
    for _, win in ipairs(vim.api.nvim_tabpage_list_wins(0)) do
      local tree = files and files.is_sidebar(win)
      if tree or vim.api.nvim_win_get_config(win).relative == "" then
        local active = focused and (win == current or (tree and tree_focused))
        local suffix = active and "Active" or "Inactive"
        -- Neovim draws a vertical separator with the left-hand window's highlights.
        local row, col = unpack(vim.api.nvim_win_get_position(win))
        local shares_separator = focused and vim.api.nvim_win_get_config(win).relative == ""
          and vim.api.nvim_win_get_config(anchor).relative == ""
          and col + vim.api.nvim_win_get_width(win) + 1 == anchor_pos[2]
          and row < anchor_bottom and row + vim.api.nvim_win_get_height(win) > anchor_pos[1]
        local overrides = {
          WinSeparator = "RenormSplit" .. ((active or shares_separator) and "Active" or "Inactive"),
          StatusLine = "RenormStatus" .. suffix,
          StatusLineNC = "RenormStatusInactive",
        }
        if tree then
          overrides.WinBar = "RenormStatus" .. suffix
          overrides.WinBarNC = overrides.WinBar
          if vim.bo[vim.api.nvim_win_get_buf(win)].filetype == "snacks_picker_list" then
            overrides.CursorLine = "RenormTreeCursor" .. suffix
          end
        end
        local mappings = vim.tbl_filter(function(entry)
          return not overrides[entry:match("^([^:]+):")]
        end, vim.split(vim.wo[win].winhighlight, ",", { trimempty = true }))
        for name, target in vim.spairs(overrides) do mappings[#mappings + 1] = name .. ":" .. target end
        local value = table.concat(mappings, ",")
        if vim.wo[win].winhighlight ~= value then vim.wo[win].winhighlight = value end
      end
    end
    vim.g.renorm_editor_focused = focused
    vim.cmd.redrawtabline()
  end
  vim.api.nvim_create_autocmd({ "VimEnter", "WinEnter", "BufWinEnter", "TabEnter", "FocusGained", "FocusLost" }, {
    group = group, callback = function(event)
      if event.event == "FocusGained" or event.event == "FocusLost" then
        focused = event.event == "FocusGained"
        focus_generation = focus_generation + 1
        local generation = focus_generation
        -- The PTY is shared across clients. Keep its indicators neutral
        -- while the clients disagree about which outer pane has focus.
        require("renorm.workspace").shared_editor_focus(function(shared)
          if generation == focus_generation then
            focused = shared
            update()
          end
        end)
      end
      update()
      if event.event == "BufWinEnter" or event.event == "WinEnter" then vim.schedule(update) end
    end,
  })
end

return M
