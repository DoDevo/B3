# B3 catalogs and locales

This page describes three small, plain-data parts of B3 that anyone can
read or extend without learning the whole codebase:

- `catalog/skills.json` — skills B3 ships with, in catalog form.
- `catalog/plugins.json` — built-in capability packs, in the same form.
- `locales/en.json` and `locales/bn.json` — interface strings in English
  and Bangla, loaded by `b3_agent/i18n.py`.

The public landing page that links here lives in `website/index.html`.

## Catalog format

Both catalog files share one shape:

```json
{
  "schema_version": 1,
  "kind": "skills",
  "name": "B3 skill catalog",
  "description": "What this catalog contains.",
  "entries": []
}
```

`schema_version` is an integer. Readers should refuse a version they do
not understand rather than guessing. `kind` is `skills` or `plugins`.

### Entry fields

| Field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | Stable, lowercase, hyphenated identifier. Unique within its catalog. Never reuse an id for a different thing. |
| `name` | yes | Human-readable display name. |
| `description` | yes | One sentence saying what it does. |
| `category` | yes | Broad grouping, for example `development` or `messaging`. |
| `version` | yes | Entry version, `MAJOR.MINOR.PATCH`. |
| `source` | yes | `builtin` for entries shipped in this repository. Other values are reserved for installable entries. |
| `path` | skills | Repository-relative path to the skill file, for example `skills/coding/SKILL.md`. |
| `entrypoint` | plugins | Python module that provides the capability, for example `b3_agent.scheduler`. |
| `platforms` | yes | Any of `windows`, `linux`, `termux`. |
| `requires_env` | yes | Environment variable names that must be set before use. Empty when none are needed. Names only — never put secret values in a catalog. |
| `capabilities` | yes | Dotted capability names the entry provides or uses, for example `files.read`. |
| `tags` | yes | Short search keywords. |

Rules that `tests/test_i18n_catalog.py` enforces:

- ids are unique and match `[a-z0-9]+(-[a-z0-9]+)*`;
- every required field is present and non-empty;
- platforms come from the list above;
- built-in skill paths and plugin entrypoints point at things that
  exist in this repository.

### Adding an entry

1. Add the skill folder or plugin module first, in its own change.
2. Append an entry with a new `id`; keep entries sorted by `id` only if
   you are already editing nearby lines — order is not significant.
3. List every environment variable the entry truly needs in
   `requires_env`, and nothing it merely accepts.
4. Run the catalog tests before opening a pull request.

A future installer can use the same files: fetch the catalog, show the
entries whose platforms match the machine, check `requires_env`, then
install. That installer does not exist yet; the catalogs today describe
what already ships with B3.

## Locales

Interface strings live in `locales/<code>.json` as flat, dotted keys:

```json
{
  "_meta": {"code": "bn", "name": "Bangla", "native_name": "বাংলা", "direction": "ltr"},
  "app.ready": "B3 প্রস্তুত।",
  "catalog.found": "ক্যাটালগে {count}টি {kind} পাওয়া গেছে।"
}
```

- `_meta` names the language and its text direction.
- `{placeholders}` are filled in by name at runtime. Keep the same
  placeholder names as the English string.
- Nested objects are also accepted by the loader and are flattened into
  dotted keys, but flat keys are the house style.

### Fallback

`b3_agent.i18n` merges, from weakest to strongest: built-in English,
`locales/en.json`, the built-in table for the chosen language, then
`locales/<code>.json`. A missing or untranslated key therefore shows
English instead of a blank, and a broken JSON file is ignored rather
than stopping B3 from starting.

### Choosing a language

The loader checks `B3_LOCALE`, then `B3_LANG`, then `LC_ALL`, then
`LANG`. Values such as `bn`, `bn_BD.UTF-8`, `bn-BD` and `Bangla` all
select Bangla; anything unrecognised selects English.

```python
from b3_agent.i18n import get_translator

t = get_translator("bn")
print(t("app.ready"))
print(t("catalog.found", count=4, kind="skills"))
```

### Adding a language

1. Copy `locales/en.json` to `locales/<code>.json` and translate the
   values, keeping keys and placeholders unchanged.
2. Add the code to `SUPPORTED_LOCALES` and a built-in core table in
   `b3_agent/i18n.py` if the language should work when the JSON files
   are not packaged.
3. Extend `tests/test_i18n_catalog.py` so key parity is checked for the
   new file.

## Integration notes

These files are deliberately self-contained; wiring them into the rest
of B3 is left to the owners of those modules:

- CLI/config: add a `language` setting and/or `--lang` flag and pass it
  to `get_translator(...)`. Until then, `B3_LOCALE=bn` already works for
  any code that uses the translator.
- Packaging: include `locales/*.json` and `catalog/*.json` as data files
  so installed copies can read them; the built-in tables cover the core
  messages if they are missing.
- Skills/plugins UI: read `catalog/*.json` for listing screens instead
  of hard-coding names, and reuse the `catalog.found` / `catalog.empty`
  strings for the result line.
- Website: `website/index.html` is a single static file with inline
  styles. It can be served as-is by any static host or GitHub Pages
  pointed at the `website` folder.
