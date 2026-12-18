package com.straddlelab.v31.data

import java.time.DayOfWeek
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.random.Random

data class GapRange(
    val start: LocalDate,
    val end: LocalDate,
    val missingWeekdays: Int,
)

data class SyncOutcome(
    val status: String, // "downloaded" | "partial" | "up_to_date" | "offline" | "cancelled"
    val checkedFrom: String?,
    val checkedTo: String?,
    val downloadedDates: List<String>,
    val missingOrHoliday: List<String>,
    val errors: List<String>,
    val summary: String,
)

object BhavSyncPlanner {
    val IST_ZONE: ZoneId = ZoneId.of("Asia/Kolkata")
    private val MONTH_NAMES = arrayOf(
        "", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
        "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
    )

    fun todayIst(): LocalDate = LocalDate.now(IST_ZONE)

    fun formatMonthLabel(ym: String): String {
        if (ym.length < 7 || ym[4] != '-') return ym
        val y = ym.substring(0, 4)
        val m = ym.substring(5, 7).toIntOrNull() ?: return ym
        if (m !in 1..12) return ym
        return "${MONTH_NAMES[m]} $y"
    }

    private fun isWeekday(d: LocalDate): Boolean =
        d.dayOfWeek != DayOfWeek.SATURDAY && d.dayOfWeek != DayOfWeek.SUNDAY

    private fun parseSortedDates(existingDates: Collection<String>, upTo: LocalDate): List<LocalDate> {
        val seen = HashSet<LocalDate>(existingDates.size * 2)
        val parsed = ArrayList<LocalDate>(existingDates.size)
        for (raw in existingDates) {
            val d = try {
                LocalDate.parse(raw.trim())
            } catch (_: Exception) {
                null
            } ?: continue
            if (!d.isAfter(upTo) && seen.add(d)) {
                parsed += d
            }
        }
        parsed.sort()
        return parsed
    }

    fun detectGapStreaks(
        existingDates: Collection<String>,
        today: LocalDate = todayIst(),
        minGapWeekdays: Int = 3,
        lookbackDays: Long? = null,
    ): List<GapRange> {
        val parsed = parseSortedDates(existingDates, today)
        if (parsed.size < 2) return emptyList()

        val existingSet = parsed.toHashSet()
        val first = parsed.first()
        val latest = parsed.last()
        val scanStart = if (lookbackDays == null) {
            first
        } else {
            val floor = today.minusDays(lookbackDays.coerceAtLeast(7L))
            if (first.isAfter(floor)) first else floor
        }

        val gaps = ArrayList<GapRange>()
        var streakStart: LocalDate? = null
        var streakEnd: LocalDate? = null
        var streakCount = 0

        var cur = scanStart
        while (!cur.isAfter(latest)) {
            if (isWeekday(cur)) {
                if (cur !in existingSet) {
                    if (streakStart == null) streakStart = cur
                    streakEnd = cur
                    streakCount++
                } else {
                    if (streakCount >= minGapWeekdays && streakStart != null && streakEnd != null) {
                        gaps += GapRange(streakStart, streakEnd, streakCount)
                    }
                    streakStart = null
                    streakEnd = null
                    streakCount = 0
                }
            }
            cur = cur.plusDays(1)
        }
        if (streakCount >= minGapWeekdays && streakStart != null && streakEnd != null) {
            gaps += GapRange(streakStart, streakEnd, streakCount)
        }
        return gaps
    }

    /**
     * Plan all missing weekdays up to [today] without forward lookback truncation,
     * automatically healing any missing in-between months/streaks (>= [minGapWeekdays])
     * within [gapLookbackDays] (or entire history if null).
     */
    fun planDatesToSync(
        existingDates: Collection<String>,
        today: LocalDate = todayIst(),
        defaultInitialDays: Long = 30L,
        gapLookbackDays: Long? = 365L,
        minGapWeekdays: Int = 3,
    ): Pair<List<LocalDate>, LocalDate?> {
        val parsed = parseSortedDates(existingDates, today)
        if (parsed.isEmpty()) {
            val out = ArrayList<LocalDate>()
            var cur = today.minusDays(defaultInitialDays.coerceAtLeast(1L))
            while (!cur.isAfter(today)) {
                if (isWeekday(cur)) out += cur
                cur = cur.plusDays(1)
            }
            return out to null
        }

        val latest = parsed.last()
        val planned = ArrayList<LocalDate>()

        val gaps = detectGapStreaks(
            existingDates = parsed.map { it.toString() },
            today = today,
            minGapWeekdays = minGapWeekdays,
            lookbackDays = gapLookbackDays,
        )
        for (g in gaps) {
            var cur = g.start
            while (!cur.isAfter(g.end)) {
                if (isWeekday(cur)) planned += cur
                cur = cur.plusDays(1)
            }
        }

        var cur = latest.plusDays(1)
        while (!cur.isAfter(today)) {
            if (isWeekday(cur)) planned += cur
            cur = cur.plusDays(1)
        }

        return planned.distinct().sorted() to latest
    }

    fun planDateRange(
        startDate: LocalDate,
        endDate: LocalDate,
        existingDates: Collection<String>,
        today: LocalDate = todayIst(),
        overwriteExisting: Boolean = false,
    ): List<LocalDate> {
        require(!startDate.isAfter(today)) { "Start date ($startDate) cannot be in the future." }
        require(!endDate.isBefore(startDate)) { "End date ($endDate) must be on or after start date." }
        val effEnd = if (endDate.isAfter(today)) today else endDate
        val existingSet = if (overwriteExisting) emptySet() else existingDates.map { it.trim() }.toHashSet()

        val out = ArrayList<LocalDate>()
        var cur = startDate
        while (!cur.isAfter(effEnd)) {
            if (isWeekday(cur) && cur.toString() !in existingSet) {
                out += cur
            }
            cur = cur.plusDays(1)
        }
        return out
    }
}

object MobileDbUpdater {

    fun syncMissingToToday(
        db: WritableMobileDb,
        fetcher: NseDayFetcher = NseArchiveHttpClient(),
        today: LocalDate = BhavSyncPlanner.todayIst(),
        gapLookbackDays: Long? = 365L,
        politeDelay: Boolean = true,
        onProgress: ((Int, Int, String) -> Unit)? = null,
        isCancelled: () -> Boolean = { false },
    ): SyncOutcome {
        onProgress?.invoke(3, 100, "Inspecting local SQLite DB...")
        db.ensureSchema()
        val metaMap = db.readMetaMap()
        val existingDates = if (metaMap["dates_json"].isNullOrBlank()) {
            emptyList()
        } else {
            MiniJson.parseMetaFromMap("", metaMap).dates
        }

        val (planned, latestExisting) = BhavSyncPlanner.planDatesToSync(
            existingDates = existingDates,
            today = today,
            defaultInitialDays = 30L,
            gapLookbackDays = gapLookbackDays,
            minGapWeekdays = 3,
        )

        if (planned.isEmpty()) {
            val msg = if (latestExisting != null) {
                "Up to date — Latest Bhavcopy is $latestExisting"
            } else {
                "No trading weekdays to check."
            }
            onProgress?.invoke(100, 100, msg)
            return SyncOutcome(
                status = "up_to_date",
                checkedFrom = null,
                checkedTo = null,
                downloadedDates = emptyList(),
                missingOrHoliday = emptyList(),
                errors = emptyList(),
                summary = msg,
            )
        }

        return executeSyncPlan(
            db = db,
            initialMetaMap = metaMap,
            plannedDates = planned,
            latestExisting = latestExisting,
            fetcher = fetcher,
            politeDelay = politeDelay,
            onProgress = onProgress,
            isCancelled = isCancelled,
        )
    }

    fun syncDateRange(
        db: WritableMobileDb,
        startDate: LocalDate,
        endDate: LocalDate,
        fetcher: NseDayFetcher = NseArchiveHttpClient(),
        today: LocalDate = BhavSyncPlanner.todayIst(),
        overwriteExisting: Boolean = false,
        politeDelay: Boolean = true,
        onProgress: ((Int, Int, String) -> Unit)? = null,
        isCancelled: () -> Boolean = { false },
    ): SyncOutcome {
        onProgress?.invoke(3, 100, "Checking requested date range...")
        db.ensureSchema()
        val metaMap = db.readMetaMap()
        val existingDates = if (metaMap["dates_json"].isNullOrBlank()) {
            emptyList()
        } else {
            MiniJson.parseMetaFromMap("", metaMap).dates
        }
        val latestExisting = existingDates.maxOrNull()?.let { runCatching { LocalDate.parse(it) }.getOrNull() }
        val planned = BhavSyncPlanner.planDateRange(
            startDate = startDate,
            endDate = endDate,
            existingDates = existingDates,
            today = today,
            overwriteExisting = overwriteExisting,
        )

        if (planned.isEmpty()) {
            val effEnd = if (endDate.isAfter(today)) today else endDate
            val msg = "All trading days in $startDate–$effEnd already exist in DB."
            onProgress?.invoke(100, 100, msg)
            return SyncOutcome(
                status = "up_to_date",
                checkedFrom = startDate.toString(),
                checkedTo = effEnd.toString(),
                downloadedDates = emptyList(),
                missingOrHoliday = emptyList(),
                errors = emptyList(),
                summary = msg,
            )
        }

        return executeSyncPlan(
            db = db,
            initialMetaMap = metaMap,
            plannedDates = planned,
            latestExisting = latestExisting,
            fetcher = fetcher,
            politeDelay = politeDelay,
            onProgress = onProgress,
            isCancelled = isCancelled,
        )
    }

    private fun executeSyncPlan(
        db: WritableMobileDb,
        initialMetaMap: Map<String, String>,
        plannedDates: List<LocalDate>,
        latestExisting: LocalDate?,
        fetcher: NseDayFetcher,
        politeDelay: Boolean,
        onProgress: ((Int, Int, String) -> Unit)?,
        isCancelled: () -> Boolean,
    ): SyncOutcome {
        val dbScope = initialMetaMap["scope"]?.takeIf { it == "nifty50" || it == "all" } ?: "all"
        val allowedSymbols: Set<String>? = if (dbScope == "nifty50") {
            BhavSymbolCatalog.NIFTY_50_STOCKS + BhavSymbolCatalog.INDEX_PRIORITY
        } else {
            null
        }

        val existingParsedMeta = if (initialMetaMap.containsKey("months_json") && initialMetaMap.containsKey("symbols_json")) {
            MiniJson.parseMetaFromMap("", initialMetaMap)
        } else {
            null
        }
        val mergedDates = existingParsedMeta?.dates?.toHashSet() ?: HashSet()
        val symbolMap = LinkedHashMap<String, SymbolItem>()
        existingParsedMeta?.symbols?.forEach { symbolMap[it.symbol] = it }
        val monthSigs = MiniJson.parseStringMap(initialMetaMap["month_sigs_json"]).toMutableMap()

        val downloaded = ArrayList<String>()
        val missingOrHoliday = ArrayList<String>()
        val errors = ArrayList<String>()
        var consecutiveErrors = 0
        var cancelled = false

        var pendingYm: String? = null
        val pendingDays = LinkedHashMap<String, Map<String, SlimDay>>()

        fun flushPendingMonth() {
            val ym = pendingYm ?: return
            if (pendingDays.isEmpty()) {
                pendingYm = null
                return
            }
            onProgress?.invoke(88, 100, "Updating SQLite DB for $ym...")
            val monthDays = db.readMonthBlobs(ym)
            for ((dt, symMap) in pendingDays) {
                monthDays[dt] = symMap.toMutableMap()
                mergedDates += dt
            }
            val perSym = LinkedHashMap<String, ArrayList<Pair<String, SlimDay>>>()
            for (dt in monthDays.keys.sorted()) {
                val dayMap = monthDays[dt] ?: continue
                for ((sym, sDay) in dayMap) {
                    perSym.getOrPut(sym) { ArrayList() }.add(dt to sDay)
                }
            }
            val encodedBlobs = LinkedHashMap<String, ByteArray>(perSym.size * 2)
            for ((sym, entries) in perSym) {
                encodedBlobs[sym] = BinaryMonthEncoder.encodeSymbolMonth(entries)
            }

            val storedMonthsSet = (db.listStoredMonths() + ym).toSortedSet()
            val finalMonths = storedMonthsSet.toList()
            val finalDates = mergedDates.filter { it.length >= 7 && it.substring(0, 7) in storedMonthsSet }.sorted()
            val monthItems = finalMonths.map { MonthItem(it, BhavSyncPlanner.formatMonthLabel(it)) }
            val sortedSyms = BhavSymbolCatalog.sortSymbols(symbolMap.values)
            val nowIso = DateTimeFormatter.ISO_INSTANT.format(Instant.now())
            monthSigs[ym] = "mobile-sync:$nowIso"

            val metaEntries = linkedMapOf(
                "schema_version" to (initialMetaMap["schema_version"] ?: "1"),
                "generated_at" to nowIso,
                "scope" to dbScope,
                "bhav_source" to (initialMetaMap["bhav_source"] ?: "NSE Archives (Mobile Sync)"),
                "from_month" to (finalMonths.firstOrNull() ?: ""),
                "to_month" to (finalMonths.lastOrNull() ?: ""),
                "total_files" to finalDates.size.toString(),
                "months_json" to MiniJson.encodeMonths(monthItems),
                "dates_json" to MiniJson.encodeStringList(finalDates),
                "symbols_json" to MiniJson.encodeSymbols(sortedSyms),
                "month_sigs_json" to MiniJson.encodeStringMap(monthSigs),
            )
            db.writeMonthAndMeta(ym, encodedBlobs, metaEntries)
            pendingDays.clear()
            pendingYm = null
        }

        val nDays = plannedDates.size
        onProgress?.invoke(6, 100, "Connecting to NSE archives ($nDays day(s) to check)...")

        for (i in 0 until nDays) {
            if (isCancelled()) {
                cancelled = true
                break
            }
            val d = plannedDates[i]
            val dIso = d.toString()
            val pct = 8 + ((i.toDouble() / nDays.coerceAtLeast(1)) * 78.0).toInt()
            onProgress?.invoke(pct, 100, "Checking NSE for $dIso (${i + 1}/$nDays)...")

            when (val res = fetcher.fetchDayZip(d)) {
                is FetchDayResult.Ok -> {
                    try {
                        val parsed = BhavcopyCsvParser.parseZip(res.zipBytes, dIso, allowedSymbols)
                        val tradeDt = if (parsed.tradeDate.length == 10 && parsed.tradeDate[4] == '-') parsed.tradeDate else dIso
                        if (parsed.daysBySym.isNotEmpty()) {
                            val ym = tradeDt.substring(0, 7)
                            if (pendingYm != null && pendingYm != ym) {
                                flushPendingMonth()
                            }
                            pendingYm = ym
                            pendingDays[tradeDt] = parsed.daysBySym
                            for ((sym, isIdx) in parsed.symbolIsIndex) {
                                if (sym !in symbolMap) {
                                    symbolMap[sym] = BhavSymbolCatalog.classifySymbol(sym, isIdx)
                                }
                            }
                            downloaded += tradeDt
                        } else {
                            missingOrHoliday += dIso
                        }
                        consecutiveErrors = 0
                        if (politeDelay && i < nDays - 1 && !isCancelled()) {
                            Thread.sleep(Random.nextLong(500L, 950L))
                        }
                    } catch (e: Exception) {
                        errors += "$dIso: ${e.message ?: "Parse error"}"
                        consecutiveErrors++
                        if (consecutiveErrors >= 2) break
                    }
                }
                is FetchDayResult.Missing -> {
                    missingOrHoliday += dIso
                    consecutiveErrors = 0
                    if (politeDelay && i < nDays - 1 && !isCancelled()) {
                        Thread.sleep(100L)
                    }
                }
                is FetchDayResult.Error -> {
                    errors += "$dIso: ${res.message}"
                    consecutiveErrors++
                    if (consecutiveErrors >= 2) break
                }
            }
        }

        flushPendingMonth()

        val chkFrom = plannedDates.first().toString()
        val chkTo = plannedDates.last().toString()

        val (status, summary) = when {
            cancelled && downloaded.isNotEmpty() ->
                "partial" to "Cancelled after saving ${downloaded.size} day(s) (${downloaded.first()}–${downloaded.last()})."
            cancelled ->
                "cancelled" to "Refresh cancelled."
            downloaded.isNotEmpty() && errors.isEmpty() ->
                "downloaded" to "Downloaded ${downloaded.size} Bhavcopy day(s) (${downloaded.first()} to ${downloaded.last()}) · DB updated."
            downloaded.isNotEmpty() && errors.isNotEmpty() ->
                "partial" to "Downloaded ${downloaded.size} day(s) (${downloaded.first()}–${downloaded.last()}), stopped on ${errors.first()}."
            errors.isNotEmpty() ->
                "offline" to "Could not reach NSE archives (${errors.first()}). Kept existing data (${latestExisting ?: "none"})."
            else ->
                "up_to_date" to "No new Bhavcopy files published yet for $chkFrom–$chkTo (Latest stays ${latestExisting ?: "none"})."
        }

        onProgress?.invoke(100, 100, summary)
        return SyncOutcome(
            status = status,
            checkedFrom = chkFrom,
            checkedTo = chkTo,
            downloadedDates = downloaded,
            missingOrHoliday = missingOrHoliday,
            errors = errors,
            summary = summary,
        )
    }
}
