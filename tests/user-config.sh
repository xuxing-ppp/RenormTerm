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
export RENORM_PUBLIC_PATH="$config/nvim/init.lua"
export RENORM_LEGACY_PATH="$config/renormterm/local.lua"
export RENORM_PUBLIC_FT_DIR="$config/nvim/after/ftplugin"
export RENORM_LEGACY_FT_DIR="$config/renormterm/after/ftplugin"
export PATH="$runtime/commands:$runtime/mason/bin:$PATH"
export RENORM_ORIGINAL_XDG_CONFIG_HOME=

RENORM_TEST_ROOT="$repo" nvim --headless -i NONE -u NONE -l "$repo/tests/user-config.lua"

# Even a previously trusted project must not change maintenance plugin specs.
(
    cd "$temp"
    mkdir -p "$XDG_STATE_HOME/$NVIM_APPNAME"
    printf '%s\n' 'vim.g.project_spec_loaded = true' 'return {}' >.lazy.lua
    nvim --headless -i NONE -u NONE \
        -c 'lua assert(vim.secure.trust({action="allow", path=vim.fn.getcwd().."/.lazy.lua"}))' \
        -c 'lua if vim.v.errmsg ~= "" then vim.cmd.cquit() end' -c qa
    for mode in 1 check normal; do
        if [[ $mode == normal ]]; then unset RENORM_BOOTSTRAP; else export RENORM_BOOTSTRAP=$mode; fi
        nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
            -c 'lua if vim.v.errmsg ~= "" or (vim.g.project_spec_loaded == true) ~= (vim.env.RENORM_BOOTSTRAP == nil) then vim.cmd.cquit() end' \
            -c 'qa!'
    done
)

public=$RENORM_PUBLIC_PATH
legacy=$RENORM_LEGACY_PATH
run_case() {
    local case=$1
    RENORM_USER_CASE="$case" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
        -c 'lua local ok, err = xpcall(function() dofile(vim.env.RENORM_USER_CHECK) end, debug.traceback); if not ok then io.stderr:write(err, "\n"); vim.cmd("cquit 1") end' \
        -c 'qa!' >"$temp/$case.log" 2>&1 || { cat "$temp/$case.log" >&2; return 1; }
    cat "$temp/$case.log"
    rg -q "user-config integration $case passed" "$temp/$case.log"
}
run_file_case() {
    local case=$1 file=$2
    RENORM_USER_CASE="$case" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
        -c 'lua local ok, err = xpcall(function() dofile(vim.env.RENORM_USER_CHECK) end, debug.traceback); if not ok then io.stderr:write(err, "\n"); vim.cmd("cquit 1") end' \
        -c 'qa!' "$file" >"$temp/$case.log" 2>&1 || { cat "$temp/$case.log" >&2; return 1; }
    cat "$temp/$case.log"
    rg -q "user-config integration $case passed" "$temp/$case.log"
}
reset_files() {
    rm -rf "$config/nvim/after" "$config/renormterm/after"
    rm -rf "$public" "$legacy"
    mkdir -p "$config/nvim" "$config/renormterm"
}
reset_ft_files() {
    rm -rf "$config/nvim/after" "$config/renormterm/after"
    mkdir -p "$RENORM_PUBLIC_FT_DIR" "$RENORM_LEGACY_FT_DIR"
}

# Missing public files are silent.
reset_files
run_case missing
if rg -q 'RenormTerm configuration warnings' "$temp/missing.log"; then exit 1; fi

# Public declarations are statically read, never executed. Legacy private files
# are ignored and left untouched.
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
EOF
cat >"$legacy" <<'EOF'
error("legacy local.lua was executed")
vim.opt.number = true
vim.g.renorm_tab_icons = false
vim.g.renorm_typst_save_only = true
EOF
cp "$legacy" "$temp/legacy-original"
run_case legacy
if rg -q 'RenormTerm configuration warnings' "$temp/legacy.log"; then exit 1; fi
cmp "$legacy" "$temp/legacy-original"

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
run_case warnings
test "$(rg -c 'RenormTerm configuration warnings' "$temp/warnings.log")" = 1
rg -q 'init\.lua:2: option ignorecase must be a boolean' "$temp/warnings.log"
rg -q 'init\.lua:3: option tabstop must be an integer' "$temp/warnings.log"
rg -q 'init\.lua:6: mapping conflicts with a RenormTerm mapping in n mode' "$temp/warnings.log"
rg -q 'init\.lua:7: mapping conflicts with a RenormTerm mapping in n mode' "$temp/warnings.log"
rg -q 'init\.lua:8: mapping conflicts with a RenormTerm mapping in n mode: gd' "$temp/warnings.log"
rg -q 'init\.lua:9: mapping conflicts with a RenormTerm mapping in n mode: g' "$temp/warnings.log"

# A parse error skips the entire public layer.
reset_files
cat >"$public" <<'EOF'
vim.opt.number = false
if then
vim.keymap.set("n", "Qz", "<cmd>echo nope<CR>")
EOF
run_case public-syntax
test "$(rg -c 'RenormTerm configuration warnings' "$temp/public-syntax.log")" = 1
rg -q 'init\.lua:[0-9]+: Lua syntax could not be reliably parsed' "$temp/public-syntax.log"

# An unreadable public path warns and skips only the public layer.
reset_files
mkdir "$public"
run_case public-unreadable
rg -q 'init\.lua: could not be read' "$temp/public-unreadable.log"

mkdir -p "$temp/project"
printf 'print("python fixture")\n' >"$temp/project/sample.py"
printf 'plain text fixture\n' >"$temp/project/sample.txt"

# Native Python ftplugin runs first; public after/ftplugin overrides four
# buffer-local options, appends native undo and resets on FileType changes.
# The unreleased legacy private file is ignored.
reset_files
reset_ft_files
cat >"$RENORM_PUBLIC_FT_DIR/python.lua" <<'EOF'
error("public after/ftplugin was executed")
vim.opt_local.expandtab = false
vim.bo.tabstop = 2
vim.opt_local.shiftwidth = 3
vim.bo.softtabstop = 4
vim.opt_local.number = false
vim.opt.number = false
vim.keymap.set("n", "Qpub", "<cmd>echo nope<CR>")
local width = 4
vim.bo.tabstop = width
if true then vim.bo.expandtab = true end
EOF
cat >"$RENORM_LEGACY_FT_DIR/python.lua" <<'EOF'
error("legacy private after/ftplugin was executed")
vim.opt_local.tabstop = 9
EOF
cp "$RENORM_LEGACY_FT_DIR/python.lua" "$temp/legacy-ft-original"
run_file_case ft-public "$temp/project/sample.py"
rg -q 'public after/ftplugin was executed' "$temp/ft-public.log" && { echo "public after/ftplugin executed" >&2; exit 1; } || true
if rg -q 'RenormTerm filetype configuration warnings' "$temp/ft-public.log"; then exit 1; fi
cmp "$RENORM_LEGACY_FT_DIR/python.lua" "$temp/legacy-ft-original"

# A broken public filetype file warns and is skipped without affecting native behavior.
reset_files
reset_ft_files
cat >"$RENORM_PUBLIC_FT_DIR/syntaxft.lua" <<'EOF'
vim.opt_local.tabstop = 2
if then
EOF
run_file_case ft-public-syntax "$temp/project/sample.txt"

# Dotted filetypes load safe public components in order. Literal dotted filenames
# and path-like filetype names are not loaded.
reset_files
reset_ft_files
cat >"$RENORM_PUBLIC_FT_DIR/alpha.lua" <<'EOF'
vim.opt_local.tabstop = 2
vim.opt_local.shiftwidth = 2
vim.opt_local.expandtab = false
EOF
printf 'vim.opt_local.tabstop = 3\nvim.opt_local.softtabstop = 3\n' >"$RENORM_PUBLIC_FT_DIR/beta.lua"
printf 'vim.opt_local.tabstop = 1\nvim.opt_local.shiftwidth = 1\n' >"$RENORM_PUBLIC_FT_DIR/alpha.beta.lua"
printf 'vim.opt_local.tabstop = 9\n' >"$RENORM_LEGACY_FT_DIR/alpha.lua"
run_file_case ft-dotted "$temp/project/sample.txt"

# A pristine unnamed :enew buffer is ordinary editing state.
reset_files
reset_ft_files
cat >"$RENORM_PUBLIC_FT_DIR/python.lua" <<'EOF'
vim.opt_local.expandtab = true
vim.opt_local.tabstop = 2
vim.bo.shiftwidth = 3
EOF
run_case ft-enew

# Internal, terminal, unlisted, nofile and welcome buffers never load public filetype settings.
reset_files
reset_ft_files
for filetype in terminal renorm_welcome renorm_context_menu renorm_help snacks_picker_list nofiletype markdown; do
    printf 'vim.opt_local.tabstop = 37\n' >"$RENORM_PUBLIC_FT_DIR/$filetype.lua"
done
printf 'vim.opt_local.tabstop = 9\n' >"$RENORM_LEGACY_FT_DIR/text.lua"
run_file_case ft-internal "$temp/project/sample.txt"

printf 'user-config integration tests passed\n'
