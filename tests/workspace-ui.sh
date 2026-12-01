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
if [[ $(uname -s) == Darwin ]]; then
    temp=$(mktemp -d /private/tmp/rt-ui.XXXXXX)
elif [[ -z ${RENORM_TEST_RUN:-} ]]; then
    export RENORM_DATA="$runtime"
    exec env PYTHONPATH="$repo/bin" python3 -B -c '
import sys
import renorm_test
sys.exit(renorm_test.supervise("bash", sys.argv[1]))
' "$repo/tests/workspace-ui.sh"
else
    env PYTHONPATH="$repo/bin" python3 -B -c 'import renorm_test; renorm_test.worker()'
    temp=$(mktemp -d "$RENORM_TEST_RUN/ui.XXXXXX")
fi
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
printf 'restored text\n' >restored.txt
printf 'second file\n' >second.txt
for scenario in fresh empty file split; do
    case "$scenario" in
        fresh) ;;
        empty) printf '{"version":3,"tabs":[],"files":[]}\n' >"$temp/state/layout.json" ;;
        file) printf '{"tabs":[["leaf",{"file":"%s/restored.txt"}]],"files":[]}\n' "$PWD" >"$temp/state/layout.json" ;;
        split) printf '{"tabs":[["row",[["leaf",{"file":"%s/restored.txt"},40,20,true],["leaf",{"file":"%s/second.txt"}]]]],"files":[]}\n' \
            "$PWD" "$PWD" >"$temp/state/layout.json" ;;
    esac
    RENORM_TEST_SPACE="$scenario" RENORM_TEST_SPACE_LUA="$repo/tests/workspace-space.lua" \
        nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_SPACE_LUA)'
done
rm -f -- "$temp/state/layout.json" restored.txt second.txt
if [[ ${RENORM_TEST_SPACE_ONLY:-} == 1 ]]; then exit; fi
RENORM_TEST_TAB_DRAG=1 nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
if [[ ${RENORM_TEST_TAB_DRAG_ONLY:-} == 1 ]]; then exit; fi
rm -f -- "$temp/state/layout.json"

if [[ $(uname -s) == Darwin ]]; then
    mkdir -p "$temp/shellhome/.local/bin" "$temp/browser target"
    cat >"$temp/shellhome/.local/bin/renorm" <<'SH'
#!/bin/sh
case $1 in
    _browse)
        [ "$3" = "$START" ] || exit 1
        [ -z "$ACTION" ] || printf '%s\0%s\0' "$ACTION" "$BROWSER_TARGET" >"$2"
        ;;
    --)
        [ "$2" = "$BROWSER_TARGET" ] || exit 1
        touch "$BROWSER_TARGET/opened"
        ;;
    *) exit 1 ;;
esac
SH
    chmod 700 "$temp/shellhome/.local/bin/renorm"
    HOME="$temp/shellhome" BROWSER_TARGET="$temp/browser target" /bin/zsh -fc '
        set -e
        source "$1"
        source "$1"
        [[ ${#${(M)path:#$HOME/.local/bin}} -eq 1 ]]
        START=. ACTION= rb
        [[ $PWD == "$2" ]]
        START="$BROWSER_TARGET" ACTION=cd rb "$BROWSER_TARGET"
        [[ $PWD == "$BROWSER_TARGET" ]]
        START="$BROWSER_TARGET" ACTION=open rb "$BROWSER_TARGET"
        [[ -f "$BROWSER_TARGET/opened" ]]
        [[ -z $(find "$XDG_RUNTIME_DIR" -name "renorm-rb.*" -print -quit) ]]
    ' -- "$repo/config/shell/init.zsh" "$temp/project"
else
(
    # Model the installed shell link and reload it after replacing the old init.
    mkdir "$temp/shell checkout"
    ln -s "$temp/shell checkout" "$temp/installed-shell"
    printf 'y() { :; }\n' >"$temp/shell checkout/init.bash"
    source "$temp/installed-shell/init.bash"
    alias y='printf user-alias'
    cp "$repo/config/shell/init.bash" "$temp/shell checkout/init.bash"
    source "$temp/shell checkout/init.bash"
    [[ -z $(declare -F y) && -z $(declare -F ry) ]]
    [[ $(alias y) == "alias y='printf user-alias'" ]]
    y() { printf user-function; }
    source "$temp/installed-shell/init.bash"
    [[ $(y) == user-function ]]

    mkdir "$temp/browser target"
    renorm() {
        case $1 in
            _browse)
                [[ $3 == "$start" ]] || return 1
                if [[ -n $test_action ]]; then
                    printf '%s\0%s\0' "$test_action" "$temp/browser target" >"$2"
                fi
                ;;
            --)
                [[ $2 == "$temp/browser target" ]] || return 1
                opened=1
                ;;
            *) return 1 ;;
        esac
    }
    start=. test_action=
    rb
    [[ $PWD == "$temp/project" ]]
    start="$temp/browser target" test_action=cd
    rb "$start"
    [[ $PWD == "$start" ]]
    test_action=open opened=0
    rb "$start"
    [[ $opened == 1 ]]
    [[ -z $(find "$XDG_RUNTIME_DIR" -name 'renorm-rb.*' -print -quit) ]]
)
fi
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
    if [[ $key == Q ]]; then result="$temp/selection-cancel"; fi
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
RENORM_ROOT="$repo" RENORM_TEST_FEATURES_LUA="$repo/tests/features-config.lua" \
    nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua dofile(vim.env.RENORM_TEST_FEATURES_LUA)'
test ! -e "$temp/project/.nvimlog"
