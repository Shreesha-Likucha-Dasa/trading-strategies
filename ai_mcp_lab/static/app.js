(() => {
  const $ = (id) => document.getElementById(id);

  const state = {
    defaultPrompt: "",
    providers: [],
    holdingMode: "intraday",
    includeWebNews: true,
    activeRunId: null,
    eventSource: null,
    signals: [],
    trades: [],
    summary: null,
    ledgerFilter: "ALL",
    selectedIndex: null,
  };

  function fmtInr(val) {
    const n = Number(val || 0);
    const sign = n < 0 ? "-" : "";
    return `${sign}₹${Math.abs(n).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function signalBadge(sig) {
    if (sig === "BUY") return `<span class="badge badge-buy">BUY</span>`;
    if (sig === "SELL") return `<span class="badge badge-sell">SELL</span>`;
    if (sig === "IN_POSITION") return `<span class="badge badge-skip">ACTIVE</span>`;
    return `<span class="badge badge-notrade">NO_TRADE</span>`;
  }

  function getAiPayload() {
    return {
      provider: $("providerSelect").value,
      model: $("modelInput").value.trim(),
      api_key: $("apiKeyInput").value.trim(),
      base_url: $("ollamaUrlInput").value.trim(),
      custom_system_prompt:
        $("customPromptInput").value.trim() !== state.defaultPrompt.trim()
          ? $("customPromptInput").value
          : null,
    };
  }

  function updateAiBadge() {
    const p = $("providerSelect").value;
    const m = $("modelInput").value.trim();
    const labelMap = {
      baseline: "Free MCP Baseline",
      gemini: `Gemini (${m || "flash"})`,
      anthropic: `Claude (${m || "sonnet"})`,
      openai: `OpenAI (${m || "gpt-4o-mini"})`,
      ollama: `Ollama (${m || "local"})`,
    };
    $("activeAiBadge").textContent = `Brain: ${labelMap[p] || p}`;
  }

  function renderModelChips(boxEl, models, prefix = "Available: ") {
    boxEl.innerHTML =
      prefix +
      models
        .map(
          (m) =>
            `<button type="button" class="btn-link model-pick" data-model="${esc(m)}" style="margin-right:8px;">${esc(m)}</button>`
        )
        .join("");
    boxEl.querySelectorAll(".model-pick").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("modelInput").value = btn.dataset.model;
        updateAiBadge();
      });
    });
  }

  function syncProviderFields() {
    const p = $("providerSelect").value;
    const meta = state.providers.find((x) => x.id === p);
    if (meta) $("modelInput").value = meta.default_model;
    $("apiKeyField").classList.toggle("hidden", p === "baseline" || p === "ollama");
    $("ollamaUrlField").classList.toggle("hidden", p !== "ollama");
    $("connStatus").textContent = "";
    $("modelSuggestionsHint").innerHTML = "";
    updateAiBadge();
    if (p === "ollama") {
      detectOllamaModels();
    } else if (p === "gemini") {
      renderModelChips(
        $("modelSuggestionsHint"),
        ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "Examples: "
      );
    } else if (p === "anthropic") {
      renderModelChips(
        $("modelSuggestionsHint"),
        ["claude-sonnet-4-20250514", "claude-3-5-haiku-latest"],
        "Examples: "
      );
    } else if (p === "openai") {
      renderModelChips($("modelSuggestionsHint"), ["gpt-4o-mini", "gpt-4o"], "Examples: ");
    }
  }

  async function initOverview() {
    const resp = await fetch("/api/overview");
    const data = await resp.json();
    state.defaultPrompt = data.default_system_prompt || "";
    state.providers = data.providers || [];
    $("customPromptInput").value = state.defaultPrompt;

    const d = data.data || {};
    $("dataSummaryPill").textContent = `NIFTY 1m · ${d.min_date || "?"} to ${d.max_date || "?"} · ${d.expiry_files || 0} Expiries`;
    if (d.min_date) $("fromDateInput").min = d.min_date;
    if (d.max_date) $("toDateInput").max = d.max_date;
    syncProviderFields();
  }

  async function loadMcpHealth() {
    const adapter = $("adapterSelect").value;
    $("mcpHealthBody").innerHTML = "Checking MCP server...";
    try {
      const resp = await fetch(`/api/mcp/health?adapter=${encodeURIComponent(adapter)}`);
      const info = await resp.json();
      const toolsHtml = (info.tools || []).map((t) => `<span class="tool-chip">${esc(t)}</span>`).join("");
      $("mcpHealthBody").innerHTML = `
        <div class="mcp-box">
          <h4>Active Adapter: ${esc(info.adapter)} (${esc(info.mode)})</h4>
          <div>Status: <strong style="color:${info.connected ? "var(--green)" : "var(--amber)"}">${info.connected ? "Connected via MCP stdio" : "Not Connected (Live Config Needed)"}</strong></div>
          <div style="margin-top:6px;">${esc(info.note || "Canonical interface active — switching Replay ↔ Dhan ↔ Kite requires zero AI changes.")}</div>
        </div>
        <div class="mcp-box">
          <h4>Exposed Canonical MCP Tools (${(info.tools || []).length})</h4>
          <div>${toolsHtml || "None"}</div>
        </div>
      `;
    } catch (e) {
      $("mcpHealthBody").innerHTML = `<div class="alert-banner">${esc(e.message)}</div>`;
    }
  }

  function renderOllamaModelChips(models) {
    renderModelChips($("ollamaModelsHint"), models, "Found: ");
  }

  async function detectOllamaModels() {
    const url = $("ollamaUrlInput").value.trim();
    $("ollamaModelsHint").textContent = "Checking Ollama...";
    const resp = await fetch(`/api/ollama/models?base_url=${encodeURIComponent(url)}`);
    const data = await resp.json();
    if (data.ok && data.models.length) {
      renderOllamaModelChips(data.models);
      const preferred = data.models.includes("qwen2.5:7b") ? "qwen2.5:7b" : data.models[0];
      const cur = $("modelInput").value.trim();
      if (!cur || !data.models.includes(cur)) {
        $("modelInput").value = preferred;
        updateAiBadge();
      }
    } else {
      $("ollamaModelsHint").textContent = data.error || "No local models found.";
    }
  }

  async function testConnection() {
    const status = $("connStatus");
    status.className = "conn-status";
    status.textContent = "Testing...";
    const ai = getAiPayload();
    const resp = await fetch("/api/llm/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(ai),
    });
    const res = await resp.json();
    if (res.provider === "ollama" && Array.isArray(res.models) && res.models.length) {
      renderOllamaModelChips(res.models);
      const preferred = res.models.includes("qwen2.5:7b") ? "qwen2.5:7b" : res.models[0];
      const cur = $("modelInput").value.trim();
      if (!cur || !res.models.includes(cur)) {
        $("modelInput").value = preferred;
        updateAiBadge();
      }
    } else if (res.provider === "gemini" && Array.isArray(res.models) && res.models.length) {
      renderModelChips($("modelSuggestionsHint"), res.models.slice(0, 6), "Valid for key: ");
    }
    status.className = `conn-status ${res.ok ? "ok" : "err"}`;
    status.textContent = res.message || (res.ok ? "Connected" : "Failed");
  }

  function renderTraceHtml(trace) {
    if (!trace || !trace.length) return `<p class="muted">No MCP tool calls recorded for this entry.</p>`;
    return trace
      .map(
        (t, i) => `
      <div class="trace-item">
        <div class="trace-item-head">
          <span>#${i + 1} · <code>${esc(t.tool)}</code></span>
          <span class="muted">${t.duration_ms ?? 0} ms</span>
        </div>
        <div class="muted" style="margin-bottom:4px;">Args: <code>${esc(JSON.stringify(t.args || {}))}</code></div>
        <pre class="trace-json">${esc(JSON.stringify(t.result, null, 2))}</pre>
      </div>`
      )
      .join("");
  }

  async function askSignalOnce() {
    const tsVal = $("askTimestampInput").value;
    if (!tsVal) return;
    const timestamp_iso = tsVal.length === 16 ? `${tsVal}:00+05:30` : tsVal;
    $("errorBanner").classList.add("hidden");
    $("askOnceBtn").disabled = true;
    $("askOnceBtn").textContent = "Thinking...";

    try {
      const ai = getAiPayload();
      const resp = await fetch("/api/signal/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          timestamp_iso,
          holding_mode: state.holdingMode,
          include_web_news: state.includeWebNews,
          ...ai,
        }),
      });
      const data = await resp.json();
      const s = data.signal;
      $("spotlightCard").classList.remove("hidden");
      $("spotBadge").className = `badge ${s.signal === "BUY" ? "badge-buy" : s.signal === "SELL" ? "badge-sell" : "badge-notrade"}`;
      $("spotBadge").textContent = s.signal;
      $("spotTitle").textContent = `${s.timestamp} · ${s.strike ? `NIFTY ${s.expiry} ${s.strike}` : "Stay Flat"}`;
      $("spotMeta").textContent = `${data.provider}/${data.model} · ${data.latency_ms} ms`;
      $("spotAction").textContent = s.option_action || "NONE";
      $("spotEntryPx").textContent = s.entry_option_price ? `₹${s.entry_option_price}` : "—";
      $("spotSl").textContent = s.spot_sl ? `${s.spot_sl}` : "—";
      $("spotOptSlTgt").textContent = s.option_sl_pct ? `-${s.option_sl_pct}% / +${s.option_target_pct || 50}%` : "—";
      $("spotConf").textContent = `${Math.round((s.confidence || 0) * 100)}%`;
      $("spotReasoning").textContent = s.reasoning || "";
      $("spotFactors").innerHTML = (s.key_factors || []).map((f) => `<span class="factor-chip">${esc(f)}</span>`).join("");
      $("spotTraceCount").textContent = (data.mcp_trace || []).length;
      $("spotTraceList").innerHTML = renderTraceHtml(data.mcp_trace || []);
    } catch (e) {
      $("errorBanner").textContent = e.message;
      $("errorBanner").classList.remove("hidden");
    } finally {
      $("askOnceBtn").disabled = false;
      $("askOnceBtn").textContent = "Ask Signal Once";
    }
  }

  function renderKpis(sum) {
    if (!sum) return;
    const netEl = $("kpiNetPnl");
    netEl.textContent = fmtInr(sum.net_pnl);
    netEl.className = `kpi-value ${sum.net_pnl >= 0 ? "positive" : "negative"}`;
    $("kpiGrossSub").textContent = `Gross: ${fmtInr(sum.gross_pnl)}`;

    $("kpiWinRate").textContent = `${sum.win_rate_pct}%`;
    $("kpiWinSub").textContent = `${sum.wins}W / ${sum.losses}L (${sum.executed_trades} trades)`;

    $("kpiSignals").textContent = `${sum.total_checkpoints}`;
    $("kpiSignalsSub").textContent = `${sum.buy_signals} BUY · ${sum.sell_signals} SELL · ${sum.no_trade_signals} NO_TRADE`;

    $("kpiPF").textContent = `${sum.profit_factor}`;
    $("kpiExpSub").textContent = `Expectancy: ${fmtInr(sum.expectancy)}`;

    $("kpiMaxDd").textContent = fmtInr(-sum.max_drawdown);
    $("kpiAvgSub").textContent = `Avg W: ${fmtInr(sum.avg_win)} · Avg L: ${fmtInr(sum.avg_loss)}`;

    $("kpiCharges").textContent = fmtInr(sum.total_charges);
    $("kpiTokensSub").textContent = `${sum.total_input_tokens.toLocaleString()} in / ${sum.total_output_tokens.toLocaleString()} out`;
  }

  function renderEquityChart(curve) {
    const box = $("equityChartBox");
    if (!curve || !curve.length) {
      box.innerHTML = `<div class="empty-state">No executed trades yet.</div>`;
      return;
    }
    $("equityMeta").textContent = `${curve.length} closed trades · Final ${fmtInr(curve[curve.length - 1].cum_pnl)}`;
    const W = 540, H = 200, PAD = 28;
    const vals = [0, ...curve.map((p) => p.cum_pnl)];
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const span = Math.max(maxV - minV, 1);
    const xAt = (i) => PAD + (i / (vals.length - 1)) * (W - PAD * 2);
    const yAt = (v) => H - PAD - ((v - minV) / span) * (H - PAD * 2);

    const pts = vals.map((v, i) => `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ");
    const zeroY = yAt(0);
    const lastVal = vals[vals.length - 1];
    const stroke = lastVal >= 0 ? "#059669" : "#dc2626";

    box.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        <line x1="${PAD}" y1="${zeroY}" x2="${W - PAD}" y2="${zeroY}" stroke="#cbd5e1" stroke-dasharray="4 4" />
        <polyline fill="none" stroke="${stroke}" stroke-width="2.5" points="${pts}" />
        ${vals
          .slice(1)
          .map(
            (v, idx) =>
              `<circle cx="${xAt(idx + 1).toFixed(1)}" cy="${yAt(v).toFixed(1)}" r="3.2" fill="${v >= 0 ? "#059669" : "#dc2626"}"><title>Trade #${idx + 1}: ${fmtInr(v)}</title></circle>`
          )
          .join("")}
        <text x="${PAD}" y="14" font-size="11" fill="#6b7280">Peak: ${fmtInr(maxV)}</text>
        <text x="${W - PAD}" y="14" text-anchor="end" font-size="11" fill="#6b7280">Low: ${fmtInr(minV)}</text>
      </svg>
    `;
  }

  function renderTradeReplay(trade) {
    const box = $("replayChartBox");
    if (!trade || !trade.replay_points || !trade.replay_points.length) {
      $("replayTitle").textContent = "(Click any trade row)";
      $("replayLegend").textContent = "";
      box.innerHTML = `<div class="empty-state">No 1-minute replay points for this entry.</div>`;
      return;
    }
    $("replayTitle").textContent = `· ${trade.contract}`;
    $("replayLegend").textContent = `Entry ₹${trade.entry_price} · SL ₹${trade.opt_sl_price} · Tgt ₹${trade.opt_tgt_price} · Exit ₹${trade.exit_price} (${trade.exit_reason})`;

    const pts = trade.replay_points;
    const W = 540, H = 200, PAD = 28;
    const prices = pts.map((p) => p.opt_close);
    const minP = Math.min(...prices, trade.opt_sl_price) * 0.96;
    const maxP = Math.max(...prices, trade.opt_tgt_price) * 1.03;
    const span = Math.max(maxP - minP, 1);
    const xAt = (i) => (pts.length === 1 ? W / 2 : PAD + (i / (pts.length - 1)) * (W - PAD * 2));
    const yAt = (v) => H - PAD - ((v - minP) / span) * (H - PAD * 2);

    const linePts = prices.map((v, i) => `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ");
    const slY = yAt(trade.opt_sl_price);
    const tgtY = yAt(trade.opt_tgt_price);

    box.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}">
        <line x1="${PAD}" y1="${slY}" x2="${W - PAD}" y2="${slY}" stroke="#dc2626" stroke-dasharray="4 3" />
        <text x="${W - PAD}" y="${slY - 3}" text-anchor="end" font-size="10" fill="#dc2626">Opt SL ₹${trade.opt_sl_price}</text>
        <line x1="${PAD}" y1="${tgtY}" x2="${W - PAD}" y2="${tgtY}" stroke="#059669" stroke-dasharray="4 3" />
        <text x="${W - PAD}" y="${tgtY - 3}" text-anchor="end" font-size="10" fill="#059669">Target ₹${trade.opt_tgt_price}</text>
        <polyline fill="none" stroke="#2563eb" stroke-width="2" points="${linePts}" />
        <circle cx="${xAt(0)}" cy="${yAt(prices[0])}" r="4" fill="#2563eb"><title>Entry ${pts[0].ts.slice(11, 16)}: ₹${prices[0]}</title></circle>
        <circle cx="${xAt(prices.length - 1)}" cy="${yAt(prices[prices.length - 1])}" r="4.5" fill="${trade.net_pnl >= 0 ? "#059669" : "#dc2626"}"><title>Exit ${trade.exit_ts.slice(11, 16)}: ₹${trade.exit_price}</title></circle>
        <text x="${PAD}" y="${H - 6}" font-size="10.5" fill="#6b7280">${pts[0].ts.slice(0, 16).replace("T", " ")}</text>
        <text x="${W - PAD}" y="${H - 6}" text-anchor="end" font-size="10.5" fill="#6b7280">${pts[pts.length - 1].ts.slice(11, 16)} (${pts.length}m)</text>
      </svg>
    `;
  }

  function renderLedger() {
    const body = $("ledgerBody");
    const filtered = state.signals
      .map((s, idx) => ({ s, idx }))
      .filter(({ s }) => {
        if (state.ledgerFilter === "TRADES") return Boolean(s.trade);
        if (state.ledgerFilter === "NO_TRADE") return s.signal === "NO_TRADE";
        return true;
      });

    if (!filtered.length) {
      body.innerHTML = `<tr><td colspan="7" class="empty-td">No signals match filter.</td></tr>`;
      return;
    }

    body.innerHTML = filtered
      .map(({ s, idx }) => {
        const t = s.trade;
        const contract = t ? t.contract : s.strike ? `NIFTY ${s.strike}` : "—";
        const slTgt = t
          ? `Opt -${s.option_sl_pct}%${s.spot_sl ? ` / Spot ${s.spot_sl}` : ""}<br><span class="muted">Tgt +${s.option_target_pct}%</span>`
          : "—";
        const exitCol = t ? `${t.exit_reason}<br><span class="muted">${t.exit_ts.slice(11, 16)}</span>` : "—";
        const pnlCol = t
          ? `<span class="${t.net_pnl >= 0 ? "pos" : "neg"}">${fmtInr(t.net_pnl)}</span><br><span class="muted">${t.roi_pct}%</span>`
          : "—";
        const selCls = state.selectedIndex === idx ? "selected" : "";
        return `
          <tr data-idx="${idx}" class="${selCls}">
            <td>${esc(s.timestamp.slice(0, 16).replace("T", " "))}</td>
            <td>${signalBadge(s.signal)}<br><span class="muted">${Math.round((s.confidence || 0) * 100)}%</span></td>
            <td>${esc(contract)}</td>
            <td>${slTgt}</td>
            <td>${exitCol}</td>
            <td class="num">${pnlCol}</td>
            <td class="reason-cell" title="${esc(s.reasoning)}">${esc(s.reasoning)}</td>
          </tr>`;
      })
      .join("");

    body.querySelectorAll("tr[data-idx]").forEach((tr) => {
      tr.addEventListener("click", () => selectSignal(Number(tr.dataset.idx)));
    });
  }

  function selectSignal(idx) {
    state.selectedIndex = idx;
    renderLedger();
    const s = state.signals[idx];
    if (!s) return;
    $("inspectorSub").textContent = `${s.timestamp.slice(0, 16).replace("T", " ")} · ${s.provider || "ai"}/${s.model || ""}`;

    const t = s.trade;
    if (t) renderTradeReplay(t);

    $("inspectorBody").innerHTML = `
      <div class="inspector-section">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
          ${signalBadge(s.signal)}
          <strong>${t ? esc(t.contract) : esc(s.option_action || "NO_TRADE")}</strong>
          <span class="muted">Conf: ${Math.round((s.confidence || 0) * 100)}% · ${s.latency_ms || 0} ms</span>
        </div>
        <div class="spot-reasoning">${esc(s.reasoning)}</div>
        <div class="spot-factors">${(s.key_factors || []).map((f) => `<span class="factor-chip">${esc(f)}</span>`).join("")}</div>
      </div>

      ${
        t
          ? `<div class="inspector-section">
              <h4>Execution &amp; Risk Breakdown</h4>
              <div class="kv-grid">
                <div class="kv-box"><span>Entry → Exit</span><strong>₹${t.entry_price} → ₹${t.exit_price}</strong></div>
                <div class="kv-box"><span>Net P&amp;L (Charges ₹${t.charges.total})</span><strong class="${t.net_pnl >= 0 ? "pos" : "neg"}">${fmtInr(t.net_pnl)}</strong></div>
                <div class="kv-box"><span>Spot SL / Target</span><strong>${t.spot_sl || "—"} / ${t.spot_target || "—"}</strong></div>
                <div class="kv-box"><span>Option SL / Target</span><strong>₹${t.opt_sl_price} / ₹${t.opt_tgt_price}</strong></div>
              </div>
            </div>`
          : ""
      }

      <div class="inspector-section">
        <h4>MCP Tool Calls (${(s.mcp_trace || []).length})</h4>
        <div class="trace-list">${renderTraceHtml(s.mcp_trace || [])}</div>
      </div>
    `;
  }

  async function startBacktest(e) {
    e.preventDefault();
    $("errorBanner").classList.add("hidden");
    state.signals = [];
    state.trades = [];
    state.selectedIndex = null;
    renderLedger();
    renderEquityChart([]);

    const ai = getAiPayload();
    const payload = {
      adapter: $("adapterSelect").value,
      start_date: $("fromDateInput").value,
      end_date: $("toDateInput").value,
      cadence: $("cadenceSelect").value,
      holding_mode: state.holdingMode,
      lots: Number($("lotsInput").value || 1),
      slippage_pct: Number($("slippageInput").value || 0.5),
      include_web_news: state.includeWebNews,
      ...ai,
    };

    $("runBtn").disabled = true;
    $("stopBtn").disabled = false;
    $("stopBtn").textContent = "Stop";
    $("stopBtn").classList.remove("hidden");
    $("progressWrap").classList.remove("hidden");
    $("progressText").textContent = "Spawning Historical Replay MCP Server...";
    $("progressPct").textContent = "0%";
    $("progressFill").style.width = "0%";

    try {
      const resp = await fetch("/api/backtest/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Failed to start backtest.");

      state.activeRunId = data.run_id;
      const es = new EventSource(`/api/backtest/stream/${data.run_id}`);
      state.eventSource = es;

      es.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "started") {
          $("progressText").textContent = `Running ${msg.total_checkpoints} checkpoints across ${msg.trading_days} trading days...`;
        } else if (msg.type === "checkpoint") {
          const pct = Math.round((msg.index / msg.total) * 100);
          $("progressPct").textContent = `${pct}%`;
          $("progressFill").style.width = `${pct}%`;
          $("progressText").textContent = `Checkpoint ${msg.index}/${msg.total}: ${msg.entry.timestamp.slice(0, 16).replace("T", " ")} → ${msg.entry.signal}`;

          state.signals.push(msg.entry);
          if (msg.entry.trade) state.trades.push(msg.entry.trade);
          state.summary = msg.summary;
          renderKpis(msg.summary);
          renderEquityChart(msg.summary.equity_curve);
          renderLedger();
          if (state.selectedIndex === null) selectSignal(0);
        } else if (msg.type === "done") {
          es.close();
          finishBacktestUi(msg.result.cancelled ? "Stopped early (partial results kept)." : "Backtest complete.");
        } else if (msg.type === "error") {
          es.close();
          $("errorBanner").textContent = msg.message;
          $("errorBanner").classList.remove("hidden");
          finishBacktestUi("Error encountered.");
        }
      };

      es.onerror = () => {
        es.close();
        finishBacktestUi("Stream closed.");
      };
    } catch (err) {
      $("errorBanner").textContent = err.message;
      $("errorBanner").classList.remove("hidden");
      finishBacktestUi("Failed.");
    }
  }

  function finishBacktestUi(label) {
    $("runBtn").disabled = false;
    $("stopBtn").disabled = false;
    $("stopBtn").textContent = "Stop";
    $("stopBtn").classList.add("hidden");
    $("progressText").textContent = label;
    state.activeRunId = null;
    state.eventSource = null;
  }

  async function stopBacktest() {
    if (!state.activeRunId) return;
    const runId = state.activeRunId;
    $("stopBtn").disabled = true;
    $("stopBtn").textContent = "Stopping...";
    $("progressText").textContent = "Stopping backtest...";
    try {
      await fetch(`/api/backtest/stop/${runId}`, { method: "POST" });
    } catch (_) {
      // ignore network error and close stream below
    }
    setTimeout(() => {
      if (state.activeRunId === runId) {
        if (state.eventSource) state.eventSource.close();
        finishBacktestUi("Stopped by user.");
      }
    }, 1200);
  }

  // Event wiring
  $("toggleAiBtn").addEventListener("click", () => $("aiDrawer").classList.toggle("hidden"));
  $("closeAiDrawerBtn").addEventListener("click", () => $("aiDrawer").classList.add("hidden"));
  $("toggleMcpBtn").addEventListener("click", () => {
    $("mcpDrawer").classList.toggle("hidden");
    if (!$("mcpDrawer").classList.contains("hidden")) loadMcpHealth();
  });
  $("closeMcpDrawerBtn").addEventListener("click", () => $("mcpDrawer").classList.add("hidden"));
  $("adapterSelect").addEventListener("change", () => {
    if (!$("mcpDrawer").classList.contains("hidden")) loadMcpHealth();
  });

  $("providerSelect").addEventListener("change", syncProviderFields);
  $("modelInput").addEventListener("input", updateAiBadge);
  $("refreshOllamaBtn").addEventListener("click", detectOllamaModels);
  $("testConnBtn").addEventListener("click", testConnection);
  $("resetPromptBtn").addEventListener("click", () => {
    $("customPromptInput").value = state.defaultPrompt;
  });

  $("lotsMinus").addEventListener("click", () => {
    $("lotsInput").value = Math.max(1, Number($("lotsInput").value || 1) - 1);
  });
  $("lotsPlus").addEventListener("click", () => {
    $("lotsInput").value = Math.min(100, Number($("lotsInput").value || 1) + 1);
  });

  $("holdingSegment").querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("holdingSegment").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.holdingMode = btn.dataset.value;
    });
  });

  $("newsSegment").querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("newsSegment").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.includeWebNews = btn.dataset.value === "1";
    });
  });

  $("ledgerFilters").querySelectorAll(".filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("ledgerFilters").querySelectorAll(".filter-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.ledgerFilter = btn.dataset.filter;
      renderLedger();
    });
  });

  $("backtestForm").addEventListener("submit", startBacktest);
  $("stopBtn").addEventListener("click", stopBacktest);
  $("askOnceBtn").addEventListener("click", askSignalOnce);
  $("closeSpotlightBtn").addEventListener("click", () => $("spotlightCard").classList.add("hidden"));

  initOverview();
})();
