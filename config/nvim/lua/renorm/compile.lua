local M = {}

local dialog = require("renorm.dialog")
local features = require("renorm.features")

local notify_options = vim.fn.has("nvim-0.12") == 1 and { _truncate = true } or nil
local timeout = 120000
local jobs = {}
local sequence = 0

local function notify(message, level)
  vim.notify(message, level, notify_options)
end

local function executable(name)
  local path = vim.fn.exepath(name)
  if path == "" then return nil end
  return path
end

local function detail(result)
  local text = result and ((result.stderr or ""):gsub("%s+$", "")) or ""
  if text == "" then text = result and ((result.stdout or ""):gsub("%s+$", "")) or "" end
  return text:match("[^\n]+") or ("exit code " .. tostring(result and result.code or "unknown"))
end

local function clean(path)
  vim.fn.delete(path)
end

local function root(path)
  return vim.fs.root(path, ".git") or vim.fs.dirname(path)
end

local function compile_typst(path)
  local name = vim.fn.fnamemodify(path, ":t")
  local typst = executable("typst")
  if not typst then
    return notify("Compilation unavailable: Typst is not installed.", vim.log.levels.WARN)
  end
  local directory = vim.fs.dirname(path)
  local stem = vim.fn.fnamemodify(path, ":t:r")
  local output = directory .. "/" .. stem .. ".pdf"
  if jobs[output] then
    return notify("Compilation is already running for " .. stem .. ".pdf.", vim.log.levels.INFO)
  end
  local stat = vim.uv.fs_stat(output)
  if stat and stat.type ~= "file" then
    return notify("Cannot replace " .. stem .. ".pdf: the path is not a file.", vim.log.levels.WARN)
  end

  local function start()
    if jobs[output] then
      return notify("Compilation is already running for " .. stem .. ".pdf.", vim.log.levels.INFO)
    end
    sequence = sequence + 1
    local temporary = directory .. "/." .. stem .. ".renorm-" .. vim.fn.getpid() .. "-" .. sequence .. ".pdf"
    local ok, job = pcall(vim.system,
      { typst, "compile", "--root", root(path), path, temporary },
      { cwd = directory, text = true, timeout = timeout },
      function(result)
        vim.schedule(function()
          local current = jobs[output]
          if not current then
            -- Cancellation already removed the job and its temporary file.
            return
          end
          jobs[output] = nil
          if result.code ~= 0 then
            clean(temporary)
            return notify("Typst compilation failed for " .. name .. ": " .. detail(result),
              vim.log.levels.WARN)
          end
          if vim.fn.filereadable(temporary) ~= 1 then
            clean(temporary)
            return notify("Typst produced no output for " .. name .. ".", vim.log.levels.WARN)
          end
          if not vim.uv.fs_rename(temporary, output) then
            clean(temporary)
            return notify("Could not replace " .. stem .. ".pdf.", vim.log.levels.WARN)
          end
          notify("Compiled " .. stem .. ".pdf.", vim.log.levels.INFO)
        end)
      end)
    if not ok then
      jobs[output] = nil
      clean(temporary)
      return notify("Typst compilation failed for " .. name .. ": " .. tostring(job),
        vim.log.levels.WARN)
    end
    jobs[output] = { job = job, temporary = temporary }
  end

  if stat then
    return dialog.choose("Replace existing " .. stem .. ".pdf?", {
      { "Replace", "r" },
      { "Cancel", "c" },
    }, function(choice)
      if choice == "Replace" then start() end
    end)
  end
  start()
end

local lifecycle = vim.api.nvim_create_augroup("RenormCompileLifecycle", { clear = true })
vim.api.nvim_create_autocmd("VimLeavePre", { group = lifecycle, callback = function()
  for _, current in pairs(jobs) do
    pcall(function() current.job:kill(9) end)
    clean(current.temporary)
  end
  jobs = {}
end })

function M.compile(path)
  if not path or path == "" then path = require("renorm.preview").focused_path() end
  if path == nil or path == "" then
    return notify("Select a saved file to compile", vim.log.levels.WARN)
  end
  path = vim.fn.fnamemodify(path, ":p")
  if vim.fn.filereadable(path) ~= 1 then
    return notify("Select a saved file to compile", vim.log.levels.WARN)
  end
  if vim.fn.fnamemodify(path, ":e"):lower() ~= "typ" then
    return notify("Compilation is only available for Typst files.", vim.log.levels.INFO)
  end
  if features.config_status() == "invalid" then
    return notify("Compilation is unavailable: RenormTerm configuration is invalid.",
      vim.log.levels.WARN)
  end
  if not features.component("typst", "compiler") then
    return notify("Typst compilation is disabled. Enable the Compiler component in RenormTerm Manager.",
      vim.log.levels.INFO)
  end

  local buffer = vim.fn.bufnr(path)
  if buffer ~= -1 and vim.bo[buffer].modified then
    return dialog.choose("Save changes to " .. vim.fn.fnamemodify(path, ":t")
      .. " before compiling?", {
        { "Save and Compile", "s" },
        { "Cancel", "c" },
      }, function(choice)
        if choice ~= "Save and Compile" then return end
        local ok, err = pcall(vim.api.nvim_buf_call, buffer, function() vim.cmd.write() end)
        if not ok then
          return notify("Could not save " .. vim.fn.fnamemodify(path, ":t") .. ": " .. tostring(err),
            vim.log.levels.WARN)
        end
        compile_typst(path)
      end)
  end
  compile_typst(path)
end

return M
