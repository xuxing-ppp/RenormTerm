#!/bin/bash
set -euo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
export RENORM_DATA=${RENORM_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/renormterm/runtime}
temp=
trap 'if [[ -n $temp ]]; then rm -rf -- "$temp"; fi' EXIT
if [[ $(uname -s) == Darwin ]]; then
    temp=$(mktemp -d /private/tmp/rt-user.XXXXXX)
else
    temp=$(mktemp -d /tmp/rt-user.XXXXXX)
fi
cd "$temp"
export HOME="$temp/home" XDG_CONFIG_HOME="$temp/config home" XDG_DATA_HOME="$temp/data"
export XDG_STATE_HOME="$temp/state" XDG_CACHE_HOME="$temp/cache" XDG_RUNTIME_DIR="$temp/run"
export RENORM_ROOT="$repo" RENORM_CONFIG="$repo/config/nvim" NVIM_APPNAME=renormterm/nvim
export NVIM_LOG_FILE="$temp/nvim.log" GIT_ALLOW_PROTOCOL=file
unset RENORM_PLAN RENORM_STATE RENORM_WORKSPACE RENORM_BROWSE_RESULT RENORM_BOOTSTRAP
export PATH="$RENORM_DATA/commands:$RENORM_DATA/mason/bin:$PATH"
editor="$XDG_CONFIG_HOME/renormterm/editor"
public="$XDG_CONFIG_HOME/nvim"
mkdir -m 700 -p "$HOME" "$XDG_RUNTIME_DIR" "$XDG_STATE_HOME/$NVIM_APPNAME" "$public/after/ftplugin"
printf 'vim.opt.tabstop = 39\nerror("external init")\n' >"$public/init.lua"
printf 'vim.bo.shiftwidth = 39\n' >"$public/after/ftplugin/python.lua"
cp "$public/init.lua" original
run_case() {
    RENORM_CASE="$1" nvim --headless -i NONE -n -u "$RENORM_CONFIG/init.lua" \
        -c 'lua local ok,err=xpcall(dofile,debug.traceback,vim.env.RENORM_ROOT.."/tests/user-config.lua"); if not ok then io.stderr:write(err,"\n"); vim.cmd.cquit() end' -c 'qa!'
}

# Even previously trusted project specs must not enter maintenance.
echo 'vim.g.project_spec_loaded = true; return {}' >.lazy.lua
nvim --headless -i NONE -u NONE \
    -c 'lua assert(vim.secure.trust({action="allow",path=vim.fn.getcwd().."/.lazy.lua"}))' \
    -c 'lua if vim.v.errmsg ~= "" then vim.cmd.cquit() end' -c qa
RENORM_BOOTSTRAP=1 run_case maintenance
RENORM_BOOTSTRAP=check run_case maintenance
RENORM_BROWSE_RESULT="$temp/result" run_case browse
test ! -e "$editor"
run_case defaults
cmp "$RENORM_CONFIG/starter.lua" "$editor/init.lua"
mv "$editor/init.lua" saved
run_case empty
test ! -e "$editor/init.lua"
mkdir "$editor/.git"
run_case empty
test ! -e "$editor/init.lua"
mv "$editor" checkout
ln -s "$temp/checkout" "$editor"
run_case empty
test ! -e checkout/init.lua
unlink "$editor"
mv checkout "$editor"
mkdir -p "$editor/lua" "$editor/after/ftplugin"
echo 'vim.opt.tabstop = 3 + 2' >"$editor/lua/options.lua"
echo 'vim.bo.shiftwidth = 7' >"$editor/after/ftplugin/python.lua"
echo 'require("options"); vim.keymap.set("n", "Q", function() vim.g.ran = true end)' >"$editor/init.lua"
cp "$editor/init.lua" custom
chmod 664 "$editor/init.lua"
run_case custom
cmp custom "$editor/init.lua"
chmod 666 "$editor/init.lua"
run_case unsafe
mv "$editor/init.lua" outside.lua
chmod 664 outside.lua
ln -s "$temp/outside.lua" "$editor/init.lua"
run_case unsafe
cmp custom outside.lua
unlink "$editor/init.lua"
echo 'error("intentional failure")' >"$editor/init.lua"
run_case broken
echo 'broken =' >"$editor/init.lua"
run_case broken
RENORM_BOOTSTRAP=check run_case maintenance
cmp original "$public/init.lua"
echo 'Personal configuration tests passed.'
