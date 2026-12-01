"""Short Straddle Backtesting Engine: Positional Entry (Start-of-Month or Any Date) to Monthly Expiry or SL."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from bhavcopy_loader import BhavcopyStore, OptionRow
from zerodha_charges import (
    ZerodhaCostBreakdown,
    calculate_straddle_charges,
    estimate_straddle_margin,
)


SL_MULTIPLIERS = [
    {"value": 0.5, "label": "Y / 2 (0.50×)"},
    {"value": 0.2, "label": "Y × 0.20"},
    {"value": 0.25, "label": "Y / 4 (0.25×)"},
    {"value": 0.3, "label": "Y × 0.30"},
    {"value": 0.4, "label": "Y × 0.40"},
    {"value": 0.6, "label": "Y × 0.60"},
    {"value": 0.75, "label": "Y × 0.75"},
    {"value": 1.0, "label": "Y × 1.00"},
]


def pick_monthly_expiry(trade_date: str, available_expiries: List[str]) -> Optional[str]:
    """Return the monthly expiry >= trade_date (last expiry of current month, else next month)."""
    future = sorted(e for e in available_expiries if e >= trade_date)
    if not future:
        return None
    cur_ym = trade_date[:7]
    cur_month_exps = [e for e in future if e[:7] == cur_ym]
    if cur_month_exps:
        return cur_month_exps[-1]
    next_ym = future[0][:7]
    next_month_exps = [e for e in future if e[:7] == next_ym]
    return next_month_exps[-1]


def _select_atm_strike(
    exp_options: Dict[Tuple[float, str], OptionRow],
    ref_price: float,
) -> Optional[Tuple[float, OptionRow, OptionRow]]:
    """Find the ATM strike closest to `ref_price` where both CE and PE have valid positive Close prices."""
    strikes = sorted({strike for (strike, _) in exp_options.keys()})
    valid: List[Tuple[float, OptionRow, OptionRow]] = []
    for s in strikes:
        ce = exp_options.get((s, "CE"))
        pe = exp_options.get((s, "PE"))
        if ce is None or pe is None:
            continue
        if ce.close > 0 and pe.close > 0:
            valid.append((s, ce, pe))
    if not valid:
        return None
    if ref_price > 0:
        return min(valid, key=lambda item: abs(item[0] - ref_price))
    return min(valid, key=lambda item: abs(item[1].close - item[2].close))


def _compute_sl_setup(ce_entry: float, pe_entry: float, sl_mult: float) -> Dict[str, object]:
    """Identify X (higher premium), Y (lower premium, Y <= X), and SL triggers."""
    if ce_entry >= pe_entry:
        x_leg, x_entry = "CE", ce_entry
        y_leg, y_entry = "PE", pe_entry
    else:
        x_leg, x_entry = "PE", pe_entry
        y_leg, y_entry = "CE", ce_entry

    sl_offset = round(y_entry * sl_mult, 4)
    x_sl = round(x_entry + sl_offset, 2)
    y_sl = round(y_entry + sl_offset, 2)
    combined_sl = round(x_entry + y_entry + sl_offset, 2)
    return {
        "x_leg": x_leg,
        "x_entry": round(x_entry, 2),
        "y_leg": y_leg,
        "y_entry": round(y_entry, 2),
        "sl_offset": round(sl_offset, 2),
        "x_sl": x_sl,
        "y_sl": y_sl,
        "combined_sl": combined_sl,
    }


def _simulate_trade_result(
    *,
    month: str,
    entry_date: str,
    exit_date: str,
    ce_exit_date: str,
    pe_exit_date: str,
    expiry: str,
    atm_strike: float,
    spot_entry: float,
    spot_exit: float,
    ce_entry: float,
    pe_entry: float,
    ce_exit: float,
    pe_exit: float,
    ce_sl_hit: bool,
    pe_sl_hit: bool,
    exit_reason: str,
    lots: int,
    lot_size: int,
    sl_setup: Dict[str, object],
    is_expiry_exit: bool,
) -> Dict[str, object]:
    qty = lots * lot_size
    gross_pnl = ((ce_entry - ce_exit) + (pe_entry - pe_exit)) * qty
    charges: ZerodhaCostBreakdown = calculate_straddle_charges(
        sell_ce=ce_entry,
        sell_pe=pe_entry,
        buy_ce=ce_exit,
        buy_pe=pe_exit,
        qty=qty,
        ce_expired_worthless=(is_expiry_exit and not ce_sl_hit and ce_exit <= 0.05),
        pe_expired_worthless=(is_expiry_exit and not pe_sl_hit and pe_exit <= 0.05),
    )
    net_pnl = gross_pnl - charges.total
    margin = estimate_straddle_margin(atm_strike, qty)

    return {
        "month": month,
        "entry_date": entry_date,
        "exit_date": exit_date,
        "ce_exit_date": ce_exit_date,
        "pe_exit_date": pe_exit_date,
        "expiry": expiry,
        "atm_strike": atm_strike,
        "spot_entry": round(spot_entry, 2),
        "spot_exit": round(spot_exit, 2),
        "lots": lots,
        "lot_size": lot_size,
        "qty": qty,
        "ce_entry": round(ce_entry, 2),
        "pe_entry": round(pe_entry, 2),
        "ce_exit": round(ce_exit, 2),
        "pe_exit": round(pe_exit, 2),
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
        "premium_collected": round((ce_entry + pe_entry) * qty, 2),
        "gross_pnl": round(gross_pnl, 2),
        "charges": charges.to_dict(),
        "net_pnl": round(net_pnl, 2),
        "est_margin": margin,
    }


def _run_single_entry(
    store: BhavcopyStore,
    symbol: str,
    entry_dt: str,
    all_dates: List[str],
    lots: int,
    sl_mult: float,
    sl_mode: str,
) -> Optional[Dict[str, object]]:
    """Simulate 1 positional straddle entered on `entry_dt` and held until Monthly Expiry or SL."""
    entry_day = store.get_symbol_day(entry_dt, symbol)
    if entry_day is None or not entry_day.options_by_expiry:
        return None

    expiry = pick_monthly_expiry(entry_dt, list(entry_day.options_by_expiry.keys()))
    if not expiry:
        return None

    exp_opts = entry_day.options_by_expiry[expiry]
    atm_pick = _select_atm_strike(exp_opts, entry_day.underlying_close)
    if atm_pick is None:
        return None

    atm, ce_entry_row, pe_entry_row = atm_pick
    lot_size = ce_entry_row.lot_size or entry_day.lot_size or 1
    ce_entry = ce_entry_row.close
    pe_entry = pe_entry_row.close
    sl_setup = _compute_sl_setup(ce_entry, pe_entry, sl_mult)

    ce_sl = sl_setup["x_sl"] if sl_setup["x_leg"] == "CE" else sl_setup["y_sl"]
    pe_sl = sl_setup["x_sl"] if sl_setup["x_leg"] == "PE" else sl_setup["y_sl"]

    ce_open_flag = True
    pe_open_flag = True
    ce_exit = ce_entry
    pe_exit = pe_entry
    ce_exit_dt = entry_dt
    pe_exit_dt = entry_dt
    ce_sl_hit = False
    pe_sl_hit = False
    exit_dt = entry_dt
    spot_exit = entry_day.underlying_close
    exit_reason = "Monthly Expiry" if entry_dt == expiry else "No Follow-up Data"

    hold_dates = [d for d in all_dates if entry_dt < d <= expiry]
    for cur_dt in hold_dates:
        cur_day = store.get_symbol_day(cur_dt, symbol)
        if not cur_day:
            continue
        cur_opts = cur_day.options_by_expiry.get(expiry, {})
        ce_r = cur_opts.get((atm, "CE"))
        pe_r = cur_opts.get((atm, "PE"))
        if ce_r is None or pe_r is None:
            continue

        exit_dt = cur_dt
        spot_exit = cur_day.underlying_close

        if sl_mode == "per_leg":
            if ce_open_flag:
                if ce_r.open >= ce_sl > 0:
                    ce_exit = round(ce_r.open, 2)
                    ce_exit_dt = cur_dt
                    ce_sl_hit = True
                    ce_open_flag = False
                elif ce_r.high >= ce_sl:
                    ce_exit = round(ce_sl, 2)
                    ce_exit_dt = cur_dt
                    ce_sl_hit = True
                    ce_open_flag = False
            if pe_open_flag:
                if pe_r.open >= pe_sl > 0:
                    pe_exit = round(pe_r.open, 2)
                    pe_exit_dt = cur_dt
                    pe_sl_hit = True
                    pe_open_flag = False
                elif pe_r.high >= pe_sl:
                    pe_exit = round(pe_sl, 2)
                    pe_exit_dt = cur_dt
                    pe_sl_hit = True
                    pe_open_flag = False

            if not ce_open_flag and not pe_open_flag:
                exit_reason = "Both Legs SL"
                break

        elif sl_mode == "x_leg_only":
            x_is_ce = sl_setup["x_leg"] == "CE"
            x_r = ce_r if x_is_ce else pe_r
            y_r = pe_r if x_is_ce else ce_r
            x_sl_px = sl_setup["x_sl"]
            hit_x = False
            if x_r.open >= x_sl_px > 0:
                x_exit_px = round(x_r.open, 2)
                hit_x = True
            elif x_r.high >= x_sl_px:
                x_exit_px = round(x_sl_px, 2)
                hit_x = True

            if hit_x:
                y_exit_px = round(y_r.close, 2)
                if x_is_ce:
                    ce_exit, pe_exit = x_exit_px, y_exit_px
                    ce_sl_hit = True
                else:
                    pe_exit, ce_exit = x_exit_px, y_exit_px
                    pe_sl_hit = True
                ce_exit_dt = pe_exit_dt = cur_dt
                ce_open_flag = pe_open_flag = False
                exit_reason = f"X-Leg ({sl_setup['x_leg']}) SL"
                break

        else:
            comb_sl = sl_setup["combined_sl"]
            open_sum = (ce_r.open + pe_r.open) if (ce_r.open > 0 and pe_r.open > 0) else 0.0
            close_sum = ce_r.close + pe_r.close
            worst_proxy = max(ce_r.high + pe_r.low, ce_r.low + pe_r.high)
            if open_sum >= comb_sl:
                ce_exit, pe_exit = round(ce_r.open, 2), round(pe_r.open, 2)
                ce_exit_dt = pe_exit_dt = cur_dt
                ce_open_flag = pe_open_flag = False
                exit_reason = "Combined SL (Gap)"
                break
            if close_sum >= comb_sl or worst_proxy >= comb_sl:
                base_ce = ce_r.close if close_sum >= comb_sl else ce_r.high
                base_pe = pe_r.close if close_sum >= comb_sl else pe_r.low
                scale = comb_sl / max(base_ce + base_pe, 1e-6)
                ce_exit = round(base_ce * scale, 2)
                pe_exit = round(base_pe * scale, 2)
                ce_exit_dt = pe_exit_dt = cur_dt
                ce_open_flag = pe_open_flag = False
                exit_reason = "Combined SL"
                break

        if ce_open_flag:
            ce_exit = round(ce_r.close, 2)
            ce_exit_dt = cur_dt
        if pe_open_flag:
            pe_exit = round(pe_r.close, 2)
            pe_exit_dt = cur_dt

    if (ce_open_flag or pe_open_flag) and hold_dates:
        if exit_dt == expiry:
            if ce_sl_hit:
                exit_reason = "CE SL + Expiry"
            elif pe_sl_hit:
                exit_reason = "PE SL + Expiry"
            else:
                exit_reason = "Monthly Expiry"
        else:
            if ce_sl_hit:
                exit_reason = "CE SL + Period End"
            elif pe_sl_hit:
                exit_reason = "PE SL + Period End"
            else:
                exit_reason = "Period End"

    return _simulate_trade_result(
        month=entry_dt[:7],
        entry_date=entry_dt,
        exit_date=exit_dt,
        ce_exit_date=ce_exit_dt,
        pe_exit_date=pe_exit_dt,
        expiry=expiry,
        atm_strike=atm,
        spot_entry=entry_day.underlying_close,
        spot_exit=spot_exit,
        ce_entry=ce_entry,
        pe_entry=pe_entry,
        ce_exit=ce_exit,
        pe_exit=pe_exit,
        ce_sl_hit=ce_sl_hit,
        pe_sl_hit=pe_sl_hit,
        exit_reason=exit_reason,
        lots=lots,
        lot_size=lot_size,
        sl_setup=sl_setup,
        is_expiry_exit=(exit_dt == expiry),
    )


def _resolve_entry_dates(
    store: BhavcopyStore,
    from_month: str,
    to_month: str,
    entry_day: int = 1,
    entry_date: Optional[str] = None,
) -> Tuple[List[str], List[str]]:
    """Determine target entry date(s) from either an exact `entry_date` or `entry_day` of each month."""
    all_dates = sorted(store.index.files_by_date.keys()) if store.index else []
    if not all_dates:
        return [], []

    if entry_date:
        # Pick exact date if present, else nearest trading day >= entry_date
        match = next((d for d in all_dates if d >= entry_date), None)
        if not match:
            return [], [entry_date]
        return [match], []

    if from_month > to_month:
        from_month, to_month = to_month, from_month

    selected_months = [
        m["key"] for m in (store.index.months if store.index else [])
        if from_month <= m["key"] <= to_month
    ]
    entry_dates: List[str] = []
    skipped: List[str] = []
    day_num = max(1, min(31, int(entry_day or 1)))

    for ym in selected_months:
        target = f"{ym}-{day_num:02d}"
        month_dates = [d for d in all_dates if d[:7] == ym]
        picked = next((d for d in month_dates if d >= target), None)
        if picked:
            entry_dates.append(picked)
        else:
            skipped.append(ym)

    return entry_dates, skipped


def run_straddle_backtest(
    store: BhavcopyStore,
    symbol: str,
    from_month: str,
    to_month: str,
    lots: int = 1,
    sl_mult: float = 0.5,
    sl_mode: str = "per_leg",
    entry_day: int = 1,
    entry_date: Optional[str] = None,
) -> Dict[str, object]:
    """Run a Positional Short Straddle backtest held until Monthly Expiry or Stop Loss."""
    if lots < 1:
        lots = 1
    if sl_mult <= 0:
        sl_mult = 0.5
    if from_month > to_month:
        from_month, to_month = to_month, from_month

    all_dates = sorted(store.index.files_by_date.keys()) if store.index else []
    entry_dates, skipped = _resolve_entry_dates(store, from_month, to_month, entry_day, entry_date)
    if not entry_dates:
        return {
            "error": "No valid entry trading date found for the selected month range / entry date.",
            "trades": [],
            "summary": {},
        }

    trades: List[Dict[str, object]] = []
    for dt in entry_dates:
        trade = _run_single_entry(store, symbol, dt, all_dates, lots, sl_mult, sl_mode)
        if trade is not None:
            trades.append(trade)
        else:
            skipped.append(dt)

    summary = _build_summary(
        trades, symbol, from_month, to_month, lots, sl_mult, sl_mode, skipped,
        entry_day=entry_day, entry_date=entry_date,
    )
    return {
        "is_batch": False,
        "summary": summary,
        "trades": trades,
        "skipped_months": skipped,
    }


def _build_summary(
    trades: List[Dict[str, object]],
    symbol: str,
    from_month: str,
    to_month: str,
    lots: int,
    sl_mult: float,
    sl_mode: str,
    skipped_months: List[str],
    *,
    entry_day: int = 1,
    entry_date: Optional[str] = None,
) -> Dict[str, object]:
    total_trades = len(trades)
    if total_trades == 0:
        return {
            "symbol": symbol,
            "from_month": from_month,
            "to_month": to_month,
            "entry_day": entry_day,
            "entry_date": entry_date,
            "lots": lots,
            "lot_size": 0,
            "qty": 0,
            "sl_mult": sl_mult,
            "sl_mode": sl_mode,
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": 0.0,
            "sl_hits": 0,
            "gross_pnl": 0.0,
            "total_charges": 0.0,
            "net_pnl": 0.0,
            "avg_net_pnl": 0.0,
            "max_drawdown": 0.0,
            "est_margin": 0.0,
            "roi_pct": 0.0,
            "charges_breakdown": {
                "brokerage": 0.0, "stt": 0.0, "exchange_txn": 0.0,
                "ipft": 0.0, "sebi_charges": 0.0, "stamp_duty": 0.0,
                "gst": 0.0, "total": 0.0,
            },
            "equity_curve": [],
            "skipped_count": len(skipped_months),
        }

    wins = sum(1 for t in trades if t["net_pnl"] > 0)
    losses = total_trades - wins
    sl_hits = sum(1 for t in trades if t["sl_hit"])
    gross_pnl = sum(t["gross_pnl"] for t in trades)
    total_charges = sum(t["charges"]["total"] for t in trades)
    net_pnl = sum(t["net_pnl"] for t in trades)

    agg_charges = {
        "brokerage": round(sum(t["charges"]["brokerage"] for t in trades), 2),
        "stt": round(sum(t["charges"]["stt"] for t in trades), 2),
        "exchange_txn": round(sum(t["charges"]["exchange_txn"] for t in trades), 2),
        "ipft": round(sum(t["charges"]["ipft"] for t in trades), 2),
        "sebi_charges": round(sum(t["charges"]["sebi_charges"] for t in trades), 2),
        "stamp_duty": round(sum(t["charges"]["stamp_duty"] for t in trades), 2),
        "gst": round(sum(t["charges"]["gst"] for t in trades), 2),
        "total": round(total_charges, 2),
    }

    cum_net = 0.0
    peak = 0.0
    max_dd = 0.0
    equity_curve = []

    for t in trades:
        cum_net += t["net_pnl"]
        if cum_net > peak:
            peak = cum_net
        dd = peak - cum_net
        if dd > max_dd:
            max_dd = dd
        equity_curve.append({
            "date": t["exit_date"],
            "entry_date": t["entry_date"],
            "month": t["month"],
            "net_pnl": t["net_pnl"],
            "cum_net_pnl": round(cum_net, 2),
            "atm_strike": t["atm_strike"],
            "expiry": t["expiry"],
            "exit_reason": t["exit_reason"],
        })

    avg_margin = sum(t["est_margin"] for t in trades) / total_trades
    roi_pct = (net_pnl / avg_margin * 100.0) if avg_margin > 0 else 0.0

    return {
        "symbol": symbol,
        "from_month": from_month,
        "to_month": to_month,
        "entry_day": entry_day,
        "entry_date": entry_date,
        "lots": lots,
        "lot_size": trades[0]["lot_size"],
        "qty": trades[0]["qty"],
        "sl_mult": sl_mult,
        "sl_mode": sl_mode,
        "total_trades": total_trades,
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / total_trades * 100.0, 1),
        "sl_hits": sl_hits,
        "gross_pnl": round(gross_pnl, 2),
        "total_charges": round(total_charges, 2),
        "net_pnl": round(net_pnl, 2),
        "avg_net_pnl": round(net_pnl / total_trades, 2),
        "max_drawdown": round(max_dd, 2),
        "est_margin": round(avg_margin, 2),
        "roi_pct": round(roi_pct, 2),
        "charges_breakdown": agg_charges,
        "equity_curve": equity_curve,
        "skipped_count": len(skipped_months),
    }


def run_batch_straddle_backtest(
    store: BhavcopyStore,
    scope: str,  # "nifty50" | "all_stocks" | "all"
    from_month: str,
    to_month: str,
    lots: int = 1,
    sl_mult: float = 0.5,
    sl_mode: str = "per_leg",
    entry_day: int = 1,
    entry_date: Optional[str] = None,
) -> Dict[str, object]:
    """Run Positional Short Straddle backtest across all matching stocks at once."""
    if not store.index or not store.index.symbols:
        return {"error": "No symbols found in Bhavcopy directory.", "is_batch": True, "stocks": [], "summary": {}}

    if scope == "nifty50":
        target_syms = [s for s in store.index.symbols if s.get("is_nifty50")]
        scope_label = "All NIFTY 50 Stocks"
    elif scope == "all_stocks":
        target_syms = [s for s in store.index.symbols if s.get("group") != "Index"]
        scope_label = "All F&O Stocks"
    else:
        target_syms = list(store.index.symbols)
        scope_label = "All Symbols"

    if not target_syms:
        return {"error": "No matching stocks found for the selected scope.", "is_batch": True, "stocks": [], "summary": {}}

    stock_rows: List[Dict[str, object]] = []
    agg_charges = {
        "brokerage": 0.0, "stt": 0.0, "exchange_txn": 0.0,
        "ipft": 0.0, "sebi_charges": 0.0, "stamp_duty": 0.0,
        "gst": 0.0, "total": 0.0,
    }
    monthly_totals: Dict[str, float] = {}

    for sym_info in target_syms:
        sym = str(sym_info["symbol"])
        res = run_straddle_backtest(
            store=store,
            symbol=sym,
            from_month=from_month,
            to_month=to_month,
            lots=lots,
            sl_mult=sl_mult,
            sl_mode=sl_mode,
            entry_day=entry_day,
            entry_date=entry_date,
        )
        sm = res.get("summary", {})
        if not sm or sm.get("total_trades", 0) == 0:
            continue

        for k in agg_charges:
            agg_charges[k] += sm["charges_breakdown"].get(k, 0.0)

        for t in res.get("trades", []):
            m_key = t["month"]
            monthly_totals[m_key] = monthly_totals.get(m_key, 0.0) + t["net_pnl"]

        stock_rows.append({
            "symbol": sym,
            "group": sym_info["group"],
            "lot_size": sm["lot_size"],
            "qty": sm["qty"],
            "total_trades": sm["total_trades"],
            "wins": sm["wins"],
            "losses": sm["losses"],
            "win_rate": sm["win_rate"],
            "sl_hits": sm["sl_hits"],
            "gross_pnl": sm["gross_pnl"],
            "total_charges": sm["total_charges"],
            "net_pnl": sm["net_pnl"],
            "est_margin": sm["est_margin"],
            "roi_pct": sm["roi_pct"],
            "trades": res.get("trades", []),
        })

    if not stock_rows:
        return {
            "error": "No valid stock trades found for the selected month range / entry date.",
            "is_batch": True,
            "stocks": [],
            "summary": {},
        }

    stock_rows.sort(key=lambda r: r["net_pnl"], reverse=True)

    total_stocks = len(stock_rows)
    profitable_stocks = sum(1 for r in stock_rows if r["net_pnl"] > 0)
    total_trades = sum(r["total_trades"] for r in stock_rows)
    total_wins = sum(r["wins"] for r in stock_rows)
    total_sl_hits = sum(r["sl_hits"] for r in stock_rows)
    gross_pnl = round(sum(r["gross_pnl"] for r in stock_rows), 2)
    total_charges = round(sum(r["total_charges"] for r in stock_rows), 2)
    net_pnl = round(sum(r["net_pnl"] for r in stock_rows), 2)
    total_margin = round(sum(r["est_margin"] for r in stock_rows), 2)
    roi_pct = round((net_pnl / total_margin * 100.0) if total_margin > 0 else 0.0, 2)

    agg_charges = {k: round(v, 2) for k, v in agg_charges.items()}

    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    equity_curve = []
    for ym in sorted(monthly_totals.keys()):
        m_pnl = round(monthly_totals[ym], 2)
        cum = round(cum + m_pnl, 2)
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
        equity_curve.append({
            "date": ym,
            "month": ym,
            "net_pnl": m_pnl,
            "cum_net_pnl": cum,
            "atm_strike": f"{total_stocks} stocks",
        })

    return {
        "is_batch": True,
        "scope": scope,
        "scope_label": scope_label,
        "summary": {
            "symbol": scope_label,
            "from_month": from_month,
            "to_month": to_month,
            "entry_day": entry_day,
            "entry_date": entry_date,
            "lots": lots,
            "sl_mult": sl_mult,
            "sl_mode": sl_mode,
            "total_stocks": total_stocks,
            "profitable_stocks": profitable_stocks,
            "stock_win_rate": round(profitable_stocks / total_stocks * 100.0, 1),
            "total_trades": total_trades,
            "wins": total_wins,
            "losses": total_trades - total_wins,
            "win_rate": round(total_wins / total_trades * 100.0, 1) if total_trades else 0.0,
            "sl_hits": total_sl_hits,
            "gross_pnl": gross_pnl,
            "total_charges": total_charges,
            "net_pnl": net_pnl,
            "avg_net_pnl": round(net_pnl / total_stocks, 2),
            "max_drawdown": round(max_dd, 2),
            "est_margin": total_margin,
            "roi_pct": roi_pct,
            "charges_breakdown": agg_charges,
            "equity_curve": equity_curve,
        },
        "stocks": stock_rows,
    }
