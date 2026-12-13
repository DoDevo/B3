# B3 fish completion. Original B3 script.
# Copy to ~/.config/fish/completions/b3.fish (and B3.fish if you like),
# or source it from ~/.config/fish/config.fish.

for cmd in B3 b3
    complete -c $cmd -f
    # Subcommands, offered only as the first word.
    complete -c $cmd -n '__fish_use_subcommand' -a setup -d 'Run first-time setup'
    complete -c $cmd -n '__fish_use_subcommand' -a model -d 'Show or change the model'
    complete -c $cmd -n '__fish_use_subcommand' -a doctor -d 'Check the B3 installation'
    complete -c $cmd -n '__fish_use_subcommand' -a gateway -d 'Manage the messaging gateway'
    complete -c $cmd -n '__fish_use_subcommand' -a cron -d 'Manage scheduled jobs'
    complete -c $cmd -n '__fish_use_subcommand' -a update -d 'Check for and apply updates'
    complete -c $cmd -n '__fish_use_subcommand' -a upgrade -d 'Upgrade B3 to the latest version'
    complete -c $cmd -n '__fish_use_subcommand' -a help -d 'Show help'
    complete -c $cmd -n '__fish_use_subcommand' -a version -d 'Show the B3 version'
    # Second-level words.
    complete -c $cmd -n '__fish_seen_subcommand_from gateway' -a 'setup start stop restart status'
    complete -c $cmd -n '__fish_seen_subcommand_from cron' -a 'list add remove delete run pause resume'
    complete -c $cmd -n '__fish_seen_subcommand_from model' -a 'list show set'
    # Flags.
    complete -c $cmd -s h -l help -d 'Show help'
    complete -c $cmd -l version -d 'Show the B3 version'
    complete -c $cmd -l check -d 'Check the installation and exit'
    complete -c $cmd -l platform -d 'Show platform details and exit'
    complete -c $cmd -l continue -d 'Continue the previous session'
    complete -c $cmd -l no-upgrade -d 'Skip the automatic upgrade check'
    complete -c $cmd -l ask -r -d 'Ask one question and exit'
    complete -c $cmd -l model -r -d 'Model to use'
    complete -c $cmd -l base-url -r -d 'API base URL'
    complete -c $cmd -l temperature -r -d 'Sampling temperature'
    complete -c $cmd -l stream -d 'Stream the reply'
    complete -c $cmd -l no-stream -d 'Do not stream the reply'
end
