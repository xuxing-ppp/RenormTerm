# Sourced by Bash. The parent shell performs the directory change.
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) export PATH="$HOME/.local/bin:$PATH" ;;
esac

y() {
    local result selection action="" directory="" status=0
    result=$(mktemp -d "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/renorm-y.XXXXXX") || return
    selection=$result/selection
    renorm _browse "$selection" "${1:-.}" || status=$?
    if [[ $status -eq 0 && -f $selection ]]; then
        { IFS= read -r -d '' action && IFS= read -r -d '' directory; } < "$selection" || status=1
    fi
    rm -f -- "$selection"
    rmdir -- "$result"
    if [[ $status -eq 0 ]]; then
        case $action in
            cd) builtin cd -- "$directory"; return ;;
            open) renorm -- "$directory"; return ;;
        esac
    fi
    return "$status"
}

if command -v zoxide >/dev/null && ! declare -F __zoxide_z >/dev/null; then
    eval "$(zoxide init bash)"
fi
if command -v fzf >/dev/null && ! declare -F __fzf_select__ >/dev/null; then
    source <(fzf --bash)
fi
