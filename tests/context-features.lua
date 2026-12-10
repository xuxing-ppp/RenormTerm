local root = assert(vim.env.RENORM_ROOT)
package.path = root .. "/config/nvim/lua/?.lua;" .. root .. "/config/nvim/lua/?/init.lua;" .. package.path
local features = require("renorm.features")
local expected = vim.env.RENORM_TEST_EXPECT == "on"
assert(features.enabled("pdf_preview") == expected,
  "context selected the wrong validation status")
