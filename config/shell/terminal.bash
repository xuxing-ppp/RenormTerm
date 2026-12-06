# Loaded after the user's rc and initial interpreter activation.
__renorm_checkpoint() {
    local phase=$1 temp=$RENORM_TERMINAL_MARKER.$BASHPID
    if [[ $phase == idle ]]; then
        if [[ $- != *m* || ${PS0-} != *'$(__renorm_checkpoint busy '* ||
              -n $(trap -p EXIT DEBUG RETURN) ]]; then
            phase=unknown
        fi
    fi
    (
        umask 077
        # The former interpreter slot stays in the wire format as an empty field.
        printf '2\0%s\0%s\0%s\0%s\0\0' "$$" "$phase" "$EPOCHREALTIME" "$PWD"
    ) > "$temp" || return
    # Use the interactive shell's job table, including suspended jobs.
    if [[ $phase == idle ]]; then
        jobs -p >> "$temp" || return
    fi
    command -p mv -fT -- "$temp" "$RENORM_TERMINAL_MARKER"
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
