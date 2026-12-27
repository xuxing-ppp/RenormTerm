local case = vim.env.RENORM_CASE
local api = vim.api
local path = vim.env.XDG_CONFIG_HOME .. "/renormterm/editor/init.lua"
assert(vim.v.errmsg == "", vim.v.errmsg)
assert(vim.o.tabstop ~= 39)
if case == "maintenance" or case == "browse" then
  assert(not package.loaded["renorm.personal"] and not vim.g.project_spec_loaded)
  assert(not vim.fn.execute("messages"):find("Cannot load", 1, true))
  return
end
assert(vim.fn.exists(":IdeFiles") == 2)
if case == "unsafe" then
  assert(not vim.g.project_spec_loaded, "unsafe personal config must stop before loading project plugins")
else
  assert(vim.g.project_spec_loaded)
end
assert(vim.fn.maparg("<Space>e", "n") ~= "")
if case == "defaults" then
  assert(vim.o.number and vim.o.cursorline and vim.o.splitright and vim.o.splitbelow)
  assert(vim.diagnostic.config().virtual_text == false)
  local function pair(before, input, expected)
    api.nvim_buf_set_lines(0, 0, -1, false, { before })
    api.nvim_win_set_cursor(0, { 1, 0 })
    api.nvim_feedkeys("i" .. input .. "\027", "xt", false)
    assert(api.nvim_get_current_line() == expected, vim.inspect({ before, input, api.nvim_get_current_line() }))
  end
  pair("", "(", "()")
  pair("word", "(", "(word")
  pair("中文", "[", "[中文")
  pair("foo", "{", "{foo")
  pair("", "([{", "([{}])")
  pair("", "()", "()")
  vim.bo.filetype = "python"
  assert(vim.bo.shiftwidth ~= 39)
elseif case == "custom" then
  assert(vim.o.tabstop == 5 and vim.fn.maparg("<Up>", "n") == "")
  vim.cmd.normal("Q")
  assert(vim.g.ran)
  vim.bo.filetype = "python"
  assert(vim.bo.shiftwidth == 7, vim.bo.shiftwidth)
  local old = api.nvim_get_current_buf()
  api.nvim_buf_set_lines(old, 0, -1, false, { "unsaved" })
  local personal = require("renorm.personal")
  assert(personal.open("file") == 1)
  assert(api.nvim_buf_get_name(0) == path)
  assert(vim.bo[old].modified and api.nvim_buf_get_lines(old, 0, 1, false)[1] == "unsaved")
  api.nvim_buf_set_lines(0, 0, -1, false, { "pending" })
  assert(personal.open("file") == 1 and vim.bo.modified and api.nvim_get_current_line() == "pending")
elseif case == "empty" then
  assert(vim.fn.maparg("<Up>", "n") == "")
elseif case == "unsafe" then
  assert(vim.fn.execute("messages"):find("external write access", 1, true))
  assert(vim.o.tabstop ~= 5 and vim.fn.maparg("Q", "n") == "")
elseif case == "broken" then
  assert(vim.fn.execute("messages"):find("Cannot load " .. path, 1, true))
  assert(require("renorm.personal").open("file") == 1 and api.nvim_buf_get_name(0) == path)
else
  error("unknown case " .. case)
end
