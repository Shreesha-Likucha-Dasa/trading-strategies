package com.straddlelab.v31.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.straddlelab.v31.data.BacktestResult
import com.straddlelab.v31.data.BacktestSummary
import com.straddlelab.v31.data.BatchStockRow
import com.straddlelab.v31.data.ComboCycleTrade
import com.straddlelab.v31.data.TradeResult

fun LazyListScope.renderResultsSection(
    res: BacktestResult,
    batchSearch: String,
    onBatchSearchChange: (String) -> Unit,
    batchSortKey: BatchSortKey,
    batchSortDesc: Boolean,
    onToggleBatchSort: (BatchSortKey) -> Unit,
    onOpenSingleFromBatch: (String) -> Unit,
) {
    val s = res.summary ?: return

    // 1. 2x2 KPI Grid
    item(key = "kpi_grid") {
        KpiGridCard(res, s)
    }

    // 2. Per-Leg Comparison Strip (Combo Mode)
    if (res.isCombo && s.legSummaries.isNotEmpty()) {
        item(key = "combo_strip") {
            ComboCompareStrip(s)
        }
    }

    // 3. Equity Curve
    if (s.equityCurve.isNotEmpty()) {
        item(key = "equity_chart") {
            LabCard {
                Text(
                    text = when {
                        res.isBatch && res.isCombo -> "Portfolio Combined Cumulative P&L"
                        res.isBatch -> "Portfolio Cumulative P&L (By Month)"
                        res.isCombo -> "Combined Cumulative Net P&L"
                        else -> "Cumulative Net P&L"
                    },
                    fontSize = 14.5.sp,
                    fontWeight = FontWeight.Bold,
                    color = LabColors.Text,
                )
                Text(
                    text = if (res.isBatch) "${res.scopeLabel} · ${s.lots} base lot each"
                    else "${s.symbol} · ${s.totalTrades} ${if (res.isCombo) "cycles" else "trades"} · ${s.lots} base lot",
                    fontSize = 11.5.sp,
                    color = LabColors.TextMuted,
                )
                Spacer(Modifier.height(10.dp))
                EquityCurveChart(curve = s.equityCurve, legSummaries = s.legSummaries)
            }
        }
    }

    // 4. Zerodha Cost Breakdown
    item(key = "cost_breakdown") {
        CostBreakdownCard(res, s)
    }

    // 5. Trade / Cycle / Batch Stock List
    if (res.isBatch) {
        val q = batchSearch.trim().uppercase()
        val filteredRows = res.stocks.filter { q.isEmpty() || it.symbol.contains(q) }.sortedWith { a, b ->
            val cmp = when (batchSortKey) {
                BatchSortKey.SYMBOL -> a.symbol.compareTo(b.symbol)
                BatchSortKey.ROI -> a.roiPct.compareTo(b.roiPct)
                BatchSortKey.PROFIT -> a.totalProfit.compareTo(b.totalProfit)
                BatchSortKey.LOSS -> a.totalLoss.compareTo(b.totalLoss)
                BatchSortKey.TRADES -> a.totalTrades.compareTo(b.totalTrades)
                BatchSortKey.NET_PNL -> a.netPnl.compareTo(b.netPnl)
            }
            if (batchSortDesc) -cmp else cmp
        }

        item(key = "batch_header") {
            BatchControlsHeader(
                totalStocks = res.stocks.size,
                filteredRows = filteredRows,
                search = batchSearch,
                onSearchChange = onBatchSearchChange,
                sortKey = batchSortKey,
                sortDesc = batchSortDesc,
                onToggleSort = onToggleBatchSort,
            )
        }

        itemsIndexed(filteredRows, key = { _, r -> "batch_${r.symbol}" }) { _, row ->
            ExpandableBatchRow(
                row = row,
                isCombo = res.isCombo,
                onOpenSingle = { onOpenSingleFromBatch(row.symbol) },
            )
        }
    } else if (res.isCombo) {
        item(key = "combo_table_head") {
            SectionTitleBar(
                title = "Combined Strategy Cycle Log",
                subtitle = "Tap any month cycle to inspect every leg's entry, exit & SL",
            )
        }
        itemsIndexed(res.comboTrades, key = { idx, t -> "cyc_${idx}_${t.month}_${t.expiry}" }) { _, ct ->
            ExpandableComboCycleCard(ct, isCrossStock = s.isCrossStock)
        }
        item(key = "combo_total") {
            TotalFooterCard(s = s, unitLabel = "cycles")
        }
    } else {
        item(key = "single_table_head") {
            SectionTitleBar(
                title = "Trade Log",
                subtitle = "Tap any trade row for strikes, SL triggers & recovery details",
            )
        }
        itemsIndexed(res.trades, key = { idx, t -> "tr_${idx}_${t.entryDate}_${t.expiry}" }) { _, tr ->
            ExpandableSingleTradeCard(tr)
        }
        item(key = "single_total") {
            TotalFooterCard(s = s, unitLabel = "trades")
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun KpiGridCard(res: BacktestResult, s: BacktestSummary) {
    val netColor = if (s.netPnl >= 0) LabColors.Green else LabColors.Red
    val pfTxt = if (s.profitFactor != null) "PF ${s.profitFactor}" else "PF ∞"

    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            KpiBox(
                modifier = Modifier.weight(1f),
                label = when {
                    res.isBatch && res.isCombo -> "Portfolio (${s.totalStocks} Stocks)"
                    res.isBatch -> "Portfolio (${s.totalStocks})"
                    res.isCombo -> "Combined (${s.legCount} Legs)"
                    else -> "Net P&L"
                },
                value = Formatters.formatInrCompact(s.netPnl, true),
                valueColor = netColor,
                sub = "Gross: ${Formatters.formatInrCompact(s.grossPnl, true)}",
            )
            KpiBox(
                modifier = Modifier.weight(1f),
                label = if (res.isBatch) "Profitable Stocks" else if (res.isCombo) "Cycle Win Rate" else "Win Rate",
                value = if (res.isBatch) "${s.profitableStocks}/${s.totalStocks} (${s.stockWinRate}%)" else "${s.winRate}%",
                valueColor = LabColors.Text,
                sub = if (res.isBatch) "${s.winRate}% trades (${s.wins}W/${s.losses}L)" else "${s.wins}W / ${s.losses}L · ${s.slHits} SL",
            )
        }

        // Profit / Loss / PF Strip
        Surface(
            color = LabColors.Surface,
            shape = RoundedCornerShape(10.dp),
            modifier = Modifier.fillMaxWidth().border(1.dp, LabColors.Border, RoundedCornerShape(10.dp)),
        ) {
            FlowRow(
                modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                StatChip("Profit: ${Formatters.formatInrCompact(s.totalProfit, true)}", LabColors.GreenBg, LabColors.Green)
                StatChip("Loss: ${Formatters.formatInrCompact(s.totalLoss)}", LabColors.RedBg, LabColors.Red)
                StatChip(pfTxt, LabColors.SurfaceMuted, LabColors.TextMuted)
            }
        }

        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            KpiBox(
                modifier = Modifier.weight(1f),
                label = "Cost of Strategy",
                value = Formatters.formatInrCompact(s.totalCharges),
                valueColor = LabColors.Text,
                sub = "Margin ${Formatters.formatInrCompact(s.estMargin)} · ROI ${s.roiPct}%",
            )
            KpiBox(
                modifier = Modifier.weight(1f),
                label = if (res.isBatch) "Avg P&L / Stock" else "Max Drawdown",
                value = Formatters.formatInrCompact(if (res.isBatch) s.avgNetPnl else s.maxDrawdown, res.isBatch),
                valueColor = if (res.isBatch && s.avgNetPnl >= 0) LabColors.Green else if (res.isBatch) LabColors.Red else LabColors.Text,
                sub = if (res.isBatch) "DD ${Formatters.formatInrCompact(s.maxDrawdown)}" else "Avg: ${Formatters.formatInrCompact(s.avgNetPnl, true)}",
            )
        }
    }
}

@Composable
private fun KpiBox(
    modifier: Modifier,
    label: String,
    value: String,
    valueColor: Color,
    sub: String,
) {
    Column(
        modifier = modifier
            .background(LabColors.Surface, RoundedCornerShape(12.dp))
            .border(1.dp, LabColors.Border, RoundedCornerShape(12.dp))
            .padding(12.dp),
    ) {
        Text(label, fontSize = 11.5.sp, color = LabColors.TextMuted, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Spacer(Modifier.height(4.dp))
        Text(value, fontSize = 18.sp, fontWeight = FontWeight.Bold, color = valueColor, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Spacer(Modifier.height(3.dp))
        Text(sub, fontSize = 11.sp, color = LabColors.TextMuted, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun StatChip(text: String, bg: Color, fg: Color) {
    Text(
        text = text,
        fontSize = 11.5.sp,
        fontWeight = FontWeight.SemiBold,
        color = fg,
        modifier = Modifier.background(bg, RoundedCornerShape(999.dp)).padding(horizontal = 9.dp, vertical = 3.dp),
    )
}

@Composable
private fun ComboCompareStrip(s: BacktestSummary) {
    LazyRow(
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        contentPadding = PaddingValues(horizontal = 2.dp),
    ) {
        items(s.legSummaries, key = { it.legIdx }) { ls ->
            val col = LabColors.LegPalette[ls.legIdx % LabColors.LegPalette.size]
            val pnlColor = if (ls.netPnl >= 0) LabColors.Green else LabColors.Red
            Column(
                modifier = Modifier
                    .width(215.dp)
                    .background(LabColors.Surface, RoundedCornerShape(12.dp))
                    .border(1.dp, LabColors.Border, RoundedCornerShape(12.dp))
                    .padding(12.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Box(modifier = Modifier.size(8.dp).background(col, CircleShape))
                    Text(
                        ls.name,
                        fontSize = 11.5.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = LabColors.TextMuted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f),
                    )
                    if (ls.symbol.isNotBlank() && (s.isCrossStock || ls.symbol != s.symbol)) {
                        Text(
                            ls.symbol,
                            fontSize = 10.sp,
                            fontWeight = FontWeight.Bold,
                            color = LabColors.Blue,
                            modifier = Modifier.background(LabColors.BlueBg, RoundedCornerShape(999.dp)).padding(horizontal = 6.dp, vertical = 1.dp),
                        )
                    }
                }
                Spacer(Modifier.height(5.dp))
                Text(Formatters.formatInr(ls.netPnl, true), fontSize = 16.sp, fontWeight = FontWeight.Bold, color = pnlColor)
                Spacer(Modifier.height(2.dp))
                Text(
                    "${ls.wins}W/${ls.losses}L (${ls.winRate}%) · +${Formatters.formatInrCompact(ls.totalProfit)} / ${Formatters.formatInrCompact(ls.totalLoss)}",
                    fontSize = 10.5.sp,
                    color = LabColors.TextMuted,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        item(key = "comb_total_card") {
            val pnlColor = if (s.netPnl >= 0) LabColors.Green else LabColors.Red
            Column(
                modifier = Modifier
                    .width(210.dp)
                    .background(Color(0xFFF8FAFC), RoundedCornerShape(12.dp))
                    .border(1.dp, LabColors.BorderStrong, RoundedCornerShape(12.dp))
                    .padding(12.dp),
            ) {
                Text("Combined Net (${s.legCount} Legs)", fontSize = 11.5.sp, fontWeight = FontWeight.Bold, color = LabColors.TextMuted)
                Spacer(Modifier.height(5.dp))
                Text(Formatters.formatInr(s.netPnl, true), fontSize = 16.sp, fontWeight = FontWeight.Bold, color = pnlColor)
                Spacer(Modifier.height(2.dp))
                Text(
                    "${s.wins}W/${s.losses}L (${s.winRate}%) · ROI ${s.roiPct}%",
                    fontSize = 10.5.sp,
                    color = LabColors.TextMuted,
                )
            }
        }
    }
}

@Composable
private fun CostBreakdownCard(res: BacktestResult, s: BacktestSummary) {
    val c = s.chargesBreakdown
    LabCard {
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text("Zerodha Cost Breakdown", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
            Text("NSE F&O", fontSize = 11.5.sp, color = LabColors.TextMuted)
        }
        Spacer(Modifier.height(8.dp))
        listOf(
            "Brokerage (₹20/order)" to c.brokerage,
            "STT (0.15% Sell)" to c.stt,
            "NSE Exchange Txn (0.03503%)" to c.exchangeTxn,
            "IPFT & SEBI" to (c.ipft + c.sebiCharges),
            "Stamp Duty (0.003% Buy)" to c.stampDuty,
            "GST (18%)" to c.gst,
        ).forEach { (lbl, amt) ->
            Row(modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(lbl, fontSize = 12.sp, color = LabColors.TextMuted)
                Text(Formatters.formatInr(amt), fontSize = 12.sp, color = LabColors.Text)
            }
        }
        HorizontalDivider(modifier = Modifier.padding(vertical = 6.dp), color = LabColors.Border)
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text("Total Charges", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
            Text(Formatters.formatInr(c.total), fontSize = 13.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
        }
        Spacer(Modifier.height(8.dp))
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .background(LabColors.SurfaceMuted, RoundedCornerShape(8.dp))
                .border(1.dp, LabColors.Border, RoundedCornerShape(8.dp))
                .padding(horizontal = 10.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(
                if (res.isCombo) "Peak Concurrent Margin" else "Est. Margin Required",
                fontSize = 12.sp,
                color = LabColors.TextMuted,
            )
            Text(
                "${Formatters.formatInrCompact(s.estMargin)} (${if (s.roiPct >= 0) "+" else ""}${s.roiPct}%)",
                fontSize = 12.5.sp,
                fontWeight = FontWeight.Bold,
                color = LabColors.Text,
            )
        }
    }
}

@Composable
private fun SectionTitleBar(title: String, subtitle: String) {
    Column(modifier = Modifier.padding(top = 4.dp)) {
        Text(title, fontSize = 15.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
        Text(subtitle, fontSize = 11.5.sp, color = LabColors.TextMuted)
    }
}

@Composable
private fun ExpandableSingleTradeCard(t: TradeResult) {
    var isExp by rememberSaveable(t.entryDate, t.expiry) { mutableStateOf(false) }
    val netColor = if (t.netPnl >= 0) LabColors.Green else LabColors.Red
    val strikeLbl = if (t.ceStrike == t.peStrike) t.atmStrike.toInt().toString() else "${t.peStrike.toInt()}/${t.ceStrike.toInt()}"

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(LabColors.Surface, RoundedCornerShape(10.dp))
            .border(1.dp, LabColors.Border, RoundedCornerShape(10.dp))
            .clickable { isExp = !isExp }
            .padding(12.dp),
    ) {
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    if (t.entryDate == t.exitDate) t.entryDate else "${t.entryDate} → ${t.exitDate}",
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = LabColors.Text,
                )
                Text("Exp ${t.expiry} · Strike $strikeLbl · Spot ${t.spotEntry}→${t.spotExit}", fontSize = 11.sp, color = LabColors.TextMuted)
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(Formatters.formatInr(t.netPnl, true), fontSize = 14.sp, fontWeight = FontWeight.Bold, color = netColor)
                StatusBadge(t.exitReason, t.slHit)
            }
        }
        if (isExp) {
            HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp), color = LabColors.Border)
            Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Text("CE: ${t.ceEntry} → ${t.ceExit} (${t.ceExitDate}${if (t.ceSlHit) " SL" else ""}) | PE: ${t.peEntry} → ${t.peExit} (${t.peExitDate}${if (t.peSlHit) " SL" else ""})", fontSize = 11.5.sp, color = LabColors.TextMuted)
                Text("SL (${t.xLeg}): ${t.xSl} | Gross: ${Formatters.formatInr(t.grossPnl, true)} | Zerodha: ${Formatters.formatInr(t.charges.total)} | Qty: ${t.lots}×${t.lotSize}=${t.qty}", fontSize = 11.5.sp, color = LabColors.TextMuted)
                if (t.recRoundsUsed > 0) {
                    Text("Long: ${Formatters.formatInr(t.longNetPnl, true)} | Phoenix: ${Formatters.formatInr(t.recNetPnl, true)} (${t.recRoundsUsed}R, max ${t.recMaxMult}×)", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Blue)
                    t.recDetails.forEach { r ->
                        Text("  R${r.round}: ${r.entryDate}→${r.exitDate} · ${r.mult}× ${r.structure} (${r.strikes}) = ${Formatters.formatInr(r.netPnl, true)} (${r.reason})", fontSize = 11.sp, color = if (r.netPnl >= 0) LabColors.Green else LabColors.Red)
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ExpandableComboCycleCard(ct: ComboCycleTrade, isCrossStock: Boolean) {
    val key = "${ct.month}_${ct.expiry}"
    var isExp by rememberSaveable(key) { mutableStateOf(false) }
    val netColor = if (ct.netPnl >= 0) LabColors.Green else LabColors.Red

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(LabColors.Surface, RoundedCornerShape(10.dp))
            .border(1.dp, LabColors.Border, RoundedCornerShape(10.dp))
            .clickable { isExp = !isExp }
            .padding(12.dp),
    ) {
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
            Column(modifier = Modifier.weight(1f)) {
                Text("${ct.month} (${ct.entryDate.drop(5)}→${ct.exitDate.drop(5)})", fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
                Text("Exp ${ct.expiry} · Peak Margin ${Formatters.formatInrCompact(ct.estMargin)}", fontSize = 11.sp, color = LabColors.TextMuted)
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(Formatters.formatInr(ct.netPnl, true), fontSize = 14.sp, fontWeight = FontWeight.Bold, color = netColor)
                StatusBadge(ct.exitReason, ct.slHit)
            }
        }
        Spacer(Modifier.height(6.dp))
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            ct.legs.forEachIndexed { li, cell ->
                val dotCol = LabColors.LegPalette[li % LabColors.LegPalette.size]
                val symTag = if (isCrossStock && cell != null) " ${cell.symbol}" else ""
                val txt = if (cell == null) "L${li + 1}: —" else "L${li + 1}$symTag: ${Formatters.formatInrCompact(cell.netPnl, true)}"
                val txtCol = if (cell == null) LabColors.TextSoft else if (cell.netPnl >= 0) LabColors.Green else LabColors.Red
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Box(modifier = Modifier.size(6.dp).background(dotCol, CircleShape))
                    Text(txt, fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = txtCol)
                }
            }
        }
        if (isExp) {
            HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp), color = LabColors.Border)
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                ct.legs.forEachIndexed { li, cell ->
                    if (cell == null) {
                        Text("Leg ${li + 1}: No trade in cycle", fontSize = 11.5.sp, color = LabColors.TextSoft)
                    } else {
                        Column(
                            modifier = Modifier
                                .fillMaxWidth()
                                .background(LabColors.SurfaceMuted, RoundedCornerShape(8.dp))
                                .padding(8.dp),
                        ) {
                            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                Text(
                                    "${if (isCrossStock) "[${cell.symbol}] " else ""}${cell.name}",
                                    fontSize = 11.5.sp,
                                    fontWeight = FontWeight.Bold,
                                    color = LabColors.Text,
                                    modifier = Modifier.weight(1f),
                                )
                                Text(
                                    Formatters.formatInr(cell.netPnl, true),
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.Bold,
                                    color = if (cell.netPnl >= 0) LabColors.Green else LabColors.Red,
                                )
                            }
                            Text("${cell.entryDate}→${cell.exitDate} · Strike ${cell.peStrike.toInt()}/${cell.ceStrike.toInt()} (${cell.lots} lot / ${cell.qty} qty)", fontSize = 11.sp, color = LabColors.TextMuted)
                            Text("CE ${cell.ceEntry}→${cell.ceExit} | PE ${cell.peEntry}→${cell.peExit} · Chg ${Formatters.formatInr(cell.chargesTotal)} · ${cell.exitReason}", fontSize = 11.sp, color = LabColors.TextMuted)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TotalFooterCard(s: BacktestSummary, unitLabel: String) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(LabColors.SurfaceMuted, RoundedCornerShape(10.dp))
            .border(1.dp, LabColors.BorderStrong, RoundedCornerShape(10.dp))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text("TOTAL (${s.totalTrades} $unitLabel: ${s.wins}W / ${s.losses}L)", fontSize = 12.5.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
            Text("${s.winRate}% WR", fontSize = 12.5.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
        }
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text("Net Profit: ${Formatters.formatInr(s.totalProfit, true)}", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Green)
            Text("Net Loss: ${Formatters.formatInr(s.totalLoss)}", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Red)
        }
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Text("Gross: ${Formatters.formatInrCompact(s.grossPnl, true)} · Chg: ${Formatters.formatInrCompact(s.totalCharges)}", fontSize = 11.5.sp, color = LabColors.TextMuted)
            Text("Net: ${Formatters.formatInr(s.netPnl, true)}", fontSize = 13.sp, fontWeight = FontWeight.Bold, color = if (s.netPnl >= 0) LabColors.Green else LabColors.Red)
        }
    }
}

@Composable
private fun BatchControlsHeader(
    totalStocks: Int,
    filteredRows: List<BatchStockRow>,
    search: String,
    onSearchChange: (String) -> Unit,
    sortKey: BatchSortKey,
    sortDesc: Boolean,
    onToggleSort: (BatchSortKey) -> Unit,
) {
    val totNet = filteredRows.sumOf { it.netPnl }
    val totProfit = filteredRows.sumOf { it.totalProfit }
    val totLoss = filteredRows.sumOf { it.totalLoss }

    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SectionTitleBar(
            title = "All Stocks Results ($totalStocks)",
            subtitle = "Tap any stock row to inspect monthly breakdown or open full view",
        )
        OutlinedTextField(
            value = search,
            onValueChange = onSearchChange,
            placeholder = { Text("Filter stock...") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Row(
            modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            BatchSortKey.entries.forEach { key ->
                val arrow = if (sortKey == key) (if (sortDesc) " ↓" else " ↑") else ""
                ChoicePill("${key.label}$arrow", sortKey == key) { onToggleSort(key) }
            }
        }
        // Filtered portfolio total summary banner
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .background(LabColors.SurfaceMuted, RoundedCornerShape(8.dp))
                .border(1.dp, LabColors.Border, RoundedCornerShape(8.dp))
                .padding(horizontal = 10.dp, vertical = 7.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text("Showing ${filteredRows.size} stocks", fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = LabColors.TextMuted)
            Text(
                "+${Formatters.formatInrCompact(totProfit)} / ${Formatters.formatInrCompact(totLoss)} · Net ${Formatters.formatInrCompact(totNet, true)}",
                fontSize = 11.5.sp,
                fontWeight = FontWeight.Bold,
                color = if (totNet >= 0) LabColors.Green else LabColors.Red,
            )
        }
    }
}

@Composable
private fun ExpandableBatchRow(
    row: BatchStockRow,
    isCombo: Boolean,
    onOpenSingle: () -> Unit,
) {
    var isExp by rememberSaveable(row.symbol) { mutableStateOf(false) }
    val netColor = if (row.netPnl >= 0) LabColors.Green else LabColors.Red

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(LabColors.Surface, RoundedCornerShape(10.dp))
            .border(1.dp, LabColors.Border, RoundedCornerShape(10.dp))
            .clickable { isExp = !isExp }
            .padding(12.dp),
    ) {
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
            Column(modifier = Modifier.weight(1f)) {
                Text("${row.symbol}  ·  ${row.group}", fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
                Text("${row.wins}W/${row.losses}L (${row.winRate}%) · Profit ${Formatters.formatInrCompact(row.totalProfit, true)} · Loss ${Formatters.formatInrCompact(row.totalLoss)}", fontSize = 11.sp, color = LabColors.TextMuted)
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(Formatters.formatInr(row.netPnl, true), fontSize = 14.sp, fontWeight = FontWeight.Bold, color = netColor)
                Text("ROI ${row.roiPct}% · Margin ${Formatters.formatInrCompact(row.estMargin)}", fontSize = 11.sp, color = LabColors.TextMuted)
            }
        }
        if (isExp) {
            HorizontalDivider(modifier = Modifier.padding(vertical = 8.dp), color = LabColors.Border)
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                if (isCombo) {
                    row.comboTrades.forEach { t ->
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text("${t.month}: ${t.legs.mapIndexed { li, c -> "L${li + 1}:${if (c != null) Formatters.formatInrCompact(c.netPnl, true) else "—"}" }.joinToString(" ")}", fontSize = 11.sp, color = LabColors.TextMuted, modifier = Modifier.weight(1f))
                            Text(Formatters.formatInrCompact(t.netPnl, true), fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = if (t.netPnl >= 0) LabColors.Green else LabColors.Red)
                        }
                    }
                } else {
                    row.singleTrades.forEach { t ->
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            Text("${t.entryDate}→${t.exitDate} (${t.exitReason})", fontSize = 11.sp, color = LabColors.TextMuted, modifier = Modifier.weight(1f))
                            Text(Formatters.formatInrCompact(t.netPnl, true), fontSize = 11.5.sp, fontWeight = FontWeight.SemiBold, color = if (t.netPnl >= 0) LabColors.Green else LabColors.Red)
                        }
                    }
                }
                Spacer(Modifier.height(4.dp))
                OutlinedButton(
                    onClick = onOpenSingle,
                    shape = RoundedCornerShape(8.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 4.dp),
                ) {
                    Text("Open ${row.symbol} Full View", fontSize = 12.sp)
                }
            }
        }
    }
}

@Composable
private fun StatusBadge(text: String, isSl: Boolean) {
    Text(
        text = text,
        fontSize = 10.5.sp,
        fontWeight = FontWeight.Medium,
        color = if (isSl) LabColors.Amber else LabColors.Green,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
        modifier = Modifier
            .background(if (isSl) LabColors.AmberBg else LabColors.GreenBg, RoundedCornerShape(999.dp))
            .padding(horizontal = 7.dp, vertical = 2.dp),
    )
}

@Composable
fun LabCard(content: @Composable () -> Unit) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(LabColors.Surface, RoundedCornerShape(12.dp))
            .border(1.dp, LabColors.Border, RoundedCornerShape(12.dp))
            .padding(14.dp),
    ) {
        content()
    }
}
