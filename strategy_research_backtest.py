"""All-Weather NSE F&O Multi-Engine Strategy Research & Backtester.

Standalone research script that reads NSE F&O Bhavcopy data via existing
read-only loaders without modifying any existing project files.

Implements and evaluates 4 complementary, low-correlation options engines across
the 14 complete-data trading months (2025-02, 2025-07, 2025-08, 2026-01..2026-11):
  - Engine 1 (BN_M14):   BANKNIFTY Monthly 14-DTE ATM Short Straddle (Y*0.75 SL, 40% PT)
  - Engine 2 (NF_M14):   NIFTY Monthly 14-DTE OTM+2 Short Strangle (Y*0.75 SL, Expiry)
  - Engine 3 (NF_WK3):   NIFTY Weekly 3-DTE Trend-Filtered Credit Spread / IC (125% MTM SL)
  - Engine 4 (STK_D7):   Top-10 Calm High-IV/HV NIFTY 50 Stocks 7-DTE OTM+1 Strangles (75% Own SL, 45% PT)

Reports Base (exact Zerodha 2026 charges) and Harsh-Slippage (3% SL slip + 0.5% leg slip)
results, In-Sample vs Out-of-Sample walk-forward validation, and capital-tier portfolios.
"""

from __future__ import annotations

import math
import statistics
import time
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Tuple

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

FULL_MONTHS = [
    "2025-02", "2025-07", "2025-08",
    "2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06",
    "2026-07", "2026-08", "2026-09", "2026-10", "2026-11",
]
FM_SET = set(FULL_MONTHS)


def calc_multi_leg_charges(legs: List[Tuple[str, float, float, bool]], qty: int) -> float:
    """Compute exact Zerodha 2026 charges for any multi-leg option trade.

    legs: list of (side 'SELL'|'BUY', entry_px, exit_px, expired_worthless)
    """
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


def select_atm_liquid(opts: dict, spot: float, min_vol: int = 100):
    """Select ATM strike closest to spot where both CE & PE are liquid."""
    strikes = sorted({k[0] for k in opts})
    valid = []
    for s in strikes:
        ce, pe = opts.get((s, "CE")), opts.get((s, "PE"))
        if ce and pe and ce.close > 0.5 and pe.close > 0.5 and ce.volume >= min_vol and pe.volume >= min_vol:
            valid.append((s, ce, pe))
    if not valid:
        return None
    return min(valid, key=lambda x: abs(x[0] - spot))


def get_weekly_expiries(nifty_days: Dict[str, DaySymbolData], dates: List[str]) -> List[str]:
    """Identify active liquid NIFTY weekly expiries present in the full-month dataset."""
    exp_max_vol: Dict[str, int] = defaultdict(int)
    for d in dates:
        if d[:7] not in FM_SET:
            continue
        sd = nifty_days.get(d)
        if not sd:
            continue
        for exp, opts in sd.options_by_expiry.items():
            if exp[:7] in FM_SET and exp in nifty_days:
                vol = sum(r.volume for r in opts.values())
                if vol > exp_max_vol[exp]:
                    exp_max_vol[exp] = vol
    return sorted(e for e, v in exp_max_vol.items() if v > 5_000_000)


def run_monthly_index_engine(
    sym_days: Dict[str, DaySymbolData],
    dates: List[str],
    *,
    dte_td: int,
    otm_steps: int,
    sl_pct: float,
    pt_pct: float,
    lots: int = 1,
    sl_slip_pct: float = 0.0,
    leg_slip_pct: float = 0.0,
) -> Tuple[Dict[str, float], List[dict], float]:
    """Run Monthly Index Short Straddle/Strangle with Y*sl_pct per-leg SL."""
    date_idx = {d: i for i, d in enumerate(dates)}
    monthly = {m: 0.0 for m in FULL_MONTHS}
    margins: List[float] = []
    trades: List[dict] = []

    for ym in FULL_MONTHS:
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
        atm_pick = select_atm_liquid(opts0, d0.underlying_close, min_vol=100)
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
                reason = "BothSL"
                break
            if ce_open:
                ce_x = cr.close
            if pe_open:
                pe_x = pr.close

            if pt_pct > 0 and (ce_e - ce_x) + (pe_e - pe_x) >= (ce_e + pe_e) * (pt_pct / 100.0):
                reason = f"PT{int(pt_pct)}"
                break

        gross = ((ce_e - ce_x) + (pe_e - pe_x)) * qty
        slip = (ce_e + ce_x + pe_e + pe_x) * qty * leg_slip_pct
        is_exp = exit_dt == exp and not reason.startswith("PT")
        chg = calc_multi_leg_charges(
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
            "month": ym, "entry": entry_dt, "exit": exit_dt, "exp": exp,
            "gross": gross, "chg": chg, "slip": slip, "net": net, "margin": margin, "reason": reason,
        })

    avg_m = sum(margins) / len(margins) if margins else 0.0
    return monthly, trades, avg_m


def run_weekly_trend_spread_engine(
    nifty_days: Dict[str, DaySymbolData],
    dates: List[str],
    exps: List[str],
    *,
    dte_td: int = 3,
    otm_steps: int = 2,
    wing_steps: int = 8,
    mtm_sl_pct: float = 125.0,
    lots: int = 1,
    leg_slip_pct: float = 0.0,
) -> Tuple[Dict[str, float], List[dict], float]:
    """Run NIFTY Weekly 3-DTE Trend-Filtered Credit Spread / Iron Condor."""
    date_idx = {d: i for i, d in enumerate(dates)}
    monthly = {m: 0.0 for m in FULL_MONTHS}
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
        if entry_dt[:7] not in FM_SET:
            continue
        d0 = nifty_days.get(entry_dt)
        if not d0 or exp not in d0.options_by_expiry:
            continue
        opts0 = d0.options_by_expiry[exp]
        atm_pick = select_atm_liquid(opts0, d0.underlying_close, min_vol=500)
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
        structure = "IC"
        if ma10_dist > 0.008 and ret5 > 0.005:
            do_ce = False
            structure = "BPS"
        elif ma10_dist < -0.008 and ret5 < -0.005:
            do_pe = False
            structure = "BCS"

        ce_idx = min(len(strikes) - 1, ai + otm_steps)
        pe_idx = max(0, ai - otm_steps)
        legs_spec = []
        if do_ce:
            ce_k = strikes[ce_idx]
            wk = strikes[min(len(strikes) - 1, ce_idx + wing_steps)]
            ce0, wc0 = opts0.get((ce_k, "CE")), opts0.get((wk, "CE"))
            if not ce0 or not wc0 or ce0.close <= 0.5 or wc0.close <= 0.05 or ce0.volume < 100:
                continue
            legs_spec.append(("SELL", ce_k, "CE", ce0.close))
            legs_spec.append(("BUY", wk, "CE", wc0.close))
        if do_pe:
            pe_k = strikes[pe_idx]
            wk = strikes[max(0, pe_idx - wing_steps)]
            pe0, wp0 = opts0.get((pe_k, "PE")), opts0.get((wk, "PE"))
            if not pe0 or not wp0 or pe0.close <= 0.5 or wp0.close <= 0.05 or pe0.volume < 100:
                continue
            legs_spec.append(("SELL", pe_k, "PE", pe0.close))
            legs_spec.append(("BUY", wk, "PE", wp0.close))

        qty = lots * (d0.lot_size or 75)
        net_credit = sum(ep if sd == "SELL" else -ep for sd, _, _, ep in legs_spec)
        if net_credit <= 0:
            continue
        wing_width = abs(legs_spec[1][1] - legs_spec[0][1])

        exit_pxs = [ep for _, _, _, ep in legs_spec]
        exit_dt = entry_dt
        reason = "Expiry"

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
                reason = "MTM_SL_Gap"
                break
            if close_pnl <= sl_lim:
                exit_pxs = [r.close for r in cur_pxs]
                reason = "MTM_SL"
                break
            exit_pxs = [r.close for r in cur_pxs]

        gross = sum(
            (ep - xp) if sd == "SELL" else (xp - ep)
            for (sd, _, _, ep), xp in zip(legs_spec, exit_pxs)
        ) * qty
        slip = sum((ep + xp) for (_, _, _, ep), xp in zip(legs_spec, exit_pxs)) * qty * leg_slip_pct
        is_exp = exit_dt == exp and reason == "Expiry"
        chg = calc_multi_leg_charges(
            [(sd, ep, xp, is_exp and xp <= 0.05) for (sd, _, _, ep), xp in zip(legs_spec, exit_pxs)],
            qty,
        )
        net = gross - chg - slip
        max_loss_margin = max(wing_width - net_credit, 0.0) * qty
        margin = max(max_loss_margin, atm * qty * EST_MARGIN_PCT * (0.25 if len(legs_spec) == 2 else 0.40))
        monthly[exp[:7]] += net
        margins.append(margin)
        trades.append({
            "month": exp[:7], "entry": entry_dt, "exit": exit_dt, "exp": exp, "type": structure,
            "gross": gross, "chg": chg, "slip": slip, "net": net, "margin": margin, "reason": reason,
        })

    avg_m = sum(margins) / len(margins) if margins else 0.0
    return monthly, trades, avg_m


def run_stock_portfolio_engine(
    stk_data: Dict[str, Dict[str, DaySymbolData]],
    dates: List[str],
    *,
    dte_td: int = 7,
    otm_steps: int = 1,
    sl_pct: float = 0.75,
    pt_pct: float = 45.0,
    min_leg_vol: int = 200,
    top_k: int = 10,
    sl_slip_pct: float = 0.0,
    leg_slip_pct: float = 0.0,
) -> Tuple[Dict[str, float], List[dict], float]:
    """Run Diversified NIFTY 50 Calm High-IV/HV OTM+1 Strangle Portfolio."""
    date_idx = {d: i for i, d in enumerate(dates)}
    monthly = {m: 0.0 for m in FULL_MONTHS}
    month_margins: List[float] = []
    trades: List[dict] = []

    for ym in FULL_MONTHS:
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
            atm_pick = select_atm_liquid(opts, d0.underlying_close, min_vol=min_leg_vol)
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

            if abs(trend10) > 5.0 or iv_hv < 0.95:
                continue
            candidates.append((iv_hv, ce_r.volume + pe_r.volume, sym))

        candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        selected = [c[2] for c in candidates[:top_k]]

        m_marg = 0.0
        for sym in selected:
            sdays = stk_data[sym]
            d0 = sdays[entry_dt]
            opts0 = d0.options_by_expiry[exp]
            atm_pick = select_atm_liquid(opts0, d0.underlying_close, min_vol=min_leg_vol)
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

            qty = ce0.lot_size or d0.lot_size or 1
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
                    reason = "BothSL"
                    break
                if ce_open:
                    ce_x = cr.close
                if pe_open:
                    pe_x = pr.close
                if pt_pct > 0 and (ce_e - ce_x) + (pe_e - pe_x) >= (ce_e + pe_e) * (pt_pct / 100.0):
                    reason = f"PT{int(pt_pct)}"
                    break

            gross = ((ce_e - ce_x) + (pe_e - pe_x)) * qty
            slip = (ce_e + ce_x + pe_e + pe_x) * qty * leg_slip_pct
            is_exp = exit_dt == exp and not reason.startswith("PT")
            chg = calc_multi_leg_charges(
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
                "month": ym, "sym": sym, "entry": entry_dt, "exit": exit_dt, "exp": exp,
                "gross": gross, "chg": chg, "slip": slip, "net": net, "margin": margin, "reason": reason,
            })
        if m_marg > 0:
            month_margins.append(m_marg)

    avg_m = sum(month_margins) / len(month_margins) if month_margins else 0.0
    return monthly, trades, avg_m


def compute_metrics(monthly: Dict[str, float], margin: float) -> dict:
    vals = [monthly[m] for m in FULL_MONTHS]
    tot = sum(vals)
    neg = sum(1 for v in vals if v < 0)
    worst = min(vals)
    best = max(vals)
    mean_m = statistics.mean(vals)
    std_m = statistics.stdev(vals) if len(vals) > 1 else 0.0
    downside = [min(0.0, v) for v in vals]
    down_dev = math.sqrt(sum(d * d for d in downside) / len(vals))
    sharpe = (mean_m / std_m) * math.sqrt(12) if std_m > 0 else 99.9
    sortino = (mean_m / down_dev) * math.sqrt(12) if down_dev > 0 else 99.9

    cum = pk = mdd = 0.0
    for v in vals:
        cum += v
        pk = max(pk, cum)
        mdd = max(mdd, pk - cum)

    roi_14m = (tot / margin * 100.0) if margin > 0 else 0.0
    ann_roi = roi_14m * (12.0 / 14.0)
    gp = sum(v for v in vals if v > 0)
    gl = abs(sum(v for v in vals if v < 0))
    pf = gp / gl if gl > 0 else 99.9

    is_tot = sum(monthly[m] for m in FULL_MONTHS[:8])
    is_neg = sum(1 for m in FULL_MONTHS[:8] if monthly[m] < 0)
    oos_tot = sum(monthly[m] for m in FULL_MONTHS[8:])
    oos_neg = sum(1 for m in FULL_MONTHS[8:] if monthly[m] < 0)

    return {
        "tot": tot, "margin": margin, "roi_14m": roi_14m, "ann_roi": ann_roi,
        "neg": neg, "worst": worst, "best": best, "mean_m": mean_m,
        "mdd": mdd, "pf": pf, "sharpe": sharpe, "sortino": sortino,
        "is_tot": is_tot, "is_neg": is_neg, "oos_tot": oos_tot, "oos_neg": oos_neg,
        "vals": vals,
    }


def main() -> None:
    t0 = time.time()
    store = BhavcopyStore("nse_fo_bhavcopy", max_days_in_ram=8)
    dates = sorted(store.index.files_by_date.keys())
    target_syms = {"BANKNIFTY", "NIFTY"} | set(NIFTY_50_STOCKS)

    idx_data: Dict[str, Dict[str, DaySymbolData]] = {"BANKNIFTY": {}, "NIFTY": {}}
    stk_data: Dict[str, Dict[str, DaySymbolData]] = defaultdict(dict)
    for d in dates:
        day_map = store._load_full_day(d)
        for sym in target_syms:
            if sym in day_map:
                if sym in idx_data:
                    idx_data[sym][d] = day_map[sym]
                else:
                    stk_data[sym][d] = day_map[sym]

    exps = get_weekly_expiries(idx_data["NIFTY"], dates)
    print(f"Loaded Bhavcopy data in {time.time() - t0:.1f}s | Trading days: {len(dates)} | Active NIFTY weekly expiries: {len(exps)}\n")

    for mode_name, sl_s, lg_s in [
        ("BASE (Exact Zerodha 2026 Charges, 0% Slippage)", 0.0, 0.0),
        ("STRESS TEST (3% SL Slippage + 0.5% Round-Trip Leg Slippage)", 0.03, 0.005),
    ]:
        print("=" * 118)
        print(f"SCENARIO: {mode_name}")
        print("=" * 118)

        m_bn, tr_bn, mg_bn = run_monthly_index_engine(
            idx_data["BANKNIFTY"], dates, dte_td=14, otm_steps=0, sl_pct=0.75, pt_pct=40.0,
            sl_slip_pct=sl_s, leg_slip_pct=lg_s,
        )
        m_nf, tr_nf, mg_nf = run_monthly_index_engine(
            idx_data["NIFTY"], dates, dte_td=14, otm_steps=2, sl_pct=0.75, pt_pct=0.0,
            sl_slip_pct=sl_s, leg_slip_pct=lg_s,
        )
        m_wk, tr_wk, mg_wk = run_weekly_trend_spread_engine(
            idx_data["NIFTY"], dates, exps, dte_td=3, otm_steps=2, wing_steps=8, mtm_sl_pct=125.0,
            leg_slip_pct=lg_s,
        )
        m_stk, tr_stk, mg_stk = run_stock_portfolio_engine(
            stk_data, dates, dte_td=7, otm_steps=1, sl_pct=0.75, pt_pct=45.0, min_leg_vol=200, top_k=10,
            sl_slip_pct=sl_s, leg_slip_pct=lg_s,
        )

        port_idx_core = {m: m_bn[m] + m_nf[m] for m in FULL_MONTHS}
        port_idx_all = {m: m_bn[m] + m_nf[m] + m_wk[m] for m in FULL_MONTHS}
        port_all4 = {m: m_bn[m] + m_nf[m] + m_wk[m] + m_stk[m] for m in FULL_MONTHS}

        rows = [
            ("Engine 1: BANKNIFTY 14-DTE ATM (Y*0.75, PT40)", m_bn, mg_bn),
            ("Engine 2: NIFTY 14-DTE OTM+2 (Y*0.75)", m_nf, mg_nf),
            ("Engine 3: NIFTY Weekly 3-DTE Trend Spread", m_wk, mg_wk),
            ("Engine 4: Top-10 NIFTY50 Calm IV/HV OTM+1", m_stk, mg_stk),
            ("TIER 2: Index Core Duo (E1 + E2)", port_idx_core, mg_bn + mg_nf),
            ("TIER 3: Index Trio (E1 + E2 + E3)", port_idx_all, mg_bn + mg_nf + mg_wk),
            ("TIER 4: ALL-WEATHER 4-ENGINE (E1+E2+E3+E4)", port_all4, mg_bn + mg_nf + mg_wk + mg_stk),
        ]

        header = f"{'Strategy / Portfolio':44s} | {'NetPnL':>9s} | {'Marg':>6s} | {'AnnROI':>6s} | {'NegM':>5s} | {'WorstM':>8s} | {'MDD':>7s} | {'Sharpe':>6s} | {'IS(8m)':>8s} | {'OOS(6m)':>8s}"
        print(header)
        print("-" * len(header))
        for name, mdict, mg in rows:
            mt = compute_metrics(mdict, mg)
            print(
                f"{name:44s} | {mt['tot']:9,.0f} | {mt['margin']/1e5:5.2f}L | {mt['ann_roi']:5.1f}% | "
                f"{mt['neg']:2d}/14 | {mt['worst']:8,.0f} | {mt['mdd']:7,.0f} | {mt['sharpe']:6.2f} | "
                f"{mt['is_tot']:8,.0f} | {mt['oos_tot']:8,.0f}"
            )

        print("\nMonthly Net P&L Breakdown (Rs):")
        print(f"{'Month':8s} | {'E1_BN14':>8s} | {'E2_NF14':>8s} | {'E3_WkNF':>8s} | {'E4_Stk10':>8s} | {'TIER2_Idx':>9s} | {'TIER3_Idx':>9s} | {'TIER4_All':>9s}")
        print("-" * 86)
        for ym in FULL_MONTHS:
            t2 = m_bn[ym] + m_nf[ym]
            t3 = t2 + m_wk[ym]
            t4 = t3 + m_stk[ym]
            print(
                f"{ym:8s} | {m_bn[ym]:8,.0f} | {m_nf[ym]:8,.0f} | {m_wk[ym]:8,.0f} | {m_stk[ym]:8,.0f} | "
                f"{t2:9,.0f} | {t3:9,.0f} | {t4:9,.0f}"
            )
        tot_chg = sum(t["chg"] for lst in (tr_bn, tr_nf, tr_wk, tr_stk) for t in lst)
        tot_tr = len(tr_bn) + len(tr_nf) + len(tr_wk) + len(tr_stk)
        print(f"\nTotal Trades (All 4 Engines): {tot_tr} | Total Zerodha Statutory+Brokerage Charges Paid: Rs {tot_chg:,.0f}\n")


if __name__ == "__main__":
    main()
