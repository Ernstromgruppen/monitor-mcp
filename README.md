# Monitor ERP in Claude (read-only)

This folder lets Claude answer questions straight from your company's live Monitor data
(orders, customers, purchasing, stock, production). Claude can **only read**; it cannot
create, change or delete anything in Monitor.

```
Claude Desktop / Claude Code  ──>  server.py (this folder, on your PC)  ──network/VPN──>  Monitor API <server>:8001
```

Everything is installed on **your own PC**, not on the Monitor server. Claude starts
`server.py` by itself every time it opens. You never run it by hand.

**Get it:** download the latest zip under **Releases** on this page (or *Code → Download ZIP*).
Windows only for now.

---

## What you need from your company

| Setting | Where to find it | Goes in `config.env` as |
|---|---|---|
| Monitor server address | Ask IT or Monitor support (the same server the Monitor program connects to) | `MONITOR_HOST` |
| Company number | Shown in Monitor, e.g. `001.1` | `MONITOR_COMPANY` |
| API user | Create it yourself at **api.monitor.se**, read rights only, no two-step login (suggested name `CLAUDE`) | `MONITOR_USERNAME` |
| API password | Set when you create the API user. **Type it in yourself, never send it by email** | `MONITOR_PASSWORD` |

The **Monitor API option** (Monitor.API, port 8001) must be enabled. If you are unsure,
ask Monitor support. The API user needs:
- an **API licence** in Monitor. A new API user may need Monitor support to activate it
  before it can log in or read anything.
- **read permission for each module** Claude should see (Sales, Inventory, Purchase,
  Manufacturing, Common). Reusing an API user that another integration already uses
  often fails, because it only has rights for that integration. Create a separate user.

---

## Before you start

- [ ] **On the company network or VPN** (the same connection you use for the Monitor program)
- [ ] **Python 3.11 or newer** installed. Check in Command Prompt: `py --version`
      If missing: `winget install Python.Python.3.12`, then close and reopen Command Prompt.
      (From python.org, tick **"Add python.exe to PATH"** during install.)
- [ ] **Claude Desktop** installed and signed in (claude.ai/download), and/or **Claude Code**
- [ ] This folder unzipped to **`C:\monitor-mcp`** (so that `C:\monitor-mcp\server.py` exists)

If your PC needs admin rights to install programs, ask IT to install Python and Claude Desktop.

---

## Setup – the easy way (about 5 minutes)

1. **Unzip** the folder to `C:\monitor-mcp`.
2. **Create and fill in `config.env`.** Double-click `setup.bat` once: it copies
   `config.env.template` to `config.env` and opens it in Notepad. (Or copy it yourself.) Fill in `MONITOR_HOST`, `MONITOR_COMPANY`,
   `MONITOR_USERNAME` (if not `CLAUDE`) and `MONITOR_PASSWORD` (see the table above). Save. Keep the file on your PC only.
3. **Connect to the company network or VPN.**
4. **Double-click `setup.bat`.** It does three things and stops with a clear message if
   something is wrong:
   1. installs the Python packages it needs
   2. tests the connection to Monitor (network → login → reads 3 customer orders)
   3. asks where to add Monitor: `1` Claude Desktop, `2` Claude Code, `3` both
5. **Restart Claude**
   - *Claude Desktop:* right-click the Claude icon in the taskbar tray → **Quit**, then open
     it again. (Closing the window is not enough.)
   - *Claude Code:* start a **new** session.
6. **Check it is connected**
   - *Claude Desktop:* Settings → Developer → **monitor** shows as running. In a new chat,
     the **+** menu lists *monitor* with 5 tools.
   - *Claude Code:* type `/mcp` → **monitor** shows as connected.

---

## Setup – step by step (if you prefer, or if setup.bat stops)

Open **Command Prompt** (not PowerShell) and run:

```bat
cd C:\monitor-mcp
py -m pip install -r requirements.txt
py check_connection.py
```

When `check_connection.py` ends with **"All checks passed"**, connect Claude with **one**
of these:

| For | Command |
|---|---|
| Claude Desktop | `py install.py --desktop` |
| Claude Code | `py install.py --code` |
| Both | `py install.py --both` |

`install.py` keeps everything already in your Claude settings, saves a backup first, and does
**not** copy the password into Claude's settings (it stays in `config.env`).

---

## Try it

Ask Claude, for example:

1. *Which 10 customers had the highest order value this year so far?*
2. *Which purchase orders are late, per supplier?*
3. *How many customer orders did we receive per month this year, compared with last year?*
4. *Show stock balance and the last stock movements for part [part number].*
5. *Which items have had no movement in the last 12 months?*

The first time, Claude asks permission to use each Monitor tool: click **Allow**
(or **Always allow**). Compare a few answers with what you see in Monitor.

---

## Daily use

1. Make sure you are on the company network or VPN.
2. Open Claude. Monitor is ready in every new chat/session.

Please run very large questions (a full year of every order row, for example) outside
office hours so Monitor stays fast for colleagues.

---

## If something goes wrong

Run `py check_connection.py` first. It tells you which step fails and what to do.

| Message | Meaning | Fix |
|---|---|---|
| `'py' is not recognized` | Python not installed / window opened before install | Install Python, open a **new** Command Prompt |
| `MONITOR_PASSWORD is not set` | Password still `PASTE_PASSWORD_HERE` | Edit `config.env`, save |
| `Cannot open a connection to <server>:8001` | Not on the network/VPN, or port 8001 is blocked | Connect VPN. If still failing: ask IT/Monitor to open port 8001 to the Monitor server |
| `Login failed: wrong username or password` | Wrong password, or user changed in Monitor | Fix `config.env` |
| `requires two-step login (MFA)` | MFA switched on for the API user | Turn MFA off for the API user |
| `API option is not enabled` | Monitor API not active | Ask Monitor support |
| `Monitor refused access (403)` | API user lacks permission for that module/table, or its API licence isn't activated | Give the user read rights for the module in Monitor; ask Monitor support to activate the API licence. Don't reuse another integration's API user |
| `Session suspended` | Another program logged in as the same API user at the same time (e.g. Claude Desktop and Claude Code both open) | Ask again; it logs in again automatically |
| Claude answers without Monitor data right after setup | Claude was tested before it was fully restarted | Quit from the tray (not just close the window), reopen, start a **new** chat |
| Monitor tools missing in Claude | Claude not fully restarted, or wrong path | Quit Claude from the tray and reopen. Claude Desktop: Settings → Developer shows the error. Log: `mcp-server-monitor.log` in `%APPDATA%\Claude\logs` (Microsoft Store install: `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude\logs`) |
| `No module named 'mcp'` | Packages installed for another Python | Run `py -m pip install -r requirements.txt`, then `py install.py` again |

If you **move this folder** or **reinstall Python**, run `py install.py` again.

---

## What Claude can and cannot see

Claude only ever **reads**. The only thing sent to Monitor besides reads is the login.

**Always blocked**, whatever the settings say:
- time recording, employees (persons, relatives, employment), application users, roles,
  permissions, bank accounts and change logs
- fields that look like passwords, bank accounts, IBAN/BIC or personal ID numbers
  (removed from every answer, and Claude cannot filter on them)

**Chosen by the company in `config.env`** (see `TABLES.md` for every table):

| Setting | What it does | Default |
|---|---|---|
| `MONITOR_MODULES` | Which modules are open | Sales, Inventory, Purchase, Manufacturing, Common. **Accounting off** |
| `MONITOR_EXCLUDE_TABLES` | Close single tables | `Common/BusinessContactNoteHistories` (free-text contact notes) |
| `MONITOR_ONLY_TABLES` | Open **only** the listed tables (strictest) | empty = all tables in the open modules |
| `MONITOR_HIDE_FIELDS` | Remove fields whose name contains a word, e.g. `email,phone` | empty |

Good to know before you decide:
- Contact people at customers and suppliers (`Common/BusinessContactReferences`,
  `Common/CommunicationAddresses`, `Common/Addresses`) are personal data: names, emails and
  phone numbers. Close them, or hide `email,phone`, if Claude doesn't need them.
- Free-text fields (comments, notes) can contain anything someone typed. Field rules work on
  field **names**, not on what is written in them.
- Order fields such as "our reference" or seller can show employee names.
- A misspelled table name stops the server with a clear error, so nothing is left open by
  mistake. `check_connection.py` shows how many tables are readable with your settings.
- Accounting: add it to `MONITOR_MODULES` only after your finance manager has agreed.

**Limits:** max 500 rows per question; totals scan at most 5 000 rows and say clearly when
a total is only partial. **Log:** every request is written to `monitor-mcp-queries.log`
in this folder (never the password). The data Claude reads is sent to Claude (Anthropic)
to write the answer, like any Claude connector.

---

## Changing the password or settings

Edit `config.env`, save, then restart Claude (Quit + reopen / new Claude Code session).

---

## Files in this folder

| File | What it is |
|---|---|
| `config.env.template` | Template for your settings. `setup.bat` copies it to `config.env` |
| `config.env` | Your settings (server, company, user, **password**). Created on your PC, never shared |
| `setup.bat` | One-click setup (install → test → connect) |
| `check_connection.py` | Tests network, login and reading data, without Claude |
| `install.py` | Adds Monitor to Claude Desktop / Claude Code |
| `server.py` | The MCP server Claude starts (5 read-only tools) |
| `monitor_client.py` | Login, session and safety rules |
| `entity_catalog.json` | List of Monitor tables (used by the server) |
| `TABLES.md` | Readable list of every table, for choosing what to allow |
| `CLAUDE.md` | Instructions for Claude Code when opened in this folder |
| `tests/` | Automatic tests against a simulated Monitor |

---

## Rolling this out to a new company (for whoever helps set it up)

1. Send the prerequisites first: Monitor API option on, a new read-only API user with an API
   licence and module rights, the server address and company number, VPN access, and
   Claude Desktop installed and signed in on the user's PC.
2. Agree what Claude may read: modules, tables to close and fields to hide (`TABLES.md`).
   Accounting stays off until the finance manager has said yes.
3. Run the setup together on a short call: `setup.bat` → *All checks passed* → restart Claude
   → try the questions under **Try it**.
4. The password is typed into `config.env` on the user's PC only. If it was ever sent by
   email or chat, change it in Monitor afterwards.

Questions: contact the EGR AI team.
