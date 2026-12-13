# B3 PowerShell completion. Original B3 script.
# Dot-source it from your PowerShell profile ($PROFILE):
#   . "$HOME\B3\scripts\completions\b3.ps1"
# Then Tab completes subcommands and flags after B3 (or b3).

Register-ArgumentCompleter -CommandName @('B3', 'b3', 'B3.cmd', 'b3.cmd') -Native -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)
    $subcommands = @{
        setup = 'Run first-time setup'; model = 'Show or change the model'
        doctor = 'Check the B3 installation'; gateway = 'Manage the messaging gateway'
        cron = 'Manage scheduled jobs'; update = 'Check for and apply updates'
        upgrade = 'Upgrade B3 to the latest version'; help = 'Show help'
        version = 'Show the B3 version'
    }
    $flags = @('-h', '--help', '--version', '--check', '--platform', '--continue',
        '--no-upgrade', '--ask', '--model', '--base-url', '--temperature',
        '--stream', '--no-stream')
    $second = @{
        gateway = @('setup', 'start', 'stop', 'restart', 'status', '--help')
        cron = @('list', 'add', 'remove', 'delete', 'run', 'pause', 'resume', '--help')
        model = @('list', 'show', 'set', '--help')
        setup = @('--help'); doctor = @('--help')
        update = @('--help'); upgrade = @('--help')
    }
    $words = @($commandAst.CommandElements | ForEach-Object { $_.ToString() })
    # A flag that takes a value: offer nothing, the user types it.
    if ($words.Count -ge 2 -and $words[-1] -in @('--ask', '--model', '--base-url', '--temperature')) { return }
    if ($wordToComplete -like '-*') {
        $flags | Where-Object { $_ -like "$wordToComplete*" } | ForEach-Object {
            [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterName', $_) }
        return
    }
    if ($words.Count -le 2) {
        $subcommands.Keys | Where-Object { $_ -like "$wordToComplete*" } | Sort-Object | ForEach-Object {
            [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $subcommands[$_]) }
        return
    }
    if ($second.ContainsKey($words[1])) {
        $second[$words[1]] | Where-Object { $_ -like "$wordToComplete*" } | ForEach-Object {
            [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_) }
    }
}
