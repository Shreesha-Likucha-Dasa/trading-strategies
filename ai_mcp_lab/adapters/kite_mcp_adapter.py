"""Zerodha Kite MCP Adapter (Future Live Broker Plug-in).

Implements the exact same `MarketBrokerAdapter` middle interface used by
`HistoricalMCPAdapter` so the AI Trading Agent and UI switch seamlessly
to live Kite Connect MCP once configured.
"""

from __future__ import annotations

from typing import Any

from ai_mcp_lab.adapters.base import MarketBrokerAdapter
from ai_mcp_lab.adapters.dhan_mcp_adapter import CANONICAL_TOOLS


class KiteMCPAdapter(MarketBrokerAdapter):
    """Adapter skeleton mapping Zerodha Kite MCP tools into the canonical contract."""

    adapter_name = "kite_mcp"
    mode = "kite_live"

    def __init__(self, mcp_url: str = "", api_key: str = "", access_token: str = ""):
        self.mcp_url = mcp_url
        self.api_key = api_key
        self.access_token = access_token

    async def connect(self) -> None:
        if not self.mcp_url and not self.access_token:
            raise RuntimeError(
                "Kite MCP adapter is ready for live switching, but requires KITE_MCP_URL "
                "or Kite API Key + Access Token to connect."
            )

    async def close(self) -> None:
        return None

    async def list_tools(self) -> list[dict[str, Any]]:
        return list(CANONICAL_TOOLS)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        await self.connect()
        raise NotImplementedError(
            f"Map canonical tool '{name}' to your Kite MCP server endpoint ({self.mcp_url})."
        )

    async def health_check(self) -> dict[str, Any]:
        configured = bool(self.mcp_url or self.access_token)
        return {
            "adapter": self.adapter_name,
            "mode": self.mode,
            "connected": False,
            "configured": configured,
            "tools": [t["name"] for t in CANONICAL_TOOLS],
            "note": "Configure Kite MCP URL / credentials to enable live signals.",
        }
