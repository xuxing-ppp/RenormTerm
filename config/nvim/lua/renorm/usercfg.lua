-- Optional public Neovim configuration: static declarations from the native
-- init.lua and after/ftplugin files. The public files are never executed by
-- RenormTerm, and unsupported or dynamic content is ignored.
local M = {}
local api = vim.api
local uv = vim.uv
local MAP_MODES = {
  n = { "n" },
  x = { "x" },
  v = { "x", "s" },
}
local MAP_OPTIONS = {
  remap = "boolean", nowait = "boolean", silent = "boolean", script = "boolean",
  expr = "boolean", desc = "string", replace_keycodes = "boolean",
}
-- Persistent editor-buffer maps installed later by LSP/Typst hooks. Transient
-- RenormTerm UI buffers own their buffer-local maps and do not reserve general
-- editor keys such as Esc.
local DELAYED_MAPS = {
  n = { "gd", "<LeftMouse>" },
}
local OPTIONS = {
  number = { kind = "boolean" },
  relativenumber = { kind = "boolean" },
  wrap = { kind = "boolean" },
  linebreak = { kind = "boolean" },
  breakindent = { kind = "boolean" },
  cursorline = { kind = "boolean" },
  cursorcolumn = { kind = "boolean" },
  list = { kind = "boolean" },
  listchars = { kind = "listchars" },
  scrolloff = { kind = "integer", min = 0, max = 9999 },
  sidescrolloff = { kind = "integer", min = 0, max = 9999 },
  hlsearch = { kind = "boolean" },
  incsearch = { kind = "boolean" },
  ignorecase = { kind = "boolean" },
  smartcase = { kind = "boolean" },
  showmatch = { kind = "boolean" },
  expandtab = { kind = "boolean", ftplugin = true },
  tabstop = { kind = "integer", min = 1, max = 9999, ftplugin = true },
  shiftwidth = { kind = "integer", min = 0, max = 9999, ftplugin = true },
  softtabstop = { kind = "integer", min = -1, max = 9999, ftplugin = true },
  splitright = { kind = "boolean" },
  splitbelow = { kind = "boolean" },
}
local LISTCHARS = {
  tab = true, trail = true, nbsp = true, extends = true, precedes = true,
  conceal = true, eol = true, space = true,
}
local baseline
local warnings = {}

local function warn(path, line, reason)
  warnings[#warnings + 1] = (line and (path .. ":" .. line) or path) .. ": " .. reason
end

local function option_value(def, value)
  if def.kind == "boolean" then
    if type(value) == "boolean" then return true, value end
    return nil, "must be a boolean"
  elseif def.kind == "integer" then
    if type(value) ~= "number" or value ~= math.floor(value) or value < def.min or value > def.max then
      return nil, "must be an integer from " .. def.min .. " to " .. def.max
    end
    return true, value
  elseif def.kind == "listchars" then
    if type(value) == "string" then
      if value == "" then return true, value end
      if value:sub(1, 1) == "," or value:sub(-1) == "," or value:find(",,", 1, true) then
        return nil, "must contain comma-separated listchars key:value entries"
      end
      for entry in value:gmatch("[^,]+") do
        local key, text = entry:match("^([a-z]+):(.+)$")
        if not key or not LISTCHARS[key] or text == "" then
          return nil, "must contain only supported listchars key:value entries"
        end
      end
      return true, value
    end
    if type(value) ~= "table" then return nil, "must be a string or a table of string characters" end
    local result = {}
    for key, text in pairs(value) do
      if type(key) ~= "string" or not LISTCHARS[key] or type(text) ~= "string" or text == "" then
        return nil, "must contain only supported listchars string entries"
      end
      result[key] = text
    end
    return true, result
  end
end

local function normalized_modes(mode)
  local values = type(mode) == "string" and { mode } or mode
  if type(values) ~= "table" or #values == 0 then return nil, "mode must be a string or non-empty list of strings" end
  local modes, seen = {}, {}
  for _, item in ipairs(values) do
    if type(item) ~= "string" or not MAP_MODES[item] then return nil, "unsupported mapping mode" end
    for _, concrete in ipairs(MAP_MODES[item]) do
      if not seen[concrete] then seen[concrete] = true; modes[#modes + 1] = concrete end
    end
  end
  return modes
end

local function canonical_lhs(lhs)
  if type(lhs) ~= "string" or lhs == "" then return nil, "left-hand side must be a non-empty string" end
  local ok, raw = pcall(api.nvim_replace_termcodes, lhs, true, true, true)
  if not ok then return nil, "left-hand side is not valid key notation: " .. tostring(raw) end
  if type(raw) ~= "string" or raw == "" then return nil, "left-hand side is empty" end
  return raw
end

local function protected_conflict(modes, lhs, protected)
  for _, mode in ipairs(modes) do
    for _, prefix in ipairs(protected[mode] or {}) do
      local shorter, longer = lhs, prefix
      if #longer < #shorter then shorter, longer = longer, shorter end
      if longer:sub(1, #shorter) == shorter then return mode, prefix end
    end
  end
end

-- Return "ok" with a normalized op, "ignore" for unsupported public content,
-- or "invalid" with a reason for a recognized value that cannot be applied.
local function validate(op, protected, profile)
  if type(op) ~= "table" or type(op.kind) ~= "string" then return "ignore" end
  if op.kind == "option" then
    local def = OPTIONS[op.name]
    if not def or (profile == "ftplugin" and not def.ftplugin) then return "ignore" end
    local ok, value = option_value(def, op.value)
    if not ok then return "invalid", "option " .. op.name .. " " .. value end
    return "ok", { kind = "option", name = op.name, value = value, line = op.line, path = op.path }
  end
  if profile == "ftplugin" or op.kind ~= "keymap" then return "ignore" end
  local modes = normalized_modes(op.mode)
  if not modes or type(op.rhs) ~= "string" then return "ignore" end
  local key, lhs_error = canonical_lhs(op.lhs)
  if not key then return "invalid", lhs_error end
  local opts = {}
  if op.opts ~= nil then
    if type(op.opts) ~= "table" then return "ignore" end
    for name, value in pairs(op.opts) do
      local kind = type(name) == "string" and MAP_OPTIONS[name] or nil
      if not kind then
        opts = nil
        break
      elseif type(value) ~= kind then
        return "invalid", "mapping option " .. name .. " must be a " .. kind
      end
      opts[name] = value
    end
    if opts == nil then return "ignore" end
  end
  local mode = protected_conflict(modes, key, protected)
  if mode then
    return "invalid", "mapping conflicts with a RenormTerm mapping in " .. mode .. " mode: " .. op.lhs
  end
  return "ok", { kind = "keymap", modes = modes, lhs = op.lhs, key = key,
    rhs = op.rhs, opts = opts, line = op.line, path = op.path }
end

local function map_signature(entry)
  return table.concat({
    tostring(entry.rhs or ""), tostring(entry.callback), tostring(entry.expr),
    tostring(entry.noremap), tostring(entry.silent), tostring(entry.nowait),
    tostring(entry.script), tostring(entry.desc or ""), tostring(entry.replace_keycodes),
  }, "\0")
end

local function entry_key(entry)
  if type(entry.lhs) == "string" and entry.lhs ~= "" then
    local key = canonical_lhs(entry.lhs)
    if key then return key end
  end
  return entry.lhsraw or entry.lhs
end

local function map_snapshot()
  local result = {}
  for _, mode in ipairs({ "n", "x", "s" }) do
    result[mode] = {}
    for _, entry in ipairs(api.nvim_get_keymap(mode)) do
      result[mode][entry_key(entry)] = map_signature(entry)
    end
  end
  return result
end

function M.start()
  baseline = map_snapshot()
  warnings = {}
end

local function protected_maps()
  local before = baseline or map_snapshot()
  local result = {}
  for mode, entries in pairs(map_snapshot()) do
    local seen = {}
    for lhs, signature in pairs(entries) do
      if before[mode][lhs] ~= signature then
        result[mode] = result[mode] or {}
        result[mode][#result[mode] + 1] = lhs
        seen[lhs] = true
      end
    end
    for _, notation in ipairs(DELAYED_MAPS[mode] or {}) do
      local lhs = canonical_lhs(notation)
      if lhs and not seen[lhs] then
        result[mode] = result[mode] or {}
        result[mode][#result[mode] + 1] = lhs
      end
    end
  end
  for _, prefixes in pairs(result) do table.sort(prefixes) end
  return result
end
local function read_source(path)
  local stat, stat_error = uv.fs_stat(path)
  if not stat then
    if stat_error and tostring(stat_error):find("ENOENT", 1, true) then return nil, "missing" end
    return nil, "could not be read: " .. tostring(stat_error or "missing")
  end
  local ok, lines = pcall(vim.fn.readfile, path)
  if not ok then return nil, "could not be read: " .. tostring(lines) end
  return table.concat(lines, "\n"), "ok"
end

local function lua_literal(text)
  local chunk, load_error = loadstring("return " .. text)
  if not chunk then return nil, load_error end
  local ok, value = pcall(chunk)
  if not ok then return nil, value end
  return value
end

local function literal_value(node, source)
  if not node then return nil end
  local kind = node:type()
  if kind == "true" then return true end
  if kind == "false" then return false end
  if kind == "number" then
    local text = vim.treesitter.get_node_text(node, source)
    return tonumber(text)
  end
  if kind == "string" then
    local value = lua_literal(vim.treesitter.get_node_text(node, source))
    if type(value) == "string" then return value end
    return nil
  end
  if kind == "unary_expression" then
    local text = vim.treesitter.get_node_text(node, source)
    if text:match("^-%s*[%d%.]+$") then
      return tonumber((text:gsub("%s", "")))
    end
    return nil
  end
  if kind == "table_constructor" then
    local result, ok = {}, true
    for child in node:iter_children() do
      local child_kind = child:type()
      if child_kind == "comment" or not child:named() then
      elseif child_kind ~= "field" then
        ok = false; break
      else
        local key_node = child:field("name")[1]
        local value_node = child:field("value")[1]
        local key = key_node and key_node:type() == "identifier"
          and vim.treesitter.get_node_text(key_node, source) or nil
        local value = literal_value(value_node, source)
        if not key or value == nil then ok = false; break end
        result[key] = value
      end
    end
    if ok then return result end
  end
  return nil
end

local function named_children(node)
  local result = {}
  for child in node:iter_children() do
    if child:named() and child:type() ~= "comment" then result[#result + 1] = child end
  end
  return result
end

-- Lua grammar makes true/false anonymous tokens inside expression lists.
local function expression_nodes(node)
  local result = {}
  for child in node:iter_children() do
    local kind = child:type()
    if kind ~= "comment" and kind ~= "," and (child:named() or kind == "true" or kind == "false") then
      result[#result + 1] = child
    end
  end
  return result
end

local function static_modes(node, source)
  if not node then return nil end
  if node:type() == "string" then
    local value = literal_value(node, source)
    if type(value) == "string" then return value end
    return nil
  end
  if node:type() ~= "table_constructor" then return nil end
  local result = {}
  for child in node:iter_children() do
    if child:type() == "comment" or not child:named() then
    elseif child:type() ~= "field" or child:field("name")[1] ~= nil then
      return nil
    else
      local value = literal_value(child:field("value")[1], source)
      if type(value) ~= "string" then return nil end
      result[#result + 1] = value
    end
  end
  return #result > 0 and result or nil
end

local function dotted(node, source, names)
  if not node or node:type() ~= "dot_index_expression" then return nil end
  local table_node = node:field("table")[1]
  local field_node = node:field("field")[1]
  if not table_node or not field_node or field_node:type() ~= "identifier" then return nil end
  local parts = { vim.treesitter.get_node_text(field_node, source) }
  while table_node and table_node:type() == "dot_index_expression" do
    local base = table_node:field("table")[1]
    local field = table_node:field("field")[1]
    if not base or not field or field:type() ~= "identifier" then return nil end
    table.insert(parts, 1, vim.treesitter.get_node_text(field, source))
    table_node = base
  end
  if not table_node or table_node:type() ~= "identifier"
      or vim.treesitter.get_node_text(table_node, source) ~= names[1] then return nil end
  table.insert(parts, 1, vim.treesitter.get_node_text(table_node, source))
  if #parts ~= #names then return nil end
  for index, name in ipairs(names) do if parts[index] ~= name then return nil end end
  return true
end

local function assignment_parts(node)
  local names, values
  for child in node:iter_children() do
    if child:type() == "variable_list" then names = child
    elseif child:type() == "expression_list" then values = child end
  end
  return names, values
end

local function mutates_vim(node, source)
  if node:type() == "function_declaration" then
    local name = named_children(node)[1]
    if not name then return false end
    if name:type() == "identifier" then
      return vim.treesitter.get_node_text(name, source) == "vim"
    end
    if name:type() ~= "dot_index_expression" then return false end
    local base = name:field("table")[1]
    while base and base:type() == "dot_index_expression" do base = base:field("table")[1] end
    return base and base:type() == "identifier"
      and vim.treesitter.get_node_text(base, source) == "vim" or false
  end
  if node:type() == "variable_declaration" then
    for _, child in ipairs(named_children(node)) do
      if child:type() == "assignment_statement" then
        local names = assignment_parts(child)
        if names then
          for _, variable in ipairs(named_children(names)) do
            if variable:type() == "identifier"
                and vim.treesitter.get_node_text(variable, source) == "vim" then return true end
          end
        end
      elseif child:type() == "identifier" and vim.treesitter.get_node_text(child, source) == "vim" then
        return true
      end
    end
    return false
  end
  if node:type() ~= "assignment_statement" then return false end
  local names = assignment_parts(node)
  local first = names and named_children(names)[1]
  if not first then return false end
  if first:type() == "identifier" then
    return vim.treesitter.get_node_text(first, source) == "vim"
  end
  if first:type() == "dot_index_expression" then
    local table_node = first:field("table")[1]
    return table_node and table_node:type() == "identifier"
      and vim.treesitter.get_node_text(table_node, source) == "vim"
  end
  return false
end

local function first_parse_error(node)
  if node:type() == "ERROR" or node:missing() then return node:range() + 1 end
  for child in node:iter_children() do
    local line = first_parse_error(child)
    if line then return line end
  end
  return nil
end

-- Static extraction deliberately recognizes only direct top-level declarations.
-- Anything in a function, branch, or dynamically computed expression is absent
-- from the resulting operation list.
local function extract_public(path, source, profile)
  local result = {}
  profile = profile or "global"
  local added_ok, added = pcall(vim.treesitter.language.add, "lua")
  if not added_ok or not added then
    warn(path, nil, "Lua parser is unavailable; public configuration skipped")
    return result
  end
  local ok, parser = pcall(vim.treesitter.get_string_parser, source, "lua")
  if not ok then
    warn(path, nil, "could not parse Lua: " .. tostring(parser))
    return result
  end
  local tree
  ok, tree = pcall(function() return parser:parse()[1] end)
  if not ok or not tree then
    warn(path, nil, "could not parse Lua: " .. tostring(tree))
    return result
  end
  local root = tree:root()
  local error_line = root:has_error() and first_parse_error(root) or nil
  if error_line then
    warn(path, error_line, "Lua syntax could not be reliably parsed; public configuration skipped")
    return result
  end
  local vim_mutated = false
  for statement in root:iter_children() do
    local kind = statement:type()
    if kind ~= "comment" and statement:named() then
      if mutates_vim(statement, source) then
        vim_mutated = true
      elseif not vim_mutated and kind == "assignment_statement" then
        local names, values = assignment_parts(statement)
        local variables = names and named_children(names) or {}
        local expressions = values and expression_nodes(values) or {}
        if #variables == 1 and #expressions == 1 then
          local target = variables[1]
          local name_node = target:type() == "dot_index_expression" and target:field("field")[1] or nil
          local table_node = target:type() == "dot_index_expression" and target:field("table")[1] or nil
          local name = name_node and name_node:type() == "identifier"
            and vim.treesitter.get_node_text(name_node, source) or nil
          local base_ok
          if profile == "ftplugin" then
            base_ok = table_node and (dotted(table_node, source, { "vim", "opt_local" })
              or dotted(table_node, source, { "vim", "bo" }))
          else
            base_ok = table_node and (dotted(table_node, source, { "vim", "opt" })
              or dotted(table_node, source, { "vim", "o" }))
          end
          if name and base_ok then
            local value = literal_value(expressions[1], source)
            if value ~= nil then
              result[#result + 1] = { kind = "option", name = name, value = value,
                line = statement:range() + 1, path = path }
            end
          end
        end
      elseif profile == "global" and not vim_mutated and kind == "function_call" then
        local callee = statement:field("name")[1]
        if callee and dotted(callee, source, { "vim", "keymap", "set" }) then
          local arguments = statement:field("arguments")[1]
          local args = arguments and named_children(arguments) or {}
          if #args == 3 or #args == 4 then
            local mode = static_modes(args[1], source)
            local lhs = args[2]:type() == "string" and literal_value(args[2], source) or nil
            local rhs = args[3]:type() == "string" and literal_value(args[3], source) or nil
            local opts = true
            if #args == 4 then
              if args[4]:type() == "table_constructor" then opts = literal_value(args[4], source)
              else opts = nil end
            end
            if mode and type(lhs) == "string" and type(rhs) == "string" and opts ~= nil then
              result[#result + 1] = { kind = "keymap", mode = mode, lhs = lhs, rhs = rhs,
                opts = #args == 4 and opts or nil, line = statement:range() + 1, path = path }
            end
          end
        end
      end
    end
  end
  return result
end

local function public_path()
  local explicit = vim.env.RENORM_USER_NVIM_INIT
  if explicit and explicit ~= "" then return explicit end
  local config = vim.fn.stdpath("config")
  local xdg = vim.fs.dirname(vim.fs.dirname(config))
  return xdg .. "/nvim/init.lua"
end

local function load_public(path, protected, profile)
  local source, status = read_source(path)
  if status == "missing" then return {} end
  if status ~= "ok" then warn(path, nil, status); return {} end
  local result = {}
  for _, op in ipairs(extract_public(path, source, profile)) do
    local state, value = validate(op, protected, profile)
    if state == "ok" then
      result[#result + 1] = value
    elseif state == "invalid" then
      warn(path, op.line, value)
    end
  end
  return result
end
local function filetype_components(filetype)
  if type(filetype) ~= "string" or filetype == "" then return {} end
  local result = {}
  for component in filetype:gmatch("[^%.]+") do
    if not component:match("^[%w_%-]+$") then return {} end
    result[#result + 1] = component
  end
  if table.concat(result, ".") ~= filetype then return {} end
  return result
end

local function ordinary_file_buffer(buf)
  if type(buf) ~= "number" or not api.nvim_buf_is_valid(buf) then return false end
  local bo = vim.bo[buf]
  if not bo.buflisted or bo.buftype ~= "" then return false end
  local vars = vim.b[buf]
  return not (vars.snacks_main or vars.renorm_modal or vars.renorm_terminal_id
    or vars.renorm_native or vars.renorm_native_id)
end

local function record_filetype_undo(buf, ops)
  local names, seen = {}, {}
  for _, op in ipairs(ops) do
    if op.kind == "option" and not seen[op.name] then
      seen[op.name] = true
      names[#names + 1] = op.name .. "<"
    end
  end
  if #names == 0 then return end
  local existing = vim.b[buf].undo_ftplugin
  local command = "setlocal " .. table.concat(names, " ")
  if existing == command or (type(existing) == "string" and existing:sub(-#command - 1) == "\n" .. command) then
    return
  end
  vim.b[buf].undo_ftplugin = type(existing) == "string" and existing ~= ""
    and (existing .. "\n" .. command) or command
end

local function api_map_options(opts)
  local replace_keycodes = opts.replace_keycodes
  if opts.expr and replace_keycodes == nil then replace_keycodes = true end
  return {
    noremap = opts.remap == nil or not opts.remap,
    nowait = opts.nowait, silent = opts.silent, script = opts.script,
    expr = opts.expr, desc = opts.desc, replace_keycodes = replace_keycodes,
  }
end

local function apply_operations(ops, buf)
  local committed = {}
  for _, op in ipairs(ops) do
    local ok, failure = true, nil
    if op.kind == "option" then
      if buf then
        ok, failure = pcall(api.nvim_set_option_value, op.name, op.value,
          { buf = buf, scope = "local" })
      else
        ok, failure = pcall(function() vim.opt[op.name] = op.value end)
      end
    elseif op.kind == "keymap" and not buf then
      for _, mode in ipairs(op.modes) do
        ok, failure = pcall(api.nvim_set_keymap, mode, op.lhs, op.rhs, api_map_options(op.opts))
        if not ok then break end
      end
    else
      ok, failure = false, "unsupported operation"
    end
    if ok then
      committed[#committed + 1] = op
    else
      warn(op.path, op.line, "could not apply public setting: " .. tostring(failure))
    end
  end
  return committed
end

local function apply_filetype_settings(buf, filetype)
  local components = filetype_components(filetype)
  if #components == 0 then return end
  local public_root = vim.fs.dirname(public_path())
  local ops = {}
  for _, component in ipairs(components) do
    local path = public_root .. "/after/ftplugin/" .. component .. ".lua"
    for _, op in ipairs(load_public(path, {}, "ftplugin")) do ops[#ops + 1] = op end
  end
  record_filetype_undo(buf, apply_operations(ops, buf))
end

function M.apply_ftplugin(buf, filetype)
  if not ordinary_file_buffer(buf) then
    M.last_ft_warnings = {}
    return {}
  end
  local previous = warnings
  warnings = {}
  local ok, failure = xpcall(function() apply_filetype_settings(buf, filetype) end, debug.traceback)
  local batch = warnings
  warnings = previous
  if not ok then batch[#batch + 1] = "RenormTerm after/ftplugin could not be applied: " .. tostring(failure) end
  if #batch > 0 then
    vim.notify("RenormTerm filetype configuration warnings:\n  " .. table.concat(batch, "\n  "), vim.log.levels.WARN)
  end
  M.last_ft_warnings = vim.deepcopy(batch)
  return batch
end

function M.setup_ftplugin()
  local group = api.nvim_create_augroup("renorm_user_ftplugin", { clear = true })
  api.nvim_create_autocmd("FileType", {
    group = group,
    pattern = "*",
    desc = "Apply RenormTerm whitelisted after/ftplugin settings",
    callback = function(event) M.apply_ftplugin(event.buf, event.match) end,
  })
end

function M.finish()
  warnings = {}
  local public = public_path()
  apply_operations(load_public(public, protected_maps()))
  if #warnings > 0 then
    vim.notify("RenormTerm configuration warnings:\n  " .. table.concat(warnings, "\n  "), vim.log.levels.WARN)
  end
  M.last_warnings = vim.deepcopy(warnings)
  return warnings
end

-- Focused tests inspect extraction and validation without applying settings.
M._extract = extract_public
M._validate = validate

return M
