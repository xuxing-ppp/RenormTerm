if [[ $RENORM_USER_ZDOTDIR_SET == 1 ]]; then
    export ZDOTDIR=$RENORM_USER_ZDOTDIR
else
    unset ZDOTDIR
fi
unset RENORM_USER_ZDOTDIR RENORM_USER_ZDOTDIR_SET
# Zsh defaults HISTFILE under the wrapper ZDOTDIR. Keep history in stable
# user state; an explicit HISTFILE from user startup still wins below.
if [[ -z ${HISTFILE:-} || $HISTFILE == "$RENORM_ROOT/config/shell/zsh/.zsh_history" ]]; then
    HISTFILE=${RENORM_ZSH_HISTORY:-$HOME/.zsh_history}
fi
unset RENORM_ZSH_HISTORY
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
