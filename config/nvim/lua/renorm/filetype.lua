local M = {}

local images = { png = true, jpg = true, jpeg = true, gif = true, svg = true, webp = true,
  bmp = true, tiff = true }
local documents = { docx = true, pptx = true, odt = true, epub = true }
local spreadsheets = { xlsx = true }
local binary = { doc = true, docm = true, dotx = true, xls = true, xlsm = true,
  xlsb = true, ppt = true, pptm = true, odp = true, ods = true, zip = true,
  gz = true, bz2 = true, xz = true, zst = true, tar = true, rar = true, jar = true,
  ["7z"] = true, exe = true,
  dylib = true, so = true, mp3 = true, mp4 = true, mov = true }
local pandoc_formats = {
  docx = "docx", pptx = "pptx", odt = "odt", epub = "epub", xlsx = "xlsx",
  md = "markdown", markdown = "markdown",
  html = "html", htm = "html", rst = "rst", tex = "latex", org = "org", rtf = "rtf", csv = "csv",
}
local pandoc_text = { html = true, htm = true, rst = true, tex = true, org = true, rtf = true, csv = true }

function M.classify(path)
  local stat = vim.uv.fs_stat(path)
  if stat and stat.type ~= "file" then return "binary" end
  local ext = vim.fn.fnamemodify(path, ":e"):lower()
  if images[ext] then return "image" end
  if ext == "pdf" then return "pdf" end
  if documents[ext] then return "document" end
  if spreadsheets[ext] then return "spreadsheet" end
  if binary[ext] then return "binary" end
  if not stat then return "text" end -- A new file can be edited.
  local fd = vim.uv.fs_open(path, "r", 0)
  if not fd then return "unreadable" end
  local sample = vim.uv.fs_read(fd, 8192, 0)
  vim.uv.fs_close(fd)
  if not sample then return "unreadable" end
  if sample:match("^%%PDF%-") then return "pdf" end
  local unicode_bom = sample:match("^\255\254") or sample:match("^\254\255")
  if not unicode_bom and sample:find("[%z\1-\8\11\14-\26\28-\31]") then return "binary" end
  if ext == "typ" then return "watch" end
  if ext == "md" or ext == "markdown" then return "markdown" end
  return "text"
end

function M.editable(kind)
  return kind == "text" or kind == "markdown" or kind == "watch"
end

function M.pandoc_format(path)
  return pandoc_formats[vim.fn.fnamemodify(path, ":e"):lower()]
end

function M.preview(path, mode)
  local kind = M.classify(path)
  local text = kind == "text" and pandoc_text[vim.fn.fnamemodify(path, ":e"):lower()]
  if mode == "auto" then
    if kind == "image" or kind == "pdf" or kind == "watch" or kind == "markdown" then return kind, nil, kind end
    if kind == "document" then return "pdf", nil, kind end
    if kind == "spreadsheet" or text then return "markdown", nil, kind end
    return nil, "Preview unavailable for this file type.", kind
  end
  if kind == "image" then
    -- p p is PDF Preview; images only use their automatic viewer.
    if mode == "image" then return "image", nil, kind end
  elseif kind == "pdf" then
    if mode == "pdf" then return "pdf", nil, kind end
  elseif kind == "watch" then
    if mode == "watch" or mode == "pdf" then return "watch", nil, kind end
  elseif kind == "markdown" or kind == "document" or kind == "spreadsheet" or text then
    if mode == "pdf" or mode == "markdown" then return mode, nil, kind end
  end
  return nil, "Preview unavailable for this file type.", kind
end

return M
