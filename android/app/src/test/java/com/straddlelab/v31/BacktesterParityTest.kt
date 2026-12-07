package com.straddlelab.v31

import com.straddlelab.v31.data.BinaryMonthDecoder
import com.straddlelab.v31.data.DbMetadata
import com.straddlelab.v31.data.MiniJson
import com.straddlelab.v31.data.SlimDay
import com.straddlelab.v31.data.SlimDbAccess
import com.straddlelab.v31.data.StrategyLeg
import com.straddlelab.v31.data.V31Presets
import com.straddlelab.v31.engine.BacktesterEngine
import com.straddlelab.v31.ui.Formatters
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.sql.Connection
import java.sql.DriverManager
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
            assertTrue("Expected Batch net ~3571403.49, got ${sb.netPnl}", abs(sb.netPnl - 3571403.49) < 0.05)
        }
    }
}
