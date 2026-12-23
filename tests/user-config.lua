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
check(clear.modes[1] == "n" and clear.lhs == "\27" and clear.rhs == "<cmd>nohlsearch<CR>", "Esc mapping mismatch")
check(clear.opts.silent == true and clear.opts.desc == "Clear", "mapping options mismatch")
check(vim.deep_equal(leader.modes, { "n", "x", "s" }), "v mode should expand to visual/select")
-- Built-in RenormTerm leader is Space, not the public init.lua's ignored mapleader.
check(leader.lhs == " z" and leader.opts.silent == false, "leader expansion or remap option mismatch")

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
]]
vim.g.renorm_tab_icons = true
local private_raw, eval_error = usercfg._evaluate_private("/tmp/private.lua", private_source, 200000)
check(private_raw and not eval_error, "private computation failed: " .. tostring(eval_error))
check(#private_raw == 6, "unexpected private operation count " .. #private_raw)
check(private_raw[1].line == 3 and private_raw[1].value == 2 and private_raw[2].value == 3, "loop results/lines mismatch")
check(private_raw[5].kind == "renorm" and private_raw[5].value == false, "pending private read/write mismatch")
local private_valid = {}
for _, op in ipairs(private_raw) do
  local state, value = usercfg._validate(op, true, setup())
  check(state == "ok", "valid private operation rejected: " .. tostring(value))
  private_valid[#private_valid + 1] = value
end
check(private_valid[6].lhs == " xx", "private computed mapping should expand the leader")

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
  { kind = "keymap", modes = { "n" }, lhs = "grx", rhs = "<cmd>echo user<CR>", opts = { silent = true }, line = 4 },
  { kind = "keymap", modes = { "n" }, lhs = "Qz", rhs = "<cmd>echo override<CR>", opts = {}, line = 5 },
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
vim.g.renorm_tab_icons = saved_icons
vim.g.renorm_typst_save_only = saved_typst
settings.tab_icons_override = saved_override

print("user-config unit tests passed")
