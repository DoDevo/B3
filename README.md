# B3

A small AI agent for the **Linux terminal** by MD BIPLOB HOSSAIN.

B3 starts small: one Python file, no dependencies. Anyone can clone this
repository and run the agent right away. Without an API key it works in
offline demo mode. With an OpenAI-compatible API key it chats with a real
AI model.

## Requirements

- Linux
- Python 3.10 or newer
- Git (to clone)

## Clone and run

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
python3 b3.py
```

That is all. No `pip install` is needed.

## Chat with a real AI model

Copy the example environment file and add your own API key:

```bash
cp .env.example .env
nano .env
python3 b3.py
```

`.env` example:

```text
B3_API_KEY=your-api-key-here
B3_BASE_URL=https://openrouter.ai/api/v1
B3_MODEL=openai/gpt-4o-mini
```

Any OpenAI-compatible API works. Change `B3_BASE_URL` and `B3_MODEL`
to use a different provider or model. Never commit your `.env` file;
it is already listed in `.gitignore`.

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
python3 b3.py --demo "hello"
python3 -m unittest discover -s tests -v
```

Every push is also tested automatically on Linux by GitHub Actions
(see `.github/workflows/test.yml`).

## Licence

Copyright (c) 2026 MD BIPLOB HOSSAIN. All rights reserved.
You may clone and run B3 for personal use. See `LICENSE`.
