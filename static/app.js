"use strict";

const state = {
  meta: null,
  symbols: [],
  tradingDates: [],
  scope: "single",        // "single" | "nifty50" | "all_stocks"
  slMode: "per_leg",
  selectedSymbol: "NIFTY",
  batchStocks: [],
  batchSortKey: "net_pnl",
  batchSortDir: -1,
};

const el = (id) => document.getElementById(id);

function formatINR(val, withSign = false) {
  const num = Number(val || 0);
  const abs = Math.abs(num);
  const formatted = abs.toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  if (num < 0) return `-₹${formatted}`;
  if (withSign && num > 0) return `+₹${formatted}`;
  return `₹${formatted}`;
}

function formatINRCompact(val) {
  const num = Number(val || 0);
  const abs = Math.abs(num);
  if (abs >= 100000) {
    return `${num < 0 ? "-" : ""}₹${(abs / 100000).toFixed(2)} L`;
  }
  return formatINR(num);
}

async function init() {
  bindEvents();
  try {
    const res = await fetch("./api/meta");
    const meta = await res.json();
    applyMeta(meta);
    if (meta.total_files > 0) {
      await runBacktest();
    }
  } catch (err) {
    showError("Failed to load Bhavcopy metadata: " + err.message);
  }
}

function applyMeta(meta) {
  state.meta = meta;
  if (meta.warning) {
    showError(meta.warning);
  } else {
    hideError();
  }
  if (!meta.total_files || meta.warning) {
    el("pathDrawer").classList.remove("hidden");
  }
  state.symbols = meta.symbols || [];
  state.tradingDates = meta.trading_dates || [];

  const folderShort = meta.bhav_dir.split("/").slice(-2).join("/");
  const rangeText = meta.months.length
    ? `${meta.months[0].label} – ${meta.months[meta.months.length - 1].label}`
    : "No data";
  el("sourceSummary").textContent = `${folderShort} · ${meta.total_files} days · ${rangeText}`;
  el("bhavPathInput").value = meta.bhav_dir;

  // Dynamic month dropdowns strictly from loaded folder
  const fromSel = el("fromMonth");
  const toSel = el("toMonth");
  fromSel.innerHTML = "";
  toSel.innerHTML = "";
  for (const m of meta.months) {
    fromSel.add(new Option(m.label, m.key));
    toSel.add(new Option(m.label, m.key));
  }
  if (meta.months.length) {
    fromSel.value = meta.months[0].key;
    toSel.value = meta.months[meta.months.length - 1].key;
  }

  // Entry Day / Exact Date dropdowns
  const entrySel = el("entryModeSelect");
  entrySel.innerHTML = "";
  entrySel.add(new Option("1st Trading Day", "1"));
  for (let d = 2; d <= 25; d++) {
    entrySel.add(new Option(`Day ${d} of Month`, String(d)));
  }
  entrySel.add(new Option("Exact Date...", "exact"));
  entrySel.value = "1";

  const exactSel = el("exactDateSelect");
  exactSel.innerHTML = "";
  for (const dt of state.tradingDates) {
    exactSel.add(new Option(dt, dt));
  }
  updateEntryDateVisibility();

  // SL multiplier dropdown
  const slSel = el("slMultSelect");
  slSel.innerHTML = "";
  for (const opt of meta.sl_multipliers || []) {
    slSel.add(new Option(opt.label, String(opt.value)));
  }
  slSel.value = "0.5";

  // Restore valid symbol
  if (state.scope === "single") {
    const exists = state.symbols.some((s) => s.symbol === state.selectedSymbol);
    if (!exists && state.symbols.length) {
      state.selectedSymbol = state.symbols[0].symbol;
    }
    selectSingleSymbol(state.selectedSymbol);
  }
}

function updateEntryDateVisibility() {
  const isExact = el("entryModeSelect").value === "exact";
  el("exactDateSelect").classList.toggle("hidden", !isExact);
  el("fromMonth").disabled = isExact;
  el("toMonth").disabled = isExact;
}

function setScope(scope, labelText) {
  state.scope = scope;
  el("scopeSegment").querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.value === scope);
  });

  if (scope === "nifty50") {
    el("symbolInput").value = "ALL NIFTY 50";
    el("symbolTag").textContent = "Batch";
    el("lotSizeHint").textContent = "";
  } else if (scope === "all_stocks") {
    el("symbolInput").value = "ALL F&O STOCKS";
    el("symbolTag").textContent = "Batch";
    el("lotSizeHint").textContent = "";
  } else {
    selectSingleSymbol(labelText || state.selectedSymbol || "NIFTY");
  }
}

function selectSingleSymbol(sym) {
  const clean = sym.trim().toUpperCase();
  if (clean === "ALL NIFTY 50") {
    setScope("nifty50");
    return;
  }
  if (clean === "ALL F&O STOCKS") {
    setScope("all_stocks");
    return;
  }
  state.scope = "single";
  state.selectedSymbol = clean;
  el("scopeSegment").querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.value === "single");
  });
  el("symbolInput").value = clean;
  const found = state.symbols.find((s) => s.symbol === clean);
  el("symbolTag").textContent = found ? found.group : "Custom";
}

function renderSymbolMenu(query) {
  const menu = el("symbolMenu");
  const q = (query || "").trim().toUpperCase();

  let html = "";
  if (!q || "ALL NIFTY 50".includes(q) || "ALL F&O STOCKS".includes(q) || "BATCH".includes(q)) {
    html += `<div class="combo-group">Run All At Once</div>`;
    if (!q || "ALL NIFTY 50".includes(q)) {
      html += `
        <div class="combo-item" data-scope="nifty50">
          <span>ALL NIFTY 50</span>
          <span class="item-badge">Batch</span>
        </div>`;
    }
    if (!q || "ALL F&O STOCKS".includes(q)) {
      html += `
        <div class="combo-item" data-scope="all_stocks">
          <span>ALL F&amp;O STOCKS</span>
          <span class="item-badge">Batch</span>
        </div>`;
    }
  }

  const matches = state.symbols.filter((s) => s.symbol.includes(q));
  const groups = ["Index", "NIFTY 50", "F&O Stock"];
  for (const g of groups) {
    const items = matches.filter((s) => s.group === g);
    if (!items.length) continue;
    html += `<div class="combo-group">${g} (${items.length})</div>`;
    for (const item of items.slice(0, 60)) {
      const isSelected = state.scope === "single" && item.symbol === state.selectedSymbol ? "active" : "";
      html += `
        <div class="combo-item ${isSelected}" data-symbol="${item.symbol}">
          <span>${item.symbol}</span>
          <span class="item-badge">${item.group}</span>
        </div>
      `;
    }
  }

  if (!html) {
    html = `<div class="combo-group">No matching symbol in Bhavcopy</div>`;
  }
  menu.innerHTML = html;
  menu.classList.remove("hidden");
}

function bindEvents() {
  // Path Drawer
  el("togglePathBtn").addEventListener("click", () => {
    el("pathDrawer").classList.toggle("hidden");
    el("pathError").classList.add("hidden");
  });
  el("cancelPathBtn").addEventListener("click", () => {
    el("pathDrawer").classList.add("hidden");
  });
  initDownloadControls(async (meta) => {
    applyMeta(meta);
    if (meta.total_files > 0) await runBacktest();
  });
  el("pathForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pathVal = el("bhavPathInput").value.trim();
    el("pathError").classList.add("hidden");
    try {
      const res = await fetch("./api/path", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bhav_dir: pathVal }),
      });
      const data = await res.json();
      if (!res.ok || data.error) {
        el("pathError").textContent = data.error || "Unable to load folder.";
        el("pathError").classList.remove("hidden");
        return;
      }
      applyMeta(data);
      el("pathDrawer").classList.add("hidden");
      await runBacktest();
    } catch (err) {
      el("pathError").textContent = err.message;
      el("pathError").classList.remove("hidden");
    }
  });

  // Symbol Combobox
  const symInput = el("symbolInput");
  const symMenu = el("symbolMenu");

  symInput.addEventListener("focus", () => {
    symInput.select();
    renderSymbolMenu("");
  });
  symInput.addEventListener("input", () => {
    renderSymbolMenu(symInput.value);
  });
  symMenu.addEventListener("mousedown", (e) => {
    const item = e.target.closest(".combo-item");
    if (!item) return;
    e.preventDefault();
    if (item.dataset.scope) {
      setScope(item.dataset.scope);
    } else if (item.dataset.symbol) {
      selectSingleSymbol(item.dataset.symbol);
    }
    symMenu.classList.add("hidden");
    runBacktest();
  });
  document.addEventListener("click", (e) => {
    if (!el("symbolCombo").contains(e.target)) {
      symMenu.classList.add("hidden");
    }
  });

  // Entry Day / Exact Date switch
  el("entryModeSelect").addEventListener("change", () => {
    updateEntryDateVisibility();
    runBacktest();
  });
  el("exactDateSelect").addEventListener("change", () => {
    runBacktest();
  });

  // Lots Stepper
  el("lotsMinus").addEventListener("click", () => {
    const inp = el("lotsInput");
    inp.value = Math.max(1, Number(inp.value || 1) - 1);
  });
  el("lotsPlus").addEventListener("click", () => {
    const inp = el("lotsInput");
    inp.value = Math.max(1, Number(inp.value || 1) + 1);
  });

  // Scope & SL Rule pills
  el("scopeSegment").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    setScope(btn.dataset.value);
    runBacktest();
  });

  el("slModeSegment").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    el("slModeSegment").querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.slMode = btn.dataset.value;
    runBacktest();
  });

  // Batch table filter & sorting
  el("batchSearchInput").addEventListener("input", () => {
    renderBatchTable();
  });
  document.querySelectorAll("#batchTableCard th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.batchSortKey === key) {
        state.batchSortDir *= -1;
      } else {
        state.batchSortKey = key;
        state.batchSortDir = key === "symbol" ? 1 : -1;
      }
      renderBatchTable();
    });
  });

  // Run Form
  el("backtestForm").addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.scope === "single") {
      selectSingleSymbol(el("symbolInput").value);
    }
    symMenu.classList.add("hidden");
    runBacktest();
  });
}

function showError(msg) {
  const banner = el("errorBanner");
  banner.textContent = msg;
  banner.classList.remove("hidden");
}

function hideError() {
  el("errorBanner").classList.add("hidden");
}

async function runBacktest() {
  hideError();
  const btn = el("runBtn");
  btn.disabled = true;
  btn.textContent = state.scope === "single" ? "Running..." : "Running All...";

  try {
    const entryMode = el("entryModeSelect").value;
    const isExact = entryMode === "exact";

    const payload = {
      scope: state.scope,
      symbol: state.scope === "single" ? el("symbolInput").value.trim().toUpperCase() : state.scope,
      from_month: el("fromMonth").value,
      to_month: el("toMonth").value,
      entry_day: isExact ? 1 : parseInt(entryMode || "1", 10),
      entry_date: isExact ? el("exactDateSelect").value : null,
      lots: Math.max(1, parseInt(el("lotsInput").value || "1", 10)),
      sl_mult: parseFloat(el("slMultSelect").value || "0.5"),
      sl_mode: state.slMode,
    };

    const res = await fetch("./api/backtest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || data.error) {
      showError(data.error || "Backtest failed.");
      el("resultsArea").classList.add("hidden");
      return;
    }
    if (data.is_batch) {
      renderBatchResults(data);
    } else {
      renderSingleResults(data);
    }
  } catch (err) {
    showError("Request failed: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Run";
  }
}

function renderSingleResults(data) {
  const s = data.summary;
  const trades = data.trades || [];

  if (!trades.length) {
    showError(`No valid trades found for ${s.symbol} in the selected range.`);
    el("resultsArea").classList.add("hidden");
    return;
  }

  el("resultsArea").classList.remove("hidden");
  el("singleTableCard").classList.remove("hidden");
  el("batchTableCard").classList.add("hidden");
  el("lotSizeHint").textContent = `${s.lot_size} / lot · ${s.qty} qty`;

  el("kpiNetLabel").textContent = "Net P&L (After Zerodha)";
  const netEl = el("kpiNetPnl");
  netEl.textContent = formatINR(s.net_pnl, true);
  netEl.className = "kpi-value " + (s.net_pnl >= 0 ? "pos" : "neg");
  el("kpiGrossSub").textContent = `Gross P&L: ${formatINR(s.gross_pnl, true)}`;

  el("kpiWinLabel").textContent = "Win Rate & Trades";
  el("kpiWinRate").textContent = `${s.win_rate}%`;
  el("kpiTradesSub").textContent = `${s.wins}W / ${s.losses}L · ${s.sl_hits} SL hits`;

  el("kpiCharges").textContent = formatINR(s.total_charges);
  el("kpiMarginSub").textContent = `Est. Margin: ${formatINRCompact(s.est_margin)} · ROI ${s.roi_pct}%`;

  el("kpiDdLabel").textContent = "Max Drawdown";
  el("kpiDrawdown").textContent = formatINR(s.max_drawdown);
  el("kpiAvgSub").textContent = `Avg / trade: ${formatINR(s.avg_net_pnl, true)}`;

  el("chartTitle").textContent = "Cumulative Net P&L";
  const cacheTag = data.cached ? " · Cached" : "";
  el("chartMeta").textContent = `${s.symbol} · ${s.total_trades} trade${s.total_trades > 1 ? "s" : ""} · ${s.lots} lot (${s.qty} qty)${cacheTag}`;
  renderEquityChart(s.equity_curve || []);
  renderCostBreakdown(s.charges_breakdown, s.est_margin, s.roi_pct, "Est. Margin Required");

  renderTradeTable(trades);
}

function renderBatchResults(data) {
  const s = data.summary;
  state.batchStocks = data.stocks || [];
  if (!state.batchStocks.length) {
    showError("No valid stock trades found in the selected range.");
    el("resultsArea").classList.add("hidden");
    return;
  }

  el("resultsArea").classList.remove("hidden");
  el("singleTableCard").classList.add("hidden");
  el("batchTableCard").classList.remove("hidden");
  el("lotSizeHint").textContent = `${s.total_stocks} stocks`;

  el("kpiNetLabel").textContent = `Portfolio Net P&L (${s.total_stocks} Stocks)`;
  const netEl = el("kpiNetPnl");
  netEl.textContent = formatINR(s.net_pnl, true);
  netEl.className = "kpi-value " + (s.net_pnl >= 0 ? "pos" : "neg");
  el("kpiGrossSub").textContent = `Gross P&L: ${formatINR(s.gross_pnl, true)}`;

  el("kpiWinLabel").textContent = "Profitable Stocks";
  el("kpiWinRate").textContent = `${s.profitable_stocks} / ${s.total_stocks}`;
  el("kpiTradesSub").textContent = `${s.stock_win_rate}% stocks · ${s.win_rate}% trade win (${s.total_trades} trades)`;

  el("kpiCharges").textContent = formatINR(s.total_charges);
  el("kpiMarginSub").textContent = `Total Margin: ${formatINRCompact(s.est_margin)} · ROI ${s.roi_pct}%`;

  el("kpiDdLabel").textContent = "Avg Net P&L / Stock";
  el("kpiDrawdown").textContent = formatINR(s.avg_net_pnl, true);
  el("kpiAvgSub").textContent = `${s.sl_hits} total SL hits across ${s.total_trades} trades`;

  el("chartTitle").textContent = "Portfolio Cumulative P&L (By Month)";
  const cacheTag = data.cached ? " · Cached" : "";
  el("chartMeta").textContent = `${data.scope_label} · ${s.lots} lot each${cacheTag}`;
  renderEquityChart(s.equity_curve || []);
  renderCostBreakdown(s.charges_breakdown, s.est_margin, s.roi_pct, "Combined Est. Margin");

  el("batchMeta").textContent = `${s.total_stocks} stocks · Click row to expand trades`;
  renderBatchTable();
}

function renderCostBreakdown(c, margin, roiPct, marginLabel) {
  const rows = [
    ["Zerodha Brokerage (₹20/order)", c.brokerage],
    ["STT (0.15% Sell)", c.stt],
    ["NSE Exchange Txn (0.03503%)", c.exchange_txn],
    ["IPFT & SEBI Charges", (c.ipft || 0) + (c.sebi_charges || 0)],
    ["Stamp Duty (0.003% Buy)", c.stamp_duty],
    ["GST (18%)", c.gst],
  ];
  el("costBreakdownList").innerHTML =
    rows
      .map(
        ([label, val]) =>
          `<div class="cost-row"><span>${label}</span><span>${formatINR(val)}</span></div>`
      )
      .join("") +
    `<div class="cost-row total"><span>Total Charges</span><span>${formatINR(c.total)}</span></div>`;

  el("marginBox").innerHTML = `
    <span>${marginLabel}</span>
    <strong>${formatINRCompact(margin)} (${roiPct >= 0 ? "+" : ""}${roiPct}%)</strong>
  `;
}

function renderEquityChart(curve) {
  const wrap = el("equityChartWrap");
  if (!curve.length) {
    wrap.innerHTML = "";
    return;
  }

  const w = 680;
  const h = 220;
  const padL = 62;
  const padR = 16;
  const padT = 18;
  const padB = 28;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const vals = [0, ...curve.map((p) => p.cum_net_pnl)];
  let minV = Math.min(...vals);
  let maxV = Math.max(...vals);
  if (minV === maxV) {
    minV -= 100;
    maxV += 100;
  }
  const padRange = (maxV - minV) * 0.1;
  minV -= padRange;
  maxV += padRange;

  const xAt = (i) =>
    curve.length === 1 ? padL + plotW / 2 : padL + (i / (curve.length - 1)) * plotW;
  const yAt = (v) => padT + ((maxV - v) / (maxV - minV)) * plotH;

  const zeroY = yAt(0);
  const lastVal = curve[curve.length - 1].cum_net_pnl;
  const strokeColor = lastVal >= 0 ? "#059669" : "#dc2626";
  const fillColor = lastVal >= 0 ? "rgba(5, 150, 105, 0.10)" : "rgba(220, 38, 38, 0.10)";

  const pts = curve.map((p, i) => [xAt(i), yAt(p.cum_net_pnl)]);
  const linePath = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const areaPath =
    pts.length > 1
      ? `${linePath} L${pts[pts.length - 1][0].toFixed(1)},${zeroY.toFixed(1)} L${pts[0][0].toFixed(1)},${zeroY.toFixed(1)} Z`
      : "";

  const ticks = [maxV, (maxV + minV) / 2, minV];
  const gridLines = ticks
    .map((v) => {
      const y = yAt(v).toFixed(1);
      const absV = Math.abs(v);
      const lbl = absV >= 100000 ? `${(v / 100000).toFixed(1)}L` : absV >= 1000 ? `${(v / 1000).toFixed(1)}k` : v.toFixed(0);
      return `
        <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#f1f5f9" stroke-width="1" />
        <text x="${padL - 8}" y="${Number(y) + 4}" text-anchor="end" fill="#9ca3af" font-size="10.5">₹${lbl}</text>
      `;
    })
    .join("");

  const dots = pts
    .map(
      ([x, y], i) =>
        `<circle class="chart-dot" data-idx="${i}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="${strokeColor}" stroke="#fff" stroke-width="1.5" />`
    )
    .join("");

  const firstDate = curve[0].date;
  const lastDate = curve[curve.length - 1].date;

  wrap.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}" width="100%" height="100%" preserveAspectRatio="none">
      ${gridLines}
      <line x1="${padL}" y1="${zeroY.toFixed(1)}" x2="${w - padR}" y2="${zeroY.toFixed(1)}" stroke="#cbd5e1" stroke-dasharray="3 3" stroke-width="1" />
      ${areaPath ? `<path d="${areaPath}" fill="${fillColor}" />` : ""}
      ${pts.length > 1 ? `<path d="${linePath}" fill="none" stroke="${strokeColor}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />` : ""}
      ${dots}
      <text x="${padL}" y="${h - 6}" fill="#9ca3af" font-size="10.5">${firstDate}</text>
      <text x="${w - padR}" y="${h - 6}" text-anchor="end" fill="#9ca3af" font-size="10.5">${lastDate}</text>
    </svg>
    <div class="chart-tooltip hidden" id="chartTooltip"></div>
  `;

  const tooltip = el("chartTooltip");
  wrap.querySelectorAll(".chart-dot").forEach((dot) => {
    dot.addEventListener("mouseenter", () => {
      const p = curve[Number(dot.dataset.idx)];
      const rect = wrap.getBoundingClientRect();
      const dotRect = dot.getBoundingClientRect();
      tooltip.style.left = `${dotRect.left - rect.left + dotRect.width / 2}px`;
      tooltip.style.top = `${dotRect.top - rect.top}px`;
      tooltip.innerHTML = `
        <strong>${p.date}</strong> · ${p.atm_strike}<br/>
        P&amp;L: ${formatINR(p.net_pnl, true)} · Cum: ${formatINR(p.cum_net_pnl, true)}
      `;
      tooltip.classList.remove("hidden");
    });
    dot.addEventListener("mouseleave", () => {
      tooltip.classList.add("hidden");
    });
  });
}

function renderTradeTable(trades) {
  const tbody = el("tradeTableBody");
  tbody.innerHTML = trades
    .map((t, idx) => {
      const dateStr = t.entry_date === t.exit_date ? t.entry_date : `${t.entry_date} → ${t.exit_date}`;
      const netCls = t.net_pnl >= 0 ? "pos" : "neg";
      const grossCls = t.gross_pnl >= 0 ? "pos" : "neg";
      const statusCls = t.sl_hit ? "status-sl" : "status-ok";
      const slDisplay =
        state.slMode === "combined"
          ? `Comb ${t.combined_sl}`
          : `${t.x_leg} ${t.x_sl}`;

      return `
        <tr class="trade-row" data-idx="${idx}">
          <td>${dateStr}</td>
          <td>${t.expiry}</td>
          <td class="num">${t.atm_strike}</td>
          <td class="num">${t.ce_entry.toFixed(1)} / ${t.pe_entry.toFixed(1)}</td>
          <td class="num">${slDisplay}</td>
          <td class="num">${t.ce_exit.toFixed(1)} / ${t.pe_exit.toFixed(1)}</td>
          <td class="num ${grossCls}">${formatINR(t.gross_pnl, true)}</td>
          <td class="num">${formatINR(t.charges.total)}</td>
          <td class="num ${netCls}"><strong>${formatINR(t.net_pnl, true)}</strong></td>
          <td><span class="status-pill ${statusCls}">${t.exit_reason}</span></td>
        </tr>
        <tr class="detail-row hidden" id="detail-${idx}">
          <td colspan="10">
            <div class="detail-grid">
              <span><strong>Spot Entry → Exit:</strong> ${t.spot_entry} → ${t.spot_exit}</span>
              <span><strong>Leg Exits:</strong> CE ${t.ce_exit_date} (${t.ce_sl_hit ? "SL" : "Hold"}) | PE ${t.pe_exit_date} (${t.pe_sl_hit ? "SL" : "Hold"})</span>
              <span><strong>Higher Leg (X):</strong> ${t.x_leg} @ ${t.x_entry} (SL ${t.x_sl})</span>
              <span><strong>Lower Leg (Y):</strong> ${t.y_leg} @ ${t.y_entry} (SL ${t.y_sl}, offset ${t.sl_offset})</span>
              <span><strong>Qty:</strong> ${t.lots} × ${t.lot_size} = ${t.qty}</span>
              <span><strong>Brokerage:</strong> ₹${t.charges.brokerage.toFixed(2)} | <strong>STT:</strong> ₹${t.charges.stt.toFixed(2)} | <strong>Exchange+GST:</strong> ₹${(t.charges.exchange_txn + t.charges.gst + t.charges.ipft + t.charges.sebi_charges + t.charges.stamp_duty).toFixed(2)}</span>
              <span><strong>Est. Margin:</strong> ${formatINRCompact(t.est_margin)}</span>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".trade-row").forEach((row) => {
    row.addEventListener("click", () => {
      const detail = el(`detail-${row.dataset.idx}`);
      if (detail) detail.classList.toggle("hidden");
    });
  });
}

function renderBatchTable() {
  const q = (el("batchSearchInput").value || "").trim().toUpperCase();
  const key = state.batchSortKey;
  const dir = state.batchSortDir;

  const rows = state.batchStocks
    .filter((r) => !q || r.symbol.includes(q))
    .slice()
    .sort((a, b) => {
      if (key === "symbol") return dir * a.symbol.localeCompare(b.symbol);
      return dir * ((a[key] || 0) - (b[key] || 0));
    });

  const tbody = el("batchTableBody");
  tbody.innerHTML = rows
    .map((r, idx) => {
      const netCls = r.net_pnl >= 0 ? "pos" : "neg";
      const grossCls = r.gross_pnl >= 0 ? "pos" : "neg";
      const subTrades = (r.trades || [])
        .map((t) => {
          const tCls = t.net_pnl >= 0 ? "pos" : "neg";
          return `
            <div class="sub-trade-item">
              <span><strong>${t.entry_date} → ${t.exit_date}</strong> (Exp ${t.expiry})</span>
              <span>ATM ${t.atm_strike} · CE ${t.ce_entry}→${t.ce_exit} | PE ${t.pe_entry}→${t.pe_exit}</span>
              <span>SL: ${t.x_leg} ${t.x_sl} / ${t.y_leg} ${t.y_sl}</span>
              <span class="${tCls}"><strong>${formatINR(t.net_pnl, true)}</strong> (${t.exit_reason})</span>
            </div>
          `;
        })
        .join("");

      return `
        <tr class="trade-row" data-bidx="${idx}">
          <td><strong>${r.symbol}</strong></td>
          <td>${r.group}</td>
          <td class="num">${r.lot_size}</td>
          <td class="num">${r.total_trades}</td>
          <td class="num">${r.wins}</td>
          <td class="num">${r.sl_hits}</td>
          <td class="num ${grossCls}">${formatINR(r.gross_pnl, true)}</td>
          <td class="num">${formatINR(r.total_charges)}</td>
          <td class="num ${netCls}"><strong>${formatINR(r.net_pnl, true)}</strong></td>
          <td class="num ${netCls}">${r.roi_pct}%</td>
        </tr>
        <tr class="detail-row hidden" id="bdetail-${idx}">
          <td colspan="10">
            <div class="sub-trades-list">
              ${subTrades}
              <div>
                <button type="button" class="mini-link open-single-btn" data-sym="${r.symbol}">Open ${r.symbol} Full View</button>
              </div>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".trade-row").forEach((row) => {
    row.addEventListener("click", () => {
      const detail = el(`bdetail-${row.dataset.bidx}`);
      if (detail) detail.classList.toggle("hidden");
    });
  });
  tbody.querySelectorAll(".open-single-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      selectSingleSymbol(btn.dataset.sym);
      runBacktest();
    });
  });
}

function _fmtIsoDate(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function _applyDlPreset(days) {
  const end = new Date();
  const start = new Date(end);
  if (days === "ytd") {
    start.setMonth(0, 1);
  } else {
    start.setDate(start.getDate() - Number(days || 30));
  }
  el("dlStartDate").value = _fmtIsoDate(start);
  el("dlEndDate").value = _fmtIsoDate(end);
}

function initDownloadControls(onMetaReady) {
  if (!el("dlStartDate").value || !el("dlEndDate").value) _applyDlPreset(30);
  document.querySelectorAll(".dl-preset").forEach((btn) => {
    btn.addEventListener("click", () => _applyDlPreset(btn.dataset.days));
  });
  el("downloadForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = el("downloadBhavBtn");
    const prog = el("dlProgressWrap");
    const statusEl = el("dlStatus");
    el("pathError").classList.add("hidden");
    statusEl.classList.add("hidden");
    prog.classList.remove("hidden");
    el("dlProgressFill").style.width = "5%";
    el("dlProgressPct").textContent = "5%";
    el("dlProgressText").textContent = "Starting download...";
    btn.disabled = true;
    try {
      const startRes = await fetch("./api/download_bhavcopy_start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          bhav_dir: el("bhavPathInput").value.trim(),
          start_date: el("dlStartDate").value,
          end_date: el("dlEndDate").value,
        }),
      });
      let job = await startRes.json();
      if (!startRes.ok || job.error) throw new Error(job.error || "Failed to start download");
      while (job.status === "running") {
        const pct = Math.max(0, Math.min(100, Math.round(Number(job.pct || 0))));
        el("dlProgressFill").style.width = `${pct}%`;
        el("dlProgressPct").textContent = `${pct}%`;
        el("dlProgressText").textContent = job.message || "Downloading...";
        await new Promise((r) => setTimeout(r, 300));
        const stRes = await fetch(`./api/download_bhavcopy_status?job_id=${encodeURIComponent(job.job_id)}`);
        job = await stRes.json();
        if (!stRes.ok || job.status === "error" || job.error) {
          throw new Error(job.error || "Download failed");
        }
      }
      const res = job.result || {};
      if (res.meta) await onMetaReady(res.meta);
      const summary = (res.download && res.download.summary) || "Download complete.";
      statusEl.textContent = summary;
      statusEl.classList.remove("hidden");
    } catch (err) {
      el("pathError").textContent = err.message;
      el("pathError").classList.remove("hidden");
    } finally {
      prog.classList.add("hidden");
      btn.disabled = false;
    }
  });
}

init();
