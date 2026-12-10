"""Remap laptop absolute paths and file mtime signatures in the phone's SQLite cache copy.

Runs on the Android phone inside /data/local/tmp/trading-strategies so app_v3_1.py
and signal_app.py get immediate cache hits without re-parsing 1,344+ Bhavcopy zips.
"""

from __future__ import annotations

import hashlib
import os
import pickle
import sqlite3
import sys
import zlib

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)

from bhavcopy_loader import BhavcopyIndex, _extract_date_from_filename
from cache_store import compute_dir_signature


def _scan_files_by_date(bhav_dir: str) -> dict[str, str]:
    files_by_date: dict[str, str] = {}
    for dirpath, _, filenames in os.walk(bhav_dir, followlinks=True):
        for fname in sorted(filenames):
            lower = fname.lower()
            if not (lower.endswith(".zip") or lower.endswith(".csv")):
                continue
            dt = _extract_date_from_filename(fname)
            if dt:
                files_by_date.setdefault(dt, os.path.join(dirpath, fname))
    return files_by_date


def _month_sig_for_dates(files_by_date: dict[str, str], m_dates: list[str]) -> str:
    h = hashlib.sha256()
    for d in m_dates:
        p = files_by_date.get(d, "")
        try:
            st = os.stat(p)
            h.update(f"{d}|{st.st_mtime_ns}|{st.st_size}\n".encode("utf-8"))
        except OSError:
            h.update(f"{d}|missing\n".encode("utf-8"))
    return h.hexdigest()


def main() -> None:
    bhav_dir = os.path.join(PROJECT_DIR, "nse_fo_bhavcopy")
    db_path = os.path.join(PROJECT_DIR, ".cache", "straddle_cache.sqlite")
    if not os.path.isfile(db_path):
        print("No cache DB found at", db_path)
        return

    files_by_date = _scan_files_by_date(bhav_dir)
    if not files_by_date:
        print("No Bhavcopy files found at", bhav_dir)
        return

    new_dir_sig = compute_dir_signature(files_by_date)
    old_prefix = "/home/shreesha/Downloads/projects/trading-strategies"
    new_prefix = PROJECT_DIR

    conn = sqlite3.connect(db_path, timeout=60.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")

    # 1. Remap cached_days source_path and update mtime_ns to match extracted files on phone
    rows = conn.execute("SELECT source_path, trade_date FROM cached_days").fetchall()
    updated_days = 0
    for old_sp, td in rows:
        new_sp = old_sp.replace(old_prefix, new_prefix) if old_sp.startswith(old_prefix) else old_sp
        if not os.path.isfile(new_sp) and td in files_by_date:
            new_sp = files_by_date[td]
        if os.path.isfile(new_sp):
            st = os.stat(new_sp)
            conn.execute(
                "UPDATE cached_days SET source_path = ?, mtime_ns = ?, size = ? WHERE source_path = ?",
                (new_sp, st.st_mtime_ns, st.st_size, old_sp),
            )
            updated_days += 1
    print(f"Remapped cached_days: {updated_days}")

    # 2. Update cached_indexes
    idx_rows = conn.execute("SELECT root_path, payload FROM cached_indexes").fetchall()
    for old_rp, payload in idx_rows:
        try:
            idx_obj: BhavcopyIndex = pickle.loads(zlib.decompress(payload))
            idx_obj.root_path = bhav_dir
            idx_obj.files_by_date = files_by_date
            idx_obj.dir_sig = new_dir_sig
            new_blob = zlib.compress(pickle.dumps(idx_obj, protocol=pickle.HIGHEST_PROTOCOL), level=1)
            conn.execute("DELETE FROM cached_indexes WHERE root_path = ?", (old_rp,))
            conn.execute(
                "INSERT OR REPLACE INTO cached_indexes (root_path, dir_sig, payload) VALUES (?, ?, ?)",
                (bhav_dir, new_dir_sig, new_blob),
            )
            print("Remapped cached_indexes ->", bhav_dir)
        except Exception as exc:
            print("Skip cached_indexes:", exc)

    # 3. Remap cached_v31_months and cached_v31_sub_months keys + month_sig
    dates_by_ym: dict[str, list[str]] = {}
    for d in sorted(files_by_date):
        dates_by_ym.setdefault(d[:7], []).append(d)
    sig_by_ym = {ym: _month_sig_for_dates(files_by_date, ds) for ym, ds in dates_by_ym.items()}

    for table in ("cached_v31_months", "cached_v31_sub_months"):
        try:
            mrows = conn.execute(f"SELECT cache_key FROM {table}").fetchall()
        except sqlite3.OperationalError:
            continue
        cnt = 0
        for (ck,) in mrows:
            new_ck = ck.replace(old_prefix, new_prefix)
            ym = new_ck.rsplit("|", 1)[-1]
            new_sig = sig_by_ym.get(ym)
            if new_sig:
                conn.execute(
                    f"UPDATE {table} SET cache_key = ?, month_sig = ? WHERE cache_key = ?",
                    (new_ck, new_sig, ck),
                )
                cnt += 1
        print(f"Remapped {table}: {cnt}")

    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    conn.close()
    print("Phone cache remap complete.")


if __name__ == "__main__":
    main()
