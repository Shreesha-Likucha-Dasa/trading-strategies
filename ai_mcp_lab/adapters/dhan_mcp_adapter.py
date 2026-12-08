"""Dhan MCP Adapter (Future Live Broker Plug-in).

Implements the exact same `MarketBrokerAdapter` middle interface used by
`HistoricalMCPAdapter` so the AI Trading Agent and UI switch seamlessly
to live Dhan market data & option chains once a Dhan MCP server is connected.
"""

from __future__ import annotations

from typing import Any

from ai_mcp_lab.adapters.base import MarketBrokerAdapter


CANONICAL_TOOLS = [
    {
        "name": "get_market_status",
        "description": "Live NIFTY spot LTP, day O/H/L, prev close, nearest expiry, and DTE via Dhan.",
        "input_schema": {
            "type": "object",
            "properties": {"symbol": {"type": "string", "default": "NIFTY"}},
        },
    },
    {
        "name": "get_spot_candles",
        "description": "Live intraday/daily candles via Dhan Historical/Intraday API.",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "default": "NIFTY"},
                "interval": {"type": "string", "default": "5m"},
                "lookback": {"type": "integer", "default": 40},
            },
        },
    },
    {
        "name": "get_technical_indicators",
        "description": "Compute technical indicators from live Dhan candles.",
        "input_schema": {
            "type": "object",
            "properties": {"symbol": {"type": "string", "default": "NIFTY"}},
        },
    },
    {
        "name": "get_option_chain",
        "description": "Live NSE NIFTY option chain with OI, IV, Greeks, PCR via Dhan Option Chain API.",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "default": "NIFTY"},
                "strike_window": {"type": "integer", "default": 6},
                "expiry": {"type": "string"},
            },
        },
    },
    {
        "name": "get_news_and_events",
        "description": "Real-time market news and scheduled macro events.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "default": "NIFTY 50 India stock market"}},
        },
    },
]


class DhanMCPAdapter(MarketBrokerAdapter):
    """Adapter skeleton mapping Dhan MCP server tools into the canonical contract."""

    adapter_name = "dhan_mcp"
    mode = "dhan_live"

    def __init__(self, mcp_url: str = "", client_id: str = "", access_token: str = ""):
        self.mcp_url = mcp_url
        self.client_id = client_id
        self.access_token = access_token

    async def connect(self) -> None:
        if not self.mcp_url and not self.access_token:
            raise RuntimeError(
                "Dhan MCP adapter is ready for live switching, but requires DHAN_MCP_URL "
                "or Dhan Client ID + Access Token to connect."
            )

    async def close(self) -> None:
        return None

    async def list_tools(self) -> list[dict[str, Any]]:
        return list(CANONICAL_TOOLS)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        await self.connect()
        raise NotImplementedError(
            f"Map canonical tool '{name}' to your Dhan MCP server endpoint ({self.mcp_url})."
        )

    async def health_check(self) -> dict[str, Any]:
        configured = bool(self.mcp_url or self.access_token)
        return {
            "adapter": self.adapter_name,
            "mode": self.mode,
            "connected": False,
            "configured": configured,
            "tools": [t["name"] for t in CANONICAL_TOOLS],
            "note": "Configure Dhan MCP URL / credentials to enable live paper or order signals.",
        }
