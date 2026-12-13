# B3 dashboard

A local, **read-only** web dashboard for B3, built only on the Python
standard library (`http.server`). No Node, no build step, no CDN, no web
fonts: the HTML, CSS, and JavaScript are embedded original strings in
`b3_agent/dashboard_assets.py`, and the server lives in
`b3_agent/dashboard.py`.

## Run it

From a B3 clone:

```text
python -m b3_agent.dashboard
python -m b3_agent.dashboard --port 8765 --open
```

Then open <http://127.0.0.1:8765/>. Press Ctrl+C in that terminal to stop.
On Windows use `py -m b3_agent.dashboard` if `python` is not on your PATH;
on Termux, `python -m b3_agent.dashboard` works the same way and the page
opens in the phone browser.

Options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind address. Localhost only unless you change it. |
| `--port` | `8765` | Port to listen on. |
| `--token` | `$B3_DASHBOARD_TOKEN` | Access token (see Security). |
| `--data-dir` | per-user B3 data folder | Where `memory.json` / `session.json` live. |
| `--open` | off | Open the dashboard in the default browser. |

## Pages

| Page | Route | Shows |
| --- | --- | --- |
| Status | `/` (also `/status`) | B3 version, configured model and API endpoint, whether an API key is set (never its value), Python/platform, data directory, counts, uptime. |
| Sessions | `/sessions` | `session.json` plus any `sessions/*.json`: title/preview, model, message count, tokens, last updated. |
| Memory | `/memory` | Long-term memory entries from `memory.json`. |
| Skills | `/skills` | Built-in `skills/` and user skills from the data folder; a user skill overrides a built-in with the same folder name. |
| Usage | `/usage` | Prompt/completion/total tokens and messages across saved sessions, broken down by model. |

Every page has a matching JSON endpoint for scripts and future app shells:
`/api/status`, `/api/sessions`, `/api/memory`, `/api/skills`, `/api/usage`,
plus `/api/health` returning `{"ok": true}`. Assets are served from
`/assets/app.css` and `/assets/app.js`. The sidebar health dot polls
`/api/health`; tables have a client-side filter; the theme toggle is stored
in the browser's local storage.

The dashboard only reads. It never writes B3 data files, and non-GET
requests get `405`. Editing memory, skills, or settings still happens in
the terminal (`/memory`, `/skill`, `/settings`).

## Data sources

- Data directory: `$B3_DATA_DIR` if set, otherwise `%APPDATA%\B3` on
  Windows, `~/Library/Application Support/B3` on macOS, and
  `$XDG_DATA_HOME/b3` or `~/.local/share/b3` on Linux/Termux.
- Model/endpoint: `B3_MODEL` / `B3_BASE_URL` from the environment, falling
  back to the same keys in a `./.env` next to where you launched it, then
  to B3's defaults (`openrouter/free`, OpenRouter). From `.env` the
  dashboard reads only those two display values and whether a key exists;
  the key value is never kept or shown.
- Missing or corrupt JSON files render as empty pages instead of errors.
- Session previews and memory text are truncated and HTML-escaped.

## Security

- **Localhost by default.** The default bind is `127.0.0.1`, so only this
  machine can reach the dashboard and no token is needed.
- **Token for anything wider.** If `--host` is not loopback (for example
  `0.0.0.0` to reach it from your phone on the same Wi-Fi), a token is
  always required: pass `--token`, set `B3_DASHBOARD_TOKEN`, or use the
  random token the server generates and prints at startup. Open the page
  and paste the token once; it is then kept in an `HttpOnly`,
  `SameSite=Strict` cookie. Scripts can send `Authorization: Bearer
  <token>` or `X-B3-Token: <token>` instead.
- Only `/api/health` and the static CSS/JS are reachable without the token,
  so the sign-in page can render. They contain no user data.
- Responses carry a restrictive Content-Security-Policy, `nosniff`,
  `no-referrer`, and `Cache-Control: no-store`.
- A token over plain HTTP on a shared network can still be sniffed. Prefer
  localhost, or put the dashboard behind your own HTTPS reverse proxy / SSH
  tunnel (`ssh -L 8765:127.0.0.1:8765 your-machine`) instead of exposing it.

## Integration note for the CLI owner

This lane intentionally does not edit the CLI. To add a `B3 dashboard`
subcommand, dispatch to the module entry point and forward the remaining
arguments:

```python
# In the CLI argument handling, before starting the chat loop:
if argv and argv[0] == "dashboard":
    from b3_agent.dashboard import main as dashboard_main
    return dashboard_main(argv[1:])
```

`dashboard.main()` already parses `--host/--port/--token/--data-dir/--open`
and returns an exit code, and `dashboard.serve(...)` /
`create_server(...)` are available if the CLI prefers to pass values
itself. No new dependencies are needed, so installers and packaging lists
only need to keep shipping the `b3_agent` package as they already do.

## Desktop packaging: honest limits

This is a browser app shell, not a native desktop app. With the
standard-library-only rule there is no Electron/Tauri window, no system
tray icon, no autostart, no native notifications, no global hotkey, and no
signed `.exe`/`.dmg`/AppImage installer; `--open` simply opens your default
browser. A packaged desktop build would need a separate decision to accept
a non-stdlib shell (or a platform webview wrapper per OS) plus code
signing and update infrastructure. What you get today works identically on
Windows, Linux, macOS, and Termux, and the JSON endpoints are the seam a
future native shell would talk to.

Also not covered yet (by design, read-only scope): chatting from the
browser, editing config/memory/skills, logs, cron, files, plugins, and
live streaming of a running terminal session. Those need write APIs with
their own approval and security design, like the terminal's approval gate.

## Tests

```text
python -m unittest tests.test_dashboard -v
```

The tests drive the request handler with mocked requests (no socket),
cover token auth three ways, page/API routes, HTML escaping, the data
collectors, and the non-localhost token policy, plus one real loopback
round-trip on an ephemeral port.
