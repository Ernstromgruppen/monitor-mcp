"""
Read-only client for the Monitor ERP API (Monitor G5, API v1).

Shared by server.py (the MCP server Claude talks to) and check_connection.py
(the test you run before connecting Claude).

Safety rules built into this file:
  * The ONLY POST request ever sent is the login. Everything else is GET.
    There is no code path that creates, changes or deletes data in Monitor.
  * Modules not listed in MONITOR_MODULES cannot be read.
  * Personnel, users, permissions, bank details and time recording are
    blocked even if their module is enabled.
  * Fields that look like passwords, bank accounts or personal ID numbers are
    removed from every answer before Claude sees it.
  * Every request is written to a local log file (never the password).
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)  # keep request URLs out of Claude's server log

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "config.env"
CATALOG_FILE = HERE / "entity_catalog.json"

PASSWORD_PLACEHOLDER = "PASTE_PASSWORD_HERE"

DEFAULTS: dict[str, str] = {
    "MONITOR_HOST": "",
    "MONITOR_PORT": "8001",
    "MONITOR_COMPANY": "",
    "MONITOR_LANGUAGE": "en",
    "MONITOR_USERNAME": "",
    "MONITOR_PASSWORD": "",
    "MONITOR_VERIFY_TLS": "false",
    "MONITOR_MODULES": "Sales,Inventory,Purchase,Manufacturing,Common",
    "MONITOR_MAX_ROWS": "500",
    "MONITOR_MAX_SCAN_ROWS": "5000",
    "MONITOR_TIMEOUT": "60",
    "MONITOR_LOG_FILE": "monitor-mcp-queries.log",
    # Company-level access rules (see config.env.template and TABLES.md)
    "MONITOR_EXCLUDE_TABLES": "Common/BusinessContactNoteHistories",
    "MONITOR_ONLY_TABLES": "",
    "MONITOR_HIDE_FIELDS": "",
    "MONITOR_SCHEME": "https",  # only changed for local testing
}

# Never readable, whatever MONITOR_MODULES says.
BLOCKED_MODULES = {"timerecording"}
BLOCKED_ENTITIES = {
    "common/persons",
    "common/personrelatives",
    "common/employmentperiods",
    "common/personmanufacturingprintsettings",
    "common/applicationusers",
    "common/applicationuserprinters",
    "common/permissions",
    "common/permissiongroups",
    "common/roles",
    "common/warehousepermissions",
    "common/businesscontactbankaccounts",
    "common/connectionprofiles",
    "common/blobdata",
    "common/entitychangelogs",
    "common/entitypropertychanges",
    "accounting/bankaccounts",
}

# Field names containing any of these (case-insensitive) are removed from answers.
SENSITIVE_FIELD_PARTS = (
    "password",
    "iban",
    "bankaccount",
    "bankgiro",
    "plusgiro",
    "swift",
    "socialsecurity",
    "personalidentity",
    "personalnumber",
    "personnummer",
)
SENSITIVE_FIELD_EXACT = {"bic", "bicaddress", "biccode"}


try:  # MCP passes a ToolError's message on to Claude (other errors become a generic text)
    from mcp.server.mcpserver.exceptions import ToolError as _ErrorBase  # mcp >= 2
except ImportError:
    try:
        from mcp.server.fastmcp.exceptions import ToolError as _ErrorBase  # mcp 1.x
    except ImportError:
        _ErrorBase = Exception


class MonitorError(_ErrorBase):
    """An error with a message that is safe and useful to show the user."""


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

def load_config(config_file: Path = CONFIG_FILE) -> dict[str, str]:
    """Read config.env (KEY=value lines). Real environment variables win."""
    values = dict(DEFAULTS)
    if config_file.exists():
        for raw in config_file.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            values[key] = val
    for key in DEFAULTS:
        env = os.environ.get(key)
        if env not in (None, ""):
            values[key] = env
    return values


def _as_int(values: dict[str, str], key: str, low: int, high: int) -> int:
    try:
        n = int(values[key])
    except (KeyError, ValueError):
        raise MonitorError(f"{key} must be a whole number (got {values.get(key)!r}).")
    return max(low, min(high, n))


@dataclass(kw_only=True)
class Settings:
    host: str
    port: int
    company: str
    language: str
    username: str
    password: str = field(repr=False, default="")
    verify: Any  # False, True or an ssl.SSLContext
    verify_label: str
    modules: list[str]
    max_rows: int
    max_scan_rows: int
    timeout: float
    log_file: Path | None
    scheme: str
    exclude_tables: list[str] = field(default_factory=list)
    only_tables: list[str] = field(default_factory=list)
    hide_fields: list[str] = field(default_factory=list)

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}/{self.language}/{self.company}/"

    @classmethod
    def from_values(cls, v: dict[str, str]) -> "Settings":
        problems = []
        host = v["MONITOR_HOST"].strip()
        if not host:
            problems.append("MONITOR_HOST is empty (the Monitor server address, e.g. 10.0.100.10).")
        company = v["MONITOR_COMPANY"].strip()
        parts = company.split(".")
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            problems.append(
                f"MONITOR_COMPANY must look like 001.1 (database number + .1), got {company!r}."
            )
        username = v["MONITOR_USERNAME"].strip()
        if not username:
            problems.append("MONITOR_USERNAME is empty (the Monitor API user).")
        password = v["MONITOR_PASSWORD"]
        if not password or password.strip() == PASSWORD_PLACEHOLDER:
            problems.append(
                "MONITOR_PASSWORD is not set. Open config.env and replace "
                f"{PASSWORD_PLACEHOLDER} with the API user's password."
            )
        language = (v["MONITOR_LANGUAGE"].strip() or "en").lower()
        if len(language) != 2 or not language.isalpha():
            problems.append(f"MONITOR_LANGUAGE must be a two-letter code like en or sv, got {language!r}.")
        if problems:
            raise MonitorError("Configuration problem:\n  - " + "\n  - ".join(problems))

        raw_verify = v["MONITOR_VERIFY_TLS"].strip()
        low = raw_verify.lower()
        if low in ("", "false", "0", "no", "off"):
            verify: Any = False
            verify_label = "off (Monitor uses a self-signed certificate)"
        elif low in ("true", "1", "yes", "on"):
            verify, verify_label = True, "on (system certificates)"
        else:
            cert = Path(raw_verify)
            if not cert.is_absolute():
                cert = HERE / cert
            if not cert.exists():
                raise MonitorError(f"MONITOR_VERIFY_TLS points to {cert}, which does not exist.")
            verify = ssl.create_default_context(cafile=str(cert))
            verify_label = f"on (certificate file {cert.name})"

        log_name = v["MONITOR_LOG_FILE"].strip()
        log_file = None
        if log_name and log_name.lower() not in ("none", "off", "false"):
            log_file = Path(log_name)
            if not log_file.is_absolute():
                log_file = HERE / log_file

        modules = _split_list(v["MONITOR_MODULES"])
        return cls(
            host=host,
            port=_as_int(v, "MONITOR_PORT", 1, 65535),
            company=company,
            language=language,
            username=username,
            password=password,
            verify=verify,
            verify_label=verify_label,
            modules=modules,
            max_rows=_as_int(v, "MONITOR_MAX_ROWS", 1, 5000),
            max_scan_rows=_as_int(v, "MONITOR_MAX_SCAN_ROWS", 100, 200000),
            timeout=float(_as_int(v, "MONITOR_TIMEOUT", 5, 600)),
            log_file=log_file,
            scheme=_scheme(v),
            exclude_tables=_split_list(v.get("MONITOR_EXCLUDE_TABLES", "")),
            only_tables=_split_list(v.get("MONITOR_ONLY_TABLES", "")),
            hide_fields=[f.lower() for f in _split_list(v.get("MONITOR_HIDE_FIELDS", ""))],
        )


def _split_list(text: str) -> list[str]:
    """Comma- or newline-separated list; ignores empty items and surrounding spaces."""
    return [p.strip() for p in re.split(r"[,\n;]", text or "") if p.strip()]


def _scheme(v: dict[str, str]) -> str:
    scheme = (v.get("MONITOR_SCHEME", "https").strip().lower() or "https")
    if scheme != "https" and os.environ.get("MONITOR_ALLOW_HTTP_FOR_TESTS") != "1":
        raise MonitorError("MONITOR_SCHEME must be https (the password would otherwise travel unencrypted).")
    return scheme


def load_settings() -> Settings:
    return Settings.from_values(load_config())


def tcp_reachable(host: str, port: int, timeout: float = 5.0) -> tuple[bool, str]:
    """Plain network test (the same thing as Test-NetConnection -Port)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, "ok"
    except socket.timeout:
        return False, "timed out"
    except OSError as exc:
        return False, exc.strerror or str(exc)


# --------------------------------------------------------------------------
# Entity catalogue and access rules
# --------------------------------------------------------------------------

_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,99}")


class Catalog:
    """Which Monitor tables Claude may read.

    Three layers, strictest wins:
      1. BLOCKED_MODULES / BLOCKED_ENTITIES: always blocked, cannot be opened by config.
      2. MONITOR_EXCLUDE_TABLES: tables the company has closed on top of that.
      3. MONITOR_ONLY_TABLES: if set, ONLY these tables are readable (allowlist).
    Table names in the config must exist in entity_catalog.json, so a typo stops
    the server instead of silently leaving a table open.
    """

    def __init__(
        self,
        enabled_modules: list[str],
        catalog_file: Path = CATALOG_FILE,
        *,
        exclude_tables: list[str] = (),
        only_tables: list[str] = (),
        hide_fields: list[str] = (),
    ):
        data = json.loads(catalog_file.read_text(encoding="utf-8"))
        self.all: dict[str, list[str]] = data["modules"]
        self._module_names = {m.lower(): m for m in self.all}
        self.enabled = []
        unknown_modules = []
        for m in enabled_modules:
            name = self._module_names.get(m.lower())
            if name is None:
                unknown_modules.append(m)
            elif m.lower() not in BLOCKED_MODULES and name not in self.enabled:
                self.enabled.append(name)
        if unknown_modules:
            raise MonitorError(
                f"MONITOR_MODULES has unknown module(s): {', '.join(unknown_modules)}. "
                f"Valid modules: {', '.join(self.all)}."
            )
        self.excluded = self._parse_tables("MONITOR_EXCLUDE_TABLES", exclude_tables)
        self.only = self._parse_tables("MONITOR_ONLY_TABLES", only_tables)
        set_privacy_rules(
            blocked_tables=BLOCKED_ENTITIES | self.excluded,
            hide_fields=hide_fields,
        )

    def _parse_tables(self, setting: str, names: list[str]) -> set[str]:
        out, problems = set(), []
        for raw in names:
            module, sep, entity = raw.replace(".", "/").partition("/")
            real_module = self._module_names.get(module.strip().lower())
            real_entity = None
            if sep and real_module:
                real_entity = next(
                    (e for e in self.all[real_module] if e.lower() == entity.strip().lower()), None
                )
            if real_entity is None:
                every = [f"{m}/{e}" for m, es in self.all.items() for e in es]
                close = difflib.get_close_matches(raw, every, n=3, cutoff=0.6)
                hint = f" (did you mean {', '.join(close)}?)" if close else ""
                problems.append(f"'{raw}'{hint}")
                continue
            out.add(f"{real_module}/{real_entity}".lower())
        if problems:
            raise MonitorError(
                f"{setting} has unknown table(s): {'; '.join(problems)}. "
                "Write them as Module/Table, exactly as in TABLES.md."
            )
        return out

    def block_reason(self, module: str, entity: str) -> str | None:
        key = f"{module}/{entity}".lower()
        if module.lower() in BLOCKED_MODULES or key in BLOCKED_ENTITIES:
            return f"{module}/{entity} is always blocked for privacy reasons."
        if key in self.excluded:
            return f"{module}/{entity} is excluded by the company (MONITOR_EXCLUDE_TABLES in config.env)."
        if self.only and key not in self.only:
            return f"{module}/{entity} is not in the company's list of allowed tables (MONITOR_ONLY_TABLES in config.env)."
        return None

    def is_blocked(self, module: str, entity: str) -> bool:
        return self.block_reason(module, entity) is not None

    def readable(self, module: str | None = None) -> dict[str, list[str]]:
        out = {}
        for m in self.enabled:
            if module and m.lower() != module.lower():
                continue
            out[m] = [e for e in self.all[m] if not self.is_blocked(m, e)]
        return out

    def resolve(self, name: str) -> tuple[str, str]:
        """Turn 'CustomerOrders', 'Sales/CustomerOrders' or 'Sales.CustomerOrders' into (module, entity)."""
        text = (name or "").strip().strip("/")
        if text.lower().startswith("monitor.api."):
            text = text[len("monitor.api."):]
        for sep in ("/", "."):
            if sep in text:
                module_part, _, entity_part = text.partition(sep)
                return self._resolve_in_module(module_part.strip(), entity_part.strip())
        if not text:
            raise MonitorError("No entity given. Use list_entities to see what can be read.")
        if not _NAME_RE.fullmatch(text):
            raise MonitorError(f"'{name}' is not a valid entity name (letters and digits only).")

        matches = []
        for m in self.enabled:
            for e in self.all[m]:
                if e.lower() == text.lower():
                    matches.append((m, e))
        if len(matches) == 1:
            m, e = matches[0]
            reason = self.block_reason(m, e)
            if reason:
                raise MonitorError(reason)
            return m, e
        if len(matches) > 1:
            options = ", ".join(f"{m}/{e}" for m, e in matches)
            raise MonitorError(f"'{name}' exists in several modules ({options}). Say which one, e.g. {matches[0][0]}/{matches[0][1]}.")

        for m, entities in self.all.items():
            if any(e.lower() == text.lower() for e in entities):
                if m.lower() in BLOCKED_MODULES:
                    raise MonitorError(f"{text} is in the {m} module, which is always blocked.")
                raise MonitorError(
                    f"{text} is in the {m} module, which is not enabled (MONITOR_MODULES = {', '.join(self.enabled)})."
                )
        every = [e for m in self.enabled for e in self.all[m]]
        close = difflib.get_close_matches(text, every, n=5, cutoff=0.6)
        hint = f" Did you mean: {', '.join(close)}?" if close else ""
        raise MonitorError(f"No entity called '{name}'.{hint} Use list_entities to see the options.")

    def _resolve_in_module(self, module: str, entity: str) -> tuple[str, str]:
        if not _NAME_RE.fullmatch(module or ""):
            raise MonitorError(f"'{module}' is not a valid module name.")
        if module.lower() in BLOCKED_MODULES:
            raise MonitorError(f"The {module} module is always blocked.")
        real_module = self._module_names.get(module.lower())
        if real_module is None:
            raise MonitorError(f"Unknown module '{module}'. Modules: {', '.join(self.all)}.")
        if real_module not in self.enabled:
            raise MonitorError(
                f"The {real_module} module is not enabled (MONITOR_MODULES = {', '.join(self.enabled)})."
            )
        if not _NAME_RE.fullmatch(entity or ""):
            raise MonitorError(f"'{entity}' is not a valid entity name (letters and digits only).")
        real_entity = next((e for e in self.all[real_module] if e.lower() == entity.lower()), entity)
        reason = self.block_reason(real_module, real_entity)
        if reason:
            raise MonitorError(reason)
        # Entities missing from the catalogue (newer Monitor versions) are allowed,
        # unless the company uses an allowlist (handled by block_reason above);
        # Monitor answers 404 if they do not exist.
        return real_module, real_entity


# --------------------------------------------------------------------------
# Cleaning Monitor's JSON
# --------------------------------------------------------------------------

# Set from config.env by Catalog(); defaults are the built-in rules only.
_extra_hidden_fields: tuple[str, ...] = ()
_blocked_names: set[str] = set()


def set_privacy_rules(blocked_tables: set[str], hide_fields: list[str] = ()) -> None:
    """Apply the company's extra field and table rules (on top of the built-in ones)."""
    global _extra_hidden_fields, _blocked_names
    _extra_hidden_fields = tuple(f.lower() for f in hide_fields if f)
    _blocked_names = {t.split("/", 1)[1] for t in blocked_tables}


def _is_sensitive(key: str) -> bool:
    k = key.lower()
    return (
        k in SENSITIVE_FIELD_EXACT
        or any(part in k for part in SENSITIVE_FIELD_PARTS)
        or any(part in k for part in _extra_hidden_fields)
    )


def clean_json(data: Any) -> Any:
    """
    Monitor's API uses .NET reference-preserving JSON: objects carry "$id",
    repeated objects become {"$ref": "n"} and lists may be wrapped in
    {"$values": [...]}. This turns that into plain JSON and strips
    sensitive fields.
    """
    ids: dict[str, Any] = {}

    def collect(o: Any) -> None:
        if isinstance(o, dict):
            if "$id" in o:
                ids[str(o["$id"])] = o
            for val in o.values():
                collect(val)
        elif isinstance(o, list):
            for val in o:
                collect(val)

    collect(data)

    def build(o: Any, stack: tuple[str, ...]) -> Any:
        if isinstance(o, dict):
            if "$ref" in o:
                ref = str(o["$ref"])
                target = ids.get(ref)
                if target is None or ref in stack:
                    return None
                return build(target, stack + (ref,))
            here = stack + ((str(o["$id"]),) if "$id" in o else ())
            if "$values" in o:
                return build(o["$values"], here)
            return {
                k: build(val, here)
                for k, val in o.items()
                if k not in ("$id", "$type") and not _is_sensitive(k)
            }
        if isinstance(o, list):
            return [build(val, stack) for val in o]
        return o

    cleaned = build(data, ())
    if isinstance(cleaned, dict) and isinstance(cleaned.get("value"), list):
        cleaned = cleaned["value"]
    return cleaned


set_privacy_rules(BLOCKED_ENTITIES)
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STRING_RE = re.compile(r"'(?:[^']|'')*'")


def check_expression(kind: str, text: str) -> None:
    """Refuse filters/selects/expands that touch sensitive fields or blocked tables."""
    if not text:
        return
    without_strings = _STRING_RE.sub("''", text)
    for ident in _IDENT_RE.findall(without_strings):
        low = ident.lower()
        if _is_sensitive(ident):
            raise MonitorError(f"The field '{ident}' is blocked for privacy reasons and cannot be used in {kind}.")
        if kind == "expand" and (low in _blocked_names or low.rstrip("s") in {b.rstrip("s") for b in _blocked_names}):
            raise MonitorError(f"'{ident}' is blocked for privacy reasons and cannot be expanded.")


def build_params(
    filter: str = "",
    select: str = "",
    orderby: str = "",
    expand: str = "",
    top: int | None = None,
    skip: int | None = None,
) -> dict[str, str]:
    for kind, text in (("filter", filter), ("select", select), ("orderby", orderby), ("expand", expand)):
        check_expression(kind, text or "")
    params: dict[str, str] = {}
    if filter and filter.strip():
        params["$filter"] = filter.strip()
    if select and select.strip():
        params["$select"] = ",".join(p.strip() for p in select.split(",") if p.strip())
    if orderby and orderby.strip():
        params["$orderby"] = orderby.strip()
    if expand and expand.strip():
        params["$expand"] = ",".join(p.strip() for p in expand.split(",") if p.strip())
    if top is not None:
        params["$top"] = str(int(top))
    if skip:
        params["$skip"] = str(int(skip))
    return params


_SAFE_IN_VALUES = "',()*"


def _query_string(params: dict[str, str]) -> str:
    # Keep '$' in the option names literal (as in Monitor's docs); encode values.
    return "&".join(f"{k}={quote(v, safe=_SAFE_IN_VALUES)}" for k, v in params.items())


# --------------------------------------------------------------------------
# The client
# --------------------------------------------------------------------------

class MonitorClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.s = settings
        self._lock = threading.RLock()
        self._session_id: str | None = None
        self._http = httpx.Client(
            base_url=settings.base_url,
            verify=settings.verify,
            timeout=settings.timeout,
            transport=transport,
            trust_env=False,  # never send Monitor traffic (or the password) via a system proxy
            headers={
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "User-Agent": "monitor-mcp-readonly/1.0",
            },
        )

    # ---- logging -------------------------------------------------------
    def log(self, **entry: Any) -> None:
        if not self.s.log_file:
            return
        entry = {"time": datetime.now().isoformat(timespec="seconds"), **entry}
        try:
            with self.s.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass  # logging must never break a query

    # ---- errors --------------------------------------------------------
    def _network_error(self, exc: Exception) -> MonitorError:
        text = str(exc)
        where = f"{self.s.host}:{self.s.port}"
        if "CERTIFICATE_VERIFY_FAILED" in text or "certificate" in text.lower():
            return MonitorError(
                f"Certificate check failed for {where}. Monitor uses a self-signed certificate: "
                "set MONITOR_VERIFY_TLS=false in config.env."
            )
        if isinstance(exc, httpx.ReadTimeout):
            return MonitorError(
                f"Monitor at {where} took longer than {int(self.s.timeout)} s to answer. "
                "Narrow the filter, select fewer fields, or raise MONITOR_TIMEOUT."
            )
        return MonitorError(
            f"Cannot reach Monitor at {where} ({type(exc).__name__}: {text or 'no details'}). "
            "Check that the VPN is connected and that MONITOR_HOST is correct."
        )

    @staticmethod
    def _explain(resp: httpx.Response, login: bool = False) -> MonitorError:
        body = resp.text.strip().strip('"')[:600]
        low = body.lower()
        code = resp.status_code
        if code == 403 and "not available" in low:
            return MonitorError(
                "Monitor says the API option is not enabled for this system "
                "('Monitor.API is not available'). Ask Monitor support to enable it."
            )
        if code == 403 and "mfa" in low:
            return MonitorError(
                "The API user requires two-step login (MFA). Use an API user without MFA."
            )
        if code == 403 and "login failed" in low:
            return MonitorError(
                "Login failed: wrong username or password for the API user "
                "(check MONITOR_USERNAME and MONITOR_PASSWORD in config.env)."
            )
        if code == 403 and "suspended" in low:
            return MonitorError(
                "Session suspended: another program logged in with the same Monitor user "
                "(for example Claude Desktop and Claude Code open at the same time). Try again."
            )
        if code == 403:
            return MonitorError(
                f"Monitor refused access (403): {body or 'no details'}. Usually the API user is "
                "missing a permission for this module/table in Monitor, or its API licence has not "
                "been activated yet (Monitor support activates it)."
            )
        if code == 401:
            return MonitorError("Monitor rejected the session (401). Try again; the server logs in again automatically.")
        if code == 404:
            return MonitorError(f"Not found (404): {body or 'entity or record does not exist'}. Check the entity name with list_entities.")
        if code == 400:
            return MonitorError(f"Monitor rejected the request (400): {body}")
        if code >= 500:
            return MonitorError(f"Monitor had an internal error ({code}): {body}")
        what = "login" if login else "request"
        return MonitorError(f"Unexpected answer to {what} from Monitor ({code}): {body}")

    # ---- session -------------------------------------------------------
    def login(self) -> None:
        with self._lock:
            started = time.monotonic()
            try:
                resp = self._http.post(
                    "login",
                    json={
                        "Username": self.s.username,
                        "Password": self.s.password,
                        "ForceRelogin": True,
                    },
                    headers={"Content-Type": "application/json"},
                )
            except httpx.HTTPError as exc:
                self.log(action="login", ok=False, error=type(exc).__name__)
                raise self._network_error(exc) from None
            ms = int((time.monotonic() - started) * 1000)
            if resp.status_code != 200:
                self.log(action="login", ok=False, status=resp.status_code, ms=ms)
                raise self._explain(resp, login=True)
            try:
                body = resp.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("MfaToken"):
                self.log(action="login", ok=False, error="mfa_required", ms=ms)
                raise MonitorError(
                    "The API user requires two-step login (MFA), which this server cannot do. "
                    "Use an API user without MFA."
                )
            session_id = resp.headers.get("X-Monitor-SessionId")
            if not session_id:
                self.log(action="login", ok=False, error="no_session_header", ms=ms)
                raise MonitorError("Monitor accepted the login but sent no X-Monitor-SessionId header.")
            self._session_id = session_id
            self.log(action="login", ok=True, user=self.s.username, ms=ms)

    def get(self, path: str, params: dict[str, str] | None = None, tool: str = "") -> Any:
        """GET api/v1/<path>. The only data request this client can make."""
        path = path.strip("/")
        url = f"api/v1/{path}"
        if params:
            url += "?" + _query_string(params)
        with self._lock:
            if not self._session_id:
                self.login()
            started = time.monotonic()
            resp = self._send(url)
            if resp.status_code == 401 or (
                resp.status_code == 403 and "suspended" in resp.text.lower()
            ):
                self._session_id = None
                self.login()
                resp = self._send(url)
            ms = int((time.monotonic() - started) * 1000)
            if resp.status_code != 200:
                self.log(action="get", tool=tool, path=path, params=params or {}, ok=False,
                         status=resp.status_code, ms=ms)
                raise self._explain(resp)
            try:
                data = clean_json(resp.json())
            except ValueError:
                raise MonitorError("Monitor answered with something that is not JSON.") from None
            rows = len(data) if isinstance(data, list) else 1
            self.log(action="get", tool=tool, path=path, params=params or {}, ok=True, rows=rows, ms=ms)
            return data

    def _send(self, url: str) -> httpx.Response:
        try:
            return self._http.get(url, headers={"X-Monitor-SessionId": self._session_id or ""})
        except httpx.HTTPError as exc:
            self.log(action="get", url=url, ok=False, error=type(exc).__name__)
            raise self._network_error(exc) from None

    def close(self) -> None:
        self._http.close()
