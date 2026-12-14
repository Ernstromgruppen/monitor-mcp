"""
Test the connection to Monitor WITHOUT Claude.

Run it (with the VPN connected) from this folder:

    py check_connection.py

It checks, in order: the settings in config.env, the network path to the
Monitor server, the login with the API user, and reading 3 customer orders.
Each step says what to fix if it fails.
"""

from __future__ import annotations

import sys

from monitor_client import (
    CONFIG_FILE,
    Catalog,
    MonitorClient,
    MonitorError,
    Settings,
    build_params,
    load_config,
    tcp_reachable,
)

try:  # show Nordic letters correctly in the Windows console
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


def ok(msg: str) -> None:
    print(f"  [OK]   {msg}")


def fail(msg: str, fix: str) -> int:
    print(f"  [FAIL] {msg}")
    print(f"         Fix: {fix}")
    print("\nConnection test FAILED. Fix the problem above and run this again.")
    return 1


def main() -> int:
    print("Monitor API connection test")
    print("=" * 40)

    # 1. Settings
    print("\n1. Settings (config.env)")
    if not CONFIG_FILE.exists():
        return fail(f"{CONFIG_FILE.name} not found next to this script.",
                    "Keep config.env in the same folder as check_connection.py.")
    try:
        s = Settings.from_values(load_config())
    except MonitorError as exc:
        return fail(str(exc), "Edit config.env (Notepad is fine) and save it.")
    ok(f"Server   {s.host}:{s.port}")
    ok(f"Company  {s.company}   Language {s.language}")
    ok(f"API user {s.username}   Password set ({len(s.password)} characters)")
    ok(f"Modules  {', '.join(s.modules)}")
    try:
        catalog = Catalog(s.modules, exclude_tables=s.exclude_tables,
                          only_tables=s.only_tables, hide_fields=s.hide_fields)
    except MonitorError as exc:
        return fail(str(exc), "Fix the table/module names in config.env (see TABLES.md) and save it.")
    readable = catalog.readable()
    total = sum(len(catalog.all[m]) for m in catalog.enabled)
    count = sum(len(v) for v in readable.values())
    ok(f"Tables   {count} of {total} readable in the enabled modules")
    if catalog.only:
        ok(f"         allowlist on (MONITOR_ONLY_TABLES): {len(catalog.only)} table(s)")
    if catalog.excluded:
        ok(f"         excluded by you: {', '.join(sorted(catalog.excluded))}")
    if s.hide_fields:
        ok(f"         extra hidden fields: {', '.join(s.hide_fields)}")
    ok(f"Certificate check {s.verify_label}")

    # 2. Network
    print("\n2. Network path to the Monitor server")
    reachable, why = tcp_reachable(s.host, s.port)
    if not reachable:
        return fail(
            f"Cannot open a connection to {s.host}:{s.port} ({why}).",
            "Connect the VPN first. If the VPN is on and this still fails, your company's IT "
            f"or Monitor must open port {s.port} to {s.host} for your VPN.",
        )
    ok(f"{s.host}:{s.port} is reachable")

    client = MonitorClient(s)
    try:
        # 3. Login
        print("\n3. Login with the API user")
        try:
            client.login()
        except MonitorError as exc:
            return fail(str(exc), "Check the username/password in config.env, or the API user in Monitor.")
        ok(f"Logged in as {s.username}")

        # 4. Read data
        if "CustomerOrders" in readable.get("Sales", []):
            test_table, params = "Sales/CustomerOrders", build_params(orderby="Id desc", top=3)
        else:
            first = next(((m, es[0]) for m, es in readable.items() if es), None)
            if first is None:
                return fail("No table is readable with the current settings.",
                            "Check MONITOR_MODULES, MONITOR_EXCLUDE_TABLES and MONITOR_ONLY_TABLES in config.env.")
            test_table, params = f"{first[0]}/{first[1]}", build_params(top=3)
        print(f"\n4. Reading 3 rows from {test_table}")
        try:
            rows = client.get(test_table, params, tool="check_connection")
        except MonitorError as exc:
            return fail(str(exc), f"The API user may lack permission to read {test_table} in Monitor.")
        if isinstance(rows, dict):
            rows = [rows]
        ok(f"Received {len(rows)} row(s)")
        for row in rows:
            shown = {k: row.get(k) for k in ("Id", "OrderNumber", "OrderDate", "CustomerId") if k in row}
            if not shown:
                shown = dict(list(row.items())[:4])
            print(f"         {shown}")
        if rows:
            print(f"         (each order has {len(rows[0])} fields)")
    finally:
        client.close()

    print("\nAll checks passed. Monitor is ready to be connected to Claude.")
    print("Next: add Monitor to Claude with one of:")
    print("        py install.py --desktop    (Claude Desktop)")
    print("        py install.py --code       (Claude Code)")
    print("        py install.py --both")
    return 0


if __name__ == "__main__":
    sys.exit(main())
