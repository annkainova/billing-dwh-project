"""Offline unit tests for synthetic generator, Influx normalization, and CSV seeds."""

from __future__ import annotations

import csv
import datetime as dt
import pathlib
import random
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import generate_influx_data as gen  # noqa: E402

SEEDS_DIR = ROOT / "dbt_billing" / "seeds"


class TestSyntheticGenerator(unittest.TestCase):
    def test_deterministic_day_generation(self):
        lines_a, req_a, call_a = gen.generate_day_lines(dt.date(2026, 10, 15), 50, random.Random(42))
        lines_b, req_b, call_b = gen.generate_day_lines(dt.date(2026, 10, 15), 50, random.Random(42))
        self.assertEqual(req_a, 50)
        self.assertEqual(req_a, req_b)
        self.assertEqual(call_a, call_b)
        self.assertEqual(lines_a, lines_b)
        self.assertGreater(call_a, 0)

    def test_legacy_user_tag_only_on_vehicle_full(self):
        line_full = gen.format_client_request_line(
            request_id="11111111-1111-4111-8111-111111111111",
            response_id="22222222-2222-4222-8222-222222222222",
            requested_at_ns=1790812798000000000,
            responded_at_ns=1790812802000000000,
            login="alpha_main",
            source="admin-go",
            service="svc_vehicle_full",
            limits_key="vehicle_full",
            request_type="vin",
            request_value="SYN12345678901234",
            status="success",
            cache_kind="",
            timespent_sec=1.2,
        )
        self.assertIn("user=alpha_main", line_full)
        self.assertNotIn("client=alpha_main", line_full)

    def test_tr05_boundary_events_generated_on_oct_1(self):
        lines, req_cnt, _ = gen.generate_day_lines(
            dt.date(2026, 10, 1), 20, random.Random(7), include_boundary_events=True
        )
        self.assertEqual(req_cnt, 30)  # 20 regular + 10 boundary events
        oct1_start_ns = int(dt.datetime(2026, 10, 1, 0, 0, 0, tzinfo=dt.timezone.utc).timestamp() * 1e9)
        boundary_hits = 0
        for line in lines:
            if not line.startswith("client_requests,"):
                continue
            fields_part = line.split(" ")[1]
            ts_ns = int(line.split(" ")[2])
            for kv in fields_part.split(","):
                if kv.startswith("requested_at_ns="):
                    req_ns = int(kv.split("=")[1].rstrip("i"))
                    if req_ns < oct1_start_ns <= ts_ns:
                        boundary_hits += 1
        self.assertEqual(boundary_hits, 10)

    def test_bad_batch_contains_unmapped_service(self):
        lines = gen.generate_bad_batch_lines(dt.date(2026, 12, 1), random.Random(99))
        self.assertEqual(len(lines), 5)
        self.assertTrue(all("service=svc_unmapped_new_endpoint" in line for line in lines))


class TestSeedsIntegrity(unittest.TestCase):
    def _load_csv(self, name: str):
        with (SEEDS_DIR / name).open(encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def test_all_expected_seeds_exist_and_non_empty(self):
        # 8 справочников MVP + выдуманный Excel для сверки
        expected = [
            "ref_legal_entities.csv",
            "ref_accounts.csv",
            "ref_products.csv",
            "ref_service_products.csv",
            "ref_contracts.csv",
            "ref_contract_items.csv",
            "ref_prices.csv",
            "ref_billable_rules.csv",
            "excel/excel_manual_totals.csv",
        ]
        for fname in expected:
            rows = self._load_csv(fname)
            self.assertGreater(len(rows), 0, f"{fname} should not be empty")

    def test_scd2_price_change_present(self):
        prices = self._load_csv("ref_prices.csv")
        alpha_a = [r for r in prices if r["item_id"] == "I-01"]
        self.assertEqual(len(alpha_a), 2)
        self.assertEqual(alpha_a[0]["valid_to"], alpha_a[1]["valid_from"])
        self.assertNotEqual(alpha_a[0]["price_kop"], alpha_a[1]["price_kop"])

    def test_every_contract_item_has_price(self):
        items = {r["item_id"] for r in self._load_csv("ref_contract_items.csv")}
        priced = {r["item_id"] for r in self._load_csv("ref_prices.csv")}
        self.assertEqual(items - priced, set(), "позиции договора без цены")

    def test_generator_calls_only_contracted_products(self):
        """Логин вызывает только ручки, продукт которых есть в договоре его юрлица."""
        login_le = {r["login"]: r["legal_entity_id"] for r in self._load_csv("ref_accounts.csv")}
        le_internal = {r["legal_entity_id"]: r["is_internal"] == "true" for r in self._load_csv("ref_legal_entities.csv")}
        contract_le = {r["contract_id"]: r["legal_entity_id"] for r in self._load_csv("ref_contracts.csv")}
        le_products: dict = {}
        for r in self._load_csv("ref_contract_items.csv"):
            le_products.setdefault(contract_le[r["contract_id"]], set()).add(r["product_code"])
        svc_product = {r["service"]: r["product_code"] for r in self._load_csv("ref_service_products.csv")}

        for login, services in gen.LOGIN_SERVICES.items():
            le = login_le[login]
            if le_internal[le]:
                continue
            for svc in services:
                self.assertIn(svc_product[svc], le_products[le], f"{login}: {svc} нет в договоре {le}")

    def test_only_fictional_names_in_seeds(self):
        """Юрлица — только выдуманные «…-Тест» и внутренний тест, поставщики — prov_a…prov_d."""
        for r in self._load_csv("ref_legal_entities.csv"):
            name = r["legal_entity_name"]
            self.assertTrue(name.endswith("-Тест") or "внутр" in name.lower(), f"Не выдуманное имя: {name!r}")
        for svc in gen.SERVICES:
            for prov, _method, _cost in svc[-1]:
                self.assertRegex(prov, r"^prov_[a-d]$")

if __name__ == "__main__":
    unittest.main()
