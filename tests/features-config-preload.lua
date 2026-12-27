-- The fixture writes its own execution plan under the test's XDG state.
local state = vim.fn.stdpath("state")
vim.fn.mkdir(state, "p", 448)
vim.env.RENORM_PLAN = state .. "/features-test.json"
