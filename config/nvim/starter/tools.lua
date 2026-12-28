-- Remove an entry to stop using that tool. Reopen after changes.
-- "managed" uses a currently enabled, verified Manager command.
-- For a personal Mason package, remove managed. An empty table uses the
-- latest available version on install. Add a version to request a specific one.
-- Example: stylua = {},
-- Example: stylua = { version = "v2.7.0" },
-- Example: pyright = { version = "1.1.414", bin = "pyright-langserver",
--   lsp = "pyright", requires = { "node", "npm" } },
-- Run :EditorRestoreTools to review and install declared versions.
-- :Mason can install extra packages but does not edit this file or enable LSPs.
-- Add any nvim-lspconfig server with lsp, optional args and config.
-- Tinymist is reserved for Typst preview and navigation.
return {
  pyright = { managed = true, lsp = "pyright" },
  ruff = { managed = true, lsp = "ruff", config = {
    on_attach = function(client) client.server_capabilities.hoverProvider = false end,
  } },
  clangd = { managed = true, lsp = "clangd", args = { "--enable-config" },
    config = { filetypes = { "c", "cpp", "objc", "objcpp", "cuda" } } },
  ["lua-language-server"] = { managed = true, lsp = "lua_ls" },
  ["bash-language-server"] = { managed = true, lsp = "bashls" },
  ["json-lsp"] = { managed = true, lsp = "jsonls", args = { "--stdio" } },
  marksman = { managed = true, lsp = "marksman" },
  taplo = { managed = true, lsp = "taplo" },
  texlab = { managed = true, lsp = "texlab" },
  stylua = { managed = true },
  shfmt = { managed = true },
  ["markdownlint-cli2"] = { managed = true },
  ["tex-fmt"] = { managed = true },
  chktex = { managed = true },
}
