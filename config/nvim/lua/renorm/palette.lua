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
  end

  highlights()
  local group = vim.api.nvim_create_augroup("RenormPalette", { clear = true })
  vim.api.nvim_create_autocmd("ColorScheme", { group = group, callback = highlights })
  vim.api.nvim_create_autocmd("OptionSet", { group = group, pattern = "background", callback = highlights })
end

return M
