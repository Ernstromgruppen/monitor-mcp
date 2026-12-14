"""
Connect the Monitor MCP server to Claude Desktop and/or Claude Code.

    py install.py            asks which one
    py install.py --desktop  Claude Desktop only
    py install.py --code     Claude Code only
    py install.py --both     both
    py install.py --show     only print what would be added, change nothing

Claude Desktop: adds a "monitor" entry to claude_desktop_config.json (other
entries are kept, and a backup of the old file is saved next to it).
Claude Code: runs `claude mcp add --scope user monitor -- <python> server.py`.

The password is NOT copied into Claude's settings; server.py reads it from
config.env in this folder.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = HERE / "server.py"
NAME = "monitor"


def server_entry() -> dict:
    return {"command": sys.executable, "args": [str(SERVER)]}


def desktop_config_path() -> Path:
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        standard = appdata / "Claude" / "claude_desktop_config.json"
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        # Claude Desktop installed as a Windows app package keeps its files here instead.
        packaged = sorted((local / "Packages").glob("Claude_*/LocalCache/Roaming/Claude"))
        for folder in packaged:
            if (folder / "claude_desktop_config.json").exists():
                return folder / "claude_desktop_config.json"
        if standard.exists():
            return standard
        if packaged:
            return packaged[0] / "claude_desktop_config.json"
        return standard
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def install_desktop(show_only: bool, config_path: Path | None = None) -> bool:
    path = config_path or desktop_config_path()
    print(f"\nClaude Desktop config file: {path}")
    config: dict = {}
    if path.exists():
        text = path.read_text(encoding="utf-8-sig").strip()
        if text:
            try:
                config = json.loads(text)
            except json.JSONDecodeError as exc:
                print(f"  [FAIL] The file is not valid JSON ({exc}). Nothing was changed.")
                print("         Open it via Claude Desktop > Settings > Developer > Edit Config and fix it.")
                return False
        if not isinstance(config, dict):
            print("  [FAIL] The file does not contain a JSON object. Nothing was changed.")
            return False

    servers = config.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        print('  [FAIL] "mcpServers" in the file is not an object. Nothing was changed.')
        return False
    replacing = NAME in servers
    servers[NAME] = server_entry()
    new_text = json.dumps(config, indent=2, ensure_ascii=False)

    if show_only:
        print(f'  Would {"replace" if replacing else "add"} under "mcpServers" (other entries kept):')
        print(json.dumps({NAME: servers[NAME]}, indent=2))
        return True

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(f"{path.name}.backup-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(path, backup)
        print(f"  Backup of the old file: {backup.name}")
    path.write_text(new_text + "\n", encoding="utf-8")
    print(f"  [OK]   {'Updated' if replacing else 'Added'} the \"{NAME}\" server.")
    print("  Next: fully quit Claude Desktop (right-click the Claude icon in the taskbar tray > Quit),")
    print("        open it again, and check Settings > Developer: \"monitor\" should be running.")
    return True


def install_code(show_only: bool) -> bool:
    cmd_tail = ["mcp", "add", "--scope", "user", NAME, "--", sys.executable, str(SERVER)]
    claude = shutil.which("claude")
    printable = "claude " + " ".join(f'"{a}"' if " " in a else a for a in cmd_tail)
    print("\nClaude Code")
    if show_only:
        print(f"  Would run: {printable}")
        return True
    if not claude:
        print("  [FAIL] The 'claude' command was not found. Install Claude Code first, open a new")
        print(f"         terminal, then run:\n         {printable}")
        return False

    def run(args: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run([claude, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    result = run(cmd_tail)
    if result.returncode != 0 and "already exists" in (result.stdout + result.stderr).lower():
        run(["mcp", "remove", NAME, "--scope", "user"])
        result = run(cmd_tail)
    if result.returncode != 0:
        print(f"  [FAIL] {(result.stderr or result.stdout).strip()}")
        print(f"         You can run it by hand:\n         {printable}")
        return False
    print(f"  [OK]   Added \"{NAME}\" to Claude Code (all projects).")
    print("  Next: start a NEW Claude Code session and type /mcp - \"monitor\" should be connected.")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--desktop", action="store_true", help="Claude Desktop only")
    group.add_argument("--code", action="store_true", help="Claude Code only")
    group.add_argument("--both", action="store_true", help="both")
    parser.add_argument("--show", action="store_true", help="print what would change, change nothing")
    parser.add_argument("--config-path", type=Path, help="use this claude_desktop_config.json instead")
    args = parser.parse_args()

    if not SERVER.exists():
        print("server.py is missing from this folder.")
        return 1
    print(f"Python used to run the server: {sys.executable}")
    print(f"Server file:                   {SERVER}")

    desktop, code = args.desktop or args.both, args.code or args.both
    if not (desktop or code):
        print("\nWhere should Monitor be added?")
        print("  1 = Claude Desktop   2 = Claude Code   3 = both")
        try:
            choice = input("Choose 1, 2 or 3: ").strip()
        except EOFError:
            print("\nNo answer given. Run again with --desktop, --code or --both.")
            return 1
        desktop, code = choice in ("1", "3"), choice in ("2", "3")
        if not (desktop or code):
            print("Nothing chosen; nothing changed.")
            return 1

    ok = True
    if desktop:
        ok = install_desktop(args.show, args.config_path) and ok
    if code:
        ok = install_code(args.show) and ok
    if ok and not args.show:
        print("\nDone. Remember: the VPN must be connected when you use Monitor in Claude.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
