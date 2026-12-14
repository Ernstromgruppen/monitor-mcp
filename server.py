"""
Monitor ERP -> Claude: a small, READ-ONLY MCP server.

Claude Desktop / Claude Code start this file themselves (over stdio) when they
open. It logs in to the Monitor API with the API user in config.env and gives
Claude five tools:

    list_entities    which Monitor tables can be read
    describe_entity  which fields a table has (read from one live record)
    query            read rows with filter / select / order / paging
    get_by_id        read one record by its Id
    aggregate        count and sum over many rows, grouped (e.g. per customer)

Nothing in this file can write to Monitor. See monitor_client.py for the
safety rules. Never print to stdout here: stdout is the MCP channel.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from collections import defaultdict
from typing import Any

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from monitor_client import Catalog, MonitorClient, MonitorError, build_params, load_settings

INSTRUCTIONS = """\
These tools read LIVE data from the company's Monitor ERP system (read-only; nothing can be changed).

How to work:
1. Find the table with list_entities (e.g. Sales/CustomerOrders, Sales/CustomerOrderRows,
   Sales/Customers, Purchase/PurchaseOrders, Purchase/PurchaseOrderRows, Purchase/Suppliers,
   Inventory/Parts, Inventory/StockTransactions, Manufacturing/ManufacturingOrders).
2. ALWAYS call describe_entity before filtering on a table you have not used yet: field
   names differ from what you might guess, and it shows real example values.
3. Use query for lists and details, aggregate for totals/rankings over many rows
   (e.g. order value per customer). aggregate pages through the data for you.
4. Ask only for the fields you need (select) to keep answers small and fast.

Filter syntax (Monitor's OData-like dialect):
- Comparison: eq, neq, lt, gt, le, ge. Logic: and, or. Strings in single quotes.
  Example: PartNumber eq 'ABC-100' and StandardPrice gt 200
- Dates: prefer functions, e.g. year(OrderDate) eq 2026 and month(OrderDate) ge 4,
  or DeliveryDate lt now().
- Text: strcontains(Description, 'pump'), startswith(PartNumber, 'VT'), like(Name, 'Nor%')
- Lists: contains(Status, 2, 3)  (means Status IN (2, 3))
- Nulls: isnull(Field), isnotnull(Field), not(...)
- If Monitor rejects a function (400), fall back to plain comparisons,
  e.g. OrderDate ge '2026-01-01' and OrderDate lt '2027-01-01', or like(Name, '%pump%').
- Expand related data with expand (only fields Monitor marks expandable), e.g. expand=Rows.

Rules:
- Results are capped per call; if 'more_rows_may_exist' is true, say the list is partial
  or use skip / aggregate. If aggregate reports complete=false, say the totals are partial.
- Status fields are often numbers; check describe_entity examples before interpreting them.
- Avoid very large scans during office hours (06-18) unless the user asks for them.
- Personnel, users, permissions, bank details and time recording are blocked on purpose.
- Answer in the user's language and mention which Monitor table the answer came from.
"""

mcp = _Server(name="monitor", instructions=INSTRUCTIONS)

_client: MonitorClient | None = None
_catalog: Catalog | None = None
_field_cache: dict[str, dict[str, Any]] = {}
_state_lock = threading.Lock()

# Keep each answer well below the size Claude accepts from one tool call.
MAX_RESPONSE_CHARS = 60_000


def _state() -> tuple[MonitorClient, Catalog]:
    """Create the client on first use, so a config problem shows up as a clear tool error."""
    global _client, _catalog
    with _state_lock:
        if _client is None or _catalog is None:
            settings = load_settings()
            _catalog = Catalog(
                settings.modules,
                exclude_tables=settings.exclude_tables,
                only_tables=settings.only_tables,
                hide_fields=settings.hide_fields,
            )
            _client = MonitorClient(settings)
        return _client, _catalog


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _clamp_top(top: int, cap: int) -> int:
    try:
        top = int(top)
    except (TypeError, ValueError):
        top = 50
    return max(1, min(top, cap))


@mcp.tool()
def list_entities(module: str = "", search: str = "") -> dict:
    """List the Monitor tables (entities) that may be read, grouped by module.

    Args:
        module: Optional module to show only, e.g. "Sales", "Purchase", "Inventory",
            "Manufacturing", "Common".
        search: Optional text to filter entity names, e.g. "order" or "supplier".
    """
    client, catalog = _state()
    readable = catalog.readable(module or None)
    if module and not readable:
        raise MonitorError(f"Module '{module}' is not enabled. Enabled: {', '.join(catalog.enabled)}.")
    if search:
        needle = search.lower()
        readable = {m: [e for e in es if needle in e.lower()] for m, es in readable.items()}
        readable = {m: es for m, es in readable.items() if es}
    return {
        "enabled_modules": catalog.enabled,
        "entities": {m: [f"{m}/{e}" for e in es] for m, es in readable.items()},
        "note": "Use describe_entity on a table before filtering on its fields.",
    }


def _describe(module: str, entity: str) -> dict[str, Any]:
    key = f"{module}/{entity}"
    if key in _field_cache:
        return _field_cache[key]
    client, _ = _state()
    rows = client.get(f"{module}/{entity}", build_params(top=1), tool="describe_entity")
    if isinstance(rows, dict):
        rows = [rows]
    if not rows:
        result = {
            "entity": key,
            "fields": [],
            "note": "The table is empty, so its fields cannot be shown from data.",
        }
    else:
        row = rows[0]
        fields = []
        for name, value in row.items():
            if value is None:
                kind = "null (empty here, or an expandable sub-entity)"
            elif isinstance(value, bool):
                kind = "boolean"
            elif isinstance(value, (int, float)):
                kind = "number"
            elif isinstance(value, str):
                kind = "text/date"
            elif isinstance(value, list):
                kind = f"list ({len(value)} items)"
            else:
                kind = "object"
            example = value
            if isinstance(value, str) and len(value) > 60:
                example = value[:60] + "..."
            elif isinstance(value, (list, dict)):
                example = "(nested)"
            fields.append({"name": name, "type": kind, "example": example})
        result = {
            "entity": key,
            "fields": fields,
            "note": (
                "Types and examples come from one live record. Null fields may be "
                "expandable (use expand=FieldName). Full reference: https://api.monitor.se"
            ),
        }
    _field_cache[key] = result
    return result


@mcp.tool()
def describe_entity(entity: str) -> dict:
    """Show the fields of a Monitor table, with types and example values from one live record.

    Args:
        entity: Table name, e.g. "Sales/CustomerOrders" or just "CustomerOrders".
    """
    _, catalog = _state()
    module, name = catalog.resolve(entity)
    return _describe(module, name)


@mcp.tool()
def query(
    entity: str,
    filter: str = "",
    select: str = "",
    orderby: str = "",
    expand: str = "",
    top: int = 50,
    skip: int = 0,
) -> dict:
    """Read rows from a Monitor table.

    Args:
        entity: Table, e.g. "Sales/CustomerOrders".
        filter: Monitor filter, e.g. "year(OrderDate) eq 2026 and CustomerId eq 123".
        select: Comma-separated fields to return, e.g. "Id,OrderNumber,OrderDate,CustomerId".
        orderby: Field to sort by, optionally with " desc", e.g. "OrderDate desc".
        expand: Comma-separated expandable fields to include, e.g. "Rows".
        top: Max rows to return (capped by MONITOR_MAX_ROWS, default cap 500).
        skip: Rows to skip, for paging (combine with orderby).
    """
    client, catalog = _state()
    module, name = catalog.resolve(entity)
    top = _clamp_top(top, client.s.max_rows)
    params = build_params(filter, select, orderby, expand, top, max(0, int(skip or 0)))
    rows = client.get(f"{module}/{name}", params, tool="query")
    if isinstance(rows, dict):
        rows = [rows]
    kept, used = [], 0
    for row in rows:
        used += _size(row)
        if kept and used > MAX_RESPONSE_CHARS:
            break
        kept.append(row)
    cut_for_size = len(kept) < len(rows)
    more = cut_for_size or len(rows) >= top
    result = {
        "entity": f"{module}/{name}",
        "rows_returned": len(kept),
        "more_rows_may_exist": more,
        "next_skip": (int(skip or 0) + len(kept)) if more else None,
        "rows": kept,
    }
    if cut_for_size:
        result["note"] = (
            f"Answer shortened to {len(kept)} rows to stay within size limits. "
            "Use select to ask for fewer fields, or continue with next_skip."
        )
    return result


@mcp.tool()
def get_by_id(entity: str, id: int, expand: str = "", select: str = "") -> dict:
    """Read one record by its numeric Id.

    Args:
        entity: Table, e.g. "Sales/CustomerOrders".
        id: The record's Id (a number, not the order number shown in Monitor).
        expand: Optional expandable fields to include, e.g. "Rows".
        select: Optional comma-separated fields to return.
    """
    client, catalog = _state()
    module, name = catalog.resolve(entity)
    try:
        record_id = int(id)
    except (TypeError, ValueError):
        raise MonitorError("id must be the numeric Id. To find a record by its number, use query with a filter.")
    params = build_params(select=select, expand=expand)
    data = client.get(f"{module}/{name}/{record_id}", params or None, tool="get_by_id")
    if _size(data) > MAX_RESPONSE_CHARS:
        raise MonitorError(
            "This record is too large to return in full (often because of expand). "
            "Use select to pick fields, or drop expand and read the sub-rows with query."
        )
    return {"entity": f"{module}/{name}", "id": record_id, "record": data}


def _group_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return value


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


@mcp.tool()
def aggregate(
    entity: str,
    sum_fields: str = "",
    group_by: str = "",
    filter: str = "",
    top_groups: int = 25,
    max_rows: int = 0,
) -> dict:
    """Count rows and sum numeric fields over many rows, optionally grouped.

    Use this for totals and rankings, e.g. order value per customer this year.
    It pages through Monitor 500 rows at a time and returns only the summary.

    Args:
        entity: Table, e.g. "Sales/CustomerOrderRows".
        sum_fields: Comma-separated numeric fields to sum, e.g. "Amount,Quantity".
        group_by: Comma-separated fields to group by, e.g. "CustomerId". Empty = grand total.
        filter: Monitor filter, e.g. "year(OrderDate) eq 2026".
        top_groups: How many groups to return, largest first (by the first sum field, else count).
        max_rows: Max rows to scan (0 = MONITOR_MAX_SCAN_ROWS, default 5000).
    """
    client, catalog = _state()
    module, name = catalog.resolve(entity)
    sums = [f.strip() for f in sum_fields.split(",") if f.strip()]
    groups = [g.strip() for g in group_by.split(",") if g.strip()]
    if any("." in f for f in sums + groups):
        raise MonitorError("aggregate only works on the table's own fields (no dotted/expanded fields).")
    limit = client.s.max_scan_rows if not max_rows else max(1, min(int(max_rows), client.s.max_scan_rows))
    page = 500
    select = ",".join(dict.fromkeys(["Id"] + groups + sums))
    ordered_paging = True

    def fetch(top: int, skip: int) -> list:
        params = build_params(filter=filter, select=select,
                              orderby="Id" if ordered_paging else "", top=top, skip=skip)
        rows = client.get(f"{module}/{name}", params, tool="aggregate")
        return [rows] if isinstance(rows, dict) else rows

    totals: dict[tuple, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    scanned, complete = 0, False
    while scanned < limit:
        want = min(page, limit - scanned)
        try:
            rows = fetch(want, scanned)
        except MonitorError as exc:
            # Table without an Id field: page without a fixed order (flagged below).
            if scanned == 0 and ordered_paging and re.search(r"\bId\b", str(exc)):
                ordered_paging = False
                select = ",".join(dict.fromkeys(groups + sums)) or ""
                continue
            raise
        for row in rows:
            key = tuple(_group_value(row.get(g)) for g in groups)
            bucket = totals[key]
            bucket["__count"] += 1
            for f in sums:
                num = _number(row.get(f))
                if num is not None:
                    bucket[f] += num
        scanned += len(rows)
        if len(rows) < want:
            complete = True
            break
    if not complete and scanned >= limit:
        complete = not fetch(1, scanned)  # exactly at the limit? check for one more row

    sort_field = sums[0] if sums else "__count"
    ordered = sorted(totals.items(), key=lambda kv: kv[1].get(sort_field, 0.0), reverse=True)
    top_groups = max(1, min(int(top_groups or 25), 500))
    result_groups = []
    for key, bucket in ordered[:top_groups]:
        item: dict[str, Any] = {g: v for g, v in zip(groups, key)}
        item["count"] = int(bucket["__count"])
        for f in sums:
            item[f"sum_{f}"] = round(bucket.get(f, 0.0), 2)
        result_groups.append(item)

    grand = {"count": int(sum(b["__count"] for b in totals.values()))}
    for f in sums:
        grand[f"sum_{f}"] = round(sum(b.get(f, 0.0) for b in totals.values()), 2)

    note = None
    if not complete:
        note = (f"Stopped after {scanned} rows (limit). Totals are PARTIAL; narrow the filter "
                "or raise max_rows / MONITOR_MAX_SCAN_ROWS.")
    elif not ordered_paging and scanned > page:
        complete = False
        note = ("This table has no Id to page by, so rows may have been counted twice or missed. "
                "Treat the totals as approximate, or narrow the filter to under 500 rows.")
    return {
        "entity": f"{module}/{name}",
        "filter": filter or None,
        "rows_scanned": scanned,
        "complete": complete,
        "note": note,
        "groups_total": len(totals),
        "groups": result_groups,
        "grand_total": grand,
    }


def main() -> None:
    try:
        mcp.run()
    finally:
        if _client is not None:
            _client.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        sys.stderr.write(__doc__ or "")
        sys.exit(0)
    main()
