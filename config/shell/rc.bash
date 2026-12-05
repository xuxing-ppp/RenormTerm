# The Readline observer is already loaded. Restore the user's own preload
# environment before sourcing their rc so child processes never inherit it.
if [[ -n ${RENORM_READLINE_STATE:-} ]]; then
    if [[ -n ${RENORM_READLINE_ORIGINAL_LD_PRELOAD:-} ]]; then
        export LD_PRELOAD=$RENORM_READLINE_ORIGINAL_LD_PRELOAD
    else
        unset LD_PRELOAD
    fi
    unset RENORM_READLINE_STATE RENORM_READLINE_ORIGINAL_LD_PRELOAD
fi

[[ ! -r "$HOME/.bashrc" ]] || source "$HOME/.bashrc"
source "$RENORM_ROOT/config/shell/init.bash"
if [[ -n ${RENORM_PYTHON_ENV:-} ]]; then
    if [[ -d "$RENORM_PYTHON_ENV/conda-meta" ]] && type conda >/dev/null 2>&1; then
        conda activate "$RENORM_PYTHON_ENV"
    elif [[ -r "$RENORM_PYTHON_ENV/bin/activate" ]]; then
        source "$RENORM_PYTHON_ENV/bin/activate"
    else
        printf 'RenormTerm: interpreter environment unavailable: %s\n' "$RENORM_PYTHON_ENV" >&2
    fi
    unset RENORM_PYTHON_ENV
fi

if [[ -n ${RENORM_TERMINAL_MARKER:-} ]]; then
    source "$RENORM_ROOT/config/shell/terminal.bash"
fi
