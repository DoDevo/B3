# B3 bash completion. Original B3 script; source it from ~/.bashrc:
#   source /path/to/B3/scripts/completions/b3.bash
# Works for both spellings of the command: B3 and b3.

_b3_complete() {
    local cur prev words cword
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"
    prev="${COMP_WORDS[COMP_CWORD-1]}"
    local subcommands="setup model doctor gateway cron update upgrade help version"
    local flags="-h --help --version --check --platform --continue --no-upgrade --ask --model --base-url --temperature --stream --no-stream"
    local gateway_words="setup start stop restart status"
    local cron_words="list add remove delete run pause resume"
    local model_words="list show set"
    local setup_words="--help"
    # Flags that take a value: let the user type it freely.
    case "$prev" in
        --ask|--model|--base-url|--temperature) return 0 ;;
    esac
    if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "$flags" -- "$cur") )
        return 0
    fi
    # Second word: a subcommand (or a flag, handled above).
    if [[ $COMP_CWORD -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "$subcommands $flags" -- "$cur") )
        return 0
    fi
    # Third word: words belonging to the chosen subcommand.
    case "${COMP_WORDS[1]}" in
        gateway) COMPREPLY=( $(compgen -W "$gateway_words --help" -- "$cur") ) ;;
        cron)    COMPREPLY=( $(compgen -W "$cron_words --help" -- "$cur") ) ;;
        model)   COMPREPLY=( $(compgen -W "$model_words --help" -- "$cur") ) ;;
        setup)   COMPREPLY=( $(compgen -W "$setup_words" -- "$cur") ) ;;
        doctor|update|upgrade) COMPREPLY=( $(compgen -W "--help" -- "$cur") ) ;;
        *) COMPREPLY=( $(compgen -W "$flags" -- "$cur") ) ;;
    esac
    return 0
}

complete -F _b3_complete B3
complete -F _b3_complete b3
