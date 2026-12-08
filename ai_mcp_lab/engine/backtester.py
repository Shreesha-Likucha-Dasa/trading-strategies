"""1-Minute Option Execution Backtester for AI Signals.

At each checkpoint, asks the AI Agent (over the canonical MCP Adapter) for a
`BUY` / `SELL` / `NO_TRADE` + Stop Loss + Target + Reasoning decision.
Then replays forward 1-minute bars to calculate exact execution, SL/Target hits,
Zerodha 2026 charges, equity curve, and per-trade 1-minute replay charts.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional

from ai_mcp_lab.adapters.base import AISignal, MarketBrokerAdapter
from ai_mcp_lab.agent.llm_client import LLMConfig
from ai_mcp_lab.agent.trading_agent import AgentDecisionOutput, evaluate_checkpoint
from ai_mcp_lab.engine.charges import calculate_option_trade_charges, get_nifty_lot_size
from ai_mcp_lab.mcp_server.data_engine import ReplayDataStore


ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]


def build_checkpoints_for_days(days: list[str], cadence: str) -> list[str]:
    """Generate IST ISO checkpoint timestamps for the requested trading days."""
    if cadence == "09:30":
        times = ["09:30:00"]
    elif cadence == "09:30_13:00":
        times = ["09:30:00", "13:00:00"]
    elif cadence == "hourly":
        times = ["09:30:00", "10:30:00", "11:30:00", "12:30:00", "13:30:00", "14:30:00"]
    elif cadence == "30m":
        times = [
            "09:30:00", "10:00:00", "10:30:00", "11:00:00", "11:30:00", "12:00:00",
            "12:30:00", "13:00:00", "13:30:00", "14:00:00", "14:30:00",
        ]
    else:
        times = ["09:30:00"]

    return [f"{d}T{t}+05:30" for d in days for t in times]


def simulate_signal_on_1m_bars(
    signal: AISignal,
    store: ReplayDataStore,
    spot_bars_by_ts: dict[str, dict[str, Any]],
    lots: int,
    holding_mode: str,
    backtest_end_date: str,
    slippage_pct: float = 0.5,
) -> Optional[dict[str, Any]]:
    """Replay a single BUY/SELL option signal minute-by-minute on real 1m bars."""
    if signal.signal == "NO_TRADE" or not signal.strike or not signal.expiry:
        return None

    option_type = "CE" if signal.signal == "BUY" else "PE"
    entry_day = signal.timestamp[:10]
    sim_end_date = entry_day if holding_mode == "intraday" else min(signal.expiry, backtest_end_date)

    opt_bars = store.load_option_bars_forward(
        expiry=signal.expiry,
        strike=signal.strike,
        option_type=option_type,
        start_ts_iso=signal.timestamp,
        end_date=sim_end_date,
    )
    if not opt_bars:
        return None

    raw_entry = signal.entry_option_price or opt_bars[0]["close"]
    if raw_entry <= 0:
        return None

    slip = max(0.0, slippage_pct) / 100.0
    entry_fill = round(raw_entry * (1.0 + slip), 2)
    lot_size = get_nifty_lot_size(entry_day)
    qty = lots * lot_size

    opt_sl_pct = signal.option_sl_pct or 25.0
    opt_tgt_pct = signal.option_target_pct or 50.0
    opt_sl_price = round(entry_fill * (1.0 - opt_sl_pct / 100.0), 2)
    opt_tgt_price = round(entry_fill * (1.0 + opt_tgt_pct / 100.0), 2)

    exit_reason = "TIME_EXIT"
    exit_raw = opt_bars[-1]["close"]
    exit_ts = opt_bars[-1]["timestamp"]
    replay_points: list[dict[str, Any]] = []

    entry_spot_bar = spot_bars_by_ts.get(signal.timestamp) or spot_bars_by_ts.get(opt_bars[0]["timestamp"])
    entry_spot = entry_spot_bar["close"] if entry_spot_bar else 0.0

    # Walk forward starting from the bar strictly after entry timestamp (or all bars if only 1)
    start_idx = 1 if len(opt_bars) > 1 and opt_bars[0]["timestamp"] == signal.timestamp else 0
    if start_idx == 1:
        replay_points.append(
            {
                "ts": opt_bars[0]["timestamp"],
                "opt_close": opt_bars[0]["close"],
                "spot_close": entry_spot,
            }
        )

    for bar in opt_bars[start_idx:]:
        ts = bar["timestamp"]
        hm = ts[11:16]
        b_day = bar["trading_day"]
        s_bar = spot_bars_by_ts.get(ts)
        s_close = s_bar["close"] if s_bar else entry_spot

        replay_points.append({"ts": ts, "opt_close": bar["close"], "spot_close": s_close})

        # 1. Option Premium Stop Loss (conservative check on low)
        if bar["low"] <= opt_sl_price:
            exit_reason = "OPTION_SL"
            exit_raw = opt_sl_price
            exit_ts = ts
            break

        # 2. Spot-level Stop Loss
        if signal.spot_sl and s_bar:
            if signal.signal == "BUY" and s_bar["low"] <= signal.spot_sl:
                exit_reason = "SPOT_SL"
                exit_raw = bar["close"]
                exit_ts = ts
                break
            if signal.signal == "SELL" and s_bar["high"] >= signal.spot_sl:
                exit_reason = "SPOT_SL"
                exit_raw = bar["close"]
                exit_ts = ts
                break

        # 3. Option Target Hit
        if bar["high"] >= opt_tgt_price:
            exit_reason = "OPTION_TARGET"
            exit_raw = opt_tgt_price
            exit_ts = ts
            break

        # 4. Spot-level Target Hit
        if signal.spot_target and s_bar:
            if signal.signal == "BUY" and s_bar["high"] >= signal.spot_target:
                exit_reason = "SPOT_TARGET"
                exit_raw = bar["close"]
                exit_ts = ts
                break
            if signal.signal == "SELL" and s_bar["low"] <= signal.spot_target:
                exit_reason = "SPOT_TARGET"
                exit_raw = bar["close"]
                exit_ts = ts
                break

        # 5. Square-off at 15:20 for Intraday or on Expiry day
        if (holding_mode == "intraday" and hm >= "15:20") or (b_day == signal.expiry and hm >= "15:20"):
            exit_reason = "EOD_EXIT" if holding_mode == "intraday" else "EXPIRY_EXIT"
            exit_raw = bar["close"]
            exit_ts = ts
            break

    exit_fill = round(max(0.05, exit_raw * (1.0 - slip)), 2)
    gross_pnl = round((exit_fill - entry_fill) * qty, 2)
    charges = calculate_option_trade_charges(
        entry_price=entry_fill,
        exit_price=exit_fill,
        qty=qty,
        is_buy_entry=True,
        expired_worthless=(exit_fill <= 0.1 and exit_reason == "EXPIRY_EXIT"),
    )
    net_pnl = round(gross_pnl - charges.total, 2)
    capital_used = round(entry_fill * qty, 2)
    roi_pct = round((net_pnl / capital_used) * 100.0, 2) if capital_used > 0 else 0.0

    return {
        "entry_ts": signal.timestamp,
        "exit_ts": exit_ts,
        "signal": signal.signal,
        "option_action": signal.option_action,
        "contract": f"NIFTY {signal.expiry} {int(signal.strike)} {option_type}",
        "strike": signal.strike,
        "expiry": signal.expiry,
        "option_type": option_type,
        "lots": lots,
        "lot_size": lot_size,
        "qty": qty,
        "entry_spot": round(entry_spot, 2),
        "entry_price": entry_fill,
        "exit_price": exit_fill,
        "opt_sl_price": opt_sl_price,
        "opt_tgt_price": opt_tgt_price,
        "spot_sl": signal.spot_sl,
        "spot_target": signal.spot_target,
        "exit_reason": exit_reason,
        "gross_pnl": gross_pnl,
        "charges": charges.to_dict(),
        "net_pnl": net_pnl,
        "capital_used": capital_used,
        "roi_pct": roi_pct,
        "confidence": signal.confidence,
        "reasoning": signal.reasoning,
        "key_factors": signal.key_factors,
        "replay_points": replay_points,
    }


def summarize_backtest(
    signals_ledger: list[dict[str, Any]],
    trades: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute Straddle-Lab-style portfolio metrics from executed trades & signals."""
    buy_cnt = sum(1 for s in signals_ledger if s["signal"] == "BUY")
    sell_cnt = sum(1 for s in signals_ledger if s["signal"] == "SELL")
    no_trade_cnt = sum(1 for s in signals_ledger if s["signal"] == "NO_TRADE")
    skipped_cnt = sum(1 for s in signals_ledger if s["signal"] == "IN_POSITION")

    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] <= 0]
    gross_pnl = round(sum(t["gross_pnl"] for t in trades), 2)
    total_charges = round(sum(t["charges"]["total"] for t in trades), 2)
    net_pnl = round(sum(t["net_pnl"] for t in trades), 2)

    sum_wins = sum(t["net_pnl"] for t in wins)
    sum_losses = abs(sum(t["net_pnl"] for t in losses))
    profit_factor = round(sum_wins / sum_losses, 2) if sum_losses > 0 else (99.99 if sum_wins > 0 else 0.0)
    win_rate = round((len(wins) / len(trades)) * 100.0, 2) if trades else 0.0
    avg_win = round(sum_wins / len(wins), 2) if wins else 0.0
    avg_loss = round(-sum_losses / len(losses), 2) if losses else 0.0
    expectancy = round(net_pnl / len(trades), 2) if trades else 0.0

    # Equity curve & Max Drawdown
    equity_curve = []
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for idx, t in enumerate(trades, start=1):
        cum = round(cum + t["net_pnl"], 2)
        if cum > peak:
            peak = cum
        dd = round(peak - cum, 2)
        if dd > max_dd:
            max_dd = dd
        equity_curve.append(
            {
                "trade_no": idx,
                "ts": t["exit_ts"],
                "net_pnl": t["net_pnl"],
                "cum_pnl": cum,
                "drawdown": -dd,
                "contract": t["contract"],
            }
        )

    total_in_tok = sum(s.get("input_tokens", 0) for s in signals_ledger)
    total_out_tok = sum(s.get("output_tokens", 0) for s in signals_ledger)

    return {
        "total_checkpoints": len(signals_ledger),
        "buy_signals": buy_cnt,
        "sell_signals": sell_cnt,
        "no_trade_signals": no_trade_cnt,
        "in_position_skipped": skipped_cnt,
        "executed_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": win_rate,
        "gross_pnl": gross_pnl,
        "total_charges": total_charges,
        "net_pnl": net_pnl,
        "profit_factor": profit_factor,
        "max_drawdown": round(max_dd, 2),
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": expectancy,
        "total_input_tokens": total_in_tok,
        "total_output_tokens": total_out_tok,
        "equity_curve": equity_curve,
    }


async def run_range_backtest(
    adapter: MarketBrokerAdapter,
    store: ReplayDataStore,
    llm_cfg: LLMConfig,
    start_date: str,
    end_date: str,
    cadence: str = "09:30",
    holding_mode: str = "intraday",
    lots: int = 1,
    slippage_pct: float = 0.5,
    include_web_news: bool = True,
    custom_system_prompt: Optional[str] = None,
    on_event: Optional[ProgressCallback] = None,
    cancel_event: Optional[asyncio.Event] = None,
) -> dict[str, Any]:
    """Run an end-to-end range backtest using the AI Agent over the MCP adapter."""
    days = store.get_trading_days(start_date, end_date)
    if not days:
        raise ValueError(f"No NIFTY trading days found between {start_date} and {end_date}.")

    checkpoints = build_checkpoints_for_days(days, cadence)
    # Preload 1m spot bars across range (plus buffer to end_date + 7d for positional exits)
    spot_bars = store.load_spot_bars_range(start_date, end_date)
    spot_bars_by_ts = {b["timestamp"]: b for b in spot_bars}

    signals_ledger: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    active_until_ts: Optional[str] = None

    if on_event:
        await on_event(
            {
                "type": "started",
                "total_checkpoints": len(checkpoints),
                "trading_days": len(days),
                "start_date": start_date,
                "end_date": end_date,
            }
        )

    await adapter.connect()
    try:
        for idx, cp_ts in enumerate(checkpoints, start=1):
            if cancel_event and cancel_event.is_set():
                break

            # Respect active open trade (don't stack concurrent positions)
            if active_until_ts and cp_ts <= active_until_ts:
                skip_entry = {
                    "id": idx,
                    "timestamp": cp_ts,
                    "signal": "IN_POSITION",
                    "option_action": "NONE",
                    "confidence": 1.0,
                    "reasoning": f"Skipped new evaluation: existing trade still open until {active_until_ts}.",
                    "key_factors": ["Position Active"],
                    "mcp_trace": [],
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "latency_ms": 0,
                    "trade": None,
                }
                signals_ledger.append(skip_entry)
                if on_event:
                    await on_event(
                        {
                            "type": "checkpoint",
                            "index": idx,
                            "total": len(checkpoints),
                            "entry": skip_entry,
                            "summary": summarize_backtest(signals_ledger, trades),
                        }
                    )
                continue

            if cancel_event is not None:
                eval_task = asyncio.create_task(
                    evaluate_checkpoint(
                        adapter=adapter,
                        cfg=llm_cfg,
                        as_of_iso=cp_ts,
                        holding_mode=holding_mode,
                        custom_system_prompt=custom_system_prompt,
                    )
                )
                cancel_task = asyncio.create_task(cancel_event.wait())
                done, pending = await asyncio.wait(
                    {eval_task, cancel_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                if cancel_event.is_set() and eval_task not in done:
                    try:
                        await eval_task
                    except asyncio.CancelledError:
                        pass
                    break
                decision: AgentDecisionOutput = eval_task.result()
            else:
                decision = await evaluate_checkpoint(
                    adapter=adapter,
                    cfg=llm_cfg,
                    as_of_iso=cp_ts,
                    holding_mode=holding_mode,
                    custom_system_prompt=custom_system_prompt,
                )

            trade_res = simulate_signal_on_1m_bars(
                signal=decision.signal,
                store=store,
                spot_bars_by_ts=spot_bars_by_ts,
                lots=lots,
                holding_mode=holding_mode,
                backtest_end_date=end_date,
                slippage_pct=slippage_pct,
            )
            if trade_res:
                trades.append(trade_res)
                active_until_ts = trade_res["exit_ts"]

            ledger_entry = {
                "id": idx,
                "timestamp": decision.signal.timestamp,
                "signal": decision.signal.signal,
                "option_action": decision.signal.option_action,
                "strike": decision.signal.strike,
                "expiry": decision.signal.expiry,
                "entry_option_price": decision.signal.entry_option_price,
                "spot_sl": decision.signal.spot_sl,
                "option_sl_pct": decision.signal.option_sl_pct,
                "option_target_pct": decision.signal.option_target_pct,
                "spot_target": decision.signal.spot_target,
                "confidence": decision.signal.confidence,
                "reasoning": decision.signal.reasoning,
                "key_factors": decision.signal.key_factors,
                "mcp_trace": decision.mcp_trace,
                "input_tokens": decision.input_tokens,
                "output_tokens": decision.output_tokens,
                "latency_ms": decision.latency_ms,
                "provider": decision.provider,
                "model": decision.model,
                "error": decision.error,
                "trade": trade_res,
            }
            signals_ledger.append(ledger_entry)

            if on_event:
                await on_event(
                    {
                        "type": "checkpoint",
                        "index": idx,
                        "total": len(checkpoints),
                        "entry": ledger_entry,
                        "summary": summarize_backtest(signals_ledger, trades),
                    }
                )
    finally:
        await adapter.close()

    summary = summarize_backtest(signals_ledger, trades)
    result = {
        "summary": summary,
        "signals": signals_ledger,
        "trades": trades,
        "cancelled": bool(cancel_event and cancel_event.is_set()),
    }
    if on_event:
        await on_event({"type": "done", "result": result})
    return result
