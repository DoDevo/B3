---
name: my-skill
description: One short line saying what this skill helps with and when B3 should use it. Replace this with your own.
---

<!--
  How to use this template
  1. Copy this whole folder into the skills folder in your B3 data folder
     and rename the folder to your skill name, for example:
       Windows:  %APPDATA%\B3\skills\my-skill\SKILL.md
       Linux:    ~/.local/share/b3/skills/my-skill/SKILL.md
       Termux:   ~/.local/share/b3/skills/my-skill/SKILL.md
  2. Change name and description above. The description is how B3 decides
     when the skill applies, so make it specific.
  3. Replace every [bracketed] part below with your own guidance, then
     delete this comment block.
  4. Start B3 and run /skills to confirm your skill is listed. Ask for a
     matching task, or select it directly with /skill my-skill.
  Your skill overrides a built-in skill with the same name, and it is kept
  when B3 upgrades.
-->

# My Skill

[One or two sentences: what good work looks like for this kind of task,
written as guidance to B3. Example: "Prepare a short weekly summary of
project changes that a busy reader can scan in one minute."]

## When to use

- [The requests that should trigger this skill.]
- [Words or file types that are a strong signal.]
- Do not use this skill for [nearby tasks it should leave alone].

## Instructions

- [The most important rule first.]
- [Preferred format, length, tone, or tools.]
- [Things to check before answering.]
- Ask the user before [anything that changes files, sends messages, or
  cannot be undone].

## Workflow

1. [First step: what to look at or ask.]
2. [Second step: the main work.]
3. [Third step: how to verify the result.]
4. [Final step: what to report back, and in what shape.]

## Safety rules

- Never store API keys, passwords, or other secrets in this skill.
- [Anything specific to this task that must never be done without asking.]
- If a step fails, say what failed and what you tried; do not pretend it
  worked.

## Examples

- "[A request the user might type]" -> [what B3 should do].
- "[Another request]" -> [what B3 should do].

## Notes

- [Links, file paths, or project facts B3 should remember for this task.
  Keep this short; put personal facts in /memory instead.]
