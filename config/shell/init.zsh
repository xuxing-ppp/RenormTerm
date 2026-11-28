# Source from an interactive zsh or from the private RenormTerm startup file.
if (( ! ${path[(Ie)$HOME/.local/bin]} )); then
    path=("$HOME/.local/bin" "${path[@]}")
fi

function rb {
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
