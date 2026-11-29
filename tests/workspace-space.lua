local api = vim.api
local scenario = vim.env.RENORM_TEST_SPACE

local function eventually(description, predicate, next_step)
  local deadline = vim.uv.hrtime() + 4e9
  local function poll()
    local ok, err = xpcall(function()
      if predicate() then return next_step() end
      assert(vim.uv.hrtime() < deadline, description)
      vim.defer_fn(poll, 10)
    end, debug.traceback)
    if not ok then io.stderr:write(err, "\n"); vim.cmd.cquit() end
  end
  vim.schedule(poll)
end

local function popup()
  local view = package.loaded["which-key.view"]
  return view and view.valid()
end

local function finish()
  print("Startup Space passed (" .. scenario .. ")")
  vim.cmd.qa({ bang = true })
end

local function other_modes()
  local win = api.nvim_get_current_win()
  api.nvim_input("v ")
  eventually("Visual Space moves the selection", function()
    return api.nvim_get_mode().mode == "v" and api.nvim_win_get_cursor(win)[2] == 1
  end, function()
    api.nvim_input("<Esc>0i <Esc>")
    eventually("Insert Space inserts a space", function()
      return api.nvim_get_mode().mode == "n" and api.nvim_get_current_line():sub(1, 1) == " "
    end, function()
      local buf = api.nvim_create_buf(false, true)
      api.nvim_win_set_buf(win, buf)
      local input
      api.nvim_open_term(buf, { on_input = function(_, _, _, data) input = data end })
      vim.cmd.startinsert()
      eventually("Terminal input mode", function() return api.nvim_get_mode().mode == "t" end, function()
        api.nvim_input(" ")
        eventually("Terminal Space is passed through", function() return input == " " end, finish)
      end)
    end)
  end)
end

local function check_space()
  local win, buf = api.nvim_get_current_win(), api.nvim_get_current_buf()
  local cursor = api.nvim_win_get_cursor(win)
  assert(api.nvim_get_mode().mode == "n")
  if scenario == "split" then
    assert(vim.fn.bufwinid("second.txt") ~= -1, "second file was not restored")
  end
  if scenario == "file" or scenario == "split" then
    -- Invalidate the trigger after the sidebar opens, as a late language server would.
    api.nvim_exec_autocmds("LspAttach", { buffer = buf, data = { client_id = -1 } })
  end
  vim.schedule(function()
    -- Let which-key's queued trigger updates run before submitting the first input.
    vim.defer_fn(function()
      api.nvim_input(" ")
      eventually("first Space opens which-key", popup, function()
        assert(api.nvim_get_current_win() == win and api.nvim_get_current_buf() == buf)
        assert(vim.deep_equal(api.nvim_win_get_cursor(win), cursor), "Space moved the cursor")
        api.nvim_input("<Esc>")
        eventually("Esc closes which-key", function() return not popup() end, function()
          api.nvim_input(" ?")
          eventually("Space ? opens help", function() return vim.bo.filetype == "renorm_help" end, function()
            if scenario ~= "file" then return finish() end
            api.nvim_win_close(0, true)
            assert(api.nvim_get_current_win() == win)
            other_modes()
          end)
        end)
      end)
    end, 0)
  end)
end

api.nvim_create_autocmd("VimEnter", { once = true, callback = function()
  eventually("initial workspace ready", function()
    local restored = scenario == "file" or scenario == "split"
    local picker = Snacks.picker.get({ source = "explorer" })[1]
    return picker and picker.list.win:valid()
      and (restored and vim.fn.expand("%:t") == "restored.txt" or not restored and vim.bo.filetype == "renorm_welcome")
      and vim.fn.maparg("<Space>", "n", false, true).desc == "which-key-trigger"
  end, check_space)
end })
