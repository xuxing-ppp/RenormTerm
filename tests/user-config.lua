-- Focused checks for the shared whitelist, static extractor, restricted private
-- evaluator and transaction rollback. Run with `nvim -l` from user-config.sh.
local root = assert(vim.env.RENORM_TEST_ROOT, "RENORM_TEST_ROOT is required")
vim.opt.rtp:prepend(root .. "/config/nvim")
if vim.env.RENORM_DATA then vim.opt.rtp:append(vim.env.RENORM_DATA .. "/site") end
vim.g.mapleader = " "
vim.g.maplocalleader = "\\"

local usercfg = require("renorm.usercfg")
local settings = require("renorm.settings")
local function check(value, message) if not value then error(message or "assertion failed", 2) end end
local function setup()
  local result = {}
  for _, mode in ipairs({ "n", "x", "s" }) do result[mode] = {} end
  return result
end

-- Native configuration is never executed. Only direct static declarations are
-- returned; nested or computed ones are ignored without making a best guess.
local mixed = [=[
-- vim.opt.number = false
--[[ vim.opt.wrap = true
     vim.keymap.set("n", "Q", "<cmd>echo fake<CR>")
]]
local lazy_ok, lazy = pcall(require, "lazy")
if lazy_ok then lazy.setup({ { "example/plugin" } }) end
require("a.plugin.that.must.not.be.loaded")
vim.g.mapleader = ","
local text = "vim.opt.expandtab = true"
local function hidden()
  vim.opt.cursorcolumn = true
  vim.keymap.set("n", "Q", "<cmd>echo hidden<CR>")
end
for _ = 1, 2 do vim.opt.linebreak = true end
if true then vim.opt.relativenumber = true end
do vim.opt.cursorline = false end
vim.api.nvim_create_autocmd("VimEnter", { command = "set wrap" })
vim.opt.number = true
vim.o.wrap = false
vim.opt.listchars = {
  tab = "» ",
  trail = "·",
}
vim.opt.tabstop = 2
vim.opt.tabstop = 4
vim.opt.softtabstop = -1
vim.opt.expandtab = "not-a-boolean"
vim.opt.background = "dark"
vim.opt.shiftwidth = 1 + 1
vim.cmd("set ignorecase")
vim.keymap.set("n", "<Esc>", "<cmd>nohlsearch<CR>", { silent = true, desc = "Clear" })
vim.keymap.set({"n", "v"}, "<leader>z", "<cmd>echo 1<CR>", { silent = false })
vim.keymap.set("n", "Q", function() vim.opt.number = false end)
vim.keymap.set("n", "W", "<cmd>echo 2<CR>", { silent = true, callback = function() end })
vim.keymap.set("n", "D", "<cmd>echo " .. text .. "<CR>")
vim.keymap.set("i", "jj", "<Esc>")
vim.keymap.set("n", "T", "<cmd>echo 3<CR>", { silent = "yes" })
vim.opt.background = "light"
]=]
local raw = usercfg._extract("/home/u/.config/nvim/init.lua", mixed)
local valid, invalid, ignored = {}, {}, {}
for _, op in ipairs(raw) do
  local state, value = usercfg._validate(op, false, setup())
  if state == "ok" then valid[#valid + 1] = value
  elseif state == "invalid" then invalid[#invalid + 1] = { value, op.line }
  else ignored[#ignored + 1] = op end
end
local options = {}
for _, op in ipairs(valid) do if op.kind == "option" then options[#options + 1] = op.name .. "=" .. vim.inspect(op.value) end end
check(table.concat(options, "\n") == table.concat({
  "number=true", "wrap=false", 'listchars={\n  tab = "» ",\n  trail = "·"\n}',
  "tabstop=2", "tabstop=4", "softtabstop=-1",
}, "\n"), "unexpected public option extraction: " .. table.concat(options, "\n"))
check(#valid == 8, "expected six options and two keymaps, got " .. #valid)
check(#invalid == 2, "expected two recognized invalid declarations, got " .. #invalid)
check(invalid[1][2] == 27 and invalid[1][1]:find("expandtab", 1, true), "invalid boolean was not reported")
check(invalid[2][2] == 37 and invalid[2][1]:find("silent", 1, true), "invalid mapping option was not reported")
check(#ignored == 3, "expected ignored non-whitelist declarations, got " .. #ignored)
check(not invalid[1][1]:find("background", 1, true), "non-whitelist option was warned")
check(not invalid[2][1]:find("jj", 1, true), "non-whitelist mapping mode was warned")
local clear, leader = valid[7], valid[8]
check(clear.modes[1] == "n" and clear.lhs == "<Esc>" and clear.key == "\27"
  and clear.rhs == "<cmd>nohlsearch<CR>", "Esc mapping mismatch")
check(clear.opts.silent == true and clear.opts.desc == "Clear", "mapping options mismatch")
check(vim.deep_equal(leader.modes, { "n", "x", "s" }), "v mode should expand to visual/select")
-- Built-in RenormTerm leader is Space, not the public init.lua's ignored mapleader.
check(leader.lhs == "<leader>z" and leader.key == " z"
  and leader.opts.silent == false, "leader expansion or remap option mismatch")

-- Top-level declarations of local vim shadow later references conservatively.
local shadow = [[
vim.opt.number = true
local vim = { opt = { wrap = true } }
vim.opt.relativenumber = true
vim.opt.cursorline = false
]]
local shadow_raw = usercfg._extract("/tmp/shadow.lua", shadow)
check(#shadow_raw == 1 and shadow_raw[1].name == "number", "local vim shadow was ignored")
local reassigned = [[
vim.opt.number = true
vim = {}
vim.opt.wrap = false
]]
local reassigned_raw = usercfg._extract("/tmp/reassigned.lua", reassigned)
check(#reassigned_raw == 1 and reassigned_raw[1].name == "number", "top-level reassignment of vim was ignored")
local local_function = [[
vim.opt.number = true
local function vim() end
vim.opt.wrap = false
]]
local local_function_raw = usercfg._extract("/tmp/local-function.lua", local_function)
check(#local_function_raw == 1 and local_function_raw[1].name == "number", "local function vim scope was ignored")
local global_function = [[
vim.opt.number = true
function vim.opt.helper() end
vim.opt.wrap = false
]]
local global_function_raw = usercfg._extract("/tmp/global-function.lua", global_function)
check(#global_function_raw == 1 and global_function_raw[1].name == "number", "function vim.* mutation was ignored")

-- Parse errors discard the whole public layer instead of extracting fragments.
local broken = "vim.opt.number = true\nif then\nvim.opt.wrap = false\n"
check(#usercfg._extract("/tmp/broken.lua", broken) == 0, "syntax error extracted partial settings")

-- Public whitelist validation ignores unknown names but reports bad values.
local function only_public(raw_ops, protected)
  local result, errors = {}, {}
  for _, op in ipairs(raw_ops) do
    local state, value = usercfg._validate(op, false, protected or setup())
    if state == "ok" then result[#result + 1] = value
    elseif state == "invalid" then errors[#errors + 1] = value end
  end
  return result, errors
end
local validation = [[
vim.opt.background = "dark"
vim.opt.tabstop = 0
vim.opt.tabstop = "4"
vim.opt.number = 1
vim.keymap.set("n", "<Up>", "<cmd>echo no<CR>")
vim.keymap.set("n", "<Space>", "<cmd>echo no<CR>")
vim.keymap.set("n", "<leader>qq", "<cmd>echo no<CR>")
vim.keymap.set("n", "grx", "<cmd>echo yes<CR>", { silent = true })
vim.keymap.set("n", "", "<cmd>echo no<CR>")
]]
local function keys(raw) return vim.api.nvim_replace_termcodes(raw, true, true, true) end
local protected = { n = { keys("<Up>"), keys("<leader>q") }, x = {}, s = {} }
local checked, errors = only_public(usercfg._extract("/tmp/validation.lua", validation), protected)
check(#errors == 7, "expected protected/prefix/invalid warnings, got " .. #errors .. ": " .. table.concat(errors, "; "))
check(#checked == 1 and checked[1].rhs == "<cmd>echo yes<CR>" and checked[1].lhs == "grx",
  "valid mapping should survive neighboring invalid declarations")
local mode_protected = { n = {}, x = { " z" }, s = {} }
check(usercfg._validate({ kind = "keymap", mode = "n", lhs = "<leader>z", rhs = "x" }, false, mode_protected) == "ok",
  "normal mode must not conflict with a visual-only protected mapping")
check(usercfg._validate({ kind = "keymap", mode = "v", lhs = "<leader>z", rhs = "x" }, false, mode_protected) == "invalid",
  "v mode must conflict with protected visual mapping")
local ctrl_protected = { n = {}, x = { keys("<C-S-c>") }, s = {} }
check(usercfg._validate({ kind = "keymap", mode = "x", lhs = "<C-S-c>", rhs = "x" }, false, ctrl_protected) == "invalid",
  "modified special key must match canonical protected mapping")

-- Private computation is allowed, but only the facade can be called.
local private_source = [[
local width = 2
for i = 1, 2 do
  vim.opt.shiftwidth = width + i - 1
end
vim.opt["number"] = false
vim.opt.listchars = { tab = "> ", trail = "·" }
vim.g.renorm_tab_icons = not vim.g.renorm_tab_icons
local prefix = string.rep("x", 2)
vim.keymap.set("n", "<leader>" .. prefix, "<cmd>echo " .. width .. "<CR>", { silent = true })
string.private_probe = true
table.private_probe = true
math.private_probe = true
]]
vim.g.renorm_tab_icons = true
local private_raw, eval_error = usercfg._evaluate_private("/tmp/private.lua", private_source, 200000)
check(private_raw and not eval_error, "private computation failed: " .. tostring(eval_error))
check(string.private_probe == nil and table.private_probe == nil and math.private_probe == nil,
  "private Lua mutated host libraries")
check(#private_raw == 6, "unexpected private operation count " .. #private_raw)
check(private_raw[1].line == 3 and private_raw[1].value == 2 and private_raw[2].value == 3, "loop results/lines mismatch")
check(private_raw[5].kind == "renorm" and private_raw[5].value == false, "pending private read/write mismatch")
local private_valid = {}
for _, op in ipairs(private_raw) do
  local state, value = usercfg._validate(op, true, setup())
  check(state == "ok", "valid private operation rejected: " .. tostring(value))
  private_valid[#private_valid + 1] = value
end
check(private_valid[6].lhs == "<leader>xx" and private_valid[6].key == " xx",
  "private computed mapping should expand the leader")

-- Mutable tables passed to local.lua are snapshotted when the operation is recorded.
local mutable_source = [[
local modes = { "n", "x" }
local opts = { silent = true }
vim.keymap.set(modes, "<F5>", "<cmd>echo 1<CR>", opts)
opts.silent = false
modes[2] = "v"
local chars = { tab = "> " }
vim.opt.listchars = chars
chars.tab = "xx"
]]
local mutable_ops, mutable_error = usercfg._evaluate_private("/tmp/mutable.lua", mutable_source, 200000)
check(mutable_ops and not mutable_error, "mutable private fixture failed: " .. tostring(mutable_error))
check(mutable_ops[1].opts.silent == true and mutable_ops[1].mode[2] == "x",
  "private mapping tables changed after recording")
check(mutable_ops[2].value.tab == "> ", "private option table changed after recording")

-- Special keys keep their original notation for API registration/deletion;
-- canonical bytes are only used for matching. Expression mappings default to
-- replace_keycodes like vim.keymap.set.
local special_raw = [[
vim.keymap.set("n", "<F5>", "<cmd>let g:special_hit = 'private'<CR>", { silent = true })
vim.keymap.set("n", "<C-S-c>", "<cmd>let g:special_ctrl = 1<CR>")
vim.keymap.set("n", "<F6>", "'x'", { expr = true })
vim.keymap.set("n", "<F7>", "'x'", { expr = true, replace_keycodes = false })
]]
local special_ops = {}
for _, op in ipairs(usercfg._extract("/tmp/special.lua", special_raw)) do
  local state, value = usercfg._validate(op, false, setup())
  check(state == "ok", "special key validation failed: " .. tostring(value))
  special_ops[#special_ops + 1] = value
end
local special_applied, special_error = usercfg._apply(special_ops)
check(special_applied, "special key mapping apply failed: " .. tostring(special_error))
local f5 = vim.fn.maparg("<F5>", "n", false, true)
check(f5 and f5.rhs == "<cmd>let g:special_hit = 'private'<CR>", "special key mapping not registered")
local f6 = vim.fn.maparg("<F6>", "n", false, true)
local f7 = vim.fn.maparg("<F7>", "n", false, true)
check(f6.expr == 1 and f6.replace_keycodes == 1, "expr mapping did not default replace_keycodes")
check(f7.expr == 1 and f7.replace_keycodes == 0, "explicit replace_keycodes=false was lost")
vim.g.special_hit, vim.g.special_ctrl = nil, nil
vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes("<F5>", true, false, true), "mx", false)
check(vim.g.special_hit == "private", "special key mapping did not trigger")
local ctrl = vim.fn.maparg("<C-S-c>", "n", false, true)
check(ctrl and next(ctrl) ~= nil, "modified special key mapping not registered")
vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes("<C-S-c>", true, false, true), "mx", false)
check(vim.g.special_ctrl == 1, "modified special key mapping did not trigger")
for _, lhs in ipairs({ "<F5>", "<C-S-c>", "<F6>", "<F7>" }) do
  vim.api.nvim_del_keymap("n", lhs)
end

local bad_private = {
  { "require('plugin')", "require" },
  { "vim.opt.background = 'dark'", "unsupported option" },
  { "vim.keymap.set('n', 'Q', function() end)", "right%-hand side" },
  { "vim.g.other = true", "unsupported RenormTerm setting" },
  { "vim.g.renorm_tab_icons = 1", "must be a boolean" },
  { "vim.api.nvim_command('set number')", "attempt to index" },
}
for _, case in ipairs(bad_private) do
  local ops, failure = usercfg._evaluate_private("/tmp/bad-private.lua", case[1] .. "\n", 200000)
  if not failure then
    local accepted
    for _, op in ipairs(ops) do
      local state, value = usercfg._validate(op, true, setup())
      check(state ~= "ok", "bad private declaration accepted: " .. case[1])
      if not accepted then accepted = tostring(value) end
    end
    failure = accepted
  end
  check(failure and failure:find(case[2]), "expected private error " .. case[2] .. ", got " .. tostring(failure))
end
local loop_ops, loop_error = usercfg._evaluate_private("/tmp/loop.lua", "local n = 0\nwhile true do n = n + 1 end\n", 5000)
check(not loop_ops and loop_error and loop_error:find("local.lua:2:", 1, true)
  and loop_error:find("instruction budget", 1, true), "private budget error missing location: " .. tostring(loop_error))
local nested_ops, nested_error = usercfg._evaluate_private(
  "/tmp/nested.lua", "local function spin()\n  while true do end\nend\nspin()\n", 5000)
check(not nested_ops and nested_error and nested_error:find("local.lua:", 1, true)
  and nested_error:find("instruction budget", 1, true), "nested function loop was not budgeted: " .. tostring(nested_error))
local previous_hook = function() end
debug.sethook(previous_hook, "l", 0)
local hooked_ops, hooked_error = usercfg._evaluate_private("/tmp/hook.lua", "vim.opt.number = false\n", 200000)
local restored_hook, restored_mask, restored_count = debug.gethook()
debug.sethook()
check(hooked_ops and not hooked_error, "evaluation with an existing debug hook failed")
check(restored_hook == previous_hook and restored_mask == "l" and restored_count == 0,
  "previous debug hook was not restored")

-- Actual application is transactional. A late Neovim error rolls back every
-- option, mapping and RenormTerm override from that layer, including a mapping
-- that previously overrode a default Neovim mapping.
local saved_icons = vim.g.renorm_tab_icons
local saved_typst = vim.g.renorm_typst_save_only
local saved_override = settings.tab_icons_override
local saved_number = vim.o.number
local saved_tabstop = vim.o.tabstop
local prior_grx = vim.fn.maparg("grx", "n", false, true)
check(prior_grx and (prior_grx.callback or prior_grx.rhs), "default grx mapping fixture is missing")
vim.keymap.set("n", "Qz", "'x'", {
  expr = true, silent = true, nowait = true, remap = true, script = true, desc = "Prior attributes",
})
local prior_qz = vim.fn.maparg("Qz", "n", false, true)
vim.g.renorm_tab_icons = true
settings.tab_icons_override = false
local changed, apply_error, failed_op = usercfg._apply({
  { kind = "option", name = "number", value = not saved_number, line = 1 },
  { kind = "renorm", name = "renorm_tab_icons", value = false, line = 2 },
  { kind = "renorm", name = "renorm_typst_save_only", value = true, line = 3 },
  { kind = "keymap", modes = { "n" }, lhs = "grx", key = keys("grx"), rhs = "<cmd>echo user<CR>", opts = { silent = true }, line = 4 },
  { kind = "keymap", modes = { "n" }, lhs = "Qz", key = keys("Qz"), rhs = "<cmd>echo override<CR>", opts = {}, line = 5 },
  { kind = "option", name = "tabstop", value = 100000, line = 6 },
})
check(not changed and apply_error and failed_op and failed_op.line == 6, "late apply failure was not reported at its operation")
check(vim.o.number == saved_number, "option rollback failed")
check(vim.o.tabstop == saved_tabstop, "failed option changed tabstop")
check(vim.g.renorm_tab_icons == true and settings.tab_icons_override == false, "RenormTerm icons override rollback failed")
check(vim.g.renorm_typst_save_only == saved_typst, "RenormTerm Typst override rollback failed")
local restored_grx = vim.fn.maparg("grx", "n", false, true)
check(restored_grx.rhs == prior_grx.rhs and (restored_grx.callback ~= nil) == (prior_grx.callback ~= nil),
  "previous callback mapping was not restored after rollback")
local restored_qz = vim.fn.maparg("Qz", "n", false, true)
for _, field in ipairs({ "rhs", "expr", "noremap", "silent", "nowait", "script", "desc", "replace_keycodes" }) do
  check(restored_qz[field] == prior_qz[field], "mapping attribute was not restored: " .. field)
end
-- Rollback preserves both global and local option values, including
-- global-local inheritance.
local function option_scopes(name)
  return vim.api.nvim_get_option_value(name, { scope = "global" }),
    vim.api.nvim_get_option_value(name, { scope = "local" })
end
local saved_scroll_global, saved_scroll_local = option_scopes("scrolloff")
local saved_tab_global, saved_tab_local = option_scopes("tabstop")
local saved_list_global, saved_list_local = option_scopes("listchars")
vim.api.nvim_set_option_value("scrolloff", 4, { scope = "global" })
vim.api.nvim_set_option_value("scrolloff", -1, { scope = "local" })
vim.keymap.set("n", "<C-S-c>", "<cmd>let g:ctrl_prior = 1<CR>")
local special_rollback_changed = usercfg._apply({
  { kind = "keymap", modes = { "n" }, lhs = "<F8>", key = keys("<F8>"),
    rhs = "<cmd>echo new<CR>", opts = {}, line = 1 },
  { kind = "keymap", modes = { "n" }, lhs = "<C-S-c>", key = keys("<C-S-c>"),
    rhs = "<cmd>echo override<CR>", opts = {}, line = 2 },
  { kind = "option", name = "tabstop", value = 100000, line = 3 },
})
check(not special_rollback_changed, "special key rollback fixture should fail")
check(not next(vim.fn.maparg("<F8>", "n", false, true)), "special key mapping was not deleted on rollback")
local restored_ctrl = vim.fn.maparg("<C-S-c>", "n", false, true)
check(restored_ctrl.rhs and restored_ctrl.rhs:lower() == "<cmd>let g:ctrl_prior = 1<cr>",
  "special key mapping was not restored on rollback")
vim.g.ctrl_prior = nil
vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes("<C-S-c>", true, false, true), "mx", false)
check(vim.g.ctrl_prior == 1, "restored special key mapping did not trigger")
vim.api.nvim_del_keymap("n", "<C-S-c>")
local inherited_changed = usercfg._apply({
  { kind = "option", name = "scrolloff", value = 2, line = 1 },
  { kind = "option", name = "tabstop", value = 100000, line = 2 },
})
check(not inherited_changed)
local scroll_global, scroll_local = option_scopes("scrolloff")
check(scroll_global == 4 and scroll_local == -1 and vim.wo.scrolloff == 4,
  "rollback lost global-local inheritance state")
vim.api.nvim_set_option_value("scrolloff", 6, { scope = "local" })
local explicit_changed = usercfg._apply({
  { kind = "option", name = "scrolloff", value = 2, line = 1 },
  { kind = "option", name = "tabstop", value = 100000, line = 2 },
})
check(not explicit_changed)
scroll_global, scroll_local = option_scopes("scrolloff")
check(scroll_global == 4 and scroll_local == 6 and vim.wo.scrolloff == 6,
  "rollback lost distinct global/local values")
vim.api.nvim_set_option_value("tabstop", 3, { scope = "global" })
vim.api.nvim_set_option_value("tabstop", 5, { scope = "local" })
local buffer_changed = usercfg._apply({
  { kind = "option", name = "tabstop", value = 7, line = 1 },
  { kind = "option", name = "listchars", value = "tab:a", line = 2 },
})
check(not buffer_changed)
local tab_global, tab_local = option_scopes("tabstop")
check(tab_global == 3 and tab_local == 5, "rollback lost buffer-local/global tabstop values")
vim.api.nvim_set_option_value("listchars", "tab:>>", { scope = "global" })
vim.api.nvim_set_option_value("listchars", "", { scope = "local" })
local list_changed = usercfg._apply({
  { kind = "option", name = "listchars", value = "tab:.. ", line = 1 },
  { kind = "option", name = "tabstop", value = 100000, line = 2 },
})
check(not list_changed)
local list_global, list_local = option_scopes("listchars")
check(list_global == "tab:>>" and list_local == "", "rollback lost listchars inheritance state")
vim.api.nvim_set_option_value("scrolloff", saved_scroll_global, { scope = "global" })
vim.api.nvim_set_option_value("scrolloff", saved_scroll_local, { scope = "local" })
vim.api.nvim_set_option_value("tabstop", saved_tab_global, { scope = "global" })
vim.api.nvim_set_option_value("tabstop", saved_tab_local, { scope = "local" })
vim.api.nvim_set_option_value("listchars", saved_list_global, { scope = "global" })
vim.api.nvim_set_option_value("listchars", saved_list_local, { scope = "local" })
vim.g.renorm_tab_icons = saved_icons
vim.g.renorm_typst_save_only = saved_typst
settings.tab_icons_override = saved_override

-- Filetype context reuses the same extractor, validator and transaction with
-- only the four buffer-local options and local-scope application.
local ft_public = [[
vim.opt_local.expandtab = true
vim.bo.tabstop = 2
vim.opt_local.shiftwidth = 3
vim.bo.softtabstop = -1
vim.bo.tabstop = 0
vim.opt_local.number = false
vim.opt_local.listchars = "tab:> "
vim.opt.tabstop = 7
vim.keymap.set("n", "Q", "x")
local width = 4
vim.bo.shiftwidth = width
if true then vim.bo.expandtab = false end
]]
local ft_valid, ft_errors, ft_ignored = {}, {}, {}
for _, op in ipairs(usercfg._extract("/tmp/ft.lua", ft_public, "ftplugin")) do
  local state, value = usercfg._validate(op, false, {}, "ftplugin")
  if state == "ok" then ft_valid[#ft_valid + 1] = value
  elseif state == "invalid" then ft_errors[#ft_errors + 1] = value
  else ft_ignored[#ft_ignored + 1] = op end
end
local ft_names = {}
for _, op in ipairs(ft_valid) do ft_names[#ft_names + 1] = op.name .. "=" .. tostring(op.value) end
check(table.concat(ft_names, ",") == "expandtab=true,tabstop=2,shiftwidth=3,softtabstop=-1",
  "unexpected filetype option extraction: " .. table.concat(ft_names, ","))
check(#ft_errors == 1 and ft_errors[1]:find("tabstop", 1, true), "invalid filetype value was not reported")
check(#ft_ignored == 2, "window/global whitelist options should be ignored in filetype context")

local ft_buf = vim.api.nvim_create_buf(true, false)
local ft_private = [[
local width = vim.bo.tabstop
vim.opt_local.expandtab = false
for i = 1, 2 do
  vim.bo.shiftwidth = width + i
end
vim.opt_local.softtabstop = 2
string.ft_probe = true
]]
local ft_private_raw, ft_private_error = usercfg._evaluate_private(
  "/tmp/ft-private.lua", ft_private, 200000, "ftplugin", ft_buf)
check(ft_private_raw and not ft_private_error, "filetype private evaluation failed: " .. tostring(ft_private_error))
check(#ft_private_raw == 4 and ft_private_raw[1].line == 2 and ft_private_raw[1].value == false
  and ft_private_raw[2].value == 9 and ft_private_raw[3].value == 10 and ft_private_raw[3].line == 4
  and ft_private_raw[4].value == 2 and ft_private_raw[4].line == 6,
  "filetype private computation or line numbers changed")
check(string.ft_probe == nil, "filetype private script mutated host string library")
local ft_private_valid = {}
for _, op in ipairs(ft_private_raw) do
  local state, value = usercfg._validate(op, true, {}, "ftplugin")
  check(state == "ok", "valid filetype private operation rejected: " .. tostring(value))
  ft_private_valid[#ft_private_valid + 1] = value
end
check(usercfg._validate({ kind = "option", name = "number", value = false, line = 1 }, true, {}, "ftplugin") == "invalid",
  "window-local option accepted in strict filetype context")
check(usercfg._validate({ kind = "keymap", mode = "n", lhs = "Q", rhs = "x" }, true, {}, "ftplugin") == "invalid",
  "keymap accepted in strict filetype context")
for _, unsupported in ipairs({ "vim.keymap.set('n', 'Q', 'x')", "vim.g.renorm_tab_icons = true", "vim.opt.tabstop = 2" }) do
  local ops, failure = usercfg._evaluate_private("/tmp/ft-bad.lua", unsupported .. "\n", 200000, "ftplugin", ft_buf)
  check(not ops and failure, "filetype private script reached unsupported API: " .. unsupported)
end

local ft_global_before = {
  tabstop = vim.api.nvim_get_option_value("tabstop", { scope = "global" }),
  expandtab = vim.api.nvim_get_option_value("expandtab", { scope = "global" }),
}
vim.api.nvim_set_option_value("tabstop", 6, { buf = ft_buf, scope = "local" })
vim.api.nvim_set_option_value("expandtab", true, { buf = ft_buf, scope = "local" })
local ft_changed, ft_apply_error, ft_failed = usercfg._apply({
  { kind = "option", name = "tabstop", value = 2, line = 1 },
  { kind = "option", name = "expandtab", value = false, line = 2 },
  { kind = "option", name = "tabstop", value = 100000, line = 3 },
}, { buffer = ft_buf })
check(not ft_changed and ft_apply_error and ft_failed and ft_failed.line == 3, "filetype apply failure was not reported")
check(vim.api.nvim_get_option_value("tabstop", { buf = ft_buf, scope = "local" }) == 6
  and vim.api.nvim_get_option_value("expandtab", { buf = ft_buf, scope = "local" }) == true,
  "filetype rollback did not restore buffer-local values")
check(vim.api.nvim_get_option_value("tabstop", { scope = "global" }) == ft_global_before.tabstop
  and vim.api.nvim_get_option_value("expandtab", { scope = "global" }) == ft_global_before.expandtab,
  "filetype transaction changed global option values")
local ft_applied = usercfg._apply(ft_private_valid, { buffer = ft_buf })
check(ft_applied and vim.api.nvim_get_option_value("tabstop", { buf = ft_buf, scope = "local" }) == 6
  and vim.api.nvim_get_option_value("shiftwidth", { buf = ft_buf, scope = "local" }) == 10
  and vim.api.nvim_get_option_value("softtabstop", { buf = ft_buf, scope = "local" }) == 2
  and vim.api.nvim_get_option_value("expandtab", { buf = ft_buf, scope = "local" }) == false,
  "filetype private options did not apply buffer-locally")
vim.api.nvim_buf_delete(ft_buf, { force = true })

print("user-config unit tests passed")
