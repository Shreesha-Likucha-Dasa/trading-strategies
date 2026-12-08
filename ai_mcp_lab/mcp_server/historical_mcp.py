"""Standalone Historical Replay MCP Server (Model Context Protocol).

Exposes 1-minute NIFTY spot, option chain (IV/Greeks/OI/PCR/Max Pain), technical
indicators, anti-lookahead news/events, and a safe quant calculator over standard
MCP stdio transport. Can be connected to by:
- Our `HistoricalMCPAdapter` inside AI MCP Lab
- Claude Desktop, Antigravity, MCP Inspector, or any MCP client!

Run standalone:
    python -m ai_mcp_lab.mcp_server.historical_mcp
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

from mcp.server.mcpserver import MCPServer

from ai_mcp_lab.mcp_server.data_engine import DEFAULT_DATA_DIR, ReplayDataStore


_data_dir = Path(os.environ.get("AI_MCP_DATA_DIR", str(DEFAULT_DATA_DIR)))
_store = ReplayDataStore(data_dir=_data_dir)

mcp = MCPServer(
    name="nifty-historical-replay",
    instructions=(
        "Historical NIFTY 1-minute market & options replay MCP server. "
        "All tools strictly enforce the simulation clock (`sim_time`) to prevent lookahead."
    ),
)


@mcp.tool()
def set_simulation_clock(timestamp_iso: str, include_web_news: bool = True) -> str:
    """Set the point-in-time simulation clock (IST ISO, e.g. '2024-06-04T09:30:00+05:30')."""
    _store.include_web_news = include_web_news
    res = _store.set_sim_time(timestamp_iso)
    return json.dumps(res)


@mcp.tool()
def get_market_status(symbol: str = "NIFTY") -> str:
    """Get current spot LTP, day O/H/L, prev close, change %, nearest expiry, and DTE as of sim_time."""
    return json.dumps(_store.get_market_status(symbol))


@mcp.tool()
def get_spot_candles(symbol: str = "NIFTY", interval: str = "5m", lookback: int = 40) -> str:
    """Get historical OHLCV spot candles strictly <= sim_time. interval: '1m', '5m', '15m', or '1d'."""
    return json.dumps(_store.get_spot_candles(symbol=symbol, interval=interval, lookback=lookback))


@mcp.tool()
def get_technical_indicators(symbol: str = "NIFTY") -> str:
    """Get computed EMA(9/21/50), RSI(14), ATR(14), 15m ORB, intraday TWAP, and regime hint up to sim_time."""
    return json.dumps(_store.get_technical_indicators(symbol=symbol))


@mcp.tool()
def get_option_chain(symbol: str = "NIFTY", strike_window: int = 6, expiry: Optional[str] = None) -> str:
    """Get NIFTY option chain around ATM with LTP, OI, OI change, IV%, Greeks, PCR, and Max Pain as of sim_time."""
    return json.dumps(
        _store.get_option_chain(symbol=symbol, strike_window=strike_window, expiry=expiry)
    )


@mcp.tool()
def get_news_and_events(query: str = "NIFTY 50 India stock market") -> str:
    """Get scheduled macro events and historical news strictly before/up to sim_time (no lookahead)."""
    return json.dumps(_store.get_news_and_events(query=query))


@mcp.tool()
def run_quant_calc(expression: str, variables: Optional[dict[str, float]] = None) -> str:
    """Evaluate a safe mathematical formula (e.g. '(spot - sl) / atr') to avoid mental math errors."""
    try:
        return json.dumps(_store.run_quant_calc(expression, variables))
    except Exception as exc:
        return json.dumps({"error": str(exc), "expression": expression})


@mcp.resource("market://nifty/overview")
def market_overview() -> str:
    """Overview of the replay dataset and active simulation clock."""
    return json.dumps(_store.get_data_summary(), indent=2)


@mcp.prompt()
def analyze_nifty_signal(timestamp_iso: str = "2024-06-04T09:30:00+05:30") -> str:
    """Prompt template to analyze NIFTY and emit BUY / SELL / NO_TRADE with SL and reasoning."""
    return (
        f"Set simulation clock to {timestamp_iso}. Call get_market_status, get_technical_indicators, "
        "get_option_chain, and get_news_and_events. Decide whether NIFTY is likely to move UP (BUY), "
        "DOWN (SELL), or stay uncertain/choppy (NO_TRADE). Provide exact option strike, Stop Loss, "
        "Target, and detailed reasoning."
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
