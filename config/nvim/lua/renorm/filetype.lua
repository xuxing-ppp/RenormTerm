local M = {}

local images = { png = true, jpg = true, jpeg = true, gif = true, svg = true, webp = true,
  bmp = true, tiff = true }
local convertible = { docx = true, odt = true, rtf = true, epub = true, html = true, htm = true,
  rst = true, tex = true, org = true }
local binary = { doc = true, docm = true, dotx = true, xls = true, xlsx = true, xlsm = true,
  xlsb = true, ppt = true, pptx = true, pptm = true, odp = true, ods = true, zip = true,
  gz = true, bz2 = true, xz = true, zst = true, tar = true, rar = true, jar = true,
  ["7z"] = true, exe = true,
  dylib = true, so = true, mp3 = true, mp4 = true, mov = true }

function M.classify(path)
  local stat = vim.uv.fs_stat(path)
  if stat and stat.type ~= "file" then return "binary" end
  local ext = vim.fn.fnamemodify(path, ":e"):lower()
  if images[ext] then return "image" end
  if ext == "pdf" then return "pdf" end
  if ext == "docx" or ext == "odt" or ext == "epub" then return "document" end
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

function M.preview(path, mode)
  local kind = M.classify(path)
  if mode == "markdown" then return kind == "markdown" and kind or nil end
  if kind == "pdf" or kind == "watch" or (mode == "auto" and (kind == "image" or kind == "markdown")) then
    return kind
  end
  if (mode == "pdf" and kind == "markdown") or kind == "document"
    or (kind == "text" and convertible[vim.fn.fnamemodify(path, ":e"):lower()]) then
    return nil, "Preview unavailable: Pandoc is not installed."
  end
end

return M
