local M = {}

-- Display-width aware string fitting for tab labels. Pure functions so the
-- suffix and extension behaviour can be tested directly.
local function width(text)
  return vim.fn.strdisplaywidth(text)
end

-- Longest prefix that fits in `cells` display columns.
function M.prefix(text, cells)
  if cells <= 0 then return "" end
  local limit = vim.fn.strchars(text)
  while limit > 0 and width(vim.fn.strcharpart(text, 0, limit)) > cells do
    limit = limit - 1
  end
  return vim.fn.strcharpart(text, 0, limit)
end

-- Longest suffix that fits in `cells` display columns. Skips a trailing
-- character that is wider than the whole budget.
function M.suffix(text, cells)
  if cells <= 0 then return "" end
  local count = vim.fn.strchars(text)
  local start = count
  while start > 0 do
    local candidate = vim.fn.strcharpart(text, start - 1)
    if width(candidate) > cells then break end
    start = start - 1
  end
  return vim.fn.strcharpart(text, start)
end

local function name_parts(text)
  local stem, ext = text:match("^(.*)%.([%w]+)$")
  if stem and stem ~= "" and #ext <= 8 then return stem, "." .. ext end
end

-- File names keep their extension and are cut in the middle.
function M.file(text, room)
  if room <= 0 then return "" end
  if width(text) <= room then return text end
  local stem, suffix = name_parts(text)
  if stem then
    local rest = room - width(suffix) - 1
    if rest >= 2 then
      local head = math.max(1, math.ceil(rest * 0.6))
      local tail = rest - head
      if tail >= 1 then
        return M.prefix(stem, head) .. "…" .. M.suffix(stem, tail) .. suffix
      end
    end
  end
  local rest = room - 1
  if rest <= 0 then return "…" end
  local head = math.max(1, math.ceil(rest * 0.6))
  local tail = rest - head
  if tail < 1 then return M.prefix(text, rest) .. "…" end
  return M.prefix(text, head) .. "…" .. M.suffix(text, tail)
end

-- Terminal titles have no extension; keep the leading context.
function M.title(text, room)
  if room <= 0 then return "" end
  if width(text) <= room then return text end
  return M.prefix(text, room - 1) .. "…"
end

return M
