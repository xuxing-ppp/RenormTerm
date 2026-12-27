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

local function normal_mode()
  local mode = api.nvim_get_mode().mode
  return mode == "n" or mode == "nt"
end

local function run_steps(steps)
  local function next_step()
    local step = table.remove(steps, 1)
    if step then step(next_step) end
  end
  next_step()
end

local function tree_focus()
  local files = require("renorm.files")
  local id = vim.env.RENORM_TEST_TERMINAL_ID
  local terminal_win, terminal_buf, editor_win
  local function space_e()
    api.nvim_feedkeys(api.nvim_replace_termcodes("<Space>e", true, false, true), "mx", false)
  end
  local function leave_input(done)
    if api.nvim_get_mode().mode == "t" then api.nvim_input("<C-\\><C-n>") end
    eventually("terminal left input mode", normal_mode, done)
  end
  local function open_tree(done)
    files.toggle("")
    eventually("file tree reopened", function() return files.root_window() ~= nil end, done)
  end
  local function focus_tree(done)
    files.focus()
    eventually("file tree took focus", function() return files.focused() end, done)
  end
  local function delay_tree_close_callback(done)
    local layout = Snacks.picker.get({ source = "explorer" })[1].layout
    local close = layout.close
    layout.close = function(self, opts)
      -- Let Snacks destroy its windows before the picker clears its state.
      local on_close = self.opts.on_close
      self.opts.on_close = function(closed)
        vim.defer_fn(function() on_close(closed) end, 75)
      end
      close(self, opts)
    end
    done()
  end
  local function close_tree(done)
    local win = api.nvim_get_current_win()
    api.nvim_input(" e")
    eventually("file tree windows closed", function() return not api.nvim_win_is_valid(win) end, done)
  end
  local function expect_resume(done)
    eventually("terminal resumed input after tree teardown", function()
      return api.nvim_get_current_win() == terminal_win and api.nvim_get_current_buf() == terminal_buf
        and api.nvim_get_mode().mode == "t" and not vim.b[terminal_buf].renorm_browsing
    end, done)
  end
  local function prepare_terminal(done)
    eventually("fixture file tree opened", function() return files.root_window() ~= nil end, function()
      local buf = api.nvim_create_buf(false, true)
      api.nvim_win_set_buf(0, buf)
      api.nvim_open_term(buf, {})
      vim.bo[buf].buftype = "terminal"
      vim.b[buf].renorm_client = 1
      vim.b[buf].renorm_terminal_id = id
      terminal_win, terminal_buf = api.nvim_get_current_win(), buf
      vim.cmd.startinsert()
      eventually("fixture terminal reached input mode", function()
        return api.nvim_get_mode().mode == "t"
      end, done)
    end)
  end
  local function browsing_terminal(done)
    leave_input(function()
      vim.b[terminal_buf].renorm_browsing = true
      done()
    end)
  end
  local function hide_terminal_focused(done)
    -- Give the picker an editor main window, then put input focus back on the
    -- terminal so hiding the tree takes the plain toggle path.
    vim.cmd.vnew()
    local editor = api.nvim_get_current_win()
    editor_win = editor
    files.restore({ visible = true })
    eventually("file tree opened beside the terminal", function() return files.root_window() ~= nil end, function()
      api.nvim_set_current_win(terminal_win)
      leave_input(function()
        local root = files.root_window()
        api.nvim_input(" e")
        eventually("file tree closed while its terminal stayed focused", function()
          return not api.nvim_win_is_valid(root)
        end, function()
          assert(api.nvim_get_current_win() == terminal_win and normal_mode())
          done()
        end)
      end)
    end)
  end
  local function editor_return(done)
    api.nvim_set_current_win(editor_win)
    local win, buf = api.nvim_get_current_win(), api.nvim_get_current_buf()
    space_e()
    eventually("file tree opened from editor", function() return files.root_window() ~= nil end, function()
      local tree = api.nvim_get_current_win()
      space_e()
      eventually("file tree closed back to the editor", function() return not api.nvim_win_is_valid(tree) end,
        function()
          eventually("editor focus was preserved", function()
            return api.nvim_get_current_win() == win and api.nvim_get_current_buf() == buf and normal_mode()
          end, done)
        end)
    end)
  end
  local function focus_terminal(done)
    api.nvim_set_current_win(terminal_win)
    eventually("terminal took input after focus", function()
      return api.nvim_get_mode().mode == "t"
    end, function() leave_input(done) end)
  end
  local function modal_return(done)
    open_tree(function()
      local layout = Snacks.picker.get({ source = "explorer" })[1].layout
      local close = layout.opts.on_close
      local modal
      layout.opts.on_close = function(self)
        close(self)
        local buf = api.nvim_create_buf(false, true)
        modal = api.nvim_open_win(buf, true, {
          relative = "editor", row = 1, col = 1, width = 10, height = 2, style = "minimal",
        })
      end
      focus_tree(function()
        api.nvim_input(" e")
        eventually("deferred resume ignored the modal", function() return modal ~= nil end, function()
          assert(api.nvim_get_current_win() == modal and normal_mode())
          api.nvim_win_close(modal, true)
          done()
        end)
      end)
    end)
  end
  run_steps({ prepare_terminal,
    focus_tree, close_tree, expect_resume,
    browsing_terminal, open_tree, focus_tree, delay_tree_close_callback, close_tree, expect_resume,
    hide_terminal_focused, editor_return, focus_terminal, modal_return, finish })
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
  assert(vim.fn.maparg("<Space>wd", "n", false, true).desc == "Detach · Project")
  assert(vim.fn.maparg("<Space>ws", "n") == "")
  if scenario == "fresh" then
    local welcome = table.concat(api.nvim_buf_get_lines(buf, 0, -1, false), "\n")
    assert(welcome:find("Detach  ·  Space / Prefix  w d", 1, true))
  end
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
            local help = table.concat(api.nvim_buf_get_lines(0, 0, -1, false), "\n")
            assert(help:find("w d%s+Detach · Project") and not help:find("w s%s+Stop Project"))
            assert(help:find("Settings → Workspace (4)", 1, true))
            assert(help:find("Default Ctrl+r", 1, true) and help:find("next connection", 1, true))
            if scenario == "fresh" then
              api.nvim_win_close(0, true)
              local system, notify = vim.system, vim.notify
              local notice
              vim.notify = function(message) notice = message end
              vim.system = function(args, opts, callback)
                if args[2] ~= "_manage" then return system(args, opts, callback) end
                assert(vim.deep_equal(vim.list_slice(args, 2), { "_manage", "queue-selected", "test", "", "detach" }))
                callback({ code = 1, stderr = "Use the workspace prefix then w d to detach the current client." })
              end
              api.nvim_input(" wd")
              return eventually("Shared editor recommends a client-specific prefix", function()
                return notice and notice:find("workspace prefix then w d", 1, true)
              end, function()
                vim.system, vim.notify = system, notify
                finish()
              end)
            end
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
  if scenario == "tree" then return tree_focus() end
  eventually("initial workspace ready", function()
    local restored = scenario == "file" or scenario == "split"
    local picker = Snacks.picker.get({ source = "explorer" })[1]
    return picker and picker.list.win:valid()
      and (restored and vim.fn.expand("%:t") == "restored.txt" or not restored and vim.bo.filetype == "renorm_welcome")
      and vim.fn.maparg("<Space>", "n", false, true).desc == "which-key-trigger"
  end, check_space)
end })
