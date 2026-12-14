# Lane 7 parity — tools / web / voice / browser

Hermes (NousResearch/hermes-agent) was used read-only as the reference;
all B3 code below is original. Scope: `tools.py`, `webtools.py`,
`speech.py`, `speech_local.py`, `browser_tool.py`, `browser_cdp.py`,
`subagent.py`, `evals.py`, `batch.py`, `monitoring.py` + tests/docs.
`agent.py` / `cli.py` / `advanced.py` were not edited (other lanes).

| Area | Hermes | B3 before | B3 now |
|---|---|---|---|
| File read | `read_file` offset/limit, line numbers | plain `read_text_file` | `read_file` paginated + binary guard |
| File write | `write_file` | plain write | `write_file` atomic, creates parents |
| Edit | `patch` replace + diff | none in tools.py | `patch` unique-match, diff, replace_all |
| Search | `search_files` content/files | none in tools.py | regex content + glob files, context, paging |
| Shell | `terminal` timeout/workdir | `run_command` | `terminal` + workdir, exit code; credential-path guard |
| Web | `web_search`, `web_extract` | present | unchanged, verified dispatch |
| Vision/video | `vision_analyze`, `video_analyze` | `vision_describe`, `video_describe` | canonical aliases + handler/toolset registration |
| X search | `x_search` | none | `x_search`, honest unavailable without XAI_API_KEY |
| Image | generate/edit | present | unchanged |
| TTS/STT | `text_to_speech`, voice mode | `synthesize`/`transcribe` | canonical aliases + `voice_loop` (stop phrases, injectable I/O) |
| Local voice | local STT/TTS, wake word | present | canonical local aliases + `local_voice_capabilities` |
| Browser | navigate/snapshot/click/type/press/scroll/back/get_images/console/vision/dialog/exec/cdp | fetch/render + external action | `browser_dispatch`, `browser_snapshot`, `browser_get_images`; console/dialog/exec/cdp report CDP-required |
| CDP | full browser control | navigate/click/type/press/screenshot/cookies | + scroll/back/forward/reload/get_images/wait_for/select_option/hover |
| Delegate | `delegate_task` parallel, background | single `delegate` | `delegate_task` goal/tasks (max 5 parallel), background handle; children still cannot delegate |
| Evals | repeated runs, compare | present | + `pass_at_k`, `eval_summary` (p50/p95) |
| Batch | concurrent, resume, stats | present | + `dry_run_batch`, `batch_progress` |
| Usage | usage/cost/latency, export | SQLite store, summary, redact, health | + `budget_status`, redacted `usage_export` |

## Known gaps (honest, not faked)

- `x_search` needs a real X/xAI key; without one it returns unavailable.
- `browser_console` / `browser_dialog` / `browser_exec` need the CDP
  session; the fetch-based browser tool reports that instead of faking.
- Hermes `delegate_task` orchestrator children can themselves delegate;
  B3 deliberately keeps children leaf-only (safety rule in subagent.py).
- Wiring the new canonical names into the agent tool list lives in
  `agent.py`/`advanced.py` (other lanes); the functions, schemas and
  dispatchers are ready here.

Tests: `tests/test_lane7_parity.py` (unittest-discoverable).
