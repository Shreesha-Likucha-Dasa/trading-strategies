#!/usr/bin/env python3
"""Preprocess NSE F&O Bhavcopy data into a compact offline SQLite DB for the Android native app.

Workflow:
  1. First build (creates android/dist/mobile_straddle.sqlite):
       python3 android/preprocess_mobile_db.py
  2. Push DB to Android phone (e.g. /sdcard/StraddleLab/mobile_straddle.sqlite):
       adb push android/dist/mobile_straddle.sqlite /sdcard/StraddleLab/mobile_straddle.sqlite
  3. Next month, after downloading new Bhavcopy files into nse_fo_bhavcopy/, re-run:
       python3 android/preprocess_mobile_db.py
     Only new/changed months are processed while all existing months are preserved,
     and you push the updated DB back to /sdcard/StraddleLab/mobile_straddle.sqlite.

Leaves the desktop app and desktop cache strictly untouched (reads desktop cache read-only if present).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import pickle
import sqlite3
import struct
import subprocess
import sys
import zlib
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, os.pardir))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from backtester_v3 import _month_sig  # noqa: E402
from backtester_v3_1 import _LeanV31MonthCache, _month_has_only_iso_expiries, _trim_heap  # noqa: E402
from bhavcopy_loader import (  # noqa: E402
    INDEX_PRIORITY,
    NIFTY_50_STOCKS,
    BhavcopyStore,
)


def _classify_sym(sym: str, known_map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    if sym in known_map:
        return dict(known_map[sym])
    if sym in INDEX_PRIORITY:
        return {"symbol": sym, "group": "Index", "is_nifty50": False}
    if sym in NIFTY_50_STOCKS:
        return {"symbol": sym, "group": "NIFTY 50", "is_nifty50": True}
    return {"symbol": sym, "group": "F&O Stock", "is_nifty50": False}
from cache_store import DEFAULT_CACHE_DB  # noqa: E402


SCHEMA_VERSION = "1"
DEFAULT_OUTPUT_DB = os.path.join(SCRIPT_DIR, "dist", "mobile_straddle.sqlite")
DEFAULT_SDCARD_TARGET = "/sdcard/StraddleLab/mobile_straddle.sqlite"

_HDR_U16 = struct.Struct("<H")
_DAY_HDR = struct.Struct("<d i B")
_OPT_REC = struct.Struct("<d B d d d d i")


def _encode_symbol_month_blob(day_entries: List[Tuple[str, tuple]]) -> bytes:
    """Pack one symbol's monthly slim data into a compact zlib-compressed binary payload."""
    buf = bytearray()
    buf += _HDR_U16.pack(len(day_entries))
    for dt, (spot, day_lot, keep_exps) in day_entries:
        dt_b = dt.encode("utf-8")
        buf.append(len(dt_b))
        buf += dt_b
        sorted_exps = sorted(keep_exps.keys())
        buf += _DAY_HDR.pack(float(spot or 0.0), int(day_lot or 1), len(sorted_exps))
        for exp in sorted_exps:
            exp_b = exp.encode("utf-8")
            buf.append(len(exp_b))
            buf += exp_b
            opts = keep_exps[exp]
            items = sorted(opts.items(), key=lambda kv: (float(kv[0][0]), 0 if kv[0][1] == "CE" else 1))
            buf += _HDR_U16.pack(len(items))
            for (strike, opt_type), tup in items:
                o, h, l, c, olot = tup
                tcode = 0 if opt_type == "CE" else 1
                buf += _OPT_REC.pack(
                    float(strike),
                    tcode,
                    float(o),
                    float(h),
                    float(l),
                    float(c),
                    int(olot or day_lot or 1),
                )
    return zlib.compress(bytes(buf), level=6)


def _month_label(ym: str) -> str:
    try:
        return datetime.strptime(ym, "%Y-%m").strftime("%b %Y")
    except ValueError:
        return ym


def _symbol_sort_key(sym_info: Dict[str, Any]) -> Tuple[int, int, str]:
    grp = sym_info.get("group", "F&O Stock")
    sym = sym_info.get("symbol", "")
    if grp == "Index":
        pr = INDEX_PRIORITY.index(sym) if sym in INDEX_PRIORITY else len(INDEX_PRIORITY)
        return (0, pr, sym)
    if grp == "NIFTY 50":
        return (1, 0, sym)
    return (2, 0, sym)


def _init_mobile_db(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=DELETE;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta_info (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS month_blobs (
            ym TEXT NOT NULL,
            sym TEXT NOT NULL,
            payload BLOB NOT NULL,
            PRIMARY KEY (ym, sym)
        )
        """
    )
    conn.commit()


def _read_existing_meta(conn: sqlite3.Connection) -> Tuple[Dict[str, str], Set[str], Set[str]]:
    rows = dict(conn.execute("SELECT key, value FROM meta_info").fetchall())
    sigs: Dict[str, str] = {}
    dates: Set[str] = set()
    syms: Set[str] = set()
    try:
        sigs = json.loads(rows.get("month_sigs_json") or "{}")
    except Exception:
        sigs = {}
    try:
        dates = set(json.loads(rows.get("dates_json") or "[]"))
    except Exception:
        dates = set()
    try:
        syms = {str(x["symbol"]) for x in json.loads(rows.get("symbols_json") or "[]") if x.get("symbol")}
    except Exception:
        syms = set()
    # Cross-check against actual months present in month_blobs
    db_months = {r[0] for r in conn.execute("SELECT DISTINCT ym FROM month_blobs").fetchall()}
    sigs = {ym: s for ym, s in sigs.items() if ym in db_months}
    return sigs, dates, syms


def _try_load_from_desktop_cache(
    desktop_conn: Optional[sqlite3.Connection],
    bhav_root: str,
    ym: str,
    sig: str,
) -> Optional[Dict[str, Dict[str, tuple]]]:
    if desktop_conn is None:
        return None
    for table, prefix in [("cached_v31_months", "v31m3"), ("cached_v2_months", "v2t")]:
        try:
            row = desktop_conn.execute(
                f"SELECT month_sig, payload FROM {table} WHERE cache_key = ?",
                (f"{prefix}|{bhav_root}|{ym}",),
            ).fetchone()
        except sqlite3.Error:
            row = None
        if not row or row[0] != sig:
            continue
        try:
            cand = pickle.loads(zlib.decompress(row[1]))
            if table == "cached_v31_months" or _month_has_only_iso_expiries(cand):
                return cand
        except Exception:
            continue
    return None


def build_mobile_db(
    bhav_dir: str,
    out_db: str,
    *,
    desktop_cache_db: str = DEFAULT_CACHE_DB,
    scope: str = "all",
    from_month: Optional[str] = None,
    to_month: Optional[str] = None,
    incremental: bool = True,
) -> Dict[str, Any]:
    bhav_abs = bhav_dir if os.path.isabs(bhav_dir) else os.path.abspath(os.path.join(REPO_ROOT, bhav_dir))
    if not os.path.isdir(bhav_abs):
        raise FileNotFoundError(f"Bhavcopy directory not found: {bhav_abs}")

    out_abs = out_db if os.path.isabs(out_db) else os.path.abspath(os.path.join(REPO_ROOT, out_db))
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)
    if not incremental and os.path.exists(out_abs):
        os.remove(out_abs)

    # Read-only scan using a scratch in-memory index so we never modify desktop SQLite state
    store = BhavcopyStore(bhav_abs, cache=None, max_days_in_ram=1)
    idx = store.index
    if not idx or not idx.months:
        raise RuntimeError(f"No Bhavcopy files found in {bhav_abs}")

    all_dates = sorted(idx.files_by_date.keys())
    dates_by_month: Dict[str, List[str]] = {}
    for d in all_dates:
        ym = d[:7]
        if from_month and ym < from_month:
            continue
        if to_month and ym > to_month:
            continue
        dates_by_month.setdefault(ym, []).append(d)

    selected_months = sorted(dates_by_month.keys())
    if not selected_months:
        raise RuntimeError("No months matched the requested filter range.")

    allowed_syms: Optional[Set[str]] = None
    if scope == "nifty50":
        allowed_syms = set(NIFTY_50_STOCKS) | set(INDEX_PRIORITY)

    desktop_conn: Optional[sqlite3.Connection] = None
    dc_abs = desktop_cache_db if os.path.isabs(desktop_cache_db) else os.path.abspath(os.path.join(REPO_ROOT, desktop_cache_db))
    if os.path.isfile(dc_abs):
        desktop_conn = sqlite3.connect(f"file:{dc_abs}?mode=ro", uri=True)

    mob_conn = sqlite3.connect(out_abs, timeout=30.0)
    _init_mobile_db(mob_conn)

    try:
        if incremental:
            prev_sigs, prev_dates, prev_syms = _read_existing_meta(mob_conn)
        else:
            prev_sigs, prev_dates, prev_syms = {}, set(), set()

        new_sigs = dict(prev_sigs)
        merged_dates: Set[str] = set(prev_dates)
        merged_syms: Set[str] = set(prev_syms)

        skipped = 0
        updated = 0
        from_cache = 0
        rows_written = 0

        for ym in selected_months:
            m_dates = dates_by_month[ym]
            sig = _month_sig(store, m_dates)
            merged_dates.update(m_dates)

            if incremental and prev_sigs.get(ym) == sig:
                skipped += 1
                continue

            raw_month = _try_load_from_desktop_cache(desktop_conn, idx.root_path, ym, sig)
            if raw_month is not None:
                from_cache += 1
            else:
                print(f"  Parsing {ym} ({len(m_dates)} trading days)...")
                raw_month = _LeanV31MonthCache._build_slim_month(store, m_dates)

            per_sym_days: Dict[str, List[Tuple[str, tuple]]] = {}
            for d in sorted(raw_month.keys()):
                dmap = raw_month[d]
                for sym, tup in dmap.items():
                    if allowed_syms is not None and sym not in allowed_syms:
                        continue
                    merged_syms.add(sym)
                    per_sym_days.setdefault(sym, []).append((d, tup))

            del raw_month

            mob_conn.execute("DELETE FROM month_blobs WHERE ym = ?", (ym,))
            batch_rows = [
                (ym, sym, sqlite3.Binary(_encode_symbol_month_blob(entries)))
                for sym, entries in per_sym_days.items()
            ]
            mob_conn.executemany(
                "INSERT INTO month_blobs (ym, sym, payload) VALUES (?, ?, ?)",
                batch_rows,
            )
            mob_conn.commit()
            rows_written += len(batch_rows)
            new_sigs[ym] = sig
            updated += 1
            per_sym_days.clear()
            batch_rows.clear()
            _trim_heap()

        final_months = sorted({r[0] for r in mob_conn.execute("SELECT DISTINCT ym FROM month_blobs").fetchall()})
        final_months_set = set(final_months)
        final_dates = sorted(d for d in merged_dates if len(d) >= 7 and d[:7] in final_months_set)
        months_list = [{"key": ym, "label": _month_label(ym)} for ym in final_months]
        known_sym_map = {str(s["symbol"]): dict(s) for s in (idx.symbols or [])}
        symbols_objs = [_classify_sym(sym, known_sym_map) for sym in sorted(merged_syms)]
        symbols_objs.sort(key=_symbol_sort_key)

        meta_entries = {
            "schema_version": SCHEMA_VERSION,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "scope": scope,
            "bhav_source": idx.root_path,
            "from_month": final_months[0] if final_months else "",
            "to_month": final_months[-1] if final_months else "",
            "total_files": str(len(final_dates)),
            "months_json": json.dumps(months_list, separators=(",", ":")),
            "dates_json": json.dumps(final_dates, separators=(",", ":")),
            "symbols_json": json.dumps(symbols_objs, separators=(",", ":")),
            "month_sigs_json": json.dumps(new_sigs, separators=(",", ":")),
        }
        mob_conn.executemany(
            """
            INSERT INTO meta_info (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            list(meta_entries.items()),
        )
        mob_conn.commit()

        # Compact DB when months were overwritten so sdcard file stays tight
        if updated > 0:
            mob_conn.execute("VACUUM;")
            mob_conn.commit()

        size_mb = os.path.getsize(out_abs) / (1024 * 1024)
        return {
            "out_db": out_abs,
            "size_mb": round(size_mb, 2),
            "months_total": len(final_months),
            "dates_total": len(final_dates),
            "symbols_total": len(symbols_objs),
            "months_updated": updated,
            "months_skipped": skipped,
            "months_from_desktop_cache": from_cache,
            "rows_written": rows_written,
            "from_month": meta_entries["from_month"],
            "to_month": meta_entries["to_month"],
        }
    finally:
        if desktop_conn is not None:
            desktop_conn.close()
        mob_conn.close()


def push_to_sdcard(local_db: str, sdcard_path: str) -> None:
    parent = os.path.dirname(sdcard_path)
    subprocess.run(["adb", "shell", "mkdir", "-p", parent], check=True)
    subprocess.run(["adb", "push", local_db, sdcard_path], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build/update offline SQLite DB for Straddle Lab Android app")
    parser.add_argument("--bhav-dir", default="nse_fo_bhavcopy", help="Source Bhavcopy directory (default: nse_fo_bhavcopy)")
    parser.add_argument("--out", default=DEFAULT_OUTPUT_DB, help=f"Output SQLite file (default: {DEFAULT_OUTPUT_DB})")
    parser.add_argument("--desktop-cache", default=DEFAULT_CACHE_DB, help="Optional desktop SQLite cache for fast read-only extraction")
    parser.add_argument("--scope", choices=["all", "nifty50"], default="all", help="Symbols to bundle: all F&O or NIFTY 50 + Indices")
    parser.add_argument("--from-month", default=None, help="Optional start month YYYY-MM")
    parser.add_argument("--to-month", default=None, help="Optional end month YYYY-MM")
    parser.add_argument("--rebuild", action="store_true", help="Rebuild from scratch instead of incremental update")
    parser.add_argument("--bundle-apk", action="store_true", help="Also copy updated DB into android/app/src/main/assets/mobile_straddle.sqlite")
    parser.add_argument("--adb-push", action="store_true", help="Automatically adb push the resulting DB to Android /sdcard")
    parser.add_argument("--sdcard-path", default=DEFAULT_SDCARD_TARGET, help=f"Destination path on Android sdcard (default: {DEFAULT_SDCARD_TARGET})")
    args = parser.parse_args()

    print(f"Preprocessing mobile SQLite DB from: {args.bhav_dir}")
    stats = build_mobile_db(
        args.bhav_dir,
        args.out,
        desktop_cache_db=args.desktop_cache,
        scope=args.scope,
        from_month=args.from_month,
        to_month=args.to_month,
        incremental=not args.rebuild,
    )
    print(
        f"[OK] {stats['out_db']} ({stats['size_mb']} MB)\n"
        f"     Coverage: {stats['from_month']} to {stats['to_month']} ({stats['months_total']} months, "
        f"{stats['dates_total']} days, {stats['symbols_total']} symbols)\n"
        f"     Incremental stats: {stats['months_updated']} updated ({stats['months_from_desktop_cache']} from desktop cache), "
        f"{stats['months_skipped']} unchanged skipped"
    )
    if args.bundle_apk:
        import shutil
        assets_dst = os.path.join(SCRIPT_DIR, "app", "src", "main", "assets", "mobile_straddle.sqlite")
        os.makedirs(os.path.dirname(assets_dst), exist_ok=True)
        shutil.copy2(stats["out_db"], assets_dst)
        print(f"[OK] Bundled into APK assets: {assets_dst}")
    if args.adb_push:
        print(f"Pushing to {args.sdcard_path}...")
        push_to_sdcard(stats["out_db"], args.sdcard_path)
        print("[OK] Pushed to Android sdcard.")
    else:
        print(f"\nPush to phone via:\n  adb push \"{stats['out_db']}\" \"{args.sdcard_path}\"")


if __name__ == "__main__":
    main()
