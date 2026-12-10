"""Asymmetric 0-100 Conviction Scoring Engines for Long Straddle and Short Straddle.

Strictly separates Long Straddle edge (cheap implied move + compressed coil + pre-earnings vega ramp)
from Short Straddle edge (overpriced IV + range/pinning + event-free theta).
In backtest mode (`live_research=None`), re-normalizes only causal historical Bhavcopy pillars to 0-100.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional


LONG_THRESHOLD_DEFAULT = 78


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        return None if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return None


def _lin(val: Optional[float], lo: float, hi: float, pts_lo: float, pts_hi: float) -> float:
    if val is None:
        return 0.5 * (pts_lo + pts_hi)
    if lo < hi:
        t = max(0.0, min(1.0, (val - lo) / (hi - lo)))
        return pts_lo + t * (pts_hi - pts_lo)
    t = max(0.0, min(1.0, (lo - val) / (lo - hi)))
    return pts_lo + t * (pts_hi - pts_lo)


def score_long_straddle(
    row: Dict[str, Any],
    live_research: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute Long Straddle 0-100 Conviction Score with 5-pillar breakdown and hard vetoes."""
    ivp = _safe_float(row.get("ivp_252"))
    iv_hv = _safe_float(row.get("long_iv_hv20"))
    raw_iv = _safe_float(row.get("long_iv"))
    imr = _safe_float(row.get("implied_move_ratio_15d"))
    bbw_rk = _safe_float(row.get("bbw_pct_rank120"))
    atr_rk = _safe_float(row.get("atr14_pct_rank120"))
    rng_rk = _safe_float(row.get("rng20_pct_rank120"))
    liq = _safe_float(row.get("liq_pct"))
    dte = int(row.get("long_cal_dte") or 25)
    td_dte = int(row.get("long_td_dte") or 18)
    strad_pct = float(row.get("long_strad_pct") or 5.0)
    ret5_abs = abs(float(row.get("ret_5d") or 0.0))

    warnings: List[str] = []
    edges: List[str] = []

    # Pillar 1: Volatility Mispricing (30 pts — Goyal-Saretto edge)
    p1_ivp = _lin(ivp, 58.0, 15.0, 0.0, 14.0)
    p1_ratio = _lin(iv_hv, 1.22, 0.82, 0.0, 16.0)
    p1 = p1_ivp + p1_ratio
    if raw_iv is not None and raw_iv > 38.0:
        pen = min(12.0, (raw_iv - 38.0) * 0.6)
        p1 = max(0.0, p1 - pen)
        warnings.append(f"High raw ATM IV ({raw_iv:.1f}%) post-shock risk (-{pen:.1f} pts)")
    if ivp is not None and ivp <= 25.0:
        edges.append(f"Compressed IVP {ivp:.0f}%")
    if iv_hv is not None and iv_hv <= 0.92:
        edges.append(f"Cheap IV/HV {iv_hv:.2f}×")

    # Pillar 2: Implied Move Discount (20 pts)
    p2 = _lin(imr, 1.06, 0.60, 0.0, 20.0)
    if imr is not None:
        if imr <= 0.85:
            edges.append(f"Discounted Hurdle ({imr:.2f}× 75th-p move)")
        elif imr >= 1.05:
            warnings.append(f"Overpriced straddle hurdle ({imr:.2f}× > 1.05× realized 75th-p)")

    # Pillar 3: Coiled Compression / Breakout Energy (20 pts)
    p3 = (
        _lin(bbw_rk, 75.0, 12.0, 0.0, 8.0)
        + _lin(rng_rk, 75.0, 12.0, 0.0, 6.0)
        + _lin(atr_rk, 75.0, 12.0, 0.0, 6.0)
    )
    if ret5_abs > 5.0:
        p3 = max(0.0, p3 - 4.0)
        warnings.append(f"Already moved {ret5_abs:.1f}% in 5D (chasing risk)")
    if (bbw_rk is not None and bbw_rk <= 25.0) or (atr_rk is not None and atr_rk <= 25.0):
        edges.append("Tight Volatility Coil")

    # Pillar 5: Liquidity & Structural Hygiene (10 pts)
    p5_liq = _lin(liq, 45.0, 95.0, 0.0, 4.5)
    if 26 <= dte <= 35:
        p5_dte = 5.5
        edges.append(f"Optimal {dte}-DTE Horizon")
    elif 20 <= dte < 26:
        p5_dte = 3.5
    elif 15 <= dte < 20:
        p5_dte = 2.0
    else:
        p5_dte = 0.5
        warnings.append(f"Sub-optimal DTE ({dte}D)")
    p5 = p5_liq + p5_dte

    veto: Optional[str] = None
    pillars: List[Dict[str, Any]] = [
        {
            "name": "Pillar 1 · Volatility Mispricing",
            "pts": round(p1, 1),
            "max": 30,
            "detail": f"252d IVP {ivp:.0f}% · IV/HV20 {iv_hv:.2f}× · Raw IV {raw_iv:.1f}%" if (ivp is not None and iv_hv is not None and raw_iv is not None) else "Partial Vol history",
        },
        {
            "name": "Pillar 2 · Implied Move Discount",
            "pts": round(p2, 1),
            "max": 20,
            "detail": f"Straddle {strad_pct:.2f}% vs 75th-p 15D move ({imr:.2f}× ratio)" if imr is not None else f"Straddle {strad_pct:.2f}%",
        },
        {
            "name": "Pillar 3 · Coiled Compression",
            "pts": round(p3, 1),
            "max": 20,
            "detail": f"ATR rank {atr_rk:.0f}% · BBW rank {bbw_rk:.0f}% · 20D Range rank {rng_rk:.0f}%" if (atr_rk is not None and bbw_rk is not None and rng_rk is not None) else "Warming up coil ranks",
        },
    ]

    if live_research is not None:
        p4 = float(live_research.get("long_catalyst_pts") or 8.0)
        veto = live_research.get("long_veto")
        if live_research.get("exit_mandate"):
            edges.append("Pre-Earnings Vega Ramp")
        pillars.append({
            "name": "Pillar 4 · Live Catalyst & Event Edge",
            "pts": round(p4, 1),
            "max": 20,
            "detail": "; ".join(live_research.get("notes") or ["No catalyst info"])[:110],
        })
        raw_score = p1 + p2 + p3 + p4 + p5
    else:
        raw_score = ((p1 + p2 + p3 + p5) / 80.0) * 100.0

    pillars.append({
        "name": "Pillar 5 · Liquidity & DTE Fit",
        "pts": round(p5, 1),
        "max": 10,
        "detail": f"Liq pct {liq:.0f}% · Expiry {row.get('long_exp')} ({dte} cal / {td_dte} trd DTE)" if liq is not None else f"Expiry {row.get('long_exp')} ({dte}D)",
    })

    # Hygiene caps preventing toxic post-crash / far-DTE straddles from falsely scoring high
    if dte > 35 or dte < 15:
        raw_score = min(raw_score, 56.0)
    if imr is not None and imr >= 1.05:
        raw_score = min(raw_score, 55.0)
    if strad_pct > 10.5 or (raw_iv is not None and raw_iv > 42.0):
        raw_score = min(raw_score, 52.0)
    if veto:
        raw_score = min(raw_score, 25.0)

    return {
        "score": round(max(0.0, min(100.0, raw_score)), 1),
        "veto": veto,
        "pillars": pillars,
        "edges": edges[:3],
        "warnings": warnings[:3],
        "atm_strike": float(row.get("long_atm") or 0.0),
        "expiry": str(row.get("long_exp") or ""),
        "cal_dte": dte,
        "td_dte": td_dte,
        "ce_close": round(float(row.get("long_ce_c") or 0.0), 2),
        "pe_close": round(float(row.get("long_pe_c") or 0.0), 2),
        "straddle_pct": round(strad_pct, 2),
        "atm_iv": round(raw_iv, 1) if raw_iv is not None else None,
        "ivp_252": round(ivp, 0) if ivp is not None else None,
        "iv_hv20": round(iv_hv, 2) if iv_hv is not None else None,
        "implied_move_ratio": round(imr, 2) if imr is not None else None,
    }


def score_short_straddle(
    row: Dict[str, Any],
    live_research: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute Short Straddle 0-100 Conviction Score with 4-pillar breakdown and hard vetoes."""
    ivp = _safe_float(row.get("ivp_252"))
    iv_hv = _safe_float(row.get("short_iv_hv20"))
    raw_iv = _safe_float(row.get("short_iv"))
    er20 = _safe_float(row.get("er_20d"))
    pos20 = _safe_float(row.get("pos_20d"))
    abs10 = _safe_float(row.get("abs_ret_10d"))
    liq = _safe_float(row.get("liq_pct"))
    dte = int(row.get("short_cal_dte") or 12)
    td_dte = int(row.get("short_td_dte") or 9)
    strad_pct = float(row.get("short_strad_pct") or 4.0)

    warnings: List[str] = []
    edges: List[str] = []

    # Pillar 1: Vol Overpricing (35 pts)
    p1_ivp = _lin(ivp, 35.0, 88.0, 2.0, 17.0)
    p1_ratio = _lin(iv_hv, 0.85, 1.35, 2.0, 18.0)
    p1 = p1_ivp + p1_ratio
    if raw_iv is not None:
        if raw_iv < 14.0:
            p1 = max(0.0, p1 - 9.0)
            warnings.append(f"Low raw IV ({raw_iv:.1f}%) — poor theta cushion")
        elif raw_iv > 44.0:
            p1 = max(0.0, p1 - 7.0)
            warnings.append(f"Extreme IV ({raw_iv:.1f}%) — tail shock regime")
    if ivp is not None and ivp >= 70.0:
        edges.append(f"Elevated IVP {ivp:.0f}%")
    if iv_hv is not None and iv_hv >= 1.10:
        edges.append(f"IV Richness {iv_hv:.2f}× HV")

    # Pillar 2: Range / Pinning Structure (25 pts)
    c_dist = abs(pos20 - 0.5) if pos20 is not None else 0.25
    p2 = (
        _lin(er20, 0.55, 0.16, 1.0, 10.0)
        + _lin(c_dist, 0.45, 0.05, 1.0, 8.0)
        + _lin(abs10, 8.0, 1.0, 1.0, 7.0)
    )
    if er20 is not None and er20 <= 0.30:
        edges.append(f"Mean-Reverting ER {er20:.2f}")

    # Pillar 4: Liquidity & Optimal Short DTE Fit (15 pts)
    p4_liq = _lin(liq, 40.0, 95.0, 1.0, 7.5)
    if 7 <= dte <= 15:
        p4_dte = 7.5
        edges.append(f"Sweet-Spot {dte}-DTE Decay")
    elif 15 < dte <= 21:
        p4_dte = 4.5
    else:
        p4_dte = 1.5
    p4 = p4_liq + p4_dte

    veto: Optional[str] = None
    pillars: List[Dict[str, Any]] = [
        {
            "name": "Pillar 1 · Vol Overpricing",
            "pts": round(p1, 1),
            "max": 35,
            "detail": f"252d IVP {ivp:.0f}% · IV/HV20 {iv_hv:.2f}× · Raw IV {raw_iv:.1f}%" if (ivp is not None and iv_hv is not None and raw_iv is not None) else "Partial Vol data",
        },
        {
            "name": "Pillar 2 · Range / Pinning Structure",
            "pts": round(p2, 1),
            "max": 25,
            "detail": f"ER20 {er20:.2f} · Range pos {pos20:.2f} · 10D move {abs10:.1f}%" if (er20 is not None and pos20 is not None and abs10 is not None) else "Warming up trend stats",
        },
    ]

    if live_research is not None:
        p3 = float(live_research.get("short_catalyst_pts") or 20.0)
        veto = live_research.get("short_veto")
        pillars.append({
            "name": "Pillar 3 · Catalyst Safety",
            "pts": round(p3, 1),
            "max": 25,
            "detail": "; ".join(live_research.get("notes") or ["No events in window"])[:110],
        })
        raw_score = p1 + p2 + p3 + p4
    else:
        raw_score = ((p1 + p2 + p4) / 75.0) * 100.0

    pillars.append({
        "name": "Pillar 4 · Liquidity & DTE Fit",
        "pts": round(p4, 1),
        "max": 15,
        "detail": f"Liq pct {liq:.0f}% · Expiry {row.get('short_exp')} ({dte} cal / {td_dte} trd DTE)" if liq is not None else f"Expiry {row.get('short_exp')} ({dte}D)",
    })

    if raw_iv is not None and raw_iv < 13.0:
        raw_score = min(raw_score, 58.0)
    if strad_pct > 11.0:
        raw_score = min(raw_score, 62.0)
    if veto:
        raw_score = min(raw_score, 25.0)

    return {
        "score": round(max(0.0, min(100.0, raw_score)), 1),
        "veto": veto,
        "pillars": pillars,
        "edges": edges[:3],
        "warnings": warnings[:3],
        "atm_strike": float(row.get("short_atm") or 0.0),
        "expiry": str(row.get("short_exp") or ""),
        "cal_dte": dte,
        "td_dte": td_dte,
        "ce_close": round(float(row.get("short_ce_c") or 0.0), 2),
        "pe_close": round(float(row.get("short_pe_c") or 0.0), 2),
        "straddle_pct": round(strad_pct, 2),
        "atm_iv": round(raw_iv, 1) if raw_iv is not None else None,
        "ivp_252": round(ivp, 0) if ivp is not None else None,
        "iv_hv20": round(iv_hv, 2) if iv_hv is not None else None,
        "implied_move_ratio": None,
    }


def evaluate_signal_row(
    row: Dict[str, Any],
    live_research: Optional[Dict[str, Any]] = None,
    threshold: float = LONG_THRESHOLD_DEFAULT,
    focus: str = "auto",
) -> Dict[str, Any]:
    """Evaluate both Long & Short conviction scores and assemble unified verdict object."""
    long_eval = score_long_straddle(row, live_research=live_research)
    short_eval = score_short_straddle(row, live_research=live_research)

    if focus == "long":
        chosen = "long"
    elif focus == "short":
        chosen = "short"
    else:
        l_eff = -1.0 if long_eval["veto"] else long_eval["score"]
        s_eff = -1.0 if short_eval["veto"] else short_eval["score"]
        chosen = "long" if l_eff >= s_eff else "short"

    active = long_eval if chosen == "long" else short_eval
    go_ahead = (active["veto"] is None) and (active["score"] >= threshold)

    return {
        "symbol": str(row.get("symbol") or ""),
        "as_of_date": str(row.get("date") or ""),
        "chosen_side": chosen,
        "go_ahead": go_ahead,
        "long": long_eval,
        "short": short_eval,
        "metrics": {
            "spot": round(float(row.get("spot") or 0.0), 2),
            "lot_size": int(row.get("lot_size") or 1),
            "hv20": round(float(row["hv20"]), 1) if _safe_float(row.get("hv20")) is not None else None,
            "atr_pct_rank": round(float(row["atr14_pct_rank120"]), 0) if _safe_float(row.get("atr14_pct_rank120")) is not None else None,
            "bbw_pct_rank": round(float(row["bbw_pct_rank120"]), 0) if _safe_float(row.get("bbw_pct_rank120")) is not None else None,
        },
        "research": live_research or {
            "is_banned": False,
            "ban_status": "historical",
            "notes": [],
            "headlines": [],
        },
    }
