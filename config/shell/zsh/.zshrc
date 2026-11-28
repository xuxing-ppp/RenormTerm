if [[ $RENORM_USER_ZDOTDIR_SET == 1 ]]; then
    export ZDOTDIR=$RENORM_USER_ZDOTDIR
else
    unset ZDOTDIR
fi
unset RENORM_USER_ZDOTDIR RENORM_USER_ZDOTDIR_SET
[[ ! -r ${ZDOTDIR:-$HOME}/.zshrc ]] || source "${ZDOTDIR:-$HOME}/.zshrc"
source "$RENORM_ROOT/config/shell/init.zsh"

if [[ -n ${RENORM_PYTHON_ENV:-} ]]; then
    if [[ -d $RENORM_PYTHON_ENV/conda-meta ]] && (( $+functions[conda] )); then
        [[ ${CONDA_PREFIX:-} == "$RENORM_PYTHON_ENV" ]] || conda activate "$RENORM_PYTHON_ENV"
    elif [[ -r $RENORM_PYTHON_ENV/bin/activate ]]; then
        [[ ${VIRTUAL_ENV:-} == "$RENORM_PYTHON_ENV" ]] || source "$RENORM_PYTHON_ENV/bin/activate"
    else
        print -u2 -r -- "RenormTerm: interpreter environment unavailable: $RENORM_PYTHON_ENV"
    fi
fi
unset RENORM_PYTHON_ENV

autoload -Uz add-zsh-hook
function _renorm_checkpoint {
    local marker=$RENORM_TERMINAL_MARKER.$$
    (umask 077; printf '%s\0%s\0%s\0' "$$" "$PWD" "${VIRTUAL_ENV:-${CONDA_PREFIX:-}}" > "$marker") &&
      command mv -f -- "$marker" "$RENORM_TERMINAL_MARKER"
    return 0
}
add-zsh-hook precmd _renorm_checkpoint
add-zsh-hook zshexit _renorm_checkpoint
