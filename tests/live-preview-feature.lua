-- Real editor consumer check for validated Typst Live Preview availability.
local root = assert(vim.env.RENORM_ROOT)
package.path = root .. "/config/nvim/lua/?.lua;" .. root .. "/config/nvim/lua/?/init.lua;" .. package.path
local features = require("renorm.features")
local preview = require("renorm.preview")
assert(features.enabled("typst_preview"), "validated live preview was not enabled")
local path = vim.fn.tempname() .. ".typ"
vim.fn.writefile({ "= Fixture" }, path)
assert(preview.allowed(path, "live") == true,
  "preview consumer rejected validated live preview")
