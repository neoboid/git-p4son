# Bash completion for "jj p4son", the jj alias that runs git-p4son.
#
# Completes the words after "p4son", or any jj alias that runs git-p4son, through "git-p4son complete", and hands every
# other jj completion to jj's own completer, so load it after jj's completion setup.
#
# Installation (pip install):
#   Add to ~/.bashrc, after jj's completion:
#     source $(git-p4son completion bash --jj)
#
# Installation (from repo):
#   Add to ~/.bashrc, after jj's completion:
#     source /path/to/git-p4son/git_p4son/completions/git-p4son-jj.bash

source "$(dirname "${BASH_SOURCE[0]}")/git-p4son.bash"

# Whether $1 is a jj alias that runs git-p4son, as init's p4son does; jj is asked about any other word once a shell.
__git_p4son_is_jj_alias() {
    [[ $1 == p4son ]] && return 0
    # bash 3.2 has no associative arrays: the words asked about, each as " word=y " or " word=n ".
    case "$__git_p4son_jj_known" in
        *" $1=y "*) return 0 ;;
        *" $1=n "*) return 1 ;;
    esac
    local definition answer=n
    local runs='\["util","exec","--",("git","p4son"|"[^"]*git-p4son(\.exe)?")\]'
    # The name as a quoted TOML key, so one like "p4.son" is a single key.
    local key=${1//\\/\\\\}
    key=${key//\"/\\\"}
    definition=$(jj --ignore-working-copy config list "aliases.\"$key\"" -T 'json(value)' 2>/dev/null)
    [[ $definition =~ $runs ]] && answer=y
    __git_p4son_jj_known="${__git_p4son_jj_known:- }$1=$answer "
    [[ $answer == y ]]
}

_git_p4son_jj() {
    local i=1
    # Skip jj's global options; bash splits "--config=x" into "--config", "=", "x".
    while (( i < COMP_CWORD )); do
        case "${COMP_WORDS[i]}" in
            -R|--repository|--at-operation|--at-op|--color|--config|--config-file)
                if [[ "${COMP_WORDS[i+1]}" == "=" ]]; then (( i += 3 )); else (( i += 2 )); fi ;;
            -*) (( i += 1 )) ;;
            *) break ;;
        esac
    done
    if (( i < COMP_CWORD )) && __git_p4son_is_jj_alias "${COMP_WORDS[i]}"; then
        # jj registers with nospace; git-p4son's candidates are whole words. bash 3.2 has no compopt.
        compopt +o nospace 2>/dev/null
        __git_p4son_complete_words "${COMP_WORDS[@]:i+1}"
    elif [[ -n "$__git_p4son_jj_original" ]]; then
        "$__git_p4son_jj_original" "$@"
    fi
}

__git_p4son_jj_register() {
    local spec
    spec=$(complete -p jj 2>/dev/null)
    if [[ -z "$spec" ]]; then
        # bash-completion loads a packaged jj completion on first use; load it now, to have one to hand over to.
        __load_completion jj 2>/dev/null || _comp_load jj 2>/dev/null || _completion_loader jj 2>/dev/null
        spec=$(complete -p jj 2>/dev/null)
    fi
    if [[ "$spec" =~ -F\ ([^ ]+) ]]; then
        # Sourced again, the hook is already in place.
        [[ "${BASH_REMATCH[1]}" == _git_p4son_jj ]] && return
        __git_p4son_jj_original=${BASH_REMATCH[1]}
        eval "${spec/-F ${BASH_REMATCH[1]}/-F _git_p4son_jj}"
    else
        complete -o bashdefault -o default -F _git_p4son_jj jj
    fi
}
__git_p4son_jj_register
