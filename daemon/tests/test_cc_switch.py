"""CC Switch read-only analytics: Decimal money, no secret leakage, budgets, sync payload."""
from __future__ import annotations

import json
import sqlite3
import time
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.cc_switch import (
    assert_sql_safe,
    build_logs,
    build_summary,
    build_sync_payload,
    connect_read_only,
    money,
    to_decimal,
)

SENTINEL = "SENTINEL_SECRET_DO_NOT_LEAK"


def test_assert_sql_safe_blocks_credential_columns() -> None:
    with pytest.raises(ValueError):
        assert_sql_safe("SELECT settings_config FROM providers")
    assert assert_sql_safe("SELECT id, name FROM providers") == "SELECT id, name FROM providers"


def test_decimal_parsing_avoids_float_error() -> None:
    assert to_decimal("0.100001") == Decimal("0.100001")
    assert to_decimal(None) == Decimal("0")
    assert to_decimal("not-a-number") == Decimal("0")
    assert to_decimal(0.1) == Decimal("0.1")
    # The float sum would drift; Decimal must not.
    total = to_decimal("0.1") + to_decimal("0.2")
    assert total == Decimal("0.3")
    assert money(total) == 0.3


def test_connect_read_only_refuses_writes(cc_db: Path) -> None:
    con = connect_read_only(cc_db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("DELETE FROM providers")
    finally:
        con.close()


def test_summary_totals_and_no_sentinel(cc_db: Path) -> None:
    summary = build_summary(cc_db, days=30, budget_daily_usd=0.2, budget_monthly_usd=10.0, usd_to_cny_rate=7.2)
    assert summary["available"] is True
    totals = summary["totals"]
    assert totals["request_count"] == 18
    assert totals["success_count"] == 17
    assert totals["input_tokens"] == 3300
    # Exact decimal sum: 0.100001 + 0.200002 + 0.000003
    assert totals["total_cost_usd"] == 0.300006
    assert totals["total_cost_cny"] == pytest.approx(2.1600432, rel=1e-6)  # 金额统一保留 6 位

    dumped = json.dumps(summary, ensure_ascii=False)
    assert SENTINEL not in dumped
    assert "settings_config" not in dumped

    # Provider display names are safe metadata and are joined in.
    providers = {row["provider_id"]: row for row in summary["by_provider"]}
    assert providers["prov-alpha"]["provider_name"] == "Alpha Provider"
    apps = {row["app_type"] for row in summary["by_app"]}
    assert apps == {"codex", "dsh"}
    models = {row["model"] for row in summary["by_model"]}
    assert models == {"gpt-test", "deepseek-test"}
    assert len(summary["daily_trend"]) == 2


def test_budget_alert_levels(cc_db: Path) -> None:
    exceeded = build_summary(cc_db, days=30, budget_daily_usd=0.1, budget_monthly_usd=10.0)
    assert exceeded["budget"]["alert_level"] == "exceeded"
    assert exceeded["budget"]["daily_ratio"] >= 1

    warn = build_summary(cc_db, days=30, budget_daily_usd=0.36, budget_monthly_usd=10.0)
    assert warn["budget"]["alert_level"] == "warn"

    ok = build_summary(cc_db, days=30, budget_daily_usd=10.0, budget_monthly_usd=100.0)
    assert ok["budget"]["alert_level"] == "ok"


def test_missing_db_degrades_gracefully(tmp_path: Path) -> None:
    summary = build_summary(tmp_path / "nope.db", days=30, budget_daily_usd=1, budget_monthly_usd=1)
    assert summary["available"] is False
    assert summary["reason"]
    assert summary["totals"]["total_cost_usd"] == 0.0
    logs = build_logs(tmp_path / "nope.db")
    assert logs["available"] is False
    payload = build_sync_payload(tmp_path / "nope.db")
    assert payload["available"] is False


def test_logs_limit_and_filters(cc_db: Path) -> None:
    logs = build_logs(cc_db, limit=50)
    assert logs["available"] is True
    assert len(logs["logs"]) == 2
    first = logs["logs"][0]
    assert first["request_id"].startswith("req-")
    assert first["provider_name"] in ("Alpha Provider", "Beta Provider")
    assert SENTINEL not in json.dumps(logs, ensure_ascii=False)

    filtered = build_logs(cc_db, limit=50, app_type="dsh")
    assert [row["request_id"] for row in filtered["logs"]] == ["req-2"]

    by_provider = build_logs(cc_db, limit=50, provider_id="prov-alpha")
    assert [row["request_id"] for row in by_provider["logs"]] == ["req-1"]

    with pytest.raises(ValueError):
        build_logs(cc_db, app_type="bad app type!")

    # limit is clamped into 1..100
    assert build_logs(cc_db, limit=0)["limit"] == 1
    assert build_logs(cc_db, limit=9999)["limit"] == 100


def test_sync_payload_is_idempotent_and_incremental(cc_db: Path) -> None:
    first = build_sync_payload(cc_db, since_ts=0, device_id="node-abc")
    assert first["available"] is True
    assert first["record_count"] == 2
    for record in first["records"]:
        assert record["device_id"] == "node-abc"
        assert record["request_id"]
    keys = {(r["device_id"], r["request_id"]) for r in first["records"]}
    assert len(keys) == len(first["records"]), "幂等键必须唯一"

    # Re-sending from the same cursor yields the same records (idempotent upsert).
    again = build_sync_payload(cc_db, since_ts=0, device_id="node-abc")
    assert [r["request_id"] for r in again["records"]] == [r["request_id"] for r in first["records"]]

    # Advancing the cursor yields nothing new.
    advanced = build_sync_payload(cc_db, since_ts=first["next_since_ts"] + 1, device_id="node-abc")
    assert advanced["records"] == []
    assert advanced["next_since_ts"] == first["next_since_ts"] + 1


def test_summary_never_reads_settings_config(cc_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Belt and braces: break the sentinel column and the summary must still work."""
    con = sqlite3.connect(str(cc_db))
    con.execute("UPDATE providers SET settings_config = ?", ("encrypted-blob",))
    con.commit()
    con.close()
    summary = build_summary(cc_db, days=30)
    assert summary["available"] is True
    assert "encrypted-blob" not in json.dumps(summary)
