# Sourced by Bash. The parent shell performs the directory change.
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) export PATH="$HOME/.local/bin:$PATH" ;;
esac

y() {
    local workspace_result workspace_dir workspace_status
    workspace_result=$(mktemp -d "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/renorm-y.XXXXXX") || return
    renorm _browse "$workspace_result/selection" "${1:-.}"
    workspace_status=$?
    if [[ $workspace_status -eq 0 && -f "$workspace_result/selection" ]] &&
       IFS= read -r -d '' workspace_dir < "$workspace_result/selection" &&
       [[ -d "$workspace_dir" ]]; then
        builtin cd -- "$workspace_dir"
        workspace_status=$?
    fi
    rm -f -- "$workspace_result/selection"
    rmdir -- "$workspace_result"
    return "$workspace_status"
}

if command -v zoxide >/dev/null && ! declare -F __zoxide_z >/dev/null; then
    eval "$(zoxide init bash)"
fi
if command -v fzf >/dev/null && ! declare -F __fzf_select__ >/dev/null; then
    source <(fzf --bash)
fi
