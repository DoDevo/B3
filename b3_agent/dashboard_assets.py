"""Embedded, original web assets for the B3 local dashboard.

Everything is served from Python strings: no Node build step, no CDN,
no web fonts, and no network request leaves the machine to render a page.
"""

from __future__ import annotations

import html

# (key, label, href, short description used in the sidebar)
NAV_ITEMS = (
    ("status", "Status", "/", "Version, model and health"),
    ("sessions", "Sessions", "/sessions", "Saved conversations"),
    ("memory", "Memory", "/memory", "Long-term facts"),
    ("skills", "Skills", "/skills", "Built-in and user skills"),
    ("usage", "Usage", "/usage", "Tokens and messages"),
)

CSS = r'''
:root{color-scheme:dark;--bg:#0d1117;--panel:#161b22;--panel2:#1c2330;
--line:#2b3444;--text:#e6edf3;--muted:#9aa7b8;--accent:#3fb68b;
--accent2:#58a6ff;--warn:#d29922;--bad:#f85149;--radius:14px}
[data-theme="light"]{color-scheme:light;--bg:#f4f6f9;--panel:#ffffff;
--panel2:#eef2f7;--line:#d6dde7;--text:#17202b;--muted:#5b6b7e;
--accent:#0f7a55;--accent2:#0969da}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--accent2);text-decoration:none}a:hover{text-decoration:underline}
.layout{display:grid;grid-template-columns:250px 1fr;min-height:100vh}
.sidebar{border-right:1px solid var(--line);background:var(--panel);
padding:22px 16px;position:sticky;top:0;height:100vh;display:flex;
flex-direction:column;gap:18px}
.brand{display:flex;align-items:center;gap:12px}
.mark{width:42px;height:42px;border-radius:11px;display:grid;place-items:center;
background:linear-gradient(135deg,var(--accent),var(--accent2));
color:#fff;font-weight:800;font-size:18px}
.brand h1{font-size:19px;margin:0}.brand p{margin:0;color:var(--muted);font-size:12px}
nav{display:grid;gap:4px}
nav a{padding:9px 11px;border-radius:9px;color:var(--text);display:block}
nav a small{display:block;color:var(--muted);font-size:12px}
nav a:hover{background:var(--panel2);text-decoration:none}
nav a[aria-current="page"]{background:var(--panel2);
box-shadow:inset 3px 0 0 var(--accent)}
.side-foot{margin-top:auto;color:var(--muted);font-size:12px;display:grid;gap:10px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;
background:var(--warn);margin-right:7px;vertical-align:1px}
.dot.ok{background:var(--accent)}.dot.bad{background:var(--bad)}
button,.button{background:var(--panel2);color:var(--text);border:1px solid var(--line);
border-radius:9px;padding:7px 12px;cursor:pointer;font:inherit;font-size:13px}
button:hover{border-color:var(--accent)}
main{padding:30px clamp(18px,4vw,46px);max-width:1120px;width:100%}
main h2{font-size:28px;margin:0 0 4px}.lede{color:var(--muted);margin:0 0 24px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(205px,1fr));
gap:14px;margin:0 0 22px}
.card{background:var(--panel);border:1px solid var(--line);
border-radius:var(--radius);padding:16px}
.card .label{color:var(--muted);font-size:12px;text-transform:uppercase;
letter-spacing:.07em}.card .value{font-size:23px;font-weight:700;margin-top:4px;
overflow-wrap:anywhere}.card .hint{color:var(--muted);font-size:13px}
.panel{background:var(--panel);border:1px solid var(--line);
border-radius:var(--radius);padding:6px 18px;margin:0 0 18px;overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:11px 8px;border-bottom:1px solid var(--line);
vertical-align:top}th{color:var(--muted);font-size:12px;text-transform:uppercase;
letter-spacing:.06em}tr:last-child td{border-bottom:0}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:13px;
overflow-wrap:anywhere}.muted{color:var(--muted)}.empty{color:var(--muted);
padding:26px 4px;text-align:center}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;
border:1px solid var(--line);background:var(--panel2)}
.badge.ok{color:var(--accent)}.badge.warn{color:var(--warn)}
.toolbar{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:0 0 14px}
input[type="search"],input[type="password"]{background:var(--panel);
color:var(--text);border:1px solid var(--line);border-radius:9px;
padding:8px 11px;font:inherit;min-width:min(320px,100%)}
.bar{height:9px;background:var(--panel2);border-radius:999px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--accent);border-radius:999px}
.login{max-width:430px;margin:12vh auto;padding:0 18px}
.login .card{padding:26px}.login form{display:grid;gap:12px;margin-top:16px}
@media(max-width:760px){.layout{grid-template-columns:1fr}
.sidebar{position:static;height:auto}nav{grid-template-columns:repeat(auto-fit,minmax(118px,1fr))}
nav a small{display:none}.side-foot{margin-top:0}}
'''

JS = r'''
(function () {
  "use strict";
  var root = document.documentElement;
  try {
    var saved = window.localStorage.getItem("b3-dashboard-theme");
    if (saved === "light" || saved === "dark") root.dataset.theme = saved;
  } catch (e) { /* storage may be unavailable; the default theme is fine */ }
  var toggle = document.querySelector("[data-theme-toggle]");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var next = root.dataset.theme === "light" ? "dark" : "light";
      root.dataset.theme = next;
      try { window.localStorage.setItem("b3-dashboard-theme", next); } catch (e) {}
    });
  }
  document.querySelectorAll("[data-filter]").forEach(function (input) {
    var table = document.getElementById(input.getAttribute("data-filter"));
    if (!table) return;
    input.addEventListener("input", function () {
      var needle = input.value.trim().toLowerCase();
      table.querySelectorAll("tbody tr").forEach(function (row) {
        row.hidden = needle !== "" &&
          row.textContent.toLowerCase().indexOf(needle) === -1;
      });
    });
  });
  var dot = document.querySelector("[data-health-dot]");
  var label = document.querySelector("[data-health-label]");
  function health() {
    fetch("/api/health", {headers: {"Accept": "application/json"}})
      .then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
      .then(function () {
        if (dot) dot.className = "dot ok";
        if (label) label.textContent = "Dashboard server is responding";
      })
      .catch(function () {
        if (dot) dot.className = "dot bad";
        if (label) label.textContent = "Dashboard server is not responding";
      });
  }
  if (dot) { health(); window.setInterval(health, 30000); }
})();
'''


def render_shell(title: str, active: str, content: str) -> str:
    """Wrap already-escaped page ``content`` in the dashboard app shell.

    Callers must escape every value that came from disk, the environment,
    or a request before placing it in ``content``; this function escapes
    only the title and navigation it generates itself.
    """
    links = []
    for key, label, href, description in NAV_ITEMS:
        current = ' aria-current="page"' if key == active else ""
        links.append(
            f'<a href="{html.escape(href, quote=True)}"{current}>'
            f"{html.escape(label)}<small>{html.escape(description)}</small></a>"
        )
    safe_title = html.escape(title)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en" data-theme="dark">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="referrer" content="no-referrer">\n'
        f"<title>{safe_title} - B3 dashboard</title>\n"
        '<link rel="stylesheet" href="/assets/app.css">\n'
        '<script src="/assets/app.js" defer></script>\n'
        "</head>\n<body>\n"
        '<div class="layout">\n'
        '<aside class="sidebar">\n'
        '<div class="brand"><div class="mark" aria-hidden="true">B3</div>'
        "<div><h1>B3</h1><p>Local dashboard</p></div></div>\n"
        f'<nav aria-label="Dashboard">{"".join(links)}</nav>\n'
        '<div class="side-foot">'
        '<span><span class="dot" data-health-dot></span>'
        '<span data-health-label>Checking server...</span></span>'
        '<button type="button" data-theme-toggle>Toggle theme</button>'
        "<span>Read-only. Your data stays on this machine.</span>"
        "</div>\n</aside>\n"
        f"<main>{content}</main>\n"
        "</div>\n</body>\n</html>\n"
    )


def render_login(message: str = "") -> str:
    """Token entry page shown when a non-localhost dashboard is locked."""
    note = f'<p class="muted">{html.escape(message)}</p>' if message else ""
    content = (
        '<div class="login"><div class="card">'
        "<h2>B3 dashboard</h2>"
        '<p class="muted">This dashboard is reachable beyond localhost, '
        "so it needs the access token printed when the server started "
        "(or set through B3_DASHBOARD_TOKEN).</p>"
        f"{note}"
        '<form method="get" action="/">'
        '<label for="token">Access token</label>'
        '<input id="token" name="token" type="password" '
        'autocomplete="current-password" required autofocus>'
        '<button type="submit">Open dashboard</button>'
        "</form></div></div>"
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en" data-theme="dark">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="referrer" content="no-referrer">\n'
        "<title>Sign in - B3 dashboard</title>\n"
        '<link rel="stylesheet" href="/assets/app.css">\n'
        "</head>\n<body>"
        f"{content}"
        "</body>\n</html>\n"
    )


__all__ = ["CSS", "JS", "NAV_ITEMS", "render_login", "render_shell"]

# Hermes-parity sections (see dashboard.py EXTRA_SECTIONS).
NAV_ITEMS = NAV_ITEMS + (
    ('cron', 'Cron', '/cron', 'Scheduled jobs'),
    ('logs', 'Logs', '/logs', 'Recent log lines (redacted)'),
    ('config', 'Config', '/config', 'Settings presence, masked'),
    ('gateway', 'Gateway', '/gateway', 'Platforms, pairing, home'),
)
