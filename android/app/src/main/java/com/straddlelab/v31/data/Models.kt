package com.straddlelab.v31.data

data class MonthItem(
    val key: String,
    val label: String,
)

data class SymbolItem(
    val symbol: String,
    val group: String,
    val isNifty50: Boolean,
)

data class SlMultiplierOption(
    val value: Double,
    val label: String,
)

data class StrategyLeg(
    val name: String = "",
    val symbol: String = "",
    val side: String = "short",
    val lotsMult: Int = 1,
    val entryTiming: String = "dte", // "dte" | "day_of_month" | "exact_date"
    val dteTarget: Int = 7,
    val entryDay: Int = 1,
    val entryDate: String? = null,
    val otmSteps: Int = 0,
    val wingSteps: Int = 0,
    val slMult: Double = 0.75,
    val useSl: Boolean = true,
    val slMode: String = "per_leg", // "per_leg" | "combined" | "x_leg_only"
    val profitTargetPct: Double = 40.0,
    val moveToCost: Boolean = false,
    val exitBeforeDte: Int = 0,
    val mfeLockTrig: Double = 0.0,
    val mfeLockFloor: Double = 2.0,
    val combSlPct: Double = 0.0,
    val slRecoveryRounds: Int = 0,
    val recR1Otm: Int = 1,
    val recR2Otm: Int = 1,
    val recDte: Int = 7,
    val recSlMult: Double = 0.75,
    val recR1Pt: Double = 35.0,
    val recR2Pt: Double = 40.0,
    val recMtc: Boolean = true,
    val recTrendThresh: Double = 2.5,
    val recR1Cap: Int = 3,
    val recR2Cap: Int = 4,
) {
    fun normalized(index: Int = 0): StrategyLeg {
        val cleanSide = if (side.lowercase() == "long") "long" else "short"
        val cleanTiming = if (entryTiming in listOf("dte", "day_of_month", "exact_date")) entryTiming else "dte"
        val cleanSlMode = if (slMode in listOf("per_leg", "combined", "x_leg_only")) slMode else "per_leg"
        val cleanSym = symbol.trim().uppercase().let { s ->
            if (s in setOf("", "INHERIT", "DEFAULT", "SAME", "SAME AS MAIN", "ALL NIFTY 50", "ALL F&O STOCKS")) "" else s
        }
        val cleanEntryDate = if (cleanTiming == "exact_date" && !entryDate.isNullOrBlank()) entryDate.trim() else null
        val cleanWing = if (cleanSide == "short") wingSteps.coerceAtLeast(0) else 0
        val cleanDte = dteTarget.coerceAtLeast(1)
        val cleanDay = entryDay.coerceAtLeast(1)
        val cleanPt = profitTargetPct.coerceAtLeast(0.0)
        val cleanEx = exitBeforeDte.coerceAtLeast(0)
        val cleanRec = slRecoveryRounds.coerceAtLeast(0)
        val auto = buildAutoLabel(cleanSide, cleanTiming, cleanDte, cleanDay, cleanEntryDate, useSl, cleanPt, cleanEx, cleanRec, index)
        val cleanName = name.trim().ifEmpty { auto }
        return copy(
            name = cleanName,
            symbol = cleanSym,
            side = cleanSide,
            lotsMult = lotsMult.coerceAtLeast(1),
            entryTiming = cleanTiming,
            dteTarget = cleanDte,
            entryDay = cleanDay,
            entryDate = cleanEntryDate,
            otmSteps = otmSteps.coerceAtLeast(0),
            wingSteps = cleanWing,
            slMode = cleanSlMode,
            profitTargetPct = cleanPt,
            exitBeforeDte = cleanEx,
            mfeLockTrig = mfeLockTrig.coerceAtLeast(0.0),
            combSlPct = combSlPct.coerceAtLeast(0.0),
            slRecoveryRounds = cleanRec,
            recR1Otm = recR1Otm.coerceAtLeast(0),
            recR2Otm = recR2Otm.coerceAtLeast(0),
            recDte = recDte.coerceAtLeast(1),
            recR1Pt = recR1Pt.coerceAtLeast(0.0),
            recR2Pt = recR2Pt.coerceAtLeast(0.0),
            recTrendThresh = recTrendThresh.coerceAtLeast(0.0),
            recR1Cap = recR1Cap.coerceAtLeast(1),
            recR2Cap = recR2Cap.coerceAtLeast(1),
        )
    }

    fun shortSummary(index: Int): String {
        if (name.isNotBlank()) return name.trim()
        val sideTxt = if (side == "long") "Long" else "Short"
        val tTxt = when (entryTiming) {
            "dte" -> "$dteTarget-DTE"
            "exact_date" -> entryDate ?: "Exact"
            else -> "Day $entryDay"
        }
        val parts = mutableListOf("L${index + 1} $sideTxt", tTxt)
        if (side == "long" && slRecoveryRounds > 0) parts += "Phoenix-${slRecoveryRounds}R"
        else if (!useSl) parts += "No SL"
        if (profitTargetPct > 0) parts += "PT ${if (profitTargetPct % 1.0 == 0.0) profitTargetPct.toInt() else profitTargetPct}%"
        if (exitBeforeDte > 0) parts += "Exit ${exitBeforeDte}D"
        return parts.joinToString(" · ")
    }

    companion object {
        private fun buildAutoLabel(
            side: String,
            timing: String,
            dteTarget: Int,
            entryDay: Int,
            entryDate: String?,
            useSl: Boolean,
            pt: Double,
            ex: Int,
            rec: Int,
            idx: Int,
        ): String {
            val sideLbl = if (side == "long") "Long" else "Short"
            val tLbl = when {
                timing == "dte" -> "$dteTarget-DTE"
                timing == "exact_date" && !entryDate.isNullOrBlank() -> entryDate
                else -> "Day-$entryDay"
            }
            val parts = mutableListOf("L${idx + 1} $sideLbl", tLbl)
            if (side == "long" && rec > 0) parts += "Phoenix-${rec}R"
            else if (!useSl) parts += "No SL"
            if (pt > 0) parts += "PT ${if (pt % 1.0 == 0.0) pt.toInt() else pt}%"
            if (ex > 0) parts += "Exit ${ex}D"
            return parts.joinToString(" · ")
        }
    }
}

data class StrategyPreset(
    val id: String,
    val label: String,
    val isCombo: Boolean = false,
    val legs: List<StrategyLeg> = emptyList(),
)

object V31Presets {
    val SL_MULTIPLIERS = listOf(
        SlMultiplierOption(0.75, "Y × 0.75 (Recommended)"),
        SlMultiplierOption(0.5, "Y / 2 (0.50×)"),
        SlMultiplierOption(0.2, "Y × 0.20"),
        SlMultiplierOption(0.25, "Y / 4 (0.25×)"),
        SlMultiplierOption(0.3, "Y × 0.30"),
        SlMultiplierOption(0.4, "Y × 0.40"),
        SlMultiplierOption(0.6, "Y × 0.60"),
        SlMultiplierOption(0.85, "Y × 0.85"),
        SlMultiplierOption(1.0, "Y × 1.00"),
    )

    private fun baseLong(
        recRounds: Int = 6,
        trendThresh: Double = 2.5,
        r2Cap: Int = 4,
    ) = StrategyLeg(
        side = "long",
        entryTiming = "day_of_month",
        dteTarget = 15,
        entryDay = 1,
        slMult = 0.5,
        useSl = true,
        profitTargetPct = 0.0,
        mfeLockTrig = 45.0,
        mfeLockFloor = 2.0,
        slRecoveryRounds = recRounds,
        recTrendThresh = trendThresh,
        recR1Cap = 3,
        recR2Cap = r2Cap,
    )

    val ALL: List<StrategyPreset> = listOf(
        StrategyPreset(
            id = "long_phoenix_6",
            label = "Long V3: Phoenix-6 Recovery (>95% Index WR)",
            legs = listOf(baseLong(recRounds = 6, trendThresh = 2.5, r2Cap = 4)),
        ),
        StrategyPreset(
            id = "combo_long_exit7_short7",
            label = "Combo V3.1: Day-1 Long (No SL, Exit 7-DTE) + 7-DTE Short (40% PT)",
            isCombo = true,
            legs = listOf(
                StrategyLeg(
                    name = "Long Relay (No SL, Exit 7-DTE)",
                    side = "long",
                    entryTiming = "day_of_month",
                    dteTarget = 15,
                    entryDay = 1,
                    slMult = 0.5,
                    useSl = false,
                    profitTargetPct = 0.0,
                    exitBeforeDte = 7,
                ),
                StrategyLeg(
                    name = "Short Harvest (7-DTE, 40% PT)",
                    side = "short",
                    entryTiming = "dte",
                    dteTarget = 7,
                    entryDay = 1,
                    slMult = 0.75,
                    useSl = true,
                    profitTargetPct = 40.0,
                ),
            ),
        ),
        StrategyPreset(
            id = "long_phoenix_8",
            label = "Long V3: Phoenix-8 Stock/Index (>90% NIFTY50 WR)",
            legs = listOf(baseLong(recRounds = 8, trendThresh = 3.0, r2Cap = 5)),
        ),
        StrategyPreset(
            id = "long_1roll_shield",
            label = "Long V3: 1-Roll 7-DTE Shield (Same + Next Month)",
            legs = listOf(baseLong(recRounds = 2, trendThresh = 2.5, r2Cap = 4)),
        ),
        StrategyPreset(
            id = "long_same_month_shield",
            label = "Long V3: Same-Month Shield (Zero Roll, 2× Net)",
            legs = listOf(baseLong(recRounds = 1, trendThresh = 2.5, r2Cap = 4)),
        ),
        StrategyPreset(
            id = "dte7_atm_pt40",
            label = "Short: 7-DTE ATM + 40% Profit Target",
            legs = listOf(
                StrategyLeg(side = "short", entryTiming = "dte", dteTarget = 7, slMult = 0.75, useSl = true, profitTargetPct = 40.0)
            ),
        ),
        StrategyPreset(
            id = "dte7_otm1_pt35",
            label = "Short: 7-DTE OTM+1 Strangle + 35% PT",
            legs = listOf(
                StrategyLeg(side = "short", entryTiming = "dte", dteTarget = 7, otmSteps = 1, slMult = 0.75, useSl = true, profitTargetPct = 35.0)
            ),
        ),
        StrategyPreset(
            id = "day1_ironfly_pt20",
            label = "Short: Day-1 Iron Fly (Wing±1) + 20% PT",
            legs = listOf(
                StrategyLeg(side = "short", entryTiming = "day_of_month", entryDay = 1, wingSteps = 1, useSl = false, profitTargetPct = 20.0)
            ),
        ),
        StrategyPreset(
            id = "day1_long_atm",
            label = "Long Straddle: Day-1 ATM (Per-Leg SL Y/2)",
            legs = listOf(
                StrategyLeg(side = "long", entryTiming = "day_of_month", entryDay = 1, dteTarget = 15, slMult = 0.5, useSl = true, profitTargetPct = 0.0)
            ),
        ),
        StrategyPreset(
            id = "day1_long_atm_exit4",
            label = "Long Straddle: Day-1 ATM (SL Y/2, Exit 4-DTE)",
            legs = listOf(
                StrategyLeg(side = "long", entryTiming = "day_of_month", entryDay = 1, dteTarget = 15, slMult = 0.5, useSl = true, profitTargetPct = 0.0, exitBeforeDte = 4)
            ),
        ),
        StrategyPreset(
            id = "day1_long_atm_nosl",
            label = "Long Straddle: Day-1 ATM (No SL, Expiry)",
            legs = listOf(
                StrategyLeg(side = "long", entryTiming = "day_of_month", entryDay = 1, dteTarget = 15, slMult = 0.5, useSl = false, profitTargetPct = 0.0)
            ),
        ),
        StrategyPreset(id = "custom", label = "Custom Strategy Settings"),
    )
}

data class SlimOption(
    val open: Double,
    val high: Double,
    val low: Double,
    val close: Double,
    val lotSize: Int,
)

data class OptionKey(
    val strike: Double,
    val isCall: Boolean,
)

class SlimDay(
    val underlyingClose: Double,
    val lotSize: Int,
    val optionsByExpiry: Map<String, Map<OptionKey, SlimOption>>,
    val sortedStrikesByExpiry: Map<String, DoubleArray>,
)

data class DbMetadata(
    val dbPath: String,
    val schemaVersion: String,
    val generatedAt: String,
    val scope: String,
    val totalFiles: Int,
    val fromMonth: String,
    val toMonth: String,
    val months: List<MonthItem>,
    val dates: List<String>,
    val symbols: List<SymbolItem>,
)

data class ZerodhaCostBreakdown(
    val brokerage: Double = 0.0,
    val stt: Double = 0.0,
    val exchangeTxn: Double = 0.0,
    val ipft: Double = 0.0,
    val sebiCharges: Double = 0.0,
    val stampDuty: Double = 0.0,
    val gst: Double = 0.0,
    val total: Double = 0.0,
) {
    operator fun plus(other: ZerodhaCostBreakdown): ZerodhaCostBreakdown = ZerodhaCostBreakdown(
        brokerage = kotlin.math.round((brokerage + other.brokerage) * 100.0) / 100.0,
        stt = kotlin.math.round((stt + other.stt) * 100.0) / 100.0,
        exchangeTxn = kotlin.math.round((exchangeTxn + other.exchangeTxn) * 100.0) / 100.0,
        ipft = kotlin.math.round((ipft + other.ipft) * 100.0) / 100.0,
        sebiCharges = kotlin.math.round((sebiCharges + other.sebiCharges) * 100.0) / 100.0,
        stampDuty = kotlin.math.round((stampDuty + other.stampDuty) * 100.0) / 100.0,
        gst = kotlin.math.round((gst + other.gst) * 100.0) / 100.0,
        total = kotlin.math.round((total + other.total) * 100.0) / 100.0,
    )
}

data class RecoveryRoundDetail(
    val round: Int,
    val entryDate: String,
    val exitDate: String,
    val expiry: String,
    val structure: String,
    val strikes: String,
    val mult: Int,
    val qty: Int,
    val reason: String,
    val grossPnl: Double,
    val charges: ZerodhaCostBreakdown,
    val netPnl: Double,
    val margin: Double,
)

data class TradeResult(
    val month: String,
    val entryDate: String,
    val exitDate: String,
    val ceExitDate: String,
    val peExitDate: String,
    val expiry: String,
    val side: String,
    val atmStrike: Double,
    val ceStrike: Double,
    val peStrike: Double,
    val wingCeStrike: Double?,
    val wingPeStrike: Double?,
    val spotEntry: Double,
    val spotExit: Double,
    val lots: Int,
    val lotSize: Int,
    val qty: Int,
    val ceEntry: Double,
    val peEntry: Double,
    val ceExit: Double,
    val peExit: Double,
    val xLeg: String,
    val xEntry: Double,
    val yLeg: String,
    val yEntry: Double,
    val slOffset: Double,
    val xSl: Double,
    val ySl: Double,
    val combinedSl: Double,
    val ceSlHit: Boolean,
    val peSlHit: Boolean,
    val slHit: Boolean,
    val exitReason: String,
    val longGrossPnl: Double,
    val longCharges: Double,
    val longNetPnl: Double,
    val recNetPnl: Double,
    val recRoundsUsed: Int,
    val recMaxMult: Int,
    val recDetails: List<RecoveryRoundDetail>,
    val grossPnl: Double,
    val charges: ZerodhaCostBreakdown,
    val netPnl: Double,
    val estMargin: Double,
)

data class LegCell(
    val legIdx: Int,
    val name: String,
    val symbol: String,
    val side: String,
    val lots: Int,
    val qty: Int,
    val entryDate: String,
    val exitDate: String,
    val expiry: String,
    val atmStrike: Double,
    val ceStrike: Double,
    val peStrike: Double,
    val ceEntry: Double,
    val peEntry: Double,
    val ceExit: Double,
    val peExit: Double,
    val xLeg: String,
    val xSl: Double,
    val slHit: Boolean,
    val exitReason: String,
    val grossPnl: Double,
    val chargesTotal: Double,
    val netPnl: Double,
    val estMargin: Double,
    val recRoundsUsed: Int,
    val recNetPnl: Double,
    val longNetPnl: Double,
)

data class ComboCycleTrade(
    val month: String,
    val expiry: String,
    val entryDate: String,
    val exitDate: String,
    val lotSize: Int,
    val qty: Int,
    val lots: Int,
    val grossPnl: Double,
    val charges: ZerodhaCostBreakdown,
    val netPnl: Double,
    val estMargin: Double,
    val marginSum: Double,
    val slHit: Boolean,
    val slHits: Int,
    val exitReason: String,
    val legs: List<LegCell?>,
    val legCumPnls: List<Double>,
)

data class EquityCurvePoint(
    val date: String,
    val entryDate: String,
    val exitDate: String,
    val month: String,
    val netPnl: Double,
    val cumNetPnl: Double,
    val legCumPnls: List<Double> = emptyList(),
    val atmStrike: String = "",
    val expiry: String = "",
    val exitReason: String = "",
)

data class LegSummary(
    val legIdx: Int,
    val name: String,
    val symbol: String,
    val side: String,
    val lots: Int,
    val lotSize: Int,
    val lotsMult: Int,
    val totalTrades: Int,
    val wins: Int,
    val losses: Int,
    val winRate: Double,
    val slHits: Int,
    val grossPnl: Double,
    val totalCharges: Double,
    val netPnl: Double,
    val estMargin: Double,
    val maxDrawdown: Double,
    val roiPct: Double,
    val totalProfit: Double,
    val totalLoss: Double,
    val profitFactor: Double?,
)

data class BacktestSummary(
    val symbol: String,
    val isCrossStock: Boolean = false,
    val legSymbols: List<String> = emptyList(),
    val fromMonth: String,
    val toMonth: String,
    val lots: Int,
    val lotSize: Int = 0,
    val qty: Int = 0,
    val legCount: Int = 1,
    val totalStocks: Int = 0,
    val profitableStocks: Int = 0,
    val losingStocks: Int = 0,
    val stockWinRate: Double = 0.0,
    val winningStocksPnl: Double = 0.0,
    val losingStocksPnl: Double = 0.0,
    val totalTrades: Int,
    val wins: Int,
    val losses: Int,
    val winRate: Double,
    val slHits: Int,
    val recTriggered: Int = 0,
    val recNetPnl: Double = 0.0,
    val grossPnl: Double,
    val totalCharges: Double,
    val netPnl: Double,
    val avgNetPnl: Double,
    val maxDrawdown: Double,
    val estMargin: Double,
    val marginSum: Double = 0.0,
    val roiPct: Double,
    val totalProfit: Double,
    val totalLoss: Double,
    val profitFactor: Double?,
    val chargesBreakdown: ZerodhaCostBreakdown,
    val equityCurve: List<EquityCurvePoint>,
    val legSummaries: List<LegSummary> = emptyList(),
)

data class BatchStockRow(
    val symbol: String,
    val group: String,
    val lotSize: Int,
    val qty: Int,
    val totalTrades: Int,
    val wins: Int,
    val losses: Int,
    val winRate: Double,
    val slHits: Int,
    val totalProfit: Double,
    val totalLoss: Double,
    val grossPnl: Double,
    val totalCharges: Double,
    val netPnl: Double,
    val estMargin: Double,
    val roiPct: Double,
    val legNets: List<Double> = emptyList(),
    val singleTrades: List<TradeResult> = emptyList(),
    val comboTrades: List<ComboCycleTrade> = emptyList(),
)

data class BacktestResult(
    val isBatch: Boolean,
    val isCombo: Boolean,
    val scope: String = "single",
    val scopeLabel: String = "",
    val error: String? = null,
    val summary: BacktestSummary? = null,
    val trades: List<TradeResult> = emptyList(),
    val comboTrades: List<ComboCycleTrade> = emptyList(),
    val stocks: List<BatchStockRow> = emptyList(),
)
