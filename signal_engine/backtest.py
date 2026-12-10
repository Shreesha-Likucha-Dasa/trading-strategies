"""Signal Validation Backtester & Live Universe Scanner for Flagship Straddle Signal Engine."""

from __future__ import annotations

from bisect import bisect_right
import hashlib
import json
import os
import pickle
import threading
import zlib
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from zerodha_charges import calculate_straddle_charges, estimate_straddle_margin
from .live_research import LiveResearchEngine
from .scoring import LONG_THRESHOLD_DEFAULT, evaluate_signal_row, score_long_straddle, score_short_straddle
from .store import SignalDataStore, trim_heap


def _safe_num(val: Any, ndigits: int = 2) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if np.isnan(f) or np.isinf(f):
            return None
        return round(f, ndigits)
    except (TypeError, ValueError):
        return None


def simulate_long_straddle_trade(
    store: SignalDataStore,
    symbol: str,
    entry_dt: str,
    exp_dt: str,
    strike: float,
    ce_entry: float,
    pe_entry: float,
    lot_size: int,
    lots: int,
    entry_td_dte: int,
    exit_mode: str,
    all_dates: List[str],
    date_to_idx: Dict[str, int],
    ivp_lookup: Dict[Tuple[str, str], float],
) -> Optional[Dict[str, Any]]:
    """Simulate a pure Long ATM Straddle under 3-Trigger Dynamic Exit or Hold to Expiry."""
    p0 = ce_entry + pe_entry
    if p0 <= 0 or ce_entry <= 0 or pe_entry <= 0:
        return None

    qty = max(1, int(lots)) * max(1, int(lot_size))
    si = bisect_right(all_dates, entry_dt)
    ei = bisect_right(all_dates, exp_dt)
    hold_dates = all_dates[si:ei]

    ce_x, pe_x = ce_entry, pe_entry
    exit_dt = entry_dt
    spot_exit = None
    ex_reason = "Monthly Expiry" if entry_dt == exp_dt else "No Follow-up Data"
    p_max = p0
    peak_mtm_pct = 0.0
    trail_active = False
    cutoff_dte = max(10, int(round(0.5 * max(1, entry_td_dte))))

    for cur_dt in hold_dates:
        cur = store.get_slim_day(cur_dt, symbol)
        if not cur:
            continue
        copts = cur.options_by_expiry.get(exp_dt, {})
        cr, pr = copts.get((strike, "CE")), copts.get((strike, "PE"))
        if not cr or not pr:
            continue
        co, _, _, cc, _ = cr
        po, _, _, pc, _ = pr
        if cc <= 0 or pc <= 0:
            continue

        spot_exit = float(cur.underlying_close or 0.0)

        if exit_mode == "dynamic":
            p_open = (co + po) if (co > 0 and po > 0) else 0.0
            cur_stop = max(1.02 * p0, 0.88 * p_max) if trail_active else 0.75 * p0
            if p_open > 0 and p_open <= cur_stop:
                ce_x, pe_x = round(co, 2), round(po, 2)
                exit_dt = cur_dt
                ex_reason = "Trail Gap SL" if trail_active else "Hard SL -25% (Gap)"
                break

        ce_x, pe_x = round(cc, 2), round(pc, 2)
        exit_dt = cur_dt
        pt = cc + pc
        if pt > p_max:
            p_max = pt
            peak_mtm_pct = max(peak_mtm_pct, (p_max / p0 - 1.0) * 100.0)

        if exit_mode == "dynamic":
            cur_stop = max(1.02 * p0, 0.88 * p_max) if trail_active else 0.75 * p0
            if pt <= cur_stop:
                ex_reason = "Trail Lock/SL (+15%)" if trail_active else "Hard SL -25%"
                break
            if pt >= 1.15 * p0:
                trail_active = True

            if pt >= 1.40 * p0:
                ex_reason = "Target +40%"
                break
            cur_ivp = ivp_lookup.get((cur_dt, symbol))
            if cur_ivp is not None and not np.isnan(cur_ivp) and float(cur_ivp) >= 75.0:
                ex_reason = "IVP Exhaust >=75"
                break

            rem_td = date_to_idx.get(exp_dt, ei) - date_to_idx.get(cur_dt, si)
            if rem_td <= cutoff_dte:
                ex_reason = f"Time Cutoff ({cutoff_dte}-DTE)"
                break

    if ex_reason == "No Follow-up Data" and hold_dates:
        ex_reason = "Monthly Expiry" if exit_dt == exp_dt else "Period End"

    is_exp = exit_dt == exp_dt and ex_reason == "Monthly Expiry"
    gross = ((ce_x - ce_entry) + (pe_x - pe_entry)) * qty
    charges = calculate_straddle_charges(
        sell_ce=ce_x, sell_pe=pe_x, buy_ce=ce_entry, buy_pe=pe_entry, qty=qty,
        ce_expired_worthless=(is_exp and ce_x <= 0.05),
        pe_expired_worthless=(is_exp and pe_x <= 0.05),
    ).to_dict()
    net = gross - charges["total"]

    return {
        "entry_value": round(p0 * qty, 2),
        "gross_pnl": round(gross, 2),
        "charges_total": round(charges["total"], 2),
        "net_pnl": round(net, 2),
        "peak_mtm_pct": round(peak_mtm_pct, 1),
        "exit_date": exit_dt,
        "exit_reason": ex_reason,
        "spot_exit": round(spot_exit, 2) if spot_exit is not None else None,
        "qty": qty,
    }


def simulate_short_straddle_trade(
    store: SignalDataStore,
    symbol: str,
    entry_dt: str,
    exp_dt: str,
    strike: float,
    ce_entry: float,
    pe_entry: float,
    lot_size: int,
    lots: int,
    exit_mode: str,
    all_dates: List[str],
) -> Optional[Dict[str, Any]]:
    """Simulate a Short ATM Straddle under Dynamic Exit (SL 0.75Y + MTC + PT40) or Hold to Expiry."""
    p0 = ce_entry + pe_entry
    if p0 <= 0 or ce_entry <= 0 or pe_entry <= 0:
        return None

    qty = max(1, int(lots)) * max(1, int(lot_size))
    si = bisect_right(all_dates, entry_dt)
    ei = bisect_right(all_dates, exp_dt)
    hold_dates = all_dates[si:ei]

    ce_x, pe_x = ce_entry, pe_entry
    exit_dt = entry_dt
    spot_exit = None
    ex_reason = "Monthly Expiry" if entry_dt == exp_dt else "No Follow-up Data"

    sl_off = 0.75 * min(ce_entry, pe_entry)
    ce_sl = ce_entry + sl_off
    pe_sl = pe_entry + sl_off
    ce_open = pe_open = True
    ce_sl_hit = pe_sl_hit = False
    peak_mtm_pct = 0.0

    for cur_dt in hold_dates:
        cur = store.get_slim_day(cur_dt, symbol)
        if not cur:
            continue
        copts = cur.options_by_expiry.get(exp_dt, {})
        cr, pr = copts.get((strike, "CE")), copts.get((strike, "PE"))
        if not cr or not pr:
            continue
        co, ch, _, cc, _ = cr
        po, ph, _, pc, _ = pr
        exit_dt = cur_dt
        spot_exit = float(cur.underlying_close or 0.0)

        if exit_mode == "dynamic":
            if ce_open:
                if co >= ce_sl > 0:
                    ce_x = round(co, 2); ce_sl_hit = True; ce_open = False
                elif ch >= ce_sl:
                    ce_x = round(ce_sl, 2); ce_sl_hit = True; ce_open = False
                else:
                    ce_x = round(cc, 2)
            if pe_open:
                if po >= pe_sl > 0:
                    pe_x = round(po, 2); pe_sl_hit = True; pe_open = False
                elif ph >= pe_sl:
                    pe_x = round(pe_sl, 2); pe_sl_hit = True; pe_open = False
                else:
                    pe_x = round(pc, 2)

            if not ce_open and pe_open:
                pe_sl = min(pe_sl, pe_entry)
            if not pe_open and ce_open:
                ce_sl = min(ce_sl, ce_entry)

            if not ce_open and not pe_open:
                ex_reason = "Both Legs SL"
                break
        else:
            ce_x, pe_x = round(cc, 2), round(pc, 2)

        pt = ce_x + pe_x
        peak_mtm_pct = max(peak_mtm_pct, ((p0 - pt) / p0) * 100.0)
        if exit_mode == "dynamic" and (p0 - pt) >= 0.40 * p0:
            ex_reason = "Profit Target (40%)"
            break

    if ex_reason == "No Follow-up Data" and hold_dates:
        if exit_dt == exp_dt:
            if ce_sl_hit:
                ex_reason = "CE SL + Expiry"
            elif pe_sl_hit:
                ex_reason = "PE SL + Expiry"
            else:
                ex_reason = "Monthly Expiry"
        else:
            ex_reason = "Period End"

    is_exp = exit_dt == exp_dt and "Target" not in ex_reason
    gross = ((ce_entry - ce_x) + (pe_entry - pe_x)) * qty
    charges = calculate_straddle_charges(
        sell_ce=ce_entry, sell_pe=pe_entry, buy_ce=ce_x, buy_pe=pe_x, qty=qty,
        ce_expired_worthless=(is_exp and not ce_sl_hit and ce_x <= 0.05),
        pe_expired_worthless=(is_exp and not pe_sl_hit and pe_x <= 0.05),
    ).to_dict()
    net = gross - charges["total"]

    return {
        "entry_value": round(p0 * qty, 2),
        "gross_pnl": round(gross, 2),
        "charges_total": round(charges["total"], 2),
        "net_pnl": round(net, 2),
        "peak_mtm_pct": round(peak_mtm_pct, 1),
        "exit_date": exit_dt,
        "exit_reason": ex_reason,
        "spot_exit": round(spot_exit, 2) if spot_exit is not None else None,
        "qty": qty,
    }


def _trade_record_payload(
    row: Dict[str, Any],
    ev: Dict[str, Any],
    side: str,
    sim: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "entry_date": str(row["date"]),
        "month": str(row["month"]),
        "symbol": str(row["symbol"]),
        "strategy_side": side,
        "signal_label": "LONG STRADDLE" if side == "long" else "SHORT STRADDLE",
        "score": float(ev["score"]),
        "strike": int(ev["atm_strike"]) if float(ev["atm_strike"]).is_integer() else ev["atm_strike"],
        "expiry": ev["expiry"],
        "entry_value": sim["entry_value"],
        "peak_mtm_pct": sim["peak_mtm_pct"],
        "exit_date": sim["exit_date"],
        "exit_reason": sim["exit_reason"],
        "gross_pnl": sim["gross_pnl"],
        "charges_total": sim["charges_total"],
        "net_pnl": sim["net_pnl"],
        "outcome": "HIT" if sim["net_pnl"] > 0 else "MISS",
        "spot_entry": _safe_num(row.get("spot"), 2),
        "spot_exit": sim.get("spot_exit"),
        "iv": ev.get("atm_iv"),
        "ivp": ev.get("ivp_252"),
        "hv20": _safe_num(row.get("hv20"), 1),
        "iv_hv": ev.get("iv_hv20"),
        "atr_pct_rank": _safe_num(row.get("atr14_pct_rank120"), 0),
        "implied_move_ratio": ev.get("implied_move_ratio"),
    }


class SignalBacktester:
    """Runs causal 2021-2026 validation & caches full candidate trade series in signal_cache.sqlite."""

    def __init__(self, store: SignalDataStore) -> None:
        self.store = store
        self._mem_eval_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def run_validation(
        self,
        *,
        scope: str = "nifty50",
        symbol: str = "NIFTY",
        from_month: str = "2021-06",
        to_month: str = "2026-11",
        lots: int = 1,
        strategy_mode: str = "long",   # "long" | "short" | "auto"
        exit_mode: str = "dynamic",    # "dynamic" | "expiry"
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, Any]:
        idx = self.store.refresh_if_needed()
        if not idx or not idx.months:
            return {"error": "No Bhavcopy data loaded."}

        if from_month > to_month:
            from_month, to_month = to_month, from_month
        strategy_mode = strategy_mode if strategy_mode in ("long", "short", "auto") else "long"
        exit_mode = exit_mode if exit_mode in ("dynamic", "expiry") else "dynamic"
        lots = max(1, int(lots or 1))
        scope = scope if scope in ("single", "nifty50", "all_stocks") else "nifty50"
        sym_clean = symbol.strip().upper()
        if scope != "single":
            sym_clean = scope

        ckey_raw = json.dumps({
            "root": idx.root_path,
            "scope": scope,
            "symbol": sym_clean,
            "from": from_month,
            "to": to_month,
            "lots": lots,
            "strat": strategy_mode,
            "exit": exit_mode,
        }, sort_keys=True)
        ckey = "sigbt_v1_" + hashlib.sha256(ckey_raw.encode("utf-8")).hexdigest()[:24]

        with self._lock:
            hit = self._mem_eval_cache.get(ckey)
        if hit is not None:
            return hit

        with self.store._lock:
            row = self.store._get_conn().execute(
                "SELECT dir_sig, payload FROM signal_eval_cache WHERE cache_key = ?",
                (ckey,),
            ).fetchone()
        if row and row[0] == idx.dir_sig:
            try:
                cached_res = pickle.loads(zlib.decompress(row[1]))
                with self._lock:
                    self._mem_eval_cache[ckey] = cached_res
                return cached_res
            except Exception:
                pass

        if progress_callback:
            progress_callback(4, 100, "Loading causal 2021–2026 feature panel...")
        panel = self.store.get_panel(progress_callback=progress_callback)
        if panel.empty:
            return {"error": "No feature data available in Bhavcopy directory."}

        all_dates = sorted(idx.files_by_date.keys())
        date_to_idx = {d: i for i, d in enumerate(all_dates)}
        dates_by_month: Dict[str, List[str]] = {}
        for d in all_dates:
            dates_by_month.setdefault(d[:7], []).append(d)

        ivp_lookup = dict(zip(zip(panel["date"], panel["symbol"]), panel["ivp_252"]))

        sub = panel[(panel["month"] >= from_month) & (panel["month"] <= to_month)]
        if scope == "single":
            sub = sub[sub["symbol"] == sym_clean]
        elif scope == "nifty50":
            sub = sub[(sub["is_nifty50"] == 1) | (sub["symbol"] == "NIFTY")]
        else:
            sub = sub[(sub["is_index"] == 0) & (sub["liq_pct"] >= 50.0) | (sub["symbol"] == "NIFTY")]

        sub = sub[(sub["long_ce_o"] > 0) & (sub["long_pe_o"] > 0)].copy()
        if sub.empty:
            return {"error": f"No eligible Bhavcopy rows found for {sym_clean} in {from_month}–{to_month}."}

        panel_by_date = {dt: grp for dt, grp in sub.groupby("date", sort=False)}
        selected_months = [m["key"] for m in idx.months if from_month <= m["key"] <= to_month]

        all_trades: List[Dict[str, Any]] = []
        n_m = max(1, len(selected_months))

        for m_i, ym in enumerate(selected_months):
            if progress_callback:
                pct = 76 + int(round((m_i / n_m) * 22))
                progress_callback(pct, 100, f"Evaluating signals {ym} ({m_i + 1}/{n_m})...")
            mdts = dates_by_month.get(ym, [])
            if len(mdts) < 5:
                continue

            # Evaluate non-overlapping entry checkpoints aligned cleanly to option DTE windows:
            # - Long: Month start (~26-30 DTE) & ~Day 8 (~20-26 DTE)
            # - Short: Month start & ~10 trading days pre-expiry (7-15 DTE)
            if strategy_mode == "short":
                ckpt_dates = [mdts[0]] + ([mdts[-10]] if len(mdts) >= 12 else [])
            else:
                ckpt_dates = [mdts[0]] + ([mdts[7]] if len(mdts) >= 12 else [])

            for dt in ckpt_dates:
                g = panel_by_date.get(dt)
                if g is None or g.empty:
                    continue
                for rec in g.to_dict("records"):
                    sym = str(rec["symbol"])
                    l_ev = score_long_straddle(rec, live_research=None)
                    s_ev = score_short_straddle(rec, live_research=None)

                    if strategy_mode == "long":
                        chosen_side, chosen_ev = "long", l_ev
                    elif strategy_mode == "short":
                        chosen_side, chosen_ev = "short", s_ev
                    else:
                        if l_ev["score"] >= s_ev["score"]:
                            chosen_side, chosen_ev = "long", l_ev
                        else:
                            chosen_side, chosen_ev = "short", s_ev

                    if chosen_side == "long":
                        sim = simulate_long_straddle_trade(
                            self.store, sym, dt, str(rec["long_exp"]), float(rec["long_atm"]),
                            float(rec["long_ce_c"]), float(rec["long_pe_c"]), int(rec["lot_size"]), lots,
                            int(rec["long_td_dte"]), exit_mode, all_dates, date_to_idx, ivp_lookup,
                        )
                    else:
                        sim = simulate_short_straddle_trade(
                            self.store, sym, dt, str(rec["short_exp"]), float(rec["short_atm"]),
                            float(rec["short_ce_c"]), float(rec["short_pe_c"]), int(rec["lot_size"]), lots,
                            exit_mode, all_dates,
                        )
                    if sim is not None:
                        all_trades.append(_trade_record_payload(rec, chosen_ev, chosen_side, sim))

        if not all_trades:
            return {"error": "No simulated trades produced for the selected parameters."}

        scope_lbl = "ALL NIFTY 50" if scope == "nifty50" else ("ALL F&O" if scope == "all_stocks" else sym_clean)
        result = {
            "scope": scope,
            "scope_label": scope_lbl,
            "from_month": selected_months[0],
            "to_month": selected_months[-1],
            "lots": lots,
            "strategy_mode": strategy_mode,
            "exit_mode": exit_mode,
            "all_trades": all_trades,
        }

        blob = zlib.compress(pickle.dumps(result, protocol=pickle.HIGHEST_PROTOCOL), level=1)
        with self.store._lock:
            c = self.store._get_conn()
            c.execute(
                """
                INSERT INTO signal_eval_cache (cache_key, dir_sig, payload)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET dir_sig = excluded.dir_sig, payload = excluded.payload
                """,
                (ckey, idx.dir_sig, blob),
            )
            c.commit()
        with self._lock:
            if len(self._mem_eval_cache) >= 6:
                self._mem_eval_cache.clear()
            self._mem_eval_cache[ckey] = result

        trim_heap()
        if progress_callback:
            progress_callback(100, 100, "Validation complete")
        return result


def build_live_signal_analysis(
    store: SignalDataStore,
    research: LiveResearchEngine,
    symbol: str,
    *,
    strategy_focus: str = "auto",
    threshold: float = LONG_THRESHOLD_DEFAULT,
    include_news: bool = True,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Evaluate one symbol on the latest Bhavcopy snapshot + live catalyst dossier."""
    if progress_callback:
        progress_callback(12, 100, f"Loading latest Bhavcopy snapshot for {symbol.strip().upper()}...")
    panel = store.get_panel(progress_callback=progress_callback)
    if panel.empty:
        return {"error": "No Bhavcopy data loaded."}
    sym = symbol.strip().upper()
    s_rows = panel[panel["symbol"] == sym]
    if s_rows.empty:
        return {"error": f"Symbol '{sym}' not found in Bhavcopy dataset."}
    latest_row = s_rows.iloc[-1].to_dict()

    as_of_date = str(latest_row["date"])
    target_cal_dte = int(latest_row.get("long_cal_dte") if strategy_focus == "long" else latest_row.get("short_cal_dte") or 20)
    quant_summary = {
        "spot": latest_row.get("spot"),
        "ivp_252": latest_row.get("ivp_252"),
        "long_iv_hv20": latest_row.get("long_iv_hv20"),
        "implied_move_ratio_15d": latest_row.get("implied_move_ratio_15d"),
        "atr14_pct_rank120": latest_row.get("atr14_pct_rank120"),
    }
    res_info = research.research_symbol(
        sym,
        as_of_date=as_of_date,
        target_cal_dte=target_cal_dte,
        quant_metrics=quant_summary,
        fetch_news=include_news,
        progress_callback=progress_callback,
    )
    if progress_callback:
        progress_callback(90, 100, f"Scoring {sym} conviction pillars...")
    out = evaluate_signal_row(latest_row, live_research=res_info, threshold=threshold, focus=strategy_focus)
    if progress_callback:
        progress_callback(100, 100, "Done")
    return out


def scan_live_universe(
    store: SignalDataStore,
    research: LiveResearchEngine,
    *,
    strategy_focus: str = "auto",
    threshold: float = LONG_THRESHOLD_DEFAULT,
    include_news: bool = True,
    top_limit: int = 40,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
) -> Dict[str, Any]:
    """Scan top liquid F&O names on latest Bhavcopy date with NSE Ban/Calendar + top catalyst news."""
    if progress_callback:
        progress_callback(8, 100, "Loading latest Bhavcopy snapshot...")
    panel = store.get_panel(progress_callback=progress_callback)
    if panel.empty:
        return {"error": "No Bhavcopy data loaded."}

    last_dt = str(panel["date"].max())
    day_df = panel[panel["date"] == last_dt].copy()
    day_df = day_df[(day_df["long_ce_c"] > 0) & (day_df["long_pe_c"] > 0)]
    day_df.sort_values(["is_nifty50", "sym_opt_vol"], ascending=[False, False], inplace=True)
    universe = day_df.head(max(10, int(top_limit or 40)))

    # Fetch ban list & NSE event calendar once (cached 30 min)
    if progress_callback:
        progress_callback(45, 100, "Checking NSE F&O ban list & event calendar...")
    research.fetch_fno_ban_list()
    research.fetch_nse_event_calendar()

    candidates: List[Dict[str, Any]] = []
    recs = universe.to_dict("records")
    n_tot = max(1, len(recs))

    for i, rec in enumerate(recs):
        sym = str(rec["symbol"])
        if progress_callback and (i % 5 == 0 or i == n_tot - 1):
            progress_callback(50 + int(45 * (i + 1) / n_tot), 100, f"Scoring {sym} ({i + 1}/{n_tot})...")
        # Fetch RSS headlines for top 10 liquid names / passing setups to keep universe scan brisk (<6s)
        d_cal = int(rec.get("long_cal_dte") or 20)
        res_info = research.research_symbol(
            sym,
            as_of_date=last_dt,
            target_cal_dte=d_cal,
            quant_metrics={"ivp_252": rec.get("ivp_252"), "long_iv_hv20": rec.get("long_iv_hv20")},
            fetch_news=(include_news and i < 10),
        )
        candidates.append(
            evaluate_signal_row(rec, live_research=res_info, threshold=threshold, focus=strategy_focus)
        )

    if progress_callback:
        progress_callback(100, 100, "Scan complete")
    return {
        "as_of_date": last_dt,
        "universe_count": len(candidates),
        "candidates": candidates,
    }
