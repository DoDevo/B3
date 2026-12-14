# ⚡ B3 Quickstart — 1 minute / ১ মিনিটে শুরু

> **English:** Install once, run `B3`, pick a **tool-capable** model, and ask in English or Bangla.
> **বাংলা:** একবার ইনস্টল করুন, `B3` চালান, **tool-capable** (টুল ব্যবহারে সক্ষম) মডেল বেছে নিন, তারপর বাংলা বা ইংরেজিতে বলুন।

**Success looks like:** B3 opens, answers a tiny test prompt, and — with a tool-capable model — can read files and run approved terminal commands.
**সফল মানে:** B3 খুলবে, ছোট্ট টেস্ট প্রশ্নের উত্তর দেবে, আর tool-capable মডেল থাকলে ফাইল পড়া ও অনুমোদিত টার্মিনাল কমান্ড চালাতে পারবে।

---

## 1) Install / ইনস্টল (about 30 seconds)

**Windows (PowerShell):**

```powershell
git clone https://github.com/DoDevo/B3.git; cd B3; powershell -ExecutionPolicy Bypass -File .\install.ps1; B3
```

**Linux / macOS / Termux:**

```bash
git clone https://github.com/DoDevo/B3.git && cd B3 && bash install.sh && B3
```

Then open a **new terminal** and type `B3`. First run opens setup: choose a provider and model, and paste your own key **locally in setup only**. Never paste a key into chat, an issue, a screenshot, or a commit.

> বাংলা: ইনস্টলের পর **নতুন টার্মিনাল** খুলে `B3` লিখুন। প্রথমবার setup-এ provider ও model বেছে নিজের key শুধু সেখানেই দিন — চ্যাট, issue, screenshot বা commit-এ key কখনো নয়।

Full platform notes: [INSTALL.md](INSTALL.md) · Providers: [PROVIDERS.md](PROVIDERS.md)

## 2) Pick a tool-capable model / tool-capable মডেল বেছে নিন ⚠️

This is the most important choice. B3 is an **agent**, not only a chatbot: it needs a model that can call tools (function/tool calling) to read files, edit code, and run commands.

- ✅ **For agent work:** choose a model your provider labels as supporting **tool/function calling**, then verify with the test in step 3.
- 💬 **Chat-only model:** may answer questions, but cannot reliably act. B3 can fall back to plain chat (see Troubleshooting) — you get text, not file/terminal actions. A free router that lands on a chat-only model can cause exactly this.
- 🔀 Switch any time with `/model`, browse with `/models`, or re-run `B3 setup`. Free tiers and model names change; check the provider page rather than trusting an old screenshot or list.

> বাংলা: এটাই সবচেয়ে গুরুত্বপূর্ণ সিদ্ধান্ত। শুধু চ্যাট করা মডেল উত্তর দিতে পারে, কিন্তু ফাইল পড়া/কমান্ড চালানোর জন্য provider-এর **tool/function calling** সাপোর্ট করা মডেল লাগবে। সন্দেহ হলে `/model` দিয়ে বদলে আবার টেস্ট করুন।

## 3) Verify in 10 seconds / ১০ সেকেন্ডে যাচাই

```bash
B3 --check
B3 --ask "say hi in Bangla and English"
```

Then, inside `B3`, try one read-only agent task:

```text
এই ফোল্ডারে কী কী ফাইল আছে, বাংলায় বুঝিয়ে বলো। / List the files in this folder and explain them.
```

If it only talks but never uses tools, you are probably on a chat-only model or plain-chat fallback — go to Troubleshooting below.

## 4) Your first useful prompts / প্রথম কাজের প্রম্পট

```text
Explain this project like I am new. / এই প্রজেক্টটা নতুনদের মতো করে বুঝিয়ে বলো।
Find why the tests fail, show me the plan first, then fix it.
আমার README-টা সহজ বাংলায় সারসংক্ষেপ করো, কোড বদলাবে না।
```

Useful commands: `/help` · `/model` · `/models` · `/new` · `/doctor` · `/memory` · `/exit` — full list in [COMMANDS.md](COMMANDS.md).

---

## 🛠️ Troubleshooting / সমস্যা হলে

### A. “Answer is not coming” / উত্তর আসছে না

Work top to bottom; change **one thing at a time**:

1. **Tiny test first:** `B3 --ask "say hi"`. If that works, your long prompt/task — not setup — is the problem; split it into smaller steps.
2. **Check setup:** `B3 --check`, then `B3 doctor`. Wrong provider/model or a missing key shows up here.
3. **Key, quota, rate limit:** an invalid key, exhausted free quota, or provider rate limit can look like silence. Re-run `B3 setup` and paste the key locally; never share it to get help.
4. **Network / local model:** cloud providers need internet. For Ollama, make sure Ollama is running and the model is pulled (`ollama list`).
5. **Update and restart:** `B3 update`, close the terminal, open a new one, and retry the tiny test.
6. **Still stuck?** Report the provider + model name, OS, the exact command, and the error text from `B3 --check` / `B3 doctor` — with keys and tokens removed.

> বাংলা সারসংক্ষেপ: প্রথমে `B3 --ask "say hi"` দিয়ে ছোট টেস্ট করুন। তারপর `B3 --check` ও `B3 doctor` দেখুন। Key/quota/rate-limit, ইন্টারনেট (বা Ollama চালু আছে কিনা) যাচাই করে `B3 update` দিয়ে নতুন টার্মিনালে আবার চেষ্টা করুন।

### B. “It answers, but doesn't do anything” — plain-chat fallback / উত্তর দেয়, কাজ করে না

If the provider/model rejects tool calls, B3 retries as **plain chat** so you still get an answer. That is a safety net, not agent mode: in plain chat B3 cannot read/edit files or run commands for that turn.

**Fix:** switch to a tool-capable model (`/model` or `B3 setup`), then repeat the read-only test in step 3. If a model is advertised as tool-capable but still falls back, try another model/provider and include the provider + model name in your bug report (no keys).

> বাংলা: মডেল টুল কল নিতে না পারলে B3 **plain chat**-এ উত্তর দেয় — এটা নিরাপত্তা-জাল, agent mode নয়। ওই উত্তরে ফাইল/টার্মিনালের কাজ হবে না। Tool-capable মডেলে বদলে ধাপ ৩-এর টেস্ট আবার করুন।

### C. Quick decision table / দ্রুত সিদ্ধান্ত

| Symptom / লক্ষণ | Likely cause / সম্ভাব্য কারণ | First fix / প্রথম সমাধান |
|---|---|---|
| No answer at all / কোনো উত্তর নেই | Key, quota, network, wrong setup | `B3 --check` → `B3 doctor` → `B3 setup` |
| Answer, but no file/command actions / উত্তর আছে, কাজ নেই | Chat-only model or plain-chat fallback | Switch to a tool-capable model via `/model` |
| Works for chat, fails on big tasks / ছোট কাজ হয়, বড় কাজ আটকায় | Context/rate limits or task too broad | Split the task; ask for a plan first |
| `B3` command not found / কমান্ড পাওয়া যাচ্ছে না | Old terminal or PATH | Open a new terminal; see [INSTALL.md](INSTALL.md) |

More: [FAQ.md](FAQ.md)

---

## Hermes parity — honest version / Hermes parity — সৎভাবে বললে

B3 aims for Hermes-style agent workflows in a small, terminal-first, stdlib-only package, but **parity is a goal, not a blanket claim**:

- In the README audit, **adapted** means B3 implements that area in its own, often smaller way — not byte-for-byte Hermes; **skipped** means intentionally not implemented (for example hosted billing/portal, container isolation, smart-approval judge).
- Before switching a workflow that depends on an exact Hermes plugin API, dashboard, voice, or browser behavior, read [MIGRATION.md](MIGRATION.md) and test that workflow in B3.
- What B3 optimizes for instead: fast install, Windows/Linux/Termux terminals, many providers, memory/skills/MCP/gateway surfaces, and no Docker requirement.

> বাংলা: B3-র লক্ষ্য Hermes-ধাঁচের workflow, কিন্তু সবকিছু হুবহু এক — এমন দাবি করা হয় না। README audit-এ **adapted** মানে নিজের (প্রায়ই ছোট) উপায়ে করা, **skipped** মানে ইচ্ছা করেই করা হয়নি। নির্দিষ্ট Hermes ফিচারের ওপর নির্ভর করলে আগে [MIGRATION.md](MIGRATION.md) পড়ে নিজের workflow টেস্ট করুন।

## Next steps / এরপর

- **Beginner / নতুন:** [FAQ.md](FAQ.md) → try the prompts above.
- **Coder:** [COMMANDS.md](COMMANDS.md) → [PROVIDERS.md](PROVIDERS.md).
- **Coming from Hermes:** [MIGRATION.md](MIGRATION.md).
- **Advanced:** [MCP-PLUGINS.md](MCP-PLUGINS.md) · [GATEWAY_CRON_DASHBOARD.md](GATEWAY_CRON_DASHBOARD.md) · [memory-session-learning.md](memory-session-learning.md)
