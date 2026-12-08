"""Unified Multi-Provider LLM Driver (Gemini, Anthropic Claude, OpenAI, Local Ollama, Baseline).

Supports native MCP tool-calling across cloud providers and local Ollama, with an
automatic ReAct-JSON fallback for smaller Ollama models that lack native tool-calling.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

import httpx


TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503, 504}


async def _post_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    json_body: dict[str, Any],
    provider_label: str,
    max_retries: int = 4,
) -> httpx.Response:
    """POST with exponential backoff on transient 429/503/5xx spikes and network hiccups."""
    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            resp = await client.post(url, headers=headers, json=json_body)
            if resp.status_code not in TRANSIENT_HTTP_STATUSES or attempt == max_retries:
                return resp
            retry_after = resp.headers.get("retry-after")
            if retry_after and retry_after.replace(".", "", 1).isdigit():
                delay = min(float(retry_after), 20.0)
            else:
                delay = min(1.5 * (2**attempt) + random.uniform(0.1, 0.7), 18.0)
            await asyncio.sleep(delay)
        except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as exc:
            last_exc = exc
            if attempt == max_retries:
                raise
            delay = min(1.5 * (2**attempt) + random.uniform(0.1, 0.7), 18.0)
            await asyncio.sleep(delay)
    if last_exc:
        raise last_exc
    raise RuntimeError(f"{provider_label} request failed after retries")


ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class LLMConfig:
    provider: str = "baseline"  # baseline | gemini | anthropic | openai | ollama
    model: str = "deterministic-mcp-v1"
    api_key: str = ""
    base_url: str = "http://localhost:11434"
    temperature: float = 0.15
    max_tool_steps: int = 8


@dataclass
class LLMRunResult:
    final_text: str
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    raw_messages: list[dict[str, Any]] = field(default_factory=list)


def extract_json_object(text: str) -> Optional[dict[str, Any]]:
    """Extract the first valid JSON object from model text output."""
    if not text:
        return None
    cleaned = text.strip()
    # Strip markdown code fences if present
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    # Fallback: find outermost braces
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return None


async def list_ollama_models(base_url: str = "http://localhost:11434") -> list[str]:
    url = base_url.rstrip("/") + "/api/tags"
    async with httpx.AsyncClient(timeout=4.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]


async def list_gemini_models(api_key: str) -> list[str]:
    """Fetch generateContent-capable Gemini API model IDs for the given API key."""
    key = api_key.strip()
    if not key:
        return []
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={key}"
    async with httpx.AsyncClient(timeout=8.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
        out = []
        for m in data.get("models", []):
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" in methods:
                name = str(m.get("name", "")).removeprefix("models/")
                if name:
                    out.append(name)
        return out


async def test_llm_connection(cfg: LLMConfig) -> dict[str, Any]:
    """Verify connectivity and credentials for the selected LLM provider."""
    provider = cfg.provider.lower()
    if provider == "baseline":
        return {"ok": True, "provider": "baseline", "model": cfg.model, "message": "Free MCP Baseline Analyst ready."}

    if provider == "ollama":
        try:
            models = await list_ollama_models(cfg.base_url)
            if not models:
                return {
                    "ok": False,
                    "provider": "ollama",
                    "models": [],
                    "message": "Connected to Ollama, but no models are installed (run `ollama pull qwen2.5:3b`).",
                }
            chosen = cfg.model.strip()
            if chosen and chosen in models:
                msg = f"Connected to Ollama · Ready with `{chosen}` ({len(models)} installed)."
            else:
                msg = f"Connected to Ollama · Available: {', '.join(models)}."
            return {
                "ok": True,
                "provider": "ollama",
                "models": models,
                "message": msg,
            }
        except Exception as exc:
            return {"ok": False, "provider": "ollama", "message": f"Cannot reach Ollama at {cfg.base_url}: {exc}"}

    if not cfg.api_key.strip():
        return {"ok": False, "provider": provider, "message": "API key is required for this provider."}

    try:
        res = await run_tool_loop(
            cfg=LLMConfig(provider=provider, model=cfg.model, api_key=cfg.api_key, max_tool_steps=1),
            system_prompt="Reply with exact JSON: {\"status\": \"ok\"}",
            user_prompt="Connection check.",
            tools=[],
            execute_tool=_noop_tool,
        )
        out: dict[str, Any] = {
            "ok": True,
            "provider": provider,
            "model": cfg.model,
            "message": f"Connected to {provider} ({cfg.model}). Reply: {res.final_text[:80]}",
        }
        if provider == "gemini":
            try:
                out["models"] = await list_gemini_models(cfg.api_key)
            except Exception:
                out["models"] = []
        return out
    except Exception as exc:
        err_msg = str(exc)
        extra_models: list[str] = []
        if provider == "gemini":
            try:
                extra_models = await list_gemini_models(cfg.api_key)
                if extra_models:
                    err_msg = f"{err_msg} · Valid Gemini models for your key: {', '.join(extra_models[:8])}"
            except Exception:
                pass
        return {"ok": False, "provider": provider, "models": extra_models, "message": err_msg}


async def _noop_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"error": f"No tool {name}"}


async def run_tool_loop(
    cfg: LLMConfig,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: ToolExecutor,
) -> LLMRunResult:
    """Run an agentic LLM + MCP tool-calling loop until the model returns its final answer."""
    provider = cfg.provider.lower()
    if provider == "gemini":
        return await _run_gemini(cfg, system_prompt, user_prompt, tools, execute_tool)
    if provider == "anthropic":
        return await _run_anthropic(cfg, system_prompt, user_prompt, tools, execute_tool)
    if provider == "openai":
        return await _run_openai(cfg, system_prompt, user_prompt, tools, execute_tool)
    if provider == "ollama":
        return await _run_ollama(cfg, system_prompt, user_prompt, tools, execute_tool)
    raise ValueError(f"Unsupported LLM provider: {cfg.provider}")


async def _run_openai(
    cfg: LLMConfig,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: ToolExecutor,
) -> LLMRunResult:
    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {cfg.api_key.strip()}", "Content-Type": "application/json"}
    oa_tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
            },
        }
        for t in tools
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    trace: list[dict[str, Any]] = []
    in_tok = out_tok = 0

    async with httpx.AsyncClient(timeout=60.0) as client:
        for _ in range(cfg.max_tool_steps):
            payload: dict[str, Any] = {
                "model": cfg.model,
                "messages": messages,
                "temperature": cfg.temperature,
            }
            if oa_tools:
                payload["tools"] = oa_tools
                payload["tool_choice"] = "auto"

            resp = await _post_with_retry(
                client, url, headers=headers, json_body=payload, provider_label="OpenAI"
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"OpenAI error {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            usage = data.get("usage", {})
            in_tok += int(usage.get("prompt_tokens", 0))
            out_tok += int(usage.get("completion_tokens", 0))

            msg = data["choices"][0]["message"]
            messages.append(msg)
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                return LLMRunResult(
                    final_text=msg.get("content") or "",
                    tool_trace=trace,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                )

            for tc in tool_calls:
                fn_name = tc["function"]["name"]
                raw_args = tc["function"].get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    args = {}
                result = await execute_tool(fn_name, args)
                trace.append({"tool": fn_name, "args": args, "result": result})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps(result),
                    }
                )

    return LLMRunResult(final_text="", tool_trace=trace, input_tokens=in_tok, output_tokens=out_tok)


async def _run_anthropic(
    cfg: LLMConfig,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: ToolExecutor,
) -> LLMRunResult:
    url = "https://api.anthropic.com/v1/messages"
    headers = {
        "x-api-key": cfg.api_key.strip(),
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    ant_tools = [
        {
            "name": t["name"],
            "description": t.get("description", ""),
            "input_schema": t.get("input_schema", {"type": "object", "properties": {}}),
        }
        for t in tools
    ]
    messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
    trace: list[dict[str, Any]] = []
    in_tok = out_tok = 0

    async with httpx.AsyncClient(timeout=60.0) as client:
        for _ in range(cfg.max_tool_steps):
            payload: dict[str, Any] = {
                "model": cfg.model,
                "max_tokens": 1400,
                "temperature": cfg.temperature,
                "system": system_prompt,
                "messages": messages,
            }
            if ant_tools:
                payload["tools"] = ant_tools

            resp = await _post_with_retry(
                client, url, headers=headers, json_body=payload, provider_label="Anthropic"
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Anthropic error {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            usage = data.get("usage", {})
            in_tok += int(usage.get("input_tokens", 0))
            out_tok += int(usage.get("output_tokens", 0))

            blocks = data.get("content", [])
            messages.append({"role": "assistant", "content": blocks})

            tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
            if not tool_uses:
                text_parts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
                return LLMRunResult(
                    final_text="\n".join(text_parts).strip(),
                    tool_trace=trace,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                )

            tool_results = []
            for tu in tool_uses:
                fn_name = tu["name"]
                args = tu.get("input") or {}
                result = await execute_tool(fn_name, args)
                trace.append({"tool": fn_name, "args": args, "result": result})
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu["id"],
                        "content": json.dumps(result),
                    }
                )
            messages.append({"role": "user", "content": tool_results})

    return LLMRunResult(final_text="", tool_trace=trace, input_tokens=in_tok, output_tokens=out_tok)


def _clean_gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip JSON schema keywords Gemini functionDeclarations rejects."""
    if not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}
    out: dict[str, Any] = {}
    t = schema.get("type")
    if isinstance(t, str):
        out["type"] = t.upper()
    elif isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        out["type"] = (non_null[0] if non_null else "string").upper()
    if "description" in schema:
        out["description"] = schema["description"]
    if "enum" in schema:
        out["enum"] = schema["enum"]
    if "properties" in schema and isinstance(schema["properties"], dict):
        out["properties"] = {k: _clean_gemini_schema(v) for k, v in schema["properties"].items()}
    if "required" in schema:
        out["required"] = schema["required"]
    if "items" in schema:
        out["items"] = _clean_gemini_schema(schema["items"])
    return out


async def _run_gemini(
    cfg: LLMConfig,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: ToolExecutor,
) -> LLMRunResult:
    model_id = (cfg.model.strip() or "gemini-2.5-flash").removeprefix("models/")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={cfg.api_key.strip()}"

    gem_tools = []
    if tools:
        gem_tools = [
            {
                "functionDeclarations": [
                    {
                        "name": t["name"],
                        "description": t.get("description", ""),
                        "parameters": _clean_gemini_schema(
                            t.get("input_schema", {"type": "object", "properties": {}})
                        ),
                    }
                    for t in tools
                ]
            }
        ]

    contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": user_prompt}]}]
    trace: list[dict[str, Any]] = []
    in_tok = out_tok = 0

    async with httpx.AsyncClient(timeout=60.0) as client:
        for _ in range(cfg.max_tool_steps):
            payload: dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": contents,
                "generationConfig": {"temperature": cfg.temperature},
            }
            if gem_tools:
                payload["tools"] = gem_tools

            resp = await _post_with_retry(
                client, url, json_body=payload, provider_label="Gemini"
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Gemini error {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            meta = data.get("usageMetadata", {})
            in_tok += int(meta.get("promptTokenCount", 0))
            out_tok += int(meta.get("candidatesTokenCount", 0))

            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError(f"Gemini returned no candidates: {json.dumps(data)[:300]}")
            parts = candidates[0].get("content", {}).get("parts", [])
            contents.append({"role": "model", "parts": parts})

            fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not fn_calls:
                texts = [p.get("text", "") for p in parts if "text" in p]
                return LLMRunResult(
                    final_text="\n".join(texts).strip(),
                    tool_trace=trace,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                )

            response_parts = []
            for fc in fn_calls:
                fn_name = fc["name"]
                args = fc.get("args") or {}
                result = await execute_tool(fn_name, args)
                trace.append({"tool": fn_name, "args": args, "result": result})
                response_parts.append(
                    {
                        "functionResponse": {
                            "name": fn_name,
                            "response": {"content": result},
                        }
                    }
                )
            contents.append({"role": "user", "parts": response_parts})

    return LLMRunResult(final_text="", tool_trace=trace, input_tokens=in_tok, output_tokens=out_tok)


async def _run_ollama(
    cfg: LLMConfig,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: ToolExecutor,
) -> LLMRunResult:
    base = cfg.base_url.rstrip("/")
    url = f"{base}/api/chat"
    ol_tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
            },
        }
        for t in tools
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    trace: list[dict[str, Any]] = []
    in_tok = out_tok = 0

    async with httpx.AsyncClient(timeout=180.0) as client:
        use_native_tools = bool(ol_tools)
        for step in range(cfg.max_tool_steps):
            payload: dict[str, Any] = {
                "model": cfg.model,
                "messages": messages,
                "stream": False,
                "keep_alive": "15m",
                "options": {"temperature": cfg.temperature, "num_predict": 280},
            }
            if use_native_tools:
                payload["tools"] = ol_tools
            else:
                payload["format"] = "json"

            resp = await client.post(url, json=payload)
            # If the local model doesn't support native tool calling, switch to ReAct JSON fallback
            if resp.status_code == 400 and use_native_tools and "tool" in resp.text.lower():
                use_native_tools = False
                return await _run_ollama_react_fallback(
                    client, url, cfg, system_prompt, user_prompt, tools, execute_tool
                )
            if resp.status_code >= 400:
                raise RuntimeError(f"Ollama error {resp.status_code}: {resp.text[:300]}")

            data = resp.json()
            in_tok += int(data.get("prompt_eval_count", 0))
            out_tok += int(data.get("eval_count", 0))
            msg = data.get("message", {})
            messages.append(msg)

            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                content = msg.get("content") or ""
                # If on step 0 the model didn't call any tool and didn't emit valid JSON, nudge ReAct
                if step == 0 and ol_tools and not trace and extract_json_object(content) is None:
                    return await _run_ollama_react_fallback(
                        client, url, cfg, system_prompt, user_prompt, tools, execute_tool
                    )
                return LLMRunResult(
                    final_text=content,
                    tool_trace=trace,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                )

            for tc in tool_calls:
                fn = tc.get("function", {})
                fn_name = fn.get("name", "")
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                result = await execute_tool(fn_name, args)
                trace.append({"tool": fn_name, "args": args, "result": result})
                messages.append({"role": "tool", "content": json.dumps(result)})

    return LLMRunResult(final_text="", tool_trace=trace, input_tokens=in_tok, output_tokens=out_tok)


async def _run_ollama_react_fallback(
    client: httpx.AsyncClient,
    url: str,
    cfg: LLMConfig,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    execute_tool: ToolExecutor,
) -> LLMRunResult:
    """ReAct JSON loop for local Ollama models without native function calling."""
    tool_desc = "\n".join(
        f"- {t['name']}({list(t.get('input_schema', {}).get('properties', {}).keys())}): {t.get('description', '')}"
        for t in tools
    )
    react_sys = (
        f"{system_prompt}\n\n"
        "You have access to MCP tools:\n"
        f"{tool_desc}\n\n"
        "On each turn, respond ONLY with valid JSON in ONE of two formats:\n"
        '1) To call a tool: {"action": "call_tool", "tool": "<tool_name>", "args": {...}}\n'
        '2) When ready with final signal: {"action": "final_signal", "data": {<exact signal JSON>}}\n'
    )
    messages = [
        {"role": "system", "content": react_sys},
        {"role": "user", "content": user_prompt},
    ]
    trace: list[dict[str, Any]] = []
    in_tok = out_tok = 0

    for _ in range(cfg.max_tool_steps):
        resp = await client.post(
            url,
            json={
                "model": cfg.model,
                "messages": messages,
                "stream": False,
                "format": "json",
                "options": {"temperature": cfg.temperature},
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Ollama fallback error {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        in_tok += int(data.get("prompt_eval_count", 0))
        out_tok += int(data.get("eval_count", 0))
        content = data.get("message", {}).get("content", "")
        messages.append({"role": "assistant", "content": content})

        obj = extract_json_object(content)
        if not obj:
            return LLMRunResult(final_text=content, tool_trace=trace, input_tokens=in_tok, output_tokens=out_tok)

        if obj.get("action") == "call_tool" and obj.get("tool"):
            fn_name = str(obj["tool"])
            args = obj.get("args") or {}
            result = await execute_tool(fn_name, args)
            trace.append({"tool": fn_name, "args": args, "result": result})
            messages.append(
                {
                    "role": "user",
                    "content": f"Tool `{fn_name}` returned:\n{json.dumps(result)}\nContinue.",
                }
            )
            continue

        if obj.get("action") == "final_signal" and isinstance(obj.get("data"), dict):
            return LLMRunResult(
                final_text=json.dumps(obj["data"]),
                tool_trace=trace,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )
        return LLMRunResult(final_text=content, tool_trace=trace, input_tokens=in_tok, output_tokens=out_tok)

    return LLMRunResult(final_text="", tool_trace=trace, input_tokens=in_tok, output_tokens=out_tok)
