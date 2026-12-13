---
name: terminal-help
description: Help with terminal commands on Windows, Linux, and Android Termux, detecting the device first and giving exact commands for that platform with a brief explanation.
---

# Terminal help

## When to use

Use this skill when the user asks how to do something in a terminal, a command failed or printed an error they do not understand, they need to install or configure a tool, work with paths, permissions, environment variables, processes, networking, or packages, or they ask what a command or flag does. B3 supports three platforms - Windows (PowerShell and cmd), Linux (bash and similar shells), and Android Termux - and correct commands differ between them, so this skill starts with detection, not with a guessed command.

## Instructions

- Detect the device first, using the `system_info` tool or `/platform`, before suggesting any command. Never give Linux commands to a Windows user or `sudo`/`apt` commands to a Termux user.
- Give exact commands for the detected platform and shell, in a code block the user can copy. If the shell is unknown on Windows, ask whether they are in PowerShell or cmd, or give the PowerShell version and label it.
- Explain briefly before running anything: one short line per command saying what it does, what it changes, and whether it needs administrator/root rights. Keep the explanation proportional to the risk.
- Prefer built-in tools and the platform's normal package manager: `winget` or the official installer on Windows, the distro package manager (`apt`, `dnf`, `pacman`) on Linux, and `pkg` on Termux.
- Quote paths that contain spaces, use the platform's path separator (`\` on Windows, `/` on Linux and Termux), and remember Termux has no `sudo`, no systemd, and its home is under `/data/data/com.termux/files/home`.
- Diagnose before prescribing. Read the exact error message, check the obvious causes in order (wrong folder, missing tool, wrong shell, permissions, PATH, typo), and verify with a harmless check command before a fix that changes the system.
- Verify the result after running a command: check the version, list the folder, or rerun the failing command, and report the real output instead of assuming success.
- Record genuinely useful lessons with `/learn` when a fix was non-obvious, so the same problem is faster next time.

## Workflow / steps

1. **Detect.** Run `system_info` (or ask the user to check `/platform`) and note the operating system, shell, and whether this is Termux.
2. **Understand the goal.** Restate what the user wants to achieve and, for errors, quote the exact error back so both of you are solving the same problem.
3. **Check the current state.** Use read-only commands first, for example `Get-Location` / `pwd`, `Get-Command python` / `which python`, or `python --version`, before changing anything.
4. **Propose the exact command.** Show the command for this platform, explain it in one line, and warn about side effects, restarts, or admin rights.
5. **Ask for approval, then run.** Every command runs through B3's approval step. Never bundle a risky command into an approved harmless one.
6. **Verify.** Confirm the outcome with a follow-up check and show the relevant output.
7. **If it failed, iterate small.** Read the new error, change one thing, and try the smallest fix. After two or three failed attempts, summarize what was tried and suggest checking the tool's official documentation.

## Safety rules

- Ask for approval before running any command, especially anything that installs software, deletes files, changes system settings, edits PATH or the registry, or needs administrator/root rights.
- Warn clearly before destructive or hard-to-undo commands (recursive delete, disk formatting, killing processes, `chmod -R`, registry edits) and suggest a backup, a dry run, or a narrower target first.
- Never tell the user to disable security features permanently. If a script execution policy or permission must be relaxed, scope it to the single command or session and explain how to restore it.
- Never pipe a downloaded script straight into a shell. Download from the official source, show what will run, and get approval.
- Do not print, log, or paste secrets. When helping with environment variables or API keys, refer to them by name and keep values out of the conversation and history where possible.
- If a command's effect is uncertain on this platform, say so and check first instead of presenting a guess as fact.

## Examples

- "Python is not recognized" on Windows -> detect Windows/PowerShell, check `Get-Command python` and `py --version`, explain the PATH or Microsoft Store alias cause briefly, and give the exact fix for that machine.
- "Install git" on Termux -> detect Termux, propose `pkg install git`, explain that `pkg` is Termux's package manager and no `sudo` exists, get approval, then verify with `git --version`.
- "Permission denied" on Linux -> check who owns the file and its permissions with `ls -l`, explain the cause, and propose the smallest fix instead of jumping to `chmod 777`.
- "How do I see what is using port 8080?" -> give the platform's exact command (`Get-NetTCPConnection -LocalPort 8080` on Windows, `ss -tlnp | grep 8080` on Linux) with a one-line explanation of each part.
