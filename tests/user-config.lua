-- Focused checks for the public Neovim static extractor and whitelist.
-- Run with `nvim -l` from user-config.sh.
local root = assert(vim.env.RENORM_TEST_ROOT, "RENORM_TEST_ROOT is required")
vim.opt.rtp:prepend(root .. "/config/nvim")
if vim.env.RENORM_DATA then vim.opt.rtp:append(vim.env.RENORM_DATA .. "/site") end
vim.g.mapleader = " "
vim.g.maplocalleader = "\\"

local usercfg = require("renorm.usercfg")
local function check(value, message) if not value then error(message or "assertion failed", 2) end end
local function setup()
  local result = {}
  for _, mode in ipairs({ "n", "x", "s" }) do result[mode] = {} end
  return result
end
check(usercfg._evaluate_private == nil and usercfg._apply == nil, "private user configuration API remains")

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
  local state, value = usercfg._validate(op, setup())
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

local function only_public(raw_ops, protected)
  local result, errors = {}, {}
  for _, op in ipairs(raw_ops) do
    local state, value = usercfg._validate(op, protected or setup())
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
check(usercfg._validate({ kind = "keymap", mode = "n", lhs = "<leader>z", rhs = "x" }, mode_protected) == "ok",
  "normal mode must not conflict with a visual-only protected mapping")
check(usercfg._validate({ kind = "keymap", mode = "v", lhs = "<leader>z", rhs = "x" }, mode_protected) == "invalid",
  "v mode must conflict with protected visual mapping")
local ctrl_protected = { n = {}, x = { keys("<C-S-c>") }, s = {} }
check(usercfg._validate({ kind = "keymap", mode = "x", lhs = "<C-S-c>", rhs = "x" }, ctrl_protected) == "invalid",
  "modified special key must match canonical protected mapping")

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
  local state, value = usercfg._validate(op, {}, "ftplugin")
  if state == "ok" then ft_valid[#ft_valid + 1] = value
  elseif state == "invalid" then ft_errors[#ft_errors + 1] = value
  else ft_ignored[#ft_ignored + 1] = op end
end
local ft_names = {}
for _, op in ipairs(ft_valid) do ft_names[#ft_names + 1] = op.name .. "=" .. tostring(op.value) end
check(table.concat(ft_names, ",") == "expandtab=true,tabstop=2,shiftwidth=3,softtabstop=-1",
  "unexpected filetype option extraction: " .. table.concat(ft_names, ","))
check(#ft_errors == 1 and ft_errors[1]:find("tabstop", 1, true), "invalid filetype value was not reported")
check(#ft_ignored == 2, "expected two ignored filetype declarations, got " .. #ft_ignored)

print("user-config unit tests passed")
