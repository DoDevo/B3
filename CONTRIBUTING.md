# Contributing to B3

Thanks for your interest in B3, a terminal AI agent by
MD BIPLOB HOSSAIN. B3 is proprietary (see LICENSE); you may clone
and run it for personal use. Bug reports and suggestions are
welcome through GitHub Issues.

## Development setup

```bash
git clone https://github.com/DoDevo/B3.git
cd B3
python b3.py --check
python -m unittest discover -s tests -v
```

B3 uses only the Python standard library (3.10+). Please keep it
that way: no new dependencies.

## Guidelines

- Keep the one-screen terminal experience: setup, settings,
  suggestions, tool work, and results all inside `b3`.
- Real API only, no demo/fake answers. Any custom OpenAI-compatible
  base URL must keep working.
- Write/run tools must always ask for human approval.
- Memory, skills, and sessions stay local to the user's device.
- Upgrades must stay fast-forward only and never overwrite local
  changes, `.env`, memory, or sessions.
- Add or update tests for behavior changes. Tests mock the API and
  git; they must not need a real key or network.
- Run the full test suite and `python b3.py --check` before
  proposing a change.

## Skills

Built-in skills live in `skills/<name>/SKILL.md` with `name` and
`description` frontmatter plus short, practical instructions.
