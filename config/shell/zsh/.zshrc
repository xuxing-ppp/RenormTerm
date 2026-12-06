if [[ $RENORM_USER_ZDOTDIR_SET == 1 ]]; then
    export ZDOTDIR=$RENORM_USER_ZDOTDIR
else
    unset ZDOTDIR
fi
unset RENORM_USER_ZDOTDIR RENORM_USER_ZDOTDIR_SET
[[ ! -r ${ZDOTDIR:-$HOME}/.zshrc ]] || source "${ZDOTDIR:-$HOME}/.zshrc"
if [[ ${HISTFILE:-} == "$RENORM_ROOT/config/shell/zsh/.zsh_history" ]]; then
    HISTFILE=${ZDOTDIR:-$HOME}/.zsh_history
fi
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
typeset -gi _renorm_checkpoint_generation=0
typeset -g _renorm_exit_phase=exited
function _renorm_checkpoint {
    local marker=$RENORM_TERMINAL_MARKER.$$
    (( ++_renorm_checkpoint_generation ))
    # The former interpreter slot stays in the wire format as an empty field.
    (umask 077; printf '%s\0' darwin-3 "$$" "$RENORM_SHELL_IDENTITY" "$1" "$_renorm_checkpoint_generation" "$PWD" \
        "" > "$marker") &&
      command mv -f -- "$marker" "$RENORM_TERMINAL_MARKER"
    return 0
}
function _renorm_prompt_checkpoint { _renorm_checkpoint prompt }
function _renorm_command_checkpoint { _renorm_checkpoint command }
function _renorm_exit_checkpoint { _renorm_checkpoint "$_renorm_exit_phase" }
add-zsh-hook precmd _renorm_prompt_checkpoint
add-zsh-hook preexec _renorm_command_checkpoint
add-zsh-hook zshexit _renorm_exit_checkpoint

# ZLE consumes requests only while editing a prompt. The generation rejects a
# delayed request after a command or prompt transition.
function _renorm_release_shell {
    local request requested token expires
    sysread -t 0 -i "$1" request 2>/dev/null || return 0
    [[ $request == <->\ *\ <->.<->$'\n' ]] || return 0
    requested=${request%% *}
    request=${request#* }
    token=${request%% *}
    expires=${${request#* }%$'\n'}
    if ! zle _renorm_release_ready; then
        (umask 077; print -r -- "$token" > "$RENORM_TERMINAL_MARKER.release-ack")
        return 0
    fi
    _renorm_exit_phase=released
    builtin exit 0
}
function _renorm_release_ready {
    [[ $requested == "$_renorm_checkpoint_generation" && -z $BUFFER && -z ${jobstates[*]} ]] || return 1
    (( PENDING == 0 && KEYS_QUEUED_COUNT == 0 && EPOCHREALTIME < expires )) || return 1
    "$RENORM_NATIVE" can-release "$RENORM_SHELL_IDENTITY" || return 1
    (( PENDING == 0 && KEYS_QUEUED_COUNT == 0 && EPOCHREALTIME < expires ))
}
if [[ -p $RENORM_TERMINAL_MARKER.release ]] && zmodload zsh/datetime zsh/system; then
    if sysopen -rw -o cloexec -u _renorm_release_fd "$RENORM_TERMINAL_MARKER.release"; then
        zle -N _renorm_release_ready
        zle -F "$_renorm_release_fd" _renorm_release_shell &&
            (umask 077; print -r -- ready > "$RENORM_TERMINAL_MARKER.release-ready")
    fi
fi
