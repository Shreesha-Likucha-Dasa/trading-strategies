"""Standalone Bhavcopy Feature Store & Bounded Slim-Month Cache for signal_app.py.

Uses .cache/signal_cache.sqlite strictly separately from V3.1's .cache/straddle_cache.sqlite.
May read-only seed pre-parsed day objects from .cache/straddle_cache.sqlite if present so
initial multi-year startup avoids re-parsing 1,400+ raw Bhavcopy zips.
"""

from __future__ import annotations

from collections import OrderedDict
import ctypes
from datetime import datetime
import gc
import math
import os
import pickle
import sqlite3
import threading
import zlib
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

from backtester import pick_monthly_expiry
from bhavcopy_loader import (
    BhavcopyIndex,
    BhavcopyStore,
    DaySymbolData,
    NIFTY_50_STOCKS,
    derive_legacy_lot_sizes_from_file,
)
from cache_store import PersistentCache
from iv_metrics import implied_volatility


BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIGNAL_CACHE_DB = os.path.join(BASE_DIR, ".cache", "signal_cache.sqlite")
V31_READONLY_DB = os.path.join(BASE_DIR, ".cache", "straddle_cache.sqlite")

_MONTH_ABBR = {
    "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04", "MAY": "05", "JUN": "06",
    "JUL": "07", "AUG": "08", "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12",
}


def trim_heap() -> None:
    """Release freed Python memory back to OS."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def fast_norm_date(raw_dt: str) -> str:
    s = str(raw_dt or "").strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    parts = s.split("-")
    if len(parts) == 3 and len(parts[2]) == 4:
        mon = _MONTH_ABBR.get(parts[1].upper())
        if mon:
            return f"{parts[2]}-{mon}-{parts[0].zfill(2)}"
    return s


def select_atm_clean(opts: Dict[Tuple[float, str], Any], spot: float) -> Optional[Tuple[float, Any, Any]]:
    """Fast ATM strike picker matching backtester_v3_1."""
    if spot <= 0 or not opts:
        return None
    calls = {}
    puts = {}
    for (k, tp), row in opts.items():
        if tp == "CE":
            calls[k] = row
        elif tp == "PE":
            puts[k] = row
    common = sorted(k for k in calls if k in puts)
    if not common:
        return None
    best_k = min(common, key=lambda k: abs(k - spot))
    return best_k, calls[best_k], puts[best_k]


def pick_long_target_expiry(trade_date: str, expiries: List[str], min_dte: int = 15, max_dte: int = 45) -> Optional[str]:
    """Select monthly expiry with 20-35 DTE preference (auto-roll next month when < 15 DTE)."""
    norm_exps = sorted({fast_norm_date(e) for e in expiries if fast_norm_date(e) > trade_date})
    if not norm_exps:
        return None
    d_cur = datetime.strptime(trade_date, "%Y-%m-%d").date()
    scored = []
    for e in norm_exps:
        try:
            dte = (datetime.strptime(e, "%Y-%m-%d").date() - d_cur).days
        except ValueError:
            continue
        if dte >= 1:
            scored.append((e, dte))
    if not scored:
        return None

    # Keep only monthly-style expiries (last expiry per YYYY-MM)
    last_per_ym: Dict[str, Tuple[str, int]] = {}
    for e, dte in scored:
        last_per_ym[e[:7]] = (e, dte)
    monthly = sorted(last_per_ym.values(), key=lambda x: x[0])

    # Exact 20-35 DTE window preferred
    ideal = [x for x in monthly if 20 <= x[1] <= 35]
    if ideal:
        return ideal[0][0]
    # Next >= min_dte (15+) up to 50 DTE
    valid = [x for x in monthly if min_dte <= x[1] <= max_dte]
    if valid:
        return valid[0][0]
    above_min = [x for x in monthly if x[1] >= min_dte]
    if above_min:
        return above_min[0][0]
    return monthly[-1][0]


def pick_short_target_expiry(trade_date: str, expiries: List[str]) -> Optional[str]:
    """Select optimal short-straddle monthly expiry (7-20 DTE preferred, >= 5 DTE minimum)."""
    norm_exps = sorted({fast_norm_date(e) for e in expiries if fast_norm_date(e) >= trade_date})
    if not norm_exps:
        return None
    d_cur = datetime.strptime(trade_date, "%Y-%m-%d").date()
    last_per_ym: Dict[str, Tuple[str, int]] = {}
    for e in norm_exps:
        try:
            dte = (datetime.strptime(e, "%Y-%m-%d").date() - d_cur).days
        except ValueError:
            continue
        if dte >= 1:
            last_per_ym[e[:7]] = (e, dte)
    monthly = sorted(last_per_ym.values(), key=lambda x: x[0])
    if not monthly:
        return None
    ideal = [x for x in monthly if 7 <= x[1] <= 20]
    if ideal:
        return ideal[0][0]
    valid = [x for x in monthly if x[1] >= 5]
    if valid:
        return valid[0][0]
    return monthly[0][0]


class _SlimOptDay:
    """Lightweight per-day container matching DaySymbolData interface for fast simulation."""

    __slots__ = ("underlying_close", "lot_size", "options_by_expiry")

    def __init__(self, underlying_close: float, lot_size: int, options_by_expiry: Dict[str, dict]):
        self.underlying_close = underlying_close
        self.lot_size = lot_size
        self.options_by_expiry = options_by_expiry


class SignalDataStore:
    """Thread-safe Bhavcopy store + causal feature panel + slim month LRU in signal_cache.sqlite."""

    def __init__(self, bhav_dir: str, cache_db_path: str = SIGNAL_CACHE_DB) -> None:
        self.cache = PersistentCache(cache_db_path)
        self.store = BhavcopyStore(bhav_dir, cache=self.cache, max_days_in_ram=1)
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_extra_tables()
        self._panel_cache: Optional[pd.DataFrame] = None
        self._panel_sig: str = ""
        self._month_lru: OrderedDict[str, Dict[str, Dict[str, _SlimOptDay]]] = OrderedDict()
        self._month_lru_sig: str = ""

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            os.makedirs(os.path.dirname(self.cache.db_path), exist_ok=True)
            self._conn = sqlite3.connect(self.cache.db_path, timeout=30.0, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
        return self._conn

    def _init_extra_tables(self) -> None:
        with self._lock:
            c = self._get_conn()
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS signal_daily_raw (
                    cache_key TEXT PRIMARY KEY,
                    file_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS signal_panel_cache (
                    cache_key TEXT PRIMARY KEY,
                    dir_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS signal_slim_months (
                    cache_key TEXT PRIMARY KEY,
                    month_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS signal_eval_cache (
                    cache_key TEXT PRIMARY KEY,
                    dir_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS live_research_cache (
                    cache_key TEXT PRIMARY KEY,
                    fetched_at REAL NOT NULL,
                    payload TEXT NOT NULL
                );
                """
            )
            c.commit()

    def refresh_if_needed(self) -> BhavcopyIndex:
        old_sig = self.store.index.dir_sig if self.store.index else ""
        idx = self.store.scan()
        if idx.dir_sig != old_sig:
            with self._lock:
                self._panel_cache = None
                self._panel_sig = ""
                self._month_lru.clear()
                self._month_lru_sig = ""
        return idx

    def set_path(self, new_path: str) -> BhavcopyIndex:
        resolved = new_path.strip()
        if not os.path.isabs(resolved):
            resolved = os.path.abspath(os.path.join(BASE_DIR, resolved))
        new_store = BhavcopyStore(resolved, cache=self.cache, max_days_in_ram=1)
        with self._lock:
            self.store = new_store
            self._panel_cache = None
            self._panel_sig = ""
            self._month_lru.clear()
            self._month_lru_sig = ""
        trim_heap()
        return self.store.index

    @staticmethod
    def _file_sig(filepath: str) -> str:
        try:
            st = os.stat(filepath)
            return f"{st.st_mtime_ns}|{st.st_size}"
        except OSError:
            return "missing"

    @staticmethod
    def _month_sig(idx: BhavcopyIndex, m_dates: List[str]) -> str:
        parts = []
        for dt in m_dates:
            fp = idx.files_by_date.get(dt, "")
            parts.append(f"{dt}:{SignalDataStore._file_sig(fp)}")
        return "|".join(parts)

    def _open_v31_readonly(self) -> Optional[sqlite3.Connection]:
        if os.path.isfile(V31_READONLY_DB):
            try:
                return sqlite3.connect(f"file:{V31_READONLY_DB}?mode=ro", uri=True)
            except Exception:
                return None
        return None

    def get_month_days(self, ym: str) -> Dict[str, Dict[str, _SlimOptDay]]:
        """Load slim OHLC month data into a bounded 8-month RAM LRU cache."""
        idx = self.store.index
        if not idx:
            return {}
        if self._month_lru_sig != idx.dir_sig:
            with self._lock:
                self._month_lru.clear()
                self._month_lru_sig = idx.dir_sig
        with self._lock:
            hit = self._month_lru.get(ym)
            if hit is not None:
                self._month_lru.move_to_end(ym)
                return hit

        m_dates = sorted(d for d in idx.files_by_date if d[:7] == ym)
        if not m_dates:
            return {}
        msig = self._month_sig(idx, m_dates)
        skey = f"slim_v1|{idx.root_path}|{ym}"

        raw_month: Optional[Dict[str, Dict[str, tuple]]] = None
        with self._lock:
            row = self._get_conn().execute(
                "SELECT month_sig, payload FROM signal_slim_months WHERE cache_key = ?",
                (skey,),
            ).fetchone()
        if row and row[0] == msig:
            try:
                raw_month = pickle.loads(zlib.decompress(row[1]))
            except Exception:
                raw_month = None

        # Fast read-only import from V3.1 cache if present (without writing anything to V3.1 DB)
        if raw_month is None:
            ro = self._open_v31_readonly()
            if ro is not None:
                try:
                    vrow = ro.execute(
                        "SELECT payload FROM cached_v31_months WHERE cache_key = ?",
                        (f"v31m3|{idx.root_path}|{ym}",),
                    ).fetchone()
                    if vrow:
                        raw_month = pickle.loads(zlib.decompress(vrow[0]))
                except Exception:
                    raw_month = None
                finally:
                    ro.close()

        if raw_month is None:
            raw_month = {}
            for d in m_dates:
                dm = self.store.get_day_loaded(d)
                legacy_lots = None
                if dm and not any(sd.lot_size > 1 for sd in dm.values()):
                    fp = idx.files_by_date.get(d)
                    if fp:
                        legacy_lots = derive_legacy_lot_sizes_from_file(fp)
                d_slim: Dict[str, tuple] = {}
                for sym, sd in dm.items():
                    if not sd.options_by_expiry:
                        continue
                    eff_lot = legacy_lots.get(sym, sd.lot_size) if legacy_lots else sd.lot_size
                    keep_exps: Dict[str, dict] = {}
                    norm_exps: Dict[str, dict] = {}
                    for raw_e, opts in sd.options_by_expiry.items():
                        ne = fast_norm_date(raw_e)
                        if ne >= d:
                            norm_exps[ne] = opts
                    last_per_ym: Dict[str, str] = {}
                    for e in sorted(norm_exps):
                        last_per_ym[e[:7]] = e
                    for e in last_per_ym.values():
                        opts = norm_exps[e]
                        keep_exps[e] = {
                            k: (r.open, r.high, r.low, r.close, eff_lot if eff_lot > 1 else r.lot_size)
                            for k, r in opts.items()
                        }
                    if keep_exps:
                        d_slim[sym] = (sd.underlying_close, eff_lot, keep_exps)
                raw_month[d] = d_slim
                self.store._day_cache.clear()

            comp = zlib.compress(pickle.dumps(raw_month, protocol=pickle.HIGHEST_PROTOCOL), level=1)
            with self._lock:
                c = self._get_conn()
                c.execute(
                    """
                    INSERT INTO signal_slim_months (cache_key, month_sig, payload)
                    VALUES (?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET month_sig = excluded.month_sig, payload = excluded.payload
                    """,
                    (skey, msig, comp),
                )
                c.commit()

        wrapped: Dict[str, Dict[str, _SlimOptDay]] = {
            d: {sym: _SlimOptDay(tup[0], tup[1], tup[2]) for sym, tup in dmap.items()}
            for d, dmap in raw_month.items()
        }
        del raw_month

        with self._lock:
            self._month_lru[ym] = wrapped
            self._month_lru.move_to_end(ym)
            while len(self._month_lru) > 6:
                self._month_lru.popitem(last=False)
        return wrapped

    def get_slim_day(self, dt: str, sym: str) -> Optional[_SlimOptDay]:
        return self.get_month_days(dt[:7]).get(dt, {}).get(sym)

    @staticmethod
    def _extract_day_summary(
        dt: str,
        day_map: Dict[str, DaySymbolData],
        all_dates: List[str],
        date_to_idx: Dict[str, int],
        lot_overrides: Optional[Dict[str, int]] = None,
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        d_cur = datetime.strptime(dt, "%Y-%m-%d").date()
        cur_idx = date_to_idx.get(dt, 0)

        for sym, sd in day_map.items():
            spot = float(sd.underlying_close or 0.0)
            if spot <= 0 or not sd.options_by_expiry:
                continue

            norm_exps: Dict[str, Dict[Tuple[float, str], Any]] = {}
            for raw_e, opts in sd.options_by_expiry.items():
                ne = fast_norm_date(raw_e)
                if ne > dt:
                    norm_exps[ne] = opts
            if not norm_exps:
                continue

            exp_keys = list(norm_exps.keys())
            long_exp = pick_long_target_expiry(dt, exp_keys, min_dte=15, max_dte=45)
            short_exp = pick_short_target_expiry(dt, exp_keys)
            if not long_exp and not short_exp:
                continue

            l_exp = long_exp or short_exp
            s_exp = short_exp or long_exp

            def _calc_leg_snap(exp_str: str) -> Optional[Dict[str, Any]]:
                opts = norm_exps.get(exp_str)
                if not opts:
                    return None
                pick = select_atm_clean(opts, spot)
                if not pick:
                    return None
                atm_k, ce_r, pe_r = pick
                ce_c = float(ce_r.close or 0.0)
                pe_c = float(pe_r.close or 0.0)
                ce_o = float(ce_r.open or 0.0)
                pe_o = float(pe_r.open or 0.0)
                if ce_c <= 0 or pe_c <= 0:
                    return None
                cal_dte = max(1, (datetime.strptime(exp_str, "%Y-%m-%d").date() - d_cur).days)
                if exp_str in date_to_idx:
                    td_dte = max(1, date_to_idx[exp_str] - cur_idx)
                else:
                    td_dte = max(1, int(round(cal_dte * 5.0 / 7.0)))
                t_yrs = cal_dte / 365.0
                iv_ce = implied_volatility(ce_c, spot, atm_k, t_yrs, "CE")
                iv_pe = implied_volatility(pe_c, spot, atm_k, t_yrs, "PE")
                ivs = [v for v in (iv_ce, iv_pe) if v is not None]
                atm_iv = round(sum(ivs) / len(ivs), 2) if ivs else np.nan
                ce_vol = int(getattr(ce_r, "volume", 0) or 0)
                pe_vol = int(getattr(pe_r, "volume", 0) or 0)
                lot_sz = int(getattr(ce_r, "lot_size", 0) or sd.lot_size or 1)
                if lot_sz <= 1 and lot_overrides and sym in lot_overrides:
                    lot_sz = int(lot_overrides[sym])
                return {
                    "exp": exp_str,
                    "cal_dte": cal_dte,
                    "td_dte": td_dte,
                    "atm": float(atm_k),
                    "ce_c": ce_c,
                    "pe_c": pe_c,
                    "ce_o": ce_o,
                    "pe_o": pe_o,
                    "strad_pct": (ce_c + pe_c) / spot * 100.0,
                    "imb": (ce_c - pe_c) / max(ce_c + pe_c, 1e-6),
                    "atm_iv": atm_iv,
                    "iv_skew": (iv_pe - iv_ce) if (iv_pe is not None and iv_ce is not None) else np.nan,
                    "min_vol": min(ce_vol, pe_vol),
                    "tot_vol": ce_vol + pe_vol,
                    "lot_size": max(1, lot_sz),
                }

            l_snap = _calc_leg_snap(l_exp)
            if l_snap is None:
                continue
            s_snap = l_snap if s_exp == l_exp else (_calc_leg_snap(s_exp) or l_snap)

            # Total daily option volume across front/next expiries for liquidity ranking
            sym_tot_opt_vol = 0
            for opts in norm_exps.values():
                for r in opts.values():
                    sym_tot_opt_vol += int(getattr(r, "volume", 0) or 0)

            lot_sz = max(l_snap["lot_size"], s_snap["lot_size"])
            if lot_sz <= 1 and lot_overrides and sym in lot_overrides:
                lot_sz = int(lot_overrides[sym])

            rows.append({
                "date": dt,
                "month": dt[:7],
                "symbol": sym,
                "is_index": int(sym in {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}),
                "is_nifty50": int(sym in NIFTY_50_STOCKS),
                "spot": spot,
                "lot_size": max(1, lot_sz),
                "long_exp": l_snap["exp"],
                "long_cal_dte": l_snap["cal_dte"],
                "long_td_dte": l_snap["td_dte"],
                "long_atm": l_snap["atm"],
                "long_ce_c": l_snap["ce_c"],
                "long_pe_c": l_snap["pe_c"],
                "long_ce_o": l_snap["ce_o"],
                "long_pe_o": l_snap["pe_o"],
                "long_strad_pct": l_snap["strad_pct"],
                "long_imb": l_snap["imb"],
                "long_iv": l_snap["atm_iv"],
                "long_iv_skew": l_snap["iv_skew"],
                "long_min_vol": l_snap["min_vol"],
                "long_atm_vol": l_snap["tot_vol"],
                "long_turnover_cr": ((l_snap["ce_c"] + l_snap["pe_c"]) * 0.5 * l_snap["tot_vol"] * max(1, lot_sz)) / 1e7,
                "short_exp": s_snap["exp"],
                "short_cal_dte": s_snap["cal_dte"],
                "short_td_dte": s_snap["td_dte"],
                "short_atm": s_snap["atm"],
                "short_ce_c": s_snap["ce_c"],
                "short_pe_c": s_snap["pe_c"],
                "short_ce_o": s_snap["ce_o"],
                "short_pe_o": s_snap["pe_o"],
                "short_strad_pct": s_snap["strad_pct"],
                "short_imb": s_snap["imb"],
                "short_iv": s_snap["atm_iv"],
                "short_min_vol": s_snap["min_vol"],
                "short_atm_vol": s_snap["tot_vol"],
                "sym_opt_vol": sym_tot_opt_vol,
            })
        return rows

    def get_panel(self, progress_callback: Optional[Callable[[int, int, str], None]] = None) -> pd.DataFrame:
        """Build or load the full causal daily feature panel (2021-2026) in signal_cache.sqlite."""
        idx = self.refresh_if_needed()
        if not idx or not idx.files_by_date:
            return pd.DataFrame()

        if self._panel_cache is not None and self._panel_sig == idx.dir_sig:
            return self._panel_cache

        pkey = f"panel_flagship_v1|{idx.root_path}"
        with self._lock:
            prow = self._get_conn().execute(
                "SELECT dir_sig, payload FROM signal_panel_cache WHERE cache_key = ?",
                (pkey,),
            ).fetchone()
        if prow and prow[0] == idx.dir_sig:
            try:
                df = pickle.loads(zlib.decompress(prow[1]))
                self._panel_cache = df
                self._panel_sig = idx.dir_sig
                return df
            except Exception:
                pass

        all_dates = sorted(idx.files_by_date.keys())
        date_to_idx = {d: i for i, d in enumerate(all_dates)}
        cached_rows: Dict[str, List[Dict[str, Any]]] = {}
        missing_dates: List[str] = []

        with self._lock:
            conn = self._get_conn()
            for dt in all_dates:
                fp = idx.files_by_date[dt]
                fsig = self._file_sig(fp)
                dkey = f"sday_v1|{idx.root_path}|{dt}"
                r = conn.execute(
                    "SELECT file_sig, payload FROM signal_daily_raw WHERE cache_key = ?",
                    (dkey,),
                ).fetchone()
                if r and r[0] == fsig:
                    try:
                        cached_rows[dt] = pickle.loads(zlib.decompress(r[1]))
                        continue
                    except Exception:
                        pass
                missing_dates.append(dt)

        if missing_dates:
            ro_conn = self._open_v31_readonly()
            lot_by_ym_sym: Dict[Tuple[str, str], int] = {}
            loaded_lot_yms: Set[str] = set()
            to_insert: List[Tuple[str, str, bytes]] = []
            tot_m = len(missing_dates)
            for i_m, dt in enumerate(missing_dates):
                if progress_callback and (i_m % 40 == 0 or i_m == tot_m - 1):
                    progress_callback(int(5 + 65 * (i_m + 1) / max(1, tot_m)), 100, f"Indexing Bhavcopy features ({dt})...")
                fp = idx.files_by_date[dt]
                fsig = self._file_sig(fp)
                day_map = None
                if ro_conn is not None:
                    try:
                        r = ro_conn.execute("SELECT payload FROM cached_days WHERE trade_date = ?", (dt,)).fetchone()
                        if r:
                            day_map = pickle.loads(zlib.decompress(r[0]))
                    except Exception:
                        day_map = None
                if day_map is None:
                    day_map = self.store.get_day_loaded(dt)
                    self.store._day_cache.clear()

                lot_ov = None
                if day_map and not any(sd.lot_size > 1 for sd in day_map.values()):
                    ym = dt[:7]
                    if ro_conn is not None and ym not in loaded_lot_yms:
                        loaded_lot_yms.add(ym)
                        try:
                            b_row = ro_conn.execute(
                                "SELECT payload FROM cached_v31_months WHERE cache_key = ?",
                                (f"v31m3|{idx.root_path}|{ym}",),
                            ).fetchone()
                            if b_row:
                                raw_m = pickle.loads(zlib.decompress(b_row[0]))
                                for _, dmap in raw_m.items():
                                    for sym, tup in dmap.items():
                                        if tup[1] and tup[1] > 1:
                                            lot_by_ym_sym[(ym, sym)] = int(tup[1])
                                del raw_m
                        except Exception:
                            pass
                    lot_ov = {sym: lot_by_ym_sym[(ym, sym)] for (mk, sym) in lot_by_ym_sym if mk == ym}
                    if not lot_ov:
                        lot_ov = derive_legacy_lot_sizes_from_file(fp)

                d_rows = self._extract_day_summary(dt, day_map or {}, all_dates, date_to_idx, lot_overrides=lot_ov)
                cached_rows[dt] = d_rows
                to_insert.append((
                    f"sday_v1|{idx.root_path}|{dt}",
                    fsig,
                    zlib.compress(pickle.dumps(d_rows, protocol=pickle.HIGHEST_PROTOCOL), level=1),
                ))
                if len(to_insert) >= 150:
                    with self._lock:
                        c = self._get_conn()
                        c.executemany(
                            """
                            INSERT INTO signal_daily_raw (cache_key, file_sig, payload)
                            VALUES (?, ?, ?)
                            ON CONFLICT(cache_key) DO UPDATE SET file_sig = excluded.file_sig, payload = excluded.payload
                            """,
                            to_insert,
                        )
                        c.commit()
                    to_insert.clear()

            if ro_conn is not None:
                ro_conn.close()

            if to_insert:
                with self._lock:
                    c = self._get_conn()
                    c.executemany(
                        """
                        INSERT INTO signal_daily_raw (cache_key, file_sig, payload)
                        VALUES (?, ?, ?)
                        ON CONFLICT(cache_key) DO UPDATE SET file_sig = excluded.file_sig, payload = excluded.payload
                        """,
                        to_insert,
                    )
                    c.commit()

        if progress_callback:
            progress_callback(75, 100, "Computing causal volatility, compression, and hurdle features...")

        flat: List[Dict[str, Any]] = []
        for dt in all_dates:
            flat.extend(cached_rows.get(dt, ()))
        df = pd.DataFrame(flat)
        if not df.empty:
            df = compute_causal_signal_features(df)

        comp = zlib.compress(pickle.dumps(df, protocol=pickle.HIGHEST_PROTOCOL), level=1)
        with self._lock:
            c = self._get_conn()
            c.execute(
                """
                INSERT INTO signal_panel_cache (cache_key, dir_sig, payload)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET dir_sig = excluded.dir_sig, payload = excluded.payload
                """,
                (pkey, idx.dir_sig, comp),
            )
            c.commit()
        self._panel_cache = df
        self._panel_sig = idx.dir_sig
        trim_heap()
        return df


def compute_causal_signal_features(df: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly backward-looking daily volatility, compression, range, and hurdle features."""
    if df.empty:
        return df
    df = df.sort_values(["symbol", "date"]).reset_index(drop=True)
    grp = df.groupby("symbol", sort=False)

    s = df["spot"]
    prev_s = grp["spot"].shift(1)
    log_r = np.log(s / prev_s)
    df["_log_r"] = log_r
    df["_abs_r1"] = (s - prev_s).abs() / prev_s.replace(0, np.nan) * 100.0
    df["_abs_diff"] = (s - prev_s).abs()

    grp = df.groupby("symbol", sort=False)
    df["ret_5d"] = grp["spot"].pct_change(5) * 100.0
    df["ret_10d"] = grp["spot"].pct_change(10) * 100.0
    df["ret_20d"] = grp["spot"].pct_change(20) * 100.0
    df["abs_ret_10d"] = df["ret_10d"].abs()
    df["abs_ret_20d"] = df["ret_20d"].abs()

    # Historical Volatility (annualized %)
    df["hv5"] = grp["_log_r"].transform(lambda x: x.rolling(5, min_periods=4).std()) * np.sqrt(252.0) * 100.0
    df["hv10"] = grp["_log_r"].transform(lambda x: x.rolling(10, min_periods=7).std()) * np.sqrt(252.0) * 100.0
    df["hv20"] = grp["_log_r"].transform(lambda x: x.rolling(20, min_periods=12).std()) * np.sqrt(252.0) * 100.0
    df["hv60"] = grp["_log_r"].transform(lambda x: x.rolling(60, min_periods=25).std()) * np.sqrt(252.0) * 100.0
    df["hv5_hv20"] = df["hv5"] / df["hv20"].replace(0, np.nan)
    df["hv10_hv60"] = df["hv10"] / df["hv60"].replace(0, np.nan)

    # Volatility Mispricing (Goyal-Saretto edge + 252-day IVP)
    df["ivp_252"] = grp["long_iv"].transform(lambda x: x.rolling(252, min_periods=40).rank(pct=True)) * 100.0
    df["ivp_120"] = grp["long_iv"].transform(lambda x: x.rolling(120, min_periods=30).rank(pct=True)) * 100.0
    df["long_iv_hv20"] = df["long_iv"] / df["hv20"].replace(0, np.nan)
    df["long_iv_hv60"] = df["long_iv"] / df["hv60"].replace(0, np.nan)
    df["short_iv_hv20"] = df["short_iv"] / df["hv20"].replace(0, np.nan)
    df["short_iv_minus_hv20"] = df["short_iv"] - df["hv20"]

    # Realized 10-15 TD Expansion Move & Implied Move Discount (Pillar 2)
    df["_abs_m10"] = grp["spot"].pct_change(10).abs() * 100.0
    df["_abs_m15"] = grp["spot"].pct_change(15).abs() * 100.0
    grp = df.groupby("symbol", sort=False)
    df["realized_p75_10d"] = grp["_abs_m10"].transform(lambda x: x.rolling(252, min_periods=40).quantile(0.75))
    df["realized_p75_15d"] = grp["_abs_m15"].transform(lambda x: x.rolling(252, min_periods=40).quantile(0.75))
    df["implied_move_ratio_10d"] = df["long_strad_pct"] / df["realized_p75_10d"].replace(0, np.nan)
    df["implied_move_ratio_15d"] = df["long_strad_pct"] / df["realized_p75_15d"].replace(0, np.nan)

    # Coiled Compression / Breakout Energy (Pillar 3)
    df["atr14_pct"] = grp["_abs_r1"].transform(lambda x: x.rolling(14, min_periods=10).mean())
    df["atr14_pct_rank120"] = grp["atr14_pct"].transform(lambda x: x.rolling(120, min_periods=30).rank(pct=True)) * 100.0

    sma20 = grp["spot"].transform(lambda x: x.rolling(20, min_periods=12).mean())
    std20 = grp["spot"].transform(lambda x: x.rolling(20, min_periods=12).std())
    df["bbw_20"] = (4.0 * std20 / sma20.replace(0, np.nan)) * 100.0
    df["bbw_pct_rank120"] = grp["bbw_20"].transform(lambda x: x.rolling(120, min_periods=30).rank(pct=True)) * 100.0

    hi7 = grp["spot"].transform(lambda x: x.rolling(7, min_periods=5).max())
    lo7 = grp["spot"].transform(lambda x: x.rolling(7, min_periods=5).min())
    hi20 = grp["spot"].transform(lambda x: x.rolling(20, min_periods=12).max())
    lo20 = grp["spot"].transform(lambda x: x.rolling(20, min_periods=12).min())
    df["range_7d_pct"] = (hi7 - lo7) / s.replace(0, np.nan) * 100.0
    df["range_20d_pct"] = (hi20 - lo20) / s.replace(0, np.nan) * 100.0
    df["nr7_ratio"] = df["range_7d_pct"] / df["range_20d_pct"].replace(0, np.nan)
    df["rng20_pct_rank120"] = grp["range_20d_pct"].transform(lambda x: x.rolling(120, min_periods=30).rank(pct=True)) * 100.0

    # Range / Pinning metrics (Efficiency Ratio & Pos in 20D range)
    sum10 = grp["_abs_diff"].transform(lambda x: x.rolling(10, min_periods=7).sum()).replace(0, np.nan)
    sum20 = grp["_abs_diff"].transform(lambda x: x.rolling(20, min_periods=12).sum()).replace(0, np.nan)
    df["er_10d"] = (s - grp["spot"].shift(10)).abs() / sum10
    df["er_20d"] = (s - grp["spot"].shift(20)).abs() / sum20
    df["pos_20d"] = (s - lo20) / (hi20 - lo20).replace(0, np.nan)

    # Cross-sectional liquidity percentile per date
    df["liq_pct"] = df.groupby("date")["sym_opt_vol"].rank(pct=True).fillna(0.5) * 100.0
    df["liq_rank"] = df.groupby("date")["sym_opt_vol"].rank(ascending=False, method="min")

    # Forward realized 5-day volatility check column NEVER included — strictly backward!
    df.drop(columns=["_log_r", "_abs_r1", "_abs_diff", "_abs_m10", "_abs_m15"], inplace=True)
    return df
