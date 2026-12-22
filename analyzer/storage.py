"""Local JSON/SQLite storage for settings, API cache, and saved property analyses."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from .models import DEFAULT_ASSUMPTIONS

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "rental_analyzer.db"


def is_public_demo_mode() -> bool:
    return os.environ.get("PUBLIC_DEMO", "").strip().lower() in {"1", "true", "yes"}


def is_public_live_data_mode() -> bool:
    return (
        is_public_demo_mode()
        and os.environ.get("PUBLIC_DEMO_LIVE_DATA", "").strip().lower() in {"1", "true", "yes"}
    )


def is_public_synthetic_mode() -> bool:
    return is_public_demo_mode() and not is_public_live_data_mode()


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS api_cache (
            cache_key TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS saved_analyses (
            id TEXT PRIMARY KEY,
            address TEXT NOT NULL,
            rating TEXT NOT NULL,
            score INTEGER NOT NULL,
            estimated_rent REAL NOT NULL,
            purchase_price REAL NOT NULL,
            cash_flow_monthly REAL NOT NULL,
            data_mode TEXT NOT NULL,
            report_json TEXT NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def get_cached(provider: str, key_material: str, max_age_seconds: int = 86400 * 7) -> Optional[dict[str, Any]]:
    cache_key = hashlib.sha256(f"{provider}:{key_material.strip().lower()}".encode("utf-8")).hexdigest()
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT payload_json, created_at FROM api_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
    if not row:
        return None
    if time.time() - float(row["created_at"]) > max_age_seconds:
        return None
    try:
        return json.loads(row["payload_json"])
    except json.JSONDecodeError:
        return None


def set_cached(provider: str, key_material: str, payload: dict[str, Any]) -> None:
    cache_key = hashlib.sha256(f"{provider}:{key_material.strip().lower()}".encode("utf-8")).hexdigest()
    with closing(_connect()) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO api_cache (cache_key, provider, payload_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (cache_key, provider, json.dumps(payload), time.time()),
        )
        conn.commit()


def clear_cache() -> int:
    with closing(_connect()) as conn:
        cur = conn.execute("DELETE FROM api_cache")
        conn.commit()
        return cur.rowcount


def cache_stats() -> dict[str, Any]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT provider, COUNT(*) as cnt FROM api_cache GROUP BY provider"
        ).fetchall()
    counts = {r["provider"]: r["cnt"] for r in rows}
    return {"total_entries": sum(counts.values()), "by_provider": counts}


def get_settings() -> dict[str, Any]:
    if is_public_demo_mode():
        return {
            "rentcast_api_key": "",
            "census_api_key": os.environ.get("CENSUS_API_KEY", "").strip() if is_public_live_data_mode() else "",
            "defaults": dict(DEFAULT_ASSUMPTIONS),
        }

    out: dict[str, Any] = {
        "rentcast_api_key": os.environ.get("RENTCAST_API_KEY", "").strip(),
        "census_api_key": os.environ.get("CENSUS_API_KEY", "").strip(),
        "defaults": dict(DEFAULT_ASSUMPTIONS),
    }
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
    for r in rows:
        try:
            val = json.loads(r["value_json"])
        except json.JSONDecodeError:
            continue
        if r["key"] == "defaults" and isinstance(val, dict):
            merged = dict(DEFAULT_ASSUMPTIONS)
            merged.update(val)
            out["defaults"] = merged
        elif r["key"] in ("rentcast_api_key", "census_api_key") and val:
            out[r["key"]] = str(val).strip()
    return out


def get_public_settings() -> dict[str, Any]:
    s = get_settings()
    rc_key = s.get("rentcast_api_key", "")
    cs_key = s.get("census_api_key", "")
    return {
        "rentcast_configured": bool(rc_key),
        "rentcast_key_preview": f"••••{rc_key[-4:]}" if len(rc_key) >= 4 else ("••••" if rc_key else ""),
        "census_key_configured": bool(cs_key),
        "defaults": s["defaults"],
        "cache": cache_stats(),
        "public_demo_mode": is_public_demo_mode(),
        "public_synthetic_mode": is_public_synthetic_mode(),
    }


def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    with closing(_connect()) as conn:
        if "rentcast_api_key" in payload:
            key = str(payload["rentcast_api_key"] or "").strip()
            if key == "__CLEAR__":
                conn.execute("DELETE FROM settings WHERE key = 'rentcast_api_key'")
            elif key:
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value_json) VALUES (?, ?)",
                    ("rentcast_api_key", json.dumps(key)),
                )
        if "census_api_key" in payload:
            key = str(payload["census_api_key"] or "").strip()
            if key == "__CLEAR__":
                conn.execute("DELETE FROM settings WHERE key = 'census_api_key'")
            elif key:
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value_json) VALUES (?, ?)",
                    ("census_api_key", json.dumps(key)),
                )
        if "defaults" in payload and isinstance(payload["defaults"], dict):
            current = get_settings()["defaults"]
            for k, v in payload["defaults"].items():
                if k in DEFAULT_ASSUMPTIONS:
                    current[k] = v
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value_json) VALUES (?, ?)",
                ("defaults", json.dumps(current)),
            )
        conn.commit()
    return get_public_settings()


def save_analysis(report: dict[str, Any]) -> dict[str, Any]:
    subj = report.get("subject", {})
    fin = report.get("financials", {})
    verdict = fin.get("verdict", {})
    base = fin.get("base", {})
    comp_sum = report.get("comp_analysis", {})
    addr = subj.get("formatted_address") or subj.get("address") or "Unknown Address"
    rec_id = hashlib.sha1(addr.strip().lower().encode("utf-8")).hexdigest()[:12]
    now = time.time()
    with closing(_connect()) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO saved_analyses
            (id, address, rating, score, estimated_rent, purchase_price, cash_flow_monthly, data_mode, report_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec_id,
                addr,
                str(verdict.get("rating", "")),
                int(verdict.get("score", 0)),
                float(comp_sum.get("estimated_rent", 0.0)),
                float(base.get("purchase_price", 0.0)),
                float(base.get("monthly", {}).get("cash_flow", 0.0)),
                str(report.get("data_mode", "sample")),
                json.dumps(report),
                now,
            ),
        )
        conn.commit()
    return {"id": rec_id, "address": addr, "updated_at": now}


def list_saved_analyses() -> list[dict[str, Any]]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            """
            SELECT id, address, rating, score, estimated_rent, purchase_price,
                   cash_flow_monthly, data_mode, updated_at
            FROM saved_analyses
            ORDER BY updated_at DESC
            LIMIT 50
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_saved_analysis(rec_id: str) -> Optional[dict[str, Any]]:
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT report_json FROM saved_analyses WHERE id = ?",
            (rec_id,),
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["report_json"])
    except json.JSONDecodeError:
        return None


def delete_saved_analysis(rec_id: str) -> bool:
    with closing(_connect()) as conn:
        cur = conn.execute("DELETE FROM saved_analyses WHERE id = ?", (rec_id,))
        conn.commit()
        return cur.rowcount > 0
