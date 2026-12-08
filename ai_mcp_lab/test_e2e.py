"""End-to-end verification tests for AI MCP Options Lab."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ai_mcp_lab.adapters.historical_mcp_adapter import HistoricalMCPAdapter
from ai_mcp_lab.agent.llm_client import LLMConfig
from ai_mcp_lab.engine.backtester import run_range_backtest
from ai_mcp_lab.mcp_server.data_engine import ReplayDataStore
from ai_mcp_lab.server import app


async def test_mcp_and_backtest() -> None:
    adapter = HistoricalMCPAdapter(include_web_news=False)
    await adapter.connect()
    try:
        health = await adapter.health_check()
        assert health["connected"] is True, f"Health check failed: {health}"
        assert "get_option_chain" in health["tools"]
        assert "run_quant_calc" in health["tools"]
        assert "set_simulation_clock" not in health["tools"]

        # Test point-in-time anti-lookahead clock on 2024-06-04 (Election Results Day)
        await adapter.set_sim_time("2024-06-04T09:30:00+05:30")
        status = await adapter.call_tool("get_market_status", {"symbol": "NIFTY"})
        assert status["spot_ltp"] > 0
        assert status["as_of"] <= "2024-06-04T09:30:00+05:30"

        chain = await adapter.call_tool("get_option_chain", {"symbol": "NIFTY", "strike_window": 3})
        assert chain["expiry"] == "2024-06-06"
        assert len(chain["strikes"]) > 0

        news = await adapter.call_tool("get_news_and_events", {"query": "NIFTY"})
        assert any("Election Results" in ev for ev in news["events_today"])

        calc = await adapter.call_tool(
            "run_quant_calc",
            {"expression": "round(spot - 1.5 * atr, 2)", "variables": {"spot": 22500.0, "atr": 40.0}},
        )
        assert calc["result"] == 22440.0
    finally:
        await adapter.close()

    # Run 4-day range backtest with Free MCP Baseline Analyst
    store = ReplayDataStore()
    bt_adapter = HistoricalMCPAdapter(include_web_news=False)
    res = await run_range_backtest(
        adapter=bt_adapter,
        store=store,
        llm_cfg=LLMConfig(provider="baseline", model="deterministic-mcp-v1"),
        start_date="2024-06-03",
        end_date="2024-06-07",
        cadence="09:30",
        holding_mode="intraday",
        lots=1,
        include_web_news=False,
    )
    assert res["summary"]["total_checkpoints"] == 5
    for sig in res["signals"]:
        assert sig["signal"] in ("BUY", "SELL", "NO_TRADE")
        assert len(sig["reasoning"]) > 15, f"Missing reasoning: {sig}"
    print(
        f"MCP + Backtest PASS: {res['summary']['total_checkpoints']} checkpoints, "
        f"{res['summary']['executed_trades']} trades, Net P&L={res['summary']['net_pnl']}"
    )


def test_fastapi_routes() -> None:
    client = TestClient(app)
    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "AI MCP Options Lab" in r_idx.text

    r_ov = client.get("/api/overview")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["data"]["trading_days"] > 1000
    assert len(ov["providers"]) == 5

    r_hlth = client.get("/api/mcp/health?adapter=historical_mcp")
    assert r_hlth.status_code == 200
    assert r_hlth.json()["connected"] is True

    r_ask = client.post(
        "/api/signal/ask",
        json={
            "timestamp_iso": "2024-06-04T09:30:00+05:30",
            "holding_mode": "intraday",
            "include_web_news": False,
            "provider": "baseline",
            "model": "deterministic-mcp-v1",
        },
    )
    assert r_ask.status_code == 200
    ask_data = r_ask.json()
    assert ask_data["signal"]["signal"] in ("BUY", "SELL", "NO_TRADE")
    assert len(ask_data["signal"]["reasoning"]) > 15
    assert len(ask_data["mcp_trace"]) >= 4
    print(
        f"FastAPI PASS: signal={ask_data['signal']['signal']}, "
        f"trace_calls={len(ask_data['mcp_trace'])}"
    )


if __name__ == "__main__":
    asyncio.run(test_mcp_and_backtest())
    test_fastapi_routes()
    print("ALL E2E CHECKS PASSED")
