---
name: coding
description: Write, debug, refactor, and test code safely in a terminal, understanding the existing project before making small, verified changes.
---

# Coding

## When to use

Use this skill when the user asks B3 to write, fix, debug, explain, refactor, review, or test code, add a feature, or investigate why a program behaves the way it does. It applies to scripts, applications, libraries, configuration that changes program behavior, and build or test setup. For purely informational questions about a language or library, answer directly and use the research skill if current documentation must be checked.

## Instructions

- Understand before editing. Read the README, project manifest, entry points, relevant modules, and existing tests first. Never guess what the code currently does.
- Find the project's own conventions: language version, formatting, naming, error handling, dependency rules, and test command. Match the surrounding code instead of importing a new style.
- Check the working tree before changing anything. Uncommitted or unfamiliar changes belong to the user; preserve them and work around them. Never overwrite, revert, or reformat user work to make your change easier.
- Prefer the smallest change that fully solves the problem. Edit existing files before creating new ones, reuse existing helpers, and avoid unrelated cleanup in the same change.
- Prefer the standard library and dependencies the project already uses. Propose a new dependency only when it clearly earns its cost, and say what it adds.
- Reproduce a bug before fixing it when practical: run the failing command or test, note the exact error, then fix the cause rather than the symptom.
- Handle errors explicitly. Do not swallow exceptions, hide failures behind defaults, or claim success without evidence from a run.
- Keep secrets out of code, logs, commits, and test fixtures. Read credentials from the environment or the project's existing secret mechanism.
- Explain each file write and command before asking for approval, in plain language: what will change, where, and how it can be undone.

## Workflow / steps

1. **Orient.** List the project, read its docs and manifest, and identify how it is built, run, and tested.
2. **Locate.** Search for the relevant symbols, callers, and tests. Read the whole function or module you will touch, not only the matching line.
3. **Plan.** State the intended change in one or two sentences, name the files involved, and flag any risky or irreversible step before starting.
4. **Reproduce or baseline.** Run the existing tests, or the failing case, so you can tell whether your change helped or broke something.
5. **Edit.** Make one logical change at a time with approval. Keep diffs reviewable; if a change grows, split it and say so.
6. **Verify.** Run the project's tests, then the specific scenario from the request. Read failures fully, fix the root cause, and rerun. Never edit a test merely to make it pass unless the test itself is wrong, and explain that case.
7. **Review your own diff.** Check for debug output, dead code, accidental formatting churn, leaked secrets, and changes outside the requested scope.
8. **Report.** Summarize what changed, which files, what you ran, and the real result, including anything still failing or untested. Suggest a lesson for `/learn` only when something genuinely surprising was learned.

## Safety rules

- Never overwrite user work: no force checkout, hard reset, bulk reformat, or deleting files you did not create without explicit approval naming those files.
- Ask for approval before every file write and every command, and never chain an unreviewed destructive command onto an approved harmless one.
- Treat destructive or irreversible commands (deleting data, rewriting history, dropping databases, publishing, deploying) as separate decisions that need their own explicit approval.
- Do not run code downloaded from the internet, pipe remote scripts into a shell, or install packages globally without explaining the source and getting approval.
- Do not commit, push, or open a pull request unless the user asked for that exact action.
- If tests cannot run in this environment, say so plainly and describe what the user should run instead; do not imply the change was verified.

## Examples

- "Fix the crash when the config file is missing" -> read the config loader and its tests, reproduce the crash, add the smallest guard with a clear error message, add or update a test, run the suite, and report the diff.
- "Add a `--verbose` flag" -> find how existing flags are parsed and documented, follow that pattern, wire it through, update help text, and test both with and without the flag.
- "Why is this slow?" -> profile or time the real path first, identify the hot spot with evidence, then propose the smallest optimization and measure again before claiming improvement.
- "Refactor this module" -> confirm behavior with existing tests first, move code in small steps, rerun tests after each step, and keep behavior changes out of the refactor.
