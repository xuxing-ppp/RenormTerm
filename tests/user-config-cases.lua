-- Runtime assertions after starting the real RenormTerm Neovim init.
-- tests/user-config.sh supplies the two user files and selects the case.
local case = assert(vim.env.RENORM_USER_CASE, "RENORM_USER_CASE is required")
local usercfg = require("renorm.usercfg")
local settings = require("renorm.settings")
local warnings = usercfg.last_warnings
local function check(value, message) if not value then error(case .. ": " .. (message or "assertion failed"), 2) end end
local function map(lhs)
  local entry = vim.fn.maparg(lhs, "n", false, true)
  return entry and next(entry) and entry or nil
end
local function contains(text, fragment)
  return type(text) == "string" and text:find(fragment, 1, true) ~= nil
end

if case == "missing" then
  check(vim.o.number == true and vim.o.cursorline == true, "built-in defaults changed without user files")
  check(vim.g.renorm_tab_icons == true, "default tab icons changed")
  check(#warnings == 0, "missing files should be silent: " .. vim.inspect(warnings))
elseif case == "layers" then
  check(vim.o.number == true, "private option did not override public")
  check(vim.o.wrap == false, "public option did not apply")
  check(vim.o.tabstop == 4, "public numeric option did not apply")
  check(vim.o.shiftwidth == 3, "private loop calculation did not apply")
  local esc, x = map("<Esc>"), map("X")
  check(esc and esc.rhs == "<cmd>nohlsearch<CR>" and esc.desc == "Public clear" and esc.silent == 1,
    "public mapping did not apply")
  check(x and x.rhs == "<cmd>echo 'private'<CR>" and x.desc == "Private X",
    "private mapping did not override public mapping")
  local effective = settings.effective()
  check(effective.tab_icons.value == false and effective.tab_icons.source == "local.lua",
    "private tab icon override did not apply: " .. vim.inspect(effective.tab_icons))
  check(settings.typst_save_only() == true and effective.typst_save_only.value == true
    and effective.typst_save_only.source == "local.lua",
    "private Typst override did not apply: " .. vim.inspect(effective.typst_save_only))
  check(#warnings == 0, "valid layers produced warnings: " .. vim.inspect(warnings))
elseif case == "warnings" then
  local public = assert(vim.env.RENORM_PUBLIC_PATH)
  local private = assert(vim.env.RENORM_PRIVATE_PATH)
  check(vim.o.number == false, "valid public setting after ignored content was lost")
  check(vim.o.wrap == false, "valid private setting was blocked by public warnings")
  check(vim.o.background == "dark", "non-whitelist background should stay at the persisted theme")
  check(vim.o.cursorline == true, "dynamic option assignment must not be extracted")
  check(vim.o.tabstop == 8, "invalid public tabstop should be skipped")
  local grx = map("grx")
  check(grx and grx.rhs == "<cmd>echo user<CR>" and grx.desc == "User grx",
    "overriding a default Neovim mapping should be allowed")
  local up, space, gd, g = map("<Up>"), map(" "), map("gd"), map("g")
  check(not (up and contains(up.rhs, "nope")), "protected <Up> mapping was overridden")
  check(not (space and contains(space.rhs, "nope")), "protected Space prefix was overridden")
  check(not (gd and contains(gd.rhs, "nope")), "protected delayed gd mapping was overridden")
  check(not (g and contains(g.rhs, "nope")), "protected delayed gd prefix was overridden")
  check(#warnings == 6, "expected six warnings, got " .. vim.inspect(warnings))
  check(warnings[1]:find(public .. ":2:", 1, true) and contains(warnings[1], "ignorecase must be a boolean"), "invalid boolean warning")
  check(warnings[2]:find(public .. ":3:", 1, true) and contains(warnings[2], "tabstop must be an integer"), "invalid number warning")
  check(warnings[3]:find(public .. ":6:", 1, true) and contains(warnings[3], "conflicts with a RenormTerm mapping"), "protected key warning")
  check(warnings[4]:find(public .. ":7:", 1, true) and contains(warnings[4], "conflicts with a RenormTerm mapping"), "prefix warning")
  check(warnings[5]:find(public .. ":8:", 1, true) and contains(warnings[5], "conflicts with a RenormTerm mapping"), "delayed mapping warning")
  check(warnings[6]:find(public .. ":9:", 1, true) and contains(warnings[6], "conflicts with a RenormTerm mapping"), "delayed prefix warning")
  check(not table.concat(warnings, "\n"):find("background", 1, true), "non-whitelist content should be silent")
  check(not table.concat(warnings, "\n"):find("cursorline", 1, true), "dynamic assignment should be silent")
  check(private and vim.fn.filereadable(private) == 1, "private fixture missing")
elseif case == "public-syntax" then
  local public = assert(vim.env.RENORM_PUBLIC_PATH)
  check(vim.o.number == true, "syntax error should discard the entire public layer")
  check(vim.o.wrap == false, "valid private layer should survive public syntax error")
  check(#warnings == 1 and warnings[1]:find(public .. ":", 1, true) and contains(warnings[1], "Lua syntax"),
    "syntax warning should identify the file: " .. vim.inspect(warnings))
  check(warnings[1]:match("init%.lua:%d+:") ~= nil, "syntax warning should include a line number")
elseif case == "private-validation" then
  local private = assert(vim.env.RENORM_PRIVATE_PATH)
  check(vim.o.number == true and vim.o.wrap == true, "invalid private layer partially applied options")
  check(vim.g.renorm_tab_icons == true and settings.tab_icons_override == false,
    "invalid private layer partially applied a RenormTerm override")
  check(map("Qx") == nil, "invalid private layer partially applied a mapping")
  check(#warnings == 1 and warnings[1]:find(private .. ":3:", 1, true)
    and contains(warnings[1], "unsupported option: background"), "private validation warning: " .. vim.inspect(warnings))
elseif case == "private-runtime" then
  local private = assert(vim.env.RENORM_PRIVATE_PATH)
  check(vim.o.number == false and vim.o.wrap == false, "public settings should remain after private rollback")
  check(vim.o.tabstop == 8, "failed private option assignment was not rolled back")
  check(vim.o.listchars == "tab:> ,trail:-,nbsp:+" and vim.o.scrolloff == 0,
    "private option rollback failed: " .. vim.inspect({ listchars = vim.o.listchars, scrolloff = vim.o.scrolloff }))
  check(vim.g.renorm_tab_icons == true and settings.tab_icons_override == false,
    "private RenormTerm icon override was not rolled back")
  check(vim.g.renorm_typst_save_only == nil, "private RenormTerm Typst override was not rolled back")
  check(map("<Esc>") == nil, "new private mapping was not rolled back")
  local grx = map("grx")
  check(grx and grx.rhs:lower() == "<cmd>echo public<cr>" and grx.desc == "Public grx",
    "private rollback did not restore the previous public mapping: " .. vim.inspect(grx))
  check(#warnings == 1 and warnings[1]:find(private .. ":8:", 1, true)
    and contains(warnings[1], "rolled back"), "private rollback warning: " .. vim.inspect(warnings))
elseif case == "private-error" then
  local private = assert(vim.env.RENORM_PRIVATE_PATH)
  check(vim.o.number == true and vim.g.renorm_tab_icons == true,
    "private execution error partially applied operations")
  check(#warnings == 1 and warnings[1]:find(private .. ":3:", 1, true)
    and contains(warnings[1], "private failed"), "private runtime warning: " .. vim.inspect(warnings))
elseif case == "private-budget" then
  local private = assert(vim.env.RENORM_PRIVATE_PATH)
  check(vim.o.number == true and settings.tab_icons_override == false,
    "private budget failure partially applied operations")
  check(#warnings == 1 and warnings[1]:find(private .. ":2:", 1, true)
    and contains(warnings[1], "instruction budget"), "private budget warning: " .. vim.inspect(warnings))
elseif case == "private-unreadable" or case == "private-syntax" or case == "public-unreadable" then
  -- Path and syntax warnings are checked below.
else
  error("unknown user-config case: " .. case)
end

if case == "private-unreadable" or case == "private-syntax" then
  local private = assert(vim.env.RENORM_PRIVATE_PATH)
  check(vim.o.number == true and vim.o.wrap == true and vim.g.renorm_tab_icons == true,
    "unusable private file changed editor state")
  check(#warnings == 1 and warnings[1]:find(private .. ":", 1, true),
    "private file warning missing its path: " .. vim.inspect(warnings))
  if case == "private-unreadable" then
    check(contains(warnings[1], "could not be read"), "unreadable private warning: " .. vim.inspect(warnings))
  else
    check(warnings[1]:find(private .. ":2:", 1, true) and contains(warnings[1], "unexpected"),
      "syntax private warning: " .. vim.inspect(warnings))
  end
elseif case == "public-unreadable" then
  local public = assert(vim.env.RENORM_PUBLIC_PATH)
  check(vim.o.wrap == false, "private layer should still apply when public is unreadable")
  check(#warnings == 1 and warnings[1]:find(public .. ": could not be read", 1, true),
    "unreadable public warning: " .. vim.inspect(warnings))
end

print("user-config integration " .. case .. " passed")
