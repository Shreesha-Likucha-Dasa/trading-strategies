"""Historical Replay MCP Adapter.

Connects to `ai_mcp_lab.mcp_server.historical_mcp` using the official MCP
`stdio_client` + `ClientSession` protocol so backtesting exercises real MCP
tool discovery and JSON-RPC invocation.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Optional

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ai_mcp_lab.adapters.base import MarketBrokerAdapter


HIDDEN_AGENT_TOOLS = {"set_simulation_clock"}
REPO_ROOT = Path(__file__).resolve().parents[2]


class HistoricalMCPAdapter(MarketBrokerAdapter):
    """MCP Client adapter talking to the standalone Historical Replay MCP Server."""

    adapter_name = "historical_mcp"
    mode = "historical_replay"

    def __init__(self, include_web_news: bool = True, data_dir: Optional[Path] = None):
        self.include_web_news = include_web_news
        self.data_dir = data_dir
        self._exit_stack: Optional[AsyncExitStack] = None
        self._session: Optional[ClientSession] = None
        self._cached_tools: list[dict[str, Any]] = []

    async def connect(self) -> None:
        if self._session is not None:
            return
        existing_pp = os.environ.get("PYTHONPATH", "")
        env: dict[str, str] = {
            "PYTHONPATH": f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT),
            "PYTHONUNBUFFERED": "1",
        }
        if self.data_dir is not None:
            env["AI_MCP_DATA_DIR"] = str(self.data_dir)

        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "ai_mcp_lab.mcp_server.historical_mcp"],
            env=env,
        )
        stack = AsyncExitStack()
        try:
            read_stream, write_stream = await stack.enter_async_context(stdio_client(server_params))
            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            self._exit_stack = stack
            self._session = session

            tools_resp = await session.list_tools()
            self._cached_tools = []
            for t in tools_resp.tools:
                if t.name in HIDDEN_AGENT_TOOLS:
                    continue
                schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
                self._cached_tools.append(
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "input_schema": schema or {"type": "object", "properties": {}},
                    }
                )
        except BaseException:
            await stack.aclose()
            self._exit_stack = None
            self._session = None
            raise

    async def close(self) -> None:
        if self._exit_stack is not None:
            await self._exit_stack.aclose()
        self._exit_stack = None
        self._session = None

    async def set_sim_time(self, timestamp_iso: str) -> None:
        await self.connect()
        assert self._session is not None
        await self._session.call_tool(
            "set_simulation_clock",
            {"timestamp_iso": timestamp_iso, "include_web_news": self.include_web_news},
        )

    async def list_tools(self) -> list[dict[str, Any]]:
        await self.connect()
        return list(self._cached_tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        await self.connect()
        assert self._session is not None
        res = await self._session.call_tool(name, arguments or {})
        texts = []
        for item in res.content:
            txt = getattr(item, "text", None)
            if txt is not None:
                texts.append(txt)
        raw_text = "\n".join(texts).strip()
        if not raw_text:
            return {"ok": True}
        try:
            return json.loads(raw_text)
        except json.JSONDecodeError:
            return {"raw": raw_text}

    async def health_check(self) -> dict[str, Any]:
        await self.connect()
        assert self._session is not None
        overview_res = await self._session.read_resource("market://nifty/overview")
        overview_text = ""
        for c in overview_res.contents:
            t = getattr(c, "text", None)
            if t:
                overview_text += t
        overview = json.loads(overview_text) if overview_text else {}
        return {
            "adapter": self.adapter_name,
            "mode": self.mode,
            "connected": True,
            "tools": [t["name"] for t in self._cached_tools],
            "overview": overview,
        }
