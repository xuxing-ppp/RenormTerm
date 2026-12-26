-- Optional public configuration bridged into tools that have no automatic
-- user-level config discovery. RenormTerm only reads these files.
local M = {}
local uv = vim.uv
local warnings = {}
local notified = false

local function warn(path, reason)
  warnings[#warnings + 1] = path .. ": " .. reason
end

local function config_root()
  local value = vim.env.XDG_CONFIG_HOME
  if value and value:sub(1, 1) == "/" then return value end
  return (vim.env.HOME or "") .. "/.config"
end

function M.public_file(tool, name)
  local path = config_root() .. "/" .. tool .. "/" .. name
  local info = uv.fs_stat(path)
  if info and info.type == "file" then return path end
end

local function read_json(path)
  local ok, lines = pcall(vim.fn.readfile, path)
  if not ok then
    warn(path, "could not be read")
    return nil
  end
  local decoded, value = pcall(vim.json.decode, table.concat(lines, "\n"))
  if not decoded or type(value) ~= "table" or (vim.islist(value) and next(value) ~= nil) then
    warn(path, "must contain a JSON object")
    return nil
  end
  return value
end

local function copy_path(source, target, path)
  local value = source
  for part in path:gmatch("[^%.]+") do
    if type(value) ~= "table" then return end
    value = value[part]
  end
  if value == nil then return end
  local node = target
  local parts = vim.split(path, ".", { plain = true })
  for index, part in ipairs(parts) do
    if index == #parts then
      node[part] = vim.deepcopy(value)
    else
      if type(node[part]) ~= "table" then node[part] = {} end
      node = node[part]
    end
  end
end

local function remove_path(target, path)
  local node = target
  local parts = vim.split(path, ".", { plain = true })
  for index, part in ipairs(parts) do
    if type(node) ~= "table" then return end
    if index == #parts then
      node[part] = nil
    else
      node = node[part]
    end
  end
end

local specs = {
  pyright = { tool = "pyright", paths = { "python.analysis", "pyright" } },
  lua_ls = { tool = "lua-language-server", paths = { "Lua" } },
  bashls = {
    tool = "bash-language-server",
    paths = { "bashIde" },
    blocked = { "bashIde.shellcheckPath", "bashIde.shfmt.path" },
  },
  jsonls = { tool = "vscode-json-language-server", paths = { "json", "http" } },
  texlab = {
    tool = "texlab",
    paths = { "texlab" },
    blocked = {
      "texlab.build", "texlab.forwardSearch", "texlab.rootDirectory",
      "texlab.latexFormatter", "texlab.latexindent", "texlab.chktex",
    },
  },
  tinymist = { tool = "tinymist", paths = {
    "colorTheme", "completion", "formatterMode", "formatterPrintWidth",
    "formatterIndentSize", "formatterProseWrap", "hoverPeriscope", "lint", "onEnter",
    "semanticTokens", "triggerParameterHints", "triggerSuggest",
    "triggerSuggestAndParameterHints",
  } },
}

-- Merge only whitelisted public settings over the client defaults. Server
-- commands, initialization options, roots and core integration settings are
-- never read from these files.
function M.lsp_settings(server, defaults)
  local spec = specs[server]
  if not spec then return nil end
  local path = M.public_file(spec.tool, "settings.json")
  if not path then return nil end
  local data = read_json(path)
  if not data then return nil end
  local overlay = {}
  for _, item in ipairs(spec.paths) do copy_path(data, overlay, item) end
  for _, item in ipairs(spec.blocked or {}) do remove_path(overlay, item) end
  return vim.tbl_deep_extend("force", vim.deepcopy(defaults or {}), overlay)
end

function M.last_warnings() return vim.deepcopy(warnings) end

function M.notify_warnings()
  if notified then return end
  notified = true
  local batch = M.last_warnings()
  if #batch == 0 then return end
  vim.notify("RenormTerm external tool configuration warnings:\n  " .. table.concat(batch, "\n  "),
    vim.log.levels.WARN)
end

function M._reset_warnings()
  warnings = {}
  notified = false
end

return M
