#!/bin/bash
set -euo pipefail

if [[ ${RENORM_TEST_FIXTURE:-} == 1 ]]; then
    case "$1" in
        _terminal_list) cat "$RENORM_WORKSPACE_STATE/terminals.json" ;;
        _terminal_client) exec cat ;;
        _terminal_history) printf 'history line 1\nhistory line 2\nhistory line 3\n' ;;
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
trap 'if [[ -n ${swap_child:-} ]]; then kill -9 "$swap_child" 2>/dev/null || true; wait "$swap_child" 2>/dev/null || true; fi; rm -rf -- "$temp"' EXIT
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
for scenario in fresh empty file split tree; do
    case "$scenario" in
        fresh) printf '[]\n' >"$temp/state/terminals.json" ;;
        empty) printf '{"version":3,"tabs":[],"files":[]}\n' >"$temp/state/layout.json"
               printf '[]\n' >"$temp/state/terminals.json" ;;
        file) printf '{"tabs":[["leaf",{"file":"%s/restored.txt"}]],"files":[]}\n' "$PWD" >"$temp/state/layout.json"
              printf '[]\n' >"$temp/state/terminals.json" ;;
        split) printf '{"tabs":[["row",[["leaf",{"file":"%s/restored.txt"},40,20,true],["leaf",{"file":"%s/second.txt"}]]]],"files":[]}\n' \
            "$PWD" "$PWD" >"$temp/state/layout.json"
            printf '[]\n' >"$temp/state/terminals.json" ;;
        tree) printf '{"version":3,"tabs":[],"files":[],"tree":{"visible":true}}\n' >"$temp/state/layout.json"
              printf '[]\n' >"$temp/state/terminals.json" ;;
    esac
    RENORM_TEST_SPACE="$scenario" RENORM_TEST_SPACE_LUA="$repo/tests/workspace-space.lua" \
        RENORM_TEST_TERMINAL_ID=tree-terminal-0001 \
        nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_SPACE_LUA)'
done
rm -f -- "$temp/state/layout.json" restored.txt second.txt
if [[ ${RENORM_TEST_SPACE_ONLY:-} == 1 ]]; then exit; fi
# A real swap conflict must isolate one leaf without overwriting the layout.
printf 'swapped original\n' >swapped.txt
printf 'normal file\n' >normal.txt
command nvim --headless -u NONE -i NONE \
    -c 'set swapfile' -c 'edit swapped.txt' -c 'call setline(1, "changed in swap")' \
    -c 'call writefile([], "swap-ready")' -c 'sleep 60' >"$temp/log/swap-child.log" 2>&1 &
swap_child=$!
for _ in $(seq 1 50); do
    [[ -f swap-ready ]] && break
    sleep 0.1
done
if [[ ! -f swap-ready ]]; then
    kill -9 "$swap_child" 2>/dev/null || true
    wait "$swap_child" 2>/dev/null || true
    echo "swap fixture did not become ready" >&2
    exit 1
fi
kill -9 "$swap_child" 2>/dev/null || true
wait "$swap_child" 2>/dev/null || true
swap_child=
swap_file=$(find "$XDG_STATE_HOME" -name '*swapped.txt.swp' -print -quit)
if [[ -z $swap_file ]]; then
    echo "swap fixture missing" >&2
    exit 1
fi
printf '{"version":4,"tabs":[["row",[["leaf",{"file":"%s/swapped.txt","cursor":[5,2]},40,20,true],["leaf",{"file":"%s/normal.txt"}]]]],"files":[]}\n' \
    "$PWD" "$PWD" >"$temp/state/layout.json"
printf '[]\n' >"$temp/state/terminals.json"
set +e
RENORM_TEST_SWAP=1 RENORM_TEST_SWAP_FILE="$swap_file" \
    command nvim --headless -i NONE -u "$repo/config/nvim/init.lua" \
    -c 'lua dofile(vim.env.RENORM_TEST_LUA)' >"$temp/log/swap-output" 2>&1
swap_status=$?
set -e
cat "$temp/log/swap-output"
if (( swap_status )); then exit "$swap_status"; fi
rm -f -- "$swap_file" swap-ready swapped.txt normal.txt "$temp/state/layout.json"
printf '[]\n' >"$temp/state/terminals.json"
if [[ ${RENORM_TEST_SWAP_ONLY:-} == 1 ]]; then exit; fi
mkdir -p "$temp/shellhome"
HOME="$temp/shellhome" RENORM_TEST_NATIVE=1 \
    nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
printf '[]\n' >"$temp/state/terminals.json"
rm -f -- "$temp/state/layout.json"
HOME="$temp/shellhome" RENORM_TEST_FILE_TABS=1 \
    nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
rm -f -- "$temp/state/layout.json"
RENORM_TEST_PREVIEW_LUA="$repo/tests/preview-unit.lua" \
    nvim --headless -i NONE -n -u NONE -c "set rtp+=$repo/config/nvim" \
    -c 'lua local ok, err = xpcall(dofile, debug.traceback, vim.env.RENORM_TEST_PREVIEW_LUA); if not ok then io.stderr:write(err, "\n"); vim.cmd.cquit() end; vim.cmd("qa!")'
mkdir -p "$temp/icons-config/renormterm"
printf '{"version":1,"tab_icons":false}\n' >"$temp/icons-config/renormterm/settings.json"
XDG_CONFIG_HOME="$temp/icons-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua assert(vim.g.renorm_tab_icons == false); local e=require("renorm.settings").effective(); assert(e.tab_icons.source=="store"); print("Tab icon setting passed.")' -c qa
printf 'vim.g.renorm_tab_icons = true\n' >"$temp/icons-config/renormterm/local.lua"
XDG_CONFIG_HOME="$temp/icons-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua assert(vim.g.renorm_tab_icons == true); local e=require("renorm.settings").effective(); assert(e.tab_icons.source=="local.lua"); print("Tab icon override passed.")' -c qa
rm -rf -- "$temp/icons-config"
mkdir -p "$temp/theme-config/renormterm"
printf '{"version":1,"menu_theme":"light"}\n' >"$temp/theme-config/renormterm/settings.json"
XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua local function bg(name) return vim.api.nvim_get_hl(0,{name=name}).bg end; assert(vim.o.background=="light"); local light, light_snacks = bg("Normal"), bg("SnacksPicker"); local light_status, light_tree = bg("RenormStatusActive"), bg("RenormTreeCursorActive"); assert(type(light)=="number" and type(light_snacks)=="number" and type(light_status)=="number" and type(light_tree)=="number"); local s=require("renorm.settings"); local e=s.effective(); assert(e.theme.value=="light" and e.theme.stored=="light" and e.theme.source=="store"); s.apply_theme("dark"); assert(vim.o.background=="dark" and bg("Normal")~=light and bg("SnacksPicker")~=light_snacks and bg("RenormStatusActive")~=light_status and bg("RenormTreeCursorActive")~=light_tree and bg("SnacksPicker")<0x808080); s.apply_theme("light"); assert(bg("Normal")==light and bg("SnacksPicker")==light_snacks and bg("RenormStatusActive")==light_status and bg("RenormTreeCursorActive")==light_tree); print("Editor theme appearance passed.")' -c qa
printf 'vim.o.background = "dark"\n' >"$temp/theme-config/renormterm/local.lua"
XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua assert(vim.o.background=="dark"); local e=require("renorm.settings").effective(); assert(e.theme.value=="dark" and e.theme.stored=="light" and e.theme.source=="local.lua"); assert(vim.api.nvim_get_hl(0,{name="SnacksPicker"}).bg < 0x808080); print("Editor theme override passed.")' -c qa
printf 'vim.o.background = "light"\n' >"$temp/theme-config/renormterm/local.lua"
XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua assert(vim.o.background=="light"); local e=require("renorm.settings").effective(); assert(e.theme.value=="light" and e.theme.stored=="light" and e.theme.source=="local.lua"); print("Same-value editor theme override passed.")' -c qa
RENORM_MENU_THEME=dark XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua assert(vim.o.background=="light"); local e=require("renorm.settings").effective(); assert(e.theme.value=="light" and e.theme.stored=="light" and e.theme.source=="local.lua"); print("Combined editor and environment theme override passed.")' -c qa
printf 'vim.o.background = "dark"\nerror("local override failed")\n' >"$temp/theme-config/renormterm/local.lua"
set +e
XDG_CONFIG_HOME="$temp/theme-config" command nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua local s=require("renorm.settings"); assert(s.override_options==nil and s.override_pending~=true); assert(s.effective().theme.source=="local.lua"); print("Local override error boundary passed.")' -c qa >"$temp/log/theme-override-error" 2>&1
theme_override_status=$?
set -e
cat "$temp/log/theme-override-error"
if (( theme_override_status )); then exit "$theme_override_status"; fi
rg -q 'local override failed' "$temp/log/theme-override-error"
rm -f "$temp/theme-config/renormterm/local.lua"
RENORM_MENU_THEME=dark XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua assert(vim.o.background=="dark"); local e=require("renorm.settings").effective(); assert(e.theme.value=="dark" and e.theme.stored=="light" and e.theme.source=="environment"); print("Environment theme passed.")' -c qa
RENORM_MENU_THEME=light XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua assert(vim.o.background=="light"); local e=require("renorm.settings").effective(); assert(e.theme.value=="light" and e.theme.stored=="light" and e.theme.source=="environment"); print("Same-value environment theme passed.")' -c qa
XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua local s=require("renorm.settings"); assert(vim.o.background=="light"); s.apply_theme("dark"); local e=s.effective(); assert(e.theme.value=="dark" and e.theme.stored=="light" and e.theme.source=="store"); print("Stale runtime theme provenance passed.")' -c qa
XDG_CONFIG_HOME="$temp/theme-config" nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" \
    -c 'lua local e=require("renorm.settings").effective(); assert(e.theme.value=="light" and e.theme.stored=="light" and e.theme.source=="store"); print("Second workspace sharing the settings store passed.")' -c qa
rm -rf -- "$temp/theme-config"
for mode in approved; do
    printf '[]\n' >"$temp/state/terminals.json"
    rm -f -- "$temp/state/layout.json"
    HOME="$temp/shellhome" RENORM_TEST_QUIT=$mode \
        nvim --headless -i NONE -n -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
done
printf '[]\n' >"$temp/state/terminals.json"
rm -f -- "$temp/state/layout.json"
# Tab-drag feedback is its own editor scenario. Give it a clean scenario root so
# state left by the file-tab/preview scenarios cannot alter drag rendering.
(
    drag="$temp/drag"
    mkdir -m 700 "$drag" "$drag/project" "$drag/state" "$drag/runtime" "$drag/log"
    git init -q "$drag/project"
    printf '[]\n' >"$drag/state/terminals.json"
    cd "$drag/project"
    RENORM_WORKSPACE_STATE="$drag/state" RENORM_STATE="$drag/state/renormterm" \
    RENORM_CACHE="$drag/cache/renormterm" XDG_CONFIG_HOME="$drag/config" \
    XDG_DATA_HOME="$drag/data" XDG_STATE_HOME="$drag/state" \
    XDG_CACHE_HOME="$drag/cache" XDG_RUNTIME_DIR="$drag/runtime" \
    TMPDIR="$drag" NVIM_LOG_FILE="$drag/log/nvim.log" \
    RENORM_TEST_TAB_DRAG=1 nvim --headless -i NONE -n \
        -u "$repo/config/nvim/init.lua" -c 'lua dofile(vim.env.RENORM_TEST_LUA)'
)
if [[ ${RENORM_TEST_TAB_DRAG_ONLY:-} == 1 ]]; then exit; fi
RENORM_TEST_YANK_LUA="$repo/tests/yank-restore.lua" \
    nvim --headless -i NONE -n -u NONE -c 'lua dofile(vim.env.RENORM_TEST_YANK_LUA)'
RENORM_TEST_SYNC_LUA="$repo/tests/sync-unit.lua" \
    nvim --headless -i NONE -n -u NONE -c "set rtp+=$repo/config/nvim" \
    -c 'lua local ok, err = xpcall(dofile, debug.traceback, vim.env.RENORM_TEST_SYNC_LUA); if not ok then io.stderr:write(err, "\n"); vim.cmd.cquit() end; vim.cmd("qa!")'
python3 -B "$repo/tests/tinymist-sync.py"
RENORM_TEST_TINYMIST_LUA="$repo/tests/tinymist-lifecycle.lua" \
    nvim --headless -i NONE -n -u NONE -c "set rtp+=$repo/config/nvim" \
    -c 'lua local ok, err = xpcall(dofile, debug.traceback, vim.env.RENORM_TEST_TINYMIST_LUA); if not ok then io.stderr:write(err, "\n"); vim.cmd.cquit() end; vim.cmd("qa!")'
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
    projects) touch "$PROJECT_PICKED" ;;
    browse) [ "$2" = --help ] || exit 1 ;;
    *) exit 1 ;;
esac
SH
    chmod 700 "$temp/shellhome/.local/bin/renorm"
    HOME="$temp/shellhome" BROWSER_TARGET="$temp/browser target" \
        PROJECT_PICKED="$temp/project-picked" /bin/zsh -fc '
        set -e
        source "$1"
        source "$1"
        [[ ${#${(M)path:#$HOME/.local/bin}} -eq 1 ]]
        START=. ACTION= renorm browse
        [[ $PWD == "$2" ]]
        START=. ACTION= rb
        [[ $PWD == "$2" ]]
        START="$BROWSER_TARGET" ACTION=cd renorm browse "$BROWSER_TARGET"
        [[ $PWD == "$BROWSER_TARGET" ]]
        cd "$2"
        START="$BROWSER_TARGET" ACTION=cd rb "$BROWSER_TARGET"
        [[ $PWD == "$BROWSER_TARGET" ]]
        START="$BROWSER_TARGET" ACTION=cd renorm browse -- "$BROWSER_TARGET"
        [[ $PWD == "$BROWSER_TARGET" ]]
        START="$BROWSER_TARGET" ACTION=open rb "$BROWSER_TARGET"
        [[ -f "$BROWSER_TARGET/opened" ]]
        rp
        [[ -f "$PROJECT_PICKED" ]]
        renorm browse --help
        [[ -z $(find "$XDG_RUNTIME_DIR" -name "renorm-rb.*" -print -quit) ]]
        (
            unfunction rp
            alias rp="print user-rp"
            source "$1" 2>/dev/null
            [[ $(alias rp) == *"print user-rp"* ]]
            [[ -z ${functions[rp]} ]]
        )
        (
            rb() { print user-rb }
            source "$1" 2>/dev/null
            [[ $(rb) == user-rb ]]
        )
        (
            renorm() { command renorm projects "$@" }
            rp() { command renorm projects "$@" }
            rb() { command renorm browse "$@" }
            source "$1" 2>/dev/null
            [[ $functions[renorm] == *"command renorm projects"* ]]
            [[ $functions[rp] == *"command renorm projects"* ]]
            [[ $functions[rb] == *"command renorm browse"* ]]
        )
        (
            unfunction rp
            mkdir "$3"
            printf "#!/bin/sh\nexit 0\n" >"$3/rp"
            chmod 700 "$3/rp"
            path=("$3" $path)
            rehash
            source "$1" 2>/dev/null
            [[ -z ${functions[rp]} ]]
            [[ $(whence -p rp) == "$3/rp" ]]
        )
        (
            unfunction renorm rp rb 2>/dev/null || true
            mkdir "$3/legacy"
            printf "%s\n" "function rb { renorm _browse \"\$@\" }" >"$3/legacy/init.zsh"
            source "$3/legacy/init.zsh"
            command cp "$1" "$3/legacy/init.zsh"
            source "$3/legacy/init.zsh" 2>/dev/null
            [[ $functions[rb] == *"renorm browse"* ]]
        )
    ' -- "$repo/config/shell/init.zsh" "$temp/project" "$temp/zsh-external"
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

    mkdir "$temp/browser target" "$temp/shellbin"
    cat >"$temp/shellbin/renorm" <<'SH'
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
    projects) touch "$PROJECT_PICKED" ;;
    browse) [ "$2" = --help ] || exit 1 ;;
    *) exit 1 ;;
esac
SH
    chmod 700 "$temp/shellbin/renorm"
    mkdir -p "$temp/shellhome"
    export HOME="$temp/shellhome"
    PATH="$temp/shellbin:$PATH"
    BROWSER_TARGET="$temp/browser target"
    PROJECT_PICKED="$temp/project-picked"
    export BROWSER_TARGET PROJECT_PICKED
    START=. ACTION= renorm browse
    [[ $PWD == "$temp/project" ]]
    START=. ACTION= rb
    [[ $PWD == "$temp/project" ]]
    START="$BROWSER_TARGET" ACTION=cd renorm browse "$BROWSER_TARGET"
    [[ $PWD == "$BROWSER_TARGET" ]]
    cd "$temp/project"
    START="$BROWSER_TARGET" ACTION=cd rb "$BROWSER_TARGET"
    [[ $PWD == "$BROWSER_TARGET" ]]
    START="$BROWSER_TARGET" ACTION=cd renorm browse -- "$BROWSER_TARGET"
    [[ $PWD == "$BROWSER_TARGET" ]]
    START="$BROWSER_TARGET" ACTION=open rb "$BROWSER_TARGET"
    [[ -f "$BROWSER_TARGET/opened" ]]
    rp
    [[ -f "$PROJECT_PICKED" ]]
    renorm browse --help
    [[ -z $(find "$XDG_RUNTIME_DIR" -name 'renorm-rb.*' -print -quit) ]]
    source "$temp/installed-shell/init.bash"
    START=. ACTION= rb
    rp
    [[ -z $(find "$XDG_RUNTIME_DIR" -name 'renorm-rb.*' -print -quit) ]]
    (
        unset -f rp
        alias rp='printf user-rp'
        source "$temp/installed-shell/init.bash" 2>/dev/null
        [[ $(alias rp) == "alias rp='printf user-rp'" ]]
        [[ -z $(declare -F rp) ]]
    )
    (
        rb() { printf user-rb; }
        source "$temp/installed-shell/init.bash" 2>/dev/null
        [[ $(rb) == user-rb ]]
    )
    (
        renorm() { command renorm projects "$@"; }
        rp() { command renorm projects "$@"; }
        rb() { command renorm browse "$@"; }
        source "$temp/installed-shell/init.bash" 2>/dev/null
        [[ $(declare -f renorm) == *'command renorm projects "$@"'* ]]
        [[ $(declare -f rp) == *'command renorm projects "$@"'* ]]
        [[ $(declare -f rb) == *'command renorm browse "$@"'* ]]
    )
    (
        unset -f rp
        mkdir "$temp/bash-external"
        printf '#!/bin/sh\nexit 0\n' >"$temp/bash-external/rp"
        chmod 700 "$temp/bash-external/rp"
        PATH="$temp/bash-external:$PATH"
        hash -r
        source "$temp/installed-shell/init.bash" 2>/dev/null
        [[ -z $(declare -F rp) ]]
        [[ $(command -v rp) == "$temp/bash-external/rp" ]]
    )
    (
        unset -f renorm rp rb
        mkdir "$temp/bash-legacy"
        printf 'rb() { renorm _browse "$@"; }\n' >"$temp/bash-legacy/init.bash"
        source "$temp/bash-legacy/init.bash"
        cp "$temp/shell checkout/init.bash" "$temp/bash-legacy/init.bash"
        source "$temp/bash-legacy/init.bash" 2>/dev/null
        [[ $(declare -f rb) == *"renorm browse"* ]]
    )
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
    -c 'lua local ok, err = xpcall(dofile, debug.traceback, vim.env.RENORM_TEST_FEATURES_LUA); if not ok then io.stderr:write(err, "\n"); vim.cmd.cquit() end'
test ! -e "$temp/project/.nvimlog"
