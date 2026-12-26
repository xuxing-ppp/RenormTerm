-- Runtime assertions after starting the real RenormTerm Neovim init.
-- tests/user-config.sh supplies the public files and selects the case.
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
elseif case == "legacy" then
  local legacy = assert(vim.env.RENORM_LEGACY_PATH)
  check(vim.o.number == false and vim.o.wrap == false and vim.o.tabstop == 4,
    "public options did not apply")
  local esc = map("<Esc>")
  check(esc and esc.rhs == "<cmd>nohlsearch<CR>" and esc.desc == "Public clear" and esc.silent == 1,
    "public mapping did not apply")
  local effective = settings.effective()
  check(effective.tab_icons.value == true and effective.tab_icons.source == "unavailable",
    "legacy local.lua changed tab icons: " .. vim.inspect(effective.tab_icons))
  check(settings.typst_save_only() == false and effective.typst_save_only.source == "unavailable",
    "legacy local.lua changed Typst refresh: " .. vim.inspect(effective.typst_save_only))
  check(vim.g.renorm_typst_save_only == nil, "legacy global was loaded")
  check(vim.fn.filereadable(legacy) == 1 and #warnings == 0,
    "legacy local.lua should be ignored without warnings: " .. vim.inspect(warnings))
elseif case == "warnings" then
  local public = assert(vim.env.RENORM_PUBLIC_PATH)
  check(vim.o.number == false, "valid public setting after ignored content was lost")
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
elseif case == "public-syntax" then
  local public = assert(vim.env.RENORM_PUBLIC_PATH)
  check(vim.o.number == true, "syntax error should discard the entire public layer")
  check(#warnings == 1 and warnings[1]:find(public .. ":", 1, true) and contains(warnings[1], "Lua syntax"),
    "syntax warning should identify the file: " .. vim.inspect(warnings))
  check(warnings[1]:match("init%.lua:%d+:") ~= nil, "syntax warning should include a line number")
elseif case == "public-unreadable" then
  local public = assert(vim.env.RENORM_PUBLIC_PATH)
  check(vim.o.number == true, "unreadable public file changed editor state")
  check(#warnings == 1 and warnings[1]:find(public .. ": could not be read", 1, true),
    "unreadable public warning: " .. vim.inspect(warnings))
elseif case == "ft-public" then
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
  check(localopt("expandtab", buf) == false and localopt("tabstop", buf) == 2
    and localopt("shiftwidth", buf) == 3 and localopt("softtabstop", buf) == 4,
    "public buffer-local values are wrong: " .. vim.inspect({
      expandtab = localopt("expandtab", buf), tabstop = localopt("tabstop", buf),
      shiftwidth = localopt("shiftwidth", buf), softtabstop = localopt("softtabstop", buf),
    }))
  check(globalopt("tabstop") == 8 and globalopt("shiftwidth") == 8 and globalopt("softtabstop") == 0,
    "filetype settings leaked into global defaults")
  check(vim.o.number == true and vim.wo.number == true and vim.wo.listchars == "tab:> ,trail:-,nbsp:+",
    "window/global whitelist options were applied by after/ftplugin")
  check(#usercfg.last_ft_warnings == 0, "valid public ftplugin produced warnings: " .. vim.inspect(usercfg.last_ft_warnings))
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
  check(localopt("expandtab", buf) == false and localopt("tabstop", buf) == 2
    and localopt("shiftwidth", buf) == 3 and localopt("softtabstop", buf) == 4,
    "changing back to Python did not reapply native and public configuration")
  check(type(vim.b[buf].undo_ftplugin) == "string", "new Python filetype undo was not recorded")
elseif case == "ft-public-syntax" then
  local public_ft = assert(vim.env.RENORM_PUBLIC_FT_DIR)
  local buf = api.nvim_get_current_buf()
  vim.cmd("setfiletype syntaxft")
  check(localopt("tabstop", buf) == 8, "syntax-broken public filetype file changed an option")
  local ft_warning = usercfg.last_ft_warnings[1]
  check(#usercfg.last_ft_warnings == 1
    and ft_warning:find(public_ft .. "/syntaxft.lua:2:", 1, true) ~= nil
    and ft_warning:find("Lua syntax", 1, true) ~= nil,
    "public filetype syntax warning mismatch: " .. vim.inspect(usercfg.last_ft_warnings))
elseif case == "ft-dotted" then
  local buf = api.nvim_get_current_buf()
  vim.cmd("setfiletype alpha.beta")
  check(localopt("tabstop", buf) == 3 and localopt("shiftwidth", buf) == 2
    and localopt("expandtab", buf) == false and localopt("softtabstop", buf) == 3,
    "dotted filetype component order is wrong: " .. vim.inspect({
      tabstop = localopt("tabstop", buf), shiftwidth = localopt("shiftwidth", buf),
      expandtab = localopt("expandtab", buf), softtabstop = localopt("softtabstop", buf),
    }))
  check(#usercfg.last_ft_warnings == 0, "valid dotted filetype produced warnings: " .. vim.inspect(usercfg.last_ft_warnings))
  local undo = vim.b[buf].undo_ftplugin
  check(undo == "setlocal tabstop< shiftwidth< expandtab< softtabstop<",
    "dotted filetype undo order mismatch: " .. vim.inspect(undo))
  check(#usercfg.apply_ftplugin(buf, "../alpha") == 0 and localopt("tabstop", buf) == 3,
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
    "unnamed enew buffer did not receive public filetype settings: " .. vim.inspect({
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
  check(localopt("tabstop", buf) ~= 37 and localopt("tabstop", buf) ~= 9,
    "ordinary file type received a legacy private setting")
  for _, other in ipairs(api.nvim_list_bufs()) do
    if other ~= buf and api.nvim_buf_is_valid(other) then
      local recorded = vim.b[other].undo_ftplugin
      check(localopt("tabstop", other) ~= 37 and localopt("tabstop", other) ~= 9
        and not (type(recorded) == "string" and recorded:find("setlocal tabstop<", 1, true)),
        "initialization applied configuration to an internal buffer")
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
    check(value ~= 37 and value ~= 9 and not (type(recorded) == "string"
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
  check(localopt("tabstop", terminal_buf) ~= 37 and localopt("tabstop", terminal_buf) ~= 9
    and not (type(terminal_undo) == "string" and terminal_undo:find("setlocal tabstop<", 1, true)),
    "terminal buffer was treated as an edit buffer")
  pcall(vim.fn.jobstop, job)
  pcall(api.nvim_buf_delete, terminal_buf, { force = true })
  local welcome = require("renorm.welcome").empty()
  vim.bo[welcome].filetype = "renorm_welcome"
  check(localopt("tabstop", welcome) ~= 37 and localopt("tabstop", welcome) ~= 9
    and not (type(vim.b[welcome].undo_ftplugin) == "string"
    and vim.b[welcome].undo_ftplugin:find("setlocal tabstop<", 1, true)),
    "welcome placeholder was treated as an edit buffer")
  check(localopt("tabstop", buf) ~= 37 and localopt("tabstop", buf) ~= 9,
    "internal FileType traffic changed the ordinary edit buffer")
else
  error("unknown user-config case: " .. case)
end

print("user-config integration " .. case .. " passed")
