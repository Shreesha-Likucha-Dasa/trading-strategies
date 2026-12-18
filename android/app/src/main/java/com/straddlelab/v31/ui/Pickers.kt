package com.straddlelab.v31.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.straddlelab.v31.data.BhavSyncPlanner
import com.straddlelab.v31.data.GapRange
import com.straddlelab.v31.data.MonthItem
import com.straddlelab.v31.data.StorageHelper
import com.straddlelab.v31.data.StrategyLeg
import com.straddlelab.v31.data.SymbolItem
import com.straddlelab.v31.data.V31Presets

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SymbolPickerSheet(
    title: String,
    symbols: List<SymbolItem>,
    selectedSymbol: String,
    includeBatchScopes: Boolean,
    includeInheritOption: Boolean,
    onSelectScope: ((String) -> Unit)? = null,
    onSelectSymbol: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var query by remember { mutableStateOf("") }
    val q = query.trim().uppercase()

    val filtered = remember(symbols, q) {
        if (q.isEmpty()) symbols else symbols.filter { it.symbol.contains(q) }
    }

    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState, containerColor = LabColors.Surface) {
        Column(modifier = Modifier.fillMaxWidth().fillMaxHeight(0.80f).navigationBarsPadding().padding(horizontal = 16.dp)) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Text(title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = LabColors.Text, modifier = Modifier.weight(1f))
                TextButton(onClick = onDismiss) { Text("Close") }
            }
            Spacer(Modifier.height(6.dp))
            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                placeholder = { Text("Search NIFTY, ICICIBANK, RELIANCE...") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(10.dp))

            LazyColumn(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(5.dp),
            ) {
                if (includeInheritOption && (q.isEmpty() || "SAME AS MAIN".contains(q) || "INHERIT".contains(q))) {
                    item {
                        PickerRow(
                            title = "Same as Main (Inherit)",
                            badge = "Default",
                            selected = selectedSymbol.isBlank(),
                            onClick = { onSelectSymbol(""); onDismiss() },
                        )
                    }
                }
                if (includeBatchScopes && onSelectScope != null && (q.isEmpty() || "ALL".contains(q) || "NIFTY 50".contains(q))) {
                    item { GroupHeader("Run Portfolio Batch") }
                    item {
                        PickerRow(
                            title = "ALL NIFTY 50",
                            badge = "Batch",
                            selected = false,
                            onClick = { onSelectScope("nifty50"); onDismiss() },
                        )
                    }
                    item {
                        PickerRow(
                            title = "ALL F&O STOCKS",
                            badge = "Batch",
                            selected = false,
                            onClick = { onSelectScope("all_stocks"); onDismiss() },
                        )
                    }
                }

                for (grp in listOf("Index", "NIFTY 50", "F&O Stock")) {
                    val items = filtered.filter { it.group == grp }
                    if (items.isNotEmpty()) {
                        item { GroupHeader("$grp (${items.size})") }
                        items(items, key = { "${grp}_${it.symbol}" }) { item ->
                            PickerRow(
                                title = item.symbol,
                                badge = item.group,
                                selected = item.symbol == selectedSymbol,
                                onClick = { onSelectSymbol(item.symbol); onDismiss() },
                            )
                        }
                    }
                }
            }
            Spacer(Modifier.height(12.dp))
        }
    }
}

@Composable
private fun GroupHeader(label: String) {
    Text(
        text = label.uppercase(),
        fontSize = 11.sp,
        fontWeight = FontWeight.SemiBold,
        color = LabColors.TextSoft,
        modifier = Modifier.padding(top = 12.dp, bottom = 4.dp, start = 4.dp),
    )
}

@Composable
private fun PickerRow(
    title: String,
    badge: String,
    selected: Boolean,
    highlightBadge: Boolean = false,
    onClick: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(if (selected) LabColors.BlueBg else LabColors.Surface)
            .border(
                width = 1.dp,
                color = if (selected) LabColors.Blue.copy(alpha = 0.35f) else LabColors.Border,
                shape = RoundedCornerShape(10.dp),
            )
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 11.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = title,
            fontSize = 13.5.sp,
            lineHeight = 18.sp,
            fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
            color = if (selected) LabColors.Blue else LabColors.Text,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Spacer(Modifier.width(10.dp))
        Text(
            text = badge,
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            softWrap = false,
            color = if (highlightBadge) LabColors.Blue else LabColors.TextMuted,
            modifier = Modifier
                .background(
                    if (highlightBadge) LabColors.BlueBg else LabColors.SurfaceMuted,
                    RoundedCornerShape(999.dp),
                )
                .padding(horizontal = 9.dp, vertical = 3.dp),
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PresetPickerSheet(
    selectedPresetId: String,
    onlySingleTemplates: Boolean = false,
    onSelect: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val list = remember(onlySingleTemplates) {
        if (onlySingleTemplates) V31Presets.ALL.filter { !it.isCombo && it.id != "custom" }
        else V31Presets.ALL
    }
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState, containerColor = LabColors.Surface) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(horizontal = 16.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    if (onlySingleTemplates) "Add Strategy Leg Template" else "Select Strategy Preset",
                    fontSize = 17.sp,
                    fontWeight = FontWeight.Bold,
                    color = LabColors.Text,
                    modifier = Modifier.weight(1f),
                )
                TextButton(onClick = onDismiss) { Text("Close") }
            }
            Spacer(Modifier.height(6.dp))
            LazyColumn(
                modifier = Modifier.fillMaxWidth().fillMaxHeight(0.72f),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                items(list, key = { it.id }) { p ->
                    val sel = p.id == selectedPresetId && !onlySingleTemplates
                    PickerRow(
                        title = p.label,
                        badge = if (p.id == "custom") "Custom" else if (p.isCombo) "Combo" else "Strategy",
                        selected = sel,
                        highlightBadge = p.isCombo,
                        onClick = { onSelect(p.id); onDismiss() },
                    )
                }
            }
            Spacer(Modifier.height(14.dp))
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MonthPickerSheet(
    title: String,
    months: List<MonthItem>,
    selectedKey: String,
    onSelect: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState, containerColor = LabColors.Surface) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(horizontal = 16.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(title, fontSize = 17.sp, fontWeight = FontWeight.Bold, color = LabColors.Text, modifier = Modifier.weight(1f))
                TextButton(onClick = onDismiss) { Text("Close") }
            }
            Spacer(Modifier.height(6.dp))
            LazyColumn(
                modifier = Modifier.fillMaxWidth().fillMaxHeight(0.65f),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                items(months, key = { it.key }) { m ->
                    PickerRow(
                        title = m.label,
                        badge = m.key,
                        selected = m.key == selectedKey,
                        onClick = { onSelect(m.key); onDismiss() },
                    )
                }
            }
            Spacer(Modifier.height(14.dp))
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun ToppingsSheet(
    leg: StrategyLeg,
    legIdx: Int,
    totalLegs: Int,
    isCombo: Boolean,
    symbols: List<SymbolItem>,
    dates: List<String>,
    onUpdate: ((StrategyLeg) -> StrategyLeg) -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var showLegSymPicker by remember { mutableStateOf(false) }
    var dteText by remember(legIdx, leg.dteTarget) { mutableStateOf(leg.dteTarget.toString()) }
    var exitDteText by remember(legIdx, leg.exitBeforeDte) { mutableStateOf(leg.exitBeforeDte.toString()) }
    var multText by remember(legIdx, leg.lotsMult) { mutableStateOf(leg.lotsMult.toString()) }
    var customPtText by remember(legIdx, leg.profitTargetPct) {
        mutableStateOf(if (leg.profitTargetPct > 0) leg.profitTargetPct.toInt().toString() else "0")
    }

    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState, containerColor = LabColors.Surface) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .fillMaxHeight(0.88f)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Text(
                    if (isCombo) "Customize Leg ${legIdx + 1} of $totalLegs" else "Customize Strategy Toppings",
                    fontSize = 17.sp,
                    fontWeight = FontWeight.Bold,
                    color = LabColors.Text,
                )
                TextButton(onClick = onDismiss) { Text("Done") }
            }

            if (isCombo) {
                OutlinedTextField(
                    value = leg.name,
                    onValueChange = { v -> onUpdate { it.copy(name = v) } },
                    label = { Text("Leg Label (optional)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )

                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Column(modifier = Modifier.weight(1.4f)) {
                        Text("Leg Stock (Cross-Stock)", fontSize = 11.5.sp, color = LabColors.TextMuted)
                        Spacer(Modifier.height(4.dp))
                        OutlinedButton(
                            onClick = { showLegSymPicker = true },
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(8.dp),
                        ) {
                            Text(
                                leg.symbol.ifBlank { "Same as Main" },
                                fontWeight = FontWeight.SemiBold,
                                color = if (leg.symbol.isNotBlank()) LabColors.Blue else LabColors.Text,
                            )
                        }
                    }
                    OutlinedTextField(
                        value = multText,
                        onValueChange = { v ->
                            multText = v.filter { ch -> ch.isDigit() }
                            val n = multText.toIntOrNull()?.coerceIn(1, 50)
                            if (n != null) onUpdate { it.copy(lotsMult = n) }
                        },
                        label = { Text("Lots ×") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        singleLine = true,
                        modifier = Modifier.weight(0.8f),
                    )
                }
            }

            // Side pills
            Text("Option Side", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = LabColors.TextMuted)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                ChoicePill("Short (Sell)", leg.side == "short") { onUpdate { it.copy(side = "short") } }
                ChoicePill("Long (Buy)", leg.side == "long") { onUpdate { it.copy(side = "long") } }
            }

            // Entry Timing
            Text("Entry Timing", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = LabColors.TextMuted)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                ChoicePill("N DTE", leg.entryTiming == "dte") { onUpdate { it.copy(entryTiming = "dte") } }
                ChoicePill("Day of Month", leg.entryTiming == "day_of_month") { onUpdate { it.copy(entryTiming = "day_of_month") } }
                if (dates.isNotEmpty()) {
                    ChoicePill("Exact Date", leg.entryTiming == "exact_date") {
                        onUpdate { it.copy(entryTiming = "exact_date", entryDate = it.entryDate ?: dates.last()) }
                    }
                }
            }

            when (leg.entryTiming) {
                "dte" -> OutlinedTextField(
                    value = dteText,
                    onValueChange = { v ->
                        dteText = v.filter { it.isDigit() }
                        dteText.toIntOrNull()?.let { n -> onUpdate { it.copy(dteTarget = n.coerceIn(1, 20)) } }
                    },
                    label = { Text("DTE Target (1–20 Days Before Expiry)") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                "day_of_month" -> {
                    Text("Day of Month: Day ${leg.entryDay}", fontSize = 12.sp, color = LabColors.TextMuted)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        listOf(1, 2, 3, 5, 10, 15, 20).forEach { d ->
                            ChoicePill("Day $d", leg.entryDay == d) { onUpdate { it.copy(entryDay = d) } }
                        }
                    }
                }
                else -> {
                    val recentDates = dates.takeLast(12).reversed()
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        recentDates.forEach { dt ->
                            ChoicePill(dt, leg.entryDate == dt) { onUpdate { it.copy(entryDate = dt) } }
                        }
                    }
                }
            }

            HorizontalDivider(color = LabColors.Border)

            // Strike Offset & Wings
            Text("Strike Offset & Wings", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = LabColors.TextMuted)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                ChoicePill("ATM (0)", leg.otmSteps == 0) { onUpdate { it.copy(otmSteps = 0) } }
                ChoicePill("OTM +1", leg.otmSteps == 1) { onUpdate { it.copy(otmSteps = 1) } }
                ChoicePill("OTM +2", leg.otmSteps == 2) { onUpdate { it.copy(otmSteps = 2) } }
            }
            if (leg.side == "short") {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    (0..3).forEach { w ->
                        ChoicePill(if (w == 0) "No Wings" else "Wing ±$w", leg.wingSteps == w) {
                            onUpdate { it.copy(wingSteps = w) }
                        }
                    }
                }
            }

            // SL Config
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Stop Loss Active", fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Text)
                    Text(if (leg.useSl) "Enabled (${leg.slMode})" else "No SL", fontSize = 11.5.sp, color = LabColors.TextMuted)
                }
                Spacer(Modifier.width(8.dp))
                Switch(checked = leg.useSl, onCheckedChange = { chk -> onUpdate { it.copy(useSl = chk) } })
            }

            if (leg.useSl) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    V31Presets.SL_MULTIPLIERS.forEach { opt ->
                        ChoicePill("${opt.value}×", leg.slMult == opt.value) { onUpdate { it.copy(slMult = opt.value) } }
                    }
                }
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    ChoicePill("Per-Leg SL", leg.slMode == "per_leg") { onUpdate { it.copy(slMode = "per_leg") } }
                    ChoicePill("X-Leg Only", leg.slMode == "x_leg_only") { onUpdate { it.copy(slMode = "x_leg_only") } }
                    ChoicePill("Combined SL", leg.slMode == "combined") { onUpdate { it.copy(slMode = "combined") } }
                }
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                    Text("Whipsaw Guard (Move SL to Cost)", fontSize = 13.sp, color = LabColors.Text, modifier = Modifier.weight(1f))
                    Spacer(Modifier.width(8.dp))
                    Switch(checked = leg.moveToCost, onCheckedChange = { chk -> onUpdate { it.copy(moveToCost = chk) } })
                }
            }

            // Profit Target & Custom Exit Before Expiry
            Text("Profit Target & Early Exit", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = LabColors.TextMuted)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf(0, 20, 30, 35, 40, 50, 75, 100).forEach { pt ->
                    ChoicePill(if (pt == 0) "PT Off" else "PT $pt%", leg.profitTargetPct.toInt() == pt) {
                        customPtText = pt.toString()
                        onUpdate { it.copy(profitTargetPct = pt.toDouble()) }
                    }
                }
            }

            OutlinedTextField(
                value = exitDteText,
                onValueChange = { v ->
                    exitDteText = v.filter { it.isDigit() }
                    val n = exitDteText.toIntOrNull() ?: 0
                    onUpdate { it.copy(exitBeforeDte = n.coerceAtLeast(0)) }
                },
                label = { Text("Exit Before Expiry (Any DTE; 0 = Hold Till Expiry)") },
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf(0, 1, 2, 3, 4, 5, 7, 10).forEach { ex ->
                    ChoicePill(if (ex == 0) "Expiry" else "${ex}D Early", leg.exitBeforeDte == ex) {
                        exitDteText = ex.toString()
                        onUpdate { it.copy(exitBeforeDte = ex) }
                    }
                }
            }

            if (leg.side == "long") {
                HorizontalDivider(color = LabColors.Border)
                Text("V3 LONG SHIELD & PHOENIX RECOVERY", fontSize = 11.5.sp, fontWeight = FontWeight.Bold, color = LabColors.Blue)

                Text("Phoenix Recovery Rounds", fontSize = 12.sp, color = LabColors.TextMuted)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf(0, 1, 2, 4, 6, 8).forEach { r ->
                        ChoicePill(if (r == 0) "Off" else "${r}R", leg.slRecoveryRounds == r) {
                            onUpdate { it.copy(slRecoveryRounds = r) }
                        }
                    }
                }

                Text("MFE Breakeven Lock", fontSize = 12.sp, color = LabColors.TextMuted)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf(0, 35, 45, 55).forEach { trig ->
                        ChoicePill(if (trig == 0) "Off" else "+$trig%", leg.mfeLockTrig.toInt() == trig) {
                            onUpdate { it.copy(mfeLockTrig = trig.toDouble()) }
                        }
                    }
                }

                Text("Recovery 7D Trend Filter", fontSize = 12.sp, color = LabColors.TextMuted)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf(0.0, 2.0, 2.5, 3.0).forEach { tr ->
                        ChoicePill(if (tr == 0.0) "Off" else "±$tr%", leg.recTrendThresh == tr) {
                            onUpdate { it.copy(recTrendThresh = tr) }
                        }
                    }
                }

                Text("Recovery Max Lot Cap", fontSize = 12.sp, color = LabColors.TextMuted)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf(2, 3, 4, 5).forEach { cap ->
                        ChoicePill("${cap}×", leg.recR2Cap == cap) {
                            onUpdate { it.copy(recR1Cap = minOf(3, cap), recR2Cap = cap) }
                        }
                    }
                }
            }

            Spacer(Modifier.height(20.dp))
        }
    }

    if (showLegSymPicker) {
        SymbolPickerSheet(
            title = "Select Stock for Leg ${legIdx + 1}",
            symbols = symbols,
            selectedSymbol = leg.symbol,
            includeBatchScopes = false,
            includeInheritOption = true,
            onSelectSymbol = { s -> onUpdate { it.copy(symbol = s) } },
            onDismiss = { showLegSymPicker = false },
        )
    }
}

@Composable
fun ChoicePill(label: String, selected: Boolean, onClick: () -> Unit) {
    Box(
        modifier = Modifier
            .clip(RoundedCornerShape(8.dp))
            .background(if (selected) LabColors.Accent else LabColors.SurfaceMuted)
            .border(1.dp, if (selected) LabColors.Accent else LabColors.Border, RoundedCornerShape(8.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 11.dp, vertical = 6.dp),
    ) {
        Text(
            text = label,
            fontSize = 12.sp,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium,
            color = if (selected) Color.White else LabColors.Text,
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DbSetupSheet(
    dbPath: String,
    statusText: String,
    hasStoragePerm: Boolean,
    downloadOnRefresh: Boolean,
    isSyncing: Boolean,
    detectedGaps: List<GapRange>,
    onToggleDownloadOnRefresh: (Boolean) -> Unit,
    onSyncTillToday: () -> Unit,
    onFillAllGaps: () -> Unit,
    onDownloadDateRange: (String, String) -> Unit,
    onGrantStoragePerm: () -> Unit,
    onPickFile: () -> Unit,
    onApplyCustomPath: (String) -> Unit,
    onRefresh: () -> Unit,
    onDismiss: () -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var pathEdit by remember(dbPath) { mutableStateOf(dbPath) }
    val todayIst = remember { BhavSyncPlanner.todayIst() }
    var dlFrom by remember { mutableStateOf(todayIst.minusDays(30).toString()) }
    var dlTo by remember { mutableStateOf(todayIst.toString()) }

    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = sheetState, containerColor = LabColors.Surface) {
        Column(
            modifier = Modifier.fillMaxWidth().navigationBarsPadding().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Text("Database & NSE Bhavcopy Sync", fontSize = 17.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
                TextButton(onClick = onDismiss) { Text("Close") }
            }
            Text(
                "Works offline with /sdcard or APK-bundled SQLite DB, and can download NSE F&O Bhavcopy up to today to update your DB directly on mobile.",
                fontSize = 12.5.sp,
                color = LabColors.TextMuted,
            )

            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(LabColors.SurfaceMuted, RoundedCornerShape(10.dp))
                    .border(1.dp, LabColors.Border, RoundedCornerShape(10.dp))
                    .padding(12.dp),
            ) {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("Active: $statusText", fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Text)
                    Text("SDCard check path: ${StorageHelper.defaultSuggestedSdcardPath()}", fontSize = 11.5.sp, color = LabColors.TextMuted)
                }
            }

            // Online NSE Bhavcopy Sync Section
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(LabColors.BlueBg, RoundedCornerShape(10.dp))
                    .border(1.dp, LabColors.Blue.copy(alpha = 0.25f), RoundedCornerShape(10.dp))
                    .padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text("Online NSE Bhavcopy Sync", fontSize = 13.5.sp, fontWeight = FontWeight.Bold, color = LabColors.Blue)

                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text("Download till today on Refresh", fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Text)
                        Text(
                            "When enabled, tapping ↻ fetches missing NSE Bhavcopy up to today and updates DB (including missed months).",
                            fontSize = 11.sp,
                            color = LabColors.TextMuted,
                        )
                    }
                    Spacer(Modifier.width(8.dp))
                    Switch(checked = downloadOnRefresh, onCheckedChange = onToggleDownloadOnRefresh)
                }

                Button(
                    onClick = { onSyncTillToday(); onDismiss() },
                    enabled = !isSyncing,
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.buttonColors(containerColor = LabColors.Accent),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Text("↻ Sync & Update DB Till Today ($todayIst)")
                }

                if (detectedGaps.isNotEmpty()) {
                    val gapPreview = detectedGaps.take(3).joinToString(", ") { "${it.start}..${it.end}" }
                    val moreTxt = if (detectedGaps.size > 3) " (+${detectedGaps.size - 3} more)" else ""
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(LabColors.AmberBg, RoundedCornerShape(8.dp))
                            .border(1.dp, Color(0xFFFDE68A), RoundedCornerShape(8.dp))
                            .padding(10.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Text(
                            "Detected ${detectedGaps.size} missing date gap(s): $gapPreview$moreTxt",
                            fontSize = 11.5.sp,
                            color = LabColors.Amber,
                            fontWeight = FontWeight.Medium,
                        )
                        OutlinedButton(
                            onClick = { onFillAllGaps(); onDismiss() },
                            enabled = !isSyncing,
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(8.dp),
                        ) {
                            Text("Fill All Missing In-Between Months/Gaps", fontSize = 12.sp)
                        }
                    }
                }

                HorizontalDivider(color = LabColors.Blue.copy(alpha = 0.2f))
                Text("Download Specific Date Range", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Text)
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = dlFrom,
                        onValueChange = { dlFrom = it },
                        label = { Text("From (YYYY-MM-DD)") },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = dlTo,
                        onValueChange = { dlTo = it },
                        label = { Text("To (YYYY-MM-DD)") },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                    )
                }
                OutlinedButton(
                    onClick = { onDownloadDateRange(dlFrom, dlTo); onDismiss() },
                    enabled = !isSyncing,
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Text("Download Date Range & Merge into DB", fontSize = 12.5.sp)
                }
            }

            HorizontalDivider(color = LabColors.Border)

            if (!hasStoragePerm) {
                Button(
                    onClick = onGrantStoragePerm,
                    modifier = Modifier.fillMaxWidth(),
                    colors = ButtonDefaults.buttonColors(containerColor = LabColors.Blue),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Text("Allow All Files Access (Read/Write /sdcard Directly)")
                }
            }

            OutlinedButton(
                onClick = onPickFile,
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(10.dp),
            ) {
                Text("Browse / Import .sqlite File (No Extra Permission)")
            }

            OutlinedTextField(
                value = pathEdit,
                onValueChange = { pathEdit = it },
                label = { Text("Custom /sdcard SQLite Path") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )

            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedButton(
                    onClick = { onRefresh(); onDismiss() },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Text("↻ Rescan /sdcard")
                }
                Button(
                    onClick = { onApplyCustomPath(pathEdit); onDismiss() },
                    modifier = Modifier.weight(1f),
                    colors = ButtonDefaults.buttonColors(containerColor = LabColors.Accent),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Text("Load Path")
                }
            }

            Spacer(Modifier.height(18.dp))
        }
    }
}
