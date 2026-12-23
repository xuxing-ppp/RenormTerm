#!/bin/bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
runtime=${RENORM_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/renormterm/runtime}
if [[ $(uname -s) == Darwin ]]; then
    temp=$(mktemp -d /private/tmp/rt-user.XXXXXX)
else
    temp=$(mktemp -d /tmp/rt-user.XXXXXX)
fi
trap 'rm -rf -- "$temp"' EXIT
mkdir -m 700 "$temp/home" "$temp/state" "$temp/cache" "$temp/data" "$temp/runtime"
config="$temp/config home"
mkdir -m 700 "$config" "$config/nvim" "$config/renormterm"

export HOME="$temp/home" RENORM_DATA="$runtime"
export XDG_CONFIG_HOME="$config" XDG_DATA_HOME="$temp/data"
export XDG_STATE_HOME="$temp/state" XDG_CACHE_HOME="$temp/cache" XDG_RUNTIME_DIR="$temp/runtime"
export RENORM_STATE="$temp/state/renormterm" RENORM_CACHE="$temp/cache/renormterm"
export RENORM_WORKSPACE=user-config-test RENORM_WORKSPACE_STATE="$temp/state"
export RENORM_TEST_FIXTURE=1 RENORM_ENTRY="$repo/tests/workspace-ui.sh"
export NVIM_APPNAME=renormterm/nvim NVIM_LOG_FILE="$temp/nvim.log"
export RENORM_TEST_ROOT="$repo" RENORM_USER_CHECK="$repo/tests/user-config-cases.lua"
export RENORM_PUBLIC_PATH="$config/nvim/init.lua" RENORM_PRIVATE_PATH="$config/renormterm/local.lua"
export PATH="$runtime/commands:$runtime/mason/bin:$PATH"
export RENORM_ORIGINAL_XDG_CONFIG_HOME=

RENORM_TEST_ROOT="$repo" nvim --headless -i NONE -u NONE -l "$repo/tests/user-config.lua"

public=$RENORM_PUBLIC_PATH
private=$RENORM_PRIVATE_PATH
run_case() {
    local case=$1
    RENORM_USER_CASE="$case" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
        -c 'lua local ok, err = xpcall(function() dofile(vim.env.RENORM_USER_CHECK) end, debug.traceback); if not ok then io.stderr:write(err, "\n"); vim.cmd("cquit 1") end' \
        -c 'qa!' >"$temp/$case.log" 2>&1 || { cat "$temp/$case.log" >&2; return 1; }
    cat "$temp/$case.log"
    rg -q "user-config integration $case passed" "$temp/$case.log"
}
reset_files() {
    rm -rf "$public" "$private"
    mkdir -p "$config/nvim" "$config/renormterm"
}

# Missing files are silent.
reset_files
run_case missing
if rg -q 'RenormTerm configuration warnings' "$temp/missing.log"; then exit 1; fi

# Public native init contains plugin-manager code that must never execute.
reset_files
cat >"$public" <<'EOF'
local ok, lazy = pcall(require, "lazy")
if ok then lazy.setup({ { "example/plugin" } }) end
require("missing.plugin.must.not.load")
error("public init.lua was executed")
vim.opt.number = false
vim.o.wrap = false
vim.opt.tabstop = 4
vim.keymap.set("n", "<Esc>", "<cmd>nohlsearch<CR>", { silent = true, desc = "Public clear" })
vim.keymap.set("n", "X", "<cmd>echo 'public'<CR>", { silent = true, desc = "Public X" })
EOF
cat >"$private" <<'EOF'
local width = 2
for i = 1, 2 do
  vim.opt.shiftwidth = width + i - 1
end
vim.opt.number = true
vim.keymap.set("n", "X", "<cmd>echo 'private'<CR>", { silent = true, desc = "Private X" })
vim.g.renorm_tab_icons = false
vim.g.renorm_typst_save_only = true
EOF
run_case layers
if rg -q 'RenormTerm configuration warnings' "$temp/layers.log"; then exit 1; fi

# Invalid public items warn individually; non-whitelist and dynamic content is silent.
reset_files
cat >"$public" <<'EOF'
vim.opt.number = false
vim.opt.ignorecase = "wrong"
vim.opt.tabstop = 0
vim.opt.background = "light"
vim.opt.cursorline = 1 == 1
vim.keymap.set("n", "<Up>", "<cmd>echo nope<CR>")
vim.keymap.set("n", "<Space>", "<cmd>echo nope<CR>")
vim.keymap.set("n", "gd", "<cmd>echo nope<CR>")
vim.keymap.set("n", "g", "<cmd>echo nope<CR>")
vim.keymap.set("n", "grx", "<cmd>echo user<CR>", { silent = true, desc = "User grx" })
EOF
cat >"$private" <<'EOF'
vim.opt.wrap = false
EOF
run_case warnings
test "$(rg -c 'RenormTerm configuration warnings' "$temp/warnings.log")" = 1
rg -q 'init\.lua:2: option ignorecase must be a boolean' "$temp/warnings.log"
rg -q 'init\.lua:3: option tabstop must be an integer' "$temp/warnings.log"
rg -q 'init\.lua:6: mapping conflicts with a RenormTerm mapping in n mode' "$temp/warnings.log"
rg -q 'init\.lua:7: mapping conflicts with a RenormTerm mapping in n mode' "$temp/warnings.log"
rg -q 'init\.lua:8: mapping conflicts with a RenormTerm mapping in n mode: gd' "$temp/warnings.log"
rg -q 'init\.lua:9: mapping conflicts with a RenormTerm mapping in n mode: g' "$temp/warnings.log"

# A parse error skips the public layer only; the private layer still applies.
reset_files
cat >"$public" <<'EOF'
vim.opt.number = false
if then
vim.keymap.set("n", "Qz", "<cmd>echo nope<CR>")
EOF
cat >"$private" <<'EOF'
vim.opt.wrap = false
EOF
run_case public-syntax
test "$(rg -c 'RenormTerm configuration warnings' "$temp/public-syntax.log")" = 1
rg -q 'init\.lua:[0-9]+: Lua syntax could not be reliably parsed' "$temp/public-syntax.log"

# A recognized invalid private value rejects all earlier valid private operations.
reset_files
cat >"$private" <<'EOF'
vim.opt.number = false
vim.opt.wrap = false
vim.opt.background = "dark"
vim.g.renorm_tab_icons = false
vim.keymap.set("n", "Qx", "<cmd>echo nope<CR>")
EOF
run_case private-validation
rg -q 'local\.lua:3: unsupported option: background' "$temp/private-validation.log"

# An error during actual application rolls back options, mappings and overrides.
reset_files
cat >"$public" <<'EOF'
vim.opt.number = false
vim.opt.wrap = false
vim.keymap.set("n", "grx", "<cmd>echo public<CR>", { silent = true, desc = "Public grx" })
EOF
cat >"$private" <<'EOF'
vim.opt.number = true
vim.g.renorm_tab_icons = false
vim.g.renorm_typst_save_only = true
vim.keymap.set("n", "<Esc>", "<cmd>nohlsearch<CR>", { silent = true })
vim.keymap.set("n", "grx", "<cmd>echo private<CR>", { silent = true, desc = "Private grx" })
vim.opt.listchars = { tab = "» ", trail = "·" }
vim.opt.scrolloff = 4
vim.opt.listchars = "tab:a"
EOF
run_case private-runtime
rg -q 'local\.lua:8: could not apply private settings; private layer rolled back' "$temp/private-runtime.log"


# Both evaluation errors and the instruction budget reject the whole layer.
reset_files
cat >"$private" <<'EOF'
vim.opt.number = false
vim.g.renorm_tab_icons = false
error("private failed")
EOF
run_case private-error
rg -q 'local\.lua:3: private failed' "$temp/private-error.log"

reset_files
cat >"$private" <<'EOF'
vim.opt.number = false
while true do end
EOF
run_case private-budget
rg -q 'local\.lua:2: private configuration exceeded its instruction budget' "$temp/private-budget.log"

# Unreadable files and private syntax errors skip just the unusable layer.
reset_files
mkdir -p "$private"
run_case private-unreadable
rg -q 'local\.lua: could not be read' "$temp/private-unreadable.log"

reset_files
mkdir -p "$public"
printf 'vim.opt.wrap = false\n' >"$private"
run_case public-unreadable
rg -q 'init\.lua: could not be read' "$temp/public-unreadable.log"

reset_files
cat >"$private" <<'EOF'
vim.opt.number = false
if then
EOF
run_case private-syntax
rg -q 'local\.lua:2: .*unexpected' "$temp/private-syntax.log"

printf 'user-config integration tests passed\n'
