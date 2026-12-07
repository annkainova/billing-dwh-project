#!/usr/bin/env python3
"""Собирает дашборд в Metabase кодом (можно запускать повторно).

Если Metabase свежий — создаёт админа, подключает базу billing_dwh,
настраивает русский формат, создаёт карточки и раскладывает их по трём вкладкам дашборда «Биллинг MVP: сумма за месяц».
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

METABASE_URL = os.environ.get("METABASE_URL", "http://localhost:13000").rstrip("/")
ADMIN_EMAIL = os.environ.get("METABASE_ADMIN_EMAIL", "admin@billing-dwh.local")
ADMIN_PASSWORD = os.environ.get("METABASE_ADMIN_PASSWORD", "BillingDwh2026!")

PG_HOST = os.environ.get("METABASE_PG_HOST", "postgres")
PG_PORT = int(os.environ.get("METABASE_PG_PORT", "5432"))
PG_DB = os.environ.get("PG_DB", "billing_dwh")
PG_USER = os.environ.get("PG_USER", "billing")
PG_PASSWORD = os.environ.get("PG_PASSWORD", "billing_dev")

DASHBOARD_NAME = "Биллинг MVP: сумма за месяц"


def api(
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    session_token: Optional[str] = None,
) -> Any:
    url = f"{METABASE_URL}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if session_token:
        headers["X-Metabase-Session"] = session_token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Metabase API {method} {path} -> HTTP {exc.code}: {err_body}") from exc


def ensure_session() -> str:
    props = api("GET", "/api/session/properties")
    if not props.get("has-user-setup"):
        setup_token = props.get("setup-token")
        if not setup_token:
            raise RuntimeError("Metabase has no setup-token and no user setup")
        res = api(
            "POST",
            "/api/setup",
            {
                "token": setup_token,
                "user": {
                    "first_name": "Anna",
                    "last_name": "Admin",
                    "email": ADMIN_EMAIL,
                    "password": ADMIN_PASSWORD,
                    "site_name": "Billing DWH BI",
                },
                "prefs": {
                    "site_name": "Billing DWH BI",
                    "allow_tracking": False,
                },
            },
        )
        print(f"Initialized Metabase admin user: {ADMIN_EMAIL}")
        return res["id"]

    res = api("POST", "/api/session", {"username": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    return res["id"]


def ensure_database(token: str) -> int:
    dbs = api("GET", "/api/database", session_token=token)
    db_list = dbs.get("data", dbs) if isinstance(dbs, dict) else dbs
    for db in db_list:
        if db.get("name") == "Billing DWH (PostgreSQL)":
            return int(db["id"])

    created = api(
        "POST",
        "/api/database",
        {
            "name": "Billing DWH (PostgreSQL)",
            "engine": "postgres",
            "details": {
                "host": PG_HOST,
                "port": PG_PORT,
                "dbname": PG_DB,
                "user": PG_USER,
                "password": PG_PASSWORD,
                "ssl": False,
                "tunnel-enabled": False,
            },
            "is_full_sync": True,
            "auto_run_queries": True,
        },
        session_token=token,
    )
    print(f"Connected PostgreSQL database id={created['id']}")
    return int(created["id"])


RUB = {"decimals": 2, "suffix": " ₽"}
# Синяя гамма: два синих, бирюзовый и тёплый акцент.
BLUE = "#4C8DF6"
CLIENT_COLORS = {
    "Альфа-Тест": BLUE,
    "Бета-Тест": "#93C5FD",
    "Гамма-Тест": "#2DD4BF",
    "Дельта-Тест": "#F5B85B",
}


def money(*cols: str) -> Dict[str, Any]:
    """Формат денег в таблицах: 2 знака после запятой и значок ₽."""
    return {f'["name","{c}"]': RUB for c in cols}


PRODUCT_COLORS = {
    "A · Автозаполнение": BLUE,
    "R · Полный отчёт по ТС": "#A78BFA",
    "F · Проверка штрафов": "#2DD4BF",
    "P · Проверка залогов": "#93C5FD",
    "K · Проверка физлица": "#F5B85B",
}
PRODUCT_NAME = "e.product_code || ' · ' || p.product_name"

TABS = ["Счёт за месяц", "Детализация клиента", "Проверки"]


def build_card_specs(db_id: int) -> List[Dict[str, Any]]:
    """Карточки дашборда. tab — на какой вкладке, layout — где (сетка 24 колонки)."""
    return [
        # ---------- Вкладка 1: Счёт за месяц ----------
        {
            "text": "## Сколько клиенты должны за месяц\nМесяц выбирается фильтром сверху. Запросы × цена на дату ответа + фиксированные платежи + НДС для юрлиц с НДС. Данные выдуманные.",
            "tab": 0, "layout": {"row": 0, "col": 0, "size_x": 24, "size_y": 2},
        },
        {
            "name": "К оплате за месяц, с НДС",
            "display": "scalar",
            "sql": "SELECT SUM(amount_total_rub) AS \"К оплате\" FROM mart.mart_client_month WHERE TO_CHAR(billing_month, 'YYYY-MM') = {{month}};",
            "viz": {"scalar.compact_primary_number": False, "column_settings": money("К оплате")},
            "params": ["month"],
            "tab": 0, "layout": {"row": 2, "col": 0, "size_x": 8, "size_y": 3},
        },
        {
            "name": "Из них НДС",
            "display": "scalar",
            "sql": "SELECT SUM(vat_rub) AS \"НДС\" FROM mart.mart_client_month WHERE TO_CHAR(billing_month, 'YYYY-MM') = {{month}};",
            "viz": {"scalar.compact_primary_number": False, "column_settings": money("НДС")},
            "params": ["month"],
            "tab": 0, "layout": {"row": 2, "col": 8, "size_x": 8, "size_y": 3},
        },
        {
            "name": "Платных запросов за месяц",
            "display": "scalar",
            "sql": "SELECT SUM(requests_billable) AS \"Платных\" FROM mart.mart_client_month WHERE TO_CHAR(billing_month, 'YYYY-MM') = {{month}};",
            "viz": {"scalar.compact_primary_number": False},
            "params": ["month"],
            "tab": 0, "layout": {"row": 2, "col": 16, "size_x": 8, "size_y": 3},
        },
        {
            "name": "Платные запросы за месяц по продуктам",
            "display": "pie",
            "sql": f"""
                SELECT {PRODUCT_NAME} AS "Продукт", COUNT(*) AS "Запросов"
                FROM core.ev_client_requests e
                JOIN core.ref_products p ON p.product_code = e.product_code
                WHERE TO_CHAR(e.billing_month, 'YYYY-MM') = {{{{month}}}} AND e.is_billable
                GROUP BY 1 ORDER BY 2 DESC;
            """.strip(),
            "viz": {
                "pie.dimension": "Продукт",
                "pie.metric": "Запросов",
                "pie.show_legend": True,
                "pie.show_total": True,
                "pie.percent_visibility": "inside",
                "pie.colors": PRODUCT_COLORS,
            },
            "params": ["month"],
            "tab": 0, "layout": {"row": 5, "col": 0, "size_x": 9, "size_y": 8},
        },
        {
            "name": "Сумма за месяц по клиентам, без НДС",
            "display": "bar",
            "sql": """
                SELECT billing_month AS "Месяц",
                       legal_entity_name AS "Клиент",
                       SUM(amount_net_rub) AS "Сумма"
                FROM mart.mart_client_month
                WHERE billing_month >= '2026-09-01'
                GROUP BY 1, 2
                ORDER BY 1, 2;
            """.strip(),
            "viz": {
                "graph.dimensions": ["Месяц", "Клиент"],
                "graph.metrics": ["Сумма"],
                "stackable.stack_type": "stacked",
                "graph.show_values": True,
                "graph.label_value_formatting": "compact",
                "graph.x_axis.title_text": "",
                "graph.y_axis.title_text": "",
                "series_settings": {k: {"color": c} for k, c in CLIENT_COLORS.items()},
                "column_settings": {'["name","Месяц"]': {"date_style": "MMMM, YYYY"}, '["name","Сумма"]': {"decimals": 0, "suffix": " ₽"}},
            },
            "tab": 0, "layout": {"row": 5, "col": 9, "size_x": 15, "size_y": 8},
        },
        {
            "name": "Платные запросы по неделям и продуктам",
            "display": "line",
            "sql": f"""
                SELECT DATE_TRUNC('week', e.responded_at AT TIME ZONE 'UTC')::date AS "Неделя",
                       {PRODUCT_NAME} AS "Продукт",
                       COUNT(*) AS "Запросов"
                FROM core.ev_client_requests e
                JOIN core.ref_products p ON p.product_code = e.product_code
                WHERE e.is_billable
                  AND DATE_TRUNC('week', e.responded_at AT TIME ZONE 'UTC') BETWEEN '2026-09-07' AND (SELECT DATE_TRUNC('week', MAX(responded_at) AT TIME ZONE 'UTC') - INTERVAL '7 days' FROM core.ev_client_requests)
                GROUP BY 1, 2 ORDER BY 1, 2;
            """.strip(),
            "viz": {
                "graph.dimensions": ["Неделя", "Продукт"],
                "graph.metrics": ["Запросов"],
                "line.interpolate": "cardinal",
                "line.marker_enabled": True,
                "graph.show_values": True,
                "graph.x_axis.title_text": "",
                "graph.y_axis.title_text": "",
                "series_settings": {k: {"color": c} for k, c in PRODUCT_COLORS.items()},
                "column_settings": {'["name","Неделя"]': {"date_style": "D MMMM"}},
            },
            "tab": 0, "layout": {"row": 13, "col": 0, "size_x": 24, "size_y": 8},
        },
        {
            "name": "Счёт за месяц по позициям договора",
            "display": "table",
            "sql": """
                SELECT legal_entity_name AS "Клиент",
                       contract_no AS "Договор",
                       product_code || ' · ' || product_name AS "Продукт",
                       CASE price_type WHEN 'fixed_month' THEN 'фикс за месяц' WHEN 'volume_tier' THEN 'объёмная шкала' ELSE 'за запрос' END AS "Вид цены",
                       tier_price_rub AS "Цена ступени",
                       requests_billable AS "Платных запросов",
                       amount_net_rub AS "Без НДС",
                       vat_rub AS "НДС",
                       amount_total_rub AS "Итого"
                FROM mart.mart_client_month
                WHERE TO_CHAR(billing_month, 'YYYY-MM') = {{month}}
                ORDER BY legal_entity_id, item_id;
            """.strip(),
            "viz": {"column_settings": money("Цена ступени", "Без НДС", "НДС", "Итого")},
            "params": ["month"],
            "tab": 0, "layout": {"row": 21, "col": 0, "size_x": 24, "size_y": 8},
        },
        # ---------- Вкладка 2: Детализация клиента ----------
        {
            "text": "## Детализация для клиента\nВыберите клиента и месяц в фильтрах сверху. Каждая строка — один запрос с ценой. Скачать: значок со стрелкой на таблице → .xlsx. Сумма по запросам совпадает со счётом, кроме фиксированной платы за месяц: её нет в запросах. У Дельты «Проверка физлица» по объёмной шкале: цена запроса зависит от того, сколько платных запросов набралось за месяц.",
            "tab": 1, "layout": {"row": 0, "col": 0, "size_x": 24, "size_y": 2},
        },
        {
            "name": "Сумма по запросам (без фикса за месяц)",
            "display": "scalar",
            "sql": """
                -- у объёмной шкалы цена запроса = цена ступени месяца (из итога месяца)
                SELECT ROUND(SUM(COALESCE(e.amount_kop / 100.0,
                                          CASE WHEN e.is_billable THEN m.tier_price_rub ELSE 0 END)), 2) AS "Сумма"
                FROM core.ev_client_requests e
                LEFT JOIN mart.mart_client_month m ON m.item_id = e.item_id AND m.billing_month = e.billing_month
                WHERE e.legal_entity_id = {{client}}
                  AND TO_CHAR(e.billing_month, 'YYYY-MM') = {{month}};
            """.strip(),
            "viz": {"scalar.compact_primary_number": False, "column_settings": money("Сумма")},
            "params": ["client", "month"],
            "tab": 1, "layout": {"row": 2, "col": 0, "size_x": 8, "size_y": 3},
        },
        {
            "name": "Запросов за месяц: всего и платных",
            "display": "table",
            "sql": """
                SELECT COUNT(*) AS "Всего запросов",
                       COUNT(*) FILTER (WHERE is_billable) AS "Платных",
                       COUNT(*) FILTER (WHERE NOT is_billable) AS "Бесплатных"
                FROM core.ev_client_requests
                WHERE legal_entity_id = {{client}}
                  AND TO_CHAR(billing_month, 'YYYY-MM') = {{month}};
            """.strip(),
            "viz": {},
            "params": ["client", "month"],
            "tab": 1, "layout": {"row": 2, "col": 8, "size_x": 16, "size_y": 3},
        },
        {
            "name": "Каждый запрос клиента за месяц",
            "display": "table",
            "sql": """
                SELECT e.responded_at AS "Время ответа",
                       e.login AS "Логин",
                       e.product_code AS "Продукт",
                       r.request_type AS "Чем искали",
                       r.request_value AS "Что проверяли",
                       e.status AS "Результат",
                       CASE WHEN e.is_billable THEN 'да' ELSE 'нет' END AS "Платный",
                       ROUND(COALESCE(e.amount_kop / 100.0,
                                      CASE WHEN e.is_billable THEN m.tier_price_rub ELSE 0 END), 2) AS "Сумма",
                       CASE WHEN e.price_type = 'volume_tier' THEN 'по шкале' || CASE WHEN m.is_month_closed THEN '' ELSE ', предварительно' END END AS "Цена"
                FROM core.ev_client_requests e
                JOIN raw.client_requests r ON r.request_id = e.request_id AND r.responded_at = e.responded_at
                LEFT JOIN mart.mart_client_month m ON m.item_id = e.item_id AND m.billing_month = e.billing_month
                WHERE e.legal_entity_id = {{client}}
                  AND TO_CHAR(e.billing_month, 'YYYY-MM') = {{month}}
                ORDER BY e.responded_at;
            """.strip(),
            "viz": {
                "column_settings": {
                    '["name","Время ответа"]': {"date_style": "D MMMM, YYYY", "time_enabled": "seconds"},
                    **money("Сумма"),
                },
                "table.column_formatting": [
                    {"id": 0, "columns": ["Платный"], "type": "single", "operator": "=", "value": "нет",
                     "color": "#475569", "highlight_row": False},
                ],
            },
            "params": ["client", "month"],
            "tab": 1, "layout": {"row": 5, "col": 0, "size_x": 24, "size_y": 12},
        },
        # ---------- Вкладка 3: Проверки ----------
        {
            "text": "## Проверки\nСверка с ручным Excel (на время переезда), смена цены с 01.11 и почему запросы платные или нет. Расхождение у Альфы в октябре: в Excel посчитан только логин alpha_main, второй логин alpha_api_v2 забыли — 834 платных запроса, 3 718,50 ₽.",
            "tab": 2, "layout": {"row": 0, "col": 0, "size_x": 24, "size_y": 2},
        },
        {
            "name": "Сверка с Excel: совпало",
            "display": "scalar",
            "sql": "SELECT COUNT(*) FILTER (WHERE check_status = 'совпало') || ' из ' || COUNT(*) AS \"Совпало\" FROM mart.mart_excel_check;",
            "viz": {},
            "tab": 2, "layout": {"row": 2, "col": 0, "size_x": 8, "size_y": 3},
        },
        {
            "name": "Запросов клиентов в базе",
            "display": "scalar",
            "sql": "SELECT COUNT(*) AS \"Запросов\" FROM core.ev_client_requests;",
            "viz": {"scalar.compact_primary_number": False},
            "tab": 2, "layout": {"row": 2, "col": 8, "size_x": 8, "size_y": 3},
        },
        {
            "name": "Дней без потерь Influx → Postgres",
            "display": "scalar",
            "sql": """
                SELECT COUNT(*) FILTER (WHERE c.influx_row_count = COALESCE(p.cnt, 0)) || ' из ' || COUNT(*) AS "Дней"
                FROM raw.influx_daily_counts c
                LEFT JOIN (SELECT (responded_at AT TIME ZONE 'UTC')::date AS d, COUNT(*) AS cnt
                           FROM raw.client_requests GROUP BY 1) p ON p.d = c.metric_date
                WHERE c.measurement = 'client_requests';
            """.strip(),
            "viz": {},
            "tab": 2, "layout": {"row": 2, "col": 16, "size_x": 8, "size_y": 3},
        },
        {
            "name": "Сверка с Excel по клиентам и месяцам",
            "display": "table",
            "sql": """
                SELECT (ARRAY['январь','февраль','март','апрель','май','июнь','июль','август','сентябрь','октябрь','ноябрь','декабрь'])[EXTRACT(MONTH FROM billing_month)::int] || ' ' || EXTRACT(YEAR FROM billing_month) AS "Месяц",
                       legal_entity_name AS "Клиент",
                       billing_rub AS "Биллинг",
                       excel_rub AS "Excel",
                       diff_rub AS "Разница",
                       check_status AS "Итог"
                FROM mart.mart_excel_check
                ORDER BY (check_status = 'расхождение') DESC, billing_month, legal_entity_id;
            """.strip(),
            "viz": {
                "column_settings": money("Биллинг", "Excel", "Разница"),
                "table.column_formatting": [
                    {"id": 0, "columns": ["Итог"], "type": "single", "operator": "=", "value": "расхождение",
                     "color": "#F0626E", "highlight_row": True},
                ],
            },
            "tab": 2, "layout": {"row": 5, "col": 0, "size_x": 12, "size_y": 9},
        },
        {
            "name": "Цена автозаполнения у Альфы по дням (смена 01.11)",
            "display": "line",
            "sql": """
                SELECT (responded_at AT TIME ZONE 'UTC')::date AS "Дата",
                       MAX(amount_kop) / 100.0 AS "Цена запроса"
                FROM core.ev_client_requests
                WHERE item_id = 'I-01' AND is_billable
                  AND responded_at < '2026-12-01'
                GROUP BY 1
                ORDER BY 1;
            """.strip(),
            "viz": {
                "graph.dimensions": ["Дата"],
                "graph.metrics": ["Цена запроса"],
                "line.interpolate": "step-after",
                "graph.x_axis.title_text": "",
                "graph.y_axis.title_text": "₽ за запрос",
                "series_settings": {"Цена запроса": {"color": BLUE}},
                "column_settings": money("Цена запроса"),
            },
            "tab": 2, "layout": {"row": 5, "col": 12, "size_x": 12, "size_y": 9},
        },
        {
            "name": "Почему запрос платный или нет: правила",
            "display": "row",
            "sql": """
                SELECT r.rule_id || '. ' || r.rule_comment AS "Правило",
                       COUNT(*) AS "Запросов"
                FROM core.ev_client_requests e
                JOIN core.ref_billable_rules r ON r.rule_id = e.rule_id
                GROUP BY 1
                ORDER BY 2 DESC;
            """.strip(),
            "viz": {"graph.dimensions": ["Правило"], "graph.metrics": ["Запросов"],
                    "graph.show_values": True, "series_settings": {"Запросов": {"color": BLUE}}},
            "tab": 2, "layout": {"row": 14, "col": 0, "size_x": 24, "size_y": 6},
        },
    ]


# Фильтры дашборда для детализации: клиент и месяц.
CLIENTS = [["LE-001", "Альфа-Тест"], ["LE-002", "Бета-Тест"], ["LE-003", "Гамма-Тест"], ["LE-004", "Дельта-Тест"]]
PARAMS = {
    "client": {
        "tag": {"id": "a1c1e001-0000-4000-8000-000000000001", "name": "client", "display-name": "Клиент",
                "type": "text", "required": True, "default": "LE-001"},
        "dash": {"id": "p_client", "name": "Клиент", "slug": "client", "type": "string/=", "default": ["LE-001"],
                 "values_source_type": "static-list", "values_source_config": {"values": CLIENTS},
                 "values_query_type": "list"},
    },
    "month": {
        "tag": {"id": "a1c1e001-0000-4000-8000-000000000002", "name": "month", "display-name": "Месяц (ГГГГ-ММ)",
                "type": "text", "required": True, "default": "2026-11"},
        "dash": {"id": "p_month", "name": "Месяц", "slug": "month", "type": "string/=", "default": ["2026-11"],
                 "values_source_type": "static-list",
                 "values_source_config": {"values": ["2026-09", "2026-10", "2026-11", "2026-12"]},
                 "values_query_type": "list"},
    },
}


def ensure_look(token: str) -> None:
    """Тёмная тема, русский интерфейс и русский формат чисел: 38 112,06 ₽, даты «ноябрь 2026»."""
    api("PUT", "/api/setting/site-locale", {"value": "ru"}, session_token=token)
    api("PUT", "/api/setting/color-scheme", {"value": "dark"}, session_token=token)  # тёмная тема (Metabase 57+)
    api("PUT", "/api/setting/custom-formatting", {"value": {
        "type/Number": {"number_separators": ", "},
        "type/Currency": {"currency": "RUB", "currency_style": "symbol"},
        "type/Temporal": {"date_style": "D MMMM, YYYY", "time_style": "HH:mm"},
    }}, session_token=token)
    me = api("GET", "/api/user/current", session_token=token)
    api("PUT", f"/api/user/{me['id']}", {"locale": None}, session_token=token)


def ensure_cards_and_dashboard(token: str, db_id: int) -> int:
    existing_cards = {c["name"]: c["id"] for c in api("GET", "/api/card", session_token=token)}
    specs = build_card_specs(db_id)

    existing_dashboards = {d["name"]: d["id"] for d in api("GET", "/api/dashboard", session_token=token)}
    if DASHBOARD_NAME in existing_dashboards:
        dash_id = existing_dashboards[DASHBOARD_NAME]
    else:
        dash = api("POST", "/api/dashboard", {"name": DASHBOARD_NAME}, session_token=token)
        dash_id = dash["id"]

    # Вкладки: существующие оставляем с их id, новые создаём с отрицательным id.
    current = api("GET", f"/api/dashboard/{dash_id}", session_token=token)
    old_tabs = {t["name"]: t["id"] for t in current.get("tabs", [])}
    tabs = [{"id": old_tabs.get(name, -(i + 1)), "name": name} for i, name in enumerate(TABS)]

    dashcards: List[Dict[str, Any]] = []
    for idx, spec in enumerate(specs, start=1):
        layout = spec["layout"]
        base = {
            "id": -idx,
            "row": layout["row"],
            "col": layout["col"],
            "size_x": layout["size_x"],
            "size_y": layout["size_y"],
            "dashboard_tab_id": tabs[spec["tab"]]["id"],
        }
        if "text" in spec:  # текстовый блок без запроса
            dashcards.append({**base, "card_id": None, "parameter_mappings": [], "visualization_settings": {
                "virtual_card": {"name": None, "display": "text", "visualization_settings": {},
                                 "dataset_query": {}, "archived": False},
                "text": spec["text"],
            }})
            continue

        payload = {
            "name": spec["name"],
            "display": spec["display"],
            "visualization_settings": spec["viz"],
            "dataset_query": {
                "type": "native",
                "database": db_id,
                "native": {
                    "query": spec["sql"],
                    "template-tags": {k: PARAMS[k]["tag"] for k in spec.get("params", [])},
                },
            },
        }
        # Описание колонок: без него Metabase не рисует кольцо у карточки с фильтром.
        dq = payload["dataset_query"]
        probe = api("POST", "/api/dataset", {**dq, "parameters": [
            {"type": "category", "value": PARAMS[k]["tag"]["default"],
             "target": ["variable", ["template-tag", k]]} for k in spec.get("params", [])
        ]}, session_token=token)
        payload["result_metadata"] = probe["data"]["results_metadata"]["columns"]
        if spec["name"] in existing_cards:
            card_id = existing_cards[spec["name"]]
            api("PUT", f"/api/card/{card_id}", payload, session_token=token)
        else:
            card_id = api("POST", "/api/card", payload, session_token=token)["id"]

        dashcards.append({**base, "card_id": card_id, "visualization_settings": {}, "parameter_mappings": [
            {"parameter_id": PARAMS[k]["dash"]["id"], "card_id": card_id,
             "target": ["variable", ["template-tag", k]]}
            for k in spec.get("params", [])
        ]})

    api(
        "PUT",
        f"/api/dashboard/{dash_id}",
        {
            "name": DASHBOARD_NAME,
            "description": "Выпускной проект OTUS: биллинг MVP на выдуманных данных.",
            "width": "full",
            "tabs": tabs,
            "dashcards": dashcards,
            "parameters": [PARAMS["client"]["dash"], PARAMS["month"]["dash"]],
        },
        session_token=token,
    )
    return int(dash_id)


def main() -> int:
    token = ensure_session()
    db_id = ensure_database(token)
    ensure_look(token)
    dash_id = ensure_cards_and_dashboard(token, db_id)
    print(f"Dashboard ready: {METABASE_URL}/dashboard/{dash_id}")
    print(f"Login: {ADMIN_EMAIL} / {ADMIN_PASSWORD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
