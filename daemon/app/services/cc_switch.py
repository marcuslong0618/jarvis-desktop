"""Read-only CC Switch usage analytics (``~/.cc-switch/cc-switch.db``).

Hard rules enforced here:

* the database is opened exclusively through a read-only URI
  (``file:<path>?mode=ro``), so no query can mutate the operator's data;
* every monetary value is summed with :class:`decimal.Decimal` — the columns are
  stored as *text* decimal strings, and float accumulation silently loses cents;
* ``providers.settings_config`` holds API keys and is **never** selected, and a
  :func:`assert_sql_safe` guard rejects any statement that mentions it.
"""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

DEFAULT_DAYS = 30
MAX_DAYS = 365
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_SYNC_ROWS = 500
FORBIDDEN_SQL_FRAGMENT = "settings_config"
APP_TYPE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
PROVIDER_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")

ZERO = Decimal("0")


# --------------------------------------------------------------------------- utils
def assert_sql_safe(sql: str) -> str:
    """Refuse any statement that could read a credential column."""
    lowered = sql.lower()
    if FORBIDDEN_SQL_FRAGMENT in lowered:
        raise ValueError("拒绝执行包含 settings_config 的 SQL")
    return sql


def to_decimal(value: Any) -> Decimal:
    """Parse a text/float/int money value without float rounding error."""
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int,)):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    text = str(value).strip()
    if not text:
        return ZERO
    try:
        return Decimal(text)
    except InvalidOperation:
        try:
            return Decimal(float(text))
        except (TypeError, ValueError):
            return ZERO


def money(value: Decimal, places: int = 6) -> float:
    return float(round(value, places))


def clamp_days(days: Any) -> int:
    try:
        parsed = int(days)
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return max(1, min(parsed, MAX_DAYS))


def clamp_limit(limit: Any) -> int:
    try:
        parsed = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return max(1, min(parsed, MAX_LIMIT))


def resolve_db_path(configured: Optional[str]) -> Path:
    raw = configured or "~/.cc-switch/cc-switch.db"
    return Path(os.path.expanduser(str(raw)))


def read_only_uri(path: Path) -> str:
    """A ``mode=ro`` URI that sqlite3 accepts on POSIX *and* on Windows.

    ``file:C:\\Users\\me\\.cc-switch\\cc-switch.db?mode=ro`` is rejected by the
    sqlite3 URI parser (a drive letter looks like a scheme), so the path is
    converted through :meth:`pathlib.Path.as_uri`, which yields the canonical
    ``file:///C:/Users/me/...`` form on Windows and ``file:///home/me/...`` on POSIX.
    The query string is preserved so the connection stays read-only.
    """
    resolved = Path(path).expanduser()
    try:
        uri = resolved.resolve().as_uri()
    except (ValueError, OSError):
        uri = "file:" + resolved.as_posix()
    return f"{uri}?mode=ro"


def _read_only_uri_variants(path: Path) -> List[str]:
    """Primary read-only URI plus the documented fallbacks (immutable, raw form)."""
    primary = read_only_uri(path)
    variants = [primary, f"{primary}&immutable=1"]
    legacy = f"file:{Path(path).expanduser().as_posix()}?mode=ro"
    if legacy not in variants:
        variants.append(legacy)
        variants.append(f"{legacy}&immutable=1")
    return variants


def connect_read_only(path: Path) -> sqlite3.Connection:
    """Open read-only, trying every URI form before giving up.

    ``immutable=1`` is the fallback for a WAL database we may not lock (another
    process holds it); it is still opened ``mode=ro``, so a write can never land.
    """
    last_error: Optional[sqlite3.Error] = None
    for uri in _read_only_uri_variants(path):
        try:
            con = sqlite3.connect(uri, uri=True, timeout=3.0)
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
            return con
        except sqlite3.Error as exc:
            last_error = exc
            continue
    assert last_error is not None
    raise last_error


def _query(con: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> List[sqlite3.Row]:
    con.row_factory = sqlite3.Row
    cur = con.execute(assert_sql_safe(sql), tuple(params))
    return cur.fetchall()


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    rows = _query(con, "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,))
    return bool(rows)


def empty_summary(
    db_path: Path, days: int, rate: float, reason: str, *, available: bool = False
) -> Dict[str, Any]:
    return {
        "available": available,
        "reason": reason,
        "db_path": str(db_path),
        "days": days,
        "usd_to_cny_rate": rate,
        "totals": {
            "request_count": 0,
            "success_count": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "total_cost_usd": 0.0,
            "total_cost_cny": 0.0,
        },
        "daily_trend": [],
        "by_app": [],
        "by_provider": [],
        "by_model": [],
        "budget": {
            "daily_limit_usd": 0.0,
            "monthly_limit_usd": 0.0,
            "today_cost_usd": 0.0,
            "month_cost_usd": 0.0,
            "daily_ratio": 0.0,
            "monthly_ratio": 0.0,
            "alert_level": "ok",
        },
        "generated_at": _now_iso(),
    }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _local_today() -> date:
    return datetime.now().astimezone().date()


# ------------------------------------------------------------------------- summary
def build_summary(
    db_path: Path,
    days: Any = DEFAULT_DAYS,
    *,
    budget_daily_usd: float = 0.0,
    budget_monthly_usd: float = 0.0,
    usd_to_cny_rate: float = 7.2,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    days = clamp_days(days)
    rate = Decimal(repr(float(usd_to_cny_rate or 0.0)))
    if rate <= ZERO:
        rate = Decimal("7.2")
    db_path = Path(db_path)
    if not db_path.exists():
        return empty_summary(db_path, days, float(rate), "cc-switch 数据库不存在")

    today = today or _local_today()
    since = today - timedelta(days=days - 1)
    month_start = today.replace(day=1)
    try:
        con = connect_read_only(db_path)
    except sqlite3.Error as exc:
        return empty_summary(db_path, days, float(rate), f"只读打开失败: {exc}")
    try:
        if not _table_exists(con, "usage_daily_rollups"):
            return empty_summary(db_path, days, float(rate), "缺少 usage_daily_rollups 表")

        rows = _query(
            con,
            "SELECT date, app_type, provider_id, model, request_count, success_count,"
            " input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,"
            " total_cost_usd"
            " FROM usage_daily_rollups WHERE date >= ? AND date <= ?"
            " ORDER BY date ASC",
            (since.isoformat(), today.isoformat()),
        )
        provider_names = _provider_names(con)

        totals = {
            "request_count": 0,
            "success_count": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
        }
        total_cost = ZERO
        trend: Dict[str, Dict[str, Any]] = {}
        by_app: Dict[str, Dict[str, Any]] = {}
        by_provider: Dict[str, Dict[str, Any]] = {}
        by_model: Dict[str, Dict[str, Any]] = {}
        today_cost = ZERO
        month_cost = ZERO

        for row in rows:
            cost = to_decimal(row["total_cost_usd"])
            count = int(row["request_count"] or 0)
            success = int(row["success_count"] or 0)
            tokens = {
                "input_tokens": int(row["input_tokens"] or 0),
                "output_tokens": int(row["output_tokens"] or 0),
                "cache_read_tokens": int(row["cache_read_tokens"] or 0),
                "cache_creation_tokens": int(row["cache_creation_tokens"] or 0),
            }
            day = str(row["date"])
            app_type = str(row["app_type"] or "unknown")
            provider_id = str(row["provider_id"] or "unknown")
            model = str(row["model"] or "unknown")

            totals["request_count"] += count
            totals["success_count"] += success
            for key, value in tokens.items():
                totals[key] += value
            total_cost += cost

            day_bucket = trend.setdefault(
                day,
                {
                    "date": day,
                    "request_count": 0,
                    "success_count": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_creation_tokens": 0,
                    "cost_usd": ZERO,
                },
            )
            day_bucket["request_count"] += count
            day_bucket["success_count"] += success
            for key, value in tokens.items():
                day_bucket[key] += value
            day_bucket["cost_usd"] += cost

            app_bucket = by_app.setdefault(
                app_type,
                {"app_type": app_type, "request_count": 0, "total_tokens": 0, "cost_usd": ZERO},
            )
            app_bucket["request_count"] += count
            app_bucket["total_tokens"] += tokens["input_tokens"] + tokens["output_tokens"]
            app_bucket["cost_usd"] += cost

            prov_bucket = by_provider.setdefault(
                provider_id,
                {
                    "provider_id": provider_id,
                    "provider_name": provider_names.get(provider_id, provider_id),
                    "app_type": app_type,
                    "request_count": 0,
                    "cost_usd": ZERO,
                },
            )
            prov_bucket["request_count"] += count
            prov_bucket["cost_usd"] += cost

            model_bucket = by_model.setdefault(
                model,
                {
                    "model": model,
                    "provider_id": provider_id,
                    "request_count": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cost_usd": ZERO,
                },
            )
            model_bucket["request_count"] += count
            model_bucket["input_tokens"] += tokens["input_tokens"]
            model_bucket["output_tokens"] += tokens["output_tokens"]
            model_bucket["cost_usd"] += cost

            if day == today.isoformat():
                today_cost += cost
            if day >= month_start.isoformat():
                month_cost += cost

        return {
            "available": True,
            "reason": None,
            "db_path": str(db_path),
            "days": days,
            "usd_to_cny_rate": float(rate),
            "totals": {
                **totals,
                "total_cost_usd": money(total_cost),
                "total_cost_cny": money(total_cost * rate),
            },
            "daily_trend": [
                {
                    **bucket,
                    "cost_usd": money(bucket["cost_usd"]),
                    "cost_cny": money(bucket["cost_usd"] * rate),
                }
                for bucket in sorted(trend.values(), key=lambda b: b["date"])
            ],
            "by_app": sorted(
                (
                    {
                        **bucket,
                        "cost_usd": money(bucket["cost_usd"]),
                        "cost_cny": money(bucket["cost_usd"] * rate),
                    }
                    for bucket in by_app.values()
                ),
                key=lambda b: b["cost_usd"],
                reverse=True,
            ),
            "by_provider": sorted(
                (
                    {
                        **bucket,
                        "cost_usd": money(bucket["cost_usd"]),
                        "cost_cny": money(bucket["cost_usd"] * rate),
                    }
                    for bucket in by_provider.values()
                ),
                key=lambda b: b["cost_usd"],
                reverse=True,
            ),
            "by_model": sorted(
                (
                    {
                        **bucket,
                        "cost_usd": money(bucket["cost_usd"]),
                        "cost_cny": money(bucket["cost_usd"] * rate),
                    }
                    for bucket in by_model.values()
                ),
                key=lambda b: b["cost_usd"],
                reverse=True,
            ),
            "budget": _budget_block(
                today_cost, month_cost, budget_daily_usd, budget_monthly_usd, rate
            ),
            "generated_at": _now_iso(),
        }
    except sqlite3.Error as exc:
        return empty_summary(db_path, days, float(rate), f"查询失败: {exc}")
    finally:
        con.close()


def _provider_names(con: sqlite3.Connection) -> Dict[str, str]:
    """Provider display names only — ``settings_config`` (API keys) is never selected."""
    if not _table_exists(con, "providers"):
        return {}
    try:
        rows = _query(con, "SELECT id, name FROM providers")
    except sqlite3.Error:
        return {}
    return {str(row["id"]): str(row["name"] or row["id"]) for row in rows}


def _budget_block(
    today_cost: Decimal,
    month_cost: Decimal,
    daily_limit: float,
    monthly_limit: float,
    rate: Decimal,
) -> Dict[str, Any]:
    daily_limit_d = max(ZERO, to_decimal(daily_limit))
    monthly_limit_d = max(ZERO, to_decimal(monthly_limit))
    daily_ratio = (today_cost / daily_limit_d) if daily_limit_d > ZERO else ZERO
    monthly_ratio = (month_cost / monthly_limit_d) if monthly_limit_d > ZERO else ZERO
    worst = max(daily_ratio, monthly_ratio)
    if worst >= Decimal("1"):
        alert = "exceeded"
    elif worst >= Decimal("0.8"):
        alert = "warn"
    else:
        alert = "ok"
    return {
        "daily_limit_usd": float(daily_limit_d),
        "monthly_limit_usd": float(monthly_limit_d),
        "today_cost_usd": money(today_cost),
        "month_cost_usd": money(month_cost),
        "today_cost_cny": money(today_cost * rate),
        "month_cost_cny": money(month_cost * rate),
        "daily_ratio": money(daily_ratio, 4),
        "monthly_ratio": money(monthly_ratio, 4),
        "alert_level": alert,
    }


# ---------------------------------------------------------------------------- logs
def build_logs(
    db_path: Path,
    limit: Any = DEFAULT_LIMIT,
    app_type: Optional[str] = None,
    provider_id: Optional[str] = None,
) -> Dict[str, Any]:
    limit = clamp_limit(limit)
    db_path = Path(db_path)
    app_type = (app_type or "").strip() or None
    provider_id = (provider_id or "").strip() or None
    if app_type and not APP_TYPE_RE.match(app_type):
        raise ValueError("app_type 非法（仅允许字母、数字、_ 与 -，最长 32）")
    if provider_id and not PROVIDER_ID_RE.match(provider_id):
        raise ValueError("provider_id 非法")

    if not db_path.exists():
        return {"available": False, "reason": "cc-switch 数据库不存在", "db_path": str(db_path), "logs": []}
    try:
        con = connect_read_only(db_path)
    except sqlite3.Error as exc:
        return {"available": False, "reason": f"只读打开失败: {exc}", "db_path": str(db_path), "logs": []}
    try:
        if not _table_exists(con, "proxy_request_logs"):
            return {
                "available": False,
                "reason": "缺少 proxy_request_logs 表",
                "db_path": str(db_path),
                "logs": [],
            }
        sql = (
            "SELECT request_id, provider_id, app_type, model, request_model,"
            " input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,"
            " input_cost_usd, output_cost_usd, cache_read_cost_usd, cache_creation_cost_usd,"
            " total_cost_usd, latency_ms, status_code, created_at, is_streaming"
            " FROM proxy_request_logs"
        )
        clauses: List[str] = []
        params: List[Any] = []
        if app_type:
            clauses.append("app_type = ?")
            params.append(app_type)
        if provider_id:
            clauses.append("provider_id = ?")
            params.append(provider_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = _query(con, sql, params)
        names = _provider_names(con)
    except sqlite3.Error as exc:
        return {"available": False, "reason": f"查询失败: {exc}", "db_path": str(db_path), "logs": []}
    finally:
        con.close()

    logs: List[Dict[str, Any]] = []
    for row in rows:
        created = row["created_at"]
        logs.append(
            {
                "request_id": str(row["request_id"] or ""),
                "provider_id": str(row["provider_id"] or ""),
                "provider_name": names.get(str(row["provider_id"]), str(row["provider_id"] or "")),
                "app_type": str(row["app_type"] or ""),
                "model": str(row["model"] or ""),
                "request_model": str(row["request_model"] or ""),
                "input_tokens": int(row["input_tokens"] or 0),
                "output_tokens": int(row["output_tokens"] or 0),
                "cache_read_tokens": int(row["cache_read_tokens"] or 0),
                "cache_creation_tokens": int(row["cache_creation_tokens"] or 0),
                "input_cost_usd": money(to_decimal(row["input_cost_usd"])),
                "output_cost_usd": money(to_decimal(row["output_cost_usd"])),
                "total_cost_usd": money(to_decimal(row["total_cost_usd"])),
                "latency_ms": int(row["latency_ms"] or 0),
                "status_code": int(row["status_code"] or 0),
                "is_streaming": bool(row["is_streaming"]),
                "created_at": _epoch_to_iso(created),
                "created_at_ts": _epoch_value(created),
            }
        )
    return {"available": True, "reason": None, "db_path": str(db_path), "limit": limit, "logs": logs}


def _epoch_value(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _epoch_to_iso(value: Any) -> str:
    ts = _epoch_value(value)
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# --------------------------------------------------------------------- sync payload
def build_sync_payload(
    db_path: Path,
    since_ts: Any = 0,
    *,
    device_id: str = "",
    limit: int = MAX_SYNC_ROWS,
) -> Dict[str, Any]:
    """Idempotent incremental payload for a future Linux aggregation hub.

    Each record carries ``device_id`` + ``request_id``; the pair is the
    idempotency key, and ``next_since_ts`` is the inclusive-safe high-water mark
    (rows sharing the boundary timestamp are re-sent, never skipped).
    """
    try:
        since = int(since_ts or 0)
    except (TypeError, ValueError):
        since = 0
    since = max(0, since)
    limit = max(1, min(int(limit or MAX_SYNC_ROWS), MAX_SYNC_ROWS))
    db_path = Path(db_path)
    payload: Dict[str, Any] = {
        "device_id": str(device_id or ""),
        "schema": "jarvis.cost.sync.v1",
        "idempotency_key": "device_id+request_id",
        "since_ts": since,
        "next_since_ts": since,
        "has_more": False,
        "records": [],
    }
    if not db_path.exists():
        payload["available"] = False
        payload["reason"] = "cc-switch 数据库不存在"
        return payload
    try:
        con = connect_read_only(db_path)
    except sqlite3.Error as exc:
        payload["available"] = False
        payload["reason"] = f"只读打开失败: {exc}"
        return payload
    try:
        if not _table_exists(con, "proxy_request_logs"):
            payload["available"] = False
            payload["reason"] = "缺少 proxy_request_logs 表"
            return payload
        rows = _query(
            con,
            "SELECT request_id, provider_id, app_type, model, input_tokens, output_tokens,"
            " cache_read_tokens, cache_creation_tokens, total_cost_usd, created_at"
            " FROM proxy_request_logs WHERE created_at >= ?"
            " ORDER BY created_at ASC, request_id ASC LIMIT ?",
            (since, limit + 1),
        )
    except sqlite3.Error as exc:
        payload["available"] = False
        payload["reason"] = f"查询失败: {exc}"
        return payload
    finally:
        con.close()

    has_more = len(rows) > limit
    rows = rows[:limit]
    records: List[Dict[str, Any]] = []
    high_water = since
    for row in rows:
        ts = _epoch_value(row["created_at"])
        high_water = max(high_water, ts)
        records.append(
            {
                "device_id": payload["device_id"],
                "request_id": str(row["request_id"] or ""),
                "provider_id": str(row["provider_id"] or ""),
                "app_type": str(row["app_type"] or ""),
                "model": str(row["model"] or ""),
                "input_tokens": int(row["input_tokens"] or 0),
                "output_tokens": int(row["output_tokens"] or 0),
                "cache_read_tokens": int(row["cache_read_tokens"] or 0),
                "cache_creation_tokens": int(row["cache_creation_tokens"] or 0),
                "total_cost_usd": money(to_decimal(row["total_cost_usd"])),
                "created_at": ts,
            }
        )
    payload.update(
        available=True,
        reason=None,
        next_since_ts=high_water,
        has_more=has_more,
        records=records,
        record_count=len(records),
    )
    return payload


def iter_provider_metadata(db_path: Path) -> Iterable[Dict[str, Any]]:
    """Non-secret provider metadata only (id/app_type/name/cost_multiplier)."""
    path = Path(db_path)
    if not path.exists():
        return []
    try:
        con = connect_read_only(path)
    except sqlite3.Error:
        return []
    try:
        if not _table_exists(con, "providers"):
            return []
        rows = _query(con, "SELECT id, app_type, name, cost_multiplier, enabled FROM providers") if _has_column(
            con, "providers", "enabled"
        ) else _query(con, "SELECT id, app_type, name, cost_multiplier FROM providers")
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out = []
    for row in rows:
        item = {key: row[key] for key in row.keys()}
        item.pop("settings_config", None)
        out.append(item)
    return out


def _has_column(con: sqlite3.Connection, table: str, column: str) -> bool:
    try:
        rows = _query(con, f"PRAGMA table_info({table})")
    except sqlite3.Error:
        return False
    return any(str(row[1]) == column for row in rows)
