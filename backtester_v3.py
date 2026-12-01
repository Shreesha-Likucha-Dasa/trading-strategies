"""V3 All-Weather 4-Engine Strategy Backtester (leaves V1 & V2 untouched).

Implements the 4-engine portfolio researched from NSE F&O Bhavcopy data:
  - Engine 1 (E1): BANKNIFTY Monthly DTE ATM Short Straddle (Y*sl_pct SL, PT)
  - Engine 2 (E2): NIFTY Monthly DTE OTM+2 Short Strangle (Y*sl_pct SL, Expiry)
  - Engine 3 (E3): NIFTY Weekly Trend-Filtered Credit Spread / Iron Condor
  - Engine 4 (E4): Diversified NIFTY 50 Calm High-IV/HV OTM Strangles
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from backtester import pick_monthly_expiry
from bhavcopy_loader import BhavcopyStore, DaySymbolData, NIFTY_50_STOCKS
from iv_metrics import implied_volatility
from zerodha_charges import (
    BROKERAGE_PER_ORDER,
    EST_MARGIN_PCT,
    GST_RATE,
    NSE_IPFT_RATE,
    NSE_TXN_RATE,
    SEBI_RATE,
    STAMP_BUY_RATE,
    STT_SELL_RATE,
)

# Known sparse months; also detected dynamically via get_sparse_months() (< 15 trading days or pre-UDiFF Legacy < 2024-08)
SPARSE_MONTHS = {"2025-03", "2025-04", "2025-05", "2025-06", "2025-09", "2025-10", "2025-11", "2025-12"}


def get_sparse_months(store: BhavcopyStore) -> set[str]:
    """Return months that have < 15 trading days or pre-UDiFF Legacy format (< 2024-08)."""
    if not store.index:
        return set(SPARSE_MONTHS)
    counts: Dict[str, int] = defaultdict(int)
    for d in store.index.files_by_date:
        counts[d[:7]] += 1
    sparse = set(SPARSE_MONTHS)
    for ym, cnt in counts.items():
        if cnt < 15 or ym < "2024-08":
            sparse.add(ym)
    return sparse

V3_PRESETS = [
    {
        "id": "tier4_all_weather",
        "label": "Tier 4: All-Weather 4-Engine (E1+E2+E3+E4)",
        "desc": "0/14 losing months · ~₹21.4L margin · Diversified Index + Weekly + Top-10 NIFTY50",
        "e1_on": True, "e1_lots": 1,
        "e2_on": True, "e2_lots": 1,
        "e3_on": True, "e3_lots": 1,
        "e4_on": True, "e4_lots": 1,
    },
    {
        "id": "tier3_index_trio",
        "label": "Tier 3: Index Trio (E1+E2+E3)",
        "desc": "Highest ROI% (~47% ann.) · ~₹8.5L margin · Index-only monthly + weekly",
        "e1_on": True, "e1_lots": 1,
        "e2_on": True, "e2_lots": 1,
        "e3_on": True, "e3_lots": 1,
        "e4_on": False, "e4_lots": 1,
    },
    {
        "id": "tier2_index_duo",
        "label": "Tier 2: Index Core Duo (E1+E2)",
        "desc": "0/14 losing months · ~₹7.4L margin · Pure 14-DTE BANKNIFTY + NIFTY",
        "e1_on": True, "e1_lots": 1,
        "e2_on": True, "e2_lots": 1,
        "e3_on": False, "e3_lots": 1,
        "e4_on": False, "e4_lots": 1,
    },
    {
        "id": "e1_only",
        "label": "Engine 1 Only: BANKNIFTY 14-DTE ATM",
        "desc": "~₹3.8L margin · 0/14 losing months",
        "e1_on": True, "e1_lots": 1, "e2_on": False, "e2_lots": 1, "e3_on": False, "e3_lots": 1, "e4_on": False, "e4_lots": 1,
    },
    {
        "id": "e2_only",
        "label": "Engine 2 Only: NIFTY 14-DTE OTM+2",
        "desc": "~₹3.6L margin · 0/14 losing months",
        "e1_on": False, "e1_lots": 1, "e2_on": True, "e2_lots": 1, "e3_on": False, "e3_lots": 1, "e4_on": False, "e4_lots": 1,
    },
    {
        "id": "e3_only",
        "label": "Engine 3 Only: NIFTY Weekly Trend Spread",
        "desc": "~₹1.1L margin · >115% ann. ROI",
        "e1_on": False, "e1_lots": 1, "e2_on": False, "e2_lots": 1, "e3_on": True, "e3_lots": 1, "e4_on": False, "e4_lots": 1,
    },
    {
        "id": "e4_only",
        "label": "Engine 4 Only: Top-10 NIFTY50 Calm IV/HV",
        "desc": "~₹12.9L margin · Diversified stock strangles",
        "e1_on": False, "e1_lots": 1, "e2_on": False, "e2_lots": 1, "e3_on": False, "e3_lots": 1, "e4_on": True, "e4_lots": 1,
    },
]


def _calc_multi_leg_charges(legs: List[Tuple[str, float, float, bool]], qty: int) -> float:
    sell_val = 0.0
    buy_val = 0.0
    orders = 0
    for side, ep, xp, exp_zero in legs:
        orders += 1
        if not exp_zero:
            orders += 1
        if side == "SELL":
            sell_val += ep * qty
            buy_val += xp * qty
        else:
            buy_val += ep * qty
            sell_val += xp * qty
    turnover = sell_val + buy_val
    brokerage = orders * BROKERAGE_PER_ORDER
    stt = sell_val * STT_SELL_RATE
    exch = turnover * NSE_TXN_RATE
    ipft = turnover * NSE_IPFT_RATE
    sebi = turnover * SEBI_RATE
    stamp = buy_val * STAMP_BUY_RATE
    gst = (brokerage + exch + ipft + sebi) * GST_RATE
    return brokerage + stt + exch + ipft + sebi + stamp + gst


def _select_atm_liquid(opts: dict, spot: float, min_vol: int = 100):
    strikes = sorted({k[0] for k in opts})
    valid = []
    for s in strikes:
        ce, pe = opts.get((s, "CE")), opts.get((s, "PE"))
        if ce and pe and ce.close > 0.5 and pe.close > 0.5 and ce.volume >= min_vol and pe.volume >= min_vol:
            valid.append((s, ce, pe))
    if not valid:
        return None
    return min(valid, key=lambda x: abs(x[0] - spot))


def _load_slice(
    store: BhavcopyStore,
    dates: List[str],
    need_bn: bool,
    need_nf: bool,
    need_stk: bool,
) -> Tuple[Dict[str, Dict[str, DaySymbolData]], Dict[str, Dict[str, DaySymbolData]]]:
    idx_data: Dict[str, Dict[str, DaySymbolData]] = {"BANKNIFTY": {}, "NIFTY": {}}
    stk_data: Dict[str, Dict[str, DaySymbolData]] = defaultdict(dict)
    targets = set()
    if need_bn:
        targets.add("BANKNIFTY")
    if need_nf:
        targets.add("NIFTY")
    if need_stk:
        targets |= set(NIFTY_50_STOCKS)

    for d in dates:
        day_map = store._load_full_day(d)
        for sym in targets:
            sd = day_map.get(sym)
            if sd is not None:
                if sym in idx_data:
                    idx_data[sym][d] = sd
                else:
                    stk_data[sym][d] = sd
    return idx_data, stk_data


def _run_monthly_index(
    engine_id: str,
    symbol: str,
    sym_days: Dict[str, DaySymbolData],
    dates: List[str],
    eval_months: List[str],
    *,
    dte_td: int,
    otm_steps: int,
    sl_pct: float,
    pt_pct: float,
    lots: int,
    sl_slip_pct: float,
    leg_slip_pct: float,
) -> Tuple[Dict[str, float], List[dict], List[float]]:
    date_idx = {d: i for i, d in enumerate(dates)}
    monthly = {m: 0.0 for m in eval_months}
    margins: List[float] = []
    trades: List[dict] = []

    for ym in eval_months:
        m_dates = [d for d in dates if d[:7] == ym]
        if not m_dates:
            continue
        d_probe = sym_days.get(m_dates[0])
        if not d_probe or not d_probe.options_by_expiry:
            continue
        exp = pick_monthly_expiry(m_dates[0], list(d_probe.options_by_expiry.keys()))
        if not exp or exp not in date_idx:
            continue
        ei = date_idx[exp]
        entry_i = max(date_idx[m_dates[0]], ei - dte_td)
        entry_dt = dates[entry_i]
        d0 = sym_days.get(entry_dt)
        if not d0 or exp not in d0.options_by_expiry:
            continue
        opts0 = d0.options_by_expiry[exp]
        atm_pick = _select_atm_liquid(opts0, d0.underlying_close, min_vol=100)
        if not atm_pick:
            continue
        atm, _, _ = atm_pick
        strikes = sorted({k[0] for k in opts0})
        ai = strikes.index(atm)
        ce_k = strikes[min(len(strikes) - 1, ai + otm_steps)]
        pe_k = strikes[max(0, ai - otm_steps)]
        ce0, pe0 = opts0.get((ce_k, "CE")), opts0.get((pe_k, "PE"))
        if not ce0 or not pe0 or ce0.volume < 100 or pe0.volume < 100:
            continue

        qty = lots * (ce0.lot_size or d0.lot_size or 1)
        ce_e, pe_e = ce0.close, pe0.close
        off = min(ce_e, pe_e) * sl_pct
        ce_sl, pe_sl = ce_e + off, pe_e + off

        ce_open = pe_open = True
        ce_x, pe_x = ce_e, pe_e
        ce_sl_hit = pe_sl_hit = False
        exit_dt = entry_dt
        reason = "Expiry"

        for k in range(entry_i + 1, ei + 1):
            cur_dt = dates[k]
            cur = sym_days.get(cur_dt)
            if not cur:
                continue
            copts = cur.options_by_expiry.get(exp, {})
            cr, pr = copts.get((ce_k, "CE")), copts.get((pe_k, "PE"))
            if not cr or not pr:
                continue
            exit_dt = cur_dt

            if ce_open:
                if cr.open >= ce_sl > 0:
                    ce_x = cr.open * (1.0 + sl_slip_pct)
                    ce_sl_hit = True
                    ce_open = False
                elif cr.high >= ce_sl:
                    ce_x = min(cr.high, ce_sl * (1.0 + sl_slip_pct))
                    ce_sl_hit = True
                    ce_open = False
            if pe_open:
                if pr.open >= pe_sl > 0:
                    pe_x = pr.open * (1.0 + sl_slip_pct)
                    pe_sl_hit = True
                    pe_open = False
                elif pr.high >= pe_sl:
                    pe_x = min(pr.high, pe_sl * (1.0 + sl_slip_pct))
                    pe_sl_hit = True
                    pe_open = False

            if not ce_open and not pe_open:
                reason = "Both Legs SL"
                break
            if ce_open:
                ce_x = cr.close
            if pe_open:
                pe_x = pr.close

            if pt_pct > 0 and (ce_e - ce_x) + (pe_e - pe_x) >= (ce_e + pe_e) * (pt_pct / 100.0):
                reason = f"Profit Target ({int(pt_pct)}%)"
                break

        if reason == "Expiry" and (ce_sl_hit or pe_sl_hit):
            reason = ("CE SL + Expiry" if ce_sl_hit else "PE SL + Expiry")

        gross = ((ce_e - ce_x) + (pe_e - pe_x)) * qty
        slip = (ce_e + ce_x + pe_e + pe_x) * qty * leg_slip_pct
        is_exp = exit_dt == exp and "Profit Target" not in reason
        chg = _calc_multi_leg_charges(
            [
                ("SELL", ce_e, ce_x, is_exp and not ce_sl_hit and ce_x <= 0.05),
                ("SELL", pe_e, pe_x, is_exp and not pe_sl_hit and pe_x <= 0.05),
            ],
            qty,
        )
        net = gross - chg - slip
        margin = atm * qty * EST_MARGIN_PCT
        monthly[ym] += net
        margins.append(margin)
        trades.append({
            "engine": engine_id,
            "symbol": symbol,
            "structure": "ATM Straddle" if otm_steps == 0 else f"OTM+{otm_steps} Strangle",
            "month": ym,
            "entry_date": entry_dt,
            "exit_date": exit_dt,
            "expiry": exp,
            "strikes": f"{int(pe_k)} PE / {int(ce_k)} CE",
            "lots": lots,
            "qty": qty,
            "entry_credit": round(ce_e + pe_e, 2),
            "exit_cost": round(ce_x + pe_x, 2),
            "gross_pnl": round(gross, 2),
            "charges": round(chg, 2),
            "slippage": round(slip, 2),
            "net_pnl": round(net, 2),
            "est_margin": round(margin, 2),
            "reason": reason,
            "meta": f"SL Y×{sl_pct:.2f}",
        })

    return monthly, trades, margins


def _run_weekly_trend_spread(
    nifty_days: Dict[str, DaySymbolData],
    dates: List[str],
    eval_months: List[str],
    *,
    dte_td: int,
    otm_steps: int,
    wing_steps: int,
    mtm_sl_pct: float,
    lots: int,
    leg_slip_pct: float,
) -> Tuple[Dict[str, float], List[dict], List[float]]:
    eval_set = set(eval_months)
    exp_max_vol: Dict[str, int] = defaultdict(int)
    for d in dates:
        if d[:7] not in eval_set:
            continue
        sd = nifty_days.get(d)
        if not sd:
            continue
        for exp, opts in sd.options_by_expiry.items():
            if exp[:7] in eval_set and exp in nifty_days:
                vol = sum(r.volume for r in opts.values())
                if vol > exp_max_vol[exp]:
                    exp_max_vol[exp] = vol
    exps = sorted(e for e, v in exp_max_vol.items() if v > 5_000_000)

    date_idx = {d: i for i, d in enumerate(dates)}
    monthly = {m: 0.0 for m in eval_months}
    margins: List[float] = []
    trades: List[dict] = []

    for exp in exps:
        ei = date_idx.get(exp)
        if ei is None:
            continue
        entry_i = ei - dte_td
        if entry_i < 10:
            continue
        entry_dt = dates[entry_i]
        if entry_dt[:7] not in eval_set:
            continue
        d0 = nifty_days.get(entry_dt)
        if not d0 or exp not in d0.options_by_expiry:
            continue
        opts0 = d0.options_by_expiry[exp]
        atm_pick = _select_atm_liquid(opts0, d0.underlying_close, min_vol=500)
        if not atm_pick:
            continue
        atm, _, _ = atm_pick
        strikes = sorted({k[0] for k in opts0})
        ai = strikes.index(atm)

        closes = [
            nifty_days[dates[j]].underlying_close
            for j in range(entry_i - 10, entry_i + 1)
            if dates[j] in nifty_days
        ]
        ret5 = (closes[-1] - closes[-6]) / closes[-6] if len(closes) >= 6 else 0.0
        ma10 = sum(closes) / len(closes)
        ma10_dist = (closes[-1] - ma10) / ma10

        do_ce = do_pe = True
        structure = "Iron Condor"
        if ma10_dist > 0.008 and ret5 > 0.005:
            do_ce = False
            structure = "Bull Put Spread"
        elif ma10_dist < -0.008 and ret5 < -0.005:
            do_pe = False
            structure = "Bear Call Spread"

        ce_idx = min(len(strikes) - 1, ai + otm_steps)
        pe_idx = max(0, ai - otm_steps)
        legs_spec = []
        strike_desc = []
        if do_ce:
            ce_k = strikes[ce_idx]
            wk = strikes[min(len(strikes) - 1, ce_idx + wing_steps)]
            ce0, wc0 = opts0.get((ce_k, "CE")), opts0.get((wk, "CE"))
            if not ce0 or not wc0 or ce0.close <= 0.5 or wc0.close <= 0.05 or ce0.volume < 100:
                continue
            legs_spec.append(("SELL", ce_k, "CE", ce0.close))
            legs_spec.append(("BUY", wk, "CE", wc0.close))
            strike_desc.append(f"-{int(ce_k)}/+{int(wk)} CE")
        if do_pe:
            pe_k = strikes[pe_idx]
            wk = strikes[max(0, pe_idx - wing_steps)]
            pe0, wp0 = opts0.get((pe_k, "PE")), opts0.get((wk, "PE"))
            if not pe0 or not wp0 or pe0.close <= 0.5 or wp0.close <= 0.05 or pe0.volume < 100:
                continue
            legs_spec.append(("SELL", pe_k, "PE", pe0.close))
            legs_spec.append(("BUY", wk, "PE", wp0.close))
            strike_desc.append(f"-{int(pe_k)}/+{int(wk)} PE")

        qty = lots * (d0.lot_size or 75)
        net_credit = sum(ep if sd == "SELL" else -ep for sd, _, _, ep in legs_spec)
        if net_credit <= 0:
            continue
        wing_width = abs(legs_spec[1][1] - legs_spec[0][1])

        exit_pxs = [ep for _, _, _, ep in legs_spec]
        exit_dt = entry_dt
        reason = "Weekly Expiry"

        for k in range(entry_i + 1, ei + 1):
            cur_dt = dates[k]
            cur = nifty_days.get(cur_dt)
            if not cur:
                continue
            copts = cur.options_by_expiry.get(exp, {})
            cur_pxs = []
            ok = True
            for _, sk, ot, _ in legs_spec:
                r = copts.get((sk, ot))
                if not r:
                    ok = False
                    break
                cur_pxs.append(r)
            if not ok:
                continue
            exit_dt = cur_dt

            open_pnl = sum(
                (ep - r.open) if sd == "SELL" else (r.open - ep)
                for (sd, _, _, ep), r in zip(legs_spec, cur_pxs)
                if r.open > 0
            )
            close_pnl = sum(
                (ep - r.close) if sd == "SELL" else (r.close - ep)
                for (sd, _, _, ep), r in zip(legs_spec, cur_pxs)
            )
            sl_lim = -net_credit * (mtm_sl_pct / 100.0)
            if open_pnl <= sl_lim and all(r.open > 0 for r in cur_pxs):
                exit_pxs = [r.open for r in cur_pxs]
                reason = "MTM SL (Gap)"
                break
            if close_pnl <= sl_lim:
                exit_pxs = [r.close for r in cur_pxs]
                reason = "MTM SL"
                break
            exit_pxs = [r.close for r in cur_pxs]

        gross = sum(
            (ep - xp) if sd == "SELL" else (xp - ep)
            for (sd, _, _, ep), xp in zip(legs_spec, exit_pxs)
        ) * qty
        slip = sum((ep + xp) for (_, _, _, ep), xp in zip(legs_spec, exit_pxs)) * qty * leg_slip_pct
        is_exp = exit_dt == exp and reason == "Weekly Expiry"
        chg = _calc_multi_leg_charges(
            [(sd, ep, xp, is_exp and xp <= 0.05) for (sd, _, _, ep), xp in zip(legs_spec, exit_pxs)],
            qty,
        )
        net = gross - chg - slip
        exit_debit = sum(xp if sd == "SELL" else -xp for (sd, _, _, _), xp in zip(legs_spec, exit_pxs))
        max_loss_margin = max(wing_width - net_credit, 0.0) * qty
        margin = max(max_loss_margin, atm * qty * EST_MARGIN_PCT * (0.25 if len(legs_spec) == 2 else 0.40))
        ym = exp[:7]
        if ym in monthly:
            monthly[ym] += net
        margins.append(margin)
        trades.append({
            "engine": "E3",
            "symbol": "NIFTY (Wk)",
            "structure": structure,
            "month": ym,
            "entry_date": entry_dt,
            "exit_date": exit_dt,
            "expiry": exp,
            "strikes": " | ".join(strike_desc),
            "lots": lots,
            "qty": qty,
            "entry_credit": round(net_credit, 2),
            "exit_cost": round(exit_debit, 2),
            "gross_pnl": round(gross, 2),
            "charges": round(chg, 2),
            "slippage": round(slip, 2),
            "net_pnl": round(net, 2),
            "est_margin": round(margin, 2),
            "reason": reason,
            "meta": f"5D:{ret5*100:+.1f}% MA10:{ma10_dist*100:+.1f}%",
        })

    return monthly, trades, margins


def _run_stock_portfolio(
    stk_data: Dict[str, Dict[str, DaySymbolData]],
    dates: List[str],
    eval_months: List[str],
    *,
    dte_td: int,
    otm_steps: int,
    sl_pct: float,
    pt_pct: float,
    min_leg_vol: int,
    top_k: int,
    max_trend_pct: float,
    min_iv_hv: float,
    lots: int,
    sl_slip_pct: float,
    leg_slip_pct: float,
) -> Tuple[Dict[str, float], List[dict], List[float]]:
    date_idx = {d: i for i, d in enumerate(dates)}
    monthly = {m: 0.0 for m in eval_months}
    month_margins: List[float] = []
    trades: List[dict] = []

    for ym in eval_months:
        m_dates = [d for d in dates if d[:7] == ym]
        if not m_dates:
            continue
        exp = None
        for sdays in stk_data.values():
            dp = sdays.get(m_dates[0])
            if dp and dp.options_by_expiry:
                exp = pick_monthly_expiry(m_dates[0], list(dp.options_by_expiry.keys()))
                if exp:
                    break
        if not exp or exp not in date_idx:
            continue
        ei = date_idx[exp]
        entry_i = max(date_idx[m_dates[0]], ei - dte_td)
        entry_dt = dates[entry_i]

        candidates = []
        for sym, sdays in stk_data.items():
            d0 = sdays.get(entry_dt)
            if not d0 or exp not in d0.options_by_expiry:
                continue
            opts = d0.options_by_expiry[exp]
            atm_pick = _select_atm_liquid(opts, d0.underlying_close, min_vol=min_leg_vol)
            if not atm_pick:
                continue
            atm, ce_r, pe_r = atm_pick
            d_cur = datetime.strptime(entry_dt, "%Y-%m-%d").date()
            d_exp = datetime.strptime(exp, "%Y-%m-%d").date()
            t_yrs = max(1, (d_exp - d_cur).days) / 365.0
            iv_ce = implied_volatility(ce_r.close, d0.underlying_close, atm, t_yrs, "CE")
            iv_pe = implied_volatility(pe_r.close, d0.underlying_close, atm, t_yrs, "PE")
            ivs = [v for v in (iv_ce, iv_pe) if v is not None]
            iv = sum(ivs) / len(ivs) if ivs else None

            closes = [
                sdays[dates[j]].underlying_close
                for j in range(max(0, entry_i - 20), entry_i + 1)
                if dates[j] in sdays and sdays[dates[j]].underlying_close > 0
            ]
            trend10 = (closes[-1] - closes[-11]) / closes[-11] * 100.0 if len(closes) >= 11 else 0.0
            hv20 = None
            if len(closes) >= 15:
                rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
                mr = sum(rets) / len(rets)
                vr = sum((r - mr) ** 2 for r in rets) / max(1, len(rets) - 1)
                hv20 = math.sqrt(vr * 252.0) * 100.0
            iv_hv = (iv / hv20) if (iv and hv20 and hv20 > 0) else 0.0

            if abs(trend10) > max_trend_pct or iv_hv < min_iv_hv:
                continue
            candidates.append((iv_hv, ce_r.volume + pe_r.volume, sym, iv, hv20, trend10))

        candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        selected = candidates[:top_k]

        m_marg = 0.0
        for iv_hv, _, sym, iv_val, hv_val, t10 in selected:
            sdays = stk_data[sym]
            d0 = sdays[entry_dt]
            opts0 = d0.options_by_expiry[exp]
            atm_pick = _select_atm_liquid(opts0, d0.underlying_close, min_vol=min_leg_vol)
            if not atm_pick:
                continue
            atm, _, _ = atm_pick
            strikes = sorted({k[0] for k in opts0})
            ai = strikes.index(atm)
            ce_k = strikes[min(len(strikes) - 1, ai + otm_steps)]
            pe_k = strikes[max(0, ai - otm_steps)]
            ce0, pe0 = opts0.get((ce_k, "CE")), opts0.get((pe_k, "PE"))
            if not ce0 or not pe0 or ce0.close <= 0.5 or pe0.close <= 0.5:
                continue
            if ce0.volume < min_leg_vol or pe0.volume < min_leg_vol:
                continue

            qty = lots * (ce0.lot_size or d0.lot_size or 1)
            ce_e, pe_e = ce0.close, pe0.close
            ce_sl, pe_sl = ce_e * (1.0 + sl_pct), pe_e * (1.0 + sl_pct)

            ce_open = pe_open = True
            ce_x, pe_x = ce_e, pe_e
            ce_sl_hit = pe_sl_hit = False
            exit_dt = entry_dt
            reason = "Expiry"

            for k in range(entry_i + 1, ei + 1):
                cur_dt = dates[k]
                cur = sdays.get(cur_dt)
                if not cur:
                    continue
                copts = cur.options_by_expiry.get(exp, {})
                cr, pr = copts.get((ce_k, "CE")), copts.get((pe_k, "PE"))
                if not cr or not pr:
                    continue
                exit_dt = cur_dt

                if ce_open:
                    if cr.open >= ce_sl > 0:
                        ce_x = cr.open * (1.0 + sl_slip_pct)
                        ce_sl_hit = True
                        ce_open = False
                    elif cr.high >= ce_sl:
                        ce_x = min(cr.high, ce_sl * (1.0 + sl_slip_pct))
                        ce_sl_hit = True
                        ce_open = False
                if pe_open:
                    if pr.open >= pe_sl > 0:
                        pe_x = pr.open * (1.0 + sl_slip_pct)
                        pe_sl_hit = True
                        pe_open = False
                    elif pr.high >= pe_sl:
                        pe_x = min(pr.high, pe_sl * (1.0 + sl_slip_pct))
                        pe_sl_hit = True
                        pe_open = False
                if not ce_open and not pe_open:
                    reason = "Both Legs SL"
                    break
                if ce_open:
                    ce_x = cr.close
                if pe_open:
                    pe_x = pr.close
                if pt_pct > 0 and (ce_e - ce_x) + (pe_e - pe_x) >= (ce_e + pe_e) * (pt_pct / 100.0):
                    reason = f"Profit Target ({int(pt_pct)}%)"
                    break

            if reason == "Expiry" and (ce_sl_hit or pe_sl_hit):
                reason = ("CE SL + Expiry" if ce_sl_hit else "PE SL + Expiry")

            gross = ((ce_e - ce_x) + (pe_e - pe_x)) * qty
            slip = (ce_e + ce_x + pe_e + pe_x) * qty * leg_slip_pct
            is_exp = exit_dt == exp and "Profit Target" not in reason
            chg = _calc_multi_leg_charges(
                [
                    ("SELL", ce_e, ce_x, is_exp and not ce_sl_hit and ce_x <= 0.05),
                    ("SELL", pe_e, pe_x, is_exp and not pe_sl_hit and pe_x <= 0.05),
                ],
                qty,
            )
            net = gross - chg - slip
            margin = atm * qty * EST_MARGIN_PCT
            monthly[ym] += net
            m_marg += margin
            trades.append({
                "engine": "E4",
                "symbol": sym,
                "structure": f"OTM+{otm_steps} Strangle",
                "month": ym,
                "entry_date": entry_dt,
                "exit_date": exit_dt,
                "expiry": exp,
                "strikes": f"{pe_k:g} PE / {ce_k:g} CE",
                "lots": lots,
                "qty": qty,
                "entry_credit": round(ce_e + pe_e, 2),
                "exit_cost": round(ce_x + pe_x, 2),
                "gross_pnl": round(gross, 2),
                "charges": round(chg, 2),
                "slippage": round(slip, 2),
                "net_pnl": round(net, 2),
                "est_margin": round(margin, 2),
                "reason": reason,
                "meta": f"IV/HV:{iv_hv:.2f} 10D:{t10:+.1f}%",
            })
        if m_marg > 0:
            month_margins.append(m_marg)

    return monthly, trades, month_margins


def _summarize_monthly(vals: List[float], margin: float, trades: List[dict]) -> Dict[str, Any]:
    n_m = len(vals)
    tot = sum(vals)
    neg_m = sum(1 for v in vals if v < 0)
    worst_m = min(vals) if vals else 0.0
    best_m = max(vals) if vals else 0.0
    mean_m = statistics.mean(vals) if vals else 0.0
    std_m = statistics.stdev(vals) if n_m > 1 else 0.0
    sharpe = (mean_m / std_m) * math.sqrt(12) if std_m > 0 else (99.9 if tot > 0 else 0.0)
    downside = [min(0.0, v) for v in vals]
    down_dev = math.sqrt(sum(d * d for d in downside) / max(1, n_m))
    sortino = (mean_m / down_dev) * math.sqrt(12) if down_dev > 0 else (99.9 if tot > 0 else 0.0)

    cum = pk = mdd = 0.0
    for v in vals:
        cum += v
        pk = max(pk, cum)
        mdd = max(mdd, pk - cum)

    roi_pct = (tot / margin * 100.0) if margin > 0 else 0.0
    ann_roi = roi_pct * (12.0 / max(1, n_m))
    gp_m = sum(v for v in vals if v > 0)
    gl_m = abs(sum(v for v in vals if v < 0))
    pf_m = gp_m / gl_m if gl_m > 0 else (99.9 if gp_m > 0 else 0.0)

    n_tr = len(trades)
    tr_wins = sum(1 for t in trades if t["net_pnl"] > 0)
    gross = sum(t["gross_pnl"] for t in trades)
    charges = sum(t["charges"] for t in trades)
    slippage = sum(t["slippage"] for t in trades)

    return {
        "months": n_m,
        "total_trades": n_tr,
        "trade_wins": tr_wins,
        "trade_win_rate": round(tr_wins / n_tr * 100.0, 1) if n_tr else 0.0,
        "gross_pnl": round(gross, 2),
        "total_charges": round(charges, 2),
        "total_slippage": round(slippage, 2),
        "net_pnl": round(tot, 2),
        "est_margin": round(margin, 2),
        "roi_pct": round(roi_pct, 2),
        "ann_roi_pct": round(ann_roi, 2),
        "neg_months": neg_m,
        "pos_months": n_m - neg_m,
        "worst_month": round(worst_m, 2),
        "best_month": round(best_m, 2),
        "avg_month": round(mean_m, 2),
        "max_drawdown": round(mdd, 2),
        "sharpe": round(min(sharpe, 99.9), 2),
        "sortino": round(min(sortino, 99.9), 2),
        "profit_factor": round(min(pf_m, 99.9), 2),
    }


def load_v3_slice(
    store: BhavcopyStore,
    dates: Optional[List[str]] = None,
) -> Tuple[Dict[str, Dict[str, DaySymbolData]], Dict[str, Dict[str, DaySymbolData]]]:
    """Load and return the 54-symbol (BANKNIFTY, NIFTY, NIFTY50) slice across all dates once."""
    if dates is None:
        dates = sorted(store.index.files_by_date.keys()) if store.index else []
    return _load_slice(store, dates, True, True, True)


def _num_param(params: Dict[str, Any], key: str, default: float, cast=float):
    val = params.get(key)
    if val is None or val == "":
        return cast(default)
    return cast(val)


def run_v3_portfolio_backtest(
    store: BhavcopyStore,
    params: Dict[str, Any],
    preloaded_slice: Optional[Tuple[Dict[str, Dict[str, DaySymbolData]], Dict[str, Dict[str, DaySymbolData]]]] = None,
) -> Dict[str, Any]:
    """Run the V3 Multi-Engine All-Weather Strategy with Base + Stress comparison."""
    if not store.index or not store.index.months:
        return {"error": "No Bhavcopy data loaded."}

    all_months = [m["key"] for m in store.index.months]
    from_month = str(params.get("from_month") or all_months[0])
    to_month = str(params.get("to_month") or all_months[-1])
    if from_month > to_month:
        from_month, to_month = to_month, from_month

    complete_only = bool(params.get("complete_only", True))
    sparse_set = get_sparse_months(store)
    in_range = [m for m in all_months if from_month <= m <= to_month]
    skipped_sparse = [m for m in in_range if complete_only and m in sparse_set]
    eval_months = [m for m in in_range if not complete_only or m not in sparse_set]
    if not eval_months:
        return {"error": "No valid months in selected range (try unchecking 'Complete-data months only')."}

    e1_on = bool(params.get("e1_on", True))
    e2_on = bool(params.get("e2_on", True))
    e3_on = bool(params.get("e3_on", True))
    e4_on = bool(params.get("e4_on", True))
    if not any((e1_on, e2_on, e3_on, e4_on)):
        return {"error": "Enable at least one strategy engine."}

    e1_lots = max(1, _num_param(params, "e1_lots", 1, int))
    e2_lots = max(1, _num_param(params, "e2_lots", 1, int))
    e3_lots = max(1, _num_param(params, "e3_lots", 1, int))
    e4_lots = max(1, _num_param(params, "e4_lots", 1, int))

    e1_dte = max(5, min(18, _num_param(params, "e1_dte", 14, int)))
    e1_sl = _num_param(params, "e1_sl", 0.75, float)
    e1_pt = _num_param(params, "e1_pt", 40.0, float)

    e2_dte = max(5, min(18, _num_param(params, "e2_dte", 14, int)))
    e2_otm = max(0, min(4, _num_param(params, "e2_otm", 2, int)))
    e2_sl = _num_param(params, "e2_sl", 0.75, float)
    e2_pt = _num_param(params, "e2_pt", 0.0, float)

    e3_dte = max(1, min(5, _num_param(params, "e3_dte", 3, int)))
    e3_otm = max(0, min(4, _num_param(params, "e3_otm", 2, int)))
    e3_wing = max(2, min(12, _num_param(params, "e3_wing", 8, int)))
    e3_mtm_sl = _num_param(params, "e3_mtm_sl", 125.0, float)

    e4_dte = max(5, min(14, _num_param(params, "e4_dte", 7, int)))
    e4_otm = max(0, min(3, _num_param(params, "e4_otm", 1, int)))
    e4_top_k = max(1, min(50, _num_param(params, "e4_top_k", 10, int)))
    e4_min_vol = max(0, _num_param(params, "e4_min_vol", 200, int))
    e4_sl = _num_param(params, "e4_sl", 0.75, float)
    e4_pt = _num_param(params, "e4_pt", 45.0, float)
    e4_max_trend = _num_param(params, "e4_max_trend", 5.0, float)
    e4_min_ivhv = _num_param(params, "e4_min_ivhv", 0.95, float)

    stress_mode = str(params.get("stress_mode") or "base")  # "base" | "harsh"
    sl_slip = _num_param(params, "sl_slip_pct", 0.03 if stress_mode == "harsh" else 0.0, float)
    leg_slip = _num_param(params, "leg_slip_pct", 0.005 if stress_mode == "harsh" else 0.0, float)

    all_dates = sorted(store.index.files_by_date.keys())
    if preloaded_slice is not None:
        idx_data, stk_data = preloaded_slice
    else:
        idx_data, stk_data = _load_slice(store, all_dates, e1_on, (e2_on or e3_on), e4_on)

    def _run_scenario(s_sl_slip: float, s_leg_slip: float) -> Dict[str, Any]:
        e_monthly: Dict[str, Dict[str, float]] = {k: {m: 0.0 for m in eval_months} for k in ("E1", "E2", "E3", "E4")}
        e_trades: Dict[str, List[dict]] = {k: [] for k in ("E1", "E2", "E3", "E4")}
        e_margin: Dict[str, float] = {k: 0.0 for k in ("E1", "E2", "E3", "E4")}

        if e1_on:
            m1, t1, mg1 = _run_monthly_index(
                "E1", "BANKNIFTY", idx_data["BANKNIFTY"], all_dates, eval_months,
                dte_td=e1_dte, otm_steps=0, sl_pct=e1_sl, pt_pct=e1_pt,
                lots=e1_lots, sl_slip_pct=s_sl_slip, leg_slip_pct=s_leg_slip,
            )
            e_monthly["E1"], e_trades["E1"] = m1, t1
            e_margin["E1"] = sum(mg1) / len(mg1) if mg1 else 0.0

        if e2_on:
            m2, t2, mg2 = _run_monthly_index(
                "E2", "NIFTY", idx_data["NIFTY"], all_dates, eval_months,
                dte_td=e2_dte, otm_steps=e2_otm, sl_pct=e2_sl, pt_pct=e2_pt,
                lots=e2_lots, sl_slip_pct=s_sl_slip, leg_slip_pct=s_leg_slip,
            )
            e_monthly["E2"], e_trades["E2"] = m2, t2
            e_margin["E2"] = sum(mg2) / len(mg2) if mg2 else 0.0

        if e3_on:
            m3, t3, mg3 = _run_weekly_trend_spread(
                idx_data["NIFTY"], all_dates, eval_months,
                dte_td=e3_dte, otm_steps=e3_otm, wing_steps=e3_wing, mtm_sl_pct=e3_mtm_sl,
                lots=e3_lots, leg_slip_pct=s_leg_slip,
            )
            e_monthly["E3"], e_trades["E3"] = m3, t3
            e_margin["E3"] = sum(mg3) / len(mg3) if mg3 else 0.0

        if e4_on:
            m4, t4, mg4 = _run_stock_portfolio(
                stk_data, all_dates, eval_months,
                dte_td=e4_dte, otm_steps=e4_otm, sl_pct=e4_sl, pt_pct=e4_pt,
                min_leg_vol=e4_min_vol, top_k=e4_top_k, max_trend_pct=e4_max_trend, min_iv_hv=e4_min_ivhv,
                lots=e4_lots, sl_slip_pct=s_sl_slip, leg_slip_pct=s_leg_slip,
            )
            e_monthly["E4"], e_trades["E4"] = m4, t4
            e_margin["E4"] = sum(mg4) / len(mg4) if mg4 else 0.0

        all_trades = e_trades["E1"] + e_trades["E2"] + e_trades["E3"] + e_trades["E4"]
        all_trades.sort(key=lambda t: (t["entry_date"], t["engine"], t["symbol"]))
        comb_vals = [
            e_monthly["E1"][m] + e_monthly["E2"][m] + e_monthly["E3"][m] + e_monthly["E4"][m]
            for m in eval_months
        ]
        comb_margin = sum(e_margin.values())
        comb_summary = _summarize_monthly(comb_vals, comb_margin, all_trades)

        # Split IS vs OOS (first ~57% vs last ~43%)
        split_idx = max(1, len(eval_months) * 4 // 7)
        is_vals = comb_vals[:split_idx]
        oos_vals = comb_vals[split_idx:]
        comb_summary["is_months"] = len(is_vals)
        comb_summary["is_net"] = round(sum(is_vals), 2)
        comb_summary["is_neg"] = sum(1 for v in is_vals if v < 0)
        comb_summary["oos_months"] = len(oos_vals)
        comb_summary["oos_net"] = round(sum(oos_vals), 2)
        comb_summary["oos_neg"] = sum(1 for v in oos_vals if v < 0)

        engine_cards = []
        meta_info = {
            "E1": ("BANKNIFTY 14-DTE ATM", e1_on),
            "E2": ("NIFTY 14-DTE OTM+2", e2_on),
            "E3": ("NIFTY Weekly Trend Spread", e3_on),
            "E4": ("Top-10 NIFTY50 Calm IV/HV", e4_on),
        }
        for eid, (ename, enabled) in meta_info.items():
            vals_e = [e_monthly[eid][m] for m in eval_months]
            sm_e = _summarize_monthly(vals_e, e_margin[eid], e_trades[eid])
            sm_e["id"] = eid
            sm_e["name"] = ename
            sm_e["enabled"] = enabled
            engine_cards.append(sm_e)

        monthly_rows = []
        cum = {"E1": 0.0, "E2": 0.0, "E3": 0.0, "E4": 0.0, "ALL": 0.0}
        pk_all = 0.0
        for m in eval_months:
            v1, v2, v3, v4 = e_monthly["E1"][m], e_monthly["E2"][m], e_monthly["E3"][m], e_monthly["E4"][m]
            tot_m = v1 + v2 + v3 + v4
            cum["E1"] += v1; cum["E2"] += v2; cum["E3"] += v3; cum["E4"] += v4; cum["ALL"] += tot_m
            pk_all = max(pk_all, cum["ALL"])
            dd_m = pk_all - cum["ALL"]
            m_tr = [t for t in all_trades if t["month"] == m]
            m_chg = sum(t["charges"] for t in m_tr)
            m_slip = sum(t["slippage"] for t in m_tr)
            m_gross = sum(t["gross_pnl"] for t in m_tr)
            monthly_rows.append({
                "month": m,
                "e1": round(v1, 2), "e2": round(v2, 2), "e3": round(v3, 2), "e4": round(v4, 2),
                "gross": round(m_gross, 2),
                "charges": round(m_chg, 2),
                "slippage": round(m_slip, 2),
                "net": round(tot_m, 2),
                "cum_e1": round(cum["E1"], 2), "cum_e2": round(cum["E2"], 2),
                "cum_e3": round(cum["E3"], 2), "cum_e4": round(cum["E4"], 2),
                "cum_net": round(cum["ALL"], 2),
                "drawdown": round(dd_m, 2),
                "trades_count": len(m_tr),
                "roi_pct": round(tot_m / comb_margin * 100.0, 2) if comb_margin > 0 else 0.0,
            })

        return {
            "summary": comb_summary,
            "engines": engine_cards,
            "monthly": monthly_rows,
            "trades": all_trades,
        }

    active = _run_scenario(sl_slip, leg_slip)
    # Also compute counterpart (Base vs Harsh) summary for transparent comparison
    if sl_slip == 0.0 and leg_slip == 0.0:
        counterpart_label = "Harsh Stress (3% SL + 0.5% Leg)"
        counterpart = _run_scenario(0.03, 0.005)["summary"]
    else:
        counterpart_label = "Base (0% Slippage)"
        counterpart = _run_scenario(0.0, 0.0)["summary"]

    return {
        "eval_months": eval_months,
        "skipped_sparse_months": skipped_sparse,
        "stress_mode": stress_mode,
        "sl_slip_pct": sl_slip,
        "leg_slip_pct": leg_slip,
        "summary": active["summary"],
        "comparison": {"label": counterpart_label, "summary": counterpart},
        "engines": active["engines"],
        "monthly": active["monthly"],
        "trades": active["trades"],
    }
