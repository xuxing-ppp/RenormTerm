local M = {}

local function notify()
  vim.notify(
    "Clipboard read unavailable\n\n"
      .. "OSC 52 clipboard reading is disabled for security and reliability.\n\n"
      .. "Use your terminal's native paste action instead:\n"
      .. "- macOS: Cmd+V\n"
      .. "- Linux: Ctrl+Shift+V\n"
      .. "- Mobile: Paste",
    vim.log.levels.WARN
  )
end

M.notify = notify

-- Multiple provider calls make up one put/register operation.
local pending = false
local notified = false
local mappings_installed = false

local function notify_pending()
  if not pending then
    return
  end
  pending = false
  if notified then
    return
  end
  notified = true
  notify()
  vim.schedule(function()
    notified = false
  end)
end

function M.paste()
  notify_pending()
  return {}
end

function M.setup_provider()
  local osc52 = require("vim.ui.clipboard.osc52")
  vim.g.clipboard = {
    name = "OSC 52",
    copy = { ["+"] = osc52.copy("+"), ["*"] = osc52.copy("*") },
    paste = {
      ["+"] = function() return M.paste() end,
      ["*"] = function() return M.paste() end,
    },
  }
end

local function setup_auto_provider()
  vim.api.nvim_create_autocmd("UIEnter", {
    once = true,
    callback = function()
      vim.defer_fn(function()
        if vim.g.clipboard ~= nil then
          return
        end
        local executable = vim.fn["provider#clipboard#Executable"]()
        if executable ~= "OSC 52" then
          return
        end
        M.setup_provider()
        M.setup_mappings()
        vim.g.loaded_clipboard_provider = nil
        vim.cmd("runtime autoload/provider/clipboard.vim")
        vim.fn["provider#clipboard#Executable"]()
      end, 200)
    end,
  })
end

function M.setup()
  if vim.env.SSH_CONNECTION then
    M.setup_provider()
    M.setup_mappings()
  else
    setup_auto_provider()
  end
end

function M.setup_mappings()
  if mappings_installed then return end
  mappings_installed = true
  local quote, system, prefix = false, false, false
  local function reset()
    quote, system, prefix = false, false, false
  end
  local function system_register()
    return vim.v.register == "+" or vim.v.register == "*"
  end
  local function clear_pending()
    local mode = vim.fn.mode()
    local keys = (mode == "v" or mode == "V" or mode == "\22") and "<Esc>gv" or "<Esc>"
    vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes(keys, true, false, true), "n", false)
  end
  vim.on_key(function(key)
    local mode = vim.fn.mode()
    if mode:sub(1, 1) == "i" or mode == "R" or mode == "c" or mode == "t" or mode == "!" then
      return
    end
    if key == '"' then
      quote, system, prefix = true, false, false
      return
    end
    if not quote then
      return
    end
    if key == "+" or key == "*" then
      system = true
      return
    end
    if system and (key == "p" or key == "P") then
      local block = system_register()
      reset()
      if block then
        notify()
        clear_pending()
        return ""
      end
      return
    end
    if system and prefix then
      if key:match("^%d$") then
        return
      end
      reset()
      return
    end
    if system and (key == "g" or key == "[" or key == "]") then
      prefix = true
      return
    end
    if system and key:match("^%d$") then
      return
    end
    reset()
  end)
  vim.api.nvim_create_autocmd({ "BufEnter", "WinEnter", "ModeChanged", "CmdlineEnter" }, {
    callback = reset,
  })
  for _, lhs in ipairs({ "<C-r>+", "<C-r>*" }) do
    vim.keymap.set("i", lhs, notify, { desc = "Block OSC 52 clipboard read" })
    vim.keymap.set("s", lhs, notify, { desc = "Block OSC 52 clipboard read" })
    vim.keymap.set("c", lhs, notify, { desc = "Block OSC 52 clipboard read" })
  end
  vim.api.nvim_create_autocmd("CmdlineEnter", {
    callback = function()
      pending = false
      notified = false
    end,
  })
  vim.api.nvim_create_autocmd("CmdlineLeave", {
    callback = function()
      if vim.v.event.cmdtype ~= ":" or vim.v.event.abort or vim.v.char ~= "\r" then
        return
      end
      if vim.fn.getcmdline():match("^%s*[%d,.$%%]*%s*put!?%s+[+*]%s*$") then
        pending = true
      end
    end,
  })
end

return M
