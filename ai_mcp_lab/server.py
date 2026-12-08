"""FastAPI Backend Server for AI MCP Options Lab (Port 8770).

Serves the Straddle-Lab-inspired dashboard, exposes REST endpoints for MCP health,
LLM provider testing, single-point AI signal preview, and SSE streaming range
backtests. Completely isolated from Straddle Lab.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ai_mcp_lab.adapters.dhan_mcp_adapter import DhanMCPAdapter
from ai_mcp_lab.adapters.historical_mcp_adapter import HistoricalMCPAdapter
from ai_mcp_lab.adapters.kite_mcp_adapter import KiteMCPAdapter
from ai_mcp_lab.agent.llm_client import (
    LLMConfig,
    list_gemini_models,
    list_ollama_models,
    test_llm_connection,
)
from ai_mcp_lab.agent.trading_agent import DEFAULT_SYSTEM_PROMPT, evaluate_checkpoint
from ai_mcp_lab.engine.backtester import run_range_backtest
from ai_mcp_lab.mcp_server.data_engine import ReplayDataStore


STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="AI MCP Options Lab", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_store = ReplayDataStore()
_active_runs: dict[str, dict[str, Any]] = {}


class TestLLMRequest(BaseModel):
    provider: str = "baseline"
    model: str = "deterministic-mcp-v1"
    api_key: str = ""
    base_url: str = "http://localhost:11434"


class BacktestRequest(BaseModel):
    adapter: str = "historical_mcp"
    start_date: str = "2024-06-03"
    end_date: str = "2024-06-14"
    cadence: str = "09:30"
    holding_mode: str = "intraday"
    lots: int = 1
    slippage_pct: float = 0.5
    include_web_news: bool = True
    provider: str = "baseline"
    model: str = "deterministic-mcp-v1"
    api_key: str = ""
    base_url: str = "http://localhost:11434"
    custom_system_prompt: Optional[str] = None


class SingleSignalRequest(BaseModel):
    timestamp_iso: str = "2024-06-04T09:30:00+05:30"
    holding_mode: str = "intraday"
    include_web_news: bool = True
    provider: str = "baseline"
    model: str = "deterministic-mcp-v1"
    api_key: str = ""
    base_url: str = "http://localhost:11434"
    custom_system_prompt: Optional[str] = None


def _build_adapter(adapter_name: str, include_web_news: bool):
    if adapter_name == "dhan_mcp":
        return DhanMCPAdapter()
    if adapter_name == "kite_mcp":
        return KiteMCPAdapter()
    return HistoricalMCPAdapter(include_web_news=include_web_news)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/overview")
async def api_overview():
    summary = _store.get_data_summary()
    ollama_default = "qwen2.5:7b"
    try:
        installed = await list_ollama_models()
        if installed:
            if "qwen2.5:7b" in installed:
                ollama_default = "qwen2.5:7b"
            else:
                ollama_default = installed[0]
    except Exception:
        pass
    return {
        "data": summary,
        "default_system_prompt": DEFAULT_SYSTEM_PROMPT,
        "adapters": [
            {"id": "historical_mcp", "label": "Historical Replay MCP (2021–2026)", "live": False},
            {"id": "dhan_mcp", "label": "Dhan MCP (Live Switch Ready)", "live": True},
            {"id": "kite_mcp", "label": "Zerodha Kite MCP (Live Switch Ready)", "live": True},
        ],
        "providers": [
            {
                "id": "baseline",
                "label": "Free MCP Baseline Analyst (No API Key)",
                "default_model": "deterministic-mcp-v1",
                "requires_key": False,
            },
            {
                "id": "gemini",
                "label": "Google Gemini",
                "default_model": "gemini-2.5-flash",
                "requires_key": True,
            },
            {
                "id": "anthropic",
                "label": "Anthropic Claude",
                "default_model": "claude-sonnet-4-20250514",
                "requires_key": True,
            },
            {
                "id": "openai",
                "label": "OpenAI GPT",
                "default_model": "gpt-4o-mini",
                "requires_key": True,
            },
            {
                "id": "ollama",
                "label": "Local Ollama (No API Key)",
                "default_model": ollama_default,
                "requires_key": False,
            },
        ],
    }


@app.get("/api/mcp/health")
async def api_mcp_health(adapter: str = "historical_mcp"):
    ad = _build_adapter(adapter, include_web_news=False)
    try:
        info = await ad.health_check()
        return info
    finally:
        await ad.close()


@app.get("/api/ollama/models")
async def api_ollama_models(base_url: str = "http://localhost:11434"):
    try:
        models = await list_ollama_models(base_url)
        return {"ok": True, "models": models}
    except Exception as exc:
        return {"ok": False, "models": [], "error": str(exc)}


@app.post("/api/gemini/models")
async def api_gemini_models(req: TestLLMRequest):
    try:
        models = await list_gemini_models(req.api_key)
        return {"ok": True, "models": models}
    except Exception as exc:
        return {"ok": False, "models": [], "error": str(exc)}


@app.post("/api/llm/test")
async def api_llm_test(req: TestLLMRequest):
    cfg = LLMConfig(
        provider=req.provider,
        model=req.model,
        api_key=req.api_key,
        base_url=req.base_url,
    )
    return await test_llm_connection(cfg)


@app.post("/api/signal/ask")
async def api_ask_single_signal(req: SingleSignalRequest):
    """Ask the AI Agent for a BUY / SELL / NO_TRADE + SL + Reasoning at one exact timestamp."""
    adapter = HistoricalMCPAdapter(include_web_news=req.include_web_news)
    cfg = LLMConfig(
        provider=req.provider,
        model=req.model,
        api_key=req.api_key,
        base_url=req.base_url,
    )
    try:
        decision = await evaluate_checkpoint(
            adapter=adapter,
            cfg=cfg,
            as_of_iso=req.timestamp_iso,
            holding_mode=req.holding_mode,
            custom_system_prompt=req.custom_system_prompt,
        )
        return {
            "signal": decision.signal.model_dump(),
            "mcp_trace": decision.mcp_trace,
            "input_tokens": decision.input_tokens,
            "output_tokens": decision.output_tokens,
            "latency_ms": decision.latency_ms,
            "provider": decision.provider,
            "model": decision.model,
            "error": decision.error,
        }
    finally:
        await adapter.close()


@app.post("/api/backtest/start")
async def api_backtest_start(req: BacktestRequest):
    if req.adapter != "historical_mcp":
        raise HTTPException(
            status_code=400,
            detail=f"Adapter '{req.adapter}' is a live broker switch target; select Historical Replay MCP for historical backtesting.",
        )

    run_id = uuid.uuid4().hex[:12]
    queue: asyncio.Queue[Optional[dict[str, Any]]] = asyncio.Queue()
    cancel_event = asyncio.Event()

    async def on_event(ev: dict[str, Any]) -> None:
        await queue.put(ev)

    async def runner() -> None:
        adapter = HistoricalMCPAdapter(include_web_news=req.include_web_news)
        cfg = LLMConfig(
            provider=req.provider,
            model=req.model,
            api_key=req.api_key,
            base_url=req.base_url,
        )
        try:
            await run_range_backtest(
                adapter=adapter,
                store=_store,
                llm_cfg=cfg,
                start_date=req.start_date,
                end_date=req.end_date,
                cadence=req.cadence,
                holding_mode=req.holding_mode,
                lots=req.lots,
                slippage_pct=req.slippage_pct,
                include_web_news=req.include_web_news,
                custom_system_prompt=req.custom_system_prompt,
                on_event=on_event,
                cancel_event=cancel_event,
            )
        except Exception as exc:
            await queue.put({"type": "error", "message": str(exc)})
        finally:
            await queue.put(None)

    task = asyncio.create_task(runner())
    _active_runs[run_id] = {"queue": queue, "cancel": cancel_event, "task": task}
    return {"run_id": run_id}


@app.get("/api/backtest/stream/{run_id}")
async def api_backtest_stream(run_id: str):
    run_info = _active_runs.get(run_id)
    if not run_info:
        raise HTTPException(status_code=404, detail="Backtest run not found.")

    queue: asyncio.Queue[Optional[dict[str, Any]]] = run_info["queue"]

    async def event_gen():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item)}\n\n"
        finally:
            _active_runs.pop(run_id, None)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@app.post("/api/backtest/stop/{run_id}")
async def api_backtest_stop(run_id: str):
    run_info = _active_runs.get(run_id)
    if not run_info:
        return {"ok": False, "message": "Run already finished or not found."}
    run_info["cancel"].set()
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("ai_mcp_lab.server:app", host="127.0.0.1", port=8770, reload=False)
