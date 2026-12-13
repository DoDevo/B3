# B3

A small AI agent for the **Linux terminal** by MD BIPLOB HOSSAIN.

B3 talks to a real AI model through an API. There is no demo mode: an
API key is required. The default is **OpenRouter** with the free model
router `openrouter/free`, so a free OpenRouter key works. **Any custom
OpenAI-compatible API base URL, key and model can be used instead.**

One Python file, no dependencies. Anyone can clone this repository,
add their own free API key, and run the agent.

## Requirements

- Linux
- Python 3.10 or newer
- Git (to clone)
- A free OpenRouter API key from https://openrouter.ai/keys

## Clone and run

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
python3 b3.py
```

On the first run B3 asks for your API base URL (press Enter for the
OpenRouter default, or paste any custom base URL), your API key, and
the model name. It saves them in a local `.env` file. After that it
starts chatting right away.

Or set the key yourself before running:

```bash
cp .env.example .env
nano .env
python3 b3.py
```

`.env`:

```text
B3_API_KEY=sk-or-your-key-here
B3_BASE_URL=https://openrouter.ai/api/v1
B3_MODEL=openrouter/free
```

Free OpenRouter models are rate limited (about 50 requests per day on a
free account). To use a specific model instead, set `B3_MODEL` to any
OpenRouter model ID, for example a model ending in `:free`, or a paid
model if your account has credits.

## Use a custom API

Any OpenAI-compatible API works. Set its base URL, key and model in
`.env`:

```text
B3_API_KEY=your-custom-api-key
B3_BASE_URL=https://api.example.com/v1
B3_MODEL=your-model-name
```

The base URL may be given with or without a trailing slash, or as the
full `.../chat/completions` endpoint. `OPENAI_API_KEY` and
`OPENAI_BASE_URL` are also accepted as fallback variable names.

You can also override the base URL and model for one run:

```bash
python3 b3.py --base-url https://api.example.com/v1 --model your-model-name
python3 b3.py --base-url https://api.example.com/v1 --model your-model-name --ask "Hello"
```

Never commit your `.env` file or share your API key. `.env` is already
listed in `.gitignore`.

## Ask one question

```bash
python3 b3.py --ask "Explain Linux in one line"
```

## Commands

```text
/help          Show help
/time          Show the current date and time
/calc 2+3*4    Calculate a simple maths expression
/exit          Quit B3
```

## Quick checks

```bash
python3 b3.py --check
python3 -m unittest discover -s tests -v
```

Every push is also tested automatically on Linux by GitHub Actions
(see `.github/workflows/test.yml`). The tests mock the API, so no real
key is needed or used in CI.

## Licence

Copyright (c) 2026 MD BIPLOB HOSSAIN. All rights reserved.
You may clone and run B3 for personal use. See `LICENSE`.
