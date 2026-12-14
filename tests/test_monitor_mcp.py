"""
Tests against a simulated Monitor API (no network, no real Monitor needed).

    py -m unittest discover tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import monitor_client as mc  # noqa: E402
import server  # noqa: E402

BASE = "/en/001.1/"


class FakeMonitor:
    """Behaves like the parts of the Monitor API v1 that the server uses."""

    def __init__(self, orders: int = 1234, mfa: bool = False, api_enabled: bool = True):
        self.orders = [
            {"Id": i, "OrderNumber": 10000 + i, "CustomerId": i % 7,
             "TotalAmount": float(i % 10) * 10.0, "Status": 2}
            for i in range(1, orders + 1)
        ]
        self.mfa = mfa
        self.api_enabled = api_enabled
        self.session = None
        self.logins = 0
        self.requests: list[httpx.Request] = []
        self.suspend_next = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        assert path.startswith(BASE), path
        rest = path[len(BASE):]
        if not self.api_enabled:
            return httpx.Response(403, json="Monitor.API is not available for this system")

        if rest == "login":
            assert request.method == "POST"
            body = json.loads(request.content)
            if body["Username"] != "CLAUDE" or body["Password"] != "secret":
                return httpx.Response(403, json="User login failed")
            self.logins += 1
            if self.mfa:
                return httpx.Response(200, json={"$id": "1", "SessionId": "x", "MfaToken": "tok"})
            self.session = f"sess-{self.logins}"
            return httpx.Response(200, headers={"X-Monitor-SessionId": self.session},
                                  json={"$id": "1", "SessionId": "x", "MfaToken": None})

        # Every other call must be a read.
        assert request.method == "GET", f"server tried {request.method} {rest}"
        if request.headers.get("X-Monitor-SessionId") != self.session:
            return httpx.Response(401, json="Invalid session")
        if self.suspend_next:
            self.suspend_next = False
            self.session = "someone-else"
            return httpx.Response(403, json="Session suspended")

        raw_query = request.url.query.decode()
        if raw_query:
            assert "%24" not in raw_query, "query option names must keep a literal $"
        params = request.url.params
        if "bad" in params.get("$filter", ""):
            return httpx.Response(400, json="Invalid filter clause: unexpected token")

        if rest == "api/v1/Sales/CustomerOrders/5":
            return httpx.Response(200, json={
                "$id": "1", "Id": 5, "OrderNumber": 10005,
                "Customer": {"$id": "2", "Name": "Kunde AS", "BankAccountNumber": "1234",
                             "Iban": "NO93", "Address": {"$id": "3", "City": "Bergen"}},
                "InvoiceCustomer": {"$ref": "2"},
            })
        if rest == "api/v1/Sales/CustomerOrders":
            rows = list(self.orders)
            if params.get("$orderby") == "Id desc":
                rows.reverse()
            skip = int(params.get("$skip", 0))
            top = int(params.get("$top", len(rows)))
            rows = rows[skip: skip + top]
            if "$select" in params:
                keep = params["$select"].split(",")
                rows = [{k: r[k] for k in keep if k in r} for r in rows]
            values = [{"$id": str(i + 2), **r} for i, r in enumerate(rows)]
            return httpx.Response(200, json={"$id": "1", "$values": values})
        if rest == "api/v1/Sales/Customers":
            return httpx.Response(200, json=[])
        return httpx.Response(404, json="Query provider not found")


def make_settings(**overrides) -> mc.Settings:
    values = dict(mc.DEFAULTS)
    values.update({
        "MONITOR_HOST": "10.0.100.10", "MONITOR_COMPANY": "001.1",
        "MONITOR_USERNAME": "CLAUDE", "MONITOR_PASSWORD": "secret",
        "MONITOR_LOG_FILE": str(Path(tempfile.mkdtemp()) / "q.log"),
    })
    values.update(overrides)
    return mc.Settings.from_values(values)


def use_fake(fake: FakeMonitor, **overrides) -> mc.MonitorClient:
    settings = make_settings(**overrides)
    client = mc.MonitorClient(settings, transport=httpx.MockTransport(fake))
    server._client = client
    server._catalog = mc.Catalog(settings.modules)
    server._field_cache.clear()
    return client


class ConfigTests(unittest.TestCase):
    def test_config_file_and_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.env"
            cfg.write_text("# c\nMONITOR_HOST=1.2.3.4\nMONITOR_PASSWORD=\"p#w = x\"\n", encoding="utf-8")
            values = mc.load_config(cfg)
            self.assertEqual(values["MONITOR_HOST"], "1.2.3.4")
            self.assertEqual(values["MONITOR_PASSWORD"], "p#w = x")
            self.assertEqual(values["MONITOR_PORT"], "8001")

    def test_placeholder_password_is_rejected(self):
        with self.assertRaises(mc.MonitorError) as ctx:
            make_settings(MONITOR_PASSWORD=mc.PASSWORD_PLACEHOLDER)
        self.assertIn("PASTE_PASSWORD_HERE", str(ctx.exception))

    def test_bad_company_number(self):
        with self.assertRaises(mc.MonitorError):
            make_settings(MONITOR_COMPANY="001")

    def test_shipped_config_is_a_clean_template(self):
        values = mc.load_config(ROOT / "config.env.template")
        self.assertEqual(values["MONITOR_PASSWORD"], "PASTE_PASSWORD_HERE")
        self.assertEqual(values["MONITOR_HOST"], "")      # no company-specific server in the repo
        self.assertEqual(values["MONITOR_COMPANY"], "")
        self.assertEqual(values["MONITOR_USERNAME"], "CLAUDE")
        self.assertEqual(values["MONITOR_VERIFY_TLS"], "false")
        self.assertNotIn("Accounting", values["MONITOR_MODULES"])


class ClientTests(unittest.TestCase):
    def test_login_and_read(self):
        fake = FakeMonitor(orders=3)
        client = use_fake(fake)
        rows = client.get("Sales/CustomerOrders", mc.build_params(top=2))
        self.assertEqual(len(rows), 2)
        self.assertNotIn("$id", rows[0])
        self.assertEqual(fake.logins, 1)

    def test_only_login_is_post(self):
        fake = FakeMonitor(orders=600)
        use_fake(fake)
        server.query("CustomerOrders", top=5)
        server.aggregate("Sales/CustomerOrders", sum_fields="TotalAmount", group_by="CustomerId")
        server.get_by_id("Sales/CustomerOrders", 5)
        methods = {(r.method, r.url.path.endswith("/login")) for r in fake.requests}
        self.assertEqual(methods, {("POST", True), ("GET", False)})

    def test_wrong_password(self):
        fake = FakeMonitor()
        client = use_fake(fake, MONITOR_PASSWORD="nope")
        with self.assertRaises(mc.MonitorError) as ctx:
            client.login()
        self.assertIn("wrong username or password", str(ctx.exception))

    def test_generic_403_explains_permissions_and_licence(self):
        resp = httpx.Response(403, json="Access denied")
        err = mc.MonitorClient._explain(resp)
        self.assertIn("403", str(err))
        self.assertIn("licence", str(err))

    def test_mfa_user_is_explained(self):
        client = use_fake(FakeMonitor(mfa=True))
        with self.assertRaises(mc.MonitorError) as ctx:
            client.login()
        self.assertIn("MFA", str(ctx.exception))

    def test_api_not_enabled_is_explained(self):
        client = use_fake(FakeMonitor(api_enabled=False))
        with self.assertRaises(mc.MonitorError) as ctx:
            client.login()
        self.assertIn("not enabled", str(ctx.exception))

    def test_relogin_after_suspended_session(self):
        fake = FakeMonitor(orders=3)
        client = use_fake(fake)
        client.get("Sales/CustomerOrders")
        fake.suspend_next = True
        rows = client.get("Sales/CustomerOrders")
        self.assertEqual(len(rows), 3)
        self.assertEqual(fake.logins, 2)

    def test_bad_filter_message(self):
        use_fake(FakeMonitor())
        with self.assertRaises(mc.MonitorError) as ctx:
            server.query("Sales/CustomerOrders", filter="bad syntax")
        self.assertIn("400", str(ctx.exception))

    def test_unreachable_server_mentions_vpn(self):
        def down(request):
            raise httpx.ConnectTimeout("timed out", request=request)
        settings = make_settings()
        client = mc.MonitorClient(settings, transport=httpx.MockTransport(down))
        with self.assertRaises(mc.MonitorError) as ctx:
            client.login()
        self.assertIn("VPN", str(ctx.exception))

    def test_log_written_without_password(self):
        fake = FakeMonitor(orders=3)
        client = use_fake(fake)
        client.get("Sales/CustomerOrders")
        log = client.s.log_file.read_text(encoding="utf-8")
        self.assertIn("Sales/CustomerOrders", log)
        self.assertNotIn("secret", log)


class CleaningTests(unittest.TestCase):
    def test_refs_resolved_and_sensitive_fields_removed(self):
        use_fake(FakeMonitor())
        record = server.get_by_id("Sales/CustomerOrders", 5)["record"]
        self.assertEqual(record["InvoiceCustomer"]["Name"], "Kunde AS")
        self.assertEqual(record["Customer"]["Address"]["City"], "Bergen")
        self.assertNotIn("BankAccountNumber", record["Customer"])
        self.assertNotIn("Iban", record["Customer"])
        self.assertNotIn("$id", json.dumps(record))

    def test_circular_reference_does_not_loop(self):
        data = {"$id": "1", "Name": "a", "Self": {"$ref": "1"}}
        self.assertEqual(mc.clean_json(data), {"Name": "a", "Self": None})


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.cat = mc.Catalog(["Sales", "Inventory", "Purchase", "Manufacturing", "Common"])

    def test_resolve_forms(self):
        for name in ("CustomerOrders", "Sales/CustomerOrders", "sales.customerorders",
                     "Monitor.API.Sales.CustomerOrders"):
            self.assertEqual(self.cat.resolve(name), ("Sales", "CustomerOrders"))

    def test_blocked(self):
        for name in ("Common/Persons", "Persons", "Common/ApplicationUsers",
                     "TimeRecording/SalaryTypes", "Common/BusinessContactBankAccounts"):
            with self.assertRaises(mc.MonitorError, msg=name):
                self.cat.resolve(name)
        self.assertNotIn("Common/Persons", str(self.cat.readable()))

    def test_accounting_off_by_default(self):
        with self.assertRaises(mc.MonitorError) as ctx:
            self.cat.resolve("Vouchers")
        self.assertIn("not enabled", str(ctx.exception))

    def test_typo_suggestion(self):
        with self.assertRaises(mc.MonitorError) as ctx:
            self.cat.resolve("CustomerOrder")
        self.assertIn("CustomerOrders", str(ctx.exception))

    def test_path_injection_rejected(self):
        with self.assertRaises(mc.MonitorError):
            self.cat.resolve("Sales/../../login")


class ToolTests(unittest.TestCase):
    def test_list_entities(self):
        use_fake(FakeMonitor())
        out = server.list_entities(module="Sales", search="order")
        self.assertIn("Sales/CustomerOrders", out["entities"]["Sales"])

    def test_query_caps_rows(self):
        use_fake(FakeMonitor(orders=900), MONITOR_MAX_ROWS="500")
        out = server.query("Sales/CustomerOrders", top=10000)
        self.assertEqual(out["rows_returned"], 500)
        self.assertTrue(out["more_rows_may_exist"])
        self.assertEqual(out["next_skip"], 500)

    def test_query_select_and_order(self):
        use_fake(FakeMonitor(orders=10))
        out = server.query("Sales/CustomerOrders", select="Id,OrderNumber", orderby="Id desc", top=3)
        self.assertEqual([r["Id"] for r in out["rows"]], [10, 9, 8])
        self.assertEqual(set(out["rows"][0]), {"Id", "OrderNumber"})

    def test_describe_entity(self):
        use_fake(FakeMonitor(orders=3))
        out = server.describe_entity("CustomerOrders")
        names = [f["name"] for f in out["fields"]]
        self.assertIn("OrderNumber", names)

    def test_describe_empty_table(self):
        use_fake(FakeMonitor())
        out = server.describe_entity("Sales/Customers")
        self.assertEqual(out["fields"], [])

    def test_aggregate_complete(self):
        fake = FakeMonitor(orders=1234)
        use_fake(fake)
        out = server.aggregate("Sales/CustomerOrders", sum_fields="TotalAmount", group_by="CustomerId")
        self.assertTrue(out["complete"])
        self.assertEqual(out["rows_scanned"], 1234)
        self.assertEqual(out["grand_total"]["count"], 1234)
        expected = sum(o["TotalAmount"] for o in fake.orders)
        self.assertAlmostEqual(out["grand_total"]["sum_TotalAmount"], expected)
        sums = [g["sum_TotalAmount"] for g in out["groups"]]
        self.assertEqual(sums, sorted(sums, reverse=True))

    def test_aggregate_exactly_at_limit_is_complete(self):
        use_fake(FakeMonitor(orders=1000), MONITOR_MAX_SCAN_ROWS="1000")
        out = server.aggregate("Sales/CustomerOrders", sum_fields="TotalAmount")
        self.assertTrue(out["complete"])
        self.assertEqual(out["rows_scanned"], 1000)

    def test_query_shortened_when_too_large(self):
        fake = FakeMonitor(orders=200)
        for o in fake.orders:
            o["Notes"] = "x" * 2000
        use_fake(fake)
        out = server.query("Sales/CustomerOrders", top=200)
        self.assertLess(out["rows_returned"], 200)
        self.assertTrue(out["more_rows_may_exist"])
        self.assertEqual(out["next_skip"], out["rows_returned"])
        self.assertIn("note", out)

    def test_sensitive_fields_cannot_be_filtered_or_selected(self):
        use_fake(FakeMonitor())
        for kwargs in ({"filter": "like(Iban, 'NO93%')"}, {"select": "Id,BankAccountNumber"},
                       {"orderby": "Password"}, {"expand": "Persons"}):
            with self.assertRaises(mc.MonitorError, msg=kwargs):
                server.query("Sales/CustomerOrders", **kwargs)
        # a sensitive word inside a quoted value is fine
        server.query("Sales/CustomerOrders", filter="strcontains(Note, 'iban')", top=1)

    def test_lookalike_letters_rejected(self):
        cat = mc.Catalog(["Common"])
        for name in ("Common/Perſons", "Perſons", "Common/ApplicationUſers"):
            with self.assertRaises(mc.MonitorError, msg=name):
                cat.resolve(name)

    def test_http_scheme_refused_without_test_flag(self):
        with self.assertRaises(mc.MonitorError):
            make_settings(MONITOR_SCHEME="http")

    def test_password_not_in_settings_repr(self):
        self.assertNotIn("secret", repr(make_settings()))

    def test_aggregate_partial_is_flagged(self):
        use_fake(FakeMonitor(orders=1234), MONITOR_MAX_SCAN_ROWS="1000")
        out = server.aggregate("Sales/CustomerOrders", sum_fields="TotalAmount")
        self.assertFalse(out["complete"])
        self.assertEqual(out["rows_scanned"], 1000)
        self.assertIn("PARTIAL", out["note"])


class AccessRuleTests(unittest.TestCase):
    """Company-configurable rules in config.env (on top of the built-in blocks)."""

    def tearDown(self):
        mc.set_privacy_rules(mc.BLOCKED_ENTITIES)  # don't leak rules into other tests

    def test_default_settings_exclude_contact_notes(self):
        s = make_settings()
        self.assertIn("Common/BusinessContactNoteHistories", s.exclude_tables)
        cat = mc.Catalog(s.modules, exclude_tables=s.exclude_tables)
        with self.assertRaises(mc.MonitorError) as ctx:
            cat.resolve("Common/BusinessContactNoteHistories")
        self.assertIn("excluded by the company", str(ctx.exception))

    def test_exclude_table(self):
        cat = mc.Catalog(["Sales", "Common"], exclude_tables=["Common/CommunicationAddresses"])
        self.assertNotIn("CommunicationAddresses", cat.readable()["Common"])
        with self.assertRaises(mc.MonitorError):
            cat.resolve("CommunicationAddresses")
        self.assertEqual(cat.resolve("Sales/CustomerOrders"), ("Sales", "CustomerOrders"))

    def test_excluded_table_cannot_be_expanded(self):
        mc.Catalog(["Common"], exclude_tables=["Common/CommunicationAddresses"])
        with self.assertRaises(mc.MonitorError):
            mc.build_params(expand="CommunicationAddresses")

    def test_allowlist(self):
        cat = mc.Catalog(["Sales", "Inventory"], only_tables=["Sales/CustomerOrders", "Inventory/Parts"])
        self.assertEqual(cat.readable(), {"Sales": ["CustomerOrders"], "Inventory": ["Parts"]})
        with self.assertRaises(mc.MonitorError) as ctx:
            cat.resolve("Sales/Customers")
        self.assertIn("MONITOR_ONLY_TABLES", str(ctx.exception))
        # tables missing from the catalogue are refused too when an allowlist is used
        with self.assertRaises(mc.MonitorError):
            cat.resolve("Sales/SomeFutureTable")

    def test_allowlist_cannot_open_always_blocked_table(self):
        cat = mc.Catalog(["Common"], only_tables=["Common/Persons"])
        with self.assertRaises(mc.MonitorError) as ctx:
            cat.resolve("Common/Persons")
        self.assertIn("always blocked", str(ctx.exception))

    def test_typo_in_table_name_is_refused(self):
        with self.assertRaises(mc.MonitorError) as ctx:
            mc.Catalog(["Common"], exclude_tables=["Common/BusinesContactNoteHistories"])
        self.assertIn("did you mean", str(ctx.exception))

    def test_unknown_module_is_refused(self):
        with self.assertRaises(mc.MonitorError):
            mc.Catalog(["Sales", "Salez"])

    def test_extra_hidden_fields(self):
        mc.Catalog(["Sales"], hide_fields=["email", "phone"])
        data = {"Name": "Acme", "EmailAddress": "a@b.se", "PhoneNumber": "123", "City": "Gbg"}
        self.assertEqual(mc.clean_json(data), {"Name": "Acme", "City": "Gbg"})
        with self.assertRaises(mc.MonitorError):
            mc.build_params(filter="EmailAddress eq 'x'")

    def test_list_parsing_from_config(self):
        s = make_settings(MONITOR_EXCLUDE_TABLES="Common/Addresses, Common/CommunicationAddresses",
                          MONITOR_HIDE_FIELDS="Email; Phone")
        self.assertEqual(s.exclude_tables, ["Common/Addresses", "Common/CommunicationAddresses"])
        self.assertEqual(s.hide_fields, ["email", "phone"])

    def test_list_entities_respects_rules(self):
        use_fake(FakeMonitor())
        server._catalog = mc.Catalog(["Common"], exclude_tables=["Common/Addresses"])
        names = server.list_entities(module="Common")["entities"]["Common"]
        self.assertNotIn("Common/Addresses", names)
        self.assertNotIn("Common/Persons", names)


if __name__ == "__main__":
    unittest.main()
