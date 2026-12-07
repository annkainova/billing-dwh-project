#!/usr/bin/env python3
"""Deterministic synthetic billing event generator for InfluxDB 1.8.

Generates 100% synthetic API client requests (`client_requests`) and
upstream provider gate calls (`provider_calls`) mirroring real billing
migration edge cases (legacy `user`/`client` tag split, month-boundary
responses per TR-05, SCD2 tariff changes, missing gateway `badclient`,
and an optional `--inject-bad-batch` mode for live DQ failure demos).
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import random
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Iterable, List, Tuple

# Strictly synthetic entities (never real customers, providers, or PII)
# Логины и вес (доля запросов). Всё выдуманное.
LOGINS = [
    ("alpha_main", 0.24),
    ("alpha_api_v2", 0.10),
    ("beta_auto", 0.22),
    ("gamma_prod", 0.16),
    ("gamma_mobile", 0.08),
    ("delta_fin", 0.16),
    ("internal_qa", 0.04),
]

SERVICES = [
    # (ручка, limits_key, тип запроса, вес, цепочка вызовов поставщиков)
    ("svc_autofill_grz", "autofill", "plate", 0.26, [("prov_a", "method_registry", "65")]),
    ("svc_autofill_vin", "autofill", "vin", 0.16, [("prov_a", "method_registry", "65")]),
    (
        "svc_vehicle_full",
        "vehicle_full",
        "vin",
        0.18,
        [("prov_b", "method_report", "450"), ("prov_b", "method_history_ext", "260")],
    ),
    ("svc_fines_check", "fines", "plate", 0.18, [("prov_d", "method_fines", "40")]),
    ("svc_pledges_check", "pledges", "vin", 0.10, [("prov_d", "method_pledges", "45")]),
    ("svc_person_check", "person", "person_id", 0.12, [("prov_c", "method_person", "180")]),
]

# Какие ручки вызывает каждый логин: ровно те продукты, что есть в его договоре
# (dbt_billing/seeds/ref_contract_items.csv). internal_qa — внутренние тесты, вызывает всё.
LOGIN_SERVICES = {
    "alpha_main": ["svc_autofill_grz", "svc_autofill_vin", "svc_vehicle_full"],
    "alpha_api_v2": ["svc_autofill_grz", "svc_autofill_vin", "svc_vehicle_full"],
    "beta_auto": ["svc_autofill_grz", "svc_fines_check", "svc_pledges_check"],
    "gamma_prod": ["svc_vehicle_full", "svc_person_check", "svc_fines_check"],
    "gamma_mobile": ["svc_vehicle_full", "svc_person_check", "svc_fines_check"],
    "delta_fin": ["svc_person_check", "svc_pledges_check"],
    "internal_qa": [s[0] for s in SERVICES],
}

STATUS_WEIGHTS = [("success", 0.80), ("not_found", 0.15), ("error", 0.05)]
CACHE_WEIGHTS = [("", 0.72), ("from_cache", 0.15), ("copied", 0.08), ("external_cache", 0.05)]


def _esc_tag(val: str) -> str:
    return val.replace("\\", "\\\\").replace(",", "\\,").replace("=", "\\=").replace(" ", "\\ ")


def _esc_field_str(val: str) -> str:
    return '"' + val.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _weighted_choice(rng: random.Random, items: List[Tuple]) -> Tuple:
    weights = [x[-1] if isinstance(x[-1], (int, float)) else x[1] for x in items]
    return rng.choices(items, weights=weights, k=1)[0]


def _fake_request_value(rng: random.Random, req_type: str) -> str:
    if req_type == "vin":
        alphabet = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
        return "SYN" + "".join(rng.choices(alphabet, k=14))
    if req_type == "plate":
        letters = "ABEKMHOPCTYX"
        return (
            rng.choice(letters)
            + f"{rng.randint(100, 999)}"
            + rng.choice(letters)
            + rng.choice(letters)
            + f"{rng.choice([77, 78, 97, 99, 177])}"
        )
    return f"SYN-ID-{rng.randint(1000000, 9999999)}"


def format_client_request_line(
    *,
    request_id: str,
    response_id: str,
    requested_at_ns: int,
    responded_at_ns: int,
    login: str,
    source: str,
    service: str,
    limits_key: str,
    request_type: str,
    request_value: str,
    status: str,
    cache_kind: str,
    timespent_sec: float,
) -> str:
    # Mirror legacy InfluxDB quirk: svc_vehicle_full writes login into tag `user`,
    # while other endpoints write login into tag `client`.
    login_tag = f"user={_esc_tag(login)}" if service == "svc_vehicle_full" else f"client={_esc_tag(login)}"
    tags = [
        login_tag,
        f"source={_esc_tag(source)}",
        f"service={_esc_tag(service)}",
        f"limits_key={_esc_tag(limits_key)}",
        f"status={_esc_tag(status)}",
        f"request_type={_esc_tag(request_type)}",
    ]
    if cache_kind:
        tags.append(f"cache_kind={_esc_tag(cache_kind)}")

    fields = [
        f"request_id={_esc_field_str(request_id)}",
        f"response_id={_esc_field_str(response_id)}",
        f"requested_at_ns={requested_at_ns}i",
        f"request_value={_esc_field_str(request_value)}",
        f"timespent={timespent_sec:.3f}",
    ]
    return f"client_requests,{','.join(tags)} {','.join(fields)} {responded_at_ns}"


def format_provider_call_line(
    *,
    call_id: str,
    corr_id: str,
    called_at_ns: int,
    provider: str,
    method: str,
    badclient: str,
    badservice: str,
    caller: str,
    profile: str,
    status: str,
    http_code: int,
    cost: str,
    currency: str,
    request_type: str,
    request_value: str,
    timespent_sec: float,
) -> str:
    tags = [
        f"paid_source={_esc_tag(provider)}",
        f"service={_esc_tag(method)}",
        f"badclient={_esc_tag(badclient)}",
        f"badservice={_esc_tag(badservice)}",
        f"jwt_user={_esc_tag(caller)}",
        f"profile={_esc_tag(profile)}",
        f"status={_esc_tag(status)}",
        f"request_type={_esc_tag(request_type)}",
    ]
    fields = [
        f"uuid={_esc_field_str(call_id)}",
        f"corr_id={_esc_field_str(corr_id)}",
        f"http_code={http_code}i",
        f"cost={_esc_field_str(cost)}",
        f"currency={_esc_field_str(currency)}",
        f"request_value={_esc_field_str(request_value)}",
        f"timespent={timespent_sec:.3f}",
    ]
    return f"provider_calls,{','.join(tags)} {','.join(fields)} {called_at_ns}"


def generate_day_lines(
    day: dt.date,
    requests_per_day: int,
    rng: random.Random,
    include_boundary_events: bool = False,
) -> Tuple[List[str], int, int]:
    """Generate deterministic InfluxDB line protocol lines for a single UTC day."""
    lines: List[str] = []
    req_count = 0
    call_count = 0

    day_start = dt.datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=dt.timezone.utc)
    day_start_ns = int(day_start.timestamp() * 1_000_000_000)

    # Slight realistic weekday vs weekend volume variation
    volume_mult = 0.72 if day.weekday() >= 5 else 1.0
    n_reqs = max(10, int(requests_per_day * volume_mult))

    # Spread timestamps strictly monotonically inside [00:00:05, 23:59:50] so no collisions occur
    step_ns = (86_380 * 1_000_000_000) // max(n_reqs, 1)

    for i in range(n_reqs):
        login = _weighted_choice(rng, LOGINS)[0]
        allowed = [s for s in SERVICES if s[0] in LOGIN_SERVICES[login]]
        service, limits_key, req_type, _, provider_chain = rng.choices(
            allowed, weights=[s[3] for s in allowed], k=1
        )[0]
        status = _weighted_choice(rng, STATUS_WEIGHTS)[0]
        cache_kind = _weighted_choice(rng, CACHE_WEIGHTS)[0] if status == "success" else ""
        source = "admin-go" if rng.random() < 0.85 else "bad-api"

        req_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        resp_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        req_val = _fake_request_value(rng, req_type)

        timespent_sec = round(rng.uniform(0.08, 2.40), 3)
        responded_at_ns = day_start_ns + (5 * 1_000_000_000) + i * step_ns + rng.randint(0, 999_999)
        requested_at_ns = responded_at_ns - int(timespent_sec * 1_000_000_000)

        lines.append(
            format_client_request_line(
                request_id=req_uuid,
                response_id=resp_uuid,
                requested_at_ns=requested_at_ns,
                responded_at_ns=responded_at_ns,
                login=login,
                source=source,
                service=service,
                limits_key=limits_key,
                request_type=req_type,
                request_value=req_val,
                status=status,
                cache_kind=cache_kind,
                timespent_sec=timespent_sec,
            )
        )
        req_count += 1

        # Cached hits (`from_cache`, `copied`) do NOT hit upstream providers
        if cache_kind in ("from_cache", "copied"):
            continue

        for p_idx, (prov, method, raw_cost) in enumerate(provider_chain):
            # Simulate async polling for prov_b method_report: 1 free `pending` poll before final result
            if prov == "prov_b" and method == "method_report" and rng.random() < 0.35:
                poll_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
                lines.append(
                    format_provider_call_line(
                        call_id=poll_uuid,
                        corr_id=req_uuid,
                        called_at_ns=requested_at_ns + 50_000_000 + p_idx * 1_000_000,
                        provider=prov,
                        method=method,
                        badclient=login,
                        badservice=service,
                        caller="report-service",
                        profile="default",
                        status="pending",
                        http_code=202,
                        cost="0",
                        currency="RUB",
                        request_type=req_type,
                        request_value=req_val,
                        timespent_sec=0.12,
                    )
                )
                call_count += 1

            call_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
            gw_client = login
            http_code = 200 if status == "success" else (404 if status == "not_found" else 502)
            called_at_ns = requested_at_ns + 120_000_000 + p_idx * 50_000_000 + rng.randint(0, 500_000)

            lines.append(
                format_provider_call_line(
                    call_id=call_uuid,
                    corr_id=req_uuid,
                    called_at_ns=called_at_ns,
                    provider=prov,
                    method=method,
                    badclient=gw_client,
                    badservice=service,
                    caller=f"{limits_key}-micro",
                    profile="default",
                    status=status,
                    http_code=http_code,
                    cost=raw_cost if status == "success" else "0",
                    currency="RUB",
                    request_type=req_type,
                    request_value=req_val,
                    timespent_sec=round(timespent_sec * 0.65, 3),
                )
            )
            call_count += 1

    # TR-05 edge case: requests arriving 2026-09-30 23:59:58Z, responded 2026-10-01 00:00:02Z
    if include_boundary_events:
        for b_idx in range(10):
            req_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
            resp_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
            responded_at_ns = day_start_ns + (2 * 1_000_000_000) + b_idx * 100_000_000
            requested_at_ns = day_start_ns - (2 * 1_000_000_000) + b_idx * 100_000_000
            lines.append(
                format_client_request_line(
                    request_id=req_uuid,
                    response_id=resp_uuid,
                    requested_at_ns=requested_at_ns,
                    responded_at_ns=responded_at_ns,
                    login="alpha_main",
                    source="admin-go",
                    service="svc_autofill_grz",
                    limits_key="autofill",
                    request_type="plate",
                    request_value=_fake_request_value(rng, "plate"),
                    status="success",
                    cache_kind="",
                    timespent_sec=4.0,
                )
            )
            req_count += 1

    return lines, req_count, call_count


def generate_bad_batch_lines(day: dt.date, rng: random.Random) -> List[str]:
    """Generate an intentionally broken batch (unmapped service -> missing price) for live DQ demo."""
    day_start = dt.datetime(day.year, day.month, day.day, 12, 0, 0, tzinfo=dt.timezone.utc)
    base_ns = int(day_start.timestamp() * 1_000_000_000)
    lines: List[str] = []
    for idx in range(5):
        req_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        resp_uuid = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        lines.append(
            format_client_request_line(
                request_id=req_uuid,
                response_id=resp_uuid,
                requested_at_ns=base_ns + idx * 1_000_000_000 - 200_000_000,
                responded_at_ns=base_ns + idx * 1_000_000_000,
                login="beta_auto",
                source="admin-go",
                service="svc_unmapped_new_endpoint",
                limits_key="unknown_product",
                request_type="vin",
                request_value=_fake_request_value(rng, "vin"),
                status="success",
                cache_kind="",
                timespent_sec=0.20,
            )
        )
    return lines


def write_batches_to_influx(influx_url: str, db: str, lines: Iterable[str], batch_size: int = 2000) -> int:
    write_url = f"{influx_url.rstrip('/')}/write?{urllib.parse.urlencode({'db': db, 'precision': 'ns'})}"
    buf: List[str] = []
    total = 0

    def _flush() -> None:
        nonlocal total
        if not buf:
            return
        payload = ("\n".join(buf) + "\n").encode("utf-8")
        req = urllib.request.Request(write_url, data=payload, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status not in (200, 204):
                    raise RuntimeError(f"InfluxDB write returned HTTP {resp.status}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"InfluxDB write failed HTTP {exc.code}: {body}") from exc
        total += len(buf)
        buf.clear()

    for line in lines:
        buf.append(line)
        if len(buf) >= batch_size:
            _flush()
    _flush()
    return total


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate synthetic billing events in InfluxDB")
    parser.add_argument("--date", default=None, help="Один день UTC (YYYY-MM-DD) — так вызывает ежедневный DAG")
    parser.add_argument("--start-date", default="2026-09-01", help="Start UTC date (YYYY-MM-DD)")
    parser.add_argument("--end-date", default="2026-11-30", help="End UTC date inclusive (YYYY-MM-DD)")
    parser.add_argument("--requests-per-day", type=int, default=400, help="Base client requests per weekday")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument("--influx-url", default=os.environ.get("INFLUX_URL", "http://localhost:18086"))
    parser.add_argument("--influx-db", default=os.environ.get("INFLUX_DB", "billing"))
    parser.add_argument("--inject-bad-batch", default=None, help="Inject unmapped service DQ anomaly on YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true", help="Generate in memory without writing to InfluxDB")
    args = parser.parse_args()

    rng = random.Random(args.seed)

    if args.inject_bad_batch:
        bad_day = dt.date.fromisoformat(args.inject_bad_batch)
        bad_lines = generate_bad_batch_lines(bad_day, rng)
        if args.dry_run:
            print(f"[DRY-RUN] Generated {len(bad_lines)} bad-batch lines for {bad_day}")
        else:
            written = write_batches_to_influx(args.influx_url, args.influx_db, bad_lines)
            print(f"Injected {written} bad-batch points into {args.influx_db} on {bad_day}")
        return 0

    if args.date:
        start = end = dt.date.fromisoformat(args.date)
    else:
        start = dt.date.fromisoformat(args.start_date)
        end = dt.date.fromisoformat(args.end_date)
    if end < start:
        print("ERROR: --end-date must be >= --start-date", file=sys.stderr)
        return 2

    all_lines: List[str] = []
    total_reqs = 0
    total_calls = 0
    cur = start
    while cur <= end:
        # Inject TR-05 month-boundary events on Oct 1 (requested Sep 30 23:59:58, responded Oct 1 00:00:02)
        # Свой генератор случайных чисел на каждый день: один и тот же день всегда
        # получается одинаковым, хоть в backfill, хоть в ежедневном запуске.
        day_rng = random.Random(f"{args.seed}-{cur.isoformat()}")
        day_lines, r_cnt, c_cnt = generate_day_lines(
            cur,
            args.requests_per_day,
            day_rng,
            include_boundary_events=(cur == dt.date(2026, 10, 1)),
        )
        all_lines.extend(day_lines)
        total_reqs += r_cnt
        total_calls += c_cnt
        cur += dt.timedelta(days=1)

    if args.dry_run:
        print(
            f"[DRY-RUN] {start}..{end}: {total_reqs} client_requests + {total_calls} provider_calls = {len(all_lines)} lines"
        )
        return 0

    written = write_batches_to_influx(args.influx_url, args.influx_db, all_lines)
    print(
        f"Loaded {written} points ({total_reqs} client_requests, {total_calls} provider_calls) "
        f"for {start}..{end} into {args.influx_url} db={args.influx_db}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
