"""Enhanced Short Straddle / Strangle / Iron-Fly Backtester (V2 Cloned Strategy Engine).

Preserves the original backtester.py untouched while adding research-backed overlays ("toppings"):
  - Theta Sweet-Spot Entry (N DTE before Monthly Expiry, e.g. 7 DTE)
  - Profit Target Lock (e.g. exit at 35-40% of entry credit before late-week whipsaws)
  - Optional OTM Strangle Offset (ATM, OTM+1, OTM+2)
  - Optional Iron Fly / Iron Condor Protective Wings
  - Optional Move-Remaining-Leg-to-Cost on First Leg SL
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from backtester import SL_MULTIPLIERS, _compute_sl_setup, _select_atm_strike, pick_monthly_expiry
from bhavcopy_loader import BhavcopyStore
from iv_metrics import compute_entry_metrics
from zerodha_charges import calculate_straddle_charges, estimate_straddle_margin


STRATEGY_PRESETS = [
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
) -> List[Tuple[str, str]]:
    """Return list of (entry_dt, monthly_expiry_dt) pairs across the selected range."""
    all_dates = sorted(store.index.files_by_date.keys()) if store.index else []
    if not all_dates:
        return []

    if entry_timing == "exact_date" and entry_date:
        dt = next((d for d in all_dates if d >= entry_date), None)
        if not dt:
            return []
        d0 = store.get_symbol_day(dt, symbol)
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
        m_dates = [d for d in all_dates if d[:7] == ym]
        if not m_dates:
            continue

        if entry_timing == "dte":
            probe = store.get_symbol_day(m_dates[0], symbol)
            if not probe or not probe.options_by_expiry:
                continue
            exp = pick_monthly_expiry(m_dates[0], list(probe.options_by_expiry.keys()))
            if not exp:
                continue
            up_to_exp = [d for d in all_dates if d <= exp]
            n_dte = max(1, min(20, int(dte_target or 7)))
            if len(up_to_exp) <= n_dte:
                continue
            dt = up_to_exp[-(n_dte + 1)]
            if dt[:7] != ym:
                dt = m_dates[0]
            if dt < exp:
                pairs.append((dt, exp))
        else:
            day_num = max(1, min(28, int(entry_day or 1)))
            dt = next((d for d in m_dates if d >= f"{ym}-{day_num:02d}"), None)
            if not dt:
                continue
            d0 = store.get_symbol_day(dt, symbol)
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
) -> Optional[Dict[str, object]]:
    is_long = side == "long"
    d0 = store.get_symbol_day(entry_dt, symbol)
    if not d0 or expiry not in d0.options_by_expiry:
        return None
    opts0 = d0.options_by_expiry[expiry]
    atm_pick = _select_atm_strike(opts0, d0.underlying_close)
    if not atm_pick:
        return None

    atm, _, _ = atm_pick
    strikes = sorted({k[0] for k in opts0})
    atm_idx = strikes.index(atm)

    ce_idx = min(len(strikes) - 1, atm_idx + max(0, otm_steps))
    pe_idx = max(0, atm_idx - max(0, otm_steps))
    ce_k, pe_k = strikes[ce_idx], strikes[pe_idx]
    ce0, pe0 = opts0.get((ce_k, "CE")), opts0.get((pe_k, "PE"))
    if not ce0 or not pe0 or ce0.close <= 0 or pe0.close <= 0:
        return None

    w_ce_k = w_pe_k = None
    w_ce_e = w_pe_e = 0.0
    if not is_long and wing_steps > 0:
        w_ce_k = strikes[min(len(strikes) - 1, ce_idx + wing_steps)]
        w_pe_k = strikes[max(0, pe_idx - wing_steps)]
        wc0, wp0 = opts0.get((w_ce_k, "CE")), opts0.get((w_pe_k, "PE"))
        if not wc0 or not wp0 or wc0.close <= 0 or wp0.close <= 0:
            return None
        w_ce_e, w_pe_e = wc0.close, wp0.close

    lot_size = ce0.lot_size or d0.lot_size or 1
    qty = lots * lot_size
    ce_e, pe_e = ce0.close, pe0.close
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

    hold_dates = [d for d in all_dates if entry_dt < d <= expiry]
    if exit_before_dte > 0 and len(hold_dates) > exit_before_dte:
        hold_dates = hold_dates[:-exit_before_dte]
    for cur_dt in hold_dates:
        cur = store.get_symbol_day(cur_dt, symbol)
        if not cur:
            continue
        copts = cur.options_by_expiry.get(expiry, {})
        cr, pr = copts.get((ce_k, "CE")), copts.get((pe_k, "PE"))
        if not cr or not pr:
            continue

        exit_dt = cur_dt
        spot_exit = cur.underlying_close

        if w_ce_k is not None:
            wcr, wpr = copts.get((w_ce_k, "CE")), copts.get((w_pe_k, "PE"))
            if wcr:
                w_ce_x = wcr.close
            if wpr:
                w_pe_x = wpr.close

        if use_sl:
            if sl_mode == "per_leg":
                if is_long:
                    if ce_open:
                        if 0 < cr.open <= ce_sl:
                            ce_x = round(cr.open, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                        elif 0 < cr.low <= ce_sl:
                            ce_x = round(ce_sl, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                    if pe_open:
                        if 0 < pr.open <= pe_sl:
                            pe_x = round(pr.open, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                        elif 0 < pr.low <= pe_sl:
                            pe_x = round(pe_sl, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                    if move_to_cost:
                        if not ce_open and pe_open:
                            pe_sl = max(pe_sl, pe_e)
                        if not pe_open and ce_open:
                            ce_sl = max(ce_sl, ce_e)
                else:
                    if ce_open:
                        if cr.open >= ce_sl > 0:
                            ce_x = round(cr.open, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                        elif cr.high >= ce_sl:
                            ce_x = round(ce_sl, 2); ce_exit_dt = cur_dt; ce_sl_hit = True; ce_open = False
                    if pe_open:
                        if pr.open >= pe_sl > 0:
                            pe_x = round(pr.open, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                        elif pr.high >= pe_sl:
                            pe_x = round(pe_sl, 2); pe_exit_dt = cur_dt; pe_sl_hit = True; pe_open = False
                    if move_to_cost:
                        if not ce_open and pe_open:
                            pe_sl = min(pe_sl, pe_e)
                        if not pe_open and ce_open:
                            ce_sl = min(ce_sl, ce_e)

                if not ce_open and not pe_open:
                    exit_reason = "Both Legs SL"
                    break

            elif sl_mode == "x_leg_only":
                x_is_ce = sl_setup["x_leg"] == "CE"
                xr, pr_other = (cr, pr) if x_is_ce else (pr, cr)
                xsl = sl_setup["x_sl"]
                hit_x = False
                if is_long:
                    if 0 < xr.open <= xsl:
                        x_ex = round(xr.open, 2); hit_x = True
                    elif 0 < xr.low <= xsl:
                        x_ex = round(xsl, 2); hit_x = True
                else:
                    if xr.open >= xsl > 0:
                        x_ex = round(xr.open, 2); hit_x = True
                    elif xr.high >= xsl:
                        x_ex = round(xsl, 2); hit_x = True
                if hit_x:
                    y_ex = round(pr_other.close, 2)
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
                open_sum = (cr.open + pr.open) if (cr.open > 0 and pr.open > 0) else 0.0
                close_sum = cr.close + pr.close
                if is_long:
                    best_low_proxy = min(cr.low + pr.high, cr.high + pr.low)
                    if 0 < open_sum <= comb_sl:
                        ce_x, pe_x = round(cr.open, 2), round(pr.open, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL (Gap)"
                        break
                    if close_sum <= comb_sl or (0 < best_low_proxy <= comb_sl):
                        bce = cr.close if close_sum <= comb_sl else cr.low
                        bpe = pr.close if close_sum <= comb_sl else pr.high
                        scale = comb_sl / max(bce + bpe, 1e-6)
                        ce_x, pe_x = round(bce * scale, 2), round(bpe * scale, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL"
                        break
                else:
                    worst_proxy = max(cr.high + pr.low, cr.low + pr.high)
                    if open_sum >= comb_sl:
                        ce_x, pe_x = round(cr.open, 2), round(pr.open, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL (Gap)"
                        break
                    if close_sum >= comb_sl or worst_proxy >= comb_sl:
                        bce = cr.close if close_sum >= comb_sl else cr.high
                        bpe = pr.close if close_sum >= comb_sl else pr.low
                        scale = comb_sl / max(bce + bpe, 1e-6)
                        ce_x, pe_x = round(bce * scale, 2), round(bpe * scale, 2)
                        ce_exit_dt = pe_exit_dt = cur_dt; ce_open = pe_open = False
                        exit_reason = "Combined SL"
                        break

        if ce_open:
            ce_x = round(cr.close, 2); ce_exit_dt = cur_dt
        if pe_open:
            pe_x = round(pr.close, 2); pe_exit_dt = cur_dt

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
        "gross_pnl": round(gross_pnl, 2),
        "charges": charges,
        "net_pnl": round(net_pnl, 2),
        "est_margin": margin,
    }


def run_v2_backtest(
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
    include_iv_metrics: bool = False,
    iv_cache: Optional[Dict[Tuple[str, str], Optional[float]]] = None,
) -> Dict[str, object]:
    """Run V2 strategy backtest for a single symbol."""
    lots = max(1, int(lots or 1))
    side = "long" if str(side).lower() == "long" else "short"
    all_dates = sorted(store.index.files_by_date.keys()) if store.index else []
    pairs = _resolve_entry_dates_v2(
        store, symbol, from_month, to_month,
        entry_timing=entry_timing, dte_target=dte_target,
        entry_day=entry_day, entry_date=entry_date,
    )
    if not pairs:
        return {"error": "No valid entry dates found for the selected parameters.", "trades": [], "summary": {}, "is_batch": False}

    local_iv_cache = iv_cache if iv_cache is not None else {}
    trades: List[Dict[str, object]] = []
    for entry_dt, expiry in pairs:
        t = _run_single_trade_v2(
            store, symbol, entry_dt, expiry, all_dates,
            side=side, lots=lots, sl_mult=sl_mult, use_sl=use_sl, sl_mode=sl_mode,
            otm_steps=otm_steps, wing_steps=wing_steps,
            profit_target_pct=profit_target_pct, move_to_cost=move_to_cost,
            exit_before_dte=exit_before_dte,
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

    return {
        "symbol": symbol, "from_month": from_month, "to_month": to_month,
        "lots": lots, "lot_size": trades[0]["lot_size"], "qty": trades[0]["qty"],
        "sl_mult": sl_mult, "sl_mode": sl_mode,
        "total_trades": n, "wins": wins, "losses": n - wins,
        "win_rate": round(wins / n * 100.0, 1), "sl_hits": sl_hits,
        "gross_pnl": gross, "total_charges": charges_total, "net_pnl": net,
        "avg_net_pnl": round(net / n, 2), "max_drawdown": round(max_dd, 2),
        "est_margin": round(avg_margin, 2), "roi_pct": roi_pct,
        "charges_breakdown": agg_c, "equity_curve": curve,
    }


def run_v2_batch_backtest(
    store: BhavcopyStore,
    scope: str,
    from_month: str,
    to_month: str,
    **kwargs,
) -> Dict[str, object]:
    """Run V2 strategy backtest across NIFTY 50 or all F&O stocks."""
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

    # Outer loop by month so all stocks in a month reuse the bounded 24-day LRU RAM cache
    for fm, tm in month_slices:
        for sym_info in targets:
            sym = str(sym_info["symbol"])
            res = run_v2_backtest(store, sym, fm, tm, **kwargs)
            if res.get("trades"):
                trades_by_sym[sym].extend(res["trades"])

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
            "sl_hits": tot_sl, "gross_pnl": gross, "total_charges": charges, "net_pnl": net,
            "avg_net_pnl": round(net / n_stocks, 2), "max_drawdown": round(max_dd, 2),
            "est_margin": margin, "roi_pct": roi,
            "charges_breakdown": agg_c, "equity_curve": curve,
        },
        "stocks": stock_rows,
    }
