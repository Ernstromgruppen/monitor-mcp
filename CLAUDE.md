# CLAUDE.md – Monitor MCP

You are running in the folder of a small **read-only MCP server** that connects Claude to
a company's **Monitor ERP** (Monitor G5, API v1). The user is most likely a finance
or operations person at the company, not a developer. Explain things in plain words, one
step at a time, and do the technical steps for them.

Human-readable guide: `README.md`. Read it if you need more detail than below.

## Facts

| | |
|---|---|
| Monitor API | `https://<MONITOR_HOST>:8001/en/<MONITOR_COMPANY>/api/v1/... (see config.env)` (private IP, only reachable with **VPN on**) |
| Company number | see `MONITOR_COMPANY` in config.env |
| API user | `CLAUDE` (licence type API, read-only, no MFA) |
| Password | in `config.env` as `MONITOR_PASSWORD` |
| Certificate | self-signed → `MONITOR_VERIFY_TLS=false` |
| Platform | Windows, Python 3.11+ (`py` launcher), packages `mcp` + `httpx` |

## Hard rules

1. **Never show, echo, log or repeat the password.** Do not `cat`/`type`/`Get-Content` the
   whole `config.env`. To check whether the password is filled in, only search for the text
   `PASTE_PASSWORD_HERE` (e.g. `findstr PASTE_PASSWORD_HERE config.env`).
2. **Never ask the user to paste the password into the chat.** If it is missing, open the file
   for them to type it themselves: `notepad config.env` (they replace `PASTE_PASSWORD_HERE`,
   saves, closes Notepad).
3. **Never write to Monitor.** Do not add POST/PUT/PATCH/DELETE calls or command endpoints.
   Do not loosen `BLOCKED_ENTITIES`, `BLOCKED_MODULES` or the sensitive-field filter in
   `monitor_client.py` unless the user explicitly asks and understands why.
   What the company allows is set in `config.env` (`MONITOR_MODULES`,
   `MONITOR_EXCLUDE_TABLES`, `MONITOR_ONLY_TABLES`, `MONITOR_HIDE_FIELDS`; table list in
   `TABLES.md`). Change those only when the user asks, and never to work around an error.
4. Do not change code to "make it work" before running `py check_connection.py` and reading
   its message. Most problems are VPN, password or Claude restart, not code.
5. `install.py` without flags asks a question on the keyboard: **always pass a flag**
   (`--desktop`, `--code` or `--both`) when you run it.
6. Never print `load_config()`, `load_settings()`, environment variables or the Claude
   config `env` blocks while debugging; they can contain the password.

## Setup procedure (when asked to "set this up" / "connect Monitor")

Run these from this folder, in order. Stop at the first failure and fix that first.

1. `py --version` → must be 3.11 or newer. If `py` is missing, ask them to install Python
   (`winget install Python.Python.3.12`) and open a new terminal.
2. If `config.env` is missing: `copy config.env.template config.env`, then `notepad config.env`.
   `findstr PASTE_PASSWORD_HERE config.env` → if it prints a line, the password is missing:
   run `notepad config.env` and wait until they say it is saved.
3. Ask them to confirm the **VPN is connected**.
4. `py -m pip install -r requirements.txt`
5. `py check_connection.py` → must end with `All checks passed`. It checks settings,
   network (<MONITOR_HOST>:8001), login, and reads 3 customer orders. Its `[FAIL]` line says
   what to fix.
6. Connect Claude:
   - Claude Code: `py install.py --code`
   - Claude Desktop: `py install.py --desktop`
   - Both: `py install.py --both`
7. Tell them to restart:
   - Claude Code: start a **new** session, then `/mcp` should list **monitor** as connected.
   - Claude Desktop: right-click the tray icon → **Quit**, reopen; Settings → Developer shows
     **monitor** running.

## Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `Cannot open a connection to <MONITOR_HOST>:8001` | VPN off, or VPN does not route port 8001 | VPN on. Still failing → the company IT / Monitor must allow port 8001 to <MONITOR_HOST> over the VPN |
| `Login failed: wrong username or password` | password typo | `notepad config.env` |
| `two-step login (MFA)` | MFA on for user CLAUDE | turn it off in Monitor for that user |
| `API option is not enabled` | Monitor API not active | Monitor support |
| `Monitor refused access (403)` | API user lacks module rights, or API licence not activated | rights in Monitor / Monitor support; don't reuse another integration's API user |
| `Session suspended` | two programs use user CLAUDE at once (e.g. Desktop and Code both open) | ask again; it logs in again automatically |
| `Monitor rejected the request (400)` | bad filter or unknown field name | call `describe_entity` and fix the field names / syntax |
| `Not found (404)` | wrong entity name, or entity missing in this Monitor version | `list_entities` |
| monitor tools not visible | Claude not restarted, or Python/folder moved | restart; re-run `py install.py --code/--desktop` |
| `No module named 'mcp'` | packages installed for another Python | `py -m pip install -r requirements.txt`, then re-run `install.py` |

Logs: every Monitor request is in `monitor-mcp-queries.log` (JSON lines, no password).
Claude Desktop's server log: `mcp-server-monitor.log` in `%APPDATA%\Claude\logs`, or for the
app-package install in `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\logs`.
Automatic tests (no Monitor needed): `py -m unittest discover tests -v`.

## Answering Monitor questions (after setup)

Use the **monitor** MCP tools, not files in this folder:

1. `list_entities` to find the table (e.g. `Sales/CustomerOrders`, `Sales/CustomerOrderRows`,
   `Sales/Customers`, `Purchase/PurchaseOrders`, `Purchase/PurchaseOrderRows`,
   `Purchase/Suppliers`, `Inventory/Parts`, `Inventory/StockTransactions`,
   `Manufacturing/ManufacturingOrders`).
2. `describe_entity` before filtering on a table you have not used yet; field names and
   status codes must come from real data, not guesses.
3. `query` for lists/details (always `select` only the needed fields), `aggregate` for
   totals and rankings (it pages through the data and flags partial totals).
4. Filter syntax: `eq neq lt gt le ge`, `and`/`or`, strings in single quotes,
   `year(OrderDate) eq 2026`, `strcontains(Name, 'x')`, `contains(Status, 2, 3)`,
   `isnull(Field)`, `DeliveryDate lt now()`. If Monitor rejects a function (400), use plain
   comparisons such as `OrderDate ge '2026-01-01'` or `like(Name, '%pump%')`.
5. Say which Monitor table the answer came from, and say clearly when a result is partial.
6. Avoid very large scans between 06:00 and 18:00 unless they ask for them.

## Files

`config.env.template` → `config.env` settings · `setup.bat` one-click setup · `check_connection.py` connection test ·
`install.py` adds the server to Claude · `server.py` MCP server (5 tools) ·
`monitor_client.py` login/session/safety rules · `entity_catalog.json` table list ·
`tests/` tests with a simulated Monitor.
