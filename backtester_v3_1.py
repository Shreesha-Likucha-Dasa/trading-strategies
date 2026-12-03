"""V3.1 Multi-Strategy Combiner & Net Profit/Loss Engine.

Leaves backtester_v3.py completely untouched and layers:
  1. First-class Combo preset: Day-1 Long (No SL, Exit 7-DTE) + 7-DTE Short (40% PT)
  2. Arbitrary N-leg strategy combination with independent per-leg parameters
     (so entry timings, DTE targets, sides, SL rules, PT%, and V3 Phoenix/MFE settings never conflict)
  3. Monthly/expiry cycle alignment with overlap-aware peak concurrent margin
  4. Explicit Total Profit (wins), Total Loss (losses), Profit Factor, and per-leg vs combined breakdowns
"""

from __future__ import annotations

from collections import OrderedDict
import ctypes
from datetime import datetime
import gc
import os
import pickle
import sqlite3
import threading
import zlib
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from backtester import pick_monthly_expiry
from backtester_v3 import (
    STRATEGY_PRESETS as V3_PRESETS,
    V3_SL_MULTIPLIERS,
    _SlimDay,
    _month_sig,
    _select_atm_v2,
    _summarize_single,
    run_v3_backtest,
)
from bhavcopy_loader import BhavcopyStore, derive_legacy_lot_sizes_from_file
from iv_metrics import implied_volatility


V3_1_SL_MULTIPLIERS = V3_SL_MULTIPLIERS

CHARGE_KEYS = ("brokerage", "stt", "exchange_txn", "ipft", "sebi_charges", "stamp_duty", "gst", "total")

_MONTH_ABBR = {
    "JAN": "01", "FEB": "02", "MAR": "03", "APR": "04", "MAY": "05", "JUN": "06",
    "JUL": "07", "AUG": "08", "SEP": "09", "OCT": "10", "NOV": "11", "DEC": "12",
}


def _fast_norm_date(raw_dt: str) -> str:
    """Fast ISO YYYY-MM-DD normalizer handling DD-Mon-YYYY legacy Bhavcopy dates."""
    s = str(raw_dt or "").strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    parts = s.split("-")
    if len(parts) == 3 and len(parts[2]) == 4:
        mon = _MONTH_ABBR.get(parts[1].upper())
        if mon:
            return f"{parts[2]}-{mon}-{parts[0].zfill(2)}"
    return s


def _month_has_only_iso_expiries(raw_month: Dict[str, Dict[str, tuple]]) -> bool:
    seen_real_lot = False
    checked_syms = 0
    for dmap in raw_month.values():
        for tup in dmap.values():
            if tup[1] and tup[1] > 1:
                seen_real_lot = True
            checked_syms += 1
            for exp in tup[2].keys():
                if not (len(exp) == 10 and exp[4] == "-" and exp[7] == "-"):
                    return False
            if checked_syms >= 25 and seen_real_lot:
                return True
        if dmap and not seen_real_lot and checked_syms >= 10:
            return False
    return seen_real_lot or checked_syms == 0


def _trim_heap() -> None:
    """Release cyclic/freed Python objects and ask glibc to return arenas to OS."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _atm_iv_from_slim_day(sd: Optional[_SlimDay], trade_date: str) -> Optional[float]:
    """Compute average ATM CE/PE implied volatility (%) directly from a slim day record."""
    if not sd or sd.underlying_close <= 0 or not sd.options_by_expiry:
        return None
    exp = pick_monthly_expiry(trade_date, list(sd.options_by_expiry.keys()))
    if not exp:
        return None
    try:
        d_cur = datetime.strptime(trade_date, "%Y-%m-%d").date()
        d_exp = datetime.strptime(exp, "%Y-%m-%d").date()
    except ValueError:
        return None
    cal_days = (d_exp - d_cur).days
    if cal_days < 2:
        later = [e for e in sd.options_by_expiry.keys() if e > exp]
        if later:
            exp = pick_monthly_expiry(later[0], later) or exp
            try:
                d_exp = datetime.strptime(exp, "%Y-%m-%d").date()
            except ValueError:
                return None
            cal_days = max(1, (d_exp - d_cur).days)
    t_years = max(1, cal_days) / 365.0
    opts = sd.options_by_expiry.get(exp, {})
    pick = _select_atm_v2(opts, sd.underlying_close)
    if not pick:
        return None
    atm, ce_t, pe_t = pick
    ce_c = ce_t[3] if type(ce_t) is tuple else ce_t.close
    pe_c = pe_t[3] if type(pe_t) is tuple else pe_t.close
    iv1 = implied_volatility(ce_c, sd.underlying_close, atm, t_years, "CE")
    iv2 = implied_volatility(pe_c, sd.underlying_close, atm, t_years, "PE")
    vals = [v for v in (iv1, iv2) if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


class _LeanV31MonthCache:
    """Disk-backed slim month loader that never pins multi-hundred-MB full months in RAM."""

    def __init__(self, db_path: str) -> None:
        self.db_path = os.path.abspath(db_path)
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            self._conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cached_v2_months (
                    cache_key TEXT PRIMARY KEY,
                    month_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cached_v31_months (
                    cache_key TEXT PRIMARY KEY,
                    month_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cached_v31_sub_months (
                    cache_key TEXT PRIMARY KEY,
                    month_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cached_v31_iv_snaps (
                    cache_key TEXT PRIMARY KEY,
                    month_sig TEXT NOT NULL,
                    payload BLOB NOT NULL
                )
                """
            )
            self._conn.commit()
        return self._conn

    @staticmethod
    def _build_slim_month(store: BhavcopyStore, m_dates: List[str]) -> Dict[str, Dict[str, tuple]]:
        raw_month: Dict[str, Dict[str, tuple]] = {}
        files_by_date = store.index.files_by_date if store.index else {}
        for d in m_dates:
            day_map = store.get_day_loaded(d)
            # Upgrade any previously cached legacy DaySymbolData rows that hardcoded lot_size=1
            legacy_lots: Optional[Dict[str, int]] = None
            if day_map and not any(sd.lot_size > 1 for sd in day_map.values()):
                fp = files_by_date.get(d)
                if fp:
                    legacy_lots = derive_legacy_lot_sizes_from_file(fp)

            d_slim: Dict[str, tuple] = {}
            for sym, sd in day_map.items():
                if not sd.options_by_expiry:
                    continue
                eff_lot = legacy_lots.get(sym, sd.lot_size) if legacy_lots else sd.lot_size
                norm_by_exp: Dict[str, dict] = {}
                for raw_e, opts in sd.options_by_expiry.items():
                    ne = _fast_norm_date(raw_e)
                    if ne >= d:
                        norm_by_exp[ne] = opts
                if not norm_by_exp:
                    continue
                last_per_ym: Dict[str, str] = {}
                for e in sorted(norm_by_exp.keys()):
                    last_per_ym[e[:7]] = e
                keep_exps: Dict[str, dict] = {}
                for e in last_per_ym.values():
                    opts = norm_by_exp[e]
                    keep_exps[e] = {
                        k: (r.open, r.high, r.low, r.close, eff_lot if eff_lot > 1 else r.lot_size)
                        for k, r in opts.items()
                    }
                if keep_exps:
                    d_slim[sym] = (sd.underlying_close, eff_lot, keep_exps)
            raw_month[d] = d_slim
            store._day_cache.clear()
        return raw_month

    @staticmethod
    def _wrap_month_inplace(
        raw_month: Dict[str, Dict[str, tuple]], filter_syms: Optional[Set[str]] = None
    ) -> Dict[str, Dict[str, _SlimDay]]:
        wrapped: Dict[str, Dict[str, _SlimDay]] = {}
        for d in list(raw_month.keys()):
            dmap = raw_month.pop(d)
            if filter_syms is None:
                wrapped[d] = {sym: _SlimDay(tup[0], tup[1], tup[2]) for sym, tup in dmap.items()}
            else:
                wrapped[d] = {sym: _SlimDay(tup[0], tup[1], tup[2]) for sym, tup in dmap.items() if sym in filter_syms}
        return wrapped

    def load_month(
        self,
        store: BhavcopyStore,
        ym: str,
        m_dates: List[str],
        filter_syms: Optional[Set[str]] = None,
        filter_key: str = "ALL",
    ) -> Dict[str, Dict[str, _SlimDay]]:
        if not m_dates:
            return {}
        root_path = store.index.root_path if store.index else ""
        sig = _month_sig(store, m_dates)

        # Fast path for single-symbol or NIFTY50 subset: avoid unpickling 200+ stocks (560MB)
        if filter_syms is not None:
            sub_key = f"v31sub3|{root_path}|{filter_key}|{ym}"
            sub_blob = None
            with self._lock:
                conn = self._get_conn()
                row = conn.execute(
                    "SELECT month_sig, payload FROM cached_v31_sub_months WHERE cache_key = ?",
                    (sub_key,),
                ).fetchone()
                if row and row[0] == sig:
                    sub_blob = row[1]
            if sub_blob is not None:
                try:
                    sub_raw = pickle.loads(zlib.decompress(sub_blob))
                    del sub_blob
                    return self._wrap_month_inplace(sub_raw, filter_syms=None)
                except Exception:
                    del sub_blob

        v31_key = f"v31m3|{root_path}|{ym}"
        sql_key = f"v2t|{root_path}|{ym}"
        blob = None
        from_v31 = False
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT month_sig, payload FROM cached_v31_months WHERE cache_key = ?",
                (v31_key,),
            ).fetchone()
            if row and row[0] == sig:
                blob = row[1]
                from_v31 = True
            else:
                row2 = conn.execute(
                    "SELECT month_sig, payload FROM cached_v2_months WHERE cache_key = ?",
                    (sql_key,),
                ).fetchone()
                if row2 and row2[0] == sig:
                    blob = row2[1]

        raw_month = None
        if blob is not None:
            try:
                cand = pickle.loads(zlib.decompress(blob))
                if from_v31 or _month_has_only_iso_expiries(cand):
                    raw_month = cand
                else:
                    del cand
            except Exception:
                raw_month = None
            finally:
                del blob

        if raw_month is None:
            raw_month = self._build_slim_month(store, m_dates)
            from_v31 = True

        if not from_v31 or row is None or row[0] != sig:
            comp = zlib.compress(pickle.dumps(raw_month, protocol=pickle.HIGHEST_PROTOCOL), level=1)
            with self._lock:
                conn = self._get_conn()
                conn.execute(
                    """
                    INSERT INTO cached_v31_months (cache_key, month_sig, payload)
                    VALUES (?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        month_sig = excluded.month_sig,
                        payload = excluded.payload
                    """,
                    (v31_key, sig, comp),
                )
                conn.commit()
            del comp

        if filter_syms is not None:
            sub_raw = {
                d: {sym: tup for sym, tup in dmap.items() if sym in filter_syms}
                for d, dmap in raw_month.items()
            }
            del raw_month
            _trim_heap()
            sub_comp = zlib.compress(pickle.dumps(sub_raw, protocol=pickle.HIGHEST_PROTOCOL), level=1)
            with self._lock:
                conn = self._get_conn()
                conn.execute(
                    """
                    INSERT INTO cached_v31_sub_months (cache_key, month_sig, payload)
                    VALUES (?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        month_sig = excluded.month_sig,
                        payload = excluded.payload
                    """,
                    (f"v31sub3|{root_path}|{filter_key}|{ym}", sig, sub_comp),
                )
                conn.commit()
            del sub_comp
            return self._wrap_month_inplace(sub_raw, filter_syms=None)

        return self._wrap_month_inplace(raw_month, filter_syms=None)

    def get_month_iv_snaps(
        self,
        store: BhavcopyStore,
        ym: str,
        m_dates: List[str],
        month_getter: "_BoundedMonthGetter",
    ) -> Dict[str, Dict[str, Optional[float]]]:
        """Return lightweight {sample_date: {sym: atm_iv}} for 2 dates/month, cached on disk."""
        if not m_dates:
            return {}
        root_path = store.index.root_path if store.index else ""
        sig = _month_sig(store, m_dates)
        fk = month_getter._filter_key
        iv_key = f"v31iv|{root_path}|{fk}|{ym}"
        blob = None
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT month_sig, payload FROM cached_v31_iv_snaps WHERE cache_key = ?",
                (iv_key,),
            ).fetchone()
            if row and row[0] == sig:
                blob = row[1]
        if blob is not None:
            try:
                return pickle.loads(zlib.decompress(blob))
            except Exception:
                pass

        sample_dates = [m_dates[0]]
        if len(m_dates) > 2:
            mid = m_dates[len(m_dates) // 2]
            if mid != m_dates[0]:
                sample_dates.append(mid)

        mmap = month_getter.ensure_month(ym)
        snaps: Dict[str, Dict[str, Optional[float]]] = {}
        for dt in sample_dates:
            day_syms = mmap.get(dt, {})
            snaps[dt] = {sym: _atm_iv_from_slim_day(sd, dt) for sym, sd in day_syms.items()}

        comp = zlib.compress(pickle.dumps(snaps, protocol=pickle.HIGHEST_PROTOCOL), level=1)
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO cached_v31_iv_snaps (cache_key, month_sig, payload)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    month_sig = excluded.month_sig,
                    payload = excluded.payload
                """,
                (iv_key, sig, comp),
            )
            conn.commit()
        return snaps


def _get_lean_v31_cache(store: BhavcopyStore) -> _LeanV31MonthCache:
    vc = getattr(store, "_v31_lean_cache", None)
    if vc is None or vc.db_path != os.path.abspath(store.cache.db_path):
        vc = _LeanV31MonthCache(store.cache.db_path)
        setattr(store, "_v31_lean_cache", vc)
    return vc


class _BoundedMonthGetter:
    """Fixed-capacity OrderedDict LRU over slim months for backtest execution."""

    def __init__(
        self,
        lean_cache: _LeanV31MonthCache,
        store: BhavcopyStore,
        dates_by_month: Dict[str, List[str]],
        filter_syms: Optional[Set[str]],
        max_months: int,
        filter_key: str = "ALL",
    ) -> None:
        self._lean_cache = lean_cache
        self._store = store
        self._dates_by_month = dates_by_month
        self._filter_syms = filter_syms
        self._filter_key = filter_key
        self._max_months = max(1, int(max_months))
        self._lru: OrderedDict[str, Dict[str, Dict[str, _SlimDay]]] = OrderedDict()

    def ensure_month(self, ym: str) -> Dict[str, Dict[str, _SlimDay]]:
        mmap = self._lru.get(ym)
        if mmap is not None:
            self._lru.move_to_end(ym)
            return mmap
        m_dates = self._dates_by_month.get(ym, [])
        mmap = self._lean_cache.load_month(
            self._store, ym, m_dates, filter_syms=self._filter_syms, filter_key=self._filter_key
        )
        self._lru[ym] = mmap
        self._lru.move_to_end(ym)
        while len(self._lru) > self._max_months:
            self._lru.popitem(last=False)
        return mmap

    def __call__(self, dt: str, sym: str):
        return self.ensure_month(dt[:7]).get(dt, {}).get(sym)

    def clear(self) -> None:
        self._lru.clear()
        self._store._day_cache.clear()
        _trim_heap()


def _build_default_leg(overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    leg = {
        "name": "",
        "side": "short",
        "lots_mult": 1,
        "entry_timing": "dte",
        "dte_target": 7,
        "entry_day": 1,
        "entry_date": None,
        "otm_steps": 0,
        "wing_steps": 0,
        "sl_mult": 0.75,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 40.0,
        "move_to_cost": False,
        "exit_before_dte": 0,
        "mfe_lock_trig": 0.0,
        "mfe_lock_floor": 2.0,
        "comb_sl_pct": 0.0,
        "sl_recovery_rounds": 0,
        "rec_r1_otm": 1,
        "rec_r2_otm": 1,
        "rec_dte": 7,
        "rec_sl_mult": 0.75,
        "rec_r1_pt": 35.0,
        "rec_r2_pt": 40.0,
        "rec_mtc": True,
        "rec_trend_thresh": 2.5,
        "rec_r1_cap": 3,
        "rec_r2_cap": 4,
    }
    if overrides:
        leg.update(overrides)
    return leg


COMBO_LONG_EXIT7_SHORT7_PRESET: Dict[str, Any] = {
    "id": "combo_long_exit7_short7",
    "label": "Combo V3.1: Day-1 Long (No SL, Exit 7-DTE) + 7-DTE Short (40% PT)",
    "is_combo": True,
    "legs": [
        _build_default_leg({
            "name": "Long Relay (No SL, Exit 7-DTE)",
            "side": "long",
            "lots_mult": 1,
            "entry_timing": "day_of_month",
            "dte_target": 15,
            "entry_day": 1,
            "otm_steps": 0,
            "wing_steps": 0,
            "sl_mult": 0.5,
            "use_sl": False,
            "sl_mode": "per_leg",
            "profit_target_pct": 0.0,
            "move_to_cost": False,
            "exit_before_dte": 7,
            "mfe_lock_trig": 0.0,
            "mfe_lock_floor": 2.0,
            "comb_sl_pct": 0.0,
            "sl_recovery_rounds": 0,
        }),
        _build_default_leg({
            "name": "Short Harvest (7-DTE, 40% PT)",
            "side": "short",
            "lots_mult": 1,
            "entry_timing": "dte",
            "dte_target": 7,
            "entry_day": 1,
            "otm_steps": 0,
            "wing_steps": 0,
            "sl_mult": 0.75,
            "use_sl": True,
            "sl_mode": "per_leg",
            "profit_target_pct": 40.0,
            "move_to_cost": False,
            "exit_before_dte": 0,
            "mfe_lock_trig": 0.0,
            "mfe_lock_floor": 2.0,
            "comb_sl_pct": 0.0,
            "sl_recovery_rounds": 0,
        }),
    ],
}

# Preserve every V3 preset cleanly while placing the new Combo preset right after the V3 headline presets
V3_1_PRESETS: List[Dict[str, Any]] = [
    V3_PRESETS[0],
    COMBO_LONG_EXIT7_SHORT7_PRESET,
    *V3_PRESETS[1:],
]


def normalize_leg_spec(raw: Dict[str, Any], index: int = 0) -> Dict[str, Any]:
    """Normalize one strategy leg dictionary with safe bounds."""
    side = "long" if str(raw.get("side") or "short").lower() == "long" else "short"
    entry_timing = str(raw.get("entry_timing") or "dte")
    if entry_timing not in ("dte", "day_of_month", "exact_date"):
        entry_timing = "dte"
    sl_mode = str(raw.get("sl_mode") or "per_leg")
    if sl_mode not in ("per_leg", "combined", "x_leg_only"):
        sl_mode = "per_leg"

    raw_entry_date = raw.get("entry_date")
    entry_date = str(raw_entry_date).strip() if (entry_timing == "exact_date" and raw_entry_date) else None

    otm_steps = max(0, int(raw.get("otm_steps") or 0))
    wing_steps = max(0, int(raw.get("wing_steps") or 0)) if side == "short" else 0
    dte_target = max(1, int(raw.get("dte_target") or 7))
    entry_day = max(1, int(raw.get("entry_day") or 1))
    sl_mult = float(raw.get("sl_mult") if raw.get("sl_mult") is not None else (0.5 if side == "long" else 0.75))
    use_sl = bool(raw.get("use_sl", True))
    profit_target_pct = max(0.0, float(raw.get("profit_target_pct") if raw.get("profit_target_pct") is not None else 0.0))
    move_to_cost = bool(raw.get("move_to_cost", False))
    exit_before_dte = max(0, int(raw.get("exit_before_dte") or 0))
    mfe_lock_trig = max(0.0, float(raw.get("mfe_lock_trig") if raw.get("mfe_lock_trig") is not None else 0.0))
    mfe_lock_floor = float(raw.get("mfe_lock_floor") if raw.get("mfe_lock_floor") is not None else 2.0)
    comb_sl_pct = max(0.0, float(raw.get("comb_sl_pct") if raw.get("comb_sl_pct") is not None else 0.0))
    sl_recovery_rounds = max(0, int(raw.get("sl_recovery_rounds") or 0))
    lots_mult = max(1, int(raw.get("lots_mult") or 1))

    auto_name = _auto_leg_label(side, entry_timing, dte_target, entry_day, entry_date, use_sl, profit_target_pct, exit_before_dte, sl_recovery_rounds, index)
    name = str(raw.get("name") or "").strip() or auto_name

    return {
        "name": name,
        "side": side,
        "lots_mult": lots_mult,
        "entry_timing": entry_timing,
        "dte_target": dte_target,
        "entry_day": entry_day,
        "entry_date": entry_date,
        "otm_steps": otm_steps,
        "wing_steps": wing_steps,
        "sl_mult": sl_mult,
        "use_sl": use_sl,
        "sl_mode": sl_mode,
        "profit_target_pct": profit_target_pct,
        "move_to_cost": move_to_cost,
        "exit_before_dte": exit_before_dte,
        "mfe_lock_trig": mfe_lock_trig,
        "mfe_lock_floor": mfe_lock_floor,
        "comb_sl_pct": comb_sl_pct,
        "sl_recovery_rounds": sl_recovery_rounds,
        "rec_r1_otm": max(0, int(raw.get("rec_r1_otm") if raw.get("rec_r1_otm") is not None else 1)),
        "rec_r2_otm": max(0, int(raw.get("rec_r2_otm") if raw.get("rec_r2_otm") is not None else 1)),
        "rec_dte": max(1, int(raw.get("rec_dte") if raw.get("rec_dte") is not None else 7)),
        "rec_sl_mult": float(raw.get("rec_sl_mult") if raw.get("rec_sl_mult") is not None else 0.75),
        "rec_r1_pt": max(0.0, float(raw.get("rec_r1_pt") if raw.get("rec_r1_pt") is not None else 35.0)),
        "rec_r2_pt": max(0.0, float(raw.get("rec_r2_pt") if raw.get("rec_r2_pt") is not None else 40.0)),
        "rec_mtc": bool(raw.get("rec_mtc", True)),
        "rec_trend_thresh": max(0.0, float(raw.get("rec_trend_thresh") if raw.get("rec_trend_thresh") is not None else 2.5)),
        "rec_r1_cap": max(1, int(raw.get("rec_r1_cap") if raw.get("rec_r1_cap") is not None else 3)),
        "rec_r2_cap": max(1, int(raw.get("rec_r2_cap") if raw.get("rec_r2_cap") is not None else 4)),
    }


def _auto_leg_label(
    side: str,
    entry_timing: str,
    dte_target: int,
    entry_day: int,
    entry_date: Optional[str],
    use_sl: bool,
    profit_target_pct: float,
    exit_before_dte: int,
    sl_recovery_rounds: int,
    index: int,
) -> str:
    side_lbl = "Long" if side == "long" else "Short"
    if entry_timing == "dte":
        t_lbl = f"{dte_target}-DTE"
    elif entry_timing == "exact_date" and entry_date:
        t_lbl = entry_date
    else:
        t_lbl = f"Day-{entry_day}"
    parts = [f"L{index + 1} {side_lbl}", t_lbl]
    if side == "long" and sl_recovery_rounds > 0:
        parts.append(f"Phoenix-{sl_recovery_rounds}R")
    elif not use_sl:
        parts.append("No SL")
    if profit_target_pct > 0:
        parts.append(f"PT {int(profit_target_pct) if profit_target_pct.is_integer() else profit_target_pct}%")
    if exit_before_dte > 0:
        parts.append(f"Exit {exit_before_dte}D")
    return " · ".join(parts)


def leg_signature(leg: Dict[str, Any]) -> str:
    """Stable cache-key signature for one normalized leg."""
    return (
        f"{leg['side']}:{leg['lots_mult']}:{leg['entry_timing']}:{leg['dte_target']}:{leg['entry_day']}:{leg['entry_date']}:"
        f"{leg['otm_steps']}:{leg['wing_steps']}:{leg['sl_mult']}:{int(leg['use_sl'])}:{leg['sl_mode']}:"
        f"{leg['profit_target_pct']}:{int(leg['move_to_cost'])}:{leg['exit_before_dte']}:"
        f"{leg['mfe_lock_trig']}:{leg['mfe_lock_floor']}:{leg['comb_sl_pct']}:{leg['sl_recovery_rounds']}:"
        f"{leg['rec_r1_otm']}:{leg['rec_r2_otm']}:{leg['rec_dte']}:{leg['rec_sl_mult']}:{leg['rec_r1_pt']}:{leg['rec_r2_pt']}:"
        f"{int(leg['rec_mtc'])}:{leg['rec_trend_thresh']}:{leg['rec_r1_cap']}:{leg['rec_r2_cap']}"
    )


def _leg_run_kwargs(leg: Dict[str, Any], base_lots: int, include_iv_metrics: bool) -> Dict[str, Any]:
    return {
        "side": leg["side"],
        "lots": max(1, int(base_lots) * int(leg.get("lots_mult") or 1)),
        "sl_mult": leg["sl_mult"],
        "use_sl": leg["use_sl"],
        "sl_mode": leg["sl_mode"],
        "entry_timing": leg["entry_timing"],
        "dte_target": leg["dte_target"],
        "entry_day": leg["entry_day"],
        "entry_date": leg["entry_date"],
        "otm_steps": leg["otm_steps"],
        "wing_steps": leg["wing_steps"],
        "profit_target_pct": leg["profit_target_pct"],
        "move_to_cost": leg["move_to_cost"],
        "exit_before_dte": leg["exit_before_dte"],
        "mfe_lock_trig": leg["mfe_lock_trig"],
        "mfe_lock_floor": leg["mfe_lock_floor"],
        "comb_sl_pct": leg["comb_sl_pct"],
        "sl_recovery_rounds": leg["sl_recovery_rounds"],
        "rec_r1_otm": leg["rec_r1_otm"],
        "rec_r2_otm": leg["rec_r2_otm"],
        "rec_dte": leg["rec_dte"],
        "rec_sl_mult": leg["rec_sl_mult"],
        "rec_r1_pt": leg["rec_r1_pt"],
        "rec_r2_pt": leg["rec_r2_pt"],
        "rec_mtc": leg["rec_mtc"],
        "rec_trend_thresh": leg["rec_trend_thresh"],
        "rec_r1_cap": leg["rec_r1_cap"],
        "rec_r2_cap": leg["rec_r2_cap"],
        "include_iv_metrics": include_iv_metrics,
    }


def _compute_profit_loss_metrics(pnls: List[float]) -> Dict[str, Any]:
    """Split a series of realized Net P&Ls into Total Profit, Total Loss, and Profit Factor."""
    tot_profit = round(sum(p for p in pnls if p > 0), 2)
    tot_loss = round(sum(p for p in pnls if p <= 0), 2)
    if tot_loss < 0:
        pf: Optional[float] = round(tot_profit / abs(tot_loss), 2)
    else:
        pf = None
    return {
        "total_profit": tot_profit,
        "total_loss": tot_loss,
        "profit_factor": pf,
    }


def enrich_single_or_batch_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """Add Total Profit, Total Loss, and Profit Factor fields to a V3 result."""
    if not result or "error" in result:
        return result
    summary = dict(result.get("summary") or {})
    if result.get("is_batch"):
        stocks = []
        all_trade_pnls: List[float] = []
        win_stock_pnl = 0.0
        loss_stock_pnl = 0.0
        for row in result.get("stocks") or []:
            r_copy = dict(row)
            t_pnls = [float(t["net_pnl"]) for t in (r_copy.get("trades") or [])]
            all_trade_pnls.extend(t_pnls)
            pl = _compute_profit_loss_metrics(t_pnls)
            r_copy.update(pl)
            if r_copy["net_pnl"] > 0:
                win_stock_pnl += r_copy["net_pnl"]
            else:
                loss_stock_pnl += r_copy["net_pnl"]
            stocks.append(r_copy)
        pl_all = _compute_profit_loss_metrics(all_trade_pnls)
        summary.update(pl_all)
        summary["losing_stocks"] = max(0, int(summary.get("total_stocks", 0)) - int(summary.get("profitable_stocks", 0)))
        summary["winning_stocks_pnl"] = round(win_stock_pnl, 2)
        summary["losing_stocks_pnl"] = round(loss_stock_pnl, 2)
        return {**result, "is_combo": False, "summary": summary, "stocks": stocks}

    trades = result.get("trades") or []
    t_pnls = [float(t["net_pnl"]) for t in trades]
    summary.update(_compute_profit_loss_metrics(t_pnls))
    return {**result, "is_combo": False, "summary": summary}


def _cycle_peak_concurrent_margin(trades_in_cycle: List[Dict[str, Any]]) -> Tuple[float, float]:
    """Compute overlap-aware peak concurrent margin and simple sum of margins for one monthly cycle.

    Priority on the same date:
      0: multi-day trade closing  -> frees capital before new entries at close
      1: multi-day trade entering -> deploys capital
      2: same-day trade entering  -> deploys capital
      3: same-day trade closing   -> frees capital
    """
    if not trades_in_cycle:
        return 0.0, 0.0
    events: List[Tuple[str, int, float]] = []
    margin_sum = 0.0
    for t in trades_in_cycle:
        m = float(t.get("est_margin") or 0.0)
        margin_sum += m
        ed = str(t.get("entry_date") or "")
        xd = str(t.get("exit_date") or ed)
        if ed == xd:
            events.append((ed, 2, m))
            events.append((xd, 3, -m))
        else:
            events.append((xd, 0, -m))
            events.append((ed, 1, m))
    events.sort(key=lambda e: (e[0], e[1]))
    active = 0.0
    peak = 0.0
    for _, _, delta in events:
        active += delta
        if active > peak:
            peak = active
    return round(peak, 2), round(margin_sum, 2)


def _compute_sym_ivp_for_date(
    sym: str,
    entry_date: str,
    entry_iv: Optional[float],
    all_months: List[str],
    ym_idx_map: Dict[str, int],
    iv_snaps_ram: Dict[str, Dict[str, Dict[str, Optional[float]]]],
) -> Optional[float]:
    if entry_iv is None:
        return None
    cur_idx = ym_idx_map.get(entry_date[:7])
    if cur_idx is None:
        return None
    hist: List[float] = []
    start_i = max(0, cur_idx - 12)
    for mi in range(start_i, cur_idx + 1):
        pym = all_months[mi]
        day_snaps = iv_snaps_ram.get(pym) or {}
        for dt, sym_map in day_snaps.items():
            if dt < entry_date:
                v = sym_map.get(sym)
                if v is not None:
                    hist.append(v)
    if len(hist) < 4:
        return None
    below = sum(1 for v in hist if v <= entry_iv)
    return round(below / len(hist) * 100.0, 1)


def _ensure_trailing_iv_snaps(
    store: BhavcopyStore,
    needed_start_ym: str,
    all_months: List[str],
    ym_idx_map: Dict[str, int],
    dates_by_month: Dict[str, List[str]],
    month_getter: _BoundedMonthGetter,
    lean_cache: _LeanV31MonthCache,
    iv_snaps_ram: Dict[str, Dict[str, Dict[str, Optional[float]]]],
) -> None:
    s_idx = ym_idx_map.get(needed_start_ym, 0)
    for mi in range(max(0, s_idx - 12), s_idx):
        pym = all_months[mi]
        if pym not in iv_snaps_ram:
            iv_snaps_ram[pym] = lean_cache.get_month_iv_snaps(
                store, pym, dates_by_month.get(pym, []), month_getter
            )


def _attach_entry_iv_for_trades(
    sym: str,
    trades: List[Dict[str, Any]],
    month_getter: _BoundedMonthGetter,
    entry_iv_cache: Dict[Tuple[str, str], Optional[float]],
) -> None:
    for t in trades:
        if "iv" in t and t["iv"] is not None:
            continue
        ed = str(t.get("entry_date") or "")
        key = (sym, ed)
        if key not in entry_iv_cache:
            entry_iv_cache[key] = _atm_iv_from_slim_day(month_getter(ed, sym), ed)
        t["iv"] = entry_iv_cache[key]


def _combine_symbol_trades(
    symbol: str,
    legs: List[Dict[str, Any]],
    leg_trades_list: List[List[Dict[str, Any]]],
    from_month: str,
    to_month: str,
    base_lots: int,
) -> Dict[str, Any]:
    """Align and combine K legs' monthly cycles for one symbol."""
    cycles: Dict[Tuple[str, str], Dict[int, List[Dict[str, Any]]]] = {}
    for leg_idx, tlist in enumerate(leg_trades_list):
        for t in tlist:
            key = (str(t.get("month") or ""), str(t.get("expiry") or ""))
            bucket = cycles.setdefault(key, {})
            bucket.setdefault(leg_idx, []).append(t)

    sorted_keys = sorted(cycles.keys())
    combined_trades: List[Dict[str, Any]] = []
    leg_run_pnls = [0.0 for _ in legs]

    for ym, exp in sorted_keys:
        bucket = cycles[(ym, exp)]
        all_cycle_trades: List[Dict[str, Any]] = []
        leg_cells: List[Optional[Dict[str, Any]]] = []
        agg_charges = {k: 0.0 for k in CHARGE_KEYS}
        gross = 0.0
        net = 0.0
        sl_hits = 0
        cycle_lot_size = 0

        for leg_idx, leg in enumerate(legs):
            tgroup = bucket.get(leg_idx) or []
            if not tgroup:
                leg_cells.append(None)
                continue
            all_cycle_trades.extend(tgroup)
            if cycle_lot_size == 0:
                cycle_lot_size = int(tgroup[0].get("lot_size") or 0)

            lg_gross = round(sum(float(x["gross_pnl"]) for x in tgroup), 2)
            lg_net = round(sum(float(x["net_pnl"]) for x in tgroup), 2)
            lg_chg = round(sum(float(x["charges"]["total"]) for x in tgroup), 2)
            lg_sl = any(bool(x.get("sl_hit")) for x in tgroup)
            lg_margin = round(sum(float(x.get("est_margin") or 0.0) for x in tgroup), 2)

            gross += lg_gross
            net += lg_net
            leg_run_pnls[leg_idx] = round(leg_run_pnls[leg_idx] + lg_net, 2)
            if lg_sl:
                sl_hits += 1
            for ck in CHARGE_KEYS:
                agg_charges[ck] += sum(float(x["charges"].get(ck) or 0.0) for x in tgroup)

            primary = tgroup[0]
            leg_cells.append({
                "leg_idx": leg_idx,
                "name": leg["name"],
                "side": leg["side"],
                "lots": primary.get("lots", base_lots),
                "qty": primary.get("qty", 0),
                "entry_date": primary["entry_date"],
                "exit_date": tgroup[-1]["exit_date"],
                "expiry": primary["expiry"],
                "atm_strike": primary["atm_strike"],
                "ce_strike": primary["ce_strike"],
                "pe_strike": primary["pe_strike"],
                "ce_entry": primary["ce_entry"],
                "pe_entry": primary["pe_entry"],
                "ce_exit": primary["ce_exit"],
                "pe_exit": primary["pe_exit"],
                "x_leg": primary["x_leg"],
                "x_sl": primary["x_sl"],
                "iv": primary.get("iv"),
                "ivp": primary.get("ivp"),
                "sl_hit": lg_sl,
                "exit_reason": " / ".join(str(x["exit_reason"]) for x in tgroup),
                "gross_pnl": lg_gross,
                "charges_total": lg_chg,
                "net_pnl": lg_net,
                "est_margin": lg_margin,
                "rec_rounds_used": sum(int(x.get("rec_rounds_used") or 0) for x in tgroup),
                "rec_net_pnl": round(sum(float(x.get("rec_net_pnl") or 0.0) for x in tgroup), 2),
                "long_net_pnl": round(sum(float(x.get("long_net_pnl") or 0.0) for x in tgroup), 2),
                "trades": tgroup,
            })

        peak_margin, sum_margin = _cycle_peak_concurrent_margin(all_cycle_trades)
        entry_dt = min(str(t["entry_date"]) for t in all_cycle_trades)
        exit_dt = max(str(t["exit_date"]) for t in all_cycle_trades)
        charges_clean = {k: round(agg_charges[k], 2) for k in CHARGE_KEYS}
        active_count = sum(1 for c in leg_cells if c is not None)
        reasons = [c["exit_reason"] for c in leg_cells if c is not None]
        status_label = f"{active_count}/{len(legs)} Legs" if len(legs) > 2 else " + ".join(reasons)

        cycle_iv_cell = next((c for c in leg_cells if c is not None and c.get("iv") is not None), None)
        combined_trades.append({
            "month": ym,
            "expiry": exp,
            "entry_date": entry_dt,
            "exit_date": exit_dt,
            "lot_size": cycle_lot_size,
            "qty": cycle_lot_size * base_lots if cycle_lot_size else 0,
            "lots": base_lots,
            "iv": cycle_iv_cell["iv"] if cycle_iv_cell else None,
            "ivp": cycle_iv_cell.get("ivp") if cycle_iv_cell else None,
            "gross_pnl": round(gross, 2),
            "charges": charges_clean,
            "net_pnl": round(net, 2),
            "est_margin": peak_margin,
            "margin_sum": sum_margin,
            "sl_hit": sl_hits > 0,
            "sl_hits": sl_hits,
            "exit_reason": status_label,
            "legs": leg_cells,
            "leg_cum_pnls": list(leg_run_pnls),
        })

    # Build combined summary + per-leg standalone summaries
    n = len(combined_trades)
    if n == 0:
        return {"error": f"No valid trades found for {symbol}.", "trades": [], "summary": {}, "is_batch": False, "is_combo": True}

    wins = sum(1 for t in combined_trades if t["net_pnl"] > 0)
    sl_total = sum(int(t["sl_hits"]) for t in combined_trades)
    gross_tot = round(sum(float(t["gross_pnl"]) for t in combined_trades), 2)
    chg_tot = round(sum(float(t["charges"]["total"]) for t in combined_trades), 2)
    net_tot = round(sum(float(t["net_pnl"]) for t in combined_trades), 2)
    agg_c = {k: round(sum(float(t["charges"][k]) for t in combined_trades), 2) for k in CHARGE_KEYS}

    cum = peak = max_dd = 0.0
    curve = []
    for t in combined_trades:
        cum = round(cum + float(t["net_pnl"]), 2)
        if cum > peak:
            peak = cum
        max_dd = max(max_dd, peak - cum)
        curve.append({
            "date": t["month"],
            "entry_date": t["entry_date"],
            "exit_date": t["exit_date"],
            "month": t["month"],
            "net_pnl": t["net_pnl"],
            "cum_net_pnl": cum,
            "leg_cum_pnls": t["leg_cum_pnls"],
            "atm_strike": t["expiry"],
            "expiry": t["expiry"],
            "exit_reason": t["exit_reason"],
        })

    avg_margin = round(sum(float(t["est_margin"]) for t in combined_trades) / n, 2)
    avg_margin_sum = round(sum(float(t["margin_sum"]) for t in combined_trades) / n, 2)
    roi_pct = round((net_tot / avg_margin * 100.0) if avg_margin > 0 else 0.0, 2)
    pl_stats = _compute_profit_loss_metrics([float(t["net_pnl"]) for t in combined_trades])

    leg_summaries = []
    for leg_idx, (leg, tlist) in enumerate(zip(legs, leg_trades_list)):
        ln = len(tlist)
        lw = sum(1 for t in tlist if float(t["net_pnl"]) > 0)
        l_pnls = [float(t["net_pnl"]) for t in tlist]
        l_net = round(sum(l_pnls), 2)
        l_gross = round(sum(float(t["gross_pnl"]) for t in tlist), 2)
        l_chg = round(sum(float(t["charges"]["total"]) for t in tlist), 2)
        l_margin = round(sum(float(t["est_margin"]) for t in tlist) / ln, 2) if ln else 0.0
        l_pl = _compute_profit_loss_metrics(l_pnls)
        lcum = lpeak = ldd = 0.0
        for p in l_pnls:
            lcum = round(lcum + p, 2)
            lpeak = max(lpeak, lcum)
            ldd = max(ldd, lpeak - lcum)
        leg_summaries.append({
            "leg_idx": leg_idx,
            "name": leg["name"],
            "side": leg["side"],
            "lots": max(1, base_lots * int(leg.get("lots_mult") or 1)),
            "lots_mult": int(leg.get("lots_mult") or 1),
            "total_trades": ln,
            "wins": lw,
            "losses": ln - lw,
            "win_rate": round(lw / ln * 100.0, 1) if ln else 0.0,
            "sl_hits": sum(1 for t in tlist if t.get("sl_hit")),
            "gross_pnl": l_gross,
            "total_charges": l_chg,
            "net_pnl": l_net,
            "est_margin": l_margin,
            "max_drawdown": round(ldd, 2),
            "roi_pct": round((l_net / l_margin * 100.0) if l_margin > 0 else 0.0, 2),
            **l_pl,
        })

    lot_size = int(combined_trades[-1].get("lot_size") or 0)
    c_ivs = [t["iv"] for t in combined_trades if t.get("iv") is not None]
    c_ivps = [t["ivp"] for t in combined_trades if t.get("ivp") is not None]
    return {
        "is_batch": False,
        "is_combo": True,
        "summary": {
            "symbol": symbol,
            "from_month": from_month,
            "to_month": to_month,
            "lots": base_lots,
            "lot_size": lot_size,
            "qty": lot_size * base_lots,
            "leg_count": len(legs),
            "avg_iv": round(sum(c_ivs) / len(c_ivs), 1) if c_ivs else None,
            "avg_ivp": round(sum(c_ivps) / len(c_ivps), 1) if c_ivps else None,
            "latest_ivp": combined_trades[-1].get("ivp"),
            "total_trades": n,
            "wins": wins,
            "losses": n - wins,
            "win_rate": round(wins / n * 100.0, 1),
            "sl_hits": sl_total,
            "gross_pnl": gross_tot,
            "total_charges": chg_tot,
            "net_pnl": net_tot,
            "avg_net_pnl": round(net_tot / n, 2),
            "max_drawdown": round(max_dd, 2),
            "est_margin": avg_margin,
            "margin_sum": avg_margin_sum,
            "roi_pct": roi_pct,
            "charges_breakdown": agg_c,
            "equity_curve": curve,
            "leg_summaries": leg_summaries,
            **pl_stats,
        },
        "trades": combined_trades,
    }


def run_v3_1_backtest(
    store: BhavcopyStore,
    symbol: str,
    from_month: str,
    to_month: str,
    *,
    legs: List[Dict[str, Any]],
    base_lots: int = 1,
    include_iv_metrics: bool = False,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Run 1 or N combined strategy legs for a single symbol using bounded RAM."""
    if not legs:
        return {"error": "At least one strategy leg is required.", "is_batch": False, "is_combo": False}

    norm_legs = [normalize_leg_spec(leg, i) for i, leg in enumerate(legs)]
    all_dates = sorted(store.index.files_by_date.keys()) if store.index else []
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    dates_by_month: Dict[str, List[str]] = {}
    for d in all_dates:
        dates_by_month.setdefault(d[:7], []).append(d)

    lean_cache = _get_lean_v31_cache(store)
    month_getter = _BoundedMonthGetter(
        lean_cache, store, dates_by_month, filter_syms={symbol}, max_months=84, filter_key=f"single:{symbol}"
    )
    shared_iv_cache: Dict[Tuple[str, str], Optional[float]] = {}
    all_months = sorted(dates_by_month.keys())
    ym_idx_map = {m: i for i, m in enumerate(all_months)}
    iv_snaps_ram: Dict[str, Dict[str, Dict[str, Optional[float]]]] = {}
    entry_iv_cache: Dict[Tuple[str, str], Optional[float]] = {}

    try:
        if len(norm_legs) == 1:
            kw = _leg_run_kwargs(norm_legs[0], base_lots, False)
            res = run_v3_backtest(
                store, symbol, from_month, to_month,
                iv_cache=shared_iv_cache,
                progress_callback=progress_callback,
                _all_dates=all_dates,
                _date_to_idx=date_to_idx,
                _dates_by_month=dates_by_month,
                _day_getter=month_getter,
                **kw,
            )
            trades_single = res.get("trades") or []
            if trades_single:
                _attach_entry_iv_for_trades(symbol, trades_single, month_getter, entry_iv_cache)
                first_ym = str(trades_single[0].get("entry_date") or "")[:7]
                _ensure_trailing_iv_snaps(store, first_ym, all_months, ym_idx_map, dates_by_month, month_getter, lean_cache, iv_snaps_ram)
                for t in trades_single:
                    ym = str(t.get("entry_date") or "")[:7]
                    if ym and ym not in iv_snaps_ram:
                        iv_snaps_ram[ym] = lean_cache.get_month_iv_snaps(store, ym, dates_by_month.get(ym, []), month_getter)
                    t["ivp"] = _compute_sym_ivp_for_date(symbol, str(t.get("entry_date") or ""), t.get("iv"), all_months, ym_idx_map, iv_snaps_ram)
            return enrich_single_or_batch_result(res)

        leg_trades_list: List[List[Dict[str, Any]]] = []
        n_legs = len(norm_legs)
        for leg_idx, leg in enumerate(norm_legs):
            if progress_callback is not None:
                progress_callback(leg_idx, n_legs, f"{symbol} · Running {leg['name']}...")
            kw = _leg_run_kwargs(leg, base_lots, False)
            res = run_v3_backtest(
                store, symbol, from_month, to_month,
                iv_cache=shared_iv_cache,
                _all_dates=all_dates,
                _date_to_idx=date_to_idx,
                _dates_by_month=dates_by_month,
                _day_getter=month_getter,
                **kw,
            )
            tlist = list(res.get("trades") or [])
            _attach_entry_iv_for_trades(symbol, tlist, month_getter, entry_iv_cache)
            leg_trades_list.append(tlist)

        all_entry_yms = sorted({str(t.get("entry_date") or "")[:7] for tl in leg_trades_list for t in tl if t.get("entry_date")})
        if all_entry_yms:
            _ensure_trailing_iv_snaps(store, all_entry_yms[0], all_months, ym_idx_map, dates_by_month, month_getter, lean_cache, iv_snaps_ram)
            for ym in all_entry_yms:
                if ym not in iv_snaps_ram:
                    iv_snaps_ram[ym] = lean_cache.get_month_iv_snaps(store, ym, dates_by_month.get(ym, []), month_getter)
            for tlist in leg_trades_list:
                for t in tlist:
                    t["ivp"] = _compute_sym_ivp_for_date(symbol, str(t.get("entry_date") or ""), t.get("iv"), all_months, ym_idx_map, iv_snaps_ram)

        if progress_callback is not None:
            progress_callback(n_legs, n_legs, f"{symbol} · Combining {n_legs} legs...")

        return _combine_symbol_trades(symbol, norm_legs, leg_trades_list, from_month, to_month, base_lots)
    finally:
        month_getter.clear()


def _run_single_leg_batch_lean(
    store: BhavcopyStore,
    scope: str,
    label: str,
    targets: List[Dict[str, Any]],
    from_month: str,
    to_month: str,
    selected_months: List[str],
    all_dates: List[str],
    date_to_idx: Dict[str, int],
    dates_by_month: Dict[str, List[str]],
    month_getter: _BoundedMonthGetter,
    leg: Dict[str, Any],
    base_lots: int,
    include_iv_metrics: bool,
    filter_syms: Optional[Set[str]],
    progress_callback: Optional[Callable[[int, int, str], None]],
) -> Dict[str, Any]:
    """Memory-bounded single-leg batch runner preserving full V3 batch output + Profit/Loss stats."""
    kw = _leg_run_kwargs(leg, base_lots, False)
    if leg["entry_timing"] == "exact_date" and leg.get("entry_date"):
        month_slices = [(from_month, to_month)]
    else:
        month_slices = [(ym, ym) for ym in selected_months]

    trades_by_sym: Dict[str, List[Dict[str, Any]]] = {str(s["symbol"]): [] for s in targets}
    group_by_sym = {str(s["symbol"]): s["group"] for s in targets}
    shared_iv_cache: Dict[Tuple[str, str], Optional[float]] = {}
    lean_cache = month_getter._lean_cache
    all_months = sorted(dates_by_month.keys())
    ym_idx_map = {m: i for i, m in enumerate(all_months)}
    iv_snaps_ram: Dict[str, Dict[str, Dict[str, Optional[float]]]] = {}
    entry_iv_cache: Dict[Tuple[str, str], Optional[float]] = {}
    n_slices = max(1, len(month_slices))
    n_targets = max(1, len(targets))
    total_units = max(1, n_slices * n_targets)

    try:
        for m_idx, (fm, tm) in enumerate(month_slices):
            if progress_callback is not None:
                progress_callback(m_idx * n_targets, total_units, f"Loading {fm} ({m_idx + 1}/{n_slices})...")
            if fm == tm and dates_by_month.get(fm):
                month_getter.ensure_month(fm)
                iv_snaps_ram[fm] = lean_cache.get_month_iv_snaps(store, fm, dates_by_month[fm], month_getter)
            for s_idx, sym_info in enumerate(targets):
                sym = str(sym_info["symbol"])
                res = run_v3_backtest(
                    store, sym, fm, tm,
                    iv_cache=shared_iv_cache,
                    _all_dates=all_dates,
                    _date_to_idx=date_to_idx,
                    _dates_by_month=dates_by_month,
                    _day_getter=month_getter,
                    **kw,
                )
                new_trades = res.get("trades") or []
                if new_trades:
                    _attach_entry_iv_for_trades(sym, new_trades, month_getter, entry_iv_cache)
                    trades_by_sym[sym].extend(new_trades)
                if progress_callback is not None and (s_idx % 5 == 0 or s_idx == n_targets - 1):
                    progress_callback(
                        m_idx * n_targets + s_idx + 1, total_units, f"{fm} ({m_idx + 1}/{n_slices}) · {sym}"
                    )
            if filter_syms is None:
                _trim_heap()

        if selected_months:
            _ensure_trailing_iv_snaps(store, selected_months[0], all_months, ym_idx_map, dates_by_month, month_getter, lean_cache, iv_snaps_ram)
        for sym, tlist in trades_by_sym.items():
            for t in tlist:
                ym_e = str(t.get("entry_date") or "")[:7]
                if ym_e and ym_e not in iv_snaps_ram:
                    iv_snaps_ram[ym_e] = lean_cache.get_month_iv_snaps(store, ym_e, dates_by_month.get(ym_e, []), month_getter)
                t["ivp"] = _compute_sym_ivp_for_date(sym, str(t.get("entry_date") or ""), t.get("iv"), all_months, ym_idx_map, iv_snaps_ram)
    finally:
        month_getter.clear()

    stock_rows: List[Dict[str, Any]] = []
    agg_c = {k: 0.0 for k in CHARGE_KEYS}
    monthly_totals: Dict[str, float] = {}

    for sym_info in targets:
        sym = str(sym_info["symbol"])
        trades_list = trades_by_sym.get(sym) or []
        if not trades_list:
            continue
        sm = _summarize_single(
            trades_list, sym, from_month, to_month, kw["lots"], kw["sl_mult"], kw["sl_mode"]
        )
        if sm["total_trades"] == 0:
            continue
        for k in agg_c:
            agg_c[k] += sm["charges_breakdown"].get(k, 0.0)
        for t in trades_list:
            monthly_totals[t["month"]] = monthly_totals.get(t["month"], 0.0) + t["net_pnl"]

        ivs = [t["iv"] for t in trades_list if t.get("iv") is not None]
        ivps = [t["ivp"] for t in trades_list if t.get("ivp") is not None]
        iv_hvs = [t["iv_hv"] for t in trades_list if t.get("iv_hv") is not None]
        trends = [t["trend_10d"] for t in trades_list if t.get("trend_10d") is not None]

        stock_rows.append({
            "symbol": sym,
            "group": group_by_sym[sym],
            "lot_size": sm["lot_size"],
            "qty": sm["qty"],
            "avg_iv": sm.get("avg_iv"),
            "avg_ivp": sm.get("avg_ivp"),
            "latest_ivp": sm.get("latest_ivp"),
            "total_trades": sm["total_trades"],
            "wins": sm["wins"],
            "losses": sm["losses"],
            "win_rate": sm["win_rate"],
            "sl_hits": sm["sl_hits"],
            "avg_iv": round(sum(ivs) / len(ivs), 1) if ivs else None,
            "avg_ivp": round(sum(ivps) / len(ivps), 1) if ivps else None,
            "avg_iv_hv": round(sum(iv_hvs) / len(iv_hvs), 2) if iv_hvs else None,
            "avg_trend_10d": round(sum(trends) / len(trends), 2) if trends else None,
            "latest_ivp": trades_list[-1].get("ivp") if trades_list else None,
            "gross_pnl": sm["gross_pnl"],
            "total_charges": sm["total_charges"],
            "rec_triggered": sm.get("rec_triggered", 0),
            "rec_net_pnl": sm.get("rec_net_pnl", 0.0),
            "net_pnl": sm["net_pnl"],
            "est_margin": sm["est_margin"],
            "roi_pct": sm["roi_pct"],
            "trades": trades_list,
        })

    if not stock_rows:
        return {"error": "No valid stock trades found.", "is_batch": True, "stocks": [], "summary": {}}

    stock_rows.sort(key=lambda r: r["net_pnl"], reverse=True)
    n_stocks = len(stock_rows)
    n_pass = sum(1 for r in stock_rows if r["net_pnl"] > 0)
    tot_trades = sum(r["total_trades"] for r in stock_rows)
    tot_wins = sum(r["wins"] for r in stock_rows)
    tot_sl = sum(r["sl_hits"] for r in stock_rows)
    tot_rec = sum(r.get("rec_triggered", 0) for r in stock_rows)
    tot_rec_net = round(sum(r.get("rec_net_pnl", 0.0) for r in stock_rows), 2)
    gross = round(sum(r["gross_pnl"] for r in stock_rows), 2)
    charges = round(sum(r["total_charges"] for r in stock_rows), 2)
    net = round(sum(r["net_pnl"] for r in stock_rows), 2)
    margin = round(sum(r["est_margin"] for r in stock_rows), 2)
    roi = round((net / margin * 100.0) if margin > 0 else 0.0, 2)
    agg_c = {k: round(v, 2) for k, v in agg_c.items()}

    cum = peak = max_dd = 0.0
    curve = []
    for ym in sorted(monthly_totals.keys()):
        mp = round(monthly_totals[ym], 2)
        cum = round(cum + mp, 2)
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        curve.append({"date": ym, "month": ym, "net_pnl": mp, "cum_net_pnl": cum, "atm_strike": f"{n_stocks} stocks"})

    raw_res = {
        "is_batch": True,
        "scope": scope,
        "scope_label": label,
        "summary": {
            "symbol": label,
            "from_month": from_month,
            "to_month": to_month,
            "lots": kw["lots"],
            "sl_mult": kw["sl_mult"],
            "sl_mode": kw["sl_mode"],
            "total_stocks": n_stocks,
            "profitable_stocks": n_pass,
            "stock_win_rate": round(n_pass / n_stocks * 100.0, 1),
            "total_trades": tot_trades,
            "wins": tot_wins,
            "losses": tot_trades - tot_wins,
            "win_rate": round(tot_wins / tot_trades * 100.0, 1) if tot_trades else 0.0,
            "sl_hits": tot_sl,
            "rec_triggered": tot_rec,
            "rec_net_pnl": tot_rec_net,
            "gross_pnl": gross,
            "total_charges": charges,
            "net_pnl": net,
            "avg_net_pnl": round(net / n_stocks, 2),
            "max_drawdown": round(max_dd, 2),
            "est_margin": margin,
            "roi_pct": roi,
            "charges_breakdown": agg_c,
            "equity_curve": curve,
        },
        "stocks": stock_rows,
    }
    return enrich_single_or_batch_result(raw_res)


def run_v3_1_batch_backtest(
    store: BhavcopyStore,
    scope: str,
    from_month: str,
    to_month: str,
    *,
    legs: List[Dict[str, Any]],
    base_lots: int = 1,
    include_iv_metrics: bool = False,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Run 1 or N combined strategy legs across NIFTY 50 or all F&O stocks with bounded RAM."""
    if not legs:
        return {"error": "At least one strategy leg is required.", "is_batch": True, "stocks": [], "summary": {}}

    if not store.index or not store.index.symbols:
        return {"error": "No symbols found.", "is_batch": True, "is_combo": True, "stocks": [], "summary": {}}

    norm_legs = [normalize_leg_spec(leg, i) for i, leg in enumerate(legs)]

    if scope == "nifty50":
        targets = [s for s in store.index.symbols if s.get("is_nifty50")]
        label = "All NIFTY 50 Stocks"
    elif scope == "all_stocks":
        targets = [s for s in store.index.symbols if s.get("group") != "Index"]
        label = "All F&O Stocks"
    else:
        targets = list(store.index.symbols)
        label = "All Symbols"

    if from_month > to_month:
        from_month, to_month = to_month, from_month

    selected_months = [
        m["key"] for m in store.index.months
        if from_month <= m["key"] <= to_month
    ]
    all_dates = sorted(store.index.files_by_date.keys())
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    dates_by_month: Dict[str, List[str]] = {}
    for d in all_dates:
        dates_by_month.setdefault(d[:7], []).append(d)

    lean_cache = _get_lean_v31_cache(store)
    target_set = {str(s["symbol"]) for s in targets}
    filter_syms = target_set if scope == "nifty50" else None
    filter_key = "nifty50" if scope == "nifty50" else "ALL"
    max_ram_months = 3 if filter_syms is not None else 2
    month_getter = _BoundedMonthGetter(
        lean_cache, store, dates_by_month, filter_syms=filter_syms, max_months=max_ram_months, filter_key=filter_key
    )

    if len(norm_legs) == 1:
        return _run_single_leg_batch_lean(
            store, scope, label, targets, from_month, to_month,
            selected_months, all_dates, date_to_idx, dates_by_month, month_getter,
            norm_legs[0], base_lots, include_iv_metrics, filter_syms, progress_callback,
        )

    shared_iv_cache: Dict[Tuple[str, str], Optional[float]] = {}
    trades_by_sym_leg: Dict[str, List[List[Dict[str, Any]]]] = {
        str(s["symbol"]): [[] for _ in norm_legs] for s in targets
    }
    group_by_sym = {str(s["symbol"]): s["group"] for s in targets}
    all_months = sorted(dates_by_month.keys())
    ym_idx_map = {m: i for i, m in enumerate(all_months)}
    iv_snaps_ram: Dict[str, Dict[str, Dict[str, Optional[float]]]] = {}
    entry_iv_cache: Dict[Tuple[str, str], Optional[float]] = {}

    n_months = max(1, len(selected_months))
    n_targets = max(1, len(targets))
    n_legs = len(norm_legs)
    total_units = max(1, n_months * n_targets * n_legs)
    done_units = 0

    try:
        for ym in selected_months:
            if dates_by_month.get(ym):
                month_getter.ensure_month(ym)
                iv_snaps_ram[ym] = lean_cache.get_month_iv_snaps(store, ym, dates_by_month[ym], month_getter)
            for s_idx, sym_info in enumerate(targets):
                sym = str(sym_info["symbol"])
                for leg_idx, leg in enumerate(norm_legs):
                    kw = _leg_run_kwargs(leg, base_lots, False)
                    fm, tm = (from_month, to_month) if leg["entry_timing"] == "exact_date" else (ym, ym)
                    if leg["entry_timing"] == "exact_date" and ym != selected_months[0]:
                        done_units += 1
                        continue
                    res = run_v3_backtest(
                        store, sym, fm, tm,
                        iv_cache=shared_iv_cache,
                        _all_dates=all_dates,
                        _date_to_idx=date_to_idx,
                        _dates_by_month=dates_by_month,
                        _day_getter=month_getter,
                        **kw,
                    )
                    new_trades = res.get("trades") or []
                    if new_trades:
                        _attach_entry_iv_for_trades(sym, new_trades, month_getter, entry_iv_cache)
                        trades_by_sym_leg[sym][leg_idx].extend(new_trades)
                    done_units += 1
                if progress_callback is not None and (s_idx % 4 == 0 or s_idx == n_targets - 1):
                    progress_callback(done_units, total_units, f"{ym} · {sym} ({n_legs} legs)")
            if filter_syms is None:
                _trim_heap()

        if selected_months:
            _ensure_trailing_iv_snaps(store, selected_months[0], all_months, ym_idx_map, dates_by_month, month_getter, lean_cache, iv_snaps_ram)
        for sym, leg_lists in trades_by_sym_leg.items():
            for tlist in leg_lists:
                for t in tlist:
                    ym_e = str(t.get("entry_date") or "")[:7]
                    if ym_e and ym_e not in iv_snaps_ram:
                        iv_snaps_ram[ym_e] = lean_cache.get_month_iv_snaps(store, ym_e, dates_by_month.get(ym_e, []), month_getter)
                    t["ivp"] = _compute_sym_ivp_for_date(sym, str(t.get("entry_date") or ""), t.get("iv"), all_months, ym_idx_map, iv_snaps_ram)
    finally:
        month_getter.clear()

    stock_rows: List[Dict[str, Any]] = []
    agg_c = {k: 0.0 for k in CHARGE_KEYS}
    monthly_totals: Dict[str, float] = {}
    monthly_leg_totals: Dict[str, List[float]] = {}
    all_cycle_pnls: List[float] = []
    leg_agg = [
        {"net_pnl": 0.0, "gross_pnl": 0.0, "total_charges": 0.0, "trades": 0, "wins": 0, "losses": 0, "sl_hits": 0, "margin_sum": 0.0, "pnls": []}
        for _ in norm_legs
    ]

    for sym_info in targets:
        sym = str(sym_info["symbol"])
        leg_lists = trades_by_sym_leg[sym]
        if not any(leg_lists):
            continue
        comb = _combine_symbol_trades(sym, norm_legs, leg_lists, from_month, to_month, base_lots)
        if "error" in comb or not comb.get("trades"):
            continue
        sm = comb["summary"]
        ctrades = comb["trades"]
        for ck in CHARGE_KEYS:
            agg_c[ck] += float(sm["charges_breakdown"].get(ck) or 0.0)
        for ct in ctrades:
            all_cycle_pnls.append(float(ct["net_pnl"]))
            m = ct["month"]
            monthly_totals[m] = monthly_totals.get(m, 0.0) + float(ct["net_pnl"])
            lt = monthly_leg_totals.setdefault(m, [0.0 for _ in norm_legs])
            for li, cell in enumerate(ct["legs"]):
                if cell is not None:
                    lt[li] += float(cell["net_pnl"])

        leg_nets = []
        for li, lsm in enumerate(sm["leg_summaries"]):
            leg_nets.append(lsm["net_pnl"])
            leg_agg[li]["net_pnl"] += lsm["net_pnl"]
            leg_agg[li]["gross_pnl"] += lsm["gross_pnl"]
            leg_agg[li]["total_charges"] += lsm["total_charges"]
            leg_agg[li]["trades"] += lsm["total_trades"]
            leg_agg[li]["wins"] += lsm["wins"]
            leg_agg[li]["losses"] += lsm["losses"]
            leg_agg[li]["sl_hits"] += lsm["sl_hits"]
            leg_agg[li]["margin_sum"] += lsm["est_margin"]
            leg_agg[li]["pnls"].extend(float(t["net_pnl"]) for t in leg_lists[li])

        stock_rows.append({
            "symbol": sym,
            "group": group_by_sym[sym],
            "lot_size": sm["lot_size"],
            "qty": sm["qty"],
            "avg_iv": sm.get("avg_iv"),
            "avg_ivp": sm.get("avg_ivp"),
            "latest_ivp": sm.get("latest_ivp"),
            "total_trades": sm["total_trades"],
            "wins": sm["wins"],
            "losses": sm["losses"],
            "win_rate": sm["win_rate"],
            "sl_hits": sm["sl_hits"],
            "total_profit": sm["total_profit"],
            "total_loss": sm["total_loss"],
            "gross_pnl": sm["gross_pnl"],
            "total_charges": sm["total_charges"],
            "net_pnl": sm["net_pnl"],
            "est_margin": sm["est_margin"],
            "roi_pct": sm["roi_pct"],
            "leg_nets": leg_nets,
            "trades": ctrades,
        })

    if not stock_rows:
        return {"error": "No valid stock trades found.", "is_batch": True, "is_combo": True, "stocks": [], "summary": {}}

    stock_rows.sort(key=lambda r: r["net_pnl"], reverse=True)
    n_stocks = len(stock_rows)
    n_pass = sum(1 for r in stock_rows if r["net_pnl"] > 0)
    win_stock_pnl = round(sum(r["net_pnl"] for r in stock_rows if r["net_pnl"] > 0), 2)
    loss_stock_pnl = round(sum(r["net_pnl"] for r in stock_rows if r["net_pnl"] <= 0), 2)
    tot_trades = sum(r["total_trades"] for r in stock_rows)
    tot_wins = sum(r["wins"] for r in stock_rows)
    tot_sl = sum(r["sl_hits"] for r in stock_rows)
    gross = round(sum(r["gross_pnl"] for r in stock_rows), 2)
    charges = round(sum(r["total_charges"] for r in stock_rows), 2)
    net = round(sum(r["net_pnl"] for r in stock_rows), 2)
    margin = round(sum(r["est_margin"] for r in stock_rows), 2)
    roi = round((net / margin * 100.0) if margin > 0 else 0.0, 2)
    agg_c = {k: round(v, 2) for k, v in agg_c.items()}
    pl_all = _compute_profit_loss_metrics(all_cycle_pnls)

    cum = peak = max_dd = 0.0
    leg_cum = [0.0 for _ in norm_legs]
    curve = []
    for ym in sorted(monthly_totals.keys()):
        mp = round(monthly_totals[ym], 2)
        cum = round(cum + mp, 2)
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        ml = monthly_leg_totals.get(ym) or [0.0 for _ in norm_legs]
        leg_cum = [round(leg_cum[i] + ml[i], 2) for i in range(n_legs)]
        curve.append({
            "date": ym,
            "month": ym,
            "net_pnl": mp,
            "cum_net_pnl": cum,
            "leg_cum_pnls": list(leg_cum),
            "atm_strike": f"{n_stocks} stocks",
        })

    leg_summaries = []
    for li, (leg, ag) in enumerate(zip(norm_legs, leg_agg)):
        l_pl = _compute_profit_loss_metrics(ag["pnls"])
        lm = round(ag["margin_sum"], 2)
        lnet = round(ag["net_pnl"], 2)
        leg_summaries.append({
            "leg_idx": li,
            "name": leg["name"],
            "side": leg["side"],
            "lots_mult": leg["lots_mult"],
            "total_trades": ag["trades"],
            "wins": ag["wins"],
            "losses": ag["losses"],
            "win_rate": round(ag["wins"] / ag["trades"] * 100.0, 1) if ag["trades"] else 0.0,
            "sl_hits": ag["sl_hits"],
            "gross_pnl": round(ag["gross_pnl"], 2),
            "total_charges": round(ag["total_charges"], 2),
            "net_pnl": lnet,
            "est_margin": lm,
            "roi_pct": round((lnet / lm * 100.0) if lm > 0 else 0.0, 2),
            **l_pl,
        })

    if progress_callback is not None:
        progress_callback(total_units, total_units, f"Combined {n_stocks} stocks across {n_legs} legs")

    return {
        "is_batch": True,
        "is_combo": True,
        "scope": scope,
        "scope_label": label,
        "summary": {
            "symbol": label,
            "from_month": from_month,
            "to_month": to_month,
            "lots": base_lots,
            "leg_count": n_legs,
            "total_stocks": n_stocks,
            "profitable_stocks": n_pass,
            "losing_stocks": n_stocks - n_pass,
            "stock_win_rate": round(n_pass / n_stocks * 100.0, 1),
            "winning_stocks_pnl": win_stock_pnl,
            "losing_stocks_pnl": loss_stock_pnl,
            "total_trades": tot_trades,
            "wins": tot_wins,
            "losses": tot_trades - tot_wins,
            "win_rate": round(tot_wins / tot_trades * 100.0, 1) if tot_trades else 0.0,
            "sl_hits": tot_sl,
            "gross_pnl": gross,
            "total_charges": charges,
            "net_pnl": net,
            "avg_net_pnl": round(net / n_stocks, 2),
            "max_drawdown": round(max_dd, 2),
            "est_margin": margin,
            "roi_pct": roi,
            "charges_breakdown": agg_c,
            "equity_curve": curve,
            "leg_summaries": leg_summaries,
            **pl_all,
        },
        "stocks": stock_rows,
    }
