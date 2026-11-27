local M = {}
local workspace = require("renorm.workspace")
local active
local group = vim.api.nvim_create_augroup("RenormPreview", { clear = true })
local images = { png = true, jpg = true, jpeg = true, gif = true, svg = true, webp = true, bmp = true, tiff = true }

local function extension(path)
  return vim.fn.fnamemodify(path, ":e"):lower()
end

function M.is_media(path)
  local ext = extension(path)
  return ext == "pdf" or images[ext] == true
end

local function preview_dir()
  local base = vim.env.RENORM_CACHE or vim.fn.stdpath("cache")
  if vim.env.RENORM_WORKSPACE and vim.env.RENORM_WORKSPACE:match("^renormterm%-%x+$") then
    base = base .. "/workspaces/" .. vim.env.RENORM_WORKSPACE
  end
  return base .. "/preview/" .. vim.fn.getpid()
end

function M.export_dir()
  return preview_dir() .. "/exports"
end

local function close()
  local current = active
  active = nil
  vim.api.nvim_clear_autocmds({ group = group })
  if current then
    for _, timer in pairs({ current.timer, current.watch }) do
      if timer and not timer:is_closing() then timer:stop(); timer:close() end
    end
    if current.job then pcall(current.job.kill, current.job, 15) end
    if current.request then current.request[1]:cancel_request(current.request[2]) end
    if current.pane then workspace.action({ "close-pane", "--pane-id", current.pane }) end
  end
  vim.fn.delete(preview_dir(), "rf")
end

local function display(current, kind, path)
  if not workspace.available() then
    local command = vim.iter({ vim.env.RENORM_ENTRY, "_view", kind, path })
      :map(function(arg) return vim.fn.shellescape(arg, true) end):join(" ")
    vim.cmd("!" .. command)
    close()
    return
  end
  local pane, error_message = workspace.open("Preview · " .. vim.fn.fnamemodify(current.path, ":t"),
    { "_view", kind, path }, { cwd = current.root, narrow = vim.o.columns < 105 })
  if not pane then
    vim.notify(error_message, vim.log.levels.ERROR)
    close()
    return
  end
  current.pane = pane
  current.watch = vim.uv.new_timer()
  current.watch:start(1000, 1000, vim.schedule_wrap(function()
    if active == current and not workspace.pane(current.pane) then
      current.pane = nil
      close()
    end
  end))
end

local function refresh(current)
  if active ~= current then return end
  if current.busy then
    current.pending = true
    return
  end
  current.busy, current.pending = true, false
  local stage = preview_dir() .. "/next.pdf"
  local target = preview_dir() .. "/view.pdf"
  local function ready(path)
    if active ~= current then return end
    current.busy = false
    if path and vim.fn.filereadable(path) == 1 and vim.uv.fs_rename(path, target) then
      vim.b.renorm_preview_status = ""
      if not current.pane then display(current, "watch", target) end
    else
      local first_failure = not current.pane and vim.b.renorm_preview_status ~= "Waiting for valid document"
      vim.b.renorm_preview_status = "Waiting for valid document"
      if first_failure then vim.notify("Preview waiting for a valid document", vim.log.levels.INFO) end
    end
    if current.pending then vim.schedule(function() refresh(current) end) end
  end
  if current.ext == "md" or current.ext == "markdown" then
    current.job = vim.system({
      "pandoc", "-f", "markdown+tex_math_dollars", "--pdf-engine=typst",
      "-V", "mainfont=" .. (vim.g.renorm_markdown_font or "DejaVu Serif"),
      "--resource-path", vim.fs.dirname(current.path) .. ":" .. current.root, "-o", stage, current.path,
    }, { cwd = current.root, text = true }, vim.schedule_wrap(function(result)
      current.job = nil
      ready(result.code == 0 and stage or nil)
    end))
    return
  end
  local source_buf = vim.fn.bufadd(current.path)
  vim.fn.bufload(source_buf)
  local client = vim.lsp.get_clients({ bufnr = source_buf, name = "tinymist" })[1]
  if not client then
    current.busy = false
    if not current.waiting then
      current.waiting = true
      vim.api.nvim_create_autocmd("LspAttach", {
        buffer = source_buf, once = true, group = group,
        callback = function() vim.schedule(function() refresh(current) end) end,
      })
    end
    return
  end
  local output = M.export_dir() .. "/" .. vim.fn.fnamemodify(current.path, ":t:r") .. ".pdf"
  vim.fn.delete(output)
  local requested, request_id = client:request("workspace/executeCommand", {
    command = "tinymist.exportPdf", arguments = { current.path },
  }, function(error_message)
    current.request = nil
    if active ~= current then vim.fn.delete(output); return end
    ready(not error_message and output or nil)
  end, source_buf)
  if requested then current.request = { client, request_id } else ready(nil) end
end

function M.open(path)
  path = vim.fn.fnamemodify(path, ":p")
  if vim.fn.filereadable(path) ~= 1 then
    vim.notify("Select a saved file to preview", vim.log.levels.WARN)
    return
  end
  close()
  local ext = extension(path)
  local current = { path = path, ext = ext, root = vim.fs.root(path, ".git") or vim.fs.dirname(path) }
  active = current
  vim.api.nvim_create_autocmd("VimLeavePre", { group = group, callback = close })
  if M.is_media(path) then
    display(current, images[ext] and "image" or "pdf", path)
    return
  end
  if ext ~= "typ" and ext ~= "md" and ext ~= "markdown" then
    close()
    vim.notify("Preview is available for PDF, images, Typst and Markdown", vim.log.levels.INFO)
    return
  end
  if ext == "typ" and vim.env.RENORM_BROWSE_RESULT then
    vim.fn.mkdir(preview_dir(), "p", 448)
    local pdf = preview_dir() .. "/view.pdf"
    local status = vim.system({ "typst", "compile", "--root", current.root, path, pdf }, { cwd = current.root }):wait()
    if status.code == 0 then display(current, "watch", pdf) else close() end
    return
  end
  vim.fn.mkdir(M.export_dir(), "p", 448)
  current.timer = vim.uv.new_timer()
  local function schedule()
    current.timer:start(300, 0, vim.schedule_wrap(function() refresh(current) end))
  end
  vim.api.nvim_create_autocmd("BufWritePost", { group = group, pattern = ext == "typ" and "*.typ" or path, callback = schedule })
  if ext == "typ" and not vim.g.renorm_typst_save_only then
    vim.api.nvim_create_autocmd({ "TextChanged", "TextChangedI" }, { group = group, pattern = "*.typ", callback = schedule })
  end
  schedule()
end

function M.toggle(path)
  if active and path == "" then close() else M.open(path ~= "" and path or vim.api.nvim_buf_get_name(0)) end
end

return M
