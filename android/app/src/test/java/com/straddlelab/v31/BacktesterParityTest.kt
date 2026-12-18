package com.straddlelab.v31

import com.straddlelab.v31.data.BhavSyncPlanner
import com.straddlelab.v31.data.BhavcopyCsvParser
import com.straddlelab.v31.data.BinaryMonthDecoder
import com.straddlelab.v31.data.DbMetadata
import com.straddlelab.v31.data.FetchDayResult
import com.straddlelab.v31.data.MiniJson
import com.straddlelab.v31.data.MobileDbUpdater
import com.straddlelab.v31.data.NseDayFetcher
import com.straddlelab.v31.data.SlimDay
import com.straddlelab.v31.data.SlimDbAccess
import com.straddlelab.v31.data.StrategyLeg
import com.straddlelab.v31.data.V31Presets
import com.straddlelab.v31.data.WritableMobileDb
import com.straddlelab.v31.engine.BacktesterEngine
import com.straddlelab.v31.ui.Formatters
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Files
import java.sql.Connection
import java.sql.DriverManager
import java.time.DayOfWeek
import java.time.LocalDate
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.math.abs

private class JvmJdbcSqliteReader(private val dbPath: String) : SlimDbAccess {
    private val conn: Connection = DriverManager.getConnection("jdbc:sqlite:$dbPath")

    override fun getMetadata(): DbMetadata {
        val rows = HashMap<String, String>()
        conn.createStatement().use { st ->
            st.executeQuery("SELECT key, value FROM meta_info").use { rs ->
                while (rs.next()) {
                    rows[rs.getString(1)] = rs.getString(2)
                }
            }
        }
        return MiniJson.parseMetaFromMap(dbPath, rows)
    }

    override fun loadMonthForSymbols(ym: String, symbols: Set<String>?): Map<String, Map<String, SlimDay>> {
        val out = HashMap<String, MutableMap<String, SlimDay>>()
        if (symbols != null && symbols.size <= 8) {
            if (symbols.isEmpty()) return out
            val ph = symbols.joinToString(",") { "?" }
            conn.prepareStatement("SELECT sym, payload FROM month_blobs WHERE ym = ? AND sym IN ($ph)").use { ps ->
                ps.setString(1, ym)
                symbols.forEachIndexed { idx, s -> ps.setString(idx + 2, s) }
                ps.executeQuery().use { rs ->
                    while (rs.next()) {
                        BinaryMonthDecoder.decodeSymbolMonth(rs.getBytes(2), out, rs.getString(1))
                    }
                }
            }
            return out
        }
        conn.prepareStatement("SELECT sym, payload FROM month_blobs WHERE ym = ?").use { ps ->
            ps.setString(1, ym)
            ps.executeQuery().use { rs ->
                while (rs.next()) {
                    val sym = rs.getString(1)
                    if (symbols != null && sym !in symbols) continue
                    BinaryMonthDecoder.decodeSymbolMonth(rs.getBytes(2), out, sym)
                }
            }
        }
        return out
    }

    override fun close() {
        if (!conn.isClosed) conn.close()
    }
}

private class JvmJdbcWritableDb(private val dbPath: String) : WritableMobileDb {
    private val conn: Connection = DriverManager.getConnection("jdbc:sqlite:$dbPath")

    override fun ensureSchema() {
        conn.createStatement().use { st ->
            st.execute("PRAGMA journal_mode=DELETE;")
            st.execute("PRAGMA synchronous=NORMAL;")
            st.execute("CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            st.execute("CREATE TABLE IF NOT EXISTS month_blobs (ym TEXT NOT NULL, sym TEXT NOT NULL, payload BLOB NOT NULL, PRIMARY KEY (ym, sym))")
        }
    }

    override fun readMetaMap(): Map<String, String> {
        val out = LinkedHashMap<String, String>()
        conn.createStatement().use { st ->
            st.executeQuery("SELECT key, value FROM meta_info").use { rs ->
                while (rs.next()) out[rs.getString(1)] = rs.getString(2)
            }
        }
        return out
    }

    override fun readMonthBlobs(ym: String): MutableMap<String, MutableMap<String, SlimDay>> {
        val out = HashMap<String, MutableMap<String, SlimDay>>()
        conn.prepareStatement("SELECT sym, payload FROM month_blobs WHERE ym = ?").use { ps ->
            ps.setString(1, ym)
            ps.executeQuery().use { rs ->
                while (rs.next()) {
                    BinaryMonthDecoder.decodeSymbolMonth(rs.getBytes(2), out, rs.getString(1))
                }
            }
        }
        return out
    }

    override fun listStoredMonths(): List<String> {
        val out = ArrayList<String>()
        conn.createStatement().use { st ->
            st.executeQuery("SELECT DISTINCT ym FROM month_blobs ORDER BY ym ASC").use { rs ->
                while (rs.next()) out += rs.getString(1)
            }
        }
        return out
    }

    override fun writeMonthAndMeta(
        ym: String,
        encodedBlobs: Map<String, ByteArray>,
        metaEntries: Map<String, String>,
    ) {
        conn.autoCommit = false
        try {
            conn.prepareStatement("DELETE FROM month_blobs WHERE ym = ?").use { ps ->
                ps.setString(1, ym)
                ps.executeUpdate()
            }
            conn.prepareStatement("INSERT INTO month_blobs (ym, sym, payload) VALUES (?, ?, ?)").use { ps ->
                for ((sym, payload) in encodedBlobs) {
                    ps.setString(1, ym)
                    ps.setString(2, sym)
                    ps.setBytes(3, payload)
                    ps.addBatch()
                }
                ps.executeBatch()
            }
            conn.prepareStatement("INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)").use { ps ->
                for ((k, v) in metaEntries) {
                    ps.setString(1, k)
                    ps.setString(2, v)
                    ps.addBatch()
                }
                ps.executeBatch()
            }
            conn.commit()
        } catch (e: Exception) {
            conn.rollback()
            throw e
        } finally {
            conn.autoCommit = true
        }
    }

    override fun writeMetaOnly(metaEntries: Map<String, String>) {
        conn.prepareStatement("INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)").use { ps ->
            for ((k, v) in metaEntries) {
                ps.setString(1, k)
                ps.setString(2, v)
                ps.addBatch()
            }
            ps.executeBatch()
        }
    }

    override fun close() {
        if (!conn.isClosed) conn.close()
    }
}

class BacktesterParityTest {

    private fun locateTestDb(): File? {
        val candidates = listOf(
            File("/tmp/test_mobile_2026.sqlite"),
            File("dist/mobile_straddle.sqlite"),
            File("../android/dist/mobile_straddle.sqlite"),
        )
        return candidates.firstOrNull { it.isFile && it.length() > 4096 }
    }

    @Test
    fun formattersMatchIndianNotation() {
        assertEquals("+₹1,40,434.18", Formatters.formatInr(140434.18, withSign = true))
        assertEquals("-₹24,980.09", Formatters.formatInr(-24980.09, withSign = true))
        assertEquals("₹3.46 L", Formatters.formatInrCompact(346326.80))
    }

    @Test
    fun parityWithDesktopV31EngineOn2026Data() {
        val dbFile = locateTestDb()
        assumeTrue("Preprocessed /tmp/test_mobile_2026.sqlite not found; skipping DB parity checks.", dbFile != null)

        JvmJdbcSqliteReader(dbFile!!.absolutePath).use { reader ->
            val meta = reader.getMetadata()
            assertTrue(meta.months.any { it.key == "2026-01" })
            assertTrue(meta.months.any { it.key == "2026-11" })

            val comboLegs = V31Presets.ALL.first { it.id == "combo_long_exit7_short7" }.legs

            // 1. Combo NIFTY 2026
            val resCombo = BacktesterEngine.runSingleBacktest(
                db = reader, meta = meta, symbol = "NIFTY",
                fromMonth = "2026-01", toMonth = "2026-11",
                legs = comboLegs, baseLots = 1,
            )
            assertNull(resCombo.error ?: "", resCombo.error)
            val s = resCombo.summary!!
            assertEquals(11, s.totalTrades)
            assertEquals(8, s.wins)
            assertEquals(3, s.losses)
            assertTrue("Expected NIFTY combo net ~140434.18, got ${s.netPnl}", abs(s.netPnl - 140434.18) < 1.0)
            assertTrue("Expected totalProfit ~165414.27, got ${s.totalProfit}", abs(s.totalProfit - 165414.27) < 1.0)
            assertTrue("Expected totalLoss ~-24980.09, got ${s.totalLoss}", abs(s.totalLoss - (-24980.09)) < 1.0)

            // 2. 3-Leg Custom NIFTY 2026
            val legs3 = listOf(
                comboLegs[0],
                comboLegs[1].copy(lotsMult = 2, profitTargetPct = 35.0),
                StrategyLeg(
                    name = "Extra IronFly",
                    side = "short",
                    lotsMult = 1,
                    entryTiming = "day_of_month",
                    entryDay = 1,
                    wingSteps = 1,
                    useSl = false,
                    profitTargetPct = 20.0,
                ),
            )
            val res3 = BacktesterEngine.runSingleBacktest(
                db = reader, meta = meta, symbol = "NIFTY",
                fromMonth = "2026-01", toMonth = "2026-11",
                legs = legs3, baseLots = 1,
            )
            assertNull(res3.error)
            assertEquals(3, res3.summary!!.legSummaries.size)
            val diag3 = res3.summary!!.legSummaries.joinToString(", ") { "${it.name}=${it.netPnl} (g=${it.grossPnl},c=${it.totalCharges})" }
            assertTrue("Expected 3-leg net ~200224.57, got ${res3.summary!!.netPnl} | legs: $diag3", abs(res3.summary!!.netPnl - 200224.57) < 1.0)

            // 3. Cross-Stock Combo (ICICIBANK + NIFTY) 2026
            val crossLegs = listOf(
                comboLegs[0].copy(symbol = "ICICIBANK"),
                comboLegs[1].copy(symbol = "NIFTY"),
            )
            val resCross = BacktesterEngine.runBatchBacktest(
                db = reader, meta = meta, scope = "nifty50",
                fromMonth = "2026-01", toMonth = "2026-11",
                legs = crossLegs, baseLots = 1,
            )
            assertNull(resCross.error)
            val sc = resCross.summary!!
            assertTrue(sc.isCrossStock)
            assertEquals("ICICIBANK + NIFTY", sc.symbol)
            assertEquals(11, sc.wins)
            assertEquals(0, sc.losses)
            assertTrue("Expected cross net ~346326.80, got ${sc.netPnl}", abs(sc.netPnl - 346326.80) < 1.0)

            // 4. Phoenix-6 Long Recovery NIFTY 2026
            val p6 = V31Presets.ALL.first { it.id == "long_phoenix_6" }.legs
            val resP6 = BacktesterEngine.runSingleBacktest(
                db = reader, meta = meta, symbol = "NIFTY",
                fromMonth = "2026-01", toMonth = "2026-11",
                legs = p6, baseLots = 1,
            )
            assertNull(resP6.error)
            assertTrue("Expected Phoenix-6 net ~382727.24, got ${resP6.summary!!.netPnl}", abs(resP6.summary!!.netPnl - 382727.24) < 1.0)

            // 5. Batch Combo NIFTY50 2026 (51 stocks)
            val resBatch = BacktesterEngine.runBatchBacktest(
                db = reader, meta = meta, scope = "nifty50",
                fromMonth = "2026-01", toMonth = "2026-11",
                legs = comboLegs, baseLots = 1,
            )
            assertNull(resBatch.error)
            val sb = resBatch.summary!!
            assertNotNull(sb)
            assertEquals(51, sb.totalStocks)
            assertTrue("Expected Batch net ~3579133.83, got ${sb.netPnl}", abs(sb.netPnl - 3579133.83) < 0.05)
        }
    }

    private fun buildZipCsv(filename: String, csv: String): ByteArray {
        val baos = ByteArrayOutputStream()
        ZipOutputStream(baos).use { zos ->
            zos.putNextEntry(ZipEntry(filename))
            zos.write(csv.toByteArray(Charsets.UTF_8))
            zos.closeEntry()
        }
        return baos.toByteArray()
    }

    private fun makeUdiffDayZip(tradeDate: String, spot: Double, ceClose: Double, peClose: Double): ByteArray {
        val ym = tradeDate.substring(0, 7)
        val monthlyExp = if (ym == "2026-11") "2026-11-26" else "2026-12-31"
        val weeklyExp = if (ym == "2026-11") "2026-11-19" else "2026-12-10"
        val csv = buildString {
            appendLine("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks")
            appendLine("$tradeDate,$tradeDate,FO,NSE,IDO,1,,NIFTY,,$weeklyExp,$weeklyExp,25000,CE,NIFTYW,100,110,90,105,105,100,$spot,105,1000,0,100,1000,10,F1,75,")
            appendLine("$tradeDate,$tradeDate,FO,NSE,IDO,2,,NIFTY,,$monthlyExp,$monthlyExp,25000,CE,NIFTYMCE,$ceClose,${ceClose + 10.0},${ceClose - 10.0},$ceClose,$ceClose,$ceClose,$spot,$ceClose,1000,0,100,1000,10,F1,75,")
            appendLine("$tradeDate,$tradeDate,FO,NSE,IDO,3,,NIFTY,,$monthlyExp,$monthlyExp,25000,PE,NIFTYMPE,$peClose,${peClose + 10.0},${peClose - 10.0},$peClose,$peClose,$peClose,$spot,$peClose,1000,0,100,1000,10,F1,75,")
            appendLine("$tradeDate,$tradeDate,FO,NSE,STO,4,,ICICIBANK,,$monthlyExp,$monthlyExp,1300,CE,ICICICE,25,28,22,26,26,25,1302,26,7000,0,100,1000,10,F1,700,")
            appendLine("$tradeDate,$tradeDate,FO,NSE,STO,5,,ICICIBANK,,$monthlyExp,$monthlyExp,1300,PE,ICICIPE,24,27,21,23,23,24,1302,23,7000,0,100,1000,10,F1,700,")
        }
        return buildZipCsv("BhavCopy_$tradeDate.csv", csv)
    }

    @Test
    fun bhavSyncPlannerDoesNotMissInBetweenMonths() {
        // 1. >60-day tail from 2026-08-28 to 2026-12-18 must include 09, 10, 11, 12
        val (tailPlan, latest) = BhavSyncPlanner.planDatesToSync(
            existingDates = listOf("2026-08-28"),
            today = LocalDate.of(2026, 12, 18),
        )
        assertEquals(LocalDate.of(2026, 8, 28), latest)
        val tailMonths = tailPlan.map { it.toString().substring(0, 7) }.distinct()
        assertEquals(listOf("2026-08", "2026-09", "2026-10", "2026-11", "2026-12"), tailMonths)

        // 2. Missing in-between months (2026-09 & 2026-10) when 2026-08 & 2026-11 exist
        val existingWithGap = mutableListOf("2026-08-28")
        var d = LocalDate.of(2026, 11, 2)
        while (!d.isAfter(LocalDate.of(2026, 11, 30))) {
            if (d.dayOfWeek != DayOfWeek.SATURDAY && d.dayOfWeek != DayOfWeek.SUNDAY) {
                existingWithGap += d.toString()
            }
            d = d.plusDays(1)
        }
        val (gapPlan, _) = BhavSyncPlanner.planDatesToSync(
            existingDates = existingWithGap,
            today = LocalDate.of(2026, 12, 18),
        )
        val gapMonths = gapPlan.map { it.toString().substring(0, 7) }.distinct()
        assertTrue("Expected 2026-09 to be healed", "2026-09" in gapMonths)
        assertTrue("Expected 2026-10 to be healed", "2026-10" in gapMonths)
        assertTrue("Expected 2026-12 tail to be included", "2026-12" in gapMonths)

        // 3. Normal 1-2 day market holidays must NOT trigger false gap streaks
        val normalDates = listOf("2026-10-01", "2026-10-05", "2026-10-06") // 2026-10-02 is 1 weekday holiday
        val gaps = BhavSyncPlanner.detectGapStreaks(normalDates, today = LocalDate.of(2026, 10, 6))
        assertTrue("1-day holiday should not trigger gap streak", gaps.isEmpty())
    }

    @Test
    fun mobileDbUpdaterMergesMonthsAndRunsBacktestCleanly() {
        val tmpDir = Files.createTempDirectory("straddle_updater_test").toFile()
        try {
            val dbFile = File(tmpDir, "mobile_straddle.sqlite")
            val seedFetcher = object : NseDayFetcher {
                override fun fetchDayZip(date: LocalDate): FetchDayResult {
                    return when (date.toString()) {
                        "2026-11-02" -> FetchDayResult.Ok(makeUdiffDayZip("2026-11-02", 25010.0, 220.0, 210.0), "UDiFF")
                        "2026-11-03" -> FetchDayResult.Ok(makeUdiffDayZip("2026-11-03", 25020.0, 215.0, 205.0), "UDiFF")
                        else -> FetchDayResult.Missing
                    }
                }
            }

            // Seed initial DB up to 2026-11-03 via date range
            JvmJdbcWritableDb(dbFile.absolutePath).use { wdb ->
                val seedRes = MobileDbUpdater.syncDateRange(
                    db = wdb,
                    startDate = LocalDate.of(2026, 11, 2),
                    endDate = LocalDate.of(2026, 11, 3),
                    fetcher = seedFetcher,
                    today = LocalDate.of(2026, 11, 3),
                    politeDelay = false,
                )
                assertEquals("downloaded", seedRes.status)
                assertEquals(listOf("2026-11-02", "2026-11-03"), seedRes.downloadedDates)
            }

            // Now refresh up to 2026-12-03, skipping >0 days and adding more 2026-11 + 2026-12 days
            val refreshFetcher = object : NseDayFetcher {
                override fun fetchDayZip(date: LocalDate): FetchDayResult {
                    return when (date.toString()) {
                        "2026-11-26" -> FetchDayResult.Ok(makeUdiffDayZip("2026-11-26", 25040.0, 120.0, 110.0), "UDiFF")
                        "2026-12-01" -> FetchDayResult.Ok(makeUdiffDayZip("2026-12-01", 25050.0, 240.0, 230.0), "UDiFF")
                        "2026-12-02" -> FetchDayResult.Ok(makeUdiffDayZip("2026-12-02", 25060.0, 180.0, 170.0), "UDiFF")
                        else -> FetchDayResult.Missing
                    }
                }
            }

            JvmJdbcWritableDb(dbFile.absolutePath).use { wdb ->
                val syncRes = MobileDbUpdater.syncMissingToToday(
                    db = wdb,
                    fetcher = refreshFetcher,
                    today = LocalDate.of(2026, 12, 3),
                    politeDelay = false,
                )
                assertEquals("downloaded", syncRes.status)
                assertEquals(listOf("2026-11-26", "2026-12-01", "2026-12-02"), syncRes.downloadedDates)
            }

            // Verify merged DB preserves 2026-11-02 & 2026-11-03 AND has 2026-11-26, 2026-12-01, 2026-12-02
            JvmJdbcSqliteReader(dbFile.absolutePath).use { reader ->
                val meta = reader.getMetadata()
                assertEquals("2026-11", meta.fromMonth)
                assertEquals("2026-12", meta.toMonth)
                assertEquals(listOf("2026-11-02", "2026-11-03", "2026-11-26", "2026-12-01", "2026-12-02"), meta.dates)
                assertEquals(listOf("2026-11", "2026-12"), meta.months.map { it.key })

                val nov = reader.loadMonthForSymbols("2026-11", setOf("NIFTY"))
                assertEquals(setOf("2026-11-02", "2026-11-03", "2026-11-26"), nov.keys)
                val novDay = nov["2026-11-02"]!!["NIFTY"]!!
                // Weekly expiry 2026-11-19 must be filtered out; only monthly 2026-11-26 kept
                assertEquals(setOf("2026-11-26"), novDay.optionsByExpiry.keys)
                assertEquals(75, novDay.lotSize)

                val bt = BacktesterEngine.runSingleBacktest(
                    db = reader,
                    meta = meta,
                    symbol = "NIFTY",
                    fromMonth = "2026-11",
                    toMonth = "2026-12",
                    legs = listOf(StrategyLeg(side = "short", entryTiming = "day_of_month", entryDay = 1, useSl = true, slMult = 0.75, profitTargetPct = 40.0)),
                    baseLots = 1,
                )
                assertNull(bt.error ?: "", bt.error)
                assertEquals(2, bt.summary!!.totalTrades)
            }
        } finally {
            tmpDir.deleteRecursively()
        }
    }

    @Test
    fun legacyCsvParsingNormalizesDatesAndDerivesLots() {
        val legacyCsv = buildString {
            appendLine("INSTRUMENT,SYMBOL,EXPIRY_DT,STRIKE_PR,OPTION_TYP,OPEN,HIGH,LOW,CLOSE,SETTLE_PR,CONTRACTS,VAL_INLAKH,OPEN_INT,CHG_IN_OI,TIMESTAMP,")
            appendLine("FUTIDX,NIFTY,25-Jan-2024,0,XX,21500,21600,21450,21550,21550,1000,10775.0,500000,5000,15-JAN-2024,")
            appendLine("OPTIDX,NIFTY,18-Jan-2024,21500,CE,100,120,90,110,110,500,500,250000,1000,15-JAN-2024,")
            appendLine("OPTIDX,NIFTY,25-Jan-2024,21500,CE,200,220,180,210,210,500,500,250000,1000,15-JAN-2024,")
            appendLine("OPTIDX,NIFTY,25-Jan-2024,21500,PE,190,210,170,195,195,500,500,250000,1000,15-JAN-2024,")
        }
        val zip = buildZipCsv("fo15JAN2024bhav.csv", legacyCsv)
        val parsed = BhavcopyCsvParser.parseZip(zip, "2024-01-15")
        assertEquals("2024-01-15", parsed.tradeDate)
        val nifty = parsed.daysBySym["NIFTY"]!!
        assertEquals(50, nifty.lotSize)
        assertEquals(setOf("2024-01-25"), nifty.optionsByExpiry.keys)
        assertFalse(nifty.optionsByExpiry.containsKey("2024-01-18"))
    }
}
