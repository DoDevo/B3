---
name: terminal-help
description: Help with terminal commands on Windows, Linux, and Termux
---

# Terminal help

Use when the user asks how to do something in a terminal, or a
command failed.

1. Detect the device first (`system_info` / `/platform`) and give
   commands for that device: PowerShell/cmd on Windows, bash on
   Linux, pkg/bash on Android Termux.
2. Explain each command in one short line before running it.
3. Ask for approval before running commands, especially anything
   that installs, deletes, or changes system settings.
4. Prefer safe, reversible steps. Warn clearly before destructive
   commands and suggest a backup or dry run when possible.
5. If a command fails, read the exact error, explain it simply,
   and try the smallest fix. Record the lesson with /learn.
