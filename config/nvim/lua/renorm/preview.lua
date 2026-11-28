local M = {}
local workspace = require("renorm.workspace")
local active, shown, watch
local sequence = 0
local group = vim.api.nvim_create_augroup("RenormPreview", { clear = true })
local lifecycle = vim.api.nvim_create_augroup("RenormPreviewLifecycle", { clear = true })
local images = { png = true, jpg = true, jpeg = true, gif = true, svg = true, webp = true, bmp = true, tiff = true }

local function extension(path)
  return vim.fn.fnamemodify(path, ":e"):lower()
end

local function kind(path)
  local ext = extension(path)
  if images[ext] then return "image" end
  if ext == "pdf" then return "pdf" end
  if ext == "typ" then return "watch" end
  if ext == "md" or ext == "markdown" then return "markdown" end
end

function M.is_media(path)
  local backend = kind(path)
  return backend == "image" or backend == "pdf"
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

local function stop_source()
  local current = active
  active = nil
  vim.api.nvim_clear_autocmds({ group = group })
  if current then
    if current.timer then current.timer:stop(); current.timer:close() end
    if current.request then current.request[1]:cancel_request(current.request[2]) end
    if current.pdf and (not shown or shown.pdf ~= current.pdf) then vim.fn.delete(current.pdf) end
  end
end

local function close()
  stop_source()
  if watch then watch:stop(); watch:close(); watch = nil end
  local previous = shown
  shown = nil
  if previous then workspace.action({ "close-pane", "--pane-id", previous.pane }) end
  vim.fn.delete(preview_dir(), "rf")
end

vim.api.nvim_create_autocmd("VimLeavePre", { group = lifecycle, callback = function()
  if active or shown then close() end
end })

local function display(current, backend, path)
  if not workspace.available() then
    local command = vim.iter({ vim.env.RENORM_ENTRY, "_view", backend, path })
      :map(function(arg) return vim.fn.shellescape(arg, true) end):join(" ")
    vim.cmd("!" .. command)
    close()
    return
  end
  local previous = shown
  local replace = previous and workspace.pane(previous.pane) ~= false and previous.pane or nil
  local opts = { cwd = current.root, direction = vim.o.columns < 105 and "down" or "right", replace = replace }
  local args = { "_view", backend, path }
  local title = "Preview · " .. vim.fn.fnamemodify(current.path, ":t")
  local pane, error_message = workspace.open(title, args, opts)
  if not pane and replace and workspace.pane(replace) == false then
    opts.replace = nil
    pane, error_message = workspace.open(title, args, opts)
  end
  if not pane then
    vim.notify(error_message, vim.log.levels.ERROR)
    return
  end
  shown = { pane = pane, key = current.key, path = current.path, pdf = backend == "watch" and path or nil }
  if previous and previous.pdf then vim.fn.delete(previous.pdf) end
  workspace.focus(pane)
  if watch then return end
  watch = vim.uv.new_timer()
  watch:start(1000, 1000, vim.schedule_wrap(function()
    if shown and workspace.pane(shown.pane) == false then
      shown = nil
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
  local target = current.pdf
  local function ready(path)
    if active ~= current then return end
    current.busy = false
    local visible = shown and shown.key == current.key
    if path and vim.fn.filereadable(path) == 1 and vim.uv.fs_rename(path, target) then
      vim.b.renorm_preview_status = ""
      if not visible then display(current, "watch", target) end
    else
      local first_failure = not visible and vim.b.renorm_preview_status ~= "Waiting for valid document"
      vim.b.renorm_preview_status = "Waiting for valid document"
      if first_failure then vim.notify("Preview waiting for a valid document", vim.log.levels.INFO) end
    end
    if current.pending then vim.schedule(function() refresh(current) end) end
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
    if active ~= current then return end
    ready(not error_message and output or nil)
  end, source_buf)
  if requested then current.request = { client, request_id } else ready(nil) end
end

function M.open(path)
  path = vim.fn.fnamemodify(path, ":p")
  local key = vim.uv.fs_realpath(path) or path
  if shown and shown.key == key then
    local focused, err = workspace.focus(shown.pane)
    if focused ~= false then
      if err then vim.notify(err, vim.log.levels.WARN) end
      return
    end
    shown = nil
    close()
  end
  if active and active.key == key then return end
  if vim.fn.filereadable(path) ~= 1 then
    vim.notify("Select a saved file to preview", vim.log.levels.WARN)
    return
  end
  local backend = kind(path)
  if backend == "markdown" then
    local buf = vim.fn.bufadd(key)
    local terminals = require("renorm.terminals")
    for _, win in ipairs(vim.fn.win_findbuf(buf)) do
      if terminals.is_main(win) and not vim.api.nvim_win_get_config(win).hide then
        vim.api.nvim_set_current_win(win)
        return
      end
    end
    vim.bo[buf].buflisted = true
    terminals.click(buf)
    return
  end
  if not backend then
    vim.notify("Preview is available for PDF, images, Typst and Markdown", vim.log.levels.INFO)
    return
  end
  stop_source()
  sequence = sequence + 1
  local current = { key = key, path = path, root = vim.fs.root(path, ".git") or vim.fs.dirname(path) }
  active = current
  if backend ~= "watch" then
    display(current, backend, path)
    if not shown or shown.key ~= key then stop_source() end
    return
  end
  current.pdf = preview_dir() .. "/view-" .. sequence .. ".pdf"
  if vim.env.RENORM_BROWSE_RESULT then
    vim.fn.mkdir(preview_dir(), "p", 448)
    local status = vim.system({ "typst", "compile", "--root", current.root, path, current.pdf },
      { cwd = current.root }):wait()
    if status.code == 0 then display(current, "watch", current.pdf) end
    if not shown then close() elseif shown.key ~= key then stop_source() end
    return
  end
  vim.fn.mkdir(M.export_dir(), "p", 448)
  current.timer = vim.uv.new_timer()
  local function schedule()
    current.timer:start(300, 0, vim.schedule_wrap(function() refresh(current) end))
  end
  vim.api.nvim_create_autocmd("BufWritePost", { group = group, pattern = "*.typ", callback = schedule })
  if not vim.g.renorm_typst_save_only then
    vim.api.nvim_create_autocmd({ "TextChanged", "TextChangedI" }, { group = group, pattern = "*.typ", callback = schedule })
  end
  schedule()
end

function M.command(path)
  if path == "" then
    path = vim.api.nvim_buf_get_name(0)
    if not kind(path) and (shown or active) then path = (shown or active).path end
  end
  M.open(path)
end

return M
