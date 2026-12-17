"use strict";

const LEG_COLORS = ["#2563eb", "#d97706", "#7c3aed", "#0891b2", "#db2777", "#65a30d"];

const state = {
  meta: null,
  symbols: [],
  tradingDates: [],
  presets: [],
  side: "short",
  scope: "nifty50",
  selectedSymbol: "NIFTY",
  batchStocks: [],
  batchIsCombo: false,
  batchLegNames: [],
  batchSortKey: "net_pnl",
  batchSortDir: -1,
  legs: [],
  activeLegIdx: 0,
  syncingEditor: false,
  lastResult: null,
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

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function defaultLegFromPreset(p) {
  return {
    name: p?.name || "",
    symbol: p?.symbol || "",
    side: p?.side === "long" ? "long" : "short",
    lots_mult: Math.max(1, parseInt(p?.lots_mult || "1", 10) || 1),
    entry_timing: p?.entry_timing || "dte",
    dte_target: Number(p?.dte_target != null ? p.dte_target : 7),
    entry_day: Number(p?.entry_day != null ? p.entry_day : 1),
    entry_date: p?.entry_date || null,
    otm_steps: Number(p?.otm_steps || 0),
    wing_steps: Number(p?.wing_steps || 0),
    sl_mult: Number(p?.sl_mult != null ? p.sl_mult : 0.75),
    use_sl: p?.use_sl !== undefined ? Boolean(p.use_sl) : true,
    sl_mode: p?.sl_mode || "per_leg",
    profit_target_pct: Number(p?.profit_target_pct != null ? p.profit_target_pct : 0),
    move_to_cost: Boolean(p?.move_to_cost),
    exit_before_dte: Number(p?.exit_before_dte || 0),
    mfe_lock_trig: Number(p?.mfe_lock_trig || 0),
    mfe_lock_floor: Number(p?.mfe_lock_floor != null ? p.mfe_lock_floor : 2),
    comb_sl_pct: Number(p?.comb_sl_pct || 0),
    sl_recovery_rounds: Number(p?.sl_recovery_rounds || 0),
    rec_trend_thresh: Number(p?.rec_trend_thresh != null ? p.rec_trend_thresh : 2.5),
    rec_r1_cap: Number(p?.rec_r1_cap != null ? p.rec_r1_cap : 3),
    rec_r2_cap: Number(p?.rec_r2_cap != null ? p.rec_r2_cap : 4),
  };
}

function summarizeLegShort(leg, idx) {
  if (leg.name && leg.name.trim()) return leg.name.trim();
  const sideTxt = leg.side === "long" ? "Long" : "Short";
  const timingTxt = leg.entry_timing === "dte"
    ? `${leg.dte_target}-DTE`
    : (leg.entry_timing === "exact_date" && leg.entry_date ? leg.entry_date : `Day ${leg.entry_day}`);
  const parts = [`L${idx + 1} ${sideTxt}`, timingTxt];
  if (leg.side === "long" && leg.sl_recovery_rounds > 0) parts.push(`Phoenix-${leg.sl_recovery_rounds}R`);
  else if (!leg.use_sl) parts.push("No SL");
  if (leg.profit_target_pct > 0) parts.push(`PT ${leg.profit_target_pct}%`);
  if (leg.exit_before_dte > 0) parts.push(`Exit ${leg.exit_before_dte}D`);
  return parts.join(" · ");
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

function applyMeta(meta, preserveSelection = false) {
  const prevFrom = preserveSelection ? el("fromMonth").value : null;
  const prevTo = preserveSelection ? el("toMonth").value : null;
  const prevPreset = preserveSelection ? el("presetSelect").value : null;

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
  state.tradingDates = meta.dates || meta.trading_dates || [];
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

  const fromSel = el("fromMonth");
  const toSel = el("toMonth");
  fromSel.innerHTML = "";
  toSel.innerHTML = "";
  for (const m of meta.months) {
    fromSel.add(new Option(m.label, m.key));
    toSel.add(new Option(m.label, m.key));
  }
  if (meta.months.length) {
    fromSel.value = (prevFrom && fromSel.querySelector(`option[value="${prevFrom}"]`)) ? prevFrom : meta.months[0].key;
    toSel.value = (prevTo && toSel.querySelector(`option[value="${prevTo}"]`)) ? prevTo : meta.months[meta.months.length - 1].key;
  }

  const presetSel = el("presetSelect");
  const addSel = el("addLegPresetSelect");
  presetSel.innerHTML = "";
  addSel.innerHTML = "";
  for (const p of state.presets) {
    presetSel.add(new Option(p.label, p.id));
    if (!p.is_combo && p.id !== "custom") {
      addSel.add(new Option(`+ ${p.label}`, p.id));
    }
  }
  if (addSel.querySelector('option[value="dte7_atm_pt40"]')) {
    addSel.value = "dte7_atm_pt40";
  }

  const daySel = el("entryDaySelect");
  daySel.innerHTML = "";
  daySel.add(new Option("1st Trading Day", "1"));
  for (let d = 2; d <= 25; d++) daySel.add(new Option(`Day ${d}`, String(d)));

  const exactSel = el("exactDateSelect");
  exactSel.innerHTML = "";
  for (const dt of state.tradingDates) exactSel.add(new Option(dt, dt));

  const slSel = el("slMultSelect");
  slSel.innerHTML = "";
  for (const opt of meta.sl_multipliers || []) {
    slSel.add(new Option(opt.label, String(opt.value)));
  }

  if (preserveSelection && state.legs.length) {
    if (prevPreset && presetSel.querySelector(`option[value="${prevPreset}"]`)) {
      presetSel.value = prevPreset;
    }
    loadLegIntoEditor(state.activeLegIdx);
    setScope(state.scope);
    return;
  }

  const defaultId = state.presets.some((x) => x.id === "combo_long_exit7_short7")
    ? "combo_long_exit7_short7"
    : "long_phoenix_6";
  presetSel.value = defaultId;
  applyPresetValues(defaultId);
  setScope(state.scope);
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

function loadLegIntoEditor(idx) {
  if (!state.legs.length) return;
  state.activeLegIdx = Math.max(0, Math.min(idx, state.legs.length - 1));
  const leg = state.legs[state.activeLegIdx];
  state.syncingEditor = true;
  try {
    setSide(leg.side || "short", false);
    el("legNameInput").value = leg.name || "";
    el("legSymbolInput").value = leg.symbol || "";
    el("legSymbolHint").textContent = leg.symbol ? "Custom Stock" : "Same as Main";
    el("legLotsMultInput").value = String(leg.lots_mult || 1);
    el("entryTimingSelect").value = leg.entry_timing || "dte";
    el("dteInput").value = String(leg.dte_target != null ? leg.dte_target : 7);
    el("entryDaySelect").value = String(leg.entry_day != null ? leg.entry_day : 1);
    if (leg.entry_date && el("exactDateSelect").querySelector(`option[value="${leg.entry_date}"]`)) {
      el("exactDateSelect").value = leg.entry_date;
    }
    el("otmStepsSelect").value = String(leg.otm_steps || 0);
    el("wingStepsSelect").value = String(leg.wing_steps || 0);
    el("slMultSelect").value = String(leg.sl_mult != null ? leg.sl_mult : 0.75);
    el("profitTargetSelect").value = String(leg.profit_target_pct != null ? leg.profit_target_pct : 0);
    el("useSlSelect").value = leg.use_sl ? "1" : "0";
    el("moveToCostSelect").value = leg.move_to_cost ? "1" : "0";
    el("exitBeforeDteInput").value = String(leg.exit_before_dte || 0);
    el("mfeLockTrigSelect").value = String(leg.mfe_lock_trig || 0);
    el("mfeLockFloorSelect").value = String(leg.mfe_lock_floor != null ? leg.mfe_lock_floor : 2);
    el("combSlPctSelect").value = String(leg.comb_sl_pct || 0);
    el("slRecoveryRoundsSelect").value = String(leg.sl_recovery_rounds || 0);
    el("recTrendThreshSelect").value = String(leg.rec_trend_thresh != null ? leg.rec_trend_thresh : 2.5);
    el("recCapSelect").value = String(leg.rec_r2_cap != null ? leg.rec_r2_cap : 4);
    syncTimingVisibility();
    updateExitBeforeHint();
  } finally {
    state.syncingEditor = false;
  }
  renderBasketBar();
  updateActiveNote();
}

function syncEditorToActiveLeg() {
  if (state.syncingEditor || !state.legs.length) return;
  const leg = state.legs[state.activeLegIdx];
  const timing = el("entryTimingSelect").value;
  const capVal = parseInt(el("recCapSelect").value || "4", 10);
  let rawLegSym = (el("legSymbolInput").value || "").trim().toUpperCase();
  if (["SAME AS MAIN", "INHERIT", "DEFAULT", "SAME", "ALL NIFTY 50", "ALL F&O STOCKS"].includes(rawLegSym)) {
    rawLegSym = "";
  }
  el("legSymbolHint").textContent = rawLegSym ? "Custom Stock" : "Same as Main";
  state.legs[state.activeLegIdx] = {
    ...leg,
    name: el("legNameInput").value.trim(),
    symbol: rawLegSym,
    lots_mult: Math.max(1, parseInt(el("legLotsMultInput").value || "1", 10) || 1),
    side: state.side,
    entry_timing: timing,
    dte_target: Math.max(1, parseInt(el("dteInput").value || "7", 10) || 7),
    entry_day: parseInt(el("entryDaySelect").value || "1", 10) || 1,
    entry_date: timing === "exact_date" ? el("exactDateSelect").value : null,
    otm_steps: parseInt(el("otmStepsSelect").value || "0", 10) || 0,
    wing_steps: parseInt(el("wingStepsSelect").value || "0", 10) || 0,
    sl_mult: parseFloat(el("slMultSelect").value || "0.75"),
    profit_target_pct: parseFloat(el("profitTargetSelect").value || "0"),
    use_sl: el("useSlSelect").value === "1",
    move_to_cost: el("moveToCostSelect").value === "1",
    exit_before_dte: getExitBeforeDte(),
    mfe_lock_trig: parseFloat(el("mfeLockTrigSelect").value || "0"),
    mfe_lock_floor: parseFloat(el("mfeLockFloorSelect").value || "2"),
    comb_sl_pct: parseFloat(el("combSlPctSelect").value || "0"),
    sl_recovery_rounds: parseInt(el("slRecoveryRoundsSelect").value || "0", 10) || 0,
    rec_trend_thresh: parseFloat(el("recTrendThreshSelect").value || "2.5"),
    rec_r1_cap: Math.min(3, capVal),
    rec_r2_cap: capVal,
  };
  renderBasketBar();
  updateActiveNote();
}

function applyPresetValues(presetId) {
  const p = state.presets.find((x) => x.id === presetId);
  if (!p || p.id === "custom") return;

  if (p.is_combo && Array.isArray(p.legs) && p.legs.length) {
    state.legs = p.legs.map((lg) => defaultLegFromPreset(lg));
  } else {
    state.legs = [defaultLegFromPreset(p)];
  }
  loadLegIntoEditor(0);
}

function addStrategyLeg(templateId) {
  const tpl = state.presets.find((x) => x.id === templateId && !x.is_combo && x.id !== "custom");
  const fallback = state.legs[0]?.side === "long"
    ? state.presets.find((x) => x.id === "dte7_atm_pt40")
    : state.presets.find((x) => x.id === "day1_long_atm_nosl");
  const newLeg = defaultLegFromPreset(tpl || fallback || state.legs[state.activeLegIdx]);
  newLeg.name = "";
  state.legs.push(newLeg);
  el("presetSelect").value = "custom";
  el("toppingsDrawer").classList.remove("hidden");
  loadLegIntoEditor(state.legs.length - 1);
}

function removeStrategyLeg(idx) {
  if (state.legs.length <= 1) return;
  state.legs.splice(idx, 1);
  el("presetSelect").value = "custom";
  const nextIdx = Math.min(state.activeLegIdx, state.legs.length - 1);
  loadLegIntoEditor(nextIdx);
}

function resolvedLegSymLabel(leg) {
  if (leg && leg.symbol) return leg.symbol;
  if (state.scope === "single") return state.selectedSymbol || "NIFTY";
  return "Each Stock";
}

function renderBasketBar() {
  const isCombo = state.legs.length > 1;
  el("basketBar").classList.toggle("hidden", !isCombo);
  el("editingBanner").classList.toggle("hidden", !isCombo);
  el("legNameField").classList.toggle("hidden", !isCombo);
  el("legSymbolField").classList.toggle("hidden", !isCombo);
  el("legMultField").classList.toggle("hidden", !isCombo);

  if (!isCombo) return;

  const anyCustomSym = state.legs.some((lg) => Boolean(lg.symbol));
  const chipsWrap = el("basketChips");
  chipsWrap.innerHTML = state.legs.map((leg, i) => {
    const col = LEG_COLORS[i % LEG_COLORS.length];
    const activeCls = i === state.activeLegIdx ? "active" : "";
    const label = escapeHtml(summarizeLegShort(leg, i));
    const symBadge = anyCustomSym
      ? `<span class="leg-chip-sym${leg.symbol ? "" : " inherited"}">${escapeHtml(resolvedLegSymLabel(leg))}</span>`
      : "";
    return `
      ${i > 0 ? '<span class="basket-plus">+</span>' : ""}
      <div class="leg-chip ${activeCls}" data-leg-idx="${i}" title="Click to customize Leg ${i + 1}">
        <span class="leg-dot" style="background:${col};"></span>
        ${symBadge}
        <span class="leg-chip-text">${label}</span>
        <span class="leg-chip-mult">${leg.lots_mult || 1}×</span>
        <button type="button" class="leg-chip-del" data-del-idx="${i}" title="Remove leg">×</button>
      </div>
    `;
  }).join("");

  chipsWrap.querySelectorAll(".leg-chip").forEach((chip) => {
    chip.addEventListener("click", (e) => {
      const delBtn = e.target.closest(".leg-chip-del");
      if (delBtn) {
        e.stopPropagation();
        removeStrategyLeg(Number(delBtn.dataset.delIdx));
        return;
      }
      el("toppingsDrawer").classList.remove("hidden");
      loadLegIntoEditor(Number(chip.dataset.legIdx));
    });
  });

  const activeLeg = state.legs[state.activeLegIdx];
  el("editingBannerText").innerHTML = `Editing <strong>Leg ${state.activeLegIdx + 1} of ${state.legs.length}</strong>: ${escapeHtml(summarizeLegShort(activeLeg, state.activeLegIdx))}`;
}

function setSide(side, notify = true) {
  state.side = side === "long" ? "long" : "short";
  el("sideSegment").querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.value === state.side);
  });
  const yesOpt = el("useSlYesOpt");
  if (yesOpt) {
    yesOpt.textContent = state.side === "long" ? "Yes (X − k·Y)" : "Yes (X + k·Y)";
  }
  if (notify) syncEditorToActiveLeg();
}

function syncTimingVisibility() {
  const t = el("entryTimingSelect").value;
  el("dteField").classList.toggle("hidden", t !== "dte");
  el("entryDayField").classList.toggle("hidden", t !== "day_of_month");
  el("exactDateField").classList.toggle("hidden", t !== "exact_date");
  const anyExact = state.legs.some((lg) => lg.entry_timing === "exact_date");
  el("fromMonth").disabled = anyExact || t === "exact_date";
  el("toMonth").disabled = anyExact || t === "exact_date";
}

function updateActiveNote() {
  if (state.legs.length > 1) {
    const anyCustomSym = state.legs.some((lg) => Boolean(lg.symbol));
    el("activeSummaryNote").textContent = state.legs
      .map((lg, i) => {
        const prefix = anyCustomSym ? `[${resolvedLegSymLabel(lg)}] ` : "";
        return `${prefix}${summarizeLegShort(lg, i)} (${lg.lots_mult || 1}×)`;
      })
      .join("  +  ");
    return;
  }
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
    renderBasketBar();
    updateActiveNote();
  } else if (scope === "all_stocks") {
    el("symbolInput").value = "ALL F&O STOCKS";
    el("symbolTag").textContent = "Batch";
    el("lotSizeHint").textContent = "";
    renderBasketBar();
    updateActiveNote();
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
  renderBasketBar();
  updateActiveNote();
}

function renderLegSymbolMenu(query) {
  const menu = el("legSymbolMenu");
  const q = (query || "").trim().toUpperCase();
  const activeSym = state.legs[state.activeLegIdx]?.symbol || "";
  let html = "";

  if (!q || "SAME AS MAIN".includes(q) || "INHERIT".includes(q)) {
    const act = !activeSym ? "active" : "";
    html += `<div class="combo-item ${act}" data-leg-sym=""><span>Same as Main (Inherit)</span><span class="item-badge">Default</span></div>`;
  }

  const matches = state.symbols.filter((s) => s.symbol.includes(q));
  for (const g of ["Index", "NIFTY 50", "F&O Stock"]) {
    const items = matches.filter((s) => s.group === g);
    if (!items.length) continue;
    html += `<div class="combo-group">${g} (${items.length})</div>`;
    for (const item of items.slice(0, 60)) {
      const act = item.symbol === activeSym ? "active" : "";
      html += `<div class="combo-item ${act}" data-leg-sym="${item.symbol}"><span>${item.symbol}</span><span class="item-badge">${item.group}</span></div>`;
    }
  }
  menu.innerHTML = html || `<div class="combo-group">No matching symbol</div>`;
  menu.classList.remove("hidden");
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
  el("syncBannerCloseBtn").addEventListener("click", () => el("syncStatusBanner").classList.add("hidden"));

  el("refreshDataBtn").addEventListener("click", async () => {
    const btn = el("refreshDataBtn");
    btn.disabled = true;
    btn.textContent = "↻ Syncing...";
    hideError();
    el("syncStatusBanner").classList.add("hidden");
    updateSyncProgressUI(5, "Checking local Bhavcopy folder...");
    try {
      const startRes = await fetch("./api/refresh_sync_start", { method: "POST", body: "{}" });
      let job = await startRes.json();
      if (!startRes.ok || job.error) throw new Error(job.error || "Sync start failed");

      while (job.status === "running") {
        updateSyncProgressUI(job.pct, job.message);
        await new Promise((r) => setTimeout(r, 250));
        const stRes = await fetch(`./api/refresh_sync_status?job_id=${encodeURIComponent(job.job_id)}`);
        job = await stRes.json();
        if (!stRes.ok || job.status === "error" || job.error) {
          throw new Error(job.error || "Sync failed");
        }
      }

      const payload = job.result || {};
      if (payload.meta) applyMeta(payload.meta, true);
      const sync = payload.sync || {};
      showSyncBanner(sync.status || "info", sync.summary || "Folder refreshed.");
    } catch (err) {
      showError("Failed to refresh/sync Bhavcopy folder: " + err.message);
    } finally {
      el("syncProgressCard").classList.add("hidden");
      btn.disabled = false;
      btn.textContent = "↻ Refresh";
    }
  });
  el("exportSingleBtn").addEventListener("click", () => exportExcel(el("exportSingleBtn")));
  el("exportBatchBtn").addEventListener("click", () => exportExcel(el("exportBatchBtn")));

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

  el("combineAddBtn").addEventListener("click", () => {
    addStrategyLeg(el("addLegPresetSelect").value);
  });

  el("addLegBtn").addEventListener("click", () => {
    addStrategyLeg(el("addLegPresetSelect").value);
  });

  el("presetSelect").addEventListener("change", (e) => {
    const id = e.target.value;
    if (id === "custom") {
      el("toppingsDrawer").classList.remove("hidden");
    } else {
      applyPresetValues(id);
    }
  });

  const editorIds = [
    "legNameInput", "legLotsMultInput", "entryTimingSelect", "dteInput", "entryDaySelect",
    "exactDateSelect", "otmStepsSelect", "wingStepsSelect", "slMultSelect", "profitTargetSelect",
    "useSlSelect", "moveToCostSelect", "exitBeforeDteInput", "mfeLockTrigSelect",
    "mfeLockFloorSelect", "combSlPctSelect", "slRecoveryRoundsSelect", "recTrendThreshSelect", "recCapSelect",
  ];
  editorIds.forEach((id) => {
    el(id).addEventListener("change", () => {
      if (id === "exitBeforeDteInput") {
        el("exitBeforeDteInput").value = String(getExitBeforeDte());
        updateExitBeforeHint();
      }
      el("presetSelect").value = "custom";
      syncTimingVisibility();
      syncEditorToActiveLeg();
    });
  });

  ["exitBeforeDteInput", "legNameInput", "legSymbolInput", "legLotsMultInput", "dteInput"].forEach((id) => {
    el(id).addEventListener("input", () => {
      if (id === "exitBeforeDteInput") updateExitBeforeHint();
      if (id !== "legSymbolInput") el("presetSelect").value = "custom";
      syncEditorToActiveLeg();
    });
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

  const legSymInput = el("legSymbolInput");
  const legSymMenu = el("legSymbolMenu");
  legSymInput.addEventListener("focus", () => { legSymInput.select(); renderLegSymbolMenu(""); });
  legSymInput.addEventListener("input", () => renderLegSymbolMenu(legSymInput.value));
  legSymInput.addEventListener("change", () => { syncEditorToActiveLeg(); });
  legSymMenu.addEventListener("mousedown", (e) => {
    const item = e.target.closest(".combo-item");
    if (!item) return;
    e.preventDefault();
    legSymInput.value = item.dataset.legSym || "";
    syncEditorToActiveLeg();
    legSymMenu.classList.add("hidden");
  });

  document.addEventListener("click", (e) => {
    if (!el("symbolCombo").contains(e.target)) symMenu.classList.add("hidden");
    if (!el("legSymbolCombo").contains(e.target)) legSymMenu.classList.add("hidden");
  });

  el("lotsMinus").addEventListener("click", () => { el("lotsInput").value = Math.max(1, Number(el("lotsInput").value || 1) - 1); });
  el("lotsPlus").addEventListener("click", () => { el("lotsInput").value = Math.max(1, Number(el("lotsInput").value || 1) + 1); });

  el("sideSegment").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    el("presetSelect").value = "custom";
    setSide(btn.dataset.value, true);
  });

  el("scopeSegment").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    setScope(btn.dataset.value);
  });

  el("batchSearchInput").addEventListener("input", () => renderBatchTable());

  el("backtestForm").addEventListener("submit", (e) => {
    e.preventDefault();
    if (state.scope === "single") selectSingleSymbol(el("symbolInput").value);
    symMenu.classList.add("hidden");
    runBacktest();
  });
}

function showError(msg) { el("errorBanner").textContent = msg; el("errorBanner").classList.remove("hidden"); }
function hideError() { el("errorBanner").classList.add("hidden"); }

function showSyncBanner(status, text) {
  const b = el("syncStatusBanner");
  b.className = "sync-banner";
  if (!text) {
    b.classList.add("hidden");
    return;
  }
  const cls = status === "downloaded" ? "ok" : ((status === "offline" || status === "partial") ? "warn" : "info");
  b.classList.add(cls);
  el("syncStatusText").textContent = text;
}

function updateSyncProgressUI(pct, msg) {
  const clamped = Math.max(0, Math.min(100, Math.round(Number(pct || 0))));
  el("syncProgressCard").classList.remove("hidden");
  el("syncProgressPct").textContent = `${clamped}% complete`;
  el("syncProgressFill").style.width = `${clamped}%`;
  el("syncProgressSub").textContent = msg || "Checking NSE archives...";
}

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
  syncEditorToActiveLeg();
  const btn = el("runBtn");
  btn.disabled = true;
  btn.textContent = "0%";
  updateProgressUI(0, "Starting...");

  try {
    const allExplicitLegs = state.legs.length > 0 && state.legs.every((lg) => Boolean(lg.symbol));
    const reqScope = allExplicitLegs ? "single" : state.scope;
    const reqSymbol = allExplicitLegs
      ? state.legs[0].symbol
      : (state.scope === "single" ? el("symbolInput").value.trim().toUpperCase() : state.scope);
    const payload = {
      scope: reqScope,
      symbol: reqSymbol,
      from_month: el("fromMonth").value,
      to_month: el("toMonth").value,
      lots: Math.max(1, parseInt(el("lotsInput").value || "1", 10)),
      legs: state.legs.map((lg) => ({ ...lg })),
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
    state.lastResult = data;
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

async function exportExcel(btn) {
  if (!state.lastResult) {
    showError("Run a backtest first before exporting.");
    return;
  }
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Exporting...";
  try {
    const res = await fetch("./api/export_excel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ result: state.lastResult, legs: state.legs }),
    });
    if (!res.ok) {
      const errData = await res.json().catch(() => ({}));
      throw new Error(errData.error || "Excel export failed.");
    }
    const blob = await res.blob();
    const disp = res.headers.get("Content-Disposition") || "";
    const match = disp.match(/filename="([^"]+)"/);
    const filename = match ? match[1] : "straddle_v3_1_results.xlsx";
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    showError("Export failed: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

function renderProfitLossSplit(s) {
  const pfTxt = s.profit_factor != null ? `PF ${s.profit_factor}` : "PF ∞";
  el("kpiProfitLossSplit").innerHTML = `
    <span class="pl-pill win">Profit: ${formatINR(s.total_profit || 0, true)}</span>
    <span class="pl-pill loss">Loss: ${formatINR(s.total_loss || 0, false)}</span>
    <span class="pl-pill" style="background:var(--surface-muted);color:var(--text-muted);">${pfTxt}</span>
  `;
}

function renderComboCompareStrip(s) {
  const strip = el("comboCompareStrip");
  const legSums = s.leg_summaries || [];
  if (!legSums.length) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  strip.classList.remove("hidden");
  const cardsHtml = legSums.map((ls, i) => {
    const col = LEG_COLORS[i % LEG_COLORS.length];
    const cls = ls.net_pnl >= 0 ? "pos" : "neg";
    const symBadge = ls.symbol && (s.is_cross_stock || ls.symbol !== s.symbol)
      ? `<span class="leg-sym-pill">${escapeHtml(ls.symbol)}</span>`
      : "";
    return `
      <div class="card combo-leg-card">
        <div class="combo-leg-head"><span class="leg-dot" style="background:${col};"></span><span>${escapeHtml(ls.name)}</span>${symBadge}</div>
        <div class="combo-leg-val ${cls}">${formatINR(ls.net_pnl, true)}</div>
        <div class="combo-leg-sub">${ls.wins}W / ${ls.losses}L (${ls.win_rate}%) · Profit ${formatINRCompact(ls.total_profit)} · Loss ${formatINRCompact(ls.total_loss)}</div>
      </div>
    `;
  }).join("");

  const netCls = s.net_pnl >= 0 ? "pos" : "neg";
  const combCard = `
    <div class="card combo-leg-card is-total">
      <div class="combo-leg-head"><span>Combined Net (${legSums.length} Legs)</span></div>
      <div class="combo-leg-val ${netCls}">${formatINR(s.net_pnl, true)}</div>
      <div class="combo-leg-sub">${s.wins}W / ${s.losses}L (${s.win_rate}%) · Profit ${formatINRCompact(s.total_profit)} · Loss ${formatINRCompact(s.total_loss)}</div>
    </div>
  `;
  strip.innerHTML = cardsHtml + combCard;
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
  if (s.is_cross_stock) {
    const uniqCount = new Set(s.leg_symbols || []).size;
    el("lotSizeHint").textContent = `${uniqCount} stocks`;
  } else {
    el("lotSizeHint").textContent = `${s.lot_size} / lot · ${s.qty} qty`;
  }

  el("kpiNetLabel").textContent = data.is_combo ? `Combined Net P&L (${s.leg_count} Legs)` : "Net P&L (After Zerodha)";
  const netEl = el("kpiNetPnl");
  netEl.textContent = formatINR(s.net_pnl, true);
  netEl.className = "kpi-value " + (s.net_pnl >= 0 ? "pos" : "neg");
  el("kpiGrossSub").textContent = `Gross P&L: ${formatINR(s.gross_pnl, true)}`;
  renderProfitLossSplit(s);

  el("kpiWinLabel").textContent = data.is_combo ? "Monthly Cycle Win Rate" : "Win Rate & Trades";
  el("kpiWinRate").textContent = `${s.win_rate}%`;
  el("kpiTradesSub").textContent = `${s.wins}W / ${s.losses}L · ${s.sl_hits} SL hits`;

  el("kpiCharges").textContent = formatINR(s.total_charges);
  const marginNote = data.is_combo && s.margin_sum ? `Peak Conc. ${formatINRCompact(s.est_margin)} (Sum ${formatINRCompact(s.margin_sum)})` : `Est. Margin: ${formatINRCompact(s.est_margin)}`;
  el("kpiMarginSub").textContent = `${marginNote} · ROI ${s.roi_pct}%`;

  el("kpiDdLabel").textContent = "Max Drawdown";
  el("kpiDrawdown").textContent = formatINR(s.max_drawdown);
  el("kpiAvgSub").textContent = `Avg / cycle: ${formatINR(s.avg_net_pnl, true)}`;

  if (data.is_combo) renderComboCompareStrip(s);
  else { el("comboCompareStrip").classList.add("hidden"); el("comboCompareStrip").innerHTML = ""; }

  const cacheTag = data.cached ? " · Cached" : "";
  el("chartTitle").textContent = data.is_combo ? "Combined Cumulative Net P&L" : "Cumulative Net P&L";
  el("chartMeta").textContent = `${s.symbol} · ${s.total_trades} ${data.is_combo ? "cycles" : "trades"} · ${s.lots} base lot${cacheTag}`;
  renderEquityChart(s.equity_curve || [], s.leg_summaries || []);
  renderCostBreakdown(s.charges_breakdown, s.est_margin, s.roi_pct, data.is_combo ? "Peak Concurrent Margin" : "Est. Margin Required");

  if (data.is_combo) {
    el("singleTableTitle").textContent = "Combined Strategy Cycle Log";
    el("tableMeta").textContent = "Click any month row to inspect every leg's exact entry, exit & SL";
    renderComboTradeTable(trades, s);
  } else {
    el("singleTableTitle").textContent = "Trade Log";
    el("tableMeta").textContent = "Click any row for leg details";
    renderTradeTable(trades, s);
  }
}

function renderBatchResults(data) {
  const s = data.summary;
  state.batchStocks = data.stocks || [];
  state.batchIsCombo = Boolean(data.is_combo);
  state.batchLegNames = (s.leg_summaries || []).map((l) => l.name);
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

  el("kpiNetLabel").textContent = data.is_combo
    ? `Combined Portfolio Net (${s.total_stocks} Stocks)`
    : `Portfolio Net P&L (${s.total_stocks} Stocks)`;
  const netEl = el("kpiNetPnl");
  netEl.textContent = formatINR(s.net_pnl, true);
  netEl.className = "kpi-value " + (s.net_pnl >= 0 ? "pos" : "neg");
  el("kpiGrossSub").textContent = `Gross P&L: ${formatINR(s.gross_pnl, true)}`;
  renderProfitLossSplit(s);

  el("kpiWinLabel").textContent = "Profitable Stocks";
  el("kpiWinRate").textContent = `${s.profitable_stocks} / ${s.total_stocks} (${s.stock_win_rate}%)`;
  el("kpiTradesSub").textContent = `${s.win_rate}% trade win (${s.wins}W / ${s.losses}L)`;

  el("kpiCharges").textContent = formatINR(s.total_charges);
  el("kpiMarginSub").textContent = `Total Margin: ${formatINRCompact(s.est_margin)} · ROI ${s.roi_pct}%`;

  el("kpiDdLabel").textContent = "Avg Net P&L / Stock";
  el("kpiDrawdown").textContent = formatINR(s.avg_net_pnl, true);
  el("kpiAvgSub").textContent = `Max DD ${formatINR(s.max_drawdown)} · ${s.sl_hits} SL hits`;

  if (data.is_combo) renderComboCompareStrip(s);
  else { el("comboCompareStrip").classList.add("hidden"); el("comboCompareStrip").innerHTML = ""; }

  const cacheTag = data.cached ? " · Cached" : "";
  el("chartTitle").textContent = data.is_combo ? "Portfolio Combined Cumulative P&L" : "Portfolio Cumulative P&L (By Month)";
  el("chartMeta").textContent = `${data.scope_label} · ${s.lots} base lot each${cacheTag}`;
  renderEquityChart(s.equity_curve || [], s.leg_summaries || []);
  renderCostBreakdown(s.charges_breakdown, s.est_margin, s.roi_pct, data.is_combo ? "Combined Peak Concurrent Margin" : "Combined Est. Margin");

  el("batchMeta").textContent = `${s.total_stocks} stocks (${s.profitable_stocks} profitable, ${s.losing_stocks} losing) · Click row to expand`;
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

function renderEquityChart(curve, legSummaries = []) {
  const wrap = el("equityChartWrap");
  const legendEl = el("chartLegend");
  if (!curve.length) {
    wrap.innerHTML = "";
    legendEl.classList.add("hidden");
    return;
  }

  const hasMultiLegs = legSummaries.length > 1 && curve.some((p) => Array.isArray(p.leg_cum_pnls));
  const w = 680, h = 220, padL = 62, padR = 16, padT = 18, padB = 28;
  const plotW = w - padL - padR, plotH = h - padT - padB;
  const vals = [0, ...curve.map((p) => p.cum_net_pnl)];
  if (hasMultiLegs) {
    for (const p of curve) {
      for (const lv of (p.leg_cum_pnls || [])) vals.push(lv);
    }
  }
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

  let legPaths = "";
  if (hasMultiLegs) {
    legPaths = legSummaries.map((ls, li) => {
      const col = LEG_COLORS[li % LEG_COLORS.length];
      const lpts = curve.map((p, i) => [xAt(i), yAt((p.leg_cum_pnls && p.leg_cum_pnls[li] != null) ? p.leg_cum_pnls[li] : 0)]);
      const d = lpts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
      return `<path d="${d}" fill="none" stroke="${col}" stroke-width="1.5" stroke-dasharray="4 3" opacity="0.75" />`;
    }).join("");

    legendEl.classList.remove("hidden");
    legendEl.innerHTML = `<span class="legend-item"><span class="legend-swatch" style="background:${stroke};"></span><strong>Combined</strong></span>` +
      legSummaries.map((ls, li) => `<span class="legend-item"><span class="legend-swatch" style="background:${LEG_COLORS[li % LEG_COLORS.length]};"></span>L${li + 1}</span>`).join("");
  } else {
    legendEl.classList.add("hidden");
    legendEl.innerHTML = "";
  }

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
      ${legPaths}
      ${pts.length > 1 ? `<path d="${line}" fill="none" stroke="${stroke}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />` : ""}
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
      const legLine = hasMultiLegs && p.leg_cum_pnls
        ? "<br/>" + p.leg_cum_pnls.map((lv, li) => `L${li + 1}: ${formatINR(lv, true)}`).join(" · ")
        : "";
      tip.innerHTML = `<strong>${p.date}</strong> · ${p.atm_strike}<br/>P&amp;L: ${formatINR(p.net_pnl, true)} · Cum: ${formatINR(p.cum_net_pnl, true)}${legLine}`;
      tip.classList.remove("hidden");
    });
    dot.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  });
}

function renderTradeTable(trades, s) {
  el("tradeTableHead").innerHTML = `
    <tr>
      <th>Date</th>
      <th>Expiry</th>
      <th class="num">ATM</th>
      ${state.showIvDetails ? `<th class="num">IV / IVP</th><th class="num">Trend 10D</th>` : ""}
      <th class="num">CE / PE Entry</th>
      <th class="num">SL Trigger</th>
      <th class="num">Exit (CE / PE)</th>
      <th class="num">Gross</th>
      <th class="num">Zerodha</th>
      <th class="num">Net P&amp;L</th>
      <th>Status</th>
    </tr>
  `;

  const tbody = el("tradeTableBody");
  const colSpanSingle = state.showIvDetails ? 12 : 10;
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
      ? `<td class="num">${ivText} / <strong>${ivpText}</strong></td><td class="num ${trendCls}">${trendVal}</td>`
      : "";
    const ivDetail = state.showIvDetails
      ? `<span><strong>Vol &amp; Trend:</strong> IV ${ivText} | IVP ${t.ivp != null ? t.ivp + "%" : "—"} | HV20 ${t.hv20 != null ? t.hv20 + "%" : "—"} | IV/HV ${t.iv_hv != null ? t.iv_hv : "—"} | 10D ${trendVal}</span>`
      : "";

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
        <td><span class="status-pill ${statusCls}">${escapeHtml(t.exit_reason)}</span></td>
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

  const gCls = s.gross_pnl >= 0 ? "pos" : "neg";
  const nCls = s.net_pnl >= 0 ? "pos" : "neg";
  el("tradeTableFoot").innerHTML = `
    <tr class="total-row">
      <td colspan="${colSpanSingle - 4}">
        TOTAL (${s.total_trades} trades: <span class="pos">${s.wins}W</span> / <span class="neg">${s.losses}L</span>)
        &nbsp;·&nbsp; <span class="pos">Net Profit: ${formatINR(s.total_profit || 0, true)}</span>
        &nbsp;|&nbsp; <span class="neg">Net Loss: ${formatINR(s.total_loss || 0, false)}</span>
      </td>
      <td class="num ${gCls}">${formatINR(s.gross_pnl, true)}</td>
      <td class="num">${formatINR(s.total_charges)}</td>
      <td class="num ${nCls}">${formatINR(s.net_pnl, true)}</td>
      <td>${s.win_rate}% WR</td>
    </tr>
  `;

  tbody.querySelectorAll(".trade-row").forEach((row) => {
    row.addEventListener("click", () => {
      const detail = el(`detail-${row.dataset.idx}`);
      if (detail) detail.classList.toggle("hidden");
    });
  });
}

function renderComboTradeTable(trades, s) {
  const legSums = s.leg_summaries || [];
  const isCross = Boolean(s.is_cross_stock);
  el("tradeTableHead").innerHTML = `
    <tr>
      <th>Month / Span</th>
      <th>Expiry</th>
      ${legSums.map((ls, i) => `<th class="num"><span class="leg-dot" style="display:inline-block;margin-right:4px;background:${LEG_COLORS[i % LEG_COLORS.length]};"></span>L${i + 1}${isCross && ls.symbol ? ` · ${escapeHtml(ls.symbol)}` : ""} (${ls.side === "long" ? "L" : "S"})</th>`).join("")}
      <th class="num">Gross</th>
      <th class="num">Zerodha</th>
      <th class="num">Combined Net</th>
      <th class="num">Peak Margin</th>
      <th>Status</th>
    </tr>
  `;

  const colSpanCombo = 7 + legSums.length;
  const tbody = el("tradeTableBody");
  tbody.innerHTML = trades.map((t, idx) => {
    const netCls = t.net_pnl >= 0 ? "pos" : "neg";
    const grossCls = t.gross_pnl >= 0 ? "pos" : "neg";
    const statusCls = t.sl_hit ? "status-sl" : "status-ok";
    const legCellsHtml = (t.legs || []).map((cell) => {
      if (!cell) return `<td class="num" style="color:var(--text-soft);">—</td>`;
      const cCls = cell.net_pnl >= 0 ? "pos" : "neg";
      return `<td class="num ${cCls}" title="${escapeHtml(cell.exit_reason)}">${formatINR(cell.net_pnl, true)}</td>`;
    }).join("");

    const detailsHtml = (t.legs || []).map((cell, li) => {
      if (!cell) {
        return `<div class="combo-leg-detail"><div class="combo-leg-detail-head"><span>Leg ${li + 1}</span><span>No trade in cycle</span></div></div>`;
      }
      const cCls = cell.net_pnl >= 0 ? "pos" : "neg";
      const recBadge = cell.rec_rounds_used
        ? `<div>Long ${formatINR(cell.long_net_pnl, true)} + Phoenix ${formatINR(cell.rec_net_pnl, true)} (${cell.rec_rounds_used}R)</div>`
        : "";
      return `
        <div class="combo-leg-detail">
          <div class="combo-leg-detail-head">
            <span><span class="leg-dot" style="display:inline-block;margin-right:5px;background:${LEG_COLORS[li % LEG_COLORS.length]};"></span>${escapeHtml(cell.name)}${isCross && cell.symbol ? ` <span class="leg-sym-pill">${escapeHtml(cell.symbol)}</span>` : ""}</span>
            <span class="${cCls}">${formatINR(cell.net_pnl, true)}</span>
          </div>
          <div>${cell.entry_date} → ${cell.exit_date} · Strike ${cell.pe_strike}/${cell.ce_strike} (${cell.lots} lot / ${cell.qty} qty)</div>
          <div>Entry CE/PE: ${cell.ce_entry.toFixed(1)} / ${cell.pe_entry.toFixed(1)} → Exit: ${cell.ce_exit.toFixed(1)} / ${cell.pe_exit.toFixed(1)}</div>
          <div>Gross ${formatINR(cell.gross_pnl, true)} · Charges ${formatINR(cell.charges_total)} · Margin ${formatINRCompact(cell.est_margin)} · ${escapeHtml(cell.exit_reason)}</div>
          ${recBadge}
        </div>
      `;
    }).join("");

    return `
      <tr class="trade-row" data-idx="${idx}">
        <td><strong>${t.month}</strong> <span style="color:var(--text-muted);font-size:11.5px;">(${t.entry_date.slice(5)}→${t.exit_date.slice(5)})</span></td>
        <td>${t.expiry}</td>
        ${legCellsHtml}
        <td class="num ${grossCls}">${formatINR(t.gross_pnl, true)}</td>
        <td class="num">${formatINR(t.charges.total)}</td>
        <td class="num ${netCls}"><strong>${formatINR(t.net_pnl, true)}</strong></td>
        <td class="num">${formatINRCompact(t.est_margin)}</td>
        <td><span class="status-pill ${statusCls}">${escapeHtml(t.exit_reason)}</span></td>
      </tr>
      <tr class="detail-row hidden" id="detail-${idx}">
        <td colspan="${colSpanCombo}">
          <div class="combo-legs-grid">${detailsHtml}</div>
        </td>
      </tr>
    `;
  }).join("");

  const gCls = s.gross_pnl >= 0 ? "pos" : "neg";
  const nCls = s.net_pnl >= 0 ? "pos" : "neg";
  const legTotalsHtml = legSums.map((ls) => {
    const cls = ls.net_pnl >= 0 ? "pos" : "neg";
    return `<td class="num ${cls}">${formatINR(ls.net_pnl, true)}</td>`;
  }).join("");

  el("tradeTableFoot").innerHTML = `
    <tr class="total-row">
      <td colspan="2">
        TOTAL (${s.total_trades}: <span class="pos">${s.wins}W</span> / <span class="neg">${s.losses}L</span>)
        <div style="font-size:11px;font-weight:500;">
          <span class="pos">Profit: ${formatINR(s.total_profit || 0, true)}</span> · <span class="neg">Loss: ${formatINR(s.total_loss || 0, false)}</span>
        </div>
      </td>
      ${legTotalsHtml}
      <td class="num ${gCls}">${formatINR(s.gross_pnl, true)}</td>
      <td class="num">${formatINR(s.total_charges)}</td>
      <td class="num ${nCls}">${formatINR(s.net_pnl, true)}</td>
      <td class="num">${formatINRCompact(s.est_margin)}</td>
      <td>${s.win_rate}% WR</td>
    </tr>
  `;

  tbody.querySelectorAll(".trade-row").forEach((row) => {
    row.addEventListener("click", () => {
      const detail = el(`detail-${row.dataset.idx}`);
      if (detail) detail.classList.toggle("hidden");
    });
  });
}

function renderBatchTable() {
  const thead = el("batchTableHead");
  const ivHeads = state.showIvDetails
    ? `<th class="num sortable" data-sort="avg_iv">IV %</th><th class="num sortable" data-sort="avg_ivp">IVP %</th><th class="num sortable" data-sort="avg_iv_hv">IV/HV</th>`
    : "";
  thead.innerHTML = `
    <tr>
      <th class="sortable" data-sort="symbol">Stock</th>
      <th>Group</th>
      <th class="num">Lot</th>
      <th class="num sortable" data-sort="est_margin">Margin / Cap</th>
      ${ivHeads}
      <th class="num sortable" data-sort="total_trades">Trades</th>
      <th class="num sortable" data-sort="wins">Wins</th>
      <th class="num sortable" data-sort="losses">Losses</th>
      <th class="num sortable" data-sort="total_profit">Net Profit</th>
      <th class="num sortable" data-sort="total_loss">Net Loss</th>
      <th class="num sortable" data-sort="gross_pnl">Gross</th>
      <th class="num sortable" data-sort="total_charges">Zerodha</th>
      <th class="num sortable" data-sort="net_pnl">Net P&amp;L</th>
      <th class="num sortable" data-sort="roi_pct">ROI %</th>
    </tr>
  `;
  thead.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.batchSortKey === key) state.batchSortDir *= -1;
      else { state.batchSortKey = key; state.batchSortDir = key === "symbol" ? 1 : -1; }
      renderBatchTable();
    });
  });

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

  const colSpanBatch = state.showIvDetails ? 16 : 13;
  const tbody = el("batchTableBody");
  tbody.innerHTML = rows.map((r, idx) => {
    const netCls = r.net_pnl >= 0 ? "pos" : "neg";
    const grossCls = r.gross_pnl >= 0 ? "pos" : "neg";
    const ivTxt = r.avg_iv != null ? `${r.avg_iv}%` : "—";
    const ivpTxt = r.avg_ivp != null ? `${Math.round(r.avg_ivp)}%` : "—";
    const ivHvTxt = r.avg_iv_hv != null ? `${r.avg_iv_hv}` : "—";

    const subTrades = (r.trades || []).map((t) => {
      const tCls = t.net_pnl >= 0 ? "pos" : "neg";
      if (state.batchIsCombo) {
        const legParts = (t.legs || []).map((c, li) => {
          if (!c) return `L${li + 1}: —`;
          const symTag = c.symbol && c.symbol !== r.symbol ? ` (${c.symbol})` : "";
          return `L${li + 1}${symTag}: ${formatINR(c.net_pnl, true)}`;
        }).join(" | ");
        return `
          <div class="sub-trade-item">
            <span><strong>${t.month}</strong> (${t.entry_date} → ${t.exit_date})</span>
            <span>${legParts}</span>
            <span class="${tCls}"><strong>${formatINR(t.net_pnl, true)}</strong> (${escapeHtml(t.exit_reason)})</span>
          </div>
        `;
      }
      const tIvNote = state.showIvDetails
        ? `<span>IV ${t.iv != null ? t.iv + "%" : "—"} (${t.ivp != null ? "P" + Math.round(t.ivp) : "—"}) · 10D ${t.trend_10d != null ? (t.trend_10d >= 0 ? "+" : "") + t.trend_10d + "%" : "—"}</span>`
        : "";
      return `
        <div class="sub-trade-item">
          <span><strong>${t.entry_date} → ${t.exit_date}</strong> (Exp ${t.expiry})</span>
          <span>Strike ${t.pe_strike}/${t.ce_strike} · CE ${t.ce_entry}→${t.ce_exit} | PE ${t.pe_entry}→${t.pe_exit}${t.rec_rounds_used ? ` · Long ${formatINR(t.long_net_pnl, true)} + Rec ${formatINR(t.rec_net_pnl, true)}` : ""}</span>
          ${tIvNote}
          <span class="${tCls}"><strong>${formatINR(t.net_pnl, true)}</strong> (${escapeHtml(t.exit_reason)})</span>
        </div>
      `;
    }).join("");

    const batchIvCells = state.showIvDetails
      ? `<td class="num">${ivTxt}</td><td class="num"><strong>${ivpTxt}</strong></td><td class="num">${ivHvTxt}</td>`
      : "";

    return `
      <tr class="trade-row" data-bidx="${idx}">
        <td><strong>${r.symbol}</strong></td>
        <td>${r.group}</td>
        <td class="num" title="${r.qty} qty">${r.lot_size}</td>
        <td class="num">${formatINRInt(r.est_margin)}</td>
        ${batchIvCells}
        <td class="num">${r.total_trades}</td>
        <td class="num pos">${r.wins}</td>
        <td class="num neg">${r.losses}</td>
        <td class="num pos">${formatINR(r.total_profit || 0, true)}</td>
        <td class="num neg">${formatINR(r.total_loss || 0, false)}</td>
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

  const totMargin = rows.reduce((a, r) => a + Number(r.est_margin || 0), 0);
  const totTrades = rows.reduce((a, r) => a + Number(r.total_trades || 0), 0);
  const totWins = rows.reduce((a, r) => a + Number(r.wins || 0), 0);
  const totLosses = rows.reduce((a, r) => a + Number(r.losses || 0), 0);
  const totProfit = rows.reduce((a, r) => a + Number(r.total_profit || 0), 0);
  const totLoss = rows.reduce((a, r) => a + Number(r.total_loss || 0), 0);
  const totGross = rows.reduce((a, r) => a + Number(r.gross_pnl || 0), 0);
  const totCharges = rows.reduce((a, r) => a + Number(r.total_charges || 0), 0);
  const totNet = rows.reduce((a, r) => a + Number(r.net_pnl || 0), 0);
  const totRoi = totMargin > 0 ? ((totNet / totMargin) * 100).toFixed(2) : "0.00";
  const totGrossCls = totGross >= 0 ? "pos" : "neg";
  const totNetCls = totNet >= 0 ? "pos" : "neg";

  el("batchTableFoot").innerHTML = `
    <tr class="total-row">
      <td colspan="3">TOTAL (${rows.length} stocks)</td>
      <td class="num">${formatINRInt(totMargin)}</td>
      ${state.showIvDetails ? `<td colspan="3"></td>` : ""}
      <td class="num">${totTrades}</td>
      <td class="num pos">${totWins}</td>
      <td class="num neg">${totLosses}</td>
      <td class="num pos">${formatINR(totProfit, true)}</td>
      <td class="num neg">${formatINR(totLoss, false)}</td>
      <td class="num ${totGrossCls}">${formatINR(totGross, true)}</td>
      <td class="num">${formatINR(totCharges)}</td>
      <td class="num ${totNetCls}">${formatINR(totNet, true)}</td>
      <td class="num ${totNetCls}">${totRoi}%</td>
    </tr>
  `;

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
