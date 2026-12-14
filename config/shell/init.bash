# Sourced by Bash. The parent shell performs the directory change.
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) export PATH="$HOME/.local/bin:$PATH" ;;
esac

# A shell reloading this file may still have the old RenormTerm function.
if declare -F y >/dev/null && (
    shopt -s extdebug
    read -r _ _ source_file < <(declare -F y)
    [[ $source_file -ef ${BASH_SOURCE[0]} ]]
); then
    unset -f y
fi

function __renorm_shell_browse {
    local result selection action="" directory="" status=0 temp_dir=${XDG_RUNTIME_DIR:-}
    [[ $temp_dir == /* && -d $temp_dir ]] || temp_dir=${TMPDIR:-}
    [[ $temp_dir == /* && -d $temp_dir ]] || temp_dir=/tmp
    result=$(mktemp -d "$temp_dir/renorm-rb.XXXXXX") || return
    selection=$result/selection
    command renorm _browse "$selection" "${1:-.}" || status=$?
    if [[ $status -eq 0 && -f $selection ]]; then
        { IFS= read -r -d '' action && IFS= read -r -d '' directory; } < "$selection" || status=1
    fi
    rm -f -- "$selection"
    rmdir -- "$result"
    if [[ $status -eq 0 ]]; then
        case $action in
            cd) builtin cd -- "$directory"; return ;;
            open) command renorm -- "$directory"; return ;;
        esac
    fi
    return "$status"
}

function __renorm_function_ours {
    # Only functions defined by this init file are ours; user wrappers may
    # legitimately call renorm browse or renorm projects.
    local source
    ( shopt -s extdebug
      read -r _ _ source < <(declare -F "$1") || exit 1
      [[ $source -ef ${BASH_SOURCE[0]} ]] )
}

function __renorm_can_define_renorm {
    alias renorm >/dev/null 2>&1 && return 1
    if declare -F renorm >/dev/null; then __renorm_function_ours renorm; return; fi
    return 0
}

function __renorm_can_define_shortcut {
    local name=$1
    alias "$name" >/dev/null 2>&1 && return 1
    if declare -F "$name" >/dev/null; then __renorm_function_ours "$name"; return; fi
    ! command -v "$name" >/dev/null 2>&1
}

if __renorm_can_define_renorm; then
    function renorm {
        if [[ ${1-} == browse ]]; then
            if [[ $# -eq 1 ]]; then
                shift
                __renorm_shell_browse
                return
            fi
            if [[ $# -eq 2 && ${2-} != -* ]]; then
                shift
                __renorm_shell_browse "$1"
                return
            fi
            if [[ $# -eq 2 && ${2-} == -- ]]; then
                __renorm_shell_browse
                return
            fi
            if [[ $# -eq 3 && ${2-} == -- ]]; then
                shift 2
                __renorm_shell_browse "$1"
                return
            fi
        fi
        command renorm "$@"
    }
    if __renorm_can_define_shortcut rp; then
        function rp { renorm projects "$@"; }
    else
        printf '%s\n' "RenormTerm: keeping the existing rp command; rp was not installed." >&2
    fi
    if __renorm_can_define_shortcut rb; then
        function rb { renorm browse "$@"; }
    else
        printf '%s\n' "RenormTerm: keeping the existing rb command; rb was not installed." >&2
    fi
else
    printf '%s\n' "RenormTerm: keeping the existing renorm alias or function; rp/rb were not installed." >&2
fi

if [[ -n ${RENORM_ZOXIDE:-} && -x $RENORM_ZOXIDE ]] && ! declare -F __zoxide_z >/dev/null; then
    eval "$("$RENORM_ZOXIDE" init bash)"
fi
if [[ -n ${RENORM_FZF:-} && -x $RENORM_FZF ]] && ! declare -F __fzf_select__ >/dev/null; then
    source <("$RENORM_FZF" --bash)
fi
