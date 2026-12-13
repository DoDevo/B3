# Your first B3 session

This walkthrough takes a new user from a fresh install to useful work in a
few minutes. It works the same on Windows, Linux, and Termux.

## 1. Open a terminal and type B3

```text
B3
```

That is the whole launch step. B3 detects your device, quietly checks for an
update, and opens its prompt. If the command is not found, finish the install
step in the README first, then open a new terminal so the updated PATH is
picked up.

Useful checks before you start:

```text
B3 --check      self-check: Python, package, config, device
B3 --platform   what B3 detected on this machine
B3 --version    installed version
```

## 2. First-run setup

The first time, B3 asks how you want to connect to a model:

1. **OpenRouter** — paste an OpenRouter key and pick a model (free models
   end with `:free`).
2. **Custom API** — any OpenAI-compatible base URL, key, and model name.
   See `custom-api.env.example` in this folder for copyable examples,
   including a local Ollama setup.
3. **Local model** — point B3 at a server running on your own machine.

Your key is saved only in the `.env` file in your B3 install folder. There
is no demo mode: every reply is a real API call to the endpoint you chose.

Prove the connection works:

```text
/ping
```

You should see a real reply from your model. If `/ping` fails, run `/setup`
again and check the base URL and key, or open `/settings` to review them.

## 3. First tasks to try

Type plain requests at the prompt. B3 can use tools on your machine and asks
before anything risky:

```text
What files are in this folder, and what is this project?
Read README.md and summarise how to run it.
Create a file called notes.txt with today's plan.
Explain this error and fix the code: <paste the error>
Search the web for the latest Python release notes and summarise them.
```

One-shot mode works without opening the prompt:

```text
B3 --ask "Summarise the files in this folder"
```

## 4. Slash commands

Type `/` at the prompt and B3 shows suggestions as you type. The commands
you will use most:

| Command | What it does |
| --- | --- |
| `/help` | List every command |
| `/settings` | View and change settings, applied immediately |
| `/setup` | Run the provider setup again |
| `/model <name>` | Switch model without restarting |
| `/ping` | Test the real API connection |
| `/skill <name>` | Use a named skill for the next task |
| `/memory` | View what B3 remembers about you |
| `/remember <fact>` | Save a fact to memory |
| `/memory forget <n>` | Remove a remembered fact |
| `/skills` | List available skills |
| `/learn` | Record a lesson from recent work |
| `/lessons` | Review recorded lessons |
| `/improve` | Propose a skill improvement (you approve it) |
| `/save` | Save this conversation |
| `/sessions` | List and resume saved conversations |
| `/usage` | Token usage for this session |
| `/upgrade` | Update B3 now (also happens quietly on open) |
| `/exit` | Leave B3 |

Resume your last conversation later with:

```text
B3 --continue
```

## 5. Make B3 yours

- **Teach it facts:** `/remember I prefer short answers with examples.`
  Memory lives in your user data folder and survives upgrades.
- **Add a skill:** copy `write-a-skill/SKILL.md` from this examples folder
  into the `skills/` folder in your B3 data folder, edit it, then check
  `/skills`. Your skills override built-in ones with the same name.
- **Change provider any time:** `/setup` or `/settings` — OpenRouter, a
  custom base URL, or a local model, with no reinstall.
- **Stay current:** B3 checks for updates when it opens and keeps your
  `.env`, memory, skills, and sessions. Force it with `B3 upgrade`.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `B3` command not found | Re-run the installer from the README, then open a new terminal |
| `/ping` fails | Run `/setup`; check base URL (keep `/v1` if documented), key, and model name |
| Model name rejected | Use the exact model id your provider lists, or switch with `/model <name>` |
| Wrong device detected | Run `B3 --platform` and include the output in a bug report |
| Anything else | Run `B3 --check` and include its output in a bug report |

---

B3 — created and maintained by MD BIPLOB HOSSAIN.
