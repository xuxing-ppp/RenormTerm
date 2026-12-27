-- Share one review and completion report between Lazy and Mason. Manager
-- reads only the final summary, never infers success from Neovim's exit code.
local M = {}

local function finish(summary, details, warning)
  if vim.g.renorm_personal_restore and vim.env.RENORM_RESTORE_RESULT then
    vim.fn.writefile({ summary }, vim.env.RENORM_RESTORE_RESULT)
  end
  local message = summary
  if #details > 0 then message = message .. "\n" .. table.concat(details, "\n") end
  vim.notify(message, warning and vim.log.levels.WARN or vim.log.levels.INFO)
end

function M.start()
  local command = vim.g.renorm_personal_restore
  local ok, err = pcall(function()
    assert(vim.fn.exists(":" .. command) == 2, "Check Personal configuration and :messages.")
    vim.cmd[command]()
  end)
  if not ok then
    local hint = require("renorm.personal").restore_error or "Check Personal configuration."
    finish("Restore failed. " .. hint, { tostring(err) }, true)
  end
end

-- Return a completion callback for each confirmed item, including failures
-- before the package manager can start an asynchronous job.
function M.review(action, pending, skipped)
  table.sort(skipped)
  if #pending == 0 then
    return finish("Nothing to restore. Skipped " .. #skipped .. ".", skipped)
  end
  table.sort(pending)
  local lines = vim.list_extend(vim.list_extend({ action .. "?" }, pending), skipped)
  if vim.fn.confirm(table.concat(lines, "\n"), "&Restore\n&Cancel", 2) ~= 1 then
    return finish("Restore cancelled.", {})
  end
  local restored, failed = 0, 0
  local details = {}
  return function(name, failure)
    if failure then
      failed = failed + 1
      details[#details + 1] = "Could not restore " .. name .. ". " .. tostring(failure)
    else
      restored = restored + 1
      details[#details + 1] = "Restored " .. name
    end
    if restored + failed == #pending then
      local summary = ("Restored %d · Skipped %d · Failed %d"):format(restored, #skipped, failed)
      if restored > 0 then summary = summary .. ". Reopen the workspace to activate." end
      finish(summary, vim.list_extend(details, skipped), failed > 0)
    end
  end
end

return M
