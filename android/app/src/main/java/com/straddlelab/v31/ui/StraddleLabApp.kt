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
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Add
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.FolderOpen
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Tune
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.straddlelab.v31.data.V31Presets

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun StraddleLabApp(
    vm: MainViewModel,
    onGrantStoragePermission: () -> Unit,
    onPickDbFile: () -> Unit,
) {
    var showSymbolSheet by remember { mutableStateOf(false) }
    var showPresetSheet by remember { mutableStateOf(false) }
    var showAddLegSheet by remember { mutableStateOf(false) }
    var showFromMonthSheet by remember { mutableStateOf(false) }
    var showToMonthSheet by remember { mutableStateOf(false) }
    var showToppingsSheet by remember { mutableStateOf(false) }
    var showDbSheet by remember { mutableStateOf(false) }

    val meta = vm.meta
    val legs = vm.legs
    val activeLeg = legs.getOrElse(vm.activeLegIdx) { legs.first() }
    val isCombo = legs.size > 1
    val anyCustomLegSym = legs.any { it.symbol.isNotBlank() }

    Scaffold(
        containerColor = LabColors.Bg,
        topBar = {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(LabColors.Surface)
                    .statusBarsPadding()
                    .border(width = 1.dp, color = LabColors.Border)
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.weight(1f)) {
                    Box(
                        modifier = Modifier
                            .background(LabColors.Accent, RoundedCornerShape(9.dp))
                            .padding(horizontal = 9.dp, vertical = 6.dp),
                    ) {
                        Text("Δ3.1", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 13.sp)
                    }
                    Column {
                        Text("Straddle Lab V3.1", fontSize = 15.5.sp, fontWeight = FontWeight.Bold, color = LabColors.Text)
                        Text(
                            vm.dbStatusMessage,
                            fontSize = 11.sp,
                            color = if (meta != null) LabColors.Green else LabColors.Amber,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    IconButton(
                        onClick = { vm.onRefreshClicked() },
                        enabled = !vm.isSyncing && !vm.isRunning,
                    ) {
                        Icon(
                            Icons.Rounded.Refresh,
                            contentDescription = if (vm.downloadOnRefresh) "Refresh & Sync Bhavcopy till today" else "Rescan /sdcard DB",
                            tint = if (vm.isSyncing) LabColors.Blue else LabColors.Text,
                        )
                    }
                    IconButton(onClick = { showDbSheet = true }) {
                        Icon(Icons.Rounded.FolderOpen, contentDescription = "Database Setup", tint = LabColors.Blue)
                    }
                }
            }
        },
    ) { innerPadding ->
        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .navigationBarsPadding(),
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (vm.isSyncing) {
                item(key = "sync_progress_card") {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(LabColors.BlueBg, RoundedCornerShape(12.dp))
                            .border(1.dp, LabColors.Blue.copy(alpha = 0.35f), RoundedCornerShape(12.dp))
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                "Syncing NSE Bhavcopy (${vm.syncPct}%)",
                                fontSize = 13.sp,
                                fontWeight = FontWeight.Bold,
                                color = LabColors.Blue,
                            )
                            TextButton(
                                onClick = { vm.cancelSync() },
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                            ) {
                                Text("Cancel", fontSize = 12.sp, color = LabColors.Red)
                            }
                        }
                        LinearProgressIndicator(
                            progress = { vm.syncPct / 100f },
                            modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(4.dp)),
                            color = LabColors.Blue,
                            trackColor = LabColors.Surface,
                        )
                        Text(
                            vm.syncMsg,
                            fontSize = 11.5.sp,
                            color = LabColors.Text,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            } else if (!vm.syncBannerText.isNullOrBlank()) {
                item(key = "sync_status_banner") {
                    val isOk = vm.syncBannerStatus == "downloaded"
                    val isWarn = vm.syncBannerStatus in setOf("partial", "offline", "cancelled")
                    val bg = when {
                        isOk -> LabColors.GreenBg
                        isWarn -> LabColors.AmberBg
                        else -> LabColors.BlueBg
                    }
                    val borderCol = when {
                        isOk -> LabColors.Green.copy(alpha = 0.35f)
                        isWarn -> Color(0xFFFDE68A)
                        else -> LabColors.Blue.copy(alpha = 0.30f)
                    }
                    val fg = when {
                        isOk -> LabColors.Green
                        isWarn -> LabColors.Amber
                        else -> LabColors.Blue
                    }
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(bg, RoundedCornerShape(10.dp))
                            .border(1.dp, borderCol, RoundedCornerShape(10.dp))
                            .padding(horizontal = 12.dp, vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(
                            vm.syncBannerText!!,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Medium,
                            color = fg,
                            modifier = Modifier.weight(1f),
                        )
                        IconButton(
                            onClick = { vm.dismissSyncBanner() },
                            modifier = Modifier.size(24.dp),
                        ) {
                            Icon(Icons.Rounded.Close, contentDescription = "Dismiss", tint = fg, modifier = Modifier.size(16.dp))
                        }
                    }
                }
            }

            if (meta == null) {
                item(key = "db_missing_banner") {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(LabColors.AmberBg, RoundedCornerShape(12.dp))
                            .border(1.dp, Color(0xFFFDE68A), RoundedCornerShape(12.dp))
                            .padding(14.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text("Offline SQLite DB Needed", fontSize = 14.sp, fontWeight = FontWeight.Bold, color = LabColors.Amber)
                        Text(
                            "Download recent Bhavcopy directly from NSE, push mobile_straddle.sqlite to /sdcard/StraddleLab/, or import the .sqlite file.",
                            fontSize = 12.sp,
                            color = LabColors.Text,
                        )
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Button(
                                onClick = { vm.syncBhavcopyToToday(gapLookbackDays = 365L) },
                                enabled = !vm.isSyncing,
                                colors = ButtonDefaults.buttonColors(containerColor = LabColors.Accent),
                                shape = RoundedCornerShape(8.dp),
                            ) { Text("Download Recent NSE Data", fontSize = 12.sp) }
                            if (!vm.hasStoragePerm) {
                                OutlinedButton(
                                    onClick = onGrantStoragePermission,
                                    shape = RoundedCornerShape(8.dp),
                                ) { Text("Allow /sdcard Access", fontSize = 12.sp) }
                            }
                            OutlinedButton(onClick = { showDbSheet = true }, shape = RoundedCornerShape(8.dp)) {
                                Text("Setup / Import DB", fontSize = 12.sp)
                            }
                        }
                    }
                }
            }

            // Main Strategy Controls Card
            item(key = "controls_card") {
                LabCard {
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        // Stock / Scope Selector Row
                        val displayScopeTxt = when {
                            legs.all { it.symbol.isNotBlank() } -> legs.map { it.symbol }.distinct().joinToString(" + ")
                            vm.scope == "nifty50" -> "ALL NIFTY 50"
                            vm.scope == "all_stocks" -> "ALL F&O STOCKS"
                            else -> vm.selectedSymbol
                        }
                        SelectorField(
                            label = "Stock / Scope",
                            value = displayScopeTxt,
                            badge = if (vm.scope == "single" || legs.all { it.symbol.isNotBlank() }) "Single" else "Batch",
                            onClick = { showSymbolSheet = true },
                        )

                        // Preset Selector Row
                        val presetLbl = V31Presets.ALL.firstOrNull { it.id == vm.selectedPresetId }?.label ?: "Custom Strategy Settings"
                        SelectorField(
                            label = "Strategy Preset",
                            value = presetLbl,
                            badge = if (isCombo) "${legs.size} Legs" else "1 Leg",
                            onClick = { showPresetSheet = true },
                        )

                        // Month Range + Lots Stepper
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.Bottom) {
                            Box(modifier = Modifier.weight(1f)) {
                                val fromLbl = meta?.months?.firstOrNull { it.key == vm.fromMonth }?.label ?: vm.fromMonth.ifBlank { "—" }
                                SelectorField(label = "From", value = fromLbl, onClick = { showFromMonthSheet = true })
                            }
                            Box(modifier = Modifier.weight(1f)) {
                                val toLbl = meta?.months?.firstOrNull { it.key == vm.toMonth }?.label ?: vm.toMonth.ifBlank { "—" }
                                SelectorField(label = "To", value = toLbl, onClick = { showToMonthSheet = true })
                            }
                            Column(modifier = Modifier.width(108.dp)) {
                                Text("Lots", fontSize = 11.5.sp, color = LabColors.TextMuted)
                                Spacer(Modifier.height(4.dp))
                                Row(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .height(42.dp)
                                        .border(1.dp, LabColors.BorderStrong, RoundedCornerShape(8.dp))
                                        .clip(RoundedCornerShape(8.dp)),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Box(
                                        modifier = Modifier.width(34.dp).height(42.dp).background(LabColors.SurfaceMuted).clickable { vm.adjustLots(-1) },
                                        contentAlignment = Alignment.Center,
                                    ) { Text("−", fontSize = 16.sp, fontWeight = FontWeight.Bold) }
                                    Box(modifier = Modifier.weight(1f), contentAlignment = Alignment.Center) {
                                        Text("${vm.baseLots}", fontSize = 14.sp, fontWeight = FontWeight.Bold)
                                    }
                                    Box(
                                        modifier = Modifier.width(34.dp).height(42.dp).background(LabColors.SurfaceMuted).clickable { vm.adjustLots(1) },
                                        contentAlignment = Alignment.Center,
                                    ) { Text("+", fontSize = 16.sp, fontWeight = FontWeight.Bold) }
                                }
                            }
                        }

                        // Side & Scope Quick Pills
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            ChoicePill("Short", activeLeg.side == "short") { vm.setActiveLegSide("short") }
                            ChoicePill("Long", activeLeg.side == "long") { vm.setActiveLegSide("long") }
                            Spacer(Modifier.width(4.dp))
                            ChoicePill("Single", vm.scope == "single") { vm.updateScope("single") }
                            ChoicePill("NIFTY 50", vm.scope == "nifty50") { vm.updateScope("nifty50") }
                            ChoicePill("All F&O", vm.scope == "all_stocks") { vm.updateScope("all_stocks") }
                        }

                        // Multi-Strategy Basket Chips (when 2+ legs)
                        if (isCombo) {
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .background(Color(0xFFF8FAFC), RoundedCornerShape(10.dp))
                                    .border(1.dp, LabColors.Border, RoundedCornerShape(10.dp))
                                    .horizontalScroll(rememberScrollState())
                                    .padding(8.dp),
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                legs.forEachIndexed { idx, lg ->
                                    val active = idx == vm.activeLegIdx
                                    val dotCol = LabColors.LegPalette[idx % LabColors.LegPalette.size]
                                    Row(
                                        modifier = Modifier
                                            .clip(RoundedCornerShape(8.dp))
                                            .background(if (active) Color.White else LabColors.SurfaceMuted)
                                            .border(1.dp, if (active) LabColors.Accent else LabColors.Border, RoundedCornerShape(8.dp))
                                            .clickable {
                                                vm.setActiveLeg(idx)
                                                showToppingsSheet = true
                                            }
                                            .padding(horizontal = 8.dp, vertical = 6.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                                    ) {
                                        Box(modifier = Modifier.size(7.dp).background(dotCol, CircleShape))
                                        if (anyCustomLegSym) {
                                            Text(
                                                vm.resolvedLegSymbolLabel(lg),
                                                fontSize = 10.sp,
                                                fontWeight = FontWeight.Bold,
                                                color = if (lg.symbol.isNotBlank()) LabColors.Blue else LabColors.TextMuted,
                                                modifier = Modifier.background(if (lg.symbol.isNotBlank()) LabColors.BlueBg else LabColors.Surface, RoundedCornerShape(4.dp)).padding(horizontal = 5.dp, vertical = 1.dp),
                                            )
                                        }
                                        Text(lg.shortSummary(idx), fontSize = 11.5.sp, fontWeight = if (active) FontWeight.Bold else FontWeight.Medium)
                                        Text("${lg.lotsMult}×", fontSize = 10.5.sp, color = LabColors.TextMuted)
                                        Icon(
                                            Icons.Rounded.Close,
                                            contentDescription = "Remove leg",
                                            tint = LabColors.TextSoft,
                                            modifier = Modifier.size(15.dp).clickable { vm.removeLeg(idx) },
                                        )
                                    }
                                }
                                OutlinedButton(
                                    onClick = { showAddLegSheet = true },
                                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                                    shape = RoundedCornerShape(8.dp),
                                ) {
                                    Icon(Icons.Rounded.Add, contentDescription = null, modifier = Modifier.size(16.dp))
                                    Text("Leg", fontSize = 12.sp)
                                }
                            }
                        }

                        // Action Buttons Row: Customize Toppings + Combine + Run
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedButton(
                                onClick = { showToppingsSheet = true },
                                modifier = Modifier.weight(1f),
                                shape = RoundedCornerShape(9.dp),
                                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                            ) {
                                Icon(Icons.Rounded.Tune, contentDescription = null, modifier = Modifier.size(16.dp))
                                Spacer(Modifier.width(4.dp))
                                Text("Toppings", fontSize = 12.5.sp)
                            }
                            if (!isCombo) {
                                OutlinedButton(
                                    onClick = { showAddLegSheet = true },
                                    modifier = Modifier.weight(1f),
                                    shape = RoundedCornerShape(9.dp),
                                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp),
                                ) {
                                    Icon(Icons.Rounded.Add, contentDescription = null, modifier = Modifier.size(16.dp))
                                    Spacer(Modifier.width(3.dp))
                                    Text("Combine", fontSize = 12.5.sp)
                                }
                            }
                            Button(
                                onClick = { if (vm.isRunning) vm.cancelBacktest() else vm.runBacktest() },
                                enabled = meta != null || vm.isRunning,
                                modifier = Modifier.weight(1.2f),
                                colors = ButtonDefaults.buttonColors(containerColor = if (vm.isRunning) LabColors.Red else LabColors.Accent),
                                shape = RoundedCornerShape(9.dp),
                                contentPadding = PaddingValues(vertical = 10.dp),
                            ) {
                                Text(if (vm.isRunning) "Cancel (${vm.progressPct}%)" else "Run", fontSize = 13.5.sp, fontWeight = FontWeight.Bold)
                            }
                        }

                        if (vm.isRunning) {
                            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                LinearProgressIndicator(
                                    progress = { vm.progressPct / 100f },
                                    modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(4.dp)),
                                    color = LabColors.Blue,
                                    trackColor = LabColors.SurfaceMuted,
                                )
                                Text("${vm.progressPct}% · ${vm.progressMsg}", fontSize = 11.sp, color = LabColors.TextMuted, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                        }

                        if (!vm.errorMsg.isNullOrBlank()) {
                            Text(
                                text = vm.errorMsg!!,
                                fontSize = 12.sp,
                                color = LabColors.Red,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .background(LabColors.RedBg, RoundedCornerShape(8.dp))
                                    .padding(10.dp),
                            )
                        }
                    }
                }
            }

            // Results Section (or Idle Hint)
            val res = vm.lastResult
            if (res == null) {
                item(key = "idle_hint") {
                    LabCard {
                        Text(
                            "Select stock/scope, month range, lots, and preset (or Combine multi-stock legs), then tap Run. Everything runs locally on your preprocessed /sdcard SQLite DB.",
                            fontSize = 12.5.sp,
                            color = LabColors.TextMuted,
                        )
                    }
                }
            } else {
                renderResultsSection(
                    res = res,
                    batchSearch = vm.batchSearch,
                    onBatchSearchChange = { vm.batchSearch = it },
                    batchSortKey = vm.batchSortKey,
                    batchSortDesc = vm.batchSortDesc,
                    onToggleBatchSort = { vm.toggleBatchSort(it) },
                    onOpenSingleFromBatch = { sym -> vm.openSingleFromBatch(sym) },
                )
            }
        }
    }

    // Bottom Sheets
    if (showSymbolSheet && meta != null) {
        SymbolPickerSheet(
            title = "Select Stock or Portfolio Batch",
            symbols = meta.symbols,
            selectedSymbol = if (vm.scope == "single") vm.selectedSymbol else "",
            includeBatchScopes = true,
            includeInheritOption = false,
            onSelectScope = { vm.updateScope(it) },
            onSelectSymbol = { vm.selectSingleSymbol(it) },
            onDismiss = { showSymbolSheet = false },
        )
    }
    if (showPresetSheet) {
        PresetPickerSheet(
            selectedPresetId = vm.selectedPresetId,
            onlySingleTemplates = false,
            onSelect = { vm.applyPreset(it) },
            onDismiss = { showPresetSheet = false },
        )
    }
    if (showAddLegSheet) {
        PresetPickerSheet(
            selectedPresetId = "",
            onlySingleTemplates = true,
            onSelect = { tplId ->
                vm.addLeg(tplId)
                showToppingsSheet = true
            },
            onDismiss = { showAddLegSheet = false },
        )
    }
    if (showFromMonthSheet && meta != null) {
        MonthPickerSheet(
            title = "From Month",
            months = meta.months,
            selectedKey = vm.fromMonth,
            onSelect = { fm -> vm.setMonthRange(fm, vm.toMonth) },
            onDismiss = { showFromMonthSheet = false },
        )
    }
    if (showToMonthSheet && meta != null) {
        MonthPickerSheet(
            title = "To Month",
            months = meta.months,
            selectedKey = vm.toMonth,
            onSelect = { tm -> vm.setMonthRange(vm.fromMonth, tm) },
            onDismiss = { showToMonthSheet = false },
        )
    }
    if (showToppingsSheet) {
        ToppingsSheet(
            leg = activeLeg,
            legIdx = vm.activeLegIdx,
            totalLegs = legs.size,
            isCombo = isCombo,
            symbols = meta?.symbols.orEmpty(),
            dates = meta?.dates.orEmpty(),
            onUpdate = { fn -> vm.updateActiveLeg(markCustom = true, transform = fn) },
            onDismiss = { showToppingsSheet = false },
        )
    }
    if (showDbSheet) {
        DbSetupSheet(
            dbPath = vm.dbPath,
            statusText = vm.dbStatusMessage,
            hasStoragePerm = vm.hasStoragePerm,
            downloadOnRefresh = vm.downloadOnRefresh,
            isSyncing = vm.isSyncing,
            detectedGaps = vm.detectedGaps,
            onToggleDownloadOnRefresh = { vm.setDownloadOnRefreshEnabled(it) },
            onSyncTillToday = { vm.syncBhavcopyToToday(gapLookbackDays = 365L) },
            onFillAllGaps = { vm.syncBhavcopyToToday(gapLookbackDays = null) },
            onDownloadDateRange = { s, e -> vm.syncDateRange(s, e) },
            onGrantStoragePerm = onGrantStoragePermission,
            onPickFile = onPickDbFile,
            onApplyCustomPath = { p -> vm.loadDatabaseAtPath(p, savePref = true) },
            onRefresh = { vm.refreshPermissionAndLoad() },
            onDismiss = { showDbSheet = false },
        )
    }
}

@Composable
private fun SelectorField(
    label: String,
    value: String,
    badge: String? = null,
    onClick: () -> Unit,
) {
    Column(modifier = Modifier.fillMaxWidth()) {
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
            Text(label, fontSize = 11.5.sp, color = LabColors.TextMuted)
            if (badge != null) {
                Text(
                    badge,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = LabColors.TextMuted,
                    modifier = Modifier
                        .background(LabColors.SurfaceMuted, RoundedCornerShape(999.dp))
                        .border(1.dp, LabColors.Border, RoundedCornerShape(999.dp))
                        .padding(horizontal = 6.dp, vertical = 1.dp),
                )
            }
        }
        Spacer(Modifier.height(4.dp))
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .height(42.dp)
                .clip(RoundedCornerShape(8.dp))
                .border(1.dp, LabColors.BorderStrong, RoundedCornerShape(8.dp))
                .background(LabColors.Surface)
                .clickable(onClick = onClick)
                .padding(horizontal = 11.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(value, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = LabColors.Text, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
            Text("▾", fontSize = 12.sp, color = LabColors.TextMuted)
        }
    }
}
