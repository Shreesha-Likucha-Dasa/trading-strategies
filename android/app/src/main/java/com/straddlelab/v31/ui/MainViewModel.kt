package com.straddlelab.v31.ui

import android.app.Application
import android.net.Uri
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.straddlelab.v31.data.AndroidSqliteReader
import com.straddlelab.v31.data.BacktestResult
import com.straddlelab.v31.data.DbMetadata
import com.straddlelab.v31.data.StorageHelper
import com.straddlelab.v31.data.StrategyLeg
import com.straddlelab.v31.data.V31Presets
import com.straddlelab.v31.engine.BacktesterEngine
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

enum class BatchSortKey(val label: String) {
    NET_PNL("Net P&L"),
    ROI("ROI %"),
    PROFIT("Net Profit"),
    LOSS("Net Loss"),
    TRADES("Trades"),
    SYMBOL("Stock"),
}

class MainViewModel(application: Application) : AndroidViewModel(application) {
    private val appContext get() = getApplication<Application>()

    var meta by mutableStateOf<DbMetadata?>(null)
        private set
    var dbPath by mutableStateOf(StorageHelper.defaultSuggestedSdcardPath())
        private set
    var dbSourceLabel by mutableStateOf("Initializing...")
        private set
    var hasStoragePerm by mutableStateOf(StorageHelper.hasAllFilesAccess(appContext))
        private set
    var dbStatusMessage by mutableStateOf("Loading offline DB...")
        private set

    private var loadedMtime: Long = 0L

    // Form & strategy state
    var scope by mutableStateOf("nifty50") // "single" | "nifty50" | "all_stocks"
        private set
    var selectedSymbol by mutableStateOf("NIFTY")
        private set
    var fromMonth by mutableStateOf("")
        private set
    var toMonth by mutableStateOf("")
        private set
    var baseLots by mutableIntStateOf(1)
        private set
    var selectedPresetId by mutableStateOf("combo_long_exit7_short7")
        private set
    var legs by mutableStateOf(V31Presets.ALL.first { it.id == "combo_long_exit7_short7" }.legs)
        private set
    var activeLegIdx by mutableIntStateOf(0)
        private set

    // Progress & results state
    var isRunning by mutableStateOf(false)
        private set
    var progressPct by mutableIntStateOf(0)
        private set
    var progressMsg by mutableStateOf("")
        private set
    var errorMsg by mutableStateOf<String?>(null)
        private set
    var lastResult by mutableStateOf<BacktestResult?>(null)
        private set

    // Batch filter/sort state
    var batchSearch by mutableStateOf("")
    var batchSortKey by mutableStateOf(BatchSortKey.NET_PNL)
        private set
    var batchSortDesc by mutableStateOf(true)
        private set

    private var activeJob: Job? = null

    init {
        refreshPermissionAndLoad()
    }

    fun refreshPermissionAndLoad() {
        hasStoragePerm = StorageHelper.hasAllFilesAccess(appContext)
        viewModelScope.launch {
            errorMsg = null
            if (meta == null) dbStatusMessage = "Preparing offline SQLite DB..."
            val outcome = withContext(Dispatchers.IO) {
                runCatching {
                    val resolved = StorageHelper.resolveBestDb(appContext)
                        ?: throw IllegalStateException("No DB in /sdcard or APK assets.")
                    val loaded = AndroidSqliteReader(resolved.path).use { it.getMetadata() }
                    resolved to loaded
                }
            }
            outcome.onSuccess { (resolved, loaded) ->
                dbPath = resolved.path
                dbSourceLabel = resolved.sourceLabel
                loadedMtime = resolved.lastModified
                meta = loaded
                if (fromMonth.isBlank() || loaded.months.none { it.key == fromMonth }) {
                    fromMonth = loaded.months.firstOrNull()?.key ?: ""
                }
                if (toMonth.isBlank() || loaded.months.none { it.key == toMonth }) {
                    toMonth = loaded.months.lastOrNull()?.key ?: ""
                }
                if (loaded.symbols.none { it.symbol == selectedSymbol } && loaded.symbols.isNotEmpty()) {
                    selectedSymbol = loaded.symbols.first().symbol
                }
                dbStatusMessage = "${resolved.sourceLabel} · ${loaded.fromMonth} – ${loaded.toMonth} · ${loaded.totalFiles}d · ${loaded.symbols.size} syms"
            }.onFailure { err ->
                meta = null
                dbSourceLabel = "Not loaded"
                dbStatusMessage = if (!hasStoragePerm) {
                    "Grant 'All Files Access' (or Import DB) to read from /sdcard/StraddleLab/"
                } else {
                    err.message ?: "No preprocessed DB found at $dbPath"
                }
            }
        }
    }

    fun refreshIfExternalChanged() {
        val permNow = StorageHelper.hasAllFilesAccess(appContext)
        hasStoragePerm = permNow
        viewModelScope.launch {
            val resolved = withContext(Dispatchers.IO) {
                runCatching { StorageHelper.resolveBestDb(appContext) }.getOrNull()
            }
            if (resolved != null && (meta == null || resolved.path != dbPath || resolved.lastModified != loadedMtime)) {
                refreshPermissionAndLoad()
            }
        }
    }

    fun loadDatabaseAtPath(path: String, savePref: Boolean = true) {
        val clean = path.trim()
        if (clean.isEmpty()) {
            errorMsg = "Database path cannot be empty."
            return
        }
        dbPath = clean
        viewModelScope.launch {
            errorMsg = null
            val res = withContext(Dispatchers.IO) {
                runCatching {
                    val f = File(clean)
                    if (!f.exists()) throw IllegalStateException("File not found: $clean")
                    if (!f.canRead()) throw IllegalStateException("Permission denied reading: $clean")
                    val loaded = AndroidSqliteReader(clean).use { reader -> reader.getMetadata() }
                    f.lastModified() to loaded
                }
            }
            res.onSuccess { (mtime, loaded) ->
                if (savePref) StorageHelper.saveDbPath(appContext, clean)
                dbSourceLabel = if (clean.startsWith(appContext.filesDir.absolutePath)) "Imported" else "SDCard"
                loadedMtime = mtime
                meta = loaded
                if (fromMonth.isBlank() || loaded.months.none { it.key == fromMonth }) {
                    fromMonth = loaded.months.firstOrNull()?.key ?: ""
                }
                if (toMonth.isBlank() || loaded.months.none { it.key == toMonth }) {
                    toMonth = loaded.months.lastOrNull()?.key ?: ""
                }
                if (loaded.symbols.none { it.symbol == selectedSymbol } && loaded.symbols.isNotEmpty()) {
                    selectedSymbol = loaded.symbols.first().symbol
                }
                dbStatusMessage = "$dbSourceLabel · ${loaded.fromMonth} – ${loaded.toMonth} · ${loaded.totalFiles}d · ${loaded.symbols.size} syms"
            }.onFailure { err ->
                meta = null
                dbStatusMessage = err.message ?: "Failed to load DB."
            }
        }
    }

    fun importDbFromUri(uri: Uri) {
        viewModelScope.launch {
            errorMsg = null
            dbStatusMessage = "Importing SQLite database..."
            val res = withContext(Dispatchers.IO) {
                runCatching {
                    val copied = StorageHelper.copyPickedUriToAppStorage(appContext, uri)
                    val loaded = AndroidSqliteReader(copied).use { it.getMetadata() }
                    Triple(copied, File(copied).lastModified(), loaded)
                }
            }
            res.onSuccess { (copied, mtime, loaded) ->
                dbPath = copied
                dbSourceLabel = "Imported"
                loadedMtime = mtime
                meta = loaded
                fromMonth = loaded.months.firstOrNull()?.key ?: ""
                toMonth = loaded.months.lastOrNull()?.key ?: ""
                dbStatusMessage = "Imported · ${loaded.fromMonth} – ${loaded.toMonth} · ${loaded.totalFiles}d · ${loaded.symbols.size} syms"
            }.onFailure { err ->
                errorMsg = "Import failed: ${err.message}"
                dbStatusMessage = "Import failed"
            }
        }
    }

    fun updateScope(newScope: String) {
        scope = newScope
    }

    fun selectSingleSymbol(sym: String) {
        selectedSymbol = sym.trim().uppercase()
        scope = "single"
    }

    fun setMonthRange(from: String, to: String) {
        fromMonth = from
        toMonth = to
    }

    fun adjustLots(delta: Int) {
        baseLots = (baseLots + delta).coerceIn(1, 500)
    }

    fun setLotsDirect(v: Int) {
        baseLots = v.coerceIn(1, 500)
    }

    fun applyPreset(presetId: String) {
        val p = V31Presets.ALL.firstOrNull { it.id == presetId } ?: return
        selectedPresetId = presetId
        if (p.id == "custom") return
        legs = if (p.legs.isNotEmpty()) p.legs else listOf(StrategyLeg())
        activeLegIdx = 0
    }

    fun setActiveLeg(idx: Int) {
        activeLegIdx = idx.coerceIn(0, (legs.size - 1).coerceAtLeast(0))
    }

    fun updateActiveLeg(markCustom: Boolean = true, transform: (StrategyLeg) -> StrategyLeg) {
        if (legs.isEmpty()) return
        val idx = activeLegIdx.coerceIn(0, legs.lastIndex)
        val mutable = legs.toMutableList()
        mutable[idx] = transform(mutable[idx])
        legs = mutable
        if (markCustom) selectedPresetId = "custom"
    }

    fun setActiveLegSide(newSide: String) {
        updateActiveLeg(markCustom = true) { it.copy(side = if (newSide == "long") "long" else "short") }
    }

    fun addLeg(templatePresetId: String = "dte7_atm_pt40"): Int {
        val tpl = V31Presets.ALL.firstOrNull { it.id == templatePresetId && !it.isCombo && it.legs.isNotEmpty() }
        val fallbackId = if (legs.firstOrNull()?.side == "long") "dte7_atm_pt40" else "day1_long_atm_nosl"
        val src = tpl?.legs?.firstOrNull()
            ?: V31Presets.ALL.first { it.id == fallbackId }.legs.first()
        legs = legs + src.copy(name = "")
        selectedPresetId = "custom"
        activeLegIdx = legs.lastIndex
        return activeLegIdx
    }

    fun removeLeg(idx: Int) {
        if (legs.size <= 1) return
        val mutable = legs.toMutableList()
        if (idx in mutable.indices) mutable.removeAt(idx)
        legs = mutable
        activeLegIdx = activeLegIdx.coerceIn(0, mutable.lastIndex)
        selectedPresetId = "custom"
    }

    fun resolvedLegSymbolLabel(leg: StrategyLeg): String {
        if (leg.symbol.isNotBlank()) return leg.symbol
        return if (scope == "single") selectedSymbol else "Each Stock"
    }

    fun toggleBatchSort(key: BatchSortKey) {
        if (batchSortKey == key) {
            batchSortDesc = !batchSortDesc
        } else {
            batchSortKey = key
            batchSortDesc = (key != BatchSortKey.SYMBOL)
        }
    }

    fun cancelBacktest() {
        activeJob?.cancel()
        isRunning = false
    }

    fun runBacktest() {
        val currentMeta = meta
        if (currentMeta == null) {
            errorMsg = "Please load a preprocessed mobile_straddle.sqlite DB first."
            return
        }
        activeJob?.cancel()
        errorMsg = null
        isRunning = true
        progressPct = 0
        progressMsg = "Opening offline DB..."

        val allExplicit = legs.isNotEmpty() && legs.all { it.symbol.isNotBlank() }
        val reqScope = if (allExplicit) "single" else scope
        val reqSym = if (allExplicit) legs[0].symbol else selectedSymbol
        val reqFrom = fromMonth.ifBlank { currentMeta.fromMonth }
        val reqTo = toMonth.ifBlank { currentMeta.toMonth }
        val reqLots = baseLots
        val reqLegs = legs.toList()
        val activePath = currentMeta.dbPath

        activeJob = viewModelScope.launch {
            val outcome = withContext(Dispatchers.Default) {
                runCatching {
                    AndroidSqliteReader(activePath).use { reader ->
                        val onProg: (Int, Int, String) -> Unit = { done, total, msg ->
                            val pct = if (done < total) {
                                ((done.toDouble() / total.coerceAtLeast(1)) * 100.0).toInt().coerceIn(0, 99)
                            } else 100
                            viewModelScope.launch(Dispatchers.Main) {
                                progressPct = pct
                                progressMsg = msg
                            }
                        }
                        if (reqScope == "single") {
                            BacktesterEngine.runSingleBacktest(
                                db = reader,
                                meta = currentMeta,
                                symbol = reqSym,
                                fromMonth = reqFrom,
                                toMonth = reqTo,
                                legs = reqLegs,
                                baseLots = reqLots,
                                onProgress = onProg,
                            )
                        } else {
                            BacktesterEngine.runBatchBacktest(
                                db = reader,
                                meta = currentMeta,
                                scope = reqScope,
                                fromMonth = reqFrom,
                                toMonth = reqTo,
                                legs = reqLegs,
                                baseLots = reqLots,
                                onProgress = onProg,
                            )
                        }
                    }
                }
            }
            isRunning = false
            outcome.onSuccess { res ->
                if (!res.error.isNullOrBlank()) {
                    errorMsg = res.error
                } else {
                    lastResult = res
                }
            }.onFailure { err ->
                errorMsg = "Backtest failed: ${err.message}"
            }
        }
    }

    fun openSingleFromBatch(sym: String) {
        selectSingleSymbol(sym)
        runBacktest()
    }
}
