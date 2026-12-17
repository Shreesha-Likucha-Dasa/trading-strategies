"use strict";

const state = {
  meta: null,
  symbols: [],
  mode: "live",              // "live" | "backtest"
  liveStrategy: "auto",      // "auto" | "long" | "short"
  liveResult: null,          // current hero symbol result
  scanResults: null,         // full list from SCAN TOP LIQUID F&O
  showRunnerUps: false,
  btScope: "nifty50",
  btRawData: null,           // cached all_trades from last backtest run
  btFilter: "passed",        // "passed" | "all" | "hits" | "misses" | "long" | "short" | "filtered_out"
  btRenderedSummary: null,
};

const el = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatINR(val, withSign = false) {
  const num = Number(val || 0);
  const abs = Math.abs(num);
  const s = abs.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (num < 0) return `-₹${s}`;
  if (withSign && num > 0) return `+₹${s}`;
  return `₹${s}`;
}

function formatINRCompact(val, withSign = false) {
  const num = Number(val || 0);
  const abs = Math.abs(num);
  const sign = num < 0 ? "-" : (withSign && num > 0 ? "+" : "");
  if (abs >= 100000) return `${sign}₹${(abs / 100000).toFixed(2)} L`;
  return formatINR(num, withSign);
}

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

function showError(msg) {
  const b = el("errorBanner");
  if (!msg) {
    b.classList.add("hidden");
    b.textContent = "";
    return;
  }
  b.textContent = msg;
  b.classList.remove("hidden");
}

function setProgress(prefix, pct, title, sub) {
  el(`${prefix}ProgressCard`).classList.remove("hidden");
  el(`${prefix}ProgressFill`).style.width = `${Math.max(0, Math.min(100, Math.round(pct || 0)))}%`;
  el(`${prefix}ProgressPct`).textContent = `${Math.round(pct || 0)}%`;
  if (title) el(`${prefix}ProgressTitle`).textContent = title;
  if (sub) el(`${prefix}ProgressSub`).textContent = sub;
}

function hideProgress(prefix) {
  el(`${prefix}ProgressCard`).classList.add("hidden");
}

function setMode(mode) {
  state.mode = mode === "backtest" ? "backtest" : "live";
  if (window.location.hash !== `#${state.mode}`) {
    history.replaceState(null, "", `#${state.mode}`);
  }
  el("modeSegment").querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.mode === state.mode);
  });
  el("liveSection").classList.toggle("hidden", state.mode !== "live");
  el("backtestSection").classList.toggle("hidden", state.mode !== "backtest");
}

function applyMeta(meta, preserve = false) {
  const prevFrom = preserve ? el("btFromMonth").value : null;
  const prevTo = preserve ? el("btToMonth").value : null;

  state.meta = meta;
  if (meta.warning) {
    showError(meta.warning);
  } else {
    showError("");
  }
  if (!meta.total_files || meta.warning) {
    el("pathDrawer").classList.remove("hidden");
  }
  state.symbols = meta.symbols || [];
  const dirShort = (meta.bhav_dir || "").split("/").slice(-1)[0] || "Bhavcopy";
  const months = meta.months || [];
  const latestLabel = meta.latest_date || (months.length ? months[months.length - 1].label : "No data");
  const totalDays = Number(meta.total_files || 0).toLocaleString("en-IN");
  el("sourceSummary").textContent = months.length
    ? `${dirShort} · ${totalDays} days · Latest ${latestLabel}`
    : `${dirShort} · No Bhavcopy files found`;
  if (el("liveSnapshotTag")) {
    el("liveSnapshotTag").textContent = `Latest Bhavcopy: ${latestLabel}`;
  }
  el("bhavPathInput").value = meta.bhav_dir || "";

  const fSel = el("btFromMonth");
  const tSel = el("btToMonth");
  fSel.innerHTML = "";
  tSel.innerHTML = "";
  for (const m of months) {
    fSel.add(new Option(m.label, m.key));
    tSel.add(new Option(m.label, m.key));
  }
  if (months.length) {
    const defFrom = months.find((m) => m.key >= "2021-06")?.key || months[0].key;
    fSel.value = prevFrom && [...fSel.options].some((o) => o.value === prevFrom) ? prevFrom : defFrom;
    tSel.value = prevTo && [...tSel.options].some((o) => o.value === prevTo) ? prevTo : months[months.length - 1].key;
  }
}

/* ---------------- Symbol Comboboxes ---------------- */
function renderSymbolMenu(menuId, query, isLive) {
  const menu = el(menuId);
  const q = (query || "").trim().toUpperCase();
  let html = "";

  if (isLive) {
    if (!q || "SCAN TOP LIQUID F&O".includes(q) || "ALL".includes(q)) {
      html += `<div class="combo-group">Universe Scanner</div>`;
      html += `<div class="combo-item" data-val="SCAN TOP LIQUID F&O" data-scope="scan"><span>SCAN TOP LIQUID F&amp;O</span><span class="item-badge">Top Liquid Scanner</span></div>`;
    }
  } else {
    if (!q || "ALL NIFTY 50".includes(q) || "ALL F&O".includes(q)) {
      html += `<div class="combo-group">Batch Validation</div>`;
      if (!q || "ALL NIFTY 50".includes(q)) {
        html += `<div class="combo-item" data-val="ALL NIFTY 50" data-scope="nifty50"><span>ALL NIFTY 50</span><span class="item-badge">Batch</span></div>`;
      }
      if (!q || "ALL F&O".includes(q)) {
        html += `<div class="combo-item" data-val="ALL F&O" data-scope="all_stocks"><span>ALL F&amp;O</span><span class="item-badge">Batch</span></div>`;
      }
    }
  }

  const matches = state.symbols.filter((s) => s.symbol.includes(q));
  for (const grp of ["Index", "NIFTY 50", "F&O Stock"]) {
    const items = matches.filter((s) => s.group === grp);
    if (!items.length) continue;
    html += `<div class="combo-group">${grp} (${items.length})</div>`;
    for (const item of items.slice(0, 60)) {
      html += `<div class="combo-item" data-val="${escapeHtml(item.symbol)}" data-scope="single" data-grp="${escapeHtml(item.group)}"><span>${escapeHtml(item.symbol)}</span><span class="item-badge">${escapeHtml(item.group)}</span></div>`;
    }
  }
  menu.innerHTML = html || `<div class="combo-group">No matching symbol</div>`;
  menu.classList.remove("hidden");
}

function setBtScope(scope, explicitSym) {
  state.btScope = scope;
  el("btScopeSeg").querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.val === scope);
  });
  if (scope === "nifty50") {
    el("btSymbolInput").value = "ALL NIFTY 50";
    el("btSymTag").textContent = "Batch";
  } else if (scope === "all_stocks") {
    el("btSymbolInput").value = "ALL F&O";
    el("btSymTag").textContent = "Batch";
  } else {
    const sym = (explicitSym || el("btSymbolInput").value || "NIFTY").trim().toUpperCase();
    const clean = (sym === "ALL NIFTY 50" || sym === "ALL F&O") ? "NIFTY" : sym;
    el("btSymbolInput").value = clean;
    const found = state.symbols.find((s) => s.symbol === clean);
    el("btSymTag").textContent = found ? found.group : "Single";
  }
}

/* ---------------- LIVE TAB: Verdict & SVG Gauge ---------------- */
function computeEffectiveVerdict(item, focus, threshold) {
  const l = item.long || {};
  const s = item.short || {};
  let side = focus;
  if (focus === "auto") {
    const lEff = l.veto ? -1 : Number(l.score || 0);
    const sEff = s.veto ? -1 : Number(s.score || 0);
    side = lEff >= sEff ? "long" : "short";
  }
  const active = side === "long" ? l : s;
  const score = Number(active.score || 0);
  const veto = active.veto || null;
  const goAhead = !veto && score >= threshold;
  return { side, active, score, veto, goAhead };
}

function renderConvictionGauge(score, threshold, goAhead, side) {
  const wrap = el("liveGaugeWrap");
  const size = 176;
  const cx = size / 2;
  const cy = size / 2;
  const r = 72;
  const circ = 2 * Math.PI * r;
  const clamped = Math.max(0, Math.min(100, Number(score || 0)));
  const dash = (clamped / 100) * circ;

  const strokeColor = !goAhead
    ? "#64748b"
    : (side === "long" ? "#059669" : "#2563eb");

  // Threshold tick mark along circumference (-90deg top origin)
  const thAngle = ((Math.max(0, Math.min(100, threshold)) / 100) * 2 * Math.PI) - Math.PI / 2;
  const x1 = cx + (r - 9) * Math.cos(thAngle);
  const y1 = cy + (r - 9) * Math.sin(thAngle);
  const x2 = cx + (r + 9) * Math.cos(thAngle);
  const y2 = cy + (r + 9) * Math.sin(thAngle);

  wrap.innerHTML = `
    <svg viewBox="0 0 ${size} ${size}" width="176" height="176">
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#e5e7eb" stroke-width="11" />
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${strokeColor}" stroke-width="11"
        stroke-linecap="round"
        stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}"
        transform="rotate(-90 ${cx} ${cy})"
        style="transition: stroke-dasharray 0.35s ease, stroke 0.2s ease;" />
      <line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"
        stroke="#0f172a" stroke-width="2.5" stroke-linecap="round" />
      <text x="${cx}" y="${cy - 4}" text-anchor="middle" font-size="38" font-weight="750"
        fill="#111827" style="font-variant-numeric:tabular-nums;">${Math.round(clamped)}</text>
      <text x="${cx}" y="${cy + 18}" text-anchor="middle" font-size="11.5" font-weight="600" fill="#6b7280">
        / 100 · MIN ${threshold}
      </text>
    </svg>
  `;
}

function renderLiveHero(item) {
  state.liveResult = item;
  el("liveIdleHint").classList.add("hidden");
  const card = el("liveHeroCard");
  card.classList.remove("hidden", "verdict-long", "verdict-short", "verdict-wait");

  const threshold = Number(el("liveThreshSlider").value || 78);
  const { side, active, score, veto, goAhead } = computeEffectiveVerdict(item, state.liveStrategy, threshold);

  renderConvictionGauge(score, threshold, goAhead, side);

  const badge = el("liveVerdictBadge");
  badge.className = "verdict-badge";
  if (goAhead) {
    if (side === "long") {
      card.classList.add("verdict-long");
      badge.classList.add("long");
      badge.textContent = "GO AHEAD · LONG STRADDLE";
    } else {
      card.classList.add("verdict-short");
      badge.classList.add("short");
      badge.textContent = "GO AHEAD · SHORT STRADDLE";
    }
  } else {
    card.classList.add("verdict-wait");
    badge.classList.add("wait");
    badge.textContent = "NO TRADE · WAIT";
  }

  const m = item.metrics || {};
  const research = item.research || {};
  const mandateEl = el("liveMandatePill");
  if (side === "long" && research.exit_mandate) {
    mandateEl.textContent = research.exit_mandate;
    mandateEl.classList.remove("hidden");
  } else {
    mandateEl.classList.add("hidden");
  }

  el("liveHeroTitle").textContent = `${item.symbol} · ₹${Number(m.spot || 0).toLocaleString("en-IN")}`;
  el("liveHeroDate").textContent = `Snapshot ${item.as_of_date} · Lot ${m.lot_size || 1}`;

  if (veto) {
    el("liveHeroSub").textContent = `${veto} — Capital protection override active.`;
  } else if (!goAhead) {
    el("liveHeroSub").textContent = `Score ${score} < Threshold ${threshold} (${side === "long" ? "Long Straddle" : "Short Straddle"}) — Standing aside protects capital.`;
  } else {
    const prem = active.straddle_pct != null ? `${active.straddle_pct}% straddle debit/credit` : "";
    el("liveHeroSub").textContent = `${side === "long" ? "Asymmetric expansion edge detected" : "Mean-reverting theta overpricing edge detected"} · ${prem}`;
  }

  const execStrip = el("liveExecStrip");
  if (goAhead) {
    execStrip.classList.remove("hidden");
    el("execStrike").textContent = `${active.atm_strike} ATM (CE ₹${active.ce_close} / PE ₹${active.pe_close})`;
    el("execExpiry").textContent = `${active.expiry} (${active.cal_dte} cal / ${active.td_dte} trd DTE)`;
    const ivpTxt = active.ivp_252 != null ? `IVP ${active.ivp_252}%` : "IVP —";
    const ratioTxt = active.iv_hv20 != null ? `${active.iv_hv20}× HV20` : "—";
    el("execIvHv").textContent = `${ivpTxt} · IV/HV ${ratioTxt}`;
    el("execFormula").textContent = side === "long"
      ? (research.exit_mandate
        ? `SL -25% · Lock +2% at +15% · Trail 12% · Exit 15:15 Pre-Event`
        : `SL -25% · Lock +2% at +15% · Trail 12% · Target +40%/IVP75 · Exit ${Math.max(10, Math.round(0.5 * active.td_dte))}-DTE`)
      : `Per-Leg SL X+0.75Y · Whipsaw MTC · Target 40% Credit`;
  } else {
    execStrip.classList.add("hidden");
  }

  // Deep Research Dossier (renders inside collapsed container)
  const pillars = active.pillars || [];
  el("livePillarList").innerHTML = pillars.map((p) => {
    const pct = Math.max(0, Math.min(100, (Number(p.pts || 0) / Math.max(1, Number(p.max || 1))) * 100));
    const col = pct >= 70 ? "#059669" : (pct >= 45 ? "#2563eb" : "#64748b");
    return `
      <div class="pillar-row">
        <div class="pillar-head">
          <span class="pillar-name">${escapeHtml(p.name)}</span>
          <span class="pillar-pts">${p.pts} / ${p.max} pts</span>
        </div>
        <div class="pillar-bar-bg"><div class="pillar-bar-fill" style="width:${pct.toFixed(1)}%;background:${col};"></div></div>
        <div class="pillar-note">${escapeHtml(p.detail || "")}</div>
      </div>
    `;
  }).join("");

  const vetoList = el("liveVetoList");
  const tagsHtml = [];
  if (veto) tagsHtml.push(`<span class="veto-pill">${escapeHtml(veto)}</span>`);
  for (const w of active.warnings || []) {
    tagsHtml.push(`<span class="warn-pill">${escapeHtml(w)}</span>`);
  }
  for (const e of active.edges || []) {
    tagsHtml.push(`<span class="edge-pill">${escapeHtml(e)}</span>`);
  }
  vetoList.innerHTML = tagsHtml.join("");

  // Catalyst & News section
  const notes = (research.notes || []).map((n) => `<div>• ${escapeHtml(n)}</div>`).join("");
  const banTxt = research.is_banned
    ? `<strong style="color:#dc2626;">NSE F&amp;O BAN: YES (Blocked)</strong>`
    : `<span style="color:#059669;">NSE F&amp;O Ban: Clear (${escapeHtml(research.ban_status || "live")})</span>`;
  el("liveCatalystMeta").innerHTML = `${banTxt}${notes}`;

  const gBox = el("liveGeminiBox");
  if (research.gemini && Array.isArray(research.gemini.thesis_bullets)) {
    gBox.classList.remove("hidden");
    gBox.innerHTML = `<strong>Gemini Catalyst Thesis:</strong><br/>` +
      research.gemini.thesis_bullets.map((b) => `• ${escapeHtml(b)}`).join("<br/>") +
      (research.gemini.risk_flag ? `<div style="margin-top:4px;"><em>Risk:</em> ${escapeHtml(research.gemini.risk_flag)}</div>` : "");
  } else {
    gBox.classList.add("hidden");
  }

  const headlines = research.headlines || [];
  el("liveNewsList").innerHTML = headlines.length
    ? headlines.map((h) => `
        <li class="news-item">
          <a href="${escapeHtml(h.url || "#")}" target="_blank" rel="noopener noreferrer">${escapeHtml(h.title)}</a>
          <div class="news-sub">
            <span class="cat-tag">${escapeHtml(h.tag || "NEWS")}</span>
            <span>${escapeHtml(h.source || "")}</span>
            <span>${escapeHtml(h.published || "")}</span>
          </div>
        </li>
      `).join("")
    : `<li class="news-item" style="color:var(--text-muted);">No live headlines fetched (running strictly on offline Bhavcopy &amp; cached NSE calendars).</li>`;
}

function renderScanTable() {
  const scan = state.scanResults;
  if (!scan) return;
  const card = el("scanResultsCard");
  card.classList.remove("hidden");

  const threshold = Number(el("liveThreshSlider").value || 78);
  const rows = (scan.candidates || []).map((item) => {
    const ev = computeEffectiveVerdict(item, state.liveStrategy, threshold);
    return { item, ...ev };
  });
  rows.sort((a, b) => Number(b.goAhead) - Number(a.goAhead) || b.score - a.score);

  const passing = rows.filter((r) => r.goAhead);
  const runnerUps = rows.filter((r) => !r.goAhead).slice(0, 5);
  const runnerBtn = el("toggleRunnerUpsBtn");
  runnerBtn.classList.toggle("hidden", runnerUps.length === 0);
  runnerBtn.textContent = state.showRunnerUps ? "Hide Runner-Ups" : `Show Top ${runnerUps.length} Runner-Ups`;

  el("scanCardTitle").textContent = passing.length
    ? `${passing.length} High-Conviction Setup${passing.length > 1 ? "s" : ""} (Score ≥ ${threshold})`
    : `Scan Complete · ${rows.length} Liquid F&O Names`;
  el("scanCardMeta").textContent = `Snapshot ${scan.as_of_date} · Click any row to load into Hero Verdict Gauge`;

  const emptyCard = el("scanEmptyCard");
  emptyCard.classList.toggle("hidden", passing.length > 0);
  el("scanEmptyTitle").textContent = `0 stocks pass Score ≥ ${threshold} today — Standing aside protects capital`;

  const displayRows = passing.length ? (state.showRunnerUps ? [...passing, ...runnerUps] : passing) : (state.showRunnerUps ? runnerUps : []);
  el("scanTableWrap").classList.toggle("hidden", displayRows.length === 0);

  el("scanTableBody").innerHTML = displayRows.map((r) => {
    const it = r.item;
    const act = r.active;
    const m = it.metrics || {};
    const badge = r.goAhead
      ? `<span class="status-pill ${r.side === "long" ? "sig-long" : "sig-short"}">GO · ${r.side.toUpperCase()}</span>`
      : `<span class="status-pill status-wait">${r.veto ? "VETO" : "NO TRADE"}</span>`;
    const setupTag = it.research?.exit_mandate
      ? `<span class="warn-pill">Pre-Earnings</span>`
      : ((act.edges && act.edges[0]) || (r.veto || "Quant Signal"));
    return `
      <tr class="trade-row scan-pick" data-sym="${escapeHtml(it.symbol)}">
        <td><strong>${escapeHtml(it.symbol)}</strong></td>
        <td>${badge}</td>
        <td class="num"><strong>${r.score}</strong></td>
        <td class="num">${Number(m.spot || 0).toLocaleString("en-IN")} <span style="color:#6b7280;font-size:11px;">/ ${act.atm_strike}</span></td>
        <td>${act.expiry} (${act.cal_dte}D)</td>
        <td class="num">${act.straddle_pct != null ? act.straddle_pct + "%" : "—"}</td>
        <td class="num">${act.ivp_252 != null ? act.ivp_252 + "%" : "—"}</td>
        <td class="num">${act.iv_hv20 != null ? act.iv_hv20 + "×" : "—"}</td>
        <td class="num">${act.implied_move_ratio != null ? act.implied_move_ratio + "×" : "—"}</td>
        <td>${typeof setupTag === "string" && setupTag.includes("<span") ? setupTag : escapeHtml(setupTag)}</td>
      </tr>
    `;
  }).join("");

  el("scanTableBody").querySelectorAll("tr.scan-pick").forEach((tr) => {
    tr.addEventListener("click", () => {
      const sym = tr.dataset.sym;
      const found = (scan.candidates || []).find((x) => x.symbol === sym);
      if (found) {
        renderLiveHero(found);
        el("liveHeroCard").scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });
  });
}

function reapplyLiveThreshold() {
  const v = el("liveThreshSlider").value;
  el("liveThreshVal").textContent = v;
  if (state.liveResult) renderLiveHero(state.liveResult);
  if (state.scanResults) renderScanTable();
}

async function runLiveAnalyze(modeOverride = null) {
  showError(null);
  const symInput = (el("liveSymbolInput").value || "NIFTY").trim().toUpperCase();
  const isScan = modeOverride === "scan"
    || (modeOverride !== "single" && (symInput === "SCAN TOP LIQUID F&O" || symInput === "SCAN" || symInput === "ALL"));
  const runBtn = el("liveRunBtn");
  const scanBtn = el("liveScanBtn");
  const prevRunTxt = runBtn.textContent;
  const prevScanTxt = scanBtn.textContent;
  runBtn.disabled = true;
  scanBtn.disabled = true;
  runBtn.textContent = isScan ? "Check Stock" : "Checking...";
  scanBtn.textContent = isScan ? "Scanning..." : "Scan Top 40 F&O";
  el("liveIdleHint").classList.add("hidden");
  const threshold = Number(el("liveThreshSlider").value || 78);
  const includeNews = Boolean(el("liveNewsToggle").checked);

  try {
    if (isScan) {
      el("scanResultsCard").classList.add("hidden");
      setProgress("live", 5, "Scanning Top 40 Liquid F&O Stocks...", "Loading Bhavcopy snapshot & checking NSE filters...");
      const startRes = await fetch("./api/live_scan_start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          strategy_focus: state.liveStrategy,
          threshold,
          include_news: includeNews,
          top_limit: 40,
        }),
      });
      let job = await startRes.json();
      if (!startRes.ok || job.error) throw new Error(job.error || "Live scan failed");

      while (job.status === "running") {
        setProgress("live", job.pct || 0, "Scanning Top 40 Liquid F&O Stocks...", job.message || "");
        await new Promise((r) => setTimeout(r, 250));
        const stRes = await fetch(`./api/live_scan_status?job_id=${encodeURIComponent(job.job_id)}`);
        job = await stRes.json();
        if (!stRes.ok || job.status === "error") throw new Error(job.error || "Live scan error");
      }
      state.scanResults = job.result;
      renderScanTable();
      if (job.result?.candidates?.length) {
        const sorted = [...job.result.candidates].map((c) => ({ c, ev: computeEffectiveVerdict(c, state.liveStrategy, threshold) }))
          .sort((a, b) => Number(b.ev.goAhead) - Number(a.ev.goAhead) || b.ev.score - a.ev.score);
        renderLiveHero(sorted[0].c);
      }
    } else {
      const targetSym = symInput === "SCAN TOP LIQUID F&O" ? "NIFTY" : symInput;
      el("scanResultsCard").classList.add("hidden");
      setProgress("live", 8, `Checking ${targetSym} Conviction Score...`, "Starting analysis...");
      const startRes = await fetch("./api/live_analyze_start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol: targetSym,
          strategy_focus: state.liveStrategy,
          threshold,
          include_news: includeNews,
        }),
      });
      let job = await startRes.json();
      if (!startRes.ok || job.error) throw new Error(job.error || "Analysis start failed");

      while (job.status === "running") {
        setProgress("live", job.pct || 10, `Checking ${targetSym} Conviction Score...`, job.message || "");
        await new Promise((r) => setTimeout(r, 180));
        const stRes = await fetch(`./api/live_analyze_status?job_id=${encodeURIComponent(job.job_id)}`);
        job = await stRes.json();
        if (!stRes.ok || job.status === "error") throw new Error(job.error || "Analysis failed");
      }
      state.scanResults = null;
      renderLiveHero(job.result);
    }
  } catch (err) {
    showError(err.message);
    if (!state.liveResult && !state.scanResults) {
      el("liveIdleHint").classList.remove("hidden");
    }
  } finally {
    hideProgress("live");
    runBtn.disabled = false;
    scanBtn.disabled = false;
    runBtn.textContent = prevRunTxt;
    scanBtn.textContent = prevScanTxt;
  }
}

/* ---------------- BACKTEST TAB: Instant Re-Filter & SVG Charts ---------------- */
function summarizeTradeSlice(trades) {
  const n = trades.length;
  if (!n) {
    return { total_trades: 0, wins: 0, losses: 0, win_rate: 0, net_pnl: 0, expectancy: 0, profit_factor: null, max_drawdown: 0, total_profit: 0, total_loss: 0 };
  }
  let net = 0, prof = 0, loss = 0, wins = 0, cum = 0, peak = 0, dd = 0;
  for (const t of trades) {
    const p = Number(t.net_pnl || 0);
    net += p;
    if (p > 0) { wins += 1; prof += p; } else { loss += p; }
    cum += p;
    if (cum > peak) peak = cum;
    dd = Math.max(dd, peak - cum);
  }
  const pf = loss < 0 ? Number((prof / Math.abs(loss)).toFixed(2)) : null;
  return {
    total_trades: n,
    wins,
    losses: n - wins,
    win_rate: Number(((wins / n) * 100).toFixed(1)),
    net_pnl: Number(net.toFixed(2)),
    expectancy: Number((net / n).toFixed(2)),
    profit_factor: pf,
    max_drawdown: Number(dd.toFixed(2)),
    total_profit: Number(prof.toFixed(2)),
    total_loss: Number(loss.toFixed(2)),
  };
}

function recomputeAndRenderBacktest() {
  const raw = state.btRawData;
  if (!raw) return;
  const threshold = Number(el("btThreshSlider").value || 0);
  el("btThreshVal").textContent = String(threshold);

  const allTrades = raw.all_trades || [];
  const passed = [];
  const skipped = [];
  for (const t of allTrades) {
    if (Number(t.score || 0) >= threshold) passed.push(t);
    else skipped.push(t);
  }

  const sm = summarizeTradeSlice(passed);
  const base = summarizeTradeSlice(allTrades);
  const savedLosses = skipped.filter((t) => Number(t.net_pnl || 0) < 0);
  const capitalSaved = Math.abs(savedLosses.reduce((a, t) => a + Number(t.net_pnl || 0), 0));
  sm.capital_saved = Number(capitalSaved.toFixed(2));
  base.capital_saved = 0;

  // Calibration buckets across all_trades
  const bucketsDef = [
    { label: "<50", min: 0, max: 50 },
    { label: "50–60", min: 50, max: 60 },
    { label: "60–70", min: 60, max: 70 },
    { label: "70–80", min: 70, max: 80 },
    { label: "80–90", min: 80, max: 90 },
    { label: "90+", min: 90, max: 101 },
  ];
  const calibration = bucketsDef.map((b) => {
    const sub = allTrades.filter((t) => t.score >= b.min && t.score < b.max);
    const s = summarizeTradeSlice(sub);
    return { ...b, trades: s.total_trades, wins: s.wins, win_rate: s.win_rate, expectancy: s.expectancy, profit_factor: s.profit_factor, net_pnl: s.net_pnl };
  });

  // In-Sample (2021-2024) vs Out-of-Sample (2025-2026)
  const isTrades = passed.filter((t) => t.month <= "2024-12");
  const oosTrades = passed.filter((t) => t.month >= "2025-01");
  const isVsOos = {
    in_sample: summarizeTradeSlice(isTrades),
    out_of_sample: summarizeTradeSlice(oosTrades),
  };

  state.btRenderedSummary = { sm, base, calibration, isVsOos, passed, threshold };

  // KPIs
  el("btKpiNet").textContent = formatINR(sm.net_pnl, true);
  el("btKpiNet").className = `kpi-value ${sm.net_pnl >= 0 ? "pos" : "neg"}`;
  el("btKpiNetSub").textContent = `Baseline (All ${base.total_trades}): ${formatINRCompact(base.net_pnl, true)}`;
  const netDiff = sm.net_pnl - base.net_pnl;
  el("btKpiNetDelta").textContent = `Alpha vs Baseline: ${formatINRCompact(netDiff, true)}`;

  const wrLift = (sm.win_rate - base.win_rate).toFixed(1);
  el("btKpiWr").textContent = `${sm.win_rate}%`;
  el("btKpiWr").className = `kpi-value ${sm.win_rate >= base.win_rate ? "pos" : ""}`;
  el("btKpiWrLift").textContent = `Baseline ${base.win_rate}% → ${sm.win_rate}% (${Number(wrLift) >= 0 ? "+" : ""}${wrLift} pts)`;
  el("btKpiHitsMisses").textContent = `${sm.wins} Hits / ${sm.losses} Misses (${skipped.length} No-Trade)`;

  el("btKpiExp").textContent = formatINR(sm.expectancy, true);
  el("btKpiExp").className = `kpi-value ${sm.expectancy >= 0 ? "pos" : "neg"}`;
  el("btKpiPf").textContent = `Profit Factor ${sm.profit_factor != null ? sm.profit_factor : "∞"} (Base PF ${base.profit_factor != null ? base.profit_factor : "∞"})`;
  el("btKpiWinLossSum").textContent = `Wins +${formatINRCompact(sm.total_profit)} · Losses ${formatINRCompact(sm.total_loss)}`;

  el("btKpiDd").textContent = formatINRCompact(sm.max_drawdown);
  el("btKpiSaved").textContent = `Capital Saved: +${formatINRCompact(capitalSaved)}`;
  el("btKpiSavedNote").textContent = `${savedLosses.length} losing setups skipped as NO TRADE`;

  el("btChartMeta").textContent = `${raw.scope_label} · ${raw.strategy_mode.toUpperCase()} · ${raw.exit_mode} · Score ≥ ${threshold}`;

  renderDualCumulativeChart(allTrades, threshold);
  renderCalibrationChart(calibration, threshold);
  renderIsOosStrip(isVsOos);
  renderBacktestLogTable(allTrades, threshold);
}

function renderDualCumulativeChart(allTrades, threshold) {
  const wrap = el("btEquityWrap");
  if (!allTrades.length) {
    wrap.innerHTML = `<div style="padding:50px;text-align:center;color:#9ca3af;">No trades in range.</div>`;
    return;
  }
  // Aggregate chronologically by month for crisp smooth curve
  const byM = {};
  for (const t of allTrades) {
    const m = t.month;
    if (!byM[m]) byM[m] = { month: m, sig: 0, base: 0, cnt: 0 };
    byM[m].base += Number(t.net_pnl || 0);
    if (t.score >= threshold) {
      byM[m].sig += Number(t.net_pnl || 0);
      byM[m].cnt += 1;
    }
  }
  const months = Object.keys(byM).sort();
  let cSig = 0, cBase = 0;
  const pts = months.map((m) => {
    cSig = Number((cSig + byM[m].sig).toFixed(2));
    cBase = Number((cBase + byM[m].base).toFixed(2));
    return { month: m, sig: cSig, base: cBase, mSig: byM[m].sig, cnt: byM[m].cnt };
  });

  const W = 640, H = 220, padL = 58, padR = 16, padT = 14, padB = 26;
  const allVals = [0, ...pts.map((p) => p.sig), ...pts.map((p) => p.base)];
  const minV = Math.min(...allVals);
  const maxV = Math.max(...allVals);
  const span = Math.max(1, maxV - minV);
  const xAt = (i) => padL + (pts.length === 1 ? 0.5 : i / (pts.length - 1)) * (W - padL - padR);
  const yAt = (v) => padT + (1 - (v - minV) / span) * (H - padT - padB);

  const lineSig = pts.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.sig).toFixed(1)}`).join(" ");
  const lineBase = pts.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.base).toFixed(1)}`).join(" ");
  const y0 = yAt(0).toFixed(1);
  const areaSig = `${xAt(0).toFixed(1)},${y0} ${lineSig} ${xAt(pts.length - 1).toFixed(1)},${y0}`;
  const lastSig = pts[pts.length - 1].sig;
  const strokeCol = lastSig >= 0 ? "#059669" : "#dc2626";
  const fillCol = lastSig >= 0 ? "rgba(5,150,105,0.10)" : "rgba(220,38,38,0.10)";

  const dots = pts.map((p, i) => `
    <circle cx="${xAt(i).toFixed(1)}" cy="${yAt(p.sig).toFixed(1)}" r="3.2" fill="${strokeCol}" class="eq-dot" data-i="${i}" style="cursor:pointer;" />
  `).join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="100%" style="overflow:visible;">
      <line x1="${padL}" y1="${y0}" x2="${W - padR}" y2="${y0}" stroke="#d1d5db" stroke-dasharray="3,3" />
      <text x="${padL - 8}" y="${padT + 8}" text-anchor="end" font-size="10.5" fill="#6b7280">${formatINRCompact(maxV)}</text>
      <text x="${padL - 8}" y="${H - padB}" text-anchor="end" font-size="10.5" fill="#6b7280">${formatINRCompact(minV)}</text>
      <polygon points="${areaSig}" fill="${fillCol}" />
      <polyline points="${lineBase}" fill="none" stroke="#9ca3af" stroke-width="1.8" stroke-dasharray="4,3" />
      <polyline points="${lineSig}" fill="none" stroke="${strokeCol}" stroke-width="2.4" />
      ${dots}
      <text x="${padL}" y="${H - 6}" font-size="10.5" fill="#6b7280">${pts[0].month}</text>
      <text x="${W - padR}" y="${H - 6}" text-anchor="end" font-size="10.5" fill="#6b7280">${pts[pts.length - 1].month}</text>
    </svg>
    <div class="chart-tooltip hidden" id="btEqTip"></div>
  `;

  const tip = el("btEqTip");
  wrap.querySelectorAll(".eq-dot").forEach((dot) => {
    dot.addEventListener("mouseenter", () => {
      const p = pts[Number(dot.dataset.i)];
      tip.innerHTML = `<strong>${p.month}</strong> (${p.cnt} trades)<br/>Signal Cum: ${formatINR(p.sig, true)}<br/>Baseline Cum: ${formatINR(p.base, true)}`;
      tip.style.left = `${(Number(dot.getAttribute("cx")) / W) * 100}%`;
      tip.style.top = `${(Number(dot.getAttribute("cy")) / H) * 100}%`;
      tip.classList.remove("hidden");
    });
    dot.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  });
}

function renderCalibrationChart(buckets, threshold) {
  const wrap = el("btCalibWrap");
  const W = 410, H = 172, padL = 32, padR = 10, padT = 18, padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const barW = plotW / buckets.length;

  const bars = buckets.map((b, i) => {
    const x = padL + i * barW + 8;
    const bw = Math.max(16, barW - 16);
    const h = b.trades ? Math.max(3, (b.win_rate / 100) * plotH) : 0;
    const y = padT + plotH - h;
    const active = b.max > threshold;
    const fill = !active ? "#cbd5e1" : (b.expectancy >= 0 ? "#059669" : "#2563eb");
    const lblY = Math.max(11, y - 4);
    return `
      <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="5" fill="${fill}">
        <title>${b.label}: ${b.win_rate}% WR (${b.trades} trades), Exp ${formatINR(b.expectancy, true)}</title>
      </rect>
      <text x="${(x + bw / 2).toFixed(1)}" y="${lblY.toFixed(1)}" text-anchor="middle" font-size="10" font-weight="600" fill="#111827">
        ${b.trades ? Math.round(b.win_rate) + "%" : "—"}
      </text>
      <text x="${(x + bw / 2).toFixed(1)}" y="${H - 18}" text-anchor="middle" font-size="10.5" font-weight="600" fill="#374151">${b.label}</text>
      <text x="${(x + bw / 2).toFixed(1)}" y="${H - 5}" text-anchor="middle" font-size="9.5" fill="#6b7280">n=${b.trades}</text>
    `;
  }).join("");

  wrap.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="100%">
      <line x1="${padL}" y1="${padT + plotH * 0.5}" x2="${W - padR}" y2="${padT + plotH * 0.5}" stroke="#e5e7eb" stroke-dasharray="3,3" />
      <text x="${padL - 5}" y="${padT + plotH * 0.5 + 3}" text-anchor="end" font-size="9.5" fill="#9ca3af">50%</text>
      <line x1="${padL}" y1="${padT + plotH}" x2="${W - padR}" y2="${padT + plotH}" stroke="#d1d5db" />
      ${bars}
    </svg>
  `;
}

function renderIsOosStrip(isVsOos) {
  const ins = isVsOos.in_sample || {};
  const oos = isVsOos.out_of_sample || {};
  el("btIsOosStrip").innerHTML = `
    <div class="is-oos-box">
      <strong>In-Sample (2021–2024)</strong>
      <div>${ins.total_trades || 0} trades · ${ins.win_rate || 0}% WR · PF ${ins.profit_factor ?? "—"}</div>
      <div class="${(ins.net_pnl || 0) >= 0 ? "pos" : "neg"}">Net ${formatINRCompact(ins.net_pnl || 0, true)} (Exp ${formatINR(ins.expectancy || 0, true)})</div>
    </div>
    <div class="is-oos-box">
      <strong>Out-of-Sample (2025–2026)</strong>
      <div>${oos.total_trades || 0} trades · ${oos.win_rate || 0}% WR · PF ${oos.profit_factor ?? "—"}</div>
      <div class="${(oos.net_pnl || 0) >= 0 ? "pos" : "neg"}">Net ${formatINRCompact(oos.net_pnl || 0, true)} (Exp ${formatINR(oos.expectancy || 0, true)})</div>
    </div>
  `;
}

function renderBacktestLogTable(allTrades, threshold) {
  const q = (el("btLogSearch").value || "").trim().toUpperCase();
  const f = state.btFilter;

  const filtered = allTrades.filter((t) => {
    if (q && !t.symbol.includes(q)) return false;
    const isPassed = Number(t.score || 0) >= threshold;
    if (f === "passed" && !isPassed) return false;
    if (f === "filtered_out" && isPassed) return false;
    if (f === "hits" && (!isPassed || t.net_pnl <= 0)) return false;
    if (f === "misses" && (!isPassed || t.net_pnl > 0)) return false;
    if (f === "long" && t.strategy_side !== "long") return false;
    if (f === "short" && t.strategy_side !== "short") return false;
    return true;
  });

  const shown = filtered.slice(0, 250);
  el("btLogMeta").textContent = `Showing ${shown.length} of ${filtered.length} matching rows · Click any row to expand metrics`;

  const tbody = el("btTableBody");
  tbody.innerHTML = shown.map((t, idx) => {
    const netCls = t.net_pnl >= 0 ? "pos" : "neg";
    const isPassed = Number(t.score || 0) >= threshold;
    const outPill = !isPassed
      ? `<span class="status-pill status-wait">NO TRADE (${t.net_pnl > 0 ? "Missed" : "Saved"})</span>`
      : (t.net_pnl > 0
        ? `<span class="status-pill status-hit">HIT</span>`
        : `<span class="status-pill status-miss">MISS</span>`);
    const sigPill = `<span class="status-pill ${t.strategy_side === "long" ? "sig-long" : "sig-short"}">${escapeHtml(t.signal_label)}</span>`;

    return `
      <tr class="trade-row" data-r="${idx}">
        <td>${t.entry_date}</td>
        <td><strong>${escapeHtml(t.symbol)}</strong></td>
        <td>${sigPill}</td>
        <td class="num"><strong>${t.score}</strong></td>
        <td>${t.strike} · ${t.expiry}</td>
        <td class="num">${formatINR(t.entry_value)}</td>
        <td class="num">${t.peak_mtm_pct >= 0 ? "+" : ""}${t.peak_mtm_pct}%</td>
        <td>${t.exit_date} · ${escapeHtml(t.exit_reason)}</td>
        <td class="num ${netCls}" style="font-weight:600;">${formatINR(t.net_pnl, true)}</td>
        <td>${outPill}</td>
      </tr>
      <tr class="detail-row hidden" id="btRowDet_${idx}">
        <td colspan="10">
          <div class="detail-grid">
            <span><strong>Spot:</strong> ${t.spot_entry} → ${t.spot_exit}</span>
            <span><strong>IV / IVP(252d):</strong> ${t.iv != null ? t.iv + "%" : "—"} / ${t.ivp != null ? t.ivp + "%" : "—"}</span>
            <span><strong>HV20 &amp; IV/HV:</strong> ${t.hv20 != null ? t.hv20 + "%" : "—"} (${t.iv_hv != null ? t.iv_hv + "×" : "—"})</span>
            <span><strong>ATR Squeeze Rank:</strong> ${t.atr_pct_rank != null ? t.atr_pct_rank + "%" : "—"}</span>
            <span><strong>Implied / Realized Move:</strong> ${t.implied_move_ratio != null ? t.implied_move_ratio + "×" : "—"}</span>
            <span><strong>Gross / Zerodha:</strong> ${formatINR(t.gross_pnl, true)} / ${formatINR(t.charges_total)}</span>
          </div>
        </td>
      </tr>
    `;
  }).join("");

  tbody.querySelectorAll("tr.trade-row").forEach((tr) => {
    tr.addEventListener("click", () => {
      const det = el(`btRowDet_${tr.dataset.r}`);
      if (det) det.classList.toggle("hidden");
    });
  });
}

async function runBacktestValidation() {
  showError(null);
  const btn = el("btRunBtn");
  const prevTxt = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Running...";
  el("btIdleHint").classList.add("hidden");
  setProgress("bt", 5, "Starting 2021–2026 validation...", "Submitting job...");

  const rawSym = (el("btSymbolInput").value || "").trim().toUpperCase();
  const scope = rawSym === "ALL NIFTY 50" ? "nifty50" : (rawSym === "ALL F&O" ? "all_stocks" : state.btScope);
  const symbol = scope === "single" ? rawSym : scope;

  try {
    const startRes = await fetch("./api/signal_backtest_start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scope,
        symbol,
        from_month: el("btFromMonth").value,
        to_month: el("btToMonth").value,
        lots: Math.max(1, parseInt(el("btLotsInput").value || "1", 10)),
        strategy_mode: el("btStrategySelect").value,
        exit_mode: el("btExitModeSelect").value,
      }),
    });
    let job = await startRes.json();
    if (!startRes.ok || job.error) throw new Error(job.error || "Backtest start failed");

    while (job.status === "running") {
      setProgress("bt", job.pct || 0, "Running 2021–2026 validation...", job.message || "");
      await new Promise((r) => setTimeout(r, 250));
      const stRes = await fetch(`./api/signal_backtest_status?job_id=${encodeURIComponent(job.job_id)}`);
      job = await stRes.json();
      if (!stRes.ok || job.status === "error") throw new Error(job.error || "Backtest error");
    }

    state.btRawData = job.result;
    el("btResultsArea").classList.remove("hidden");
    recomputeAndRenderBacktest();
  } catch (err) {
    showError(err.message);
    if (!state.btRawData) el("btIdleHint").classList.remove("hidden");
  } finally {
    hideProgress("bt");
    btn.disabled = false;
    btn.textContent = prevTxt;
  }
}

/* ---------------- Event Binding & Bootstrap ---------------- */
function bindEvents() {
  el("modeSegment").querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => setMode(b.dataset.mode));
  });

  el("togglePathBtn").addEventListener("click", () => {
    el("pathDrawer").classList.toggle("hidden");
    el("pathError").classList.add("hidden");
  });
  el("cancelPathBtn").addEventListener("click", () => el("pathDrawer").classList.add("hidden"));
  initDownloadControls(applyMeta);
  el("pathForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    showError(null);
    try {
      const res = await fetch("./api/path", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bhav_dir: el("bhavPathInput").value.trim() }),
      });
      const data = await res.json();
      if (!res.ok || data.error) throw new Error(data.error || "Failed to load folder");
      applyMeta(data);
      el("pathDrawer").classList.add("hidden");
    } catch (err) {
      el("pathError").textContent = err.message;
      el("pathError").classList.remove("hidden");
    }
  });

  el("syncBannerCloseBtn").addEventListener("click", () => el("syncStatusBanner").classList.add("hidden"));

  el("refreshDataBtn").addEventListener("click", async () => {
    const rBtn = el("refreshDataBtn");
    rBtn.disabled = true;
    rBtn.textContent = "Syncing...";
    showError(null);
    el("syncStatusBanner").classList.add("hidden");
    setProgress("sync", 5, "Checking & downloading missing NSE Bhavcopy...", "Scanning local Bhavcopy folder...");
    try {
      const startRes = await fetch("./api/refresh_sync_start", { method: "POST", body: "{}" });
      let job = await startRes.json();
      if (!startRes.ok || job.error) throw new Error(job.error || "Sync start failed");

      while (job.status === "running") {
        setProgress("sync", job.pct || 8, "Syncing NSE F&O Bhavcopy...", job.message || "");
        await new Promise((r) => setTimeout(r, 250));
        const stRes = await fetch(`./api/refresh_sync_status?job_id=${encodeURIComponent(job.job_id)}`);
        job = await stRes.json();
        if (!stRes.ok || job.status === "error") throw new Error(job.error || "Sync failed");
      }

      const payload = job.result || {};
      if (payload.meta) applyMeta(payload.meta, true);
      const sync = payload.sync || {};
      showSyncBanner(sync.status || "info", sync.summary || "Folder refreshed.");
    } catch (err) {
      showError(err.message);
    } finally {
      hideProgress("sync");
      rBtn.disabled = false;
      rBtn.textContent = "↻ Refresh & Sync NSE";
    }
  });

  // Live Tab
  const lSym = el("liveSymbolInput");
  const lMenu = el("liveSymbolMenu");
  lSym.addEventListener("focus", () => { lSym.select(); renderSymbolMenu("liveSymbolMenu", "", true); });
  lSym.addEventListener("input", () => renderSymbolMenu("liveSymbolMenu", lSym.value, true));
  lMenu.addEventListener("mousedown", (e) => {
    const item = e.target.closest(".combo-item");
    if (!item) return;
    e.preventDefault();
    lSym.value = item.dataset.val;
    el("liveSymTag").textContent = item.dataset.scope === "scan" ? "Scanner" : (item.dataset.grp || "Single");
    lMenu.classList.add("hidden");
    if (item.dataset.scope === "scan") runLiveAnalyze("scan");
  });

  el("liveScanBtn").addEventListener("click", () => { lMenu.classList.add("hidden"); runLiveAnalyze("scan"); });
  el("quickCheckNiftyBtn").addEventListener("click", () => {
    el("liveSymbolInput").value = "NIFTY";
    el("liveSymTag").textContent = "Index";
    runLiveAnalyze("single");
  });
  el("quickScanBtn").addEventListener("click", () => runLiveAnalyze("scan"));
  document.querySelectorAll(".quick-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const sym = chip.dataset.sym;
      el("liveSymbolInput").value = sym;
      const found = state.symbols.find((s) => s.symbol === sym);
      el("liveSymTag").textContent = found ? found.group : "Single";
      runLiveAnalyze("single");
    });
  });

  el("liveStrategySeg").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    state.liveStrategy = b.dataset.val;
    el("liveStrategySeg").querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    reapplyLiveThreshold();
  });

  el("liveThreshSlider").addEventListener("input", reapplyLiveThreshold);
  el("liveForm").addEventListener("submit", (e) => { e.preventDefault(); lMenu.classList.add("hidden"); runLiveAnalyze("single"); });

  el("dossierToggleBtn").addEventListener("click", () => {
    const body = el("liveDossierBody");
    const hidden = body.classList.toggle("hidden");
    el("dossierToggleBtn").textContent = hidden
      ? "Inspect Deep Research Breakdown ▾"
      : "Hide Deep Research Breakdown ▴";
  });

  el("toggleRunnerUpsBtn").addEventListener("click", () => {
    state.showRunnerUps = !state.showRunnerUps;
    renderScanTable();
  });

  // Backtest Tab
  const bSym = el("btSymbolInput");
  const bMenu = el("btSymbolMenu");
  bSym.addEventListener("focus", () => { bSym.select(); renderSymbolMenu("btSymbolMenu", "", false); });
  bSym.addEventListener("input", () => renderSymbolMenu("btSymbolMenu", bSym.value, false));
  bMenu.addEventListener("mousedown", (e) => {
    const item = e.target.closest(".combo-item");
    if (!item) return;
    e.preventDefault();
    setBtScope(item.dataset.scope, item.dataset.val);
    bMenu.classList.add("hidden");
  });

  el("btScopeSeg").addEventListener("click", (e) => {
    const b = e.target.closest(".seg-btn");
    if (!b) return;
    setBtScope(b.dataset.val);
  });

  document.addEventListener("click", (e) => {
    if (!el("liveSymbolCombo").contains(e.target)) lMenu.classList.add("hidden");
    if (!el("btSymbolCombo").contains(e.target)) bMenu.classList.add("hidden");
  });

  el("btLotsMinus").addEventListener("click", () => {
    el("btLotsInput").value = String(Math.max(1, Number(el("btLotsInput").value || 1) - 1));
  });
  el("btLotsPlus").addEventListener("click", () => {
    el("btLotsInput").value = String(Math.min(500, Number(el("btLotsInput").value || 1) + 1));
  });

  el("btThreshSlider").addEventListener("input", recomputeAndRenderBacktest);
  el("backtestForm").addEventListener("submit", (e) => { e.preventDefault(); bMenu.classList.add("hidden"); runBacktestValidation(); });
  el("quickRunBtBtn").addEventListener("click", () => runBacktestValidation());

  el("btFilterPills").addEventListener("click", (e) => {
    const p = e.target.closest(".f-pill");
    if (!p) return;
    state.btFilter = p.dataset.f;
    el("btFilterPills").querySelectorAll(".f-pill").forEach((x) => x.classList.toggle("active", x === p));
    if (state.btRawData) renderBacktestLogTable(state.btRawData.all_trades || [], Number(el("btThreshSlider").value || 0));
  });

  el("btLogSearch").addEventListener("input", () => {
    if (state.btRawData) renderBacktestLogTable(state.btRawData.all_trades || [], Number(el("btThreshSlider").value || 0));
  });

  el("btExportExcelBtn").addEventListener("click", async () => {
    if (!state.btRawData || !state.btRenderedSummary) return;
    const rs = state.btRenderedSummary;
    const payload = {
      scope_label: state.btRawData.scope_label,
      strategy_mode: state.btRawData.strategy_mode,
      exit_mode: state.btRawData.exit_mode,
      from_month: state.btRawData.from_month,
      to_month: state.btRawData.to_month,
      threshold: rs.threshold,
      filtered_summary: rs.sm,
      baseline_summary: rs.base,
      is_vs_oos: rs.isVsOos,
      calibration: rs.calibration,
      filtered_trades: rs.passed,
    };
    const res = await fetch("./api/export_excel", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `signal_validation_${state.btRawData.strategy_mode}_th${rs.threshold}.xlsx`;
    a.click();
    URL.revokeObjectURL(url);
  });
}

async function fetchMetaWithRetry(retries = 6) {
  let lastErr = null;
  for (let i = 0; i < retries; i++) {
    try {
      const res = await fetch("./api/meta", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const meta = await res.json();
      if (meta && meta.bhav_dir !== undefined) return meta;
      throw new Error("Invalid metadata payload");
    } catch (err) {
      lastErr = err;
      await new Promise((r) => setTimeout(r, 400));
    }
  }
  throw lastErr || new Error("Unable to fetch metadata");
}

async function init() {
  if (window.location.hash === "#backtest") {
    setMode("backtest");
  }
  bindEvents();
  try {
    const meta = await fetchMetaWithRetry();
    applyMeta(meta);
  } catch (err) {
    el("sourceSummary").textContent = "Data load failed · Click Refresh";
    showError("Failed to initialize Straddle Signal Engine: " + err.message);
  }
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
