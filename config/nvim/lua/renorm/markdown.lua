local M = {}

function M.setup(reader)
  local options = {}
  if reader then
    options.anti_conceal = { enabled = false }
    options.win_options = { concealcursor = { rendered = "nvic" } }
    options.render_modes = true
  end
  require("render-markdown").setup(options)
  require("render-markdown.api").preview = nil
end

return M
