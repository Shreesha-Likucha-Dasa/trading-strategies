"""Persistent SQLite cache for parsed NSE Bhavcopy days, folder indexes, and backtest results."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import pickle
import sqlite3
import threading
import time
import zlib
from typing import Any, Dict, Iterator, Optional


DEFAULT_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache")
DEFAULT_CACHE_DB = os.path.join(DEFAULT_CACHE_DIR, "straddle_cache.sqlite")


def compute_dir_signature(files_by_date: Dict[str, str]) -> str:
    """Return a deterministic SHA-256 signature of all bhavcopy file paths, mtimes, and sizes."""
    hasher = hashlib.sha256()
    for dt in sorted(files_by_date.keys()):
        path = os.path.abspath(files_by_date[dt])
        try:
            st = os.stat(path)
            entry = f"{dt}|{path}|{st.st_mtime_ns}|{st.st_size}\n"
        except OSError:
            entry = f"{dt}|{path}|missing\n"
        hasher.update(entry.encode("utf-8"))
    return hasher.hexdigest()


class PersistentCache:
    """Thread-safe, process-safe SQLite disk cache with zlib compression."""

    def __init__(self, db_path: str = DEFAULT_CACHE_DB):
        self.db_path = os.path.abspath(db_path)
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._db() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS cached_days (
                    source_path TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    size INTEGER NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cached_indexes (
                    root_path TEXT PRIMARY KEY,
                    dir_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cached_backtests (
                    cache_key TEXT PRIMARY KEY,
                    root_path TEXT NOT NULL,
                    dir_sig TEXT NOT NULL,
                    payload BLOB NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cached_daily_vol (
                    source_path TEXT PRIMARY KEY,
                    trade_date TEXT NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    size INTEGER NOT NULL,
                    payload BLOB NOT NULL
                );
                """
            )

    def get_index(self, root_path: str, dir_sig: str) -> Optional[Any]:
        norm = os.path.abspath(root_path)
        with self._db() as conn:
            row = conn.execute(
                "SELECT dir_sig, payload FROM cached_indexes WHERE root_path = ?",
                (norm,),
            ).fetchone()
        if not row or row[0] != dir_sig:
            return None
        try:
            return pickle.loads(zlib.decompress(row[1]))
        except Exception:
            return None

    def put_index(self, root_path: str, dir_sig: str, index_obj: Any) -> None:
        norm = os.path.abspath(root_path)
        blob = zlib.compress(pickle.dumps(index_obj, protocol=pickle.HIGHEST_PROTOCOL), level=1)
        with self._db() as conn:
            conn.execute(
                """
                INSERT INTO cached_indexes (root_path, dir_sig, payload)
                VALUES (?, ?, ?)
                ON CONFLICT(root_path) DO UPDATE SET
                    dir_sig = excluded.dir_sig,
                    payload = excluded.payload
                """,
                (norm, dir_sig, blob),
            )

    def is_day_cached(self, filepath: str) -> bool:
        norm = os.path.abspath(filepath)
        try:
            st = os.stat(norm)
        except OSError:
            return False
        with self._db() as conn:
            row = conn.execute(
                "SELECT mtime_ns, size FROM cached_days WHERE source_path = ?",
                (norm,),
            ).fetchone()
        return bool(row and row[0] == st.st_mtime_ns and row[1] == st.st_size)

    def get_day(self, filepath: str) -> Optional[Dict[str, Any]]:
        norm = os.path.abspath(filepath)
        try:
            st = os.stat(norm)
        except OSError:
            return None
        with self._db() as conn:
            row = conn.execute(
                "SELECT mtime_ns, size, payload FROM cached_days WHERE source_path = ?",
                (norm,),
            ).fetchone()
        if not row or row[0] != st.st_mtime_ns or row[1] != st.st_size:
            return None
        try:
            return pickle.loads(zlib.decompress(row[2]))
        except Exception:
            return None

    def put_day(self, filepath: str, trade_date: str, day_data: Dict[str, Any]) -> None:
        norm = os.path.abspath(filepath)
        try:
            st = os.stat(norm)
        except OSError:
            return
        blob = zlib.compress(pickle.dumps(day_data, protocol=pickle.HIGHEST_PROTOCOL), level=1)
        with self._db() as conn:
            conn.execute(
                """
                INSERT INTO cached_days (source_path, trade_date, mtime_ns, size, payload)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_path) DO UPDATE SET
                    trade_date = excluded.trade_date,
                    mtime_ns = excluded.mtime_ns,
                    size = excluded.size,
                    payload = excluded.payload
                """,
                (norm, trade_date, st.st_mtime_ns, st.st_size, blob),
            )

    def get_backtest(self, cache_key: str, dir_sig: str) -> Optional[Dict[str, Any]]:
        with self._db() as conn:
            row = conn.execute(
                "SELECT dir_sig, payload FROM cached_backtests WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        if not row or row[0] != dir_sig:
            return None
        try:
            return json.loads(zlib.decompress(row[1]).decode("utf-8"))
        except Exception:
            return None

    def put_backtest(self, cache_key: str, root_path: str, dir_sig: str, result: Dict[str, Any]) -> None:
        norm = os.path.abspath(root_path)
        blob = zlib.compress(json.dumps(result).encode("utf-8"), level=1)
        with self._db() as conn:
            conn.execute(
                """
                INSERT INTO cached_backtests (cache_key, root_path, dir_sig, payload, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    root_path = excluded.root_path,
                    dir_sig = excluded.dir_sig,
                    payload = excluded.payload,
                    created_at = excluded.created_at
                """,
                (cache_key, norm, dir_sig, blob, time.time()),
            )

    def get_daily_vol(self, filepath: str) -> Optional[Dict[str, Any]]:
        norm = os.path.abspath(filepath)
        try:
            st = os.stat(norm)
        except OSError:
            return None
        with self._db() as conn:
            row = conn.execute(
                "SELECT mtime_ns, size, payload FROM cached_daily_vol WHERE source_path = ?",
                (norm,),
            ).fetchone()
        if not row or row[0] != st.st_mtime_ns or row[1] != st.st_size:
            return None
        try:
            return pickle.loads(zlib.decompress(row[2]))
        except Exception:
            return None

    def put_daily_vol(self, filepath: str, trade_date: str, vol_map: Dict[str, Any]) -> None:
        norm = os.path.abspath(filepath)
        try:
            st = os.stat(norm)
        except OSError:
            return
        blob = zlib.compress(pickle.dumps(vol_map, protocol=pickle.HIGHEST_PROTOCOL), level=1)
        with self._db() as conn:
            conn.execute(
                """
                INSERT INTO cached_daily_vol (source_path, trade_date, mtime_ns, size, payload)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source_path) DO UPDATE SET
                    trade_date = excluded.trade_date,
                    mtime_ns = excluded.mtime_ns,
                    size = excluded.size,
                    payload = excluded.payload
                """,
                (norm, trade_date, st.st_mtime_ns, st.st_size, blob),
            )

    def stats(self) -> Dict[str, int]:
        with self._db() as conn:
            days = conn.execute("SELECT COUNT(*) FROM cached_days").fetchone()[0]
            backtests = conn.execute("SELECT COUNT(*) FROM cached_backtests").fetchone()[0]
        return {"cached_days": int(days), "cached_backtests": int(backtests)}


def make_backtest_cache_key(root_path: str, dir_sig: str, params: Dict[str, Any]) -> str:
    canonical = json.dumps(
        {
            "root_path": os.path.abspath(root_path),
            "dir_sig": dir_sig,
            "scope": params.get("scope", "single"),
            "symbol": params.get("symbol", ""),
            "from_month": params.get("from_month", ""),
            "to_month": params.get("to_month", ""),
            "entry_day": int(params.get("entry_day") or 1),
            "entry_date": params.get("entry_date") or None,
            "lots": int(params.get("lots") or 1),
            "sl_mult": float(params.get("sl_mult") or 0.5),
            "sl_mode": params.get("sl_mode") or "per_leg",
        },
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
