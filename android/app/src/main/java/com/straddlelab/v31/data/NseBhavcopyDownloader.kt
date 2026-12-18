package com.straddlelab.v31.data

import java.io.BufferedReader
import java.io.ByteArrayInputStream
import java.io.IOException
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URL
import java.net.UnknownHostException
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.zip.ZipInputStream
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.roundToInt

sealed class FetchDayResult {
    data class Ok(val zipBytes: ByteArray, val format: String) : FetchDayResult()
    data object Missing : FetchDayResult()
    data class Error(val message: String) : FetchDayResult()
}

interface NseDayFetcher {
    fun fetchDayZip(date: LocalDate): FetchDayResult
}

data class ParsedBhavDay(
    val tradeDate: String,
    val daysBySym: Map<String, SlimDay>,
    val symbolIsIndex: Map<String, Boolean>,
)

object BhavSymbolCatalog {
    val INDEX_PRIORITY = listOf("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50")

    val NIFTY_50_STOCKS = setOf(
        "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
        "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL",
        "BPCL", "BRITANNIA", "CIPLA", "COALINDIA", "DRREDDY",
        "EICHERMOT", "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK",
        "HDFCLIFE", "HEROMOTOCO", "HINDALCO", "HINDUNILVR", "ICICIBANK",
        "INDUSINDBK", "INFY", "ITC", "JIOFIN", "JSWSTEEL",
        "KOTAKBANK", "LT", "M&M", "MARUTI", "NESTLEIND",
        "NTPC", "ONGC", "POWERGRID", "RELIANCE", "SBILIFE",
        "SBIN", "SHRIRAMFIN", "SUNPHARMA", "TATACONSUM", "TATAMOTORS",
        "TATASTEEL", "TCS", "TECHM", "TITAN", "TRENT",
        "ULTRACEMCO", "WIPRO",
    )

    fun classifySymbol(sym: String, isIndexHint: Boolean? = null): SymbolItem {
        val clean = sym.trim().uppercase()
        if (clean in INDEX_PRIORITY || isIndexHint == true) {
            return SymbolItem(clean, "Index", false)
        }
        if (clean in NIFTY_50_STOCKS) {
            return SymbolItem(clean, "NIFTY 50", true)
        }
        return SymbolItem(clean, "F&O Stock", false)
    }

    fun sortSymbols(items: Collection<SymbolItem>): List<SymbolItem> {
        return items.sortedWith(
            compareBy<SymbolItem>(
                { item ->
                    when (item.group) {
                        "Index" -> 0
                        "NIFTY 50" -> 1
                        else -> 2
                    }
                },
                { item ->
                    if (item.group == "Index") {
                        val idx = INDEX_PRIORITY.indexOf(item.symbol)
                        if (idx >= 0) idx else INDEX_PRIORITY.size
                    } else 0
                },
                { it.symbol },
            ),
        )
    }
}

object NseBhavcopyUrls {
    private val UDIFF_SWITCH_DATE = LocalDate.of(2024, 7, 8)
    private val FMT_YMD = DateTimeFormatter.ofPattern("yyyyMMdd", Locale.US)
    private val MON_ABBR = arrayOf("", "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")

    fun getBhavcopyUrls(d: LocalDate): List<Pair<String, String>> {
        val udiffUrl = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_${d.format(FMT_YMD)}_F_0000.csv.zip"
        val mmm = MON_ABBR[d.monthValue]
        val dd = d.dayOfMonth.toString().padStart(2, '0')
        val legacyUrl = "https://nsearchives.nseindia.com/content/historical/DERIVATIVES/${d.year}/$mmm/fo$dd$mmm${d.year}bhav.csv.zip"
        return if (!d.isBefore(UDIFF_SWITCH_DATE)) {
            listOf("UDiFF" to udiffUrl, "Legacy" to legacyUrl)
        } else {
            listOf("Legacy" to legacyUrl, "UDiFF" to udiffUrl)
        }
    }

    fun isValidBhavZip(rawBytes: ByteArray): Boolean {
        if (rawBytes.size < 4 || rawBytes[0] != 'P'.code.toByte() || rawBytes[1] != 'K'.code.toByte()) {
            return false
        }
        return try {
            ZipInputStream(ByteArrayInputStream(rawBytes)).use { zis ->
                var entry = zis.nextEntry
                while (entry != null) {
                    if (!entry.isDirectory && entry.name.lowercase(Locale.US).endsWith(".csv")) {
                        return true
                    }
                    entry = zis.nextEntry
                }
                false
            }
        } catch (_: Exception) {
            false
        }
    }
}

class NseArchiveHttpClient : NseDayFetcher {
    private val cookies = ConcurrentHashMap<String, String>()
    @Volatile
    private var primed = false

    private fun applyHeaders(conn: HttpURLConnection) {
        conn.setRequestProperty(
            "User-Agent",
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        )
        conn.setRequestProperty("Accept", "*/*")
        conn.setRequestProperty("Accept-Language", "en-US,en;q=0.9")
        conn.setRequestProperty("Referer", "https://www.nseindia.com/all-reports-derivatives")
        conn.setRequestProperty("Connection", "keep-alive")
        if (cookies.isNotEmpty()) {
            conn.setRequestProperty("Cookie", cookies.entries.joinToString("; ") { "${it.key}=${it.value}" })
        }
    }

    private fun captureCookies(conn: HttpURLConnection) {
        val headerFields = conn.headerFields ?: return
        for ((k, vals) in headerFields) {
            if (k != null && k.equals("Set-Cookie", ignoreCase = true) && vals != null) {
                for (raw in vals) {
                    val kv = raw.substringBefore(';').trim()
                    val eq = kv.indexOf('=')
                    if (eq > 0) {
                        cookies[kv.substring(0, eq).trim()] = kv.substring(eq + 1).trim()
                    }
                }
            }
        }
    }

    private fun primeSession() {
        cookies.clear()
        var conn: HttpURLConnection? = null
        try {
            conn = (URL("https://www.nseindia.com").openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 5000
                readTimeout = 5000
                instanceFollowRedirects = true
                applyHeaders(this)
            }
            conn.connect()
            captureCookies(conn)
            conn.inputStream?.close()
        } catch (_: Exception) {
            // Ignore; archive endpoint often works directly too
        } finally {
            conn?.disconnect()
            primed = true
        }
    }

    private fun httpGet(urlStr: String, timeoutMs: Int = 15000): Pair<Int, ByteArray> {
        val conn = (URL(urlStr).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = timeoutMs
            readTimeout = timeoutMs
            instanceFollowRedirects = true
            applyHeaders(this)
        }
        return try {
            val code = conn.responseCode
            captureCookies(conn)
            val bytes = if (code == 200) {
                conn.inputStream.use { it.readBytes() }
            } else {
                ByteArray(0)
            }
            code to bytes
        } finally {
            conn.disconnect()
        }
    }

    override fun fetchDayZip(date: LocalDate): FetchDayResult {
        if (!primed) primeSession()
        var lastErr: String? = null
        for ((fmt, url) in NseBhavcopyUrls.getBhavcopyUrls(date)) {
            for (attempt in 1..2) {
                try {
                    val (code, bytes) = httpGet(url)
                    if (code == 200 && NseBhavcopyUrls.isValidBhavZip(bytes)) {
                        return FetchDayResult.Ok(bytes, fmt)
                    }
                    if (code == 404) {
                        break
                    }
                    if (code == 403 || code == 429) {
                        lastErr = "HTTP $code"
                        if (attempt < 2) {
                            Thread.sleep(2500L)
                            primeSession()
                        }
                    } else {
                        lastErr = "HTTP $code"
                        break
                    }
                } catch (_: SocketTimeoutException) {
                    lastErr = "Request timed out"
                    if (attempt < 2) Thread.sleep(1000L)
                } catch (_: UnknownHostException) {
                    return FetchDayResult.Error("Network offline / NSE unreachable")
                } catch (e: IOException) {
                    val msg = e.message ?: "Network error"
                    if (msg.contains("Unable to resolve host", ignoreCase = true) ||
                        msg.contains("Failed to connect", ignoreCase = true) ||
                        msg.contains("Network is unreachable", ignoreCase = true)
                    ) {
                        return FetchDayResult.Error("Network offline / NSE unreachable")
                    }
                    lastErr = msg.take(80)
                    if (attempt < 2) Thread.sleep(1000L)
                } catch (e: Exception) {
                    lastErr = (e.message ?: "Download error").take(80)
                    if (attempt < 2) Thread.sleep(1000L)
                }
            }
        }
        return if (lastErr != null) FetchDayResult.Error(lastErr) else FetchDayResult.Missing
    }
}

object BhavcopyCsvParser {
    private val MONTH_MAP = mapOf(
        "JAN" to "01", "JANUARY" to "01",
        "FEB" to "02", "FEBRUARY" to "02",
        "MAR" to "03", "MARCH" to "03",
        "APR" to "04", "APRIL" to "04",
        "MAY" to "05",
        "JUN" to "06", "JUNE" to "06",
        "JUL" to "07", "JULY" to "07",
        "AUG" to "08", "AUGUST" to "08",
        "SEP" to "09", "SEPTEMBER" to "09",
        "OCT" to "10", "OCTOBER" to "10",
        "NOV" to "11", "NOVEMBER" to "11",
        "DEC" to "12", "DECEMBER" to "12",
    )

    fun normalizeIsoDate(raw: String): String {
        val s = raw.trim()
        if (s.length == 10 && s[4] == '-' && s[7] == '-') return s
        if (s.length == 8 && s.all { it.isDigit() }) {
            return "${s.substring(0, 4)}-${s.substring(4, 6)}-${s.substring(6, 8)}"
        }
        val dashParts = s.split('-')
        if (dashParts.size == 3 && dashParts[2].length == 4) {
            val mon = MONTH_MAP[dashParts[1].uppercase(Locale.US)]
            if (mon != null) {
                return "${dashParts[2]}-$mon-${dashParts[0].padStart(2, '0')}"
            }
        }
        val slashParts = s.split('/')
        if (slashParts.size == 3 && slashParts[2].length == 4) {
            return "${slashParts[2]}-${slashParts[1].padStart(2, '0')}-${slashParts[0].padStart(2, '0')}"
        }
        return s
    }

    fun parseCsvLine(line: String): List<String> {
        if ('"' !in line) return line.split(',')
        val out = ArrayList<String>(32)
        val sb = StringBuilder(32)
        var inQuotes = false
        var i = 0
        while (i < line.length) {
            val ch = line[i]
            if (inQuotes) {
                if (ch == '"') {
                    if (i + 1 < line.length && line[i + 1] == '"') {
                        sb.append('"')
                        i++
                    } else {
                        inQuotes = false
                    }
                } else {
                    sb.append(ch)
                }
            } else {
                when (ch) {
                    '"' -> inQuotes = true
                    ',' -> {
                        out += sb.toString()
                        sb.setLength(0)
                    }
                    else -> sb.append(ch)
                }
            }
            i++
        }
        out += sb.toString()
        return out
    }

    private fun gcdLong(a: Long, b: Long): Long {
        var x = abs(a)
        var y = abs(b)
        while (y != 0L) {
            val t = x % y
            x = y
            y = t
        }
        return x
    }

    private fun resolveLotFromGcdAndEst(oiGcd: Long, estLot: Double): Int {
        if (oiGcd > 1L && estLot > 0.0) {
            if (oiGcd >= estLot) {
                val ratio = (oiGcd / estLot).roundToInt().toLong()
                if (ratio >= 1L && oiGcd % ratio == 0L && abs((oiGcd / ratio).toDouble() - estLot) / max(estLot, 1.0) < 0.2) {
                    return (oiGcd / ratio).toInt().coerceAtLeast(1)
                }
            } else {
                val mult = max(1L, (estLot / oiGcd).roundToInt().toLong())
                val cand = oiGcd * mult
                if (abs(cand.toDouble() - estLot) / max(estLot, 1.0) < 0.2) {
                    return cand.toInt().coerceAtLeast(1)
                }
            }
            return max(1, estLot.roundToInt())
        }
        if (oiGcd > 1L) return oiGcd.toInt().coerceAtLeast(1)
        if (estLot > 0.0) return max(1, estLot.roundToInt())
        return 1
    }

    private data class RawOpt(
        val exp: String,
        val strike: Double,
        val isCall: Boolean,
        val o: Double,
        val h: Double,
        val l: Double,
        val c: Double,
        val lot: Int,
    )

    private class MutableSymAccum {
        var spot: Double = 0.0
        var lotSize: Int = 0
        var isIndex: Boolean = false
        val optsByExp = HashMap<String, HashMap<OptionKey, SlimOption>>()
    }

    fun parseZip(
        zipBytes: ByteArray,
        expectedDateIso: String,
        allowedSymbols: Set<String>? = null,
    ): ParsedBhavDay {
        ZipInputStream(ByteArrayInputStream(zipBytes)).use { zis ->
            var entry = zis.nextEntry
            while (entry != null) {
                if (!entry.isDirectory && entry.name.lowercase(Locale.US).endsWith(".csv")) {
                    val reader = BufferedReader(InputStreamReader(zis, Charsets.UTF_8))
                    return parseReader(reader, expectedDateIso, allowedSymbols)
                }
                entry = zis.nextEntry
            }
        }
        throw IllegalStateException("No CSV file inside Bhavcopy archive for $expectedDateIso")
    }

    fun parseReader(
        reader: BufferedReader,
        expectedDateIso: String,
        allowedSymbols: Set<String>? = null,
    ): ParsedBhavDay {
        val headerLine = reader.readLine() ?: return ParsedBhavDay(expectedDateIso, emptyMap(), emptyMap())
        val header = parseCsvLine(headerLine.removePrefix("\uFEFF"))
        val col = HashMap<String, Int>(header.size * 2)
        header.forEachIndexed { idx, h -> col[h.trim()] = idx }

        val accums = HashMap<String, MutableSymAccum>()
        var detectedDate: String? = null

        if ("FinInstrmTp" in col) {
            val iTp = col["FinInstrmTp"]!!
            val iSym = col["TckrSymb"]!!
            val iExp = col["XpryDt"]!!
            val iStrk = col["StrkPric"]!!
            val iOpt = col["OptnTp"]!!
            val iOpn = col["OpnPric"]!!
            val iHgh = col["HghPric"]!!
            val iLw = col["LwPric"]!!
            val iCls = col["ClsPric"]!!
            val iUnd = col["UndrlygPric"]!!
            val iLot = col["NewBrdLotQty"]!!
            val iTradDt = col["TradDt"]
            val maxNeededIdx = listOfNotNull(iTp, iSym, iExp, iStrk, iOpt, iOpn, iHgh, iLw, iCls, iUnd, iLot, iTradDt).max()

            while (true) {
                val line = reader.readLine() ?: break
                if (line.isBlank()) continue
                val row = parseCsvLine(line)
                if (row.size <= maxNeededIdx) continue
                val tp = row[iTp].trim()
                if (tp != "IDO" && tp != "STO" && tp != "IDF" && tp != "STF") continue

                val sym = row[iSym].trim().uppercase(Locale.US)
                if (sym.isEmpty() || (allowedSymbols != null && sym !in allowedSymbols)) continue
                if (detectedDate == null && iTradDt != null) {
                    val normDt = normalizeIsoDate(row[iTradDt])
                    if (normDt.length == 10 && normDt[4] == '-') detectedDate = normDt
                }

                val acc = accums.getOrPut(sym) { MutableSymAccum() }
                if (tp == "IDO" || tp == "IDF") acc.isIndex = true

                val und = row[iUnd].trim().toDoubleOrNull() ?: 0.0
                val lot = row[iLot].trim().toDoubleOrNull()?.toInt() ?: 0
                if (acc.spot <= 0.0 && und > 0.0) acc.spot = und
                if (acc.lotSize <= 0 && lot > 0) acc.lotSize = lot

                if (tp == "IDO" || tp == "STO") {
                    val optTp = row[iOpt].trim().uppercase(Locale.US)
                    if (optTp != "CE" && optTp != "PE") continue
                    val exp = normalizeIsoDate(row[iExp])
                    val strike = row[iStrk].trim().toDoubleOrNull() ?: continue
                    val o = row[iOpn].trim().toDoubleOrNull() ?: 0.0
                    val h = row[iHgh].trim().toDoubleOrNull() ?: 0.0
                    val l = row[iLw].trim().toDoubleOrNull() ?: 0.0
                    val c = row[iCls].trim().toDoubleOrNull() ?: 0.0
                    val expMap = acc.optsByExp.getOrPut(exp) { HashMap() }
                    expMap[OptionKey(strike, optTp == "CE")] = SlimOption(o, h, l, c, lot)
                }
            }
        } else if ("INSTRUMENT" in col) {
            val iTp = col["INSTRUMENT"]!!
            val iSym = col["SYMBOL"]!!
            val iExp = col["EXPIRY_DT"]!!
            val iStrk = col["STRIKE_PR"]!!
            val iOpt = col["OPTION_TYP"]!!
            val iOpn = col["OPEN"]!!
            val iHgh = col["HIGH"]!!
            val iLw = col["LOW"]!!
            val iCls = col["CLOSE"]!!
            val iStl = col["SETTLE_PR"] ?: iCls
            val iCts = col["CONTRACTS"]
            val iVal = col["VAL_INLAKH"]
            val iOi = col["OPEN_INT"]
            val iCoi = col["CHG_IN_OI"]
            val iTs = col["TIMESTAMP"]
            val maxNeededIdx = listOfNotNull(iTp, iSym, iExp, iStrk, iOpt, iOpn, iHgh, iLw, iCls, iStl, iCts, iVal, iOi, iCoi, iTs).max()

            val oiGcd = HashMap<String, Long>()
            val bestFut = HashMap<String, Pair<Long, Double>>()
            val pendingOpts = HashMap<String, ArrayList<RawOpt>>()

            while (true) {
                val line = reader.readLine() ?: break
                if (line.isBlank()) continue
                val row = parseCsvLine(line)
                if (row.size <= maxNeededIdx) continue
                val tp = row[iTp].trim()
                if (tp != "OPTIDX" && tp != "OPTSTK" && tp != "FUTIDX" && tp != "FUTSTK") continue

                val sym = row[iSym].trim().uppercase(Locale.US)
                if (sym.isEmpty() || (allowedSymbols != null && sym !in allowedSymbols)) continue
                if (detectedDate == null && iTs != null) {
                    val normDt = normalizeIsoDate(row[iTs])
                    if (normDt.length == 10 && normDt[4] == '-') detectedDate = normDt
                }

                if (iOi != null) {
                    val v = abs(row[iOi].trim().toDoubleOrNull()?.toLong() ?: 0L)
                    if (v > 0L) oiGcd[sym] = gcdLong(oiGcd[sym] ?: 0L, v)
                }
                if (iCoi != null) {
                    val v = abs(row[iCoi].trim().toDoubleOrNull()?.toLong() ?: 0L)
                    if (v > 0L) oiGcd[sym] = gcdLong(oiGcd[sym] ?: 0L, v)
                }

                val acc = accums.getOrPut(sym) { MutableSymAccum() }
                if (tp == "OPTIDX" || tp == "FUTIDX") acc.isIndex = true

                val exp = normalizeIsoDate(row[iExp])
                val o = row[iOpn].trim().toDoubleOrNull() ?: 0.0
                val h = row[iHgh].trim().toDoubleOrNull() ?: 0.0
                val l = row[iLw].trim().toDoubleOrNull() ?: 0.0
                val c = row[iCls].trim().toDoubleOrNull() ?: 0.0
                val stl = row[iStl].trim().toDoubleOrNull() ?: 0.0

                if (tp == "FUTIDX" || tp == "FUTSTK") {
                    if (acc.spot <= 0.0 && c > 0.0) acc.spot = c
                    if (iCts != null && iVal != null) {
                        val cts = row[iCts].trim().toDoubleOrNull()?.toLong() ?: 0L
                        val valLakh = row[iVal].trim().toDoubleOrNull() ?: 0.0
                        val px = if (c > 0.0) c else stl
                        if (cts > 0L && valLakh > 0.0 && px > 0.0) {
                            val prev = bestFut[sym]
                            if (prev == null || cts > prev.first) {
                                bestFut[sym] = cts to ((valLakh * 100000.0) / (cts.toDouble() * px))
                            }
                        }
                    }
                } else {
                    val optTp = row[iOpt].trim().uppercase(Locale.US)
                    if (optTp != "CE" && optTp != "PE") continue
                    val strike = row[iStrk].trim().toDoubleOrNull() ?: continue
                    pendingOpts.getOrPut(sym) { ArrayList() }.add(RawOpt(exp, strike, optTp == "CE", o, h, l, c, 1))
                }
            }

            for ((sym, acc) in accums) {
                val symLot = resolveLotFromGcdAndEst(oiGcd[sym] ?: 0L, bestFut[sym]?.second ?: 0.0)
                acc.lotSize = symLot
                for (r in pendingOpts[sym].orEmpty()) {
                    val expMap = acc.optsByExp.getOrPut(r.exp) { HashMap() }
                    expMap[OptionKey(r.strike, r.isCall)] = SlimOption(r.o, r.h, r.l, r.c, symLot)
                }
            }
        }

        val tradeDate = detectedDate ?: expectedDateIso
        val slimBySym = HashMap<String, SlimDay>(accums.size * 2)
        val symKinds = HashMap<String, Boolean>(accums.size * 2)

        for ((sym, acc) in accums) {
            if (acc.optsByExp.isEmpty()) continue
            val effLot = if (acc.lotSize > 0) acc.lotSize else 1

            // Filter exp >= tradeDate and keep only the last expiry per YYYY-MM (matching _build_slim_month)
            val validExps = acc.optsByExp.keys.filter { it >= tradeDate }.sorted()
            if (validExps.isEmpty()) continue
            val lastPerYm = LinkedHashMap<String, String>()
            for (e in validExps) {
                if (e.length >= 7) lastPerYm[e.substring(0, 7)] = e
            }

            val keepExps = LinkedHashMap<String, Map<OptionKey, SlimOption>>(lastPerYm.size * 2)
            val strikesMap = LinkedHashMap<String, DoubleArray>(lastPerYm.size * 2)
            for (exp in lastPerYm.values) {
                val rawOpts = acc.optsByExp[exp] ?: continue
                val slimOpts = HashMap<OptionKey, SlimOption>(rawOpts.size * 2)
                for ((k, opt) in rawOpts) {
                    val olot = if (effLot > 1) effLot else opt.lotSize.coerceAtLeast(1)
                    slimOpts[k] = SlimOption(opt.open, opt.high, opt.low, opt.close, olot)
                }
                val sortedStrikes = slimOpts.keys.map { it.strike }.distinct().sorted().toDoubleArray()
                keepExps[exp] = slimOpts
                strikesMap[exp] = sortedStrikes
            }

            if (keepExps.isNotEmpty()) {
                slimBySym[sym] = SlimDay(acc.spot, effLot, keepExps, strikesMap)
                symKinds[sym] = acc.isIndex
            }
        }

        return ParsedBhavDay(tradeDate, slimBySym, symKinds)
    }
}
