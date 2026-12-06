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
  md = "markdown", markdown = "markdown", typ = "typst",
  html = "html", htm = "html", rst = "rst", tex = "latex", org = "org", rtf = "rtf", csv = "csv",
}
local pandoc_text = { html = true, htm = true, rst = true, tex = true, org = true, rtf = true, csv = true }
local format_names = {
  docx = "Word document", pptx = "PowerPoint presentation", odt = "OpenDocument text",
  epub = "EPUB book", xlsx = "Excel spreadsheet", md = "Markdown document",
  markdown = "Markdown document", typ = "Typst document", html = "HTML document",
  htm = "HTML document", rst = "reStructuredText document", tex = "LaTeX document",
  org = "Org document", rtf = "Rich Text document", csv = "CSV table",
}
local category_names = {
  image = "Image", pdf = "PDF", document = "Document", spreadsheet = "Spreadsheet",
  markdown = "Markdown", watch = "Typst", text = "Pandoc text",
}
local typst_readers = {}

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

function M.pandoc_typst()
  local path = vim.fn.exepath("pandoc")
  if path == "" then return false end
  if typst_readers[path] ~= nil then return typst_readers[path] end
  local supports = false
  local ok, job = pcall(vim.system, { path, "--list-input-formats" }, { text = true, timeout = 5000 })
  if ok and job then
    local result = job:wait()
    supports = result and result.code == 0
      and ("\n" .. (result.stdout or "") .. "\n"):find("\ntypst\n", 1, true) ~= nil
  end
  typst_readers[path] = supports
  return supports
end

local function kind_for_ext(ext)
  if images[ext] then return "image" end
  if ext == "pdf" then return "pdf" end
  if documents[ext] then return "document" end
  if spreadsheets[ext] then return "spreadsheet" end
  if ext == "typ" then return "watch" end
  if ext == "md" or ext == "markdown" then return "markdown" end
  if pandoc_text[ext] then return "text" end
end

local function backend(kind, ext, mode)
  local text = kind == "text" and pandoc_text[ext]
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
    if mode == "watch" or mode == "live" then return "watch", nil, kind end
    if mode == "pdf" then return "pdf", nil, kind end
    if mode == "markdown" then return "markdown", nil, kind end
  elseif kind == "markdown" or kind == "document" or kind == "spreadsheet" or text then
    if mode == "pdf" or mode == "markdown" then return mode, nil, kind end
  end
  return nil, "Preview unavailable for this file type.", kind
end

function M.preview(path, mode)
  local ext = vim.fn.fnamemodify(path, ":e"):lower()
  return backend(M.classify(path), ext, mode)
end

local function settings_kind(ext)
  local kind = kind_for_ext(ext)
  if not kind or kind == "image" or kind == "pdf" then return end
  return kind
end

function M.default_mode(ext)
  ext = ext:lower()
  local kind = settings_kind(ext)
  if not kind then return end
  local automatic = backend(kind, ext, "auto")
  if automatic == "watch" then return "live" end
  return automatic
end

function M.modes(ext)
  ext = ext:lower()
  local kind = settings_kind(ext)
  if not kind then return end
  local modes = { disabled = true }
  if backend(kind, ext, "pdf") then modes.pdf = true end
  if backend(kind, ext, "live") then modes.live = true end
  if backend(kind, ext, "markdown") then modes.markdown = true end
  return modes
end

function M.formats()
  local seen, result = {}, {}
  local function consider(ext)
    ext = ext:lower()
    if seen[ext] then return end
    seen[ext] = true
    local modes = M.modes(ext)
    if not modes then return end
    local kind = kind_for_ext(ext)
    result[#result + 1] = { ext = ext, kind = kind, name = format_names[ext] or category_names[kind],
      modes = modes, default = M.default_mode(ext) }
  end
  for ext in pairs(pandoc_formats) do consider(ext) end
  table.sort(result, function(a, b) return a.ext < b.ext end)
  return result
end

return M
