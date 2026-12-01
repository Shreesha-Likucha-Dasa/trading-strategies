"""Pure-stdlib Black-Scholes Implied Volatility, IV Percentile (IVP), HV20, and Trend metrics."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from backtester import _select_atm_strike, pick_monthly_expiry
from bhavcopy_loader import BhavcopyStore, DaySymbolData


RISK_FREE_RATE = 0.065  # 6.5% annualized MIBOR/T-bill proxy
_INV_SQRT_2 = 1.0 / math.sqrt(2.0)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x * _INV_SQRT_2))


def _bs_price(spot: float, strike: float, t_years: float, r: float, sigma: float, opt_type: str) -> float:
    if spot <= 0 or strike <= 0 or t_years <= 0 or sigma <= 0:
        return 0.0
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    disc = math.exp(-r * t_years)
    if opt_type == "CE":
        return spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2)
    return strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1)


def implied_volatility(
    price: float,
    spot: float,
    strike: float,
    t_years: float,
    opt_type: str,
    r: float = RISK_FREE_RATE,
) -> Optional[float]:
    """Solve Black-Scholes implied volatility (%) via bisection; returns None if below intrinsic."""
    if price <= 0 or spot <= 0 or strike <= 0 or t_years <= 0:
        return None
    disc = math.exp(-r * t_years)
    intrinsic = max(0.0, spot - strike * disc) if opt_type == "CE" else max(0.0, strike * disc - spot)
    if price <= intrinsic + 1e-4:
        return None

    lo, hi = 0.01, 4.0
    p_lo = _bs_price(spot, strike, t_years, r, lo, opt_type)
    p_hi = _bs_price(spot, strike, t_years, r, hi, opt_type)
    if price < p_lo or price > p_hi:
        return None

    for _ in range(28):
        mid = 0.5 * (lo + hi)
        p_mid = _bs_price(spot, strike, t_years, r, mid, opt_type)
        if p_mid < price:
            lo = mid
        else:
            hi = mid
    return round(0.5 * (lo + hi) * 100.0, 2)


def _atm_iv_from_symbol_day(sd: DaySymbolData, trade_date: str) -> Optional[float]:
    if not sd or sd.underlying_close <= 0 or not sd.options_by_expiry:
        return None
    exp = pick_monthly_expiry(trade_date, list(sd.options_by_expiry.keys()))
    if not exp:
        return None
    d_cur = datetime.strptime(trade_date, "%Y-%m-%d").date()
    d_exp = datetime.strptime(exp, "%Y-%m-%d").date()
    cal_days = (d_exp - d_cur).days
    if cal_days < 2:
        later = [e for e in sd.options_by_expiry.keys() if e > exp]
        if later:
            exp = pick_monthly_expiry(later[0], later) or exp
            d_exp = datetime.strptime(exp, "%Y-%m-%d").date()
            cal_days = max(1, (d_exp - d_cur).days)

    t_years = max(1, cal_days) / 365.0
    opts = sd.options_by_expiry.get(exp, {})
    atm_pick = _select_atm_strike(opts, sd.underlying_close)
    if not atm_pick:
        return None
    atm, ce_row, pe_row = atm_pick
    iv_ce = implied_volatility(ce_row.close, sd.underlying_close, atm, t_years, "CE")
    iv_pe = implied_volatility(pe_row.close, sd.underlying_close, atm, t_years, "PE")
    vals = [v for v in (iv_ce, iv_pe) if v is not None]
    if not vals:
        return None
    return round(sum(vals) / len(vals), 2)


def compute_atm_iv_for_day(store: BhavcopyStore, symbol: str, trade_date: str) -> Optional[float]:
    """Compute average ATM CE/PE implied volatility (%) for `symbol` on `trade_date`."""
    vol_map = _get_day_vol_map(store, trade_date)
    entry = vol_map.get(symbol)
    return entry[1] if entry else None


def _get_day_vol_map(store: BhavcopyStore, trade_date: str) -> Dict[str, Tuple[float, Optional[float]]]:
    """Return lightweight {symbol: (spot_close, atm_iv)} for `trade_date`, cached on disk."""
    cached = store._vol_cache.get(trade_date)
    if cached is not None:
        return cached
    if not store.index or trade_date not in store.index.files_by_date:
        return {}
    filepath = store.index.files_by_date[trade_date]
    disk_hit = store.cache.get_daily_vol(filepath)
    if disk_hit is not None:
        store._vol_cache[trade_date] = disk_hit
        return disk_hit

    day_map = store.get_day_loaded(trade_date)
    vol_map: Dict[str, Tuple[float, Optional[float]]] = {}
    for sym, sd in day_map.items():
        if sd.underlying_close > 0:
            vol_map[sym] = (sd.underlying_close, _atm_iv_from_symbol_day(sd, trade_date))
    store.cache.put_daily_vol(filepath, trade_date, vol_map)
    store._vol_cache[trade_date] = vol_map
    return vol_map


def compute_entry_metrics(
    store: BhavcopyStore,
    symbol: str,
    entry_date: str,
    all_dates: List[str],
    iv_cache: Optional[Dict[Tuple[str, str], Optional[float]]] = None,
) -> Dict[str, Optional[float]]:
    """Compute entry ATM IV%, IV Percentile (IVP%), 20D Historical Vol (HV20%), IV/HV, and 10D Trend%."""
    entry_vol = _get_day_vol_map(store, entry_date).get(symbol)
    entry_iv = entry_vol[1] if entry_vol else None
    try:
        idx = all_dates.index(entry_date)
    except ValueError:
        idx = -1

    hv20: Optional[float] = None
    trend_10d: Optional[float] = None
    if idx >= 10:
        closes_20: List[float] = []
        start_20 = max(0, idx - 20)
        for j in range(start_20, idx + 1):
            v = _get_day_vol_map(store, all_dates[j]).get(symbol)
            if v and v[0] > 0:
                closes_20.append(v[0])
        if len(closes_20) >= 11:
            trend_10d = round((closes_20[-1] - closes_20[-11]) / closes_20[-11] * 100.0, 2)
        if len(closes_20) >= 15:
            rets = [math.log(closes_20[i] / closes_20[i - 1]) for i in range(1, len(closes_20))]
            mean_r = sum(rets) / len(rets)
            var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
            hv20 = round(math.sqrt(var_r * 252.0) * 100.0, 2)

    ivp: Optional[float] = None
    if entry_iv is not None and idx >= 5:
        lookback_start = max(0, idx - 252)
        step = 10 if (idx - lookback_start) >= 100 else 5
        hist_ivs: List[float] = []
        for dt in all_dates[lookback_start:idx:step]:
            v = _get_day_vol_map(store, dt).get(symbol)
            if v and v[1] is not None:
                hist_ivs.append(v[1])
        if len(hist_ivs) >= 4:
            below = sum(1 for val in hist_ivs if val <= entry_iv)
            ivp = round(below / len(hist_ivs) * 100.0, 1)

    iv_hv_ratio = round(entry_iv / hv20, 2) if (entry_iv is not None and hv20 and hv20 > 0) else None

    return {
        "iv": entry_iv,
        "ivp": ivp,
        "hv20": hv20,
        "iv_hv": iv_hv_ratio,
        "trend_10d": trend_10d,
    }
