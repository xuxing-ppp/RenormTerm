#!/bin/bash
set -euo pipefail

if [[ ${RENORM_TEST_FIXTURE:-} == 1 ]]; then
    case "$1" in
        _terminal_list) cat "$RENORM_WORKSPACE_STATE/terminals.json" ;;
        _terminal_client) exec cat ;;
        _terminal_close) printf '[]\n' >"$RENORM_WORKSPACE_STATE/terminals.json" ;;
        *) exit 1 ;;
    esac
    exit
fi

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
runtime=${RENORM_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/renormterm/runtime}
if [[ -z ${RENORM_TEST_RUN:-} ]]; then
    export RENORM_DATA="$runtime"
    exec env PYTHONPATH="$repo/bin" python3 -B -c '
import sys
import renorm_test
sys.exit(renorm_test.supervise("bash", sys.argv[1]))
' "$repo/tests/workspace-ui.sh"
fi
env PYTHONPATH="$repo/bin" python3 -B -c 'import renorm_test; renorm_test.worker()'
temp=$(mktemp -d "$RENORM_TEST_RUN/ui.XXXXXX")
trap 'rm -rf -- "$temp"' EXIT
mkdir -m 700 "$temp/project" "$temp/state" "$temp/runtime" "$temp/log"
git init -q "$temp/project"
export RENORM_DATA="$runtime" RENORM_TEST_FIXTURE=1 RENORM_ENTRY="$repo/tests/workspace-ui.sh"
export RENORM_WORKSPACE=test RENORM_WORKSPACE_STATE="$temp/state"
export RENORM_STATE="$temp/state/renormterm" RENORM_CACHE="$temp/cache/renormterm"
export XDG_CONFIG_HOME="$temp/config" XDG_DATA_HOME="$temp/data"
export XDG_STATE_HOME="$temp/state" XDG_CACHE_HOME="$temp/cache" XDG_RUNTIME_DIR="$temp/runtime"
export TMPDIR="$temp"
export RENORM_TEST_LUA="$repo/tests/workspace-ui.lua"
export NVIM_APPNAME=renormterm/nvim NVIM_LOG_FILE="$temp/log/nvim.log"
export PATH="$runtime/commands:$runtime/mason/bin:$PATH"
nvim() {
    local output=$temp/log/test-output
    local status=0
    command nvim "$@" >"$output" 2>&1 || status=$?
    cat "$output"
    if (( status )); then return "$status"; fi
    if rg -q 'Error executing (lua|callback)|E[0-9]+:' "$output"; then return 1; fi
}
cd "$temp/project"
printf '[]\n' >"$temp/state/terminals.json"
nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
printf 'restored\n' >"$temp/project/restored.txt"
printf '{"tabs":[["leaf",{"file":"%s/restored.txt"}]],"files":[]}\n' "$temp/project" >"$temp/state/layout.json"
RENORM_TEST_RESTORE=1 nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
mkdir -p "$temp/project/saved tree"
printf 'data\n' >"$temp/project/saved tree/selected.txt"
printf '{"version":3,"tabs":[],"files":[],"tree":{"visible":true,"width":31,"cwd":"%s/saved tree","expanded":["%s/saved tree"],"selected":"%s/saved tree/selected.txt","top_index":1}}\n' \
    "$temp/project" "$temp/project" "$temp/project" >"$temp/state/layout.json"
RENORM_TEST_TREE_STATE=1 nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
for key in q Q o; do
    rm -rf -- "$temp/project/browser folder"
    result="$temp/selection-$key"
    RENORM_TEST_BROWSER_KEY=$key RENORM_BROWSE_START="$temp/project" RENORM_BROWSE_RESULT="$result" \
        nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
    case "$key" in
        Q) test ! -e "$result" ;;
        q) printf 'cd\0%s\0' "$temp/project" | cmp - "$result" ;;
        o) printf 'open\0%s\0' "$temp/project" | cmp - "$result" ;;
    esac
done
mkdir -p "$temp/project/browser folder/child"
touch "$temp/project/browser folder/example.txt"
for key in Q o; do
    result="$temp/folder-$key"
    RENORM_TEST_BROWSER_KEY=$key RENORM_BROWSE_MODE=folder RENORM_BROWSE_START="$temp/project" \
        RENORM_BROWSE_RESULT="$result" \
        nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
    if [[ $key == Q ]]; then
        test ! -e "$result"
    else
        printf 'open\0%s\0' "$temp/project/browser folder" | cmp - "$result"
    fi
done
test ! -e "$temp/project/.nvimlog"
