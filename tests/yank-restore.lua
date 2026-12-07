local api = vim.api
local function fail(message)
  io.stderr:write("Yank restore check failed: " .. message .. "\n")
  vim.cmd.cquit()
end
local function check(condition, message)
  if not condition then fail(message) end
end

vim.opt.runtimepath:append(vim.fn.fnamemodify(vim.env.RENORM_TEST_YANK_LUA, ":p:h:h") .. "/config/nvim")

local copied, buf, win
local stage_setup, stage_cancel, stage_normal, stage_restored

stage_setup = function()
  vim.g.clipboard = {
    name = "test",
    copy = {
      ["+"] = function(lines) copied = table.concat(lines, "\n") end,
      ["*"] = function() end,
    },
    paste = {
      ["+"] = function() return 0 end,
      ["*"] = function() return 0 end,
    },
  }
  vim.g.loaded_clipboard_provider = nil
  vim.cmd("runtime autoload/provider/clipboard.vim")
  vim.cmd("enew")
  buf = api.nvim_get_current_buf()
  win = api.nvim_get_current_win()
  vim.fn.termopen({ "/bin/sh", "-c", "printf 'abcdef\\n'; exec cat" })
  check(vim.wait(2000, function()
    return (api.nvim_buf_get_lines(buf, 0, 1, false)[1] or "") == "abcdef"
  end), "the terminal buffer did not start")
  require("renorm.git").attach({ buf = buf, win = win })
  vim.defer_fn(stage_cancel, 50)
end

stage_cancel = function()
  vim.cmd("normal! v" .. string.char(27))
  vim.defer_fn(stage_normal, 50)
end

stage_normal = function()
  check(vim.fn.mode(1):sub(1, 1) == "n", "cancelling a selection left " .. vim.fn.mode(1))
  vim.cmd('normal! gg0v$"+y')
  vim.defer_fn(stage_restored, 100)
end

stage_restored = function()
  check(vim.trim(copied or "") == "abcdef", "the Visual yank copied " .. vim.inspect(copied))
  check(vim.fn.mode(1):sub(1, 1) == "t", "the Visual yank left " .. vim.fn.mode(1))
  print("Yank restore checks passed.")
  vim.cmd("qa!")
end

api.nvim_create_autocmd("VimEnter", { once = true, callback = function() stage_setup() end })
