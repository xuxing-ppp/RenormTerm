# Loaded after the user's rc and initial interpreter activation.
__renorm_environment() {
    local line
    while IFS= read -r line; do
        case "${line#declare -x }" in
            PWD=*|OLDPWD=*|SHLVL=*|_=*|PATH=*|CONDA_PREFIX=*|CONDA_PREFIX_[0-9]*=*|CONDA_SHLVL=*|CONDA_DEFAULT_ENV=*|CONDA_PROMPT_MODIFIER=*|VIRTUAL_ENV=*|VIRTUAL_ENV_PROMPT=*) ;;
            *) printf '%s\n' "$line" ;;
        esac
    done < <(export -p)
}

__renorm_baseline_environment=$(__renorm_environment)
__renorm_baseline_path=$PATH
__renorm_baseline_venv=${CONDA_PREFIX:-${VIRTUAL_ENV:-}}
if [[ -n $__renorm_baseline_venv ]]; then
    __renorm_baseline_path=${PATH#"$__renorm_baseline_venv/bin:"}
fi

__renorm_checkpoint() {
    local phase=$1 temp=$RENORM_TERMINAL_MARKER.$BASHPID
    local env_path=${CONDA_PREFIX:-${VIRTUAL_ENV:-}} current_path=$PATH
    if [[ $phase == idle ]]; then
        if [[ -n $env_path ]]; then current_path=${PATH#"$env_path/bin:"}; fi
        if [[ $- != *m* || ${PS0-} != *'$(__renorm_checkpoint busy '* ||
              -n $(trap -p EXIT DEBUG RETURN) || ${CONDA_SHLVL:-0} -gt 1 ||
              ( -n ${CONDA_PREFIX:-} && -n ${VIRTUAL_ENV:-} ) ||
              $current_path != "$__renorm_baseline_path" ||
              $(__renorm_environment) != "$__renorm_baseline_environment" ]]; then
            phase=unknown
        fi
    fi
    (
        umask 077
        printf '2\0%s\0%s\0%s\0%s\0%s\0' "$$" "$phase" "$EPOCHREALTIME" "$PWD" "$env_path"
    ) > "$temp" || return
    # Use the interactive shell's job table, including suspended jobs.
    if [[ $phase == idle ]]; then
        jobs -p >> "$temp" || return
    fi
    command mv -fT -- "$temp" "$RENORM_TERMINAL_MARKER"
}

__renorm_prompt() {
    local status=$?
    if shopt -q promptvars; then
        __renorm_checkpoint idle >/dev/null 2>&1 || :
    else
        __renorm_checkpoint unknown >/dev/null 2>&1 || :
    fi
    return "$status"
}

__renorm_install_prompt() {
    local declaration flags
    [[ -n $(trap -p DEBUG RETURN) ]] && return 0
    declaration=$(declare -p PROMPT_COMMAND 2>/dev/null) || declaration=
    flags=${declaration#declare -}
    flags=${flags%% *}
    [[ $flags == *[Ar]* ]] && return 0
    declaration=$(declare -p PS0 2>/dev/null) || declaration=
    flags=${declaration#declare -}
    flags=${flags%% *}
    [[ $flags == *[aAr]* ]] && return 0
    if [[ ${PS0-} != *'$(__renorm_checkpoint busy '* ]]; then
        PS0='$(__renorm_checkpoint busy 2>/dev/null || :)'${PS0-}
    fi
    PROMPT_COMMAND+=(__renorm_prompt)
}
__renorm_install_prompt
