-- Runtime assertions after starting the real RenormTerm Neovim init.
-- tests/user-config.sh supplies the two user files and selects the case.
local case = assert(vim.env.RENORM_USER_CASE, "RENORM_USER_CASE is required")
local api = vim.api
local usercfg = require("renorm.usercfg")
local settings = require("renorm.settings")
local warnings = usercfg.last_warnings
local function check(value, message) if not value then error(case .. ": " .. (message or "assertion failed"), 2) end end
local function localopt(name, buf)
  return api.nvim_get_option_value(name, { buf = buf or api.nvim_get_current_buf(), scope = "local" })
end
local function globalopt(name)
  return api.nvim_get_option_value(name, { scope = "global" })
end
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
elseif case == "ft-layers" then
  local public_ft = assert(vim.env.RENORM_PUBLIC_FT_DIR)
  local buf = api.nvim_get_current_buf()
  check(vim.bo[buf].filetype == "python", "direct startup file did not receive its native Python filetype")
  local native_index, indent_index, user_index
  for index, autocmd in ipairs(api.nvim_get_autocmds({ event = "FileType" })) do
    if autocmd.command and autocmd.command:find("LoadFTPlugin", 1, true) then native_index = index
    elseif autocmd.command and autocmd.command:find("LoadIndent", 1, true) then indent_index = index
    elseif autocmd.desc == "Apply RenormTerm whitelisted after/ftplugin settings" then user_index = index end
  end
  check(native_index and indent_index and user_index and native_index < user_index and indent_index < user_index,
    "filetype callback is not registered after native ftplugin and indent autocommands")
  check(vim.bo[buf].commentstring:find("#", 1, true) ~= nil and vim.bo[buf].indentexpr ~= "",
    "native Python ftplugin or indent initialization did not run")
  check(localopt("expandtab", buf) == true and localopt("tabstop", buf) == 3
    and localopt("shiftwidth", buf) == 5 and localopt("softtabstop", buf) == 2,
    "layered buffer-local values are wrong: " .. vim.inspect({
      expandtab = localopt("expandtab", buf), tabstop = localopt("tabstop", buf),
      shiftwidth = localopt("shiftwidth", buf), softtabstop = localopt("softtabstop", buf),
    }))
  check(globalopt("tabstop") == 8 and globalopt("expandtab") == false
    and globalopt("shiftwidth") == 8 and globalopt("softtabstop") == 0,
    "filetype settings leaked into global defaults")
  check(vim.o.number == true and vim.wo.number == true and vim.wo.listchars == "tab:> ,trail:-,nbsp:+",
    "window/global whitelist options were applied by after/ftplugin")
  local ft_warnings = usercfg.last_ft_warnings
  check(#ft_warnings == 1 and ft_warnings[1]:find(public_ft .. "/python.lua:4:", 1, true)
    and ft_warnings[1]:find("softtabstop must be an integer", 1, true),
    "public after/ftplugin warning mismatch: " .. vim.inspect(ft_warnings))
  local undo = vim.b[buf].undo_ftplugin
  check(type(undo) == "string" and undo:find("setlocal expandtab< tabstop< shiftwidth< softtabstop<", 1, true),
    "filetype undo command missing: " .. vim.inspect(undo))
  check(undo:find("setlocal comments<", 1, true) ~= nil, "native Python undo_ftplugin was overwritten")
  api.nvim_set_option_value("tabstop", 7, { buf = buf, scope = "local" })
  vim.cmd("vsplit")
  vim.cmd("wincmd w")
  vim.cmd("wincmd p")
  vim.cmd("only")
  check(localopt("tabstop", buf) == 7, "buffer/window switching reapplied filetype configuration")
  vim.cmd("setfiletype text")
  for _, name in ipairs({ "expandtab", "tabstop", "shiftwidth", "softtabstop" }) do
    check(localopt(name, buf) == globalopt(name), "old filetype value was not undone: " .. name)
  end
  vim.cmd("setfiletype python")
  check(localopt("expandtab", buf) == true and localopt("tabstop", buf) == 3
    and localopt("shiftwidth", buf) == 5 and localopt("softtabstop", buf) == 2,
    "changing back to Python did not reapply native and user configuration")
  check(type(vim.b[buf].undo_ftplugin) == "string", "new Python filetype undo was not recorded")
elseif case == "ft-rollback" then
  local private_ft = assert(vim.env.RENORM_PRIVATE_FT_DIR)
  local buf = api.nvim_get_current_buf()
  local original = {
    tabstop = localopt("tabstop", buf), shiftwidth = localopt("shiftwidth", buf),
    softtabstop = localopt("softtabstop", buf), expandtab = localopt("expandtab", buf),
  }
  local global_tabstop, global_shiftwidth = globalopt("tabstop"), globalopt("shiftwidth")
  local set_value = api.nvim_set_option_value
  local injected = false
  api.nvim_set_option_value = function(name, value, opts)
    if name == "softtabstop" and not injected then
      injected = true
      error("injected filetype apply failure")
    end
    return set_value(name, value, opts)
  end
  local ok, batch = pcall(usercfg.apply_ftplugin, buf, "rollbacktest")
  api.nvim_set_option_value = set_value
  check(ok and injected, "filetype application failure could not be injected: " .. tostring(batch))
  check(localopt("tabstop", buf) == 5 and localopt("shiftwidth", buf) == 5,
    "private failure did not retain the applied public layer")
  check(localopt("softtabstop", buf) == original.softtabstop
    and localopt("expandtab", buf) == original.expandtab,
    "private failure did not roll back earlier private options")
  check(globalopt("tabstop") == global_tabstop and globalopt("shiftwidth") == global_shiftwidth,
    "rollback changed global defaults")
  check(#batch == 1 and batch[1]:find(private_ft .. "/rollbacktest.lua:3:", 1, true)
    and batch[1]:find("rolled back", 1, true),
    "filetype rollback warning mismatch: " .. vim.inspect(batch))
  local undo = vim.b[buf].undo_ftplugin
  check(type(undo) == "string" and undo:find("setlocal tabstop< shiftwidth<", 1, true)
    and not undo:find("softtabstop<", 1, true), "undo recorded an uncommitted private option: " .. vim.inspect(undo))
elseif case == "ft-private-isolation" then
  local private_ft = assert(vim.env.RENORM_PRIVATE_FT_DIR)
  local buf = api.nvim_get_current_buf()
  local native_expandtab = localopt("expandtab", buf)
  vim.cmd("setfiletype privtest")
  check(localopt("tabstop", buf) == 6, "valid public filetype option was lost after private failure")
  check(localopt("expandtab", buf) == native_expandtab, "private filetype execution partially applied")
  check(map("Qx") == nil, "private filetype mapping was applied")
  local ft_warnings = usercfg.last_ft_warnings
  check(#ft_warnings == 1 and ft_warnings[1]:find(private_ft .. "/privtest.lua:3:", 1, true)
    and ft_warnings[1]:find("keymap", 1, true), "private filetype isolation warning mismatch: " .. vim.inspect(ft_warnings))
  local undo = vim.b[buf].undo_ftplugin
  check(type(undo) == "string" and undo == "setlocal tabstop<", "private failure left a filetype undo entry: " .. vim.inspect(undo))
elseif case == "ft-public-syntax" then
  local public_ft = assert(vim.env.RENORM_PUBLIC_FT_DIR)
  local buf = api.nvim_get_current_buf()
  vim.cmd("setfiletype syntaxft")
  check(localopt("tabstop", buf) == 3 and localopt("expandtab", buf) == true,
    "syntax-broken public filetype file should not block valid private settings")
  local ft_warning = usercfg.last_ft_warnings[1]
  check(#usercfg.last_ft_warnings == 1
    and ft_warning:find(public_ft .. "/syntaxft.lua:2:", 1, true) ~= nil
    and ft_warning:find("Lua syntax", 1, true) ~= nil,
    "public filetype syntax warning mismatch: " .. vim.inspect(usercfg.last_ft_warnings))
elseif case == "ft-dotted" then
  local buf = api.nvim_get_current_buf()
  vim.cmd("setfiletype alpha.beta")
  check(localopt("tabstop", buf) == 4 and localopt("shiftwidth", buf) == 4
    and localopt("expandtab", buf) == true and localopt("softtabstop", buf) == 5,
    "dotted filetype component order is wrong: " .. vim.inspect({
      tabstop = localopt("tabstop", buf), shiftwidth = localopt("shiftwidth", buf),
      expandtab = localopt("expandtab", buf), softtabstop = localopt("softtabstop", buf),
    }))
  check(#usercfg.last_ft_warnings == 0, "valid dotted filetype produced warnings: " .. vim.inspect(usercfg.last_ft_warnings))
  local undo = vim.b[buf].undo_ftplugin
  check(undo == "setlocal tabstop< shiftwidth< expandtab< softtabstop<",
    "dotted filetype undo order mismatch: " .. vim.inspect(undo))
  check(#usercfg.apply_ftplugin(buf, "../alpha") == 0 and localopt("tabstop", buf) == 4,
    "unsafe filetype name was not ignored")
elseif case == "ft-enew" then
  vim.cmd("enew")
  local buf = api.nvim_get_current_buf()
  check(api.nvim_buf_get_name(buf) == "" and vim.bo[buf].buflisted and vim.bo[buf].buftype == ""
    and not vim.bo[buf].modified, "enew did not create an unnamed pristine editable buffer")
  check(require("renorm.terminals").file_buffer(buf) == false,
    "terminals.file_buffer public classification changed")
  vim.cmd("set filetype=python")
  check(vim.bo[buf].filetype == "python", "set filetype did not trigger for enew buffer")
  check(localopt("expandtab", buf) == true and localopt("tabstop", buf) == 2
    and localopt("shiftwidth", buf) == 3,
    "unnamed enew buffer did not receive layered filetype settings: " .. vim.inspect({
      expandtab = localopt("expandtab", buf), tabstop = localopt("tabstop", buf),
      shiftwidth = localopt("shiftwidth", buf),
    }))
  check(#usercfg.last_ft_warnings == 0, "valid enew filetype produced warnings")
  local enew_undo = vim.b[buf].undo_ftplugin
  local enew_command = "setlocal expandtab< tabstop< shiftwidth<"
  local first = type(enew_undo) == "string" and enew_undo:find(enew_command, 1, true) or nil
  check(first ~= nil and enew_undo:find(enew_command, first + 1, true) == nil
    and enew_undo:sub(-#enew_command) == enew_command,
    "unnamed enew filetype undo mismatch: " .. vim.inspect(enew_undo))
elseif case == "ft-internal" then
  local buf = api.nvim_get_current_buf()
  check(localopt("tabstop", buf) == 7, "ordinary file type did not receive its private setting")
  for _, other in ipairs(api.nvim_list_bufs()) do
    if other ~= buf and api.nvim_buf_is_valid(other) then
      local recorded = vim.b[other].undo_ftplugin
      check(localopt("tabstop", other) ~= 37 and not (type(recorded) == "string"
        and recorded:find("setlocal tabstop<", 1, true)), "initialization applied configuration to an internal buffer")
    end
  end
  local function internal(filetype, listed, buftype, terminal)
    local other = api.nvim_create_buf(listed, true)
    if listed then api.nvim_buf_set_name(other, "renorm-review://" .. filetype .. "-" .. buftype) end
    if buftype ~= "" then vim.bo[other].buftype = buftype end
    if terminal then vim.b[other].renorm_terminal_id = "review-terminal" end
    if filetype == "renorm_welcome" then vim.b[other].snacks_main = true end
    vim.bo[other].filetype = filetype
    local value = localopt("tabstop", other)
    local recorded = vim.b[other].undo_ftplugin
    pcall(api.nvim_buf_delete, other, { force = true })
    return value, recorded
  end
  for _, item in ipairs({
    { "renorm_welcome", true, "nofile", false },
    { "renorm_welcome", true, "", false },
    { "renorm_context_menu", true, "nofile", false },
    { "renorm_help", true, "nofile", false },
    { "snacks_picker_list", false, "nofile", false },
    { "markdown", false, "", false },
    { "terminal", true, "", true },
  }) do
    local value, recorded = internal(item[1], item[2], item[3], item[4])
    check(value ~= 37 and not (type(recorded) == "string"
      and recorded:find("setlocal tabstop<", 1, true)), "internal buffer was treated as an edit buffer: " .. vim.inspect(item))
  end
  vim.cmd("enew")
  local job = vim.fn.jobstart({ "/bin/cat" }, { term = true })
  check(job > 0, "terminal fixture did not start")
  local terminal_buf
  for _, other in ipairs(api.nvim_list_bufs()) do
    if vim.bo[other].buftype == "terminal" then terminal_buf = other end
  end
  check(terminal_buf ~= nil, "terminal fixture buffer is missing")
  vim.bo[terminal_buf].filetype = "terminal"
  local terminal_undo = vim.b[terminal_buf].undo_ftplugin
  check(localopt("tabstop", terminal_buf) ~= 37 and not (type(terminal_undo) == "string"
    and terminal_undo:find("setlocal tabstop<", 1, true)), "terminal buffer was treated as an edit buffer")
  pcall(vim.fn.jobstop, job)
  pcall(api.nvim_buf_delete, terminal_buf, { force = true })
  local welcome = require("renorm.welcome").empty()
  vim.bo[welcome].filetype = "renorm_welcome"
  check(localopt("tabstop", welcome) ~= 37 and not (type(vim.b[welcome].undo_ftplugin) == "string"
    and vim.b[welcome].undo_ftplugin:find("setlocal tabstop<", 1, true)),
    "welcome placeholder was treated as an edit buffer")
  check(localopt("tabstop", buf) == 7, "internal FileType traffic changed the ordinary edit buffer")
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
