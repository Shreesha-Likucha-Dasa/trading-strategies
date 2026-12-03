"""V3 Enhanced Straddle / Strangle / Iron-Fly & Phoenix Long-Recovery Backtester.

Built directly on top of V2 (leaving backtester.py & backtester_v2.py untouched), adding:
  - MFE Profit-Floor Lock on Long Straddles (locks breakeven+ floor on surviving leg after MFE spike)
  - Optional Early Combined MTM Stop-Loss on Long Straddles
  - SL-Triggered Phoenix Recovery Engine (clubs Same-Month OTM Strangle + 7-DTE Trend-Filtered
    Short Strangle rounds with Whipsaw Guard whenever a Long trade stops out at a loss)
"""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
import hashlib
import math
import os
import pickle
import sqlite3
import threading
import zlib
from typing import Callable, Dict, List, Optional, Set, Tuple

from backtester import SL_MULTIPLIERS, _compute_sl_setup, _select_atm_strike, pick_monthly_expiry
from bhavcopy_loader import BhavcopyStore
from iv_metrics import compute_entry_metrics
from zerodha_charges import (
    BROKERAGE_PER_ORDER,
    GST_RATE,
    NSE_IPFT_RATE,
    NSE_TXN_RATE,
    SEBI_RATE,
    STAMP_BUY_RATE,
    STT_SELL_RATE,
    calculate_straddle_charges,
    estimate_straddle_margin,
)


def _select_atm_v2(exp_options: dict, ref_price: float):
    """Fast ATM strike picker supporting both OptionRow objects and 5-tuples (o,h,l,c,lot)."""
    strikes = sorted({strike for (strike, _) in exp_options.keys()})
    valid = []
    for s in strikes:
        ce = exp_options.get((s, "CE"))
        pe = exp_options.get((s, "PE"))
        if ce is None or pe is None:
            continue
        ce_c = ce[3] if type(ce) is tuple else ce.close
        pe_c = pe[3] if type(pe) is tuple else pe.close
        if ce_c > 0 and pe_c > 0:
            valid.append((s, ce, pe, ce_c, pe_c))
    if not valid:
        return None
    if ref_price > 0:
        best = min(valid, key=lambda item: abs(item[0] - ref_price))
    else:
        best = min(valid, key=lambda item: abs(item[3] - item[4]))
    return best[0], best[1], best[2]


class _SlimOpt:
    """Lightweight option quote wrapper (kept for backward compatibility)."""

    __slots__ = ("open", "high", "low", "close", "lot_size")

    def __init__(self, o: float, h: float, l: float, c: float, lot: int) -> None:
        self.open = o
        self.high = h
        self.low = l
        self.close = c
        self.lot_size = lot


class _SlimDay:
    """Lightweight symbol-day container matching DaySymbolData fields used by V2."""

    __slots__ = ("underlying_close", "lot_size", "options_by_expiry")

    def __init__(self, underlying_close: float, lot_size: int, options_by_expiry: dict) -> None:
        self.underlying_close = underlying_close
        self.lot_size = lot_size
        self.options_by_expiry = options_by_expiry


def _month_sig(store: BhavcopyStore, m_dates: List[str]) -> str:
    h = hashlib.sha256()
    files_by_date = store.index.files_by_date if store.index else {}
    for d in m_dates:
        p = files_by_date.get(d, "")
        try:
            st = os.stat(p)
            h.update(f"{d}|{st.st_mtime_ns}|{st.st_size}\n".encode("utf-8"))
        except OSError:
            h.update(f"{d}|missing\n".encode("utf-8"))
    return h.hexdigest()


class _V2MonthCache:
    """Two-tier (RAM + SQLite) monthly-expiry slim cache for fast V2 re-runs."""

    def __init__(self, db_path: str, max_full_months: int = 16, max_filtered_months: int = 48) -> None:
        self.db_path = os.path.abspath(db_path)
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        self._max_full = max(4, int(max_full_months))
        self._max_filtered = max(8, int(max_filtered_months))
        self._full_ram: OrderedDict[Tuple[str, str], Dict[str, Dict[str, _SlimDay]]] = OrderedDict()
        self._filtered_ram: OrderedDict[Tuple[str, str, str], Dict[str, Dict[str, _SlimDay]]] = OrderedDict()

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
            self._conn.commit()
        return self._conn

    @staticmethod
    def _build_slim_month(store: BhavcopyStore, m_dates: List[str]) -> Dict[str, Dict[str, tuple]]:
        raw_month: Dict[str, Dict[str, tuple]] = {}
        for d in m_dates:
            day_map = store.get_day_loaded(d)
            d_slim: Dict[str, tuple] = {}
            for sym, sd in day_map.items():
                if not sd.options_by_expiry:
                    continue
                exps = sorted(e for e in sd.options_by_expiry if e >= d)
                if not exps:
                    continue
                # Keep last expiry of each future YYYY-MM (exact match for pick_monthly_expiry)
                last_per_ym: Dict[str, str] = {}
                for e in exps:
                    last_per_ym[e[:7]] = e
                keep_exps: Dict[str, dict] = {}
                for e in last_per_ym.values():
                    opts = sd.options_by_expiry[e]
                    keep_exps[e] = {
                        k: (r.open, r.high, r.low, r.close, r.lot_size)
                        for k, r in opts.items()
                    }
                if keep_exps:
                    d_slim[sym] = (sd.underlying_close, sd.lot_size, keep_exps)
            raw_month[d] = d_slim
        return raw_month

    @staticmethod
    def _wrap_month(raw_month: Dict[str, Dict[str, tuple]], filter_syms: Optional[Set[str]] = None) -> Dict[str, Dict[str, _SlimDay]]:
        if filter_syms is None:
            return {
                d: {sym: _SlimDay(tup[0], tup[1], tup[2]) for sym, tup in dmap.items()}
                for d, dmap in raw_month.items()
            }
        return {
            d: {sym: _SlimDay(tup[0], tup[1], tup[2]) for sym, tup in dmap.items() if sym in filter_syms}
            for d, dmap in raw_month.items()
        }

    def get_month(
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

        if filter_syms is not None:
            fkey = (f"{root_path}|{ym}", sig, filter_key)
            with self._lock:
                hit = self._filtered_ram.get(fkey)
                if hit is not None:
                    self._filtered_ram.move_to_end(fkey)
                    return hit

        full_key = (f"{root_path}|{ym}", sig)
        with self._lock:
            raw_month = self._full_ram.get(full_key)
            if raw_month is not None:
                self._full_ram.move_to_end(full_key)

        if raw_month is None:
            sql_key = f"v2t|{root_path}|{ym}"
            blob = None
            with self._lock:
                conn = self._get_conn()
                row = conn.execute(
                    "SELECT month_sig, payload FROM cached_v2_months WHERE cache_key = ?",
                    (sql_key,),
                ).fetchone()
                if row and row[0] == sig:
                    blob = row[1]

            if blob is not None:
                try:
                    raw_month = pickle.loads(zlib.decompress(blob))
                except Exception:
                    raw_month = None

            if raw_month is None:
                raw_month = self._build_slim_month(store, m_dates)
                comp = zlib.compress(pickle.dumps(raw_month, protocol=pickle.HIGHEST_PROTOCOL), level=1)
                with self._lock:
                    conn = self._get_conn()
                    conn.execute(
                        """
                        INSERT INTO cached_v2_months (cache_key, month_sig, payload)
                        VALUES (?, ?, ?)
                        ON CONFLICT(cache_key) DO UPDATE SET
                            month_sig = excluded.month_sig,
                            payload = excluded.payload
                        """,
                        (sql_key, sig, comp),
                    )
                    conn.commit()

            with self._lock:
                self._full_ram[full_key] = raw_month
                self._full_ram.move_to_end(full_key)
                while len(self._full_ram) > self._max_full:
                    self._full_ram.popitem(last=False)

        wrapped = self._wrap_month(raw_month, filter_syms=filter_syms)
        if filter_syms is not None:
            with self._lock:
                self._filtered_ram[fkey] = wrapped
                self._filtered_ram.move_to_end(fkey)
                while len(self._filtered_ram) > self._max_filtered:
                    self._filtered_ram.popitem(last=False)
        return wrapped


def _get_v2_cache(store: BhavcopyStore) -> _V2MonthCache:
    vc = getattr(store, "_v2_month_cache", None)
    if vc is None or vc.db_path != os.path.abspath(store.cache.db_path):
        vc = _V2MonthCache(store.cache.db_path)
        setattr(store, "_v2_month_cache", vc)
    return vc


STRATEGY_PRESETS = [
    {
        "id": "long_phoenix_6",
        "label": "Long V3: Phoenix-6 Recovery (>95% Index WR)",
        "side": "long",
        "entry_timing": "day_of_month",
        "dte_target": 15,
        "entry_day": 1,
        "otm_steps": 0,
        "wing_steps": 0,
        "sl_mult": 0.5,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 0.0,
        "move_to_cost": False,
        "exit_before_dte": 0,
        "mfe_lock_trig": 45.0,
        "mfe_lock_floor": 2.0,
        "comb_sl_pct": 0.0,
        "sl_recovery_rounds": 6,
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
    },
    {
        "id": "long_phoenix_8",
        "label": "Long V3: Phoenix-8 Stock/Index (>90% NIFTY50 WR)",
        "side": "long",
        "entry_timing": "day_of_month",
        "dte_target": 15,
        "entry_day": 1,
        "otm_steps": 0,
        "wing_steps": 0,
        "sl_mult": 0.5,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 0.0,
        "move_to_cost": False,
        "exit_before_dte": 0,
        "mfe_lock_trig": 45.0,
        "mfe_lock_floor": 2.0,
        "comb_sl_pct": 0.0,
        "sl_recovery_rounds": 8,
        "rec_r1_otm": 1,
        "rec_r2_otm": 1,
        "rec_dte": 7,
        "rec_sl_mult": 0.75,
        "rec_r1_pt": 35.0,
        "rec_r2_pt": 40.0,
        "rec_mtc": True,
        "rec_trend_thresh": 3.0,
        "rec_r1_cap": 3,
        "rec_r2_cap": 5,
    },
    {
        "id": "long_1roll_shield",
        "label": "Long V3: 1-Roll 7-DTE Shield (Same + Next Month)",
        "side": "long",
        "entry_timing": "day_of_month",
        "dte_target": 15,
        "entry_day": 1,
        "otm_steps": 0,
        "wing_steps": 0,
        "sl_mult": 0.5,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 0.0,
        "move_to_cost": False,
        "exit_before_dte": 0,
        "mfe_lock_trig": 45.0,
        "mfe_lock_floor": 2.0,
        "comb_sl_pct": 0.0,
        "sl_recovery_rounds": 2,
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
    },
    {
        "id": "long_same_month_shield",
        "label": "Long V3: Same-Month Shield (Zero Roll, 2× Net)",
        "side": "long",
        "entry_timing": "day_of_month",
        "dte_target": 15,
        "entry_day": 1,
        "otm_steps": 0,
        "wing_steps": 0,
        "sl_mult": 0.5,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 0.0,
        "move_to_cost": False,
        "exit_before_dte": 0,
        "mfe_lock_trig": 45.0,
        "mfe_lock_floor": 2.0,
        "comb_sl_pct": 0.0,
        "sl_recovery_rounds": 1,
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
    },
    {
        "id": "dte7_atm_pt40",
        "label": "Short: 7-DTE ATM + 40% Profit Target",
        "side": "short",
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
    },
    {
        "id": "dte7_otm1_pt35",
        "label": "Short: 7-DTE OTM+1 Strangle + 35% PT",
        "side": "short",
        "entry_timing": "dte",
        "dte_target": 7,
        "entry_day": 1,
        "otm_steps": 1,
        "wing_steps": 0,
        "sl_mult": 0.75,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 35.0,
        "move_to_cost": False,
    },
    {
        "id": "day1_ironfly_pt20",
        "label": "Short: Day-1 Iron Fly (Wing±1) + 20% PT",
        "side": "short",
        "entry_timing": "day_of_month",
        "dte_target": 7,
        "entry_day": 1,
        "otm_steps": 0,
        "wing_steps": 1,
        "sl_mult": 0.75,
        "use_sl": False,
        "sl_mode": "per_leg",
        "profit_target_pct": 20.0,
        "move_to_cost": False,
    },
    {
        "id": "day1_long_atm",
        "label": "Long Straddle: Day-1 ATM (Per-Leg SL Y/2)",
        "side": "long",
        "entry_timing": "day_of_month",
        "dte_target": 15,
        "entry_day": 1,
        "otm_steps": 0,
        "wing_steps": 0,
        "sl_mult": 0.5,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 0.0,
        "move_to_cost": False,
        "exit_before_dte": 0,
    },
    {
        "id": "day1_long_atm_exit4",
        "label": "Long Straddle: Day-1 ATM (SL Y/2, Exit 4-DTE)",
        "side": "long",
        "entry_timing": "day_of_month",
        "dte_target": 15,
        "entry_day": 1,
        "otm_steps": 0,
        "wing_steps": 0,
        "sl_mult": 0.5,
        "use_sl": True,
        "sl_mode": "per_leg",
        "profit_target_pct": 0.0,
        "move_to_cost": False,
        "exit_before_dte": 4,
    },
    {
        "id": "day1_long_atm_nosl",
        "label": "Long Straddle: Day-1 ATM (No SL, Expiry)",
        "side": "long",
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
    },
    {
        "id": "custom",
        "label": "Custom Strategy Settings",
    },
]

V2_SL_MULTIPLIERS = [
    {"value": 0.75, "label": "Y × 0.75 (Recommended)"},
    {"value": 0.5, "label": "Y / 2 (0.50×)"},
    {"value": 0.2, "label": "Y × 0.20"},
    {"value": 0.25, "label": "Y / 4 (0.25×)"},
    {"value": 0.3, "label": "Y × 0.30"},
    {"value": 0.4, "label": "Y × 0.40"},
    {"value": 0.6, "label": "Y × 0.60"},
    {"value": 0.85, "label": "Y × 0.85"},
    {"value": 1.0, "label": "Y × 1.00"},
]


def _resolve_entry_dates_v2(
    store: BhavcopyStore,
    symbol: str,
    from_month: str,
    to_month: str,
    *,
    entry_timing: str = "dte",   # "dte" | "day_of_month" | "exact_date"
    dte_target: int = 7,
    entry_day: int = 1,
    entry_date: Optional[str] = None,
    all_dates: Optional[List[str]] = None,
    dates_by_month: Optional[Dict[str, List[str]]] = None,
    day_getter: Optional[Callable[[str, str], object]] = None,
) -> List[Tuple[str, str]]:
    """Return list of (entry_dt, monthly_expiry_dt) pairs across the selected range."""
    if all_dates is None:
        all_dates = sorted(store.index.files_by_date.keys()) if store.index else []
    if not all_dates:
        return []
    get_day = day_getter if day_getter is not None else store.get_symbol_day

    if entry_timing == "exact_date" and entry_date:
        dt = next((d for d in all_dates if d >= entry_date), None)
        if not dt:
            return []
        d0 = get_day(dt, symbol)
        if not d0 or not d0.options_by_expiry:
            return []
        exp = pick_monthly_expiry(dt, list(d0.options_by_expiry.keys()))
        return [(dt, exp)] if exp else []

    if from_month > to_month:
        from_month, to_month = to_month, from_month

    selected_months = [
        m["key"] for m in (store.index.months if store.index else [])
        if from_month <= m["key"] <= to_month
    ]
    pairs: List[Tuple[str, str]] = []

    for ym in selected_months:
        m_dates = dates_by_month.get(ym, []) if dates_by_month is not None else [d for d in all_dates if d[:7] == ym]
        if not m_dates:
            continue

        if entry_timing == "dte":
            probe = get_day(m_dates[0], symbol)
            if not probe or not probe.options_by_expiry:
                continue
            exp = pick_monthly_expiry(m_dates[0], list(probe.options_by_expiry.keys()))
            if not exp:
                continue
            end_i = bisect_right(all_dates, exp)
            n_dte = max(1, min(20, int(dte_target or 7)))
            if end_i <= n_dte:
                continue
            dt = all_dates[end_i - (n_dte + 1)]
            if dt[:7] != ym:
                dt = m_dates[0]
            if dt < exp:
                pairs.append((dt, exp))
        else:
            day_num = max(1, min(28, int(entry_day or 1)))
            dt = next((d for d in m_dates if d >= f"{ym}-{day_num:02d}"), None)
            if not dt:
                continue
            d0 = get_day(dt, symbol)
            if not d0 or not d0.options_by_expiry:
                continue
            exp = pick_monthly_expiry(dt, list(d0.options_by_expiry.keys()))
            if exp and dt <= exp:
                pairs.append((dt, exp))

    return pairs


def _compute_sl_setup_v2(ce_entry: float, pe_entry: float, sl_mult: float, side: str) -> Dict[str, object]:
    if side != "long":
        return _compute_sl_setup(ce_entry, pe_entry, sl_mult)
    if ce_entry >= pe_entry:
        x_leg, x_entry = "CE", ce_entry
        y_leg, y_entry = "PE", pe_entry
    else:
        x_leg, x_entry = "PE", pe_entry
        y_leg, y_entry = "CE", ce_entry

    sl_offset = round(y_entry * sl_mult, 4)
    return {
        "x_leg": x_leg,
        "x_entry": round(x_entry, 2),
        "y_leg": y_leg,
        "y_entry": round(y_entry, 2),
        "sl_offset": round(sl_offset, 2),
        "x_sl": round(max(0.05, x_entry - sl_offset), 2),
        "y_sl": round(max(0.05, y_entry - sl_offset), 2),
        "combined_sl": round(max(0.05, x_entry + y_entry - sl_offset), 2),
    }


def _ohlc_lot(q):
    if type(q) is tuple:
        return q[0], q[1], q[2], q[3], q[4]
    return q.open, q.high, q.low, q.close, q.lot_size


def _calc_legs_charges_dict(legs: List[Tuple[str, float, float, bool]], qty: int) -> Dict[str, float]:
    """Compute itemized Zerodha 2026 charges for any list of (side 'BUY'|'SELL', entry, exit, exp_zero)."""
    sell_val = 0.0
    buy_val = 0.0
    orders = 0
    for leg_side, ep, xp, exp_zero in legs:
        orders += 1
        if not exp_zero:
            orders += 1
        if leg_side == "SELL":
            sell_val += ep * qty
            buy_val += xp * qty
        else:
            buy_val += ep * qty
            sell_val += xp * qty
    turnover = sell_val + buy_val
    brokerage = orders * BROKERAGE_PER_ORDER
    stt = sell_val * STT_SELL_RATE
    exchange_txn = turnover * NSE_TXN_RATE
    ipft = turnover * NSE_IPFT_RATE
    sebi_charges = turnover * SEBI_RATE
    stamp_duty = buy_val * STAMP_BUY_RATE
    gst = (brokerage + exchange_txn + ipft + sebi_charges) * GST_RATE
    total = brokerage + stt + exchange_txn + ipft + sebi_charges + stamp_duty + gst
    return {
        "brokerage": round(brokerage, 2),
        "stt": round(stt, 2),
        "exchange_txn": round(exchange_txn, 2),
        "ipft": round(ipft, 2),
        "sebi_charges": round(sebi_charges, 2),
        "stamp_duty": round(stamp_duty, 2),
        "gst": round(gst, 2),
        "total": round(total, 2),
    }


def _trend_pct_fast(
    sym: str,
    get_day: Callable[[str, str], object],
    dt: str,
    all_dates: List[str],
    date_to_idx: Dict[str, int],
    lookback: int = 7,
) -> float:
    i = date_to_idx.get(dt)
    if i is None:
        return 0.0
    j = max(0, i - lookback)
    d_now = get_day(dt, sym)
    d_prev = get_day(all_dates[j], sym)
    if not d_now or not d_prev or d_prev.underlying_close <= 0:
        return 0.0
    return (d_now.underlying_close - d_prev.underlying_close) / d_prev.underlying_close * 100.0


def _run_short_recovery_round(
    sym: str,
    r_entry_dt: str,
    r_exp: str,
    all_dates: List[str],
    date_to_idx: Dict[str, int],
    get_day: Callable[[str, str], object],
    *,
    base_qty: int,
    rem_loss: float,
    otm_steps: int,
    sl_mult: float,
    pt_pct: float,
    mtc: bool,
    cap_mult: int,
    eff: float,
    trend_thresh: float,
) -> Optional[Dict[str, object]]:
    """Run one causal short strangle / directional-short recovery round."""
    d_rec = get_day(r_entry_dt, sym)
    if not d_rec or r_exp not in d_rec.options_by_expiry:
        return None
    ropts = d_rec.options_by_expiry[r_exp]
    ratm = _select_atm_v2(ropts, d_rec.underlying_close)
    if not ratm:
        return None
    r_atm, _, _ = ratm
    r_strikes = sorted({k[0] for k in ropts})
    r_ai = r_strikes.index(r_atm)
    r_ce_k = r_strikes[min(len(r_strikes) - 1, r_ai + max(0, otm_steps))]
    r_pe_k = r_strikes[max(0, r_ai - max(0, otm_steps))]
    rce0, rpe0 = ropts.get((r_ce_k, "CE")), ropts.get((r_pe_k, "PE"))
    if not rce0 or not rpe0:
        return None
    _, _, _, r_ce_e, _ = _ohlc_lot(rce0)
    _, _, _, r_pe_e, _ = _ohlc_lot(rpe0)
    if r_ce_e <= 0.5 or r_pe_e <= 0.5:
        return None

    sell_ce, sell_pe = True, True
    if trend_thresh > 0.0:
        tr = _trend_pct_fast(sym, get_day, r_entry_dt, all_dates, date_to_idx, lookback=7)
        if tr > trend_thresh:
            sell_ce = False
        elif tr < -trend_thresh:
            sell_pe = False

    net_cr = (r_ce_e if sell_ce else 0.0) + (r_pe_e if sell_pe else 0.0)
    if net_cr <= 0.5:
        return None

    target_per_base_lot = net_cr * max(0.05, eff) * base_qty
    need_mult = (rem_loss * 1.15) / max(1.0, target_per_base_lot)
    r_mult = min(max(1, int(cap_mult)), max(1, int(math.ceil(need_mult))))
    r_qty = base_qty * r_mult

    ref_y = min(r_ce_e, r_pe_e) if (sell_ce and sell_pe) else net_cr
    r_off = ref_y * sl_mult
    r_ce_sl = r_ce_e + r_off
    r_pe_sl = r_pe_e + r_off
    r_ce_open, r_pe_open = sell_ce, sell_pe
    r_ce_x = r_ce_e if sell_ce else 0.0
    r_pe_x = r_pe_e if sell_pe else 0.0
    r_ce_sl_hit = r_pe_sl_hit = False
    r_exit_dt = r_entry_dt
    r_reason = "Exp"

    s_i = bisect_right(all_dates, r_entry_dt)
    e_i = bisect_right(all_dates, r_exp)
    for dt2 in all_dates[s_i:e_i]:
        c2 = get_day(dt2, sym)
        if not c2:
            continue
        co2 = c2.options_by_expiry.get(r_exp, {})
        rcr = co2.get((r_ce_k, "CE")) if sell_ce else None
        rpr = co2.get((r_pe_k, "PE")) if sell_pe else None
        if (sell_ce and not rcr) or (sell_pe and not rpr):
            continue
        r_exit_dt = dt2
        if r_ce_open:
            rco, rch, _, rcc, _ = _ohlc_lot(rcr)
            if rco >= r_ce_sl > 0:
                r_ce_x = rco; r_ce_sl_hit = True; r_ce_open = False
            elif rch >= r_ce_sl:
                r_ce_x = r_ce_sl; r_ce_sl_hit = True; r_ce_open = False
            else:
                r_ce_x = rcc
        if r_pe_open:
            rpo, rph, _, rpc, _ = _ohlc_lot(rpr)
            if rpo >= r_pe_sl > 0:
                r_pe_x = rpo; r_pe_sl_hit = True; r_pe_open = False
            elif rph >= r_pe_sl:
                r_pe_x = r_pe_sl; r_pe_sl_hit = True; r_pe_open = False
            else:
                r_pe_x = rpc
        if mtc and sell_ce and sell_pe:
            if not r_ce_open and r_pe_open:
                r_pe_sl = min(r_pe_sl, r_pe_e)
            if not r_pe_open and r_ce_open:
                r_ce_sl = min(r_ce_sl, r_ce_e)
        if not r_ce_open and not r_pe_open:
            r_reason = "BothSL" if (sell_ce and sell_pe) else "SL"
            break
        cur_r = ((r_ce_e - r_ce_x) if sell_ce else 0.0) + ((r_pe_e - r_pe_x) if sell_pe else 0.0)
        if pt_pct > 0 and cur_r >= net_cr * (pt_pct / 100.0):
            r_reason = f"PT{int(pt_pct)}"
            break

    r_gross = (((r_ce_e - r_ce_x) if sell_ce else 0.0) + ((r_pe_e - r_pe_x) if sell_pe else 0.0)) * r_qty
    r_exp_exit = r_exit_dt == r_exp and not r_reason.startswith("PT")
    r_legs: List[Tuple[str, float, float, bool]] = []
    if sell_ce:
        r_legs.append(("SELL", r_ce_e, r_ce_x, r_exp_exit and not r_ce_sl_hit and r_ce_x <= 0.05))
    if sell_pe:
        r_legs.append(("SELL", r_pe_e, r_pe_x, r_exp_exit and not r_pe_sl_hit and r_pe_x <= 0.05))
    r_chg = _calc_legs_charges_dict(r_legs, r_qty)
    r_net = r_gross - r_chg["total"]
    side_tag = "Strangle" if (sell_ce and sell_pe) else ("Short PE" if sell_pe else "Short CE")
    if otm_steps == 0 and sell_ce and sell_pe:
        side_tag = "ATM Straddle"
    margin_factor = 1.0 if (sell_ce and sell_pe) else 0.65
    r_margin = round(estimate_straddle_margin(r_atm, r_qty) * margin_factor, 2)
    return {
        "entry_date": r_entry_dt,
        "exit_date": r_exit_dt,
        "expiry": r_exp,
        "structure": side_tag,
        "strikes": (f"{int(r_pe_k)}PE/{int(r_ce_k)}CE" if (sell_ce and sell_pe) else (f"{int(r_pe_k)}PE" if sell_pe else f"{int(r_ce_k)}CE")),
        "mult": r_mult,
        "qty": r_qty,
        "reason": ("" if (sell_ce and sell_pe) else ("PE-" if sell_pe else "CE-")) + r_reason,
        "gross_pnl": round(r_gross, 2),
        "charges": r_chg,
        "net_pnl": round(r_net, 2),
        "margin": r_margin,
    }


def _run_single_trade_v2(
    store: BhavcopyStore,
    symbol: str,
    entry_dt: str,
    expiry: str,
    all_dates: List[str],
    *,
    side: str = "short",
    lots: int,
    sl_mult: float,
    use_sl: bool,
    sl_mode: str,
    otm_steps: int,
    wing_steps: int,
    profit_target_pct: float,
    move_to_cost: bool,
    exit_before_dte: int = 0,
    mfe_lock_trig: float = 0.0,
    mfe_lock_floor: float = 2.0,
    comb_sl_pct: float = 0.0,
    sl_recovery_rounds: int = 0,
    rec_r1_otm: int = 1,
    rec_r2_otm: int = 1,
    rec_dte: int = 7,
    rec_sl_mult: float = 0.75,
    rec_r1_pt: float = 35.0,
    rec_r2_pt: float = 40.0,
    rec_mtc: bool = True,
    rec_trend_thresh: float = 2.5,
    rec_r1_cap: int = 3,
    rec_r2_cap: int = 4,
    rec_eff: float = 0.28,
    date_to_idx: Optional[Dict[str, int]] = None,
    day_getter: Optional[Callable[[str, str], object]] = None,
) -> Optional[Dict[str, object]]:
    is_long = side == "long"
    get_day = day_getter if day_getter is not None else store.get_symbol_day
    d0 = get_day(entry_dt, symbol)
    if not d0 or expiry not in d0.options_by_expiry:
        return None
    opts0 = d0.options_by_expiry[expiry]
    atm_pick = _select_atm_v2(opts0, d0.underlying_close)
    if not atm_pick:
        return None

    atm, _, _ = atm_pick
    strikes = sorted({k[0] for k in opts0})
    atm_idx = strikes.index(atm)

    ce_idx = min(len(strikes) - 1, atm_idx + max(0, otm_steps))
    pe_idx = max(0, atm_idx - max(0, otm_steps))
    ce_k, pe_k = strikes[ce_idx], strikes[pe_idx]
    ce0, pe0 = opts0.get((ce_k, "CE")), opts0.get((pe_k, "PE"))
    if not ce0 or not pe0:
        return None
    _, _, _, ce_e, ce0_lot = _ohlc_lot(ce0)
    _, _, _, pe_e, _ = _ohlc_lot(pe0)
    if ce_e <= 0 or pe_e <= 0:
        return None

    w_ce_k = w_pe_k = None
    w_ce_e = w_pe_e = 0.0
    if not is_long and wing_steps > 0:
        w_ce_k = strikes[min(len(strikes) - 1, ce_idx + wing_steps)]
        w_pe_k = strikes[max(0, pe_idx - wing_steps)]
        wc0, wp0 = opts0.get((w_ce_k, "CE")), opts0.get((w_pe_k, "PE"))
        if not wc0 or not wp0:
            return None
        _, _, _, w_ce_e, _ = _ohlc_lot(wc0)
        _, _, _, w_pe_e, _ = _ohlc_lot(wp0)
        if w_ce_e <= 0 or w_pe_e <= 0:
            return None

    lot_size = ce0_lot or d0.lot_size or 1
    qty = lots * lot_size
    sl_setup = _compute_sl_setup_v2(ce_e, pe_e, sl_mult, side)
    ce_sl = sl_setup["x_sl"] if sl_setup["x_leg"] == "CE" else sl_setup["y_sl"]
    pe_sl = sl_setup["x_sl"] if sl_setup["x_leg"] == "PE" else sl_setup["y_sl"]

    ce_open = pe_open = True
    ce_x, pe_x = ce_e, pe_e
    w_ce_x, w_pe_x = w_ce_e, w_pe_e
    ce_exit_dt = pe_exit_dt = entry_dt
    ce_sl_hit = pe_sl_hit = False
    exit_dt = entry_dt
    spot_exit = d0.underlying_close
    exit_reason = "Monthly Expiry" if entry_dt == expiry else "No Follow-up Data"
    entry_base = (ce_e + pe_e) if is_long else ((ce_e + pe_e) - (w_ce_e + w_pe_e))
    peak_comb_pnl = 0.0
    mfe_locked = False

    exit_before_dte = max(0, int(exit_before_dte or 0))
    start_i = bisect_right(all_dates, entry_dt)
    end_i = bisect_right(all_dates, expiry)
    hold_dates = all_dates[start_i:end_i]
    if exit_before_dte > 0:
        if len(hold_dates) > exit_before_dte:
            hold_dates = hold_dates[:-exit_before_dte]
        elif hold_dates:
            hold_dates = []
            exit_reason = f"Exit {exit_before_dte}-DTE"
    for cur_dt in hold_dates:
        cur = get_day(cur_dt, symbol)
        if not cur:
            continue
        copts = cur.options_by_expiry.get(expiry, {})
        cr, pr = copts.get((ce_k, "CE")), copts.get((pe_k, "PE"))
        if not cr or not pr:
            continue

        cr_o, cr_h, cr_l, cr_c, _ = _ohlc_lot(cr)
        pr_o, pr_h, pr_l, pr_c, _ = _ohlc_lot(pr)

        exit_dt = cur_dt
        spot_exit = cur.underlying_close

        if w_ce_k is not None:
            wcr, wpr = copts.get((w_ce_k, "CE")), copts.get((w_pe_k, "PE"))
            if wcr:
                w_ce_x = wcr[3] if type(wcr) is tuple else wcr.close
            if wpr:
                w_pe_x = wpr[3] if type(wpr) is tuple else wpr.close

        if use_sl:
            if sl_mode == "per_leg":
                if is_long:
                    if ce_open:
                        if 0 < cr_o <= ce_sl:
                            ce_x = round(cr_o, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                        elif 0 < cr_l <= ce_sl:
                            ce_x = round(ce_sl, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                    if pe_open:
                        if 0 < pr_o <= pe_sl:
                            pe_x = round(pr_o, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                        elif 0 < pr_l <= pe_sl:
                            pe_x = round(pe_sl, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                    if move_to_cost:
                        if not ce_open and pe_open:
                            pe_sl = max(pe_sl, pe_e)
                        if not pe_open and ce_open:
                            ce_sl = max(ce_sl, ce_e)
                else:
                    if ce_open:
                        if cr_o >= ce_sl > 0:
                            ce_x = round(cr_o, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                        elif cr_h >= ce_sl:
                            ce_x = round(ce_sl, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                    if pe_open:
                        if pr_o >= pe_sl > 0:
                            pe_x = round(pr_o, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                        elif pr_h >= pe_sl:
                            pe_x = round(pe_sl, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                    if move_to_cost:
                        if not ce_open and pe_open:
                            pe_sl = min(pe_sl, pe_e)
                        if not pe_open and ce_open:
                            ce_sl = min(ce_sl, ce_e)

                if not ce_open and not pe_open:
                    exit_reason = "MFE Lock SL" if mfe_locked else "Both Legs SL"
                    break

            elif sl_mode == "x_leg_only":
                x_is_ce = sl_setup["x_leg"] == "CE"
                if x_is_ce:
                    xr_o, xr_h, xr_l, other_c = cr_o, cr_h, cr_l, pr_c
                else:
                    xr_o, xr_h, xr_l, other_c = pr_o, pr_h, pr_l, cr_c
                xsl = sl_setup["x_sl"]
                hit_x = False
                if is_long:
                    if 0 < xr_o <= xsl:
                        x_ex = round(xr_o, 2); hit_x = True
                    elif 0 < xr_l <= xsl:
                        x_ex = round(xsl, 2); hit_x = True
                else:
                    if xr_o >= xsl > 0:
                        x_ex = round(xr_o, 2); hit_x = True
                    elif xr_h >= xsl:
                        x_ex = round(xsl, 2); hit_x = True
                if hit_x:
                    y_ex = round(other_c, 2)
                    if x_is_ce:
                        ce_x, pe_x = x_ex, y_ex; ce_sl_hit = True
                    else:
                        pe_x, ce_x = x_ex, y_ex; pe_sl_hit = True
                    ce_exit_dt = pe_exit_dt = cur_dt
                    ce_open = pe_open = False
                    exit_reason = f"X-Leg ({sl_setup['x_leg']}) SL"
                    break

            else:
                comb_sl = sl_setup["combined_sl"]
                open_sum = (cr_o + pr_o) if (cr_o > 0 and pr_o > 0) else 0.0
                close_sum = cr_c + pr_c
                if is_long:
                    best_low_proxy = min(cr_l + pr_h, cr_h + pr_l)
                    if 0 < open_sum <= comb_sl:
                        ce_x, pe_x = round(cr_o, 2), round(pr_o, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL (Gap)"
                        break
                    if close_sum <= comb_sl or (0 < best_low_proxy <= comb_sl):
                        bce = cr_c if close_sum <= comb_sl else cr_l
                        bpe = pr_c if close_sum <= comb_sl else pr_h
                        scale = comb_sl / max(bce + bpe, 1e-6)
                        ce_x, pe_x = round(bce * scale, 2), round(bpe * scale, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL"
                        break
                else:
                    worst_proxy = max(cr_h + pr_l, cr_l + pr_h)
                    if open_sum >= comb_sl:
                        ce_x, pe_x = round(cr_o, 2), round(pr_o, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL (Gap)"
                        break
                    if close_sum >= comb_sl or worst_proxy >= comb_sl:
                        bce = cr_c if close_sum >= comb_sl else cr_h
                        bpe = pr_c if close_sum >= comb_sl else pr_l
                        scale = comb_sl / max(bce + bpe, 1e-6)
                        ce_x, pe_x = round(bce * scale, 2), round(bpe * scale, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL"
                        break

        if ce_open:
            ce_x = round(cr_c, 2); ce_exit_dt = cur_dt
        if pe_open:
            pe_x = round(pr_c, 2); pe_exit_dt = cur_dt

        if is_long and entry_base > 0:
            cur_comb_pnl = (ce_x - ce_e) + (pe_x - pe_e)
            peak_comb_pnl = max(peak_comb_pnl, cur_comb_pnl)
            if comb_sl_pct > 0 and cur_comb_pnl <= -entry_base * (comb_sl_pct / 100.0):
                ce_open = pe_open = False
                exit_reason = "Comb MTM SL"
                break
            if mfe_lock_trig > 0 and peak_comb_pnl >= entry_base * (mfe_lock_trig / 100.0):
                target_comb = entry_base * (1.0 + mfe_lock_floor / 100.0)
                if ce_open and not pe_open:
                    lock_ce = round(target_comb - pe_x, 2)
                    if lock_ce > ce_sl:
                        ce_sl = lock_ce
                        mfe_locked = True
                elif pe_open and not ce_open:
                    lock_pe = round(target_comb - ce_x, 2)
                    if lock_pe > pe_sl:
                        pe_sl = lock_pe
                        mfe_locked = True

        if profit_target_pct > 0 and entry_base > 0:
            if is_long:
                cur_pnl_pts = (ce_x - ce_e) + (pe_x - pe_e)
            else:
                cur_pnl_pts = (ce_e - ce_x) + (pe_e - pe_x) + (w_ce_x - w_ce_e) + (w_pe_x - w_pe_e)
            if cur_pnl_pts >= entry_base * (profit_target_pct / 100.0):
                exit_reason = f"Profit Target ({int(profit_target_pct)}%)"
                break

    if exit_reason == "No Follow-up Data" and hold_dates:
        if exit_dt == expiry:
            if ce_sl_hit:
                exit_reason = "CE SL + Expiry"
            elif pe_sl_hit:
                exit_reason = "PE SL + Expiry"
            else:
                exit_reason = "Monthly Expiry"
        else:
            early_tag = f"Exit {exit_before_dte}-DTE" if exit_before_dte > 0 else "Period End"
            if ce_sl_hit:
                exit_reason = f"CE SL + {early_tag}"
            elif pe_sl_hit:
                exit_reason = f"PE SL + {early_tag}"
            else:
                exit_reason = early_tag

    is_exp_exit = exit_dt == expiry and "Profit Target" not in exit_reason
    if is_long:
        gross_pnl = ((ce_x - ce_e) + (pe_x - pe_e)) * qty
        charges = calculate_straddle_charges(
            sell_ce=ce_x, sell_pe=pe_x, buy_ce=ce_e, buy_pe=pe_e, qty=qty,
            ce_expired_worthless=(is_exp_exit and not ce_sl_hit and ce_x <= 0.05),
            pe_expired_worthless=(is_exp_exit and not pe_sl_hit and pe_x <= 0.05),
        ).to_dict()
        # Long options require only the premium debit paid (no SPAN margin)
        margin = round((ce_e + pe_e) * qty, 2)
    else:
        short_pts = (ce_e - ce_x) + (pe_e - pe_x)
        wing_pts = (w_ce_x - w_ce_e) + (w_pe_x - w_pe_e)
        gross_pnl = (short_pts + wing_pts) * qty
        charges = calculate_straddle_charges(
            sell_ce=ce_e, sell_pe=pe_e, buy_ce=ce_x, buy_pe=pe_x, qty=qty,
            ce_expired_worthless=(is_exp_exit and not ce_sl_hit and ce_x <= 0.05),
            pe_expired_worthless=(is_exp_exit and not pe_sl_hit and pe_x <= 0.05),
        ).to_dict()
        if w_ce_k is not None:
            w_chg = calculate_straddle_charges(
                sell_ce=w_ce_x, sell_pe=w_pe_x, buy_ce=w_ce_e, buy_pe=w_pe_e, qty=qty,
                ce_expired_worthless=(is_exp_exit and w_ce_x <= 0.05),
                pe_expired_worthless=(is_exp_exit and w_pe_x <= 0.05),
            ).to_dict()
            for k in charges:
                charges[k] = round(charges[k] + w_chg[k], 2)
        margin = round(estimate_straddle_margin(atm, qty) * (0.55 if w_ce_k is not None else 1.0), 2)

    net_pnl = gross_pnl - charges["total"]
    long_gross_pnl = round(gross_pnl, 2)
    long_charges_total = charges["total"]
    long_net_pnl = round(net_pnl, 2)
    rec_details: List[Dict[str, object]] = []
    rec_net_pnl = 0.0
    rec_max_mult = 0
    rec_max_margin = 0.0

    if is_long and sl_recovery_rounds > 0 and net_pnl < 0:
        d_idx_map = date_to_idx if date_to_idx is not None else {d: i for i, d in enumerate(all_dates)}
        cur_date = exit_dt
        cur_exp = expiry
        rnd = 0
        tried_exps: Set[str] = set()

        s_i = bisect_right(all_dates, cur_date)
        e_i = bisect_right(all_dates, cur_exp)
        if (e_i - s_i) >= 3 and cur_exp not in tried_exps:
            tried_exps.add(cur_exp)
            r1 = _run_short_recovery_round(
                symbol, cur_date, cur_exp, all_dates, d_idx_map, get_day,
                base_qty=qty, rem_loss=abs(long_net_pnl),
                otm_steps=rec_r1_otm, sl_mult=rec_sl_mult, pt_pct=rec_r1_pt,
                mtc=rec_mtc, cap_mult=rec_r1_cap, eff=rec_eff, trend_thresh=rec_trend_thresh,
            )
            if r1 is not None:
                r1["round"] = 1
                rec_details.append(r1)
                rec_net_pnl += r1["net_pnl"]
                gross_pnl += r1["gross_pnl"]
                for k in charges:
                    charges[k] = round(charges[k] + r1["charges"][k], 2)
                rec_max_mult = max(rec_max_mult, r1["mult"])
                rec_max_margin = max(rec_max_margin, r1["margin"])
                cur_date = max(cur_date, str(r1["exit_date"]))
                rnd += 1

        while rnd < sl_recovery_rounds and (long_net_pnl + rec_net_pnl) < 0:
            rem_loss = abs(long_net_pnl + rec_net_pnl)
            d_cur = get_day(cur_date, symbol)
            if not d_cur:
                break
            later = sorted(e for e in d_cur.options_by_expiry if e > cur_exp and e not in tried_exps)
            if not later:
                break
            nxt_exp = later[0]
            tried_exps.add(nxt_exp)
            if nxt_exp not in d_idx_map:
                break
            nxt_ei = bisect_right(all_dates, nxt_exp)
            nxt_entry_i = max(bisect_right(all_dates, cur_date), nxt_ei - (max(1, rec_dte) + 1))
            if nxt_entry_i >= nxt_ei - 1:
                cur_exp = nxt_exp
                cur_date = nxt_exp
                continue
            nxt_entry = all_dates[nxt_entry_i]
            r_next = _run_short_recovery_round(
                symbol, nxt_entry, nxt_exp, all_dates, d_idx_map, get_day,
                base_qty=qty, rem_loss=rem_loss,
                otm_steps=rec_r2_otm, sl_mult=rec_sl_mult, pt_pct=rec_r2_pt,
                mtc=rec_mtc, cap_mult=rec_r2_cap, eff=rec_eff, trend_thresh=rec_trend_thresh,
            )
            if r_next is None:
                cur_exp = nxt_exp
                cur_date = nxt_exp
                continue
            r_next["round"] = rnd + 1
            rec_details.append(r_next)
            rec_net_pnl += r_next["net_pnl"]
            gross_pnl += r_next["gross_pnl"]
            for k in charges:
                charges[k] = round(charges[k] + r_next["charges"][k], 2)
            rec_max_mult = max(rec_max_mult, r_next["mult"])
            rec_max_margin = max(rec_max_margin, r_next["margin"])
            cur_exp = nxt_exp
            cur_date = max(nxt_entry, str(r_next["exit_date"]))
            rnd += 1

        net_pnl = long_net_pnl + rec_net_pnl
        margin = round(max(margin, rec_max_margin), 2)
        if rec_details:
            tag = f"+Phoenix({len(rec_details)}R {'OK' if net_pnl > 0 else 'Part'})"
            exit_reason = f"{exit_reason} {tag}"

    return {
        "month": entry_dt[:7],
        "entry_date": entry_dt,
        "exit_date": exit_dt,
        "ce_exit_date": ce_exit_dt,
        "pe_exit_date": pe_exit_dt,
        "expiry": expiry,
        "atm_strike": atm,
        "ce_strike": ce_k,
        "pe_strike": pe_k,
        "wing_ce_strike": w_ce_k,
        "wing_pe_strike": w_pe_k,
        "spot_entry": round(d0.underlying_close, 2),
        "spot_exit": round(spot_exit, 2),
        "lots": lots,
        "lot_size": lot_size,
        "qty": qty,
        "ce_entry": round(ce_e, 2),
        "pe_entry": round(pe_e, 2),
        "ce_exit": round(ce_x, 2),
        "pe_exit": round(pe_x, 2),
        "x_leg": sl_setup["x_leg"],
        "x_entry": sl_setup["x_entry"],
        "y_leg": sl_setup["y_leg"],
        "y_entry": sl_setup["y_entry"],
        "sl_offset": sl_setup["sl_offset"],
        "x_sl": sl_setup["x_sl"],
        "y_sl": sl_setup["y_sl"],
        "combined_sl": sl_setup["combined_sl"],
        "ce_sl_hit": ce_sl_hit,
        "pe_sl_hit": pe_sl_hit,
        "sl_hit": ce_sl_hit or pe_sl_hit or ("SL" in exit_reason),
        "exit_reason": exit_reason,
        "long_gross_pnl": long_gross_pnl,
        "long_charges": round(long_charges_total, 2),
        "long_net_pnl": long_net_pnl,
        "rec_net_pnl": round(rec_net_pnl, 2),
        "rec_rounds_used": len(rec_details),
        "rec_max_mult": rec_max_mult,
        "rec_details": rec_details,
        "gross_pnl": round(gross_pnl, 2),
        "charges": charges,
        "net_pnl": round(net_pnl, 2),
        "est_margin": margin,
    }


def run_v3_backtest(
    store: BhavcopyStore,
    symbol: str,
    from_month: str,
    to_month: str,
    *,
    side: str = "short",
    lots: int = 1,
    sl_mult: float = 0.75,
    use_sl: bool = True,
    sl_mode: str = "per_leg",
    entry_timing: str = "dte",
    dte_target: int = 7,
    entry_day: int = 1,
    entry_date: Optional[str] = None,
    otm_steps: int = 0,
    wing_steps: int = 0,
    profit_target_pct: float = 40.0,
    move_to_cost: bool = False,
    exit_before_dte: int = 0,
    mfe_lock_trig: float = 0.0,
    mfe_lock_floor: float = 2.0,
    comb_sl_pct: float = 0.0,
    sl_recovery_rounds: int = 0,
    rec_r1_otm: int = 1,
    rec_r2_otm: int = 1,
    rec_dte: int = 7,
    rec_sl_mult: float = 0.75,
    rec_r1_pt: float = 35.0,
    rec_r2_pt: float = 40.0,
    rec_mtc: bool = True,
    rec_trend_thresh: float = 2.5,
    rec_r1_cap: int = 3,
    rec_r2_cap: int = 4,
    rec_eff: float = 0.28,
    include_iv_metrics: bool = False,
    iv_cache: Optional[Dict[Tuple[str, str], Optional[float]]] = None,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    _all_dates: Optional[List[str]] = None,
    _date_to_idx: Optional[Dict[str, int]] = None,
    _dates_by_month: Optional[Dict[str, List[str]]] = None,
    _day_getter: Optional[Callable[[str, str], object]] = None,
) -> Dict[str, object]:
    """Run V3 strategy backtest for a single symbol."""
    lots = max(1, int(lots or 1))
    side = "long" if str(side).lower() == "long" else "short"
    all_dates = _all_dates if _all_dates is not None else (sorted(store.index.files_by_date.keys()) if store.index else [])
    date_to_idx = _date_to_idx if _date_to_idx is not None else {d: i for i, d in enumerate(all_dates)}
    if _dates_by_month is None:
        _dates_by_month = {}
        for d in all_dates:
            _dates_by_month.setdefault(d[:7], []).append(d)

    if _day_getter is None:
        v2_cache = _get_v2_cache(store)
        sym_set = {symbol}
        month_cache_local: Dict[str, Dict[str, Dict[str, _SlimDay]]] = {}

        def _single_getter(dt: str, sym: str):
            ym = dt[:7]
            mmap = month_cache_local.get(ym)
            if mmap is None:
                m_dates = _dates_by_month.get(ym, [])
                mmap = v2_cache.get_month(store, ym, m_dates, filter_syms=sym_set, filter_key=f"single:{symbol}")
                month_cache_local[ym] = mmap
            return mmap.get(dt, {}).get(sym)

        day_getter = _single_getter
    else:
        day_getter = _day_getter

    pairs = _resolve_entry_dates_v2(
        store, symbol, from_month, to_month,
        entry_timing=entry_timing, dte_target=dte_target,
        entry_day=entry_day, entry_date=entry_date,
        all_dates=all_dates, dates_by_month=_dates_by_month, day_getter=day_getter,
    )
    if not pairs:
        return {"error": "No valid entry dates found for the selected parameters.", "trades": [], "summary": {}, "is_batch": False}

    local_iv_cache = iv_cache if iv_cache is not None else {}
    trades: List[Dict[str, object]] = []
    n_pairs = len(pairs)
    for idx_p, (entry_dt, expiry) in enumerate(pairs):
        if progress_callback is not None:
            progress_callback(idx_p, n_pairs, f"{symbol} · {entry_dt}")
        t = _run_single_trade_v2(
            store, symbol, entry_dt, expiry, all_dates,
            side=side, lots=lots, sl_mult=sl_mult, use_sl=use_sl, sl_mode=sl_mode,
            otm_steps=otm_steps, wing_steps=wing_steps,
            profit_target_pct=profit_target_pct, move_to_cost=move_to_cost,
            exit_before_dte=exit_before_dte,
            mfe_lock_trig=mfe_lock_trig, mfe_lock_floor=mfe_lock_floor,
            comb_sl_pct=comb_sl_pct, sl_recovery_rounds=sl_recovery_rounds,
            rec_r1_otm=rec_r1_otm, rec_r2_otm=rec_r2_otm, rec_dte=rec_dte,
            rec_sl_mult=rec_sl_mult, rec_r1_pt=rec_r1_pt, rec_r2_pt=rec_r2_pt,
            rec_mtc=rec_mtc, rec_trend_thresh=rec_trend_thresh,
            rec_r1_cap=rec_r1_cap, rec_r2_cap=rec_r2_cap, rec_eff=rec_eff,
            date_to_idx=date_to_idx, day_getter=day_getter,
        )
        if t is not None:
            t["side"] = side
            if include_iv_metrics:
                metrics = compute_entry_metrics(store, symbol, entry_dt, all_dates, iv_cache=local_iv_cache)
                t["iv"] = metrics["iv"]
                t["ivp"] = metrics["ivp"]
                t["hv20"] = metrics["hv20"]
                t["iv_hv"] = metrics["iv_hv"]
                t["trend_10d"] = metrics["trend_10d"]
            trades.append(t)

    if progress_callback is not None:
        progress_callback(n_pairs, n_pairs, f"{symbol} · Complete")

    summary = _summarize_single(trades, symbol, from_month, to_month, lots, sl_mult, sl_mode)
    summary["side"] = side
    return {"is_batch": False, "summary": summary, "trades": trades}


def _summarize_single(
    trades: List[Dict[str, object]],
    symbol: str,
    from_month: str,
    to_month: str,
    lots: int,
    sl_mult: float,
    sl_mode: str,
) -> Dict[str, object]:
    n = len(trades)
    if n == 0:
        return {
            "symbol": symbol, "from_month": from_month, "to_month": to_month,
            "lots": lots, "lot_size": 0, "qty": 0, "sl_mult": sl_mult, "sl_mode": sl_mode,
            "total_trades": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "sl_hits": 0,
            "gross_pnl": 0.0, "total_charges": 0.0, "net_pnl": 0.0, "avg_net_pnl": 0.0,
            "max_drawdown": 0.0, "est_margin": 0.0, "roi_pct": 0.0,
            "charges_breakdown": {"brokerage": 0.0, "stt": 0.0, "exchange_txn": 0.0, "ipft": 0.0, "sebi_charges": 0.0, "stamp_duty": 0.0, "gst": 0.0, "total": 0.0},
            "equity_curve": [],
        }

    wins = sum(1 for t in trades if t["net_pnl"] > 0)
    sl_hits = sum(1 for t in trades if t["sl_hit"])
    gross = round(sum(t["gross_pnl"] for t in trades), 2)
    charges_total = round(sum(t["charges"]["total"] for t in trades), 2)
    net = round(sum(t["net_pnl"] for t in trades), 2)

    agg_c = {
        k: round(sum(t["charges"][k] for t in trades), 2)
        for k in ("brokerage", "stt", "exchange_txn", "ipft", "sebi_charges", "stamp_duty", "gst", "total")
    }

    cum = peak = max_dd = 0.0
    curve = []
    for t in trades:
        cum = round(cum + t["net_pnl"], 2)
        if cum > peak:
            peak = cum
        max_dd = max(max_dd, peak - cum)
        curve.append({
            "date": t["exit_date"], "entry_date": t["entry_date"], "month": t["month"],
            "net_pnl": t["net_pnl"], "cum_net_pnl": cum, "atm_strike": t["atm_strike"],
            "expiry": t["expiry"], "exit_reason": t["exit_reason"],
        })

    avg_margin = sum(t["est_margin"] for t in trades) / n
    roi_pct = round((net / avg_margin * 100.0) if avg_margin > 0 else 0.0, 2)
    rec_triggered = sum(1 for t in trades if t.get("rec_rounds_used", 0) > 0)
    rec_total_net = round(sum(t.get("rec_net_pnl", 0.0) for t in trades), 2)

    return {
        "symbol": symbol, "from_month": from_month, "to_month": to_month,
        "lots": lots, "lot_size": trades[0]["lot_size"], "qty": trades[0]["qty"],
        "sl_mult": sl_mult, "sl_mode": sl_mode,
        "total_trades": n, "wins": wins, "losses": n - wins,
        "win_rate": round(wins / n * 100.0, 1), "sl_hits": sl_hits,
        "rec_triggered": rec_triggered, "rec_net_pnl": rec_total_net,
        "gross_pnl": gross, "total_charges": charges_total, "net_pnl": net,
        "avg_net_pnl": round(net / n, 2), "max_drawdown": round(max_dd, 2),
        "est_margin": round(avg_margin, 2), "roi_pct": roi_pct,
        "charges_breakdown": agg_c, "equity_curve": curve,
    }


def run_v3_batch_backtest(
    store: BhavcopyStore,
    scope: str,
    from_month: str,
    to_month: str,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    **kwargs,
) -> Dict[str, object]:
    """Run V3 strategy backtest across NIFTY 50 or all F&O stocks."""
    if not store.index or not store.index.symbols:
        return {"error": "No symbols found.", "is_batch": True, "stocks": [], "summary": {}}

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

    entry_timing = str(kwargs.get("entry_timing") or "dte")
    entry_date = kwargs.get("entry_date")
    if entry_timing == "exact_date" and entry_date:
        month_slices = [(from_month, to_month)]
    else:
        selected_months = [
            m["key"] for m in store.index.months
            if from_month <= m["key"] <= to_month
        ]
        month_slices = [(ym, ym) for ym in selected_months]

    trades_by_sym: Dict[str, List[Dict[str, object]]] = {str(s["symbol"]): [] for s in targets}
    group_by_sym = {str(s["symbol"]): s["group"] for s in targets}

    all_dates = sorted(store.index.files_by_date.keys())
    date_to_idx = {d: i for i, d in enumerate(all_dates)}
    dates_by_month: Dict[str, List[str]] = {}
    for d in all_dates:
        dates_by_month.setdefault(d[:7], []).append(d)

    v2_cache = _get_v2_cache(store)
    target_set = {str(s["symbol"]) for s in targets}
    filter_syms = target_set if scope == "nifty50" else None
    filter_key = "nifty50" if scope == "nifty50" else "ALL"
    month_cache_local: Dict[str, Dict[str, Dict[str, _SlimDay]]] = {}

    def _batch_getter(dt: str, sym: str):
        ym = dt[:7]
        mmap = month_cache_local.get(ym)
        if mmap is None:
            m_dates = dates_by_month.get(ym, [])
            mmap = v2_cache.get_month(store, ym, m_dates, filter_syms=filter_syms, filter_key=filter_key)
            month_cache_local[ym] = mmap
        return mmap.get(dt, {}).get(sym)

    shared_iv_cache: Dict[Tuple[str, str], Optional[float]] = {}
    n_slices = len(month_slices)
    n_targets = len(targets)
    total_units = max(1, n_slices * n_targets)

    # Outer loop by month: preload month once (slim cache) and stream progress
    for m_idx, (fm, tm) in enumerate(month_slices):
        if progress_callback is not None:
            progress_callback(m_idx * n_targets, total_units, f"Loading {fm} ({m_idx + 1}/{n_slices})...")
        if fm == tm:
            m_dates = dates_by_month.get(fm, [])
            if m_dates:
                month_cache_local[fm] = v2_cache.get_month(
                    store, fm, m_dates, filter_syms=filter_syms, filter_key=filter_key
                )
        for s_idx, sym_info in enumerate(targets):
            sym = str(sym_info["symbol"])
            res = run_v3_backtest(
                store, sym, fm, tm,
                iv_cache=shared_iv_cache,
                _all_dates=all_dates,
                _date_to_idx=date_to_idx,
                _dates_by_month=dates_by_month,
                _day_getter=_batch_getter,
                **kwargs,
            )
            if res.get("trades"):
                trades_by_sym[sym].extend(res["trades"])
            if progress_callback is not None and (s_idx % 5 == 0 or s_idx == n_targets - 1):
                progress_callback(
                    m_idx * n_targets + s_idx + 1,
                    total_units,
                    f"{fm} ({m_idx + 1}/{n_slices}) · {sym}",
                )
        # Keep memory bounded if running all_stocks across many months
        if filter_syms is None and len(month_cache_local) > 6:
            month_cache_local.clear()

    stock_rows: List[Dict[str, object]] = []
    agg_c = {k: 0.0 for k in ("brokerage", "stt", "exchange_txn", "ipft", "sebi_charges", "stamp_duty", "gst", "total")}
    monthly_totals: Dict[str, float] = {}

    for sym_info in targets:
        sym = str(sym_info["symbol"])
        trades_list = trades_by_sym.get(sym) or []
        if not trades_list:
            continue
        sm = _summarize_single(
            trades_list, sym, from_month, to_month,
            kwargs.get("lots", 1), kwargs.get("sl_mult", 0.75), kwargs.get("sl_mode", "per_leg"),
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
            "symbol": sym, "group": group_by_sym[sym],
            "lot_size": sm["lot_size"], "qty": sm["qty"],
            "total_trades": sm["total_trades"], "wins": sm["wins"], "losses": sm["losses"],
            "win_rate": sm["win_rate"], "sl_hits": sm["sl_hits"],
            "avg_iv": round(sum(ivs) / len(ivs), 1) if ivs else None,
            "avg_ivp": round(sum(ivps) / len(ivps), 1) if ivps else None,
            "avg_iv_hv": round(sum(iv_hvs) / len(iv_hvs), 2) if iv_hvs else None,
            "avg_trend_10d": round(sum(trends) / len(trends), 2) if trends else None,
            "latest_ivp": trades_list[-1].get("ivp") if trades_list else None,
            "gross_pnl": sm["gross_pnl"], "total_charges": sm["total_charges"],
            "rec_triggered": sm.get("rec_triggered", 0),
            "rec_net_pnl": sm.get("rec_net_pnl", 0.0),
            "net_pnl": sm["net_pnl"], "est_margin": sm["est_margin"], "roi_pct": sm["roi_pct"],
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

    return {
        "is_batch": True,
        "scope": scope,
        "scope_label": label,
        "summary": {
            "symbol": label, "from_month": from_month, "to_month": to_month,
            "lots": kwargs.get("lots", 1), "sl_mult": kwargs.get("sl_mult", 0.75),
            "sl_mode": kwargs.get("sl_mode", "per_leg"),
            "total_stocks": n_stocks, "profitable_stocks": n_pass,
            "stock_win_rate": round(n_pass / n_stocks * 100.0, 1),
            "total_trades": tot_trades, "wins": tot_wins, "losses": tot_trades - tot_wins,
            "win_rate": round(tot_wins / tot_trades * 100.0, 1) if tot_trades else 0.0,
            "sl_hits": tot_sl, "rec_triggered": tot_rec, "rec_net_pnl": tot_rec_net,
            "gross_pnl": gross, "total_charges": charges, "net_pnl": net,
            "avg_net_pnl": round(net / n_stocks, 2), "max_drawdown": round(max_dd, 2),
            "est_margin": margin, "roi_pct": roi,
            "charges_breakdown": agg_c, "equity_curve": curve,
        },
        "stocks": stock_rows,
    }


V3_SL_MULTIPLIERS = V2_SL_MULTIPLIERS
run_v2_backtest = run_v3_backtest
run_v2_batch_backtest = run_v3_batch_backtest
