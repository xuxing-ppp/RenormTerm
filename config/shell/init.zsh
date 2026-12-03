# Source from an interactive zsh or from the private RenormTerm startup file.
if (( ! ${path[(Ie)$HOME/.local/bin]} )); then
    path=("$HOME/.local/bin" "${path[@]}")
fi

function __renorm_shell_browse {
    local result selection action="" directory="" result_code=0 temp_dir=${XDG_RUNTIME_DIR:-}
    [[ $temp_dir == /* && -d $temp_dir ]] || temp_dir=${TMPDIR:-}
    [[ $temp_dir == /* && -d $temp_dir ]] || temp_dir=/tmp
    result=$(mktemp -d "${temp_dir%/}/renorm-rb.XXXXXX") || return
    selection=$result/selection
    {
        command renorm _browse "$selection" "${1:-.}" || result_code=$?
        if (( result_code == 0 )) && [[ -f $selection ]]; then
            { IFS= read -r -d '' action && IFS= read -r -d '' directory; } < "$selection" || result_code=1
        fi
    } always {
        command rm -f -- "$selection"
        command rmdir -- "$result"
    }
    if (( result_code == 0 )); then
        case $action in
            cd) builtin cd -- "$directory"; return ;;
            open) command renorm -- "$directory"; return ;;
        esac
    fi
    return "$result_code"
}

function __renorm_function_ours {
    # Only functions defined by this init file are ours; user wrappers may
    # legitimately call renorm browse or renorm projects.
    local source=${functions_source[$1]-}
    [[ -n $source && $source -ef ${(%):-%x} ]]
}

function __renorm_can_define_renorm {
    (( $+aliases[renorm] )) && return 1
    if (( $+functions[renorm] )); then __renorm_function_ours renorm; return; fi
    return 0
}

function __renorm_can_define_shortcut {
    local name=$1
    (( $+aliases[$name] )) && return 1
    if (( $+functions[$name] )); then __renorm_function_ours "$name"; return; fi
    (( $+commands[$name] )) && return 1
    return 0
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
        function rp { renorm projects "$@" }
    else
        print -u2 -- "RenormTerm: keeping the existing rp command; rp was not installed."
    fi
    if __renorm_can_define_shortcut rb; then
        function rb { renorm browse "$@" }
    else
        print -u2 -- "RenormTerm: keeping the existing rb command; rb was not installed."
    fi
else
    print -u2 -- "RenormTerm: keeping the existing renorm alias or function; rp/rb were not installed."
fi
