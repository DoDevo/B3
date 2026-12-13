---
name: file-organisation
description: Organize, rename, deduplicate, and clean up files and folders safely, with an inventory and an approved plan before anything moves or is deleted.
---

# File organisation

## When to use

Use this skill when the user asks B3 to organize a folder, rename files in bulk, find duplicates or large files, clean up downloads or a project directory, sort files by type, project, or date, or prepare an archive. Also use it when a task implies moving many files even if the user did not use the word "organize". For reading or editing one known file, the normal file tools are enough.

## Instructions

- Inventory first, always. List the directory (and subdirectories only as deep as needed) and report what is actually there: counts by type, total size, largest items, obvious duplicates, and anything that looks like a project, backup, or system folder.
- Learn the user's preferred structure before inventing one. Check memory for past preferences, and otherwise propose a simple scheme by type, project, or date and let the user adjust it.
- Propose a concrete plan before touching anything: every folder to create, every move or rename as source -> destination, and every candidate for deletion listed separately. Group identical rules so the plan stays readable, but never hide individual deletions inside a rule.
- Wait for approval of the plan. Approval to organize is not approval to delete; deletions need their own explicit approval naming the files or the exact set.
- Prefer reversible steps. Move candidates for deletion into a clearly named review folder (for example `to-delete-2026-12-13/`) instead of deleting permanently, unless the user explicitly insists on permanent deletion after seeing the list.
- Never overwrite. If a destination name already exists, stop for that file, show both files' size and date, and ask; never silently replace, merge, or auto-rename user files in a way that loses the original name.
- Preserve metadata where the tools allow it, keep file extensions correct when renaming, and use names that are valid on Windows, Linux, and Termux: avoid characters like `: * ? " < > |` and trailing spaces or dots.
- Skip hidden files, system folders, `.git`, virtual environments, and application data unless the user explicitly includes them. Treat them as out of scope by default.
- Work in small batches for large jobs, verifying after each batch, so a mistake affects a few files and is easy to undo.
- Remember the final preferred structure with the remember tool so the next cleanup follows the same scheme.

## Workflow / steps

1. **Inventory.** List the target directory and summarize counts, sizes, types, duplicates, and anything unexpected. Do not move anything yet.
2. **Clarify the goal.** Confirm what "organized" means here: by type, project, date, or the user's own categories, and what must not be touched.
3. **Propose the plan.** Show the folder structure, the move/rename list, and a separate deletion-candidate list with reasons (duplicate, empty, old installer, cache).
4. **Get approval.** Ask the user to approve, edit, or reject the plan. Deletions are approved separately and explicitly.
5. **Execute in batches.** Create folders, then move and rename with approval for each step, checking for name collisions as you go.
6. **Verify.** List the directory again, compare counts and total size with the inventory, and confirm nothing is missing or duplicated unintentionally.
7. **Report.** Summarize what moved where, what is waiting in the review folder, how to undo the change, and save the preferred structure to memory.

## Safety rules

- Never delete without explicit approval naming what will be deleted. "Clean this up" is never, by itself, approval to delete.
- Never use recursive or wildcard deletion on a directory you have not inventoried, and never delete outside the folder the user named.
- Do not move files that running programs, shortcuts, or projects may depend on (executables, config, `.git`, dependency folders) without warning the user first.
- Treat duplicates carefully: same name does not mean same content. Compare size and, when it matters, content before calling two files duplicates.
- If a move fails partway, stop, report exactly which files moved and which did not, and do not retry blindly.
- Keep a simple record of the plan and what was done in the summary so the user can reverse it manually if needed.

## Examples

- "Organize my Downloads folder" -> inventory it, report counts by type and the largest files, propose folders such as `Documents/`, `Images/`, `Installers/`, list every move, get approval, then move in batches and verify.
- "Find duplicate photos" -> group likely duplicates by name and size, confirm content where possible, list each group with the copy you suggest keeping, and move extras to a review folder only after approval.
- "Rename these files with dates" -> show the exact old -> new name mapping first, check for collisions and invalid characters, then rename after approval.
- "Free up space" -> report the largest files and folders, separate safe candidates (caches, old installers) from user data, and delete nothing until the user approves a specific list.
