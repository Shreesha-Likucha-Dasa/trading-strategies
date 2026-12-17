"use strict";

const state = {
  meta: null,
  symbols: [],
  tradingDates: [],
  presets: [],
  side: "short",
  scope: "nifty50",
  selectedSymbol: "NIFTY",
  batchStocks: [],
  batchSortKey: "net_pnl",
  batchSortDir: -1,
};

const el = (id) => document.getElementById(id);

function formatINR(val, withSign = false) {
  const num = Number(val || 0);
  const abs = Math.abs(num);
  const formatted = abs.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (num < 0) return `-₹${formatted}`;
  if (withSign && num > 0) return `+₹${formatted}`;
  return `₹${formatted}`;
}

function formatINRInt(val) {
  const num = Math.round(Number(val || 0));
  const formatted = Math.abs(num).toLocaleString("en-IN");
  return num < 0 ? `-₹${formatted}` : `₹${formatted}`;
}

function formatINRCompact(val) {
  const num = Number(val || 0);
  const abs = Math.abs(num);
  if (abs >= 100000) return `${num < 0 ? "-" : ""}₹${(abs / 100000).toFixed(2)} L`;
  return formatINR(num);
}

async function init() {
  bindEvents();
  try {
    const res = await fetch("./api/meta");
    const meta = await res.json();
    applyMeta(meta);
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
  state.presets = meta.presets || [];
  state.showIvDetails = Boolean(meta.show_iv_details);
  document.querySelectorAll(".iv-col").forEach((col) => {
    col.classList.toggle("hidden", !state.showIvDetails);
  });

  const folderShort = meta.bhav_dir.split("/").slice(-2).join("/");
  const rangeText = meta.months.length
    ? `${meta.months[0].label} – ${meta.months[meta.months.length - 1].label}`
    : "No data";
  el("sourceSummary").textContent = `${folderShort} · ${meta.total_files} days · ${rangeText}`;
  el("bhavPathInput").value = meta.bhav_dir;

  // Months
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

  // Presets
  const presetSel = el("presetSelect");
  presetSel.innerHTML = "";
  for (const p of state.presets) {
    presetSel.add(new Option(p.label, p.id));
  }
  presetSel.value = "long_phoenix_6";

  // Day of month & Exact date
  const daySel = el("entryDaySelect");
  daySel.innerHTML = "";
  daySel.add(new Option("1st Trading Day", "1"));
  for (let d = 2; d <= 25; d++) daySel.add(new Option(`Day ${d}`, String(d)));

  const exactSel = el("exactDateSelect");
  exactSel.innerHTML = "";
  for (const dt of state.tradingDates) exactSel.add(new Option(dt, dt));

  // SL dropdown
  const slSel = el("slMultSelect");
  slSel.innerHTML = "";
  for (const opt of meta.sl_multipliers || []) {
    slSel.add(new Option(opt.label, String(opt.value)));
  }

  applyPresetValues("long_phoenix_6");
  setScope(state.scope);
}

function applyPresetValues(presetId) {
  const p = state.presets.find((x) => x.id === presetId);
  if (!p || p.id === "custom") return;

  setSide(p.side || "short");
  el("entryTimingSelect").value = p.entry_timing;
  el("dteInput").value = String(p.dte_target);
  el("entryDaySelect").value = String(p.entry_day);
  el("otmStepsSelect").value = String(p.otm_steps);
  el("wingStepsSelect").value = String(p.wing_steps);
  el("slMultSelect").value = String(p.sl_mult);
  el("profitTargetSelect").value = String(p.profit_target_pct);
  el("useSlSelect").value = p.use_sl ? "1" : "0";
  el("moveToCostSelect").value = p.move_to_cost ? "1" : "0";
  el("exitBeforeDteInput").value = String(p.exit_before_dte || 0);
  el("mfeLockTrigSelect").value = String(p.mfe_lock_trig || 0);
  el("mfeLockFloorSelect").value = String(p.mfe_lock_floor != null ? p.mfe_lock_floor : 2);
  el("combSlPctSelect").value = String(p.comb_sl_pct || 0);
  el("slRecoveryRoundsSelect").value = String(p.sl_recovery_rounds || 0);
  el("recTrendThreshSelect").value = String(p.rec_trend_thresh != null ? p.rec_trend_thresh : 2.5);
  el("recCapSelect").value = String(p.rec_r2_cap != null ? p.rec_r2_cap : 4);
  syncTimingVisibility();
  updateExitBeforeHint();
  updateActiveNote();
}

function getExitBeforeDte() {
  return Math.max(0, parseInt(el("exitBeforeDteInput").value || "0", 10) || 0);
}

function updateExitBeforeHint() {
  const hint = el("exitBeforeDteHint");
  if (!hint) return;
  const exDte = getExitBeforeDte();
  hint.textContent = exDte > 0 ? `${exDte}-DTE Early` : "Hold Till Expiry";
}

function setSide(side) {
  state.side = side === "long" ? "long" : "short";
  el("sideSegment").querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.value === state.side);
  });
  const yesOpt = el("useSlYesOpt");
  if (yesOpt) {
    yesOpt.textContent = state.side === "long" ? "Yes (X − k·Y)" : "Yes (X + k·Y)";
  }
  updateActiveNote();
}

function syncTimingVisibility() {
  const t = el("entryTimingSelect").value;
  el("dteField").classList.toggle("hidden", t !== "dte");
  el("entryDayField").classList.toggle("hidden", t !== "day_of_month");
  el("exactDateField").classList.toggle("hidden", t !== "exact_date");
  el("fromMonth").disabled = t === "exact_date";
  el("toMonth").disabled = t === "exact_date";
}

function updateActiveNote() {
  const sideTxt = state.side === "long" ? "Long" : "Short";
  const timing = el("entryTimingSelect").value;
  const timingTxt = timing === "dte"
    ? `${el("dteInput").value} DTE`
    : (timing === "exact_date" ? el("exactDateSelect").value : `Day ${el("entryDaySelect").value}`);
  const otm = Number(el("otmStepsSelect").value);
  const wing = state.side === "short" ? Number(el("wingStepsSelect").value) : 0;
  const strikeTxt = otm === 0 ? "ATM" : `OTM+${otm}`;
  const wingTxt = wing > 0 ? ` · Wing±${wing}` : "";
  const slOp = state.side === "long" ? "−" : "+";
  const slTxt = el("useSlSelect").value === "1" ? ` · SL X${slOp}${el("slMultSelect").value}Y` : " · No SL";
  const pt = Number(el("profitTargetSelect").value);
  const ptTxt = pt > 0 ? ` · PT ${pt}%` : "";
  const exDte = getExitBeforeDte();
  const exTxt = exDte > 0 ? ` · Exit ${exDte}-DTE` : "";
  const mfeTrig = Number(el("mfeLockTrigSelect").value || 0);
  const mfeTxt = state.side === "long" && mfeTrig > 0 ? ` · MFE ${mfeTrig}%→+${el("mfeLockFloorSelect").value}%` : "";
  const recRnd = Number(el("slRecoveryRoundsSelect").value || 0);
  const recTxt = state.side === "long" && recRnd > 0 ? ` · Phoenix-${recRnd}R (Cap ${el("recCapSelect").value}×)` : "";
  el("activeSummaryNote").textContent = `${sideTxt} · ${timingTxt} · ${strikeTxt}${wingTxt}${slTxt}${ptTxt}${exTxt}${mfeTxt}${recTxt}`;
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
  if (clean === "ALL NIFTY 50") return setScope("nifty50");
  if (clean === "ALL F&O STOCKS") return setScope("all_stocks");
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

  if (!q || "ALL NIFTY 50".includes(q) || "ALL F&O STOCKS".includes(q)) {
    html += `<div class="combo-group">Run All At Once</div>`;
    if (!q || "ALL NIFTY 50".includes(q)) {
      html += `<div class="combo-item" data-scope="nifty50"><span>ALL NIFTY 50</span><span class="item-badge">Batch</span></div>`;
    }
    if (!q || "ALL F&O STOCKS".includes(q)) {
      html += `<div class="combo-item" data-scope="all_stocks"><span>ALL F&amp;O STOCKS</span><span class="item-badge">Batch</span></div>`;
    }
  }

  const matches = state.symbols.filter((s) => s.symbol.includes(q));
  for (const g of ["Index", "NIFTY 50", "F&O Stock"]) {
    const items = matches.filter((s) => s.group === g);
    if (!items.length) continue;
    html += `<div class="combo-group">${g} (${items.length})</div>`;
    for (const item of items.slice(0, 60)) {
      const act = state.scope === "single" && item.symbol === state.selectedSymbol ? "active" : "";
      html += `<div class="combo-item ${act}" data-symbol="${item.symbol}"><span>${item.symbol}</span><span class="item-badge">${item.group}</span></div>`;
    }
  }
  menu.innerHTML = html || `<div class="combo-group">No matching symbol</div>`;
  menu.classList.remove("hidden");
}

function bindEvents() {
  el("togglePathBtn").addEventListener("click", () => {
    el("pathDrawer").classList.toggle("hidden");
    el("pathError").classList.add("hidden");
  });
  el("cancelPathBtn").addEventListener("click", () => el("pathDrawer").classList.add("hidden"));
  initDownloadControls(applyMeta);
  el("pathForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pathVal = el("bhavPathInput").value.trim();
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
    } catch (err) {
      el("pathError").textContent = err.message;
      el("pathError").classList.remove("hidden");
    }
  });

  el("toggleToppingsBtn").addEventListener("click", () => {
    el("toppingsDrawer").classList.toggle("hidden");
  });

  el("presetSelect").addEventListener("change", (e) => {
    const id = e.target.value;
    if (id === "custom") {
      el("toppingsDrawer").classList.remove("hidden");
    } else {
      applyPresetValues(id);
    }
  });

  ["entryTimingSelect", "dteInput", "entryDaySelect", "exactDateSelect", "otmStepsSelect", "wingStepsSelect", "slMultSelect", "profitTargetSelect", "useSlSelect", "moveToCostSelect", "exitBeforeDteInput", "mfeLockTrigSelect", "mfeLockFloorSelect", "combSlPctSelect", "slRecoveryRoundsSelect", "recTrendThreshSelect", "recCapSelect"].forEach((id) => {
    el(id).addEventListener("change", () => {
      if (id === "exitBeforeDteInput") {
        el("exitBeforeDteInput").value = String(getExitBeforeDte());
        updateExitBeforeHint();
      }
      el("presetSelect").value = "custom";
      syncTimingVisibility();
      updateActiveNote();
    });
  });

  el("exitBeforeDteInput").addEventListener("input", () => {
    el("presetSelect").value = "custom";
    updateExitBeforeHint();
    updateActiveNote();
  });

  const symInput = el("symbolInput");
  const symMenu = el("symbolMenu");
  symInput.addEventListener("focus", () => { symInput.select(); renderSymbolMenu(""); });
  symInput.addEventListener("input", () => renderSymbolMenu(symInput.value));
  symMenu.addEventListener("mousedown", (e) => {
    const item = e.target.closest(".combo-item");
    if (!item) return;
    e.preventDefault();
    if (item.dataset.scope) setScope(item.dataset.scope);
    else if (item.dataset.symbol) selectSingleSymbol(item.dataset.symbol);
    symMenu.classList.add("hidden");
  });
  document.addEventListener("click", (e) => {
    if (!el("symbolCombo").contains(e.target)) symMenu.classList.add("hidden");
  });

  el("lotsMinus").addEventListener("click", () => { el("lotsInput").value = Math.max(1, Number(el("lotsInput").value || 1) - 1); });
  el("lotsPlus").addEventListener("click", () => { el("lotsInput").value = Math.max(1, Number(el("lotsInput").value || 1) + 1); });

  el("sideSegment").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    el("presetSelect").value = "custom";
    setSide(btn.dataset.value);
  });

  el("scopeSegment").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    setScope(btn.dataset.value);
  });

  el("batchSearchInput").addEventListener("input", () => renderBatchTable());
  document.querySelectorAll("#batchTableCard th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.batchSortKey === key) state.batchSortDir *= -1;
      else { state.batchSortKey = key; state.batchSortDir = key === "symbol" ? 1 : -1; }
      renderBatchTable();
    });
  });

  el("backtestForm").addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.scope === "single") selectSingleSymbol(el("symbolInput").value);
    symMenu.classList.add("hidden");
    runBacktest();
  });
}

function showError(msg) { el("errorBanner").textContent = msg; el("errorBanner").classList.remove("hidden"); }
function hideError() { el("errorBanner").classList.add("hidden"); }

function updateProgressUI(pct, msg) {
  const clamped = Math.max(0, Math.min(100, Math.round(Number(pct || 0))));
  const pending = 100 - clamped;
  el("progressCard").classList.remove("hidden");
  el("progressTitle").textContent = state.scope === "single" ? `Running ${state.selectedSymbol}...` : "Running Batch Backtest...";
  el("progressPct").textContent = `${clamped}% complete · ${pending}% pending`;
  el("progressFill").style.width = `${clamped}%`;
  el("progressSub").textContent = msg || "Processing...";
  el("runBtn").textContent = `${clamped}%`;
}

async function runBacktest() {
  hideError();
  updateActiveNote();
  const btn = el("runBtn");
  btn.disabled = true;
  btn.textContent = "0%";
  updateProgressUI(0, "Starting...");

  try {
    const timing = el("entryTimingSelect").value;
    const payload = {
      side: state.side,
      scope: state.scope,
      symbol: state.scope === "single" ? el("symbolInput").value.trim().toUpperCase() : state.scope,
      from_month: el("fromMonth").value,
      to_month: el("toMonth").value,
      lots: Math.max(1, parseInt(el("lotsInput").value || "1", 10)),
      entry_timing: timing,
      dte_target: parseInt(el("dteInput").value || "7", 10),
      entry_day: parseInt(el("entryDaySelect").value || "1", 10),
      entry_date: timing === "exact_date" ? el("exactDateSelect").value : null,
      otm_steps: parseInt(el("otmStepsSelect").value || "0", 10),
      wing_steps: parseInt(el("wingStepsSelect").value || "0", 10),
      sl_mult: parseFloat(el("slMultSelect").value || "0.75"),
      use_sl: el("useSlSelect").value === "1",
      sl_mode: "per_leg",
      profit_target_pct: parseFloat(el("profitTargetSelect").value || "0"),
      move_to_cost: el("moveToCostSelect").value === "1",
      exit_before_dte: getExitBeforeDte(),
      mfe_lock_trig: parseFloat(el("mfeLockTrigSelect").value || "0"),
      mfe_lock_floor: parseFloat(el("mfeLockFloorSelect").value || "2"),
      comb_sl_pct: parseFloat(el("combSlPctSelect").value || "0"),
      sl_recovery_rounds: parseInt(el("slRecoveryRoundsSelect").value || "0", 10),
      rec_trend_thresh: parseFloat(el("recTrendThreshSelect").value || "2.5"),
      rec_r1_cap: Math.min(3, parseInt(el("recCapSelect").value || "4", 10)),
      rec_r2_cap: parseInt(el("recCapSelect").value || "4", 10),
    };

    const startRes = await fetch("./api/backtest_start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    let job = await startRes.json();
    if (!startRes.ok || job.status === "error" || job.error) {
      showError(job.error || "Backtest failed.");
      el("resultsArea").classList.add("hidden");
      return;
    }

    while (job.status === "running") {
      updateProgressUI(job.pct, job.message);
      await new Promise((r) => setTimeout(r, 200));
      const stRes = await fetch(`./api/backtest_status?job_id=${encodeURIComponent(job.job_id)}`);
      job = await stRes.json();
      if (!stRes.ok || job.status === "error" || job.error) {
        showError(job.error || "Backtest failed.");
        el("resultsArea").classList.add("hidden");
        return;
      }
    }

    updateProgressUI(100, "Complete");
    const data = job.result || job;
    if (data.error) {
      showError(data.error);
      el("resultsArea").classList.add("hidden");
      return;
    }
    if (data.is_batch) renderBatchResults(data);
    else renderSingleResults(data);
  } catch (err) {
    showError("Request failed: " + err.message);
  } finally {
    el("progressCard").classList.add("hidden");
    btn.disabled = false;
    btn.textContent = "Run";
  }
}

function renderSingleResults(data) {
  const s = data.summary;
  const trades = data.trades || [];
  if (!trades.length) {
    showError(`No valid trades found for ${s.symbol}.`);
    el("resultsArea").classList.add("hidden");
    return;
  }

  el("idleHint").classList.add("hidden");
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

  const cacheTag = data.cached ? " · Cached" : "";
  el("chartTitle").textContent = "Cumulative Net P&L";
  el("chartMeta").textContent = `${s.symbol} · ${s.total_trades} trades · ${s.lots} lot (${s.qty} qty)${cacheTag}`;
  renderEquityChart(s.equity_curve || []);
  renderCostBreakdown(s.charges_breakdown, s.est_margin, s.roi_pct, "Est. Margin Required");
  renderTradeTable(trades);
}

function renderBatchResults(data) {
  const s = data.summary;
  state.batchStocks = data.stocks || [];
  if (!state.batchStocks.length) {
    showError("No valid stock trades found.");
    el("resultsArea").classList.add("hidden");
    return;
  }

  el("idleHint").classList.add("hidden");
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
  el("kpiWinRate").textContent = `${s.profitable_stocks} / ${s.total_stocks} (${s.stock_win_rate}%)`;
  el("kpiTradesSub").textContent = `${s.win_rate}% trade win (${s.total_trades} trades)`;

  el("kpiCharges").textContent = formatINR(s.total_charges);
  el("kpiMarginSub").textContent = `Total Margin: ${formatINRCompact(s.est_margin)} · ROI ${s.roi_pct}%`;

  el("kpiDdLabel").textContent = "Avg Net P&L / Stock";
  el("kpiDrawdown").textContent = formatINR(s.avg_net_pnl, true);
  el("kpiAvgSub").textContent = `${s.sl_hits} total SL hits across ${s.total_trades} trades`;

  const cacheTag = data.cached ? " · Cached" : "";
  el("chartTitle").textContent = "Portfolio Cumulative P&L (By Month)";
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
    rows.map(([l, v]) => `<div class="cost-row"><span>${l}</span><span>${formatINR(v)}</span></div>`).join("") +
    `<div class="cost-row total"><span>Total Charges</span><span>${formatINR(c.total)}</span></div>`;
  el("marginBox").innerHTML = `<span>${marginLabel}</span><strong>${formatINRCompact(margin)} (${roiPct >= 0 ? "+" : ""}${roiPct}%)</strong>`;
}

function renderEquityChart(curve) {
  const wrap = el("equityChartWrap");
  if (!curve.length) { wrap.innerHTML = ""; return; }
  const w = 680, h = 220, padL = 62, padR = 16, padT = 18, padB = 28;
  const plotW = w - padL - padR, plotH = h - padT - padB;
  const vals = [0, ...curve.map((p) => p.cum_net_pnl)];
  let minV = Math.min(...vals), maxV = Math.max(...vals);
  if (minV === maxV) { minV -= 100; maxV += 100; }
  const padRge = (maxV - minV) * 0.1;
  minV -= padRge; maxV += padRge;

  const xAt = (i) => (curve.length === 1 ? padL + plotW / 2 : padL + (i / (curve.length - 1)) * plotW);
  const yAt = (v) => padT + ((maxV - v) / (maxV - minV)) * plotH;
  const zeroY = yAt(0);
  const lastVal = curve[curve.length - 1].cum_net_pnl;
  const stroke = lastVal >= 0 ? "#059669" : "#dc2626";
  const fill = lastVal >= 0 ? "rgba(5, 150, 105, 0.10)" : "rgba(220, 38, 38, 0.10)";
  const pts = curve.map((p, i) => [xAt(i), yAt(p.cum_net_pnl)]);
  const line = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const area = pts.length > 1 ? `${line} L${pts[pts.length - 1][0].toFixed(1)},${zeroY.toFixed(1)} L${pts[0][0].toFixed(1)},${zeroY.toFixed(1)} Z` : "";

  const grid = [maxV, (maxV + minV) / 2, minV].map((v) => {
    const y = yAt(v).toFixed(1);
    const av = Math.abs(v);
    const lbl = av >= 100000 ? `${(v / 100000).toFixed(1)}L` : av >= 1000 ? `${(v / 1000).toFixed(1)}k` : v.toFixed(0);
    return `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#f1f5f9" stroke-width="1" /><text x="${padL - 8}" y="${Number(y) + 4}" text-anchor="end" fill="#9ca3af" font-size="10.5">₹${lbl}</text>`;
  }).join("");

  const dots = pts.map(([x, y], i) => `<circle class="chart-dot" data-idx="${i}" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="4.5" fill="${stroke}" stroke="#fff" stroke-width="1.5" />`).join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 ${w} ${h}" width="100%" height="100%" preserveAspectRatio="none">
      ${grid}
      <line x1="${padL}" y1="${zeroY.toFixed(1)}" x2="${w - padR}" y2="${zeroY.toFixed(1)}" stroke="#cbd5e1" stroke-dasharray="3 3" stroke-width="1" />
      ${area ? `<path d="${area}" fill="${fill}" />` : ""}
      ${pts.length > 1 ? `<path d="${line}" fill="none" stroke="${stroke}" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />` : ""}
      ${dots}
      <text x="${padL}" y="${h - 6}" fill="#9ca3af" font-size="10.5">${curve[0].date}</text>
      <text x="${w - padR}" y="${h - 6}" text-anchor="end" fill="#9ca3af" font-size="10.5">${curve[curve.length - 1].date}</text>
    </svg>
    <div class="chart-tooltip hidden" id="chartTooltip"></div>
  `;

  const tip = el("chartTooltip");
  wrap.querySelectorAll(".chart-dot").forEach((dot) => {
    dot.addEventListener("mouseenter", () => {
      const p = curve[Number(dot.dataset.idx)];
      const rect = wrap.getBoundingClientRect();
      const dr = dot.getBoundingClientRect();
      tip.style.left = `${dr.left - rect.left + dr.width / 2}px`;
      tip.style.top = `${dr.top - rect.top}px`;
      tip.innerHTML = `<strong>${p.date}</strong> · ${p.atm_strike}<br/>P&amp;L: ${formatINR(p.net_pnl, true)} · Cum: ${formatINR(p.cum_net_pnl, true)}`;
      tip.classList.remove("hidden");
    });
    dot.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  });
}

function renderTradeTable(trades) {
  const tbody = el("tradeTableBody");
  tbody.innerHTML = trades.map((t, idx) => {
    const dateStr = t.entry_date === t.exit_date ? t.entry_date : `${t.entry_date} → ${t.exit_date}`;
    const netCls = t.net_pnl >= 0 ? "pos" : "neg";
    const grossCls = t.gross_pnl >= 0 ? "pos" : "neg";
    const statusCls = t.sl_hit ? "status-sl" : "status-ok";
    const strikeLabel = t.ce_strike === t.pe_strike ? `${t.atm_strike}` : `${t.pe_strike}/${t.ce_strike}`;
    const wingNote = t.wing_ce_strike ? `<span><strong>Wings:</strong> PE ${t.wing_pe_strike} / CE ${t.wing_ce_strike}</span>` : "";
    const ivText = t.iv != null ? `${t.iv}%` : "—";
    const ivpText = t.ivp != null ? `P${Math.round(t.ivp)}` : "—";
    const trendVal = t.trend_10d != null ? `${t.trend_10d >= 0 ? "+" : ""}${t.trend_10d}%` : "—";
    const trendCls = t.trend_10d == null ? "" : (t.trend_10d >= 0 ? "pos" : "neg");
    const slArrow = t.side === "long" ? "↓" : "↑";
    const slFormula = t.side === "long" ? "X − k·Y" : "X + k·Y";
    const capLabel = t.side === "long" ? "Debit Paid" : "Est. Margin";

    const ivCells = state.showIvDetails
      ? `<td class="num" title="Entry IV: ${ivText} | 1Y IV Percentile: ${t.ivp != null ? t.ivp + '%' : 'N/A'}">${ivText} / <strong>${ivpText}</strong></td>
        <td class="num ${trendCls}" title="10-day Spot Trend before entry">${trendVal}</td>`
      : "";
    const ivDetail = state.showIvDetails
      ? `<span><strong>Vol &amp; Trend:</strong> IV ${ivText} | IVP ${t.ivp != null ? t.ivp + "%" : "—"} | HV20 ${t.hv20 != null ? t.hv20 + "%" : "—"} | IV/HV ${t.iv_hv != null ? t.iv_hv : "—"} | 10D ${trendVal}</span>`
      : "";
    const colSpanSingle = state.showIvDetails ? 12 : 10;

    return `
      <tr class="trade-row" data-idx="${idx}">
        <td>${dateStr}</td>
        <td>${t.expiry}</td>
        <td class="num">${strikeLabel}</td>
        ${ivCells}
        <td class="num">${t.ce_entry.toFixed(1)} / ${t.pe_entry.toFixed(1)}</td>
        <td class="num" title="${slFormula}">${t.x_leg} ${slArrow} ${t.x_sl}</td>
        <td class="num">${t.ce_exit.toFixed(1)} / ${t.pe_exit.toFixed(1)}</td>
        <td class="num ${grossCls}">${formatINR(t.gross_pnl, true)}</td>
        <td class="num">${formatINR(t.charges.total)}</td>
        <td class="num ${netCls}"><strong>${formatINR(t.net_pnl, true)}</strong></td>
        <td><span class="status-pill ${statusCls}">${t.exit_reason}</span></td>
      </tr>
      <tr class="detail-row hidden" id="detail-${idx}">
        <td colspan="${colSpanSingle}">
          <div class="detail-grid">
            <span><strong>Spot:</strong> ${t.spot_entry} → ${t.spot_exit}</span>
            ${ivDetail}
            <span><strong>Leg Exits:</strong> CE ${t.ce_exit_date} (${t.ce_sl_hit ? "SL" : "Hold"}) | PE ${t.pe_exit_date} (${t.pe_sl_hit ? "SL" : "Hold"})</span>
            ${wingNote}
            <span><strong>SL (${slFormula}):</strong> ${t.x_leg} @ ${t.x_entry} (SL ${t.x_sl}) | ${t.y_leg} @ ${t.y_entry} (SL ${t.y_sl})</span>
            <span><strong>Qty:</strong> ${t.lots} × ${t.lot_size} = ${t.qty}</span>
            <span><strong>${capLabel}:</strong> ${formatINRCompact(t.est_margin)}</span>
            ${t.rec_rounds_used ? `<span><strong>Long / Recovery Split:</strong> Long ${formatINR(t.long_net_pnl, true)} | Phoenix ${formatINR(t.rec_net_pnl, true)} (${t.rec_rounds_used}R, max ${t.rec_max_mult}×)</span>` : ""}
            ${(t.rec_details && t.rec_details.length) ? `<div class="rec-rounds-box"><strong>Phoenix Recovery Rounds:</strong>${t.rec_details.map((r) => `<div class="rec-round-line"><span>R${r.round}: ${r.entry_date} → ${r.exit_date} (Exp ${r.expiry}) · ${r.mult}× ${r.structure} (${r.strikes})</span><span class="${r.net_pnl >= 0 ? "pos" : "neg"}"><strong>${formatINR(r.net_pnl, true)}</strong> (${r.reason})</span></div>`).join("")}</div>` : ""}
          </div>
        </td>
      </tr>
    `;
  }).join("");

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
      const va = a[key] == null ? -999999 : a[key];
      const vb = b[key] == null ? -999999 : b[key];
      return dir * (va - vb);
    });

  const tbody = el("batchTableBody");
  tbody.innerHTML = rows.map((r, idx) => {
    const netCls = r.net_pnl >= 0 ? "pos" : "neg";
    const grossCls = r.gross_pnl >= 0 ? "pos" : "neg";
    const ivTxt = r.avg_iv != null ? `${r.avg_iv}%` : "—";
    const ivpTxt = r.avg_ivp != null ? `${Math.round(r.avg_ivp)}%` : "—";
    const ivHvTxt = r.avg_iv_hv != null ? `${r.avg_iv_hv}` : "—";
    const subTrades = (r.trades || []).map((t) => {
      const tCls = t.net_pnl >= 0 ? "pos" : "neg";
      const tIvNote = state.showIvDetails
        ? `<span>IV ${t.iv != null ? t.iv + "%" : "—"} (${t.ivp != null ? "P" + Math.round(t.ivp) : "—"}) · 10D ${t.trend_10d != null ? (t.trend_10d >= 0 ? "+" : "") + t.trend_10d + "%" : "—"}</span>`
        : "";
      return `
        <div class="sub-trade-item">
          <span><strong>${t.entry_date} → ${t.exit_date}</strong> (Exp ${t.expiry})</span>
          <span>Strike ${t.pe_strike}/${t.ce_strike} · CE ${t.ce_entry}→${t.ce_exit} | PE ${t.pe_entry}→${t.pe_exit}${t.rec_rounds_used ? ` · Long ${formatINR(t.long_net_pnl, true)} + Rec ${formatINR(t.rec_net_pnl, true)}` : ""}</span>
          ${tIvNote}
          <span class="${tCls}"><strong>${formatINR(t.net_pnl, true)}</strong> (${t.exit_reason})</span>
        </div>
      `;
    }).join("");

    const batchIvCells = state.showIvDetails
      ? `<td class="num">${ivTxt}</td>
          <td class="num" title="Avg 1Y IV Percentile (Latest: ${r.latest_ivp != null ? r.latest_ivp + '%' : 'N/A'})"><strong>${ivpTxt}</strong></td>
          <td class="num" title="Avg IV / HV20 (>1.1 = options rich for Short, <0.9 = cheap for Long)">${ivHvTxt}</td>`
      : "";
    const colSpanBatch = state.showIvDetails ? 13 : 10;

    return `
        <tr class="trade-row" data-bidx="${idx}">
          <td><strong>${r.symbol}</strong></td>
          <td>${r.group}</td>
          <td class="num" title="${r.qty} qty">${r.lot_size}</td>
          <td class="num" title="Capital / Margin for ${r.qty} qty">${formatINRInt(r.est_margin)}</td>
          ${batchIvCells}
          <td class="num">${r.total_trades}</td>
          <td class="num">${r.wins}</td>
          <td class="num ${grossCls}">${formatINR(r.gross_pnl, true)}</td>
          <td class="num">${formatINR(r.total_charges)}</td>
          <td class="num ${netCls}"><strong>${formatINR(r.net_pnl, true)}</strong></td>
          <td class="num ${netCls}">${r.roi_pct}%</td>
        </tr>
        <tr class="detail-row hidden" id="bdetail-${idx}">
          <td colspan="${colSpanBatch}">
          <div class="sub-trades-list">
            ${subTrades}
            <div><button type="button" class="mini-link open-single-btn" data-sym="${r.symbol}">Open ${r.symbol} Full View</button></div>
          </div>
        </td>
      </tr>
    `;
  }).join("");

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
      if (res.meta) onMetaReady(res.meta);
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
