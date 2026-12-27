-- Add or remove Lazy specs here, then reopen the workspace.
-- Use :Lazy install for new plugins, :Lazy update for upgrades.
-- Keep lazy-lock.json in Git. :Lazy clean removes unlisted downloads.
return {
  { "nvim-mini/mini.pairs", event = "InsertEnter", opts = {
    -- Only pair before whitespace (including EOL), closing brackets or punctuation.
    mappings = {
      ["("] = { neigh_pattern = "^[^\\].*[%s%)%]%},;:]$" },
      ["["] = { neigh_pattern = "^[^\\].*[%s%)%]%},;:]$" },
      ["{"] = { neigh_pattern = "^[^\\].*[%s%)%]%},;:]$" },
    },
  } },
  { "lewis6991/gitsigns.nvim", event = { "BufReadPre", "BufNewFile" }, opts = {} },
  { "saghen/blink.cmp", event = "InsertEnter", dependencies = { "saghen/blink.lib" }, opts = {
    keymap = { preset = "default" },
    fuzzy = { implementation = "lua" },
    sources = { default = { "lsp", "path", "snippets", "buffer" } },
  } },
  { "stevearc/conform.nvim", cmd = { "ConformInfo", "EditorFormat" }, opts = function()
    local tools = require("renorm.tools")
    local definitions, by_ft = {}, {}
    local function formatter(ft, name, tool, options)
      local command = tools.command(tool)
      if command then
        definitions[name] = vim.tbl_extend("force", options or {}, { command = command })
      end
      by_ft[ft] = function()
        local formats = { lsp_format = "never" }
        if command and tools.enabled(tool, ft, "formatter") then formats[1] = name end
        return formats
      end
    end
    formatter("python", "ruff_format", "ruff")
    formatter("sh", "shfmt", "shfmt")
    formatter("lua", "stylua", "stylua")
    formatter("toml", "taplo", "taplo")
    formatter("tex", "tex-fmt", "tex-fmt")
    formatter("markdown", "markdownlint-cli2", "markdownlint-cli2", {
      args = function(_, ctx) return { "--fix", "--no-globs", ":" .. ctx.filename } end,
      cwd = function() return require("renorm.project").root() end,
      tmpfile_format = vim.fs.dirname(vim.fn.tempname()) .. "/.conform.$RANDOM.$FILENAME",
    })
    by_ft.plaintex = by_ft.tex
    by_ft.bib = { lsp_format = "never" }
    for ft, server in pairs({ json = "json-lsp", jsonc = "json-lsp", c = "clangd", cpp = "clangd",
      cuda = "clangd", objc = "clangd", objcpp = "clangd", typst = "tinymist" }) do
      by_ft[ft] = function()
        local enabled = tools.enabled(server, ft, "formatter") and tools.enabled(server, ft, "lsp")
        return { lsp_format = enabled and "fallback" or "never" }
      end
    end
    return { formatters = definitions, formatters_by_ft = by_ft, default_format_opts = { lsp_format = "fallback" } }
  end, config = function(_, opts)
    local conform = require("conform")
    conform.setup(opts)
    -- The workspace Format action calls this command. A replacement can define it too.
    vim.api.nvim_create_user_command("EditorFormat", function()
      local formatters, lsp = conform.list_formatters_to_run(0)
      if #formatters == 0 and not lsp then
        vim.notify("No formatter available. Check tools.lua and managed tools in RenormTerm Manager.", vim.log.levels.INFO)
        return
      end
      conform.format()
    end, {})
  end },
  { "mfussenegger/nvim-lint", ft = { "markdown", "tex", "plaintex" }, config = function()
    local tools = require("renorm.tools")
    local lint = require("lint")
    local function automatic(name, filetypes, pattern)
      local command = tools.command(name)
      local linter = lint.linters[name]
      if not command or not linter then return end
      linter.cmd = command
      if name == "markdownlint-cli2" then
        linter.args = { "--no-globs", "-" }
        linter.cwd = require("renorm.project").root()
      end
      local enabled
      local function update()
        local on = tools.enabled(name, filetypes[1], "linter") == true
        if on == enabled then return end
        enabled = on
        for _, ft in ipairs(filetypes) do lint.linters_by_ft[ft] = on and { name } or nil end
        local ns = lint.get_namespace(name)
        vim.diagnostic.enable(on, { ns_id = ns })
        if not on then vim.diagnostic.reset(ns) end
      end
      update()
      vim.api.nvim_create_autocmd({ "BufEnter", "BufWritePost" }, {
        pattern = pattern,
        callback = function() if enabled then lint.try_lint() end end,
      })
      vim.api.nvim_create_autocmd("User", { pattern = "RenormLanguagesChanged", callback = update })
    end
    automatic("markdownlint-cli2", { "markdown" }, "*.md")
    automatic("chktex", { "tex", "plaintex" }, "*.tex")
  end },
}
