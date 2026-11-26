local M = {}
local tree, full

local fullscreen = {
  preview = false,
  layout = { box = "vertical", width = 0, height = 0, border = "none",
    { win = "input", height = 1 },
    { win = "list" },
  },
}

local function browse_exit(directory)
  if directory then
    local file = assert(io.open(vim.env.RENORM_BROWSE_RESULT, "wb"))
    file:write(directory, "\0")
    file:close()
  end
  vim.schedule(function() vim.cmd("confirm qall") end)
end

local function modified_under(paths)
  for _, buf in ipairs(vim.api.nvim_list_bufs()) do
    if vim.bo[buf].modified then
      local name = vim.api.nvim_buf_get_name(buf)
      for _, path in ipairs(paths) do
        if name == path or vim.startswith(name, path .. "/") then return name end
      end
    end
  end
end

local function can_change(picker)
  local paths = vim.tbl_map(Snacks.picker.util.path, picker:selected({ fallback = true }))
  local modified = modified_under(paths)
  if modified then
    vim.notify("Save this buffer first: " .. modified, vim.log.levels.WARN)
    return
  end
  return paths
end

local function trash(picker)
  local paths = can_change(picker)
  if not paths or #paths == 0 then return end
  local function remove()
    for _, path in ipairs(paths) do
      local result = vim.system({ "gio", "trash", "--", path }, { text = true }):wait()
      if result.code ~= 0 then
        vim.notify(vim.trim(result.stderr or "Trash unavailable"), vim.log.levels.ERROR)
      else
        Snacks.bufdelete({ file = path, force = false })
      end
    end
    picker:action("explorer_update")
  end
  if vim.fn.executable("gio") == 1 and vim.fn.confirm("Move " .. #paths .. " item(s) to trash?", "&Yes\n&No", 2) == 1 then
    remove()
  elseif vim.fn.executable("gio") == 0 then
    vim.notify("System trash is unavailable. Use D to request permanent deletion.", vim.log.levels.WARN)
  end
end

local function options(cwd, shell)
  local keys = {
    ["<CR>"] = "renorm_open",
    l = "renorm_open",
    P = "renorm_preview",
    F = "renorm_fullscreen",
    q = "renorm_close",
    ["<Esc>"] = "renorm_cancel",
    d = "renorm_trash",
    D = "renorm_delete",
    r = "renorm_rename",
    m = "renorm_move",
    o = false,
    ["<c-t>"] = false,
  }
  return {
    cwd = cwd,
    follow_file = not shell,
    diagnostics = not shell,
    git_status = not shell,
    watch = not shell,
    hidden = false,
    ignored = false,
    layout = shell and fullscreen or nil,
    win = { list = { keys = keys }, input = { keys = { ["<CR>"] = "renorm_open", ["<Esc>"] = "renorm_cancel" } } },
    actions = {
      renorm_open = function(picker, item)
        local preview = require("renorm.preview")
        if item and not item.dir and preview.is_media(item.file) then
          preview.open(item.file)
        else
          picker:action("confirm")
        end
      end,
      renorm_preview = function(_, item)
        if item and not item.dir then require("renorm.preview").open(item.file) end
      end,
      renorm_fullscreen = function(picker)
        if shell then return end
        full = not full
        picker:set_layout(full and vim.deepcopy(fullscreen) or "sidebar")
      end,
      renorm_close = function(picker)
        if shell then browse_exit(picker:cwd()) else picker:close() end
      end,
      renorm_cancel = function(picker)
        if shell then browse_exit() else picker:close() end
      end,
      renorm_trash = trash,
      renorm_delete = function(picker)
        if can_change(picker) then picker:action("explorer_del") end
      end,
      renorm_rename = function(picker)
        if can_change(picker) then picker:action("explorer_rename") end
      end,
      renorm_move = function(picker)
        if can_change(picker) then picker:action("explorer_move") end
      end,
    },
  }
end

function M.toggle(cwd)
  if tree and not tree.closed then
    if cwd ~= "" then
      tree:set_cwd(vim.fn.fnamemodify(cwd, ":p"))
      tree:find()
      tree:focus()
    else
      tree:close()
    end
    return
  end
  full = false
  tree = Snacks.explorer(options(cwd ~= "" and cwd or require("renorm.project").root(), false))
end

function M.browse(cwd)
  vim.opt.laststatus = 0
  vim.opt.showtabline = 0
  vim.opt.shadafile = "NONE"
  Snacks.explorer(options(vim.fn.fnamemodify(cwd or ".", ":p"), true))
end

function M.refresh()
  if tree and not tree.closed then tree:action("explorer_update") end
end

return M
