"""Autonomous Mode-1 AI Options Signal Agent.

Zero formula writing required from the user: at each market checkpoint (`as_of`),
the agent autonomously inspects MCP tools (`get_market_status`, `get_technical_indicators`,
`get_spot_candles`, `get_option_chain`, `get_news_and_events`, `run_quant_calc`),
performs its own calculations via `run_quant_calc`, and outputs:
- `BUY` (price predicted to move UP -> Buy CE)
- `SELL` (price predicted to move DOWN -> Buy PE)
- `NO_TRADE` (choppy / conflicting signals / high event uncertainty)
along with Stop Loss, Target, Confidence, Key Factors, and explicit Reasoning.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from ai_mcp_lab.adapters.base import AISignal, MarketBrokerAdapter
from ai_mcp_lab.agent.llm_client import LLMConfig, extract_json_object, run_tool_loop


DEFAULT_SYSTEM_PROMPT = """You are an autonomous institutional NIFTY 50 Options Analyst connected to a live-style Market Data MCP Server.

Your job at the current timestamp is to decide ONE clear action:
- "BUY": You predict NIFTY spot price will move UP meaningfully -> trade BUY_CE.
- "SELL": You predict NIFTY spot price will move DOWN meaningfully -> trade BUY_PE.
- "NO_TRADE": Market is range-bound/choppy, signals conflict, or news/event risk makes direction unclear. Staying in cash is a strong, disciplined decision.

Mandatory workflow using your MCP tools (you may call independent read tools in parallel in one turn):
1. Call `get_market_status` and `get_technical_indicators` to see exact spot price, intraday range, EMAs, RSI, ATR, 15m ORB, and TWAP.
2. Call `get_option_chain` to inspect nearest expiry ATM IV, PCR, Max Pain, and strike-level CE/PE OI buildup.
3. Call `get_news_and_events` to check macro calendar events and recent headlines up to this moment.
4. Optional but encouraged: call `get_spot_candles` (e.g., 5m or 15m) if you need recent candle structure, and `run_quant_calc` to compute exact Spot Stop Loss, Risk:Reward ratio, or ATR multiples without doing mental arithmetic.

Strict output rules:
Return ONLY a single valid JSON object (no markdown outside JSON) with these exact keys:
{
  "signal": "BUY" | "SELL" | "NO_TRADE",
  "strike": <number or null>,
  "spot_sl": <number or null>,
  "option_sl_pct": <number between 15 and 45, e.g. 25, or null if NO_TRADE>,
  "option_target_pct": <number between 25 and 120, e.g. 50, or null if NO_TRADE>,
  "spot_target": <number or null>,
  "confidence": <number between 0.0 and 1.0>,
  "key_factors": ["short bullet 1", "short bullet 2", "short bullet 3"],
  "reasoning": "<3-5 crisp sentences explaining price action, technicals, option chain OI/PCR/IV, news impact, and why this exact SL/action was chosen>"
}"""


@dataclass
class AgentDecisionOutput:
    signal: AISignal
    mcp_trace: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    provider: str = "baseline"
    model: str = "deterministic-mcp-v1"
    error: Optional[str] = None


async def evaluate_checkpoint(
    adapter: MarketBrokerAdapter,
    cfg: LLMConfig,
    as_of_iso: str,
    holding_mode: str = "intraday",
    custom_system_prompt: Optional[str] = None,
) -> AgentDecisionOutput:
    """Run the autonomous AI agent at `as_of_iso` over the connected MCP adapter."""
    t0 = time.perf_counter()
    await adapter.set_sim_time(as_of_iso)
    tools = await adapter.list_tools()

    trace: list[dict[str, Any]] = []

    async def tracked_execute(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        ts0 = time.perf_counter()
        res = await adapter.call_tool(tool_name, args)
        dt_ms = round((time.perf_counter() - ts0) * 1000, 1)
        trace.append(
            {
                "tool": tool_name,
                "args": args,
                "duration_ms": dt_ms,
                "result": _summarize_tool_for_trace(tool_name, res),
            }
        )
        return res

    if cfg.provider.lower() == "baseline":
        sig = await _run_baseline_mcp_analyst(tracked_execute, as_of_iso, holding_mode)
        return AgentDecisionOutput(
            signal=sig,
            mcp_trace=trace,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            provider="baseline",
            model=cfg.model or "deterministic-mcp-v1",
        )

    sys_prompt = (custom_system_prompt or "").strip() or DEFAULT_SYSTEM_PROMPT
    active_tools = tools
    if cfg.provider.lower() == "ollama":
        # Local models on CPU can take 20-30s per tool turn. Pre-fetch the 4 canonical
        # MCP tools in <0.5s (logged in mcp_trace) so Ollama evaluates the full snapshot
        # in a single fast JSON pass without multi-turn CPU latency.
        m_status = await tracked_execute("get_market_status", {"symbol": "NIFTY"})
        m_tech = await tracked_execute("get_technical_indicators", {"symbol": "NIFTY"})
        m_chain = await tracked_execute("get_option_chain", {"symbol": "NIFTY", "strike_window": 2})
        m_news = await tracked_execute("get_news_and_events", {"query": "NIFTY 50 India stock market"})
        atm = m_chain.get("atm_strike")
        compact_chain = {
            "expiry": m_chain.get("expiry"),
            "spot_ltp": m_chain.get("spot_ltp"),
            "atm_strike": atm,
            "atm_iv": m_chain.get("atm_iv"),
            "pcr_oi": m_chain.get("pcr_oi"),
            "max_pain": m_chain.get("max_pain"),
            "near_strikes": [
                {
                    "k": s.get("strike"),
                    "ce": s.get("ce_ltp"),
                    "ce_oi": s.get("ce_oi"),
                    "pe": s.get("pe_ltp"),
                    "pe_oi": s.get("pe_oi"),
                }
                for s in (m_chain.get("strikes") or [])
                if atm is None or abs(float(s.get("strike", 0)) - float(atm)) <= 50
            ],
        }
        compact_news = {
            "events_today": m_news.get("events_today", []),
            "upcoming_events": m_news.get("upcoming_events", []),
            "headlines": [h.get("title") for h in (m_news.get("headlines") or [])[:4]],
        }
        compact_snapshot = {
            "market": m_status,
            "technicals": m_tech,
            "options": compact_chain,
            "news": compact_news,
        }
        active_tools = []
        user_prompt = (
            f"Current timestamp: {as_of_iso} IST. Holding mode: {holding_mode}.\n"
            "Below is the live MCP snapshot fetched at this exact timestamp (strictly no lookahead).\n"
            "Analyze price action, technicals, option chain OI/PCR/IV, and news, then return ONLY the single JSON signal object:\n"
            f"{json.dumps(compact_snapshot)}"
        )
    else:
        user_prompt = (
            f"Current timestamp: {as_of_iso} IST. Holding mode: {holding_mode}. "
            "Inspect the market via your MCP tools, compute any needed levels with `run_quant_calc`, "
            "and return your structured JSON trading signal with clear reasoning."
        )

    try:
        llm_res = await run_tool_loop(
            cfg=cfg,
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            tools=active_tools,
            execute_tool=tracked_execute,
        )
    except Exception as exc:
        err_detail = f"{type(exc).__name__}: {exc}" if str(exc).strip() else f"{type(exc).__name__} (timed out or connection failed)"
        fallback_sig = AISignal(
            timestamp=as_of_iso,
            signal="NO_TRADE",
            option_action="NONE",
            confidence=0.0,
            reasoning=f"AI provider error at {as_of_iso}: {err_detail}",
            key_factors=["Provider Error"],
        )
        return AgentDecisionOutput(
            signal=fallback_sig,
            mcp_trace=trace,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            provider=cfg.provider,
            model=cfg.model,
            error=err_detail,
        )

    parsed = extract_json_object(llm_res.final_text) or {}
    # Ensure we ground strike & entry option price against the real option chain at as_of_iso
    status = await _find_or_fetch(trace, adapter, "get_market_status", {"symbol": "NIFTY"})
    chain = await _find_or_fetch(
        trace, adapter, "get_option_chain", {"symbol": "NIFTY", "strike_window": 4}
    )

    sig = _normalize_llm_signal(parsed, llm_res.final_text, as_of_iso, status, chain)
    return AgentDecisionOutput(
        signal=sig,
        mcp_trace=trace,
        input_tokens=llm_res.input_tokens,
        output_tokens=llm_res.output_tokens,
        latency_ms=int((time.perf_counter() - t0) * 1000),
        provider=cfg.provider,
        model=cfg.model,
    )


async def _find_or_fetch(
    trace: list[dict[str, Any]],
    adapter: MarketBrokerAdapter,
    tool_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    for item in reversed(trace):
        if item["tool"] == tool_name and isinstance(item.get("result"), dict):
            return item["result"]
    return await adapter.call_tool(tool_name, args)


def _summarize_tool_for_trace(tool_name: str, res: dict[str, Any]) -> dict[str, Any]:
    """Keep MCP trace rich for the inspector while trimming bulky candle arrays if huge."""
    if not isinstance(res, dict):
        return {"raw": res}
    if tool_name == "get_spot_candles" and isinstance(res.get("candles"), list) and len(res["candles"]) > 12:
        copy = dict(res)
        copy["candles_tail_preview"] = res["candles"][-8:]
        copy["candles_total_returned"] = len(res["candles"])
        del copy["candles"]
        return copy
    return res


def _normalize_llm_signal(
    parsed: dict[str, Any],
    raw_text: str,
    as_of_iso: str,
    status: dict[str, Any],
    chain: dict[str, Any],
) -> AISignal:
    raw_sig = str(parsed.get("signal", "NO_TRADE")).upper().strip()
    if raw_sig not in ("BUY", "SELL", "NO_TRADE"):
        raw_sig = "NO_TRADE"

    reasoning = str(parsed.get("reasoning") or raw_text or "No reasoning returned.").strip()
    confidence = float(parsed.get("confidence") or 0.5)
    confidence = max(0.0, min(1.0, round(confidence, 2)))
    key_factors = [str(x) for x in (parsed.get("key_factors") or [])][:6]

    if raw_sig == "NO_TRADE":
        return AISignal(
            timestamp=as_of_iso,
            signal="NO_TRADE",
            option_action="NONE",
            confidence=confidence,
            reasoning=reasoning,
            key_factors=key_factors,
        )

    spot = float(status.get("spot_ltp") or chain.get("spot_ltp") or 0.0)
    atm = float(chain.get("atm_strike") or (round(spot / 50.0) * 50.0))
    req_strike = parsed.get("strike")
    strike = float(req_strike) if req_strike else atm
    strikes = chain.get("strikes") or []

    # Snap strike to nearest valid strike in chain if needed
    if strikes:
        valid_strikes = [float(s["strike"]) for s in strikes]
        if strike not in valid_strikes:
            strike = min(valid_strikes, key=lambda k: abs(k - strike))

    option_action = "BUY_CE" if raw_sig == "BUY" else "BUY_PE"
    opt_key = "ce_ltp" if raw_sig == "BUY" else "pe_ltp"
    entry_price = None
    for row in strikes:
        if float(row["strike"]) == strike:
            entry_price = row.get(opt_key)
            break

    if not entry_price or entry_price <= 0:
        return AISignal(
            timestamp=as_of_iso,
            signal="NO_TRADE",
            option_action="NONE",
            confidence=0.0,
            reasoning=f"{reasoning} (Downgraded to NO_TRADE: no valid option quote at strike {strike}).",
            key_factors=key_factors + ["Missing Option Quote"],
        )

    opt_sl_pct = parsed.get("option_sl_pct")
    opt_sl_pct = float(opt_sl_pct) if opt_sl_pct is not None else 25.0
    opt_sl_pct = max(10.0, min(60.0, opt_sl_pct))

    opt_tgt_pct = parsed.get("option_target_pct")
    opt_tgt_pct = float(opt_tgt_pct) if opt_tgt_pct is not None else 50.0
    opt_tgt_pct = max(15.0, min(200.0, opt_tgt_pct))

    spot_sl = parsed.get("spot_sl")
    spot_sl_f = round(float(spot_sl), 2) if spot_sl is not None else None
    spot_tgt = parsed.get("spot_target")
    spot_tgt_f = round(float(spot_tgt), 2) if spot_tgt is not None else None

    return AISignal(
        timestamp=as_of_iso,
        signal=raw_sig,
        option_action=option_action,
        strike=strike,
        expiry=chain.get("expiry"),
        entry_option_price=round(float(entry_price), 2),
        spot_sl=spot_sl_f,
        option_sl_pct=round(opt_sl_pct, 1),
        option_target_pct=round(opt_tgt_pct, 1),
        spot_target=spot_tgt_f,
        confidence=confidence,
        reasoning=reasoning,
        key_factors=key_factors,
    )


async def _run_baseline_mcp_analyst(
    execute_tool: Any,
    as_of_iso: str,
    holding_mode: str,
) -> AISignal:
    """Zero-API-cost MCP Analyst exercising the exact same MCP server tools & quant calc."""
    status = await execute_tool("get_market_status", {"symbol": "NIFTY"})
    tech = await execute_tool("get_technical_indicators", {"symbol": "NIFTY"})
    chain = await execute_tool("get_option_chain", {"symbol": "NIFTY", "strike_window": 4})
    news = await execute_tool("get_news_and_events", {"query": "NIFTY 50 India stock market"})

    spot = float(status.get("spot_ltp") or 0.0)
    if spot <= 0 or "error" in chain:
        return AISignal(
            timestamp=as_of_iso,
            signal="NO_TRADE",
            option_action="NONE",
            confidence=0.0,
            reasoning="Market closed or option chain unavailable at this timestamp.",
            key_factors=["Missing Data"],
        )

    ema9 = tech.get("1m_ema9") or spot
    ema21 = tech.get("1m_ema21") or spot
    ema50 = tech.get("1m_ema50") or spot
    twap = tech.get("intraday_fair_value_twap") or spot
    rsi = tech.get("5m_rsi14") or tech.get("1m_rsi14") or 50.0
    atr_5m = tech.get("5m_atr14") or (tech.get("1m_atr14") or 12.0) * 2.0
    orb_hi = tech.get("orb_15m_high") or spot
    orb_lo = tech.get("orb_15m_low") or spot
    pcr = chain.get("pcr_oi") or 1.0
    atm = float(chain.get("atm_strike") or (round(spot / 50.0) * 50.0))
    atm_iv = chain.get("atm_iv") or 15.0

    # Score directional conviction
    bull_score = 0
    bear_score = 0
    factors: list[str] = []

    if spot > ema9 > ema21:
        bull_score += 2
        factors.append(f"Bullish EMA alignment (Spot {spot:.0f} > EMA9 {ema9:.0f} > EMA21 {ema21:.0f})")
    elif spot < ema9 < ema21:
        bear_score += 2
        factors.append(f"Bearish EMA alignment (Spot {spot:.0f} < EMA9 {ema9:.0f} < EMA21 {ema21:.0f})")

    if spot > twap and spot > orb_hi:
        bull_score += 1
        factors.append(f"Above TWAP ({twap:.0f}) & 15m ORB High ({orb_hi:.0f})")
    elif spot < twap and spot < orb_lo:
        bear_score += 1
        factors.append(f"Below TWAP ({twap:.0f}) & 15m ORB Low ({orb_lo:.0f})")

    if spot > ema50 and 52 <= rsi <= 72:
        bull_score += 1
        factors.append(f"Healthy bullish momentum (RSI {rsi:.1f})")
    elif spot < ema50 and 28 <= rsi <= 48:
        bear_score += 1
        factors.append(f"Healthy bearish momentum (RSI {rsi:.1f})")

    if pcr >= 1.15:
        bull_score += 1
        factors.append(f"Put writing support (PCR {pcr:.2f})")
    elif pcr <= 0.80:
        bear_score += 1
        factors.append(f"Call writing pressure (PCR {pcr:.2f})")

    events_today = news.get("events_today") or []
    headlines = news.get("headlines") or []
    high_vol_event = any("HIGH" in ev and "VOLATILE" in ev for ev in events_today)
    if events_today:
        factors.append(f"Event context: {events_today[0]}")
    if headlines:
        bull_h = sum(1 for h in headlines if h.get("sentiment_hint") == "BULLISH")
        bear_h = sum(1 for h in headlines if h.get("sentiment_hint") == "BEARISH")
        if bull_h > bear_h:
            bull_score += 1
            factors.append(f"News tilt bullish ({bull_h} vs {bear_h} headlines)")
        elif bear_h > bull_h:
            bear_score += 1
            factors.append(f"News tilt bearish ({bear_h} vs {bull_h} headlines)")

    # Decide signal
    if high_vol_event and abs(bull_score - bear_score) < 3:
        return AISignal(
            timestamp=as_of_iso,
            signal="NO_TRADE",
            option_action="NONE",
            confidence=0.65,
            key_factors=factors or ["High-Impact Event Risk"],
            reasoning=(
                f"Skipped trade at spot {spot:.2f}: high-volatility macro event active ({events_today[0]}) "
                f"without overwhelming directional confluence (Bull {bull_score} vs Bear {bear_score}, PCR {pcr:.2f}, ATM IV {atm_iv:.1f}%)."
            ),
        )

    if bull_score >= 3 and bull_score - bear_score >= 2:
        signal = "BUY"
        opt_action = "BUY_CE"
        sl_calc = await execute_tool(
            "run_quant_calc",
            {"expression": "round(spot - 1.8 * atr, 2)", "variables": {"spot": spot, "atr": atr_5m}},
        )
        tgt_calc = await execute_tool(
            "run_quant_calc",
            {"expression": "round(spot + 3.0 * atr, 2)", "variables": {"spot": spot, "atr": atr_5m}},
        )
        spot_sl = float(sl_calc.get("result", spot - 1.8 * atr_5m))
        spot_tgt = float(tgt_calc.get("result", spot + 3.0 * atr_5m))
        conf = min(0.92, 0.55 + 0.08 * bull_score)
    elif bear_score >= 3 and bear_score - bull_score >= 2:
        signal = "SELL"
        opt_action = "BUY_PE"
        sl_calc = await execute_tool(
            "run_quant_calc",
            {"expression": "round(spot + 1.8 * atr, 2)", "variables": {"spot": spot, "atr": atr_5m}},
        )
        tgt_calc = await execute_tool(
            "run_quant_calc",
            {"expression": "round(spot - 3.0 * atr, 2)", "variables": {"spot": spot, "atr": atr_5m}},
        )
        spot_sl = float(sl_calc.get("result", spot + 1.8 * atr_5m))
        spot_tgt = float(tgt_calc.get("result", spot - 3.0 * atr_5m))
        conf = min(0.92, 0.55 + 0.08 * bear_score)
    else:
        return AISignal(
            timestamp=as_of_iso,
            signal="NO_TRADE",
            option_action="NONE",
            confidence=0.58,
            key_factors=factors or ["Mixed / Choppy Structure"],
            reasoning=(
                f"No clear directional edge at spot {spot:.2f} (Bull score {bull_score} vs Bear score {bear_score}). "
                f"RSI is {rsi:.1f}, PCR is {pcr:.2f}, ATM IV {atm_iv:.1f}%, and spot remains near TWAP {twap:.2f}; staying flat to avoid whipsaw."
            ),
        )

    strikes = chain.get("strikes") or []
    opt_key = "ce_ltp" if signal == "BUY" else "pe_ltp"
    entry_px = None
    for row in strikes:
        if float(row["strike"]) == atm:
            entry_px = row.get(opt_key)
            break

    if not entry_px or entry_px <= 0:
        return AISignal(
            timestamp=as_of_iso,
            signal="NO_TRADE",
            option_action="NONE",
            confidence=0.4,
            key_factors=factors + ["No ATM Quote"],
            reasoning=f"Directional bias {signal} detected, but no liquid ATM option quote found at strike {atm}.",
        )

    opt_sl_pct = 25.0 if holding_mode == "intraday" else 35.0
    opt_tgt_pct = 50.0 if holding_mode == "intraday" else 75.0
    dir_word = "upside" if signal == "BUY" else "downside"
    return AISignal(
        timestamp=as_of_iso,
        signal=signal,
        option_action=opt_action,
        strike=atm,
        expiry=chain.get("expiry"),
        entry_option_price=round(float(entry_px), 2),
        spot_sl=spot_sl,
        option_sl_pct=opt_sl_pct,
        option_target_pct=opt_tgt_pct,
        spot_target=spot_tgt,
        confidence=round(conf, 2),
        key_factors=factors,
        reasoning=(
            f"{signal} ({opt_action} {int(atm)} exp {chain.get('expiry')}) on {dir_word} confluence: "
            + "; ".join(factors[:3])
            + f". Placed Spot SL at {spot_sl:.2f} (1.8x 5m ATR) with {opt_sl_pct:.0f}% option premium SL cap and {opt_tgt_pct:.0f}% target."
        ),
    )
