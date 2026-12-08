# AI MCP Options Lab

An isolated, Straddle-Lab-inspired AI Options Signal & Replay Backtester built around the **Model Context Protocol (MCP)** and a **Generic Broker Middle Interface** (`Historical Replay MCP` → `Dhan MCP` / `Kite MCP`).

## Quick Start

```bash
cd /home/t0095ar/Downloads/others/ai-simulator
PYTHONPATH=. ai_mcp_lab/.venv/bin/python -m ai_mcp_lab.server
```

Open **http://127.0.0.1:8770** in your browser.

## Standalone MCP Server (For Claude Desktop / Antigravity / MCP Inspector)

```bash
PYTHONPATH=/home/t0095ar/Downloads/others/ai-simulator \
  /home/t0095ar/Downloads/others/ai-simulator/ai_mcp_lab/.venv/bin/python \
  -m ai_mcp_lab.mcp_server.historical_mcp
```

## Architecture Overview

1. **Canonical Middle Interface (`adapters/base.py`):** Defines `MarketBrokerAdapter` and canonical schemas (`AISignal`, `OptionChainSnapshot`, `NewsSnapshot`, `MarketStatus`).
2. **Historical Replay MCP (`mcp_server/historical_mcp.py` + `data_engine.py`):** Queries `nifty_1m_data/data/` via DuckDB strictly gated by `sim_time` (anti-lookahead), computing BS IV/Greeks, PCR, Max Pain, technicals, and date-bounded news/events.
3. **Live Broker Adapters (`adapters/dhan_mcp_adapter.py`, `adapters/kite_mcp_adapter.py`):** Implement the exact same interface for live switching without changing the AI brain or UI.
4. **Autonomous Mode-1 Agent (`agent/trading_agent.py` + `llm_client.py`):** Supports Free MCP Baseline, Google Gemini, Anthropic Claude, OpenAI, and Local Ollama (with ReAct fallback). Always returns `BUY` / `SELL` / `NO_TRADE`, Stop Loss, Target, and explicit **Reasoning**.
5. **1-Minute Backtest Simulator (`engine/backtester.py` + `charges.py`):** Replays forward 1m bars checking Spot SL, Option SL, Targets, EOD/Expiry exits, and Zerodha 2026 charges.
