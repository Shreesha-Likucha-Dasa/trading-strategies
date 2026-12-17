(() => {
  const $ = (id) => document.getElementById(id);
  const fmtINR = (v) => {
    const n = Number(v || 0);
    const sign = n < 0 ? "-" : "";
    return sign + "₹" + Math.abs(Math.round(n)).toLocaleString("en-IN");
  };
  const fmtSigned = (v) => {
    const n = Number(v || 0);
    return (n > 0 ? "+" : "") + fmtINR(n);
  };
  const fmtLakhs = (v) => `₹${(Number(v || 0) / 1e5).toFixed(2)}L`;

  const SERIES_META = [
    { key: "cum_net", label: "Combined", color: "#059669", width: 3 },
    { key: "cum_e1", label: "E1 BN14", color: "#2563eb", width: 1.8 },
    { key: "cum_e2", label: "E2 NF14", color: "#7c3aed", width: 1.8 },
    { key: "cum_e3", label: "E3 WkNF", color: "#d97706", width: 1.8 },
    { key: "cum_e4", label: "E4 Stk10", color: "#db2777", width: 1.8 },
  ];

  let meta = null;
  let lastData = null;
  let stressMode = "base";
  const visibleSeries = { cum_net: true, cum_e1: true, cum_e2: true, cum_e3: true, cum_e4: true };

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || "Request failed");
    return data;
  }

  function applyPreset(presetId) {
    const p = (meta?.presets || []).find((x) => x.id === presetId);
    if (!p) return;
    $("presetDesc").textContent = p.desc || "";
    $("e1On").checked = !!p.e1_on;
    $("e2On").checked = !!p.e2_on;
    $("e3On").checked = !!p.e3_on;
    $("e4On").checked = !!p.e4_on;
    $("e1Lots").value = p.e1_lots || 1;
    $("e2Lots").value = p.e2_lots || 1;
    $("e3Lots").value = p.e3_lots || 1;
    $("e4Lots").value = p.e4_lots || 1;
  }

  function renderMeta(m) {
    meta = m;
    $("sourceSummary").textContent = m.total_files
      ? `${m.total_files} days · ${m.date_min} → ${m.date_max}`
      : "No Bhavcopy files found";
    if (m.warning) {
      $("runError").textContent = m.warning;
      $("runError").classList.remove("hidden");
    } else {
      $("runError").classList.add("hidden");
    }
    if (!m.total_files || m.warning) {
      $("pathDrawer").classList.remove("hidden");
    }
    $("bhavPathInput").value = m.bhav_dir || "";

    const fromSel = $("fromMonth");
    const toSel = $("toMonth");
    fromSel.innerHTML = "";
    toSel.innerHTML = "";
    (m.months || []).forEach((mo) => {
      const tag = mo.is_sparse ? " (sparse)" : "";
      fromSel.add(new Option(`${mo.label}${tag}`, mo.key));
      toSel.add(new Option(`${mo.label}${tag}`, mo.key));
    });
    if (m.months?.length) {
      const firstFull = m.months.find((mo) => !mo.is_sparse);
      fromSel.value = firstFull ? firstFull.key : m.months[0].key;
      toSel.value = m.months[m.months.length - 1].key;
    }

    const pSel = $("presetSelect");
    pSel.innerHTML = "";
    (m.presets || []).forEach((p) => pSel.add(new Option(p.label, p.id)));
    if (m.presets?.length) {
      pSel.value = m.presets[0].id;
      applyPreset(pSel.value);
    }
  }

  function numVal(id, fallback) {
    const raw = $(id).value;
    if (raw === "" || raw === null || raw === undefined) return fallback;
    const n = Number(raw);
    return Number.isNaN(n) ? fallback : n;
  }

  function collectParams() {
    return {
      from_month: $("fromMonth").value,
      to_month: $("toMonth").value,
      complete_only: $("completeOnlyCheck").checked,
      stress_mode: stressMode,
      e1_on: $("e1On").checked,
      e2_on: $("e2On").checked,
      e3_on: $("e3On").checked,
      e4_on: $("e4On").checked,
      e1_lots: numVal("e1Lots", 1),
      e2_lots: numVal("e2Lots", 1),
      e3_lots: numVal("e3Lots", 1),
      e4_lots: numVal("e4Lots", 1),
      e1_dte: numVal("e1Dte", 14),
      e1_sl: numVal("e1Sl", 0.75),
      e1_pt: numVal("e1Pt", 40),
      e2_dte: numVal("e2Dte", 14),
      e2_otm: numVal("e2Otm", 2),
      e2_sl: numVal("e2Sl", 0.75),
      e2_pt: numVal("e2Pt", 0),
      e3_dte: numVal("e3Dte", 3),
      e3_otm: numVal("e3Otm", 2),
      e3_wing: numVal("e3Wing", 8),
      e3_mtm_sl: numVal("e3MtmSl", 125),
      e4_dte: numVal("e4Dte", 7),
      e4_otm: numVal("e4Otm", 1),
      e4_top_k: numVal("e4TopK", 10),
      e4_min_vol: numVal("e4MinVol", 200),
      e4_sl: numVal("e4Sl", 0.75),
      e4_pt: numVal("e4Pt", 45),
      e4_max_trend: numVal("e4MaxTrend", 5),
      e4_min_ivhv: numVal("e4MinIvhv", 0.95),
    };
  }

  function renderKPIs(data) {
    const s = data.summary;
    const cards = [
      {
        label: `Net Profit (${s.months}m)`,
        val: fmtSigned(s.net_pnl),
        cls: s.net_pnl >= 0 ? "pos" : "neg",
        sub: `Gross ${fmtINR(s.gross_pnl)} · ${s.total_trades} trades`,
      },
      {
        label: "Est. Margin & Ann. ROI",
        val: `${s.ann_roi_pct.toFixed(1)}% / yr`,
        cls: s.ann_roi_pct >= 0 ? "pos" : "neg",
        sub: `Avg Margin ${fmtLakhs(s.est_margin)} · ${s.roi_pct.toFixed(1)}% total`,
      },
      {
        label: "Losing Months",
        val: `${s.neg_months} / ${s.months}`,
        cls: s.neg_months === 0 ? "pos" : (s.neg_months <= 2 ? "" : "neg"),
        sub: `Avg Month ${fmtSigned(s.avg_month)}`,
      },
      {
        label: "Worst Single Month",
        val: fmtSigned(s.worst_month),
        cls: s.worst_month >= 0 ? "pos" : "neg",
        sub: `Best Month ${fmtSigned(s.best_month)}`,
      },
      {
        label: "Monthly Max Drawdown",
        val: fmtINR(s.max_drawdown),
        cls: s.max_drawdown === 0 ? "pos" : "neg",
        sub: `Sharpe ${s.sharpe} · Sortino ${s.sortino}`,
      },
      {
        label: "Walk-Forward (IS / OOS)",
        val: `${fmtINR(s.is_net)} / ${fmtINR(s.oos_net)}`,
        cls: (s.is_net > 0 && s.oos_net > 0) ? "pos" : "",
        sub: `IS(${s.is_months}m): ${s.is_neg} neg · OOS(${s.oos_months}m): ${s.oos_neg} neg`,
      },
      {
        label: "Charges & Slippage",
        val: fmtINR(s.total_charges + s.total_slippage),
        cls: "",
        sub: `Zerodha ${fmtINR(s.total_charges)} · Slip ${fmtINR(s.total_slippage)}`,
      },
      {
        label: "Trade Win Rate",
        val: `${s.trade_win_rate}%`,
        cls: "pos",
        sub: `${s.trade_wins} wins / ${s.total_trades} trades · PF ${s.profit_factor}`,
      },
    ];

    $("kpiGrid").innerHTML = cards
      .map(
        (c) => `<div class="kpi-card">
          <div class="kpi-label">${c.label}</div>
          <div class="kpi-val ${c.cls}">${c.val}</div>
          <div class="kpi-sub">${c.sub}</div>
        </div>`
      )
      .join("");

    const cmp = data.comparison;
    if (cmp && cmp.summary) {
      const cs = cmp.summary;
      $("compareStrip").classList.remove("hidden");
      $("compareStrip").innerHTML = `
        <div><strong>Counterpart Comparison · ${cmp.label}:</strong></div>
        <div>Net Profit: <strong class="${cs.net_pnl >= 0 ? "pos" : "neg"}">${fmtSigned(cs.net_pnl)}</strong></div>
        <div>Ann. ROI: <strong>${cs.ann_roi_pct.toFixed(1)}%</strong></div>
        <div>Losing Months: <strong>${cs.neg_months}/${cs.months}</strong></div>
        <div>Worst Month: <strong class="${cs.worst_month >= 0 ? "pos" : "neg"}">${fmtSigned(cs.worst_month)}</strong></div>
        <div>Sharpe: <strong>${cs.sharpe}</strong></div>
      `;
    } else {
      $("compareStrip").classList.add("hidden");
    }
  }

  function showTooltip(evt, html) {
    const tt = $("chartTooltip");
    tt.innerHTML = html;
    tt.classList.remove("hidden");
    const pad = 14;
    const x = Math.min(window.innerWidth - tt.offsetWidth - pad, evt.clientX + pad);
    const y = Math.max(pad, evt.clientY - tt.offsetHeight - pad);
    tt.style.left = `${x}px`;
    tt.style.top = `${y}px`;
  }
  function hideTooltip() {
    $("chartTooltip").classList.add("hidden");
  }

  function renderEquityChart(monthly) {
    const legendEl = $("equityLegend");
    legendEl.innerHTML = SERIES_META.map(
      (s) => `<button type="button" class="leg-pill ${visibleSeries[s.key] ? "" : "off"}" data-key="${s.key}">
        <span class="dot" style="background:${s.color}"></span>${s.label}
      </button>`
    ).join("");
    legendEl.querySelectorAll(".leg-pill").forEach((btn) => {
      btn.onclick = () => {
        const k = btn.dataset.key;
        visibleSeries[k] = !visibleSeries[k];
        renderEquityChart(monthly);
      };
    });

    const wrap = $("equityChartWrap");
    if (!monthly.length) { wrap.innerHTML = ""; return; }

    const W = 640, H = 290, L = 66, R = 18, T = 16, B = 42;
    const pw = W - L - R, ph = H - T - B;
    const activeSeries = SERIES_META.filter((s) => visibleSeries[s.key]);
    const allVals = [0];
    monthly.forEach((row) => activeSeries.forEach((s) => allVals.push(row[s.key])));
    let minY = Math.min(...allVals);
    let maxY = Math.max(...allVals);
    if (minY === maxY) { minY -= 1000; maxY += 1000; }
    const padY = (maxY - minY) * 0.08;
    minY -= padY; maxY += padY;

    const xOf = (i) => L + (monthly.length === 1 ? pw / 2 : (i / (monthly.length - 1)) * pw);
    const yOf = (v) => T + ph - ((v - minY) / (maxY - minY)) * ph;

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    // Grid lines
    for (let g = 0; g <= 4; g++) {
      const val = minY + ((maxY - minY) * g) / 4;
      const y = yOf(val);
      svg += `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}" stroke="#e5e7eb" stroke-dasharray="3,3"/>`;
      svg += `<text x="${L - 8}" y="${y + 4}" text-anchor="end" fill="#6b7280" font-size="10.5">${fmtINR(val)}</text>`;
    }
    if (minY < 0 && maxY > 0) {
      const y0 = yOf(0);
      svg += `<line x1="${L}" y1="${y0}" x2="${W - R}" y2="${y0}" stroke="#9ca3af" stroke-width="1.2"/>`;
    }

    // Area fill under Combined curve
    if (visibleSeries.cum_net && monthly.length > 1) {
      const pts = monthly.map((m, i) => `${xOf(i).toFixed(1)},${yOf(m.cum_net).toFixed(1)}`).join(" ");
      const yBase = yOf(Math.max(minY, 0)).toFixed(1);
      svg += `<polygon points="${xOf(0).toFixed(1)},${yBase} ${pts} ${xOf(monthly.length - 1).toFixed(1)},${yBase}" fill="rgba(5,150,105,0.09)"/>`;
    }

    // Lines
    activeSeries.forEach((s) => {
      const d = monthly
        .map((m, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(m[s.key]).toFixed(1)}`)
        .join(" ");
      svg += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width}" stroke-linejoin="round" stroke-linecap="round"/>`;
    });

    // X labels & hover targets
    const step = monthly.length > 10 ? 2 : 1;
    monthly.forEach((m, i) => {
      const x = xOf(i);
      if (i % step === 0 || i === monthly.length - 1) {
        svg += `<text x="${x}" y="${H - 14}" text-anchor="middle" fill="#6b7280" font-size="10">${m.month.slice(2)}</text>`;
      }
      if (visibleSeries.cum_net) {
        svg += `<circle cx="${x}" cy="${yOf(m.cum_net)}" r="3.5" fill="#059669"/>`;
      }
      const bw = pw / Math.max(1, monthly.length);
      svg += `<rect class="eq-hover" data-idx="${i}" x="${x - bw / 2}" y="${T}" width="${bw}" height="${ph}" fill="transparent"/>`;
    });
    svg += `</svg>`;
    wrap.innerHTML = svg;

    wrap.querySelectorAll(".eq-hover").forEach((rect) => {
      rect.addEventListener("mousemove", (e) => {
        const m = monthly[Number(rect.dataset.idx)];
        showTooltip(
          e,
          `<strong>${m.month}</strong><br/>
          Combined Cum: <strong class="pos">${fmtSigned(m.cum_net)}</strong><br/>
          Month Net: <strong>${fmtSigned(m.net)}</strong> (${m.roi_pct}%)<br/>
          E1: ${fmtSigned(m.cum_e1)} · E2: ${fmtSigned(m.cum_e2)}<br/>
          E3: ${fmtSigned(m.cum_e3)} · E4: ${fmtSigned(m.cum_e4)}`
        );
      });
      rect.addEventListener("mouseleave", hideTooltip);
    });
  }

  function renderMonthlyBarChart(monthly) {
    const wrap = $("monthlyChartWrap");
    if (!monthly.length) { wrap.innerHTML = ""; return; }

    const W = 640, H = 290, L = 66, R = 18, T = 16, B = 42;
    const pw = W - L - R, ph = H - T - B;
    const engs = [
      { key: "e1", label: "E1 BN14", color: "#2563eb" },
      { key: "e2", label: "E2 NF14", color: "#7c3aed" },
      { key: "e3", label: "E3 WkNF", color: "#d97706" },
      { key: "e4", label: "E4 Stk10", color: "#db2777" },
    ];

    let maxPos = 0, minNeg = 0;
    monthly.forEach((m) => {
      let sp = 0, sn = 0;
      engs.forEach((e) => {
        if (m[e.key] >= 0) sp += m[e.key];
        else sn += m[e.key];
      });
      maxPos = Math.max(maxPos, sp, m.net);
      minNeg = Math.min(minNeg, sn, m.net);
    });
    if (maxPos === minNeg) { maxPos += 1000; minNeg -= 1000; }
    const pad = (maxPos - minNeg) * 0.1;
    maxPos += pad;
    minNeg -= (minNeg < 0 ? pad : 0);

    const yOf = (v) => T + ph - ((v - minNeg) / (maxPos - minNeg)) * ph;
    const y0 = yOf(0);
    const slotW = pw / monthly.length;
    const barW = Math.min(28, slotW * 0.64);

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">`;
    for (let g = 0; g <= 4; g++) {
      const val = minNeg + ((maxPos - minNeg) * g) / 4;
      const y = yOf(val);
      svg += `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}" stroke="#e5e7eb" stroke-dasharray="3,3"/>`;
      svg += `<text x="${L - 8}" y="${y + 4}" text-anchor="end" fill="#6b7280" font-size="10.5">${fmtINR(val)}</text>`;
    }
    svg += `<line x1="${L}" y1="${y0}" x2="${W - R}" y2="${y0}" stroke="#9ca3af" stroke-width="1.2"/>`;

    monthly.forEach((m, i) => {
      const cx = L + slotW * (i + 0.5);
      const bx = cx - barW / 2;
      let posAcc = 0, negAcc = 0;
      engs.forEach((e) => {
        const v = m[e.key];
        if (!v) return;
        if (v > 0) {
          const yTop = yOf(posAcc + v);
          const yBot = yOf(posAcc);
          svg += `<rect x="${bx}" y="${yTop}" width="${barW}" height="${Math.max(1, yBot - yTop)}" fill="${e.color}" opacity="0.86"/>`;
          posAcc += v;
        } else {
          const yTop = yOf(negAcc);
          const yBot = yOf(negAcc + v);
          svg += `<rect x="${bx}" y="${yTop}" width="${barW}" height="${Math.max(1, yBot - yTop)}" fill="${e.color}" opacity="0.86"/>`;
          negAcc += v;
        }
      });
      // Net outcome marker
      const yn = yOf(m.net);
      svg += `<circle cx="${cx}" cy="${yn}" r="3.6" fill="#ffffff" stroke="${m.net >= 0 ? "#059669" : "#dc2626"}" stroke-width="2"/>`;
      svg += `<text x="${cx}" y="${H - 14}" text-anchor="middle" fill="#6b7280" font-size="9.5">${m.month.slice(2)}</text>`;
      svg += `<rect class="mo-hover" data-idx="${i}" x="${L + slotW * i}" y="${T}" width="${slotW}" height="${ph}" fill="transparent"/>`;
    });
    svg += `</svg>`;
    wrap.innerHTML = svg;

    wrap.querySelectorAll(".mo-hover").forEach((rect) => {
      rect.addEventListener("mousemove", (e) => {
        const m = monthly[Number(rect.dataset.idx)];
        showTooltip(
          e,
          `<strong>${m.month}</strong> (${m.trades_count} trades)<br/>
          Net P&amp;L: <strong class="${m.net >= 0 ? "pos" : "neg"}">${fmtSigned(m.net)}</strong> (${m.roi_pct}%)<br/>
          E1 BN14: ${fmtSigned(m.e1)}<br/>
          E2 NF14: ${fmtSigned(m.e2)}<br/>
          E3 WkNF: ${fmtSigned(m.e3)}<br/>
          E4 Stk10: ${fmtSigned(m.e4)}`
        );
      });
      rect.addEventListener("mouseleave", hideTooltip);
    });
  }

  function renderEngineCards(engines) {
    $("engineCardsGrid").innerHTML = engines
      .map(
        (e) => `<div class="e-card ${e.id} ${e.enabled ? "" : "disabled"}">
          <div class="e-card-top">
            <span class="e-card-name">${e.id} · ${e.name}</span>
            <span class="e-card-pnl ${e.net_pnl >= 0 ? "pos" : "neg"}">${e.enabled ? fmtSigned(e.net_pnl) : "OFF"}</span>
          </div>
          <div class="e-card-stats">
            <div>Ann. ROI<strong>${e.ann_roi_pct.toFixed(1)}%</strong></div>
            <div>Margin<strong>${fmtLakhs(e.est_margin)}</strong></div>
            <div>Neg Months<strong>${e.neg_months}/${e.months}</strong></div>
            <div>Worst Mo.<strong>${fmtSigned(e.worst_month)}</strong></div>
            <div>Win Rate<strong>${e.trade_win_rate}%</strong></div>
            <div>Trades<strong>${e.total_trades}</strong></div>
          </div>
        </div>`
      )
      .join("");
  }

  function renderMonthlyTable(monthly) {
    const tbody = $("monthlyTable").querySelector("tbody");
    tbody.innerHTML = monthly
      .map(
        (m) => `<tr>
          <td><strong>${m.month}</strong></td>
          <td class="num ${m.e1 < 0 ? "neg" : ""}">${fmtSigned(m.e1)}</td>
          <td class="num ${m.e2 < 0 ? "neg" : ""}">${fmtSigned(m.e2)}</td>
          <td class="num ${m.e3 < 0 ? "neg" : ""}">${fmtSigned(m.e3)}</td>
          <td class="num ${m.e4 < 0 ? "neg" : ""}">${fmtSigned(m.e4)}</td>
          <td class="num">${fmtINR(m.gross)}</td>
          <td class="num">${fmtINR(m.charges + m.slippage)}</td>
          <td class="num ${m.net >= 0 ? "pos" : "neg"}"><strong>${fmtSigned(m.net)}</strong></td>
          <td class="num pos">${fmtSigned(m.cum_net)}</td>
          <td class="num ${m.roi_pct >= 0 ? "pos" : "neg"}">${m.roi_pct.toFixed(2)}%</td>
          <td class="num">${m.trades_count}</td>
        </tr>`
      )
      .join("");
  }

  function populateTradeMonthFilter(months) {
    const sel = $("filterMonth");
    sel.innerHTML = '<option value="ALL">All Months</option>';
    months.forEach((m) => sel.add(new Option(m, m)));
  }

  function renderTradesTable() {
    if (!lastData) return;
    const fEng = $("filterEngine").value;
    const fMo = $("filterMonth").value;
    const fOut = $("filterOutcome").value;

    const rows = (lastData.trades || []).filter((t) => {
      if (fEng !== "ALL" && t.engine !== fEng) return false;
      if (fMo !== "ALL" && t.month !== fMo) return false;
      if (fOut === "WIN" && t.net_pnl <= 0) return false;
      if (fOut === "LOSS" && t.net_pnl > 0) return false;
      return true;
    });

    $("tradeCountBadge").textContent = rows.length;
    $("tradesTable").querySelector("tbody").innerHTML = rows
      .map(
        (t) => `<tr>
          <td><span class="pill-eng pill-${t.engine}">${t.engine}</span></td>
          <td><strong>${t.symbol}</strong></td>
          <td>${t.structure}</td>
          <td>${t.entry_date}</td>
          <td>${t.exit_date}</td>
          <td>${t.expiry}</td>
          <td>${t.strikes}</td>
          <td class="num">${t.qty}</td>
          <td class="num">${fmtINR(t.gross_pnl)}</td>
          <td class="num">${fmtINR(t.charges + t.slippage)}</td>
          <td class="num ${t.net_pnl >= 0 ? "pos" : "neg"}"><strong>${fmtSigned(t.net_pnl)}</strong></td>
          <td>${t.reason} <span style="color:#6b7280">(${t.meta})</span></td>
        </tr>`
      )
      .join("");
  }

  async function runBacktest() {
    const t0 = performance.now();
    $("loadingBanner").classList.remove("hidden");
    $("runError").classList.add("hidden");
    $("runBtn").disabled = true;
    $("runBtn").textContent = "Running...";
    $("runStatus").textContent = "Computing backtest...";
    try {
      const data = await api("./api/backtest", "POST", collectParams());
      lastData = data;
      renderKPIs(data);
      renderEquityChart(data.monthly || []);
      renderMonthlyBarChart(data.monthly || []);
      renderEngineCards(data.engines || []);
      renderMonthlyTable(data.monthly || []);
      populateTradeMonthFilter(data.eval_months || []);
      renderTradesTable();
      const secs = ((performance.now() - t0) / 1000).toFixed(2);
      const skipped = (data.skipped_sparse_months || []).length;
      const skipTxt = skipped > 0 ? ` · ${skipped} sparse skipped` : "";
      const cacheTxt = data.cached ? "cached" : `${secs}s`;
      $("runStatus").textContent = `Updated (${cacheTxt}) · ${data.summary.months}m${skipTxt} · ${fmtSigned(data.summary.net_pnl)}`;
    } catch (err) {
      $("runError").textContent = err.message;
      $("runError").classList.remove("hidden");
      $("runStatus").textContent = `Error: ${err.message}`;
    } finally {
      $("loadingBanner").classList.add("hidden");
      $("runBtn").disabled = false;
      $("runBtn").textContent = "Run Portfolio Backtest";
    }
  }

  function bindEvents() {
    $("presetSelect").onchange = (e) => { applyPreset(e.target.value); runBacktest(); };
    $("completeOnlyCheck").onchange = () => runBacktest();
    ["e1On", "e2On", "e3On", "e4On"].forEach((id) => {
      $(id).onchange = () => runBacktest();
    });
    $("v3Form").onsubmit = (e) => { e.preventDefault(); runBacktest(); };

    $("stressSeg").querySelectorAll(".seg-item").forEach((btn) => {
      btn.onclick = () => {
        $("stressSeg").querySelectorAll(".seg-item").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        stressMode = btn.dataset.value;
        $("stressHint").textContent =
          stressMode === "harsh"
            ? "Stress Test: +3% adverse SL slippage & +0.5% round-trip slippage per leg + Zerodha 2026 taxes."
            : "Exact 2026 Zerodha brokerage + 0.15% sell STT + statutory taxes.";
        runBacktest();
      };
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.onclick = () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        const isTrades = btn.dataset.tab === "trades";
        $("monthlyTab").classList.toggle("hidden", isTrades);
        $("tradesTab").classList.toggle("hidden", !isTrades);
        $("tradeFilters").classList.toggle("hidden", !isTrades);
      };
    });

    ["filterEngine", "filterMonth", "filterOutcome"].forEach((id) => {
      $(id).onchange = renderTradesTable;
    });

    $("togglePathBtn").onclick = () => $("pathDrawer").classList.toggle("hidden");
    $("cancelPathBtn").onclick = () => $("pathDrawer").classList.add("hidden");
    initDownloadControls();
    $("pathForm").onsubmit = async (e) => {
      e.preventDefault();
      $("pathError").classList.add("hidden");
      try {
        const m = await api("./api/path", "POST", { bhav_dir: $("bhavPathInput").value });
        renderMeta(m);
        $("pathDrawer").classList.add("hidden");
        await runBacktest();
      } catch (err) {
        $("pathError").textContent = err.message;
        $("pathError").classList.remove("hidden");
      }
    };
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
    $("dlStartDate").value = _fmtIsoDate(start);
    $("dlEndDate").value = _fmtIsoDate(end);
  }

  function initDownloadControls() {
    if (!$("dlStartDate").value || !$("dlEndDate").value) _applyDlPreset(30);
    document.querySelectorAll(".dl-preset").forEach((btn) => {
      btn.addEventListener("click", () => _applyDlPreset(btn.dataset.days));
    });
    $("downloadForm").onsubmit = async (e) => {
      e.preventDefault();
      const btn = $("downloadBhavBtn");
      const prog = $("dlProgressWrap");
      const statusEl = $("dlStatus");
      $("pathError").classList.add("hidden");
      statusEl.classList.add("hidden");
      prog.classList.remove("hidden");
      $("dlProgressFill").style.width = "5%";
      $("dlProgressPct").textContent = "5%";
      $("dlProgressText").textContent = "Starting download...";
      btn.disabled = true;
      try {
        let job = await api("./api/download_bhavcopy_start", "POST", {
          bhav_dir: $("bhavPathInput").value.trim(),
          start_date: $("dlStartDate").value,
          end_date: $("dlEndDate").value,
        });
        while (job.status === "running") {
          const pct = Math.max(0, Math.min(100, Math.round(Number(job.pct || 0))));
          $("dlProgressFill").style.width = `${pct}%`;
          $("dlProgressPct").textContent = `${pct}%`;
          $("dlProgressText").textContent = job.message || "Downloading...";
          await new Promise((r) => setTimeout(r, 300));
          job = await api(`./api/download_bhavcopy_status?job_id=${encodeURIComponent(job.job_id)}`);
          if (job.status === "error" || job.error) throw new Error(job.error || "Download failed");
        }
        const res = job.result || {};
        if (res.meta) {
          renderMeta(res.meta);
          if (res.meta.total_files > 0) await runBacktest();
        }
        statusEl.textContent = (res.download && res.download.summary) || "Download complete.";
        statusEl.classList.remove("hidden");
      } catch (err) {
        $("pathError").textContent = err.message;
        $("pathError").classList.remove("hidden");
      } finally {
        prog.classList.add("hidden");
        btn.disabled = false;
      }
    };
  }

  async function init() {
    bindEvents();
    try {
      const m = await api("./api/meta");
      renderMeta(m);
      if (m.total_files > 0) {
        await runBacktest();
      }
    } catch (err) {
      $("runError").textContent = err.message;
      $("runError").classList.remove("hidden");
    }
  }

  init();
})();
