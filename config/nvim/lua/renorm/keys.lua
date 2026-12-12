local M = {}
local api = vim.api
local terminals = require("renorm.terminals")
local files = require("renorm.files")
local dialog = require("renorm.dialog")
local registry = vim.json.decode(table.concat(vim.fn.readfile(vim.env.RENORM_CONFIG .. "/../shortcuts.json"), "\n"))
local by_id = {}
local project = require("renorm.project")
local function main_file()
  return terminals.editor_window() == api.nvim_get_current_win() and vim.bo.buftype == ""
    and api.nvim_buf_get_name(0) ~= ""
end

local actions = {
  tree = function() files.toggle("") end,
  find = function() Snacks.picker.files({ cwd = project.root() }) end,
  grep = function() Snacks.picker.grep({ cwd = project.root() }) end,
  preview_pdf = function(path) require("renorm.preview").command(path, "pdf") end,
  preview_markdown = function(path) require("renorm.preview").command(path, "markdown") end,
  preview_live = function(path) require("renorm.preview").command(path, "live") end,
  preview_pin = function() require("renorm.preview").pin_command() end,
  sync_pdf = function(path) require("renorm.sync").jump(path) end,
  compile = function(path) require("renorm.compile").compile(path) end,
  preview_settings = function() require("renorm.preview_settings").pick() end,
  toggle_editor = function() require("renorm.workspace").toggle_editor() end,
  git = function() require("renorm.git").open() end,
  format = function()
    local features = require("renorm.features")
    local filetype = vim.bo.filetype
    if features.config_status() == "invalid" then
      vim.notify("Formatting is unavailable: RenormTerm configuration is invalid.",
        vim.log.levels.WARN)
      return
    end
    -- Languages without a Formatter component keep their previous LSP
    -- formatting fallback. Only a declared component can be disabled.
    if features.has_component(filetype, "formatter")
        and not features.supports_component(filetype, "formatter") then
      vim.notify("No formatter is available for this filetype.", vim.log.levels.INFO)
      return
    end
    if features.has_component(filetype, "formatter")
        and not features.component(filetype, "formatter") then
      vim.notify("Formatting is disabled for this language. Enable it in RenormTerm Manager.",
        vim.log.levels.INFO)
      return
    end
    for _, required in ipairs(features.component_requires(filetype, "formatter")) do
      if not features.component(filetype, required) then
        local label = required == "lsp" and "Language Server" or required
        vim.notify("Formatting requires the " .. label
          .. " component for this language. Enable it in RenormTerm Manager.",
          vim.log.levels.INFO)
        return
      end
    end
    require("conform").format()
  end,
  python = function() vim.cmd.VenvSelect() end,
  diagnostics = vim.diagnostic.setloclist,
  manager = function()
    if not vim.env.RENORM_ENTRY then
      vim.notify("RenormTerm Manager is unavailable outside RenormTerm", vim.log.levels.WARN)
      return
    end
    vim.fn.jobstart({ vim.env.RENORM_ENTRY, "_manager-open" }, { detach = true })
  end,
  settings = function()
    if not vim.env.RENORM_ENTRY then
      vim.notify("RenormTerm Settings is unavailable outside RenormTerm", vim.log.levels.WARN)
      return
    end
    vim.fn.jobstart({ vim.env.RENORM_ENTRY, "_settings-open" }, { detach = true })
  end,
}
local conditions = {
  format = main_file,
  python = function() return vim.bo.filetype == "python" end,
  diagnostics = main_file,
}

function M.run(id, token, path)
  if dialog.is_modal() then return end
  local entry = by_id[id]
  if not entry then return end
  require("renorm.menu").close()
  local check = conditions[id]
  if check and not check() then
    vim.notify(entry[3] .. " requires " .. entry[4], vim.log.levels.INFO)
  elseif actions[id] then
    actions[id](path)
  else
    terminals.action(id, token)
  end
end

function M.remote(input)
  local message = vim.json.decode(input)
  if not by_id[message.id] then return 0 end
  vim.schedule(function()
    local path
    if message.preview_pane then
      require("renorm.preview").pin(message.preview_pane)
      return
    end
    if message.source_pane then
      path = require("renorm.preview").source_for_pane(message.source_pane)
      if not path then
        return require("renorm.preview").notify("Preview source is unavailable.", vim.log.levels.INFO)
      end
    end
    if message.pane then
      local focused, err = require("renorm.workspace").focus(message.pane, message.from)
      if not focused then return require("renorm.preview").notify(err or "Could not focus the workspace editor",
        vim.log.levels.WARN) end
    end
    M.run(message.id, message.token, path)
  end)
  return 1
end

local function description(entry)
  return entry[3] .. (type(entry[4]) == "string" and (" · " .. entry[4]) or "")
end

local function help()
  local lines = { "Space in Normal mode  ·  Ctrl-r or optional F8 in the workspace", "" }
  for _, entry in ipairs(registry.actions) do
    local keys = vim.list_extend({ entry[1] }, type(entry[5]) == "table" and entry[5] or {})
    lines[#lines + 1] = ("%-16s %s"):format(table.concat(keys, " / "), description(entry))
  end
  vim.list_extend(lines, { "", "Space , or renorm settings opens RenormTerm Settings.", "",
    "Press Ctrl-r or F8 twice to pass it through.", "",
    "Detach keeps the workspace running. With multiple clients, use Ctrl-r or enabled F8 on your connection.",
    "In an editor split, :q and :close move its tabs. The last editor split stays open.",
    ":wq saves first. :only merges editor splits. :bd closes a file tab. :qa exits the editor.", "", "File tree" })
  vim.list_extend(lines, files.shortcut_lines())
  vim.list_extend(lines, { "", "Preview target  Tree selection, current file, or the focused preview's source",
    "Enter edits text; binary documents follow p s. P uses p s. e edits source or views raw text.",
    "p p / p m / p l choose a viewer explicitly. p j follows the source in the live PDF.",
    "c c compiles a Typst document." })
  vim.list_extend(lines, { "F in tree    Temporarily widen the sidebar", "",
    "In the Git panel, X opens the GitHub menu. Choose Publish to publish the current repository.",
    "Ctrl-\\ Ctrl-n browses a persistent terminal. i resumes input. t h shows terminal history.",
    "Native terminals browse with Esc and resume with i. t T opens a persistent terminal.",
    ":IdeTerminalRename names either type.",
    ":IdeTerminalPersistent opens a persistent terminal tab.",
    ":IdeTabIcons on|off shows or hides tab type icons (no argument toggles).",
  })
  if vim.uv.os_uname().sysname == "Darwin" then
    vim.list_extend(lines, { "", "Stop, Forget and persistent terminal close terminate owned tmux sessions.",
      "Detached processes can continue." })
  end
  lines[#lines + 1] = "q or Esc closes this help."
  local win = Snacks.win({
    title = " RenormTerm Keys ", enter = true, width = 0.92, height = 0.88, border = "rounded",
    bo = { modifiable = false, bufhidden = "wipe", filetype = "renorm_help" },
    wo = { wrap = true, linebreak = true },
    keys = { q = "close", ["<Esc>"] = "close" }, text = lines,
  })
  dialog.protect(win)
end

actions.help = help

function M.setup()
  local which = require("which-key")
  api.nvim_create_autocmd({ "LspAttach", "LspDetach" }, { callback = function(ev)
    local buf = ev.buf
    vim.schedule(function()
      local config = package.loaded["which-key.config"]
      if not config or not config.loaded or not api.nvim_buf_is_valid(buf)
        or api.nvim_get_current_buf() ~= buf then return end
      -- which-key 3aab2147 can track the sidebar buffer after it returns focus.
      -- Rebuild the focused buffer's Normal cache after which-key clears it on LSP events.
      require("which-key.buf").get({ buf = buf, mode = "n" })
    end)
  end })
  local groups = {}
  for key, label in pairs(registry.groups) do groups[#groups + 1] = { "<Space>" .. key, group = label } end
  which.add(groups)
  local featured = {}
  for _, entry in ipairs(registry.actions) do
    local id = entry[2]
    by_id[id] = entry
    if actions[id] or vim.env.RENORM_WORKSPACE then
      local run = function() M.run(id) end
      local sequences = vim.list_extend({ entry[1] }, type(entry[5]) == "table" and entry[5] or {})
      for _, seq in ipairs(sequences) do
        local lhs = "<Space>"
        for _, key in ipairs(vim.split(seq, " ", { plain = true })) do
          lhs = lhs .. (#key > 1 and "<" .. key .. ">" or key)
        end
        vim.keymap.set("n", lhs, run, { desc = description(entry), silent = true })
      end
      if vim.tbl_contains({ "find", "grep", "terminal", "help", "manager" }, id)
        or (vim.env.RENORM_WORKSPACE and (id == "switch_tab" or id == "detach")) then
        featured[#featured + 1] = { label = function() return "Space / Ctrl-r  " .. entry[1] end,
          desc = entry[3], run = run }
      end
    end
  end
  if vim.env.RENORM_WORKSPACE then
    for _, key in ipairs({ "l", "b" }) do
      featured[#featured + 1] = {
        label = function() return "Space / Ctrl-r  " .. key end,
        desc = registry.groups[key],
        run = function() which.show({ keys = "<Space>" .. key }) end,
      }
    end
  end
  api.nvim_create_user_command("IdeHelp", help, {})
  return featured
end

return M
