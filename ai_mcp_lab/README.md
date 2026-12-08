# AI MCP Options Lab

An isolated, Straddle-Lab-inspired AI Options Signal & Replay Backtester built around the **Model Context Protocol (MCP)** and a **Generic Broker Middle Interface** (`Historical Replay MCP` → `Dhan MCP` / `Kite MCP`).

## Quick Start

From the repository root (`trading-strategies/`):

```bash
# 1. Create virtualenv and install dependencies (first-time setup)
python3 -m venv ai_mcp_lab/.venv
ai_mcp_lab/.venv/bin/pip install -r ai_mcp_lab/requirements.txt

# 2. Launch the server
PYTHONPATH=. ai_mcp_lab/.venv/bin/python -m ai_mcp_lab.server
```

Open **http://127.0.0.1:8770** in your browser.

## Standalone MCP Server (For Claude Desktop / Antigravity / MCP Inspector)

```bash
PYTHONPATH=/path/to/trading-strategies \
  /path/to/trading-strategies/ai_mcp_lab/.venv/bin/python \
  -m ai_mcp_lab.mcp_server.historical_mcp
```

## Architecture Overview

1. **Canonical Middle Interface (`adapters/base.py`):** Defines `MarketBrokerAdapter` and canonical schemas (`AISignal`, `OptionChainSnapshot`, `NewsSnapshot`, `MarketStatus`).
2. **Historical Replay MCP (`mcp_server/historical_mcp.py` + `data_engine.py`):** Queries `nifty_1m_data/data/` via DuckDB strictly gated by `sim_time` (anti-lookahead), computing BS IV/Greeks, PCR, Max Pain, technicals, and date-bounded news/events.
3. **Live Broker Adapters (`adapters/dhan_mcp_adapter.py`, `adapters/kite_mcp_adapter.py`):** Implement the exact same interface for live switching without changing the AI brain or UI.
4. **Autonomous Mode-1 Agent (`agent/trading_agent.py` + `llm_client.py`):** Supports Free MCP Baseline, Google Gemini, Anthropic Claude, OpenAI, and Local Ollama (with ReAct fallback). Always returns `BUY` / `SELL` / `NO_TRADE`, Stop Loss, Target, and explicit **Reasoning**.
5. **1-Minute Backtest Simulator (`engine/backtester.py` + `charges.py`):** Replays forward 1m bars checking Spot SL, Option SL, Targets, EOD/Expiry exits, and Zerodha 2026 charges.
