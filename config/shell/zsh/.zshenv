# The real .zshenv runs with its original ZDOTDIR. Preserve any change it
# requests for subsequent startup files.
if [[ ${RENORM_USER_ZDOTDIR_SET:-} == 1 ]]; then
    export ZDOTDIR=$RENORM_USER_ZDOTDIR
else
    unset ZDOTDIR
fi
[[ ! -r ${ZDOTDIR:-$HOME}/.zshenv ]] || source "${ZDOTDIR:-$HOME}/.zshenv"
RENORM_USER_ZDOTDIR=${ZDOTDIR:-$HOME}
if [[ -v ZDOTDIR ]]; then RENORM_USER_ZDOTDIR_SET=1; else RENORM_USER_ZDOTDIR_SET=0; fi
export ZDOTDIR="$RENORM_ROOT/config/shell/zsh"
