package com.straddlelab.v31.data

import android.database.sqlite.SQLiteDatabase
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.zip.Deflater
import java.util.zip.Inflater

interface SlimDbAccess : Closeable {
    fun getMetadata(): DbMetadata
    fun loadMonthForSymbols(ym: String, symbols: Set<String>?): Map<String, Map<String, SlimDay>>
}

interface WritableMobileDb : Closeable {
    fun ensureSchema()
    fun readMetaMap(): Map<String, String>
    fun readMonthBlobs(ym: String): MutableMap<String, MutableMap<String, SlimDay>>
    fun listStoredMonths(): List<String>
    fun writeMonthAndMeta(
        ym: String,
        encodedBlobs: Map<String, ByteArray>,
        metaEntries: Map<String, String>,
    )
    fun writeMetaOnly(metaEntries: Map<String, String>)
}

object BinaryMonthDecoder {
    private fun inflate(compressed: ByteArray): ByteArray {
        val inflater = Inflater()
        inflater.setInput(compressed)
        val out = ByteArrayOutputStream(compressed.size * 4)
        val buf = ByteArray(8192)
        try {
            while (!inflater.finished()) {
                val n = inflater.inflate(buf)
                if (n == 0) {
                    if (inflater.needsInput()) break
                    if (inflater.needsDictionary()) break
                } else {
                    out.write(buf, 0, n)
                }
            }
        } finally {
            inflater.end()
        }
        return out.toByteArray()
    }

    fun decodeSymbolMonth(
        compressed: ByteArray,
        target: MutableMap<String, MutableMap<String, SlimDay>>,
        sym: String,
    ) {
        val raw = inflate(compressed)
        val bb = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN)
        val numDays = bb.getShort().toInt() and 0xFFFF
        for (dIdx in 0 until numDays) {
            val dtLen = bb.get().toInt() and 0xFF
            val dtBytes = ByteArray(dtLen)
            bb.get(dtBytes)
            val dt = String(dtBytes, Charsets.UTF_8)

            val spot = bb.getDouble()
            val dayLot = bb.getInt()
            val numExps = bb.get().toInt() and 0xFF

            val expMap = LinkedHashMap<String, Map<OptionKey, SlimOption>>(numExps * 2)
            val strikesMap = LinkedHashMap<String, DoubleArray>(numExps * 2)

            for (eIdx in 0 until numExps) {
                val expLen = bb.get().toInt() and 0xFF
                val expBytes = ByteArray(expLen)
                bb.get(expBytes)
                val exp = String(expBytes, Charsets.UTF_8)

                val numOpts = bb.getShort().toInt() and 0xFFFF
                val opts = HashMap<OptionKey, SlimOption>(numOpts * 2)
                val strikesTmp = DoubleArray(numOpts)
                var sCount = 0
                var lastStrike = Double.NaN

                for (oIdx in 0 until numOpts) {
                    val strike = bb.getDouble()
                    val isCall = bb.get().toInt() == 0
                    val o = bb.getDouble()
                    val h = bb.getDouble()
                    val l = bb.getDouble()
                    val c = bb.getDouble()
                    val olot = bb.getInt()
                    opts[OptionKey(strike, isCall)] = SlimOption(o, h, l, c, olot)
                    if (sCount == 0 || strike != lastStrike) {
                        strikesTmp[sCount++] = strike
                        lastStrike = strike
                    }
                }
                expMap[exp] = opts
                strikesMap[exp] = strikesTmp.copyOf(sCount)
            }

            val dayMap = target.getOrPut(dt) { HashMap() }
            dayMap[sym] = SlimDay(spot, dayLot, expMap, strikesMap)
        }
    }
}

object BinaryMonthEncoder {
    private class LeWriter {
        val out = ByteArrayOutputStream(8192)
        private val scratch = ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)

        fun writeU8(v: Int) {
            out.write(v and 0xFF)
        }

        fun writeU16(v: Int) {
            scratch.clear()
            scratch.putShort((v and 0xFFFF).toShort())
            out.write(scratch.array(), 0, 2)
        }

        fun writeI32(v: Int) {
            scratch.clear()
            scratch.putInt(v)
            out.write(scratch.array(), 0, 4)
        }

        fun writeF64(v: Double) {
            scratch.clear()
            scratch.putDouble(v)
            out.write(scratch.array(), 0, 8)
        }

        fun writeLenPrefixedUtf8(s: String) {
            val bytes = s.toByteArray(Charsets.UTF_8)
            require(bytes.size <= 255) { "String too long for binary encoding: $s" }
            writeU8(bytes.size)
            out.write(bytes)
        }
    }

    private fun deflate(raw: ByteArray): ByteArray {
        val deflater = Deflater(6)
        deflater.setInput(raw)
        deflater.finish()
        val out = ByteArrayOutputStream(raw.size / 2 + 64)
        val buf = ByteArray(8192)
        try {
            while (!deflater.finished()) {
                val n = deflater.deflate(buf)
                if (n <= 0 && deflater.needsInput()) break
                if (n > 0) out.write(buf, 0, n)
            }
        } finally {
            deflater.end()
        }
        return out.toByteArray()
    }

    fun encodeSymbolMonth(dayEntries: List<Pair<String, SlimDay>>): ByteArray {
        val sortedDays = dayEntries.sortedBy { it.first }
        val w = LeWriter()
        w.writeU16(sortedDays.size)
        for ((dt, day) in sortedDays) {
            w.writeLenPrefixedUtf8(dt)
            val sortedExps = day.optionsByExpiry.keys.sorted()
            val dayLot = if (day.lotSize > 0) day.lotSize else 1
            w.writeF64(day.underlyingClose)
            w.writeI32(dayLot)
            w.writeU8(sortedExps.size)
            for (exp in sortedExps) {
                w.writeLenPrefixedUtf8(exp)
                val opts = day.optionsByExpiry[exp].orEmpty()
                val items = opts.entries.sortedWith(
                    compareBy<Map.Entry<OptionKey, SlimOption>> { it.key.strike }
                        .thenBy { if (it.key.isCall) 0 else 1 },
                )
                w.writeU16(items.size)
                for ((key, opt) in items) {
                    w.writeF64(key.strike)
                    w.writeU8(if (key.isCall) 0 else 1)
                    w.writeF64(opt.open)
                    w.writeF64(opt.high)
                    w.writeF64(opt.low)
                    w.writeF64(opt.close)
                    w.writeI32(if (opt.lotSize > 0) opt.lotSize else dayLot)
                }
            }
        }
        return deflate(w.out.toByteArray())
    }
}

/** Tiny zero-dependency JSON parser so both Android & plain JVM tests parse meta_info without stubs. */
object MiniJson {
    private class Cursor(val src: String) {
        var pos = 0

        fun skipWs() {
            while (pos < src.length && src[pos].isWhitespace()) pos++
        }

        fun parseValue(): Any? {
            skipWs()
            if (pos >= src.length) return null
            return when (src[pos]) {
                '{' -> parseObj()
                '[' -> parseArr()
                '"' -> parseStr()
                't' -> { pos += 4; true }
                'f' -> { pos += 5; false }
                'n' -> { pos += 4; null }
                else -> parseNum()
            }
        }

        fun parseObj(): Map<String, Any?> {
            val out = LinkedHashMap<String, Any?>()
            pos++ // '{'
            skipWs()
            if (pos < src.length && src[pos] == '}') {
                pos++; return out
            }
            while (pos < src.length) {
                skipWs()
                val k = parseStr()
                skipWs()
                if (pos < src.length && src[pos] == ':') pos++
                val v = parseValue()
                out[k] = v
                skipWs()
                if (pos < src.length && src[pos] == ',') {
                    pos++
                } else {
                    if (pos < src.length && src[pos] == '}') pos++
                    break
                }
            }
            return out
        }

        fun parseArr(): List<Any?> {
            val out = ArrayList<Any?>()
            pos++ // '['
            skipWs()
            if (pos < src.length && src[pos] == ']') {
                pos++; return out
            }
            while (pos < src.length) {
                out.add(parseValue())
                skipWs()
                if (pos < src.length && src[pos] == ',') {
                    pos++
                } else {
                    if (pos < src.length && src[pos] == ']') pos++
                    break
                }
            }
            return out
        }

        fun parseStr(): String {
            pos++ // '"'
            val sb = StringBuilder()
            while (pos < src.length) {
                val ch = src[pos++]
                if (ch == '"') break
                if (ch == '\\' && pos < src.length) {
                    val esc = src[pos++]
                    when (esc) {
                        '"', '\\', '/' -> sb.append(esc)
                        'b' -> sb.append('\b')
                        'f' -> sb.append('\u000C')
                        'n' -> sb.append('\n')
                        'r' -> sb.append('\r')
                        't' -> sb.append('\t')
                        'u' -> {
                            val hex = src.substring(pos, (pos + 4).coerceAtMost(src.length))
                            pos += 4
                            sb.append(hex.toInt(16).toChar())
                        }
                        else -> sb.append(esc)
                    }
                } else {
                    sb.append(ch)
                }
            }
            return sb.toString()
        }

        fun parseNum(): Number {
            val start = pos
            while (pos < src.length && src[pos] !in charArrayOf(',', ']', '}', ' ', '\t', '\r', '\n')) pos++
            val s = src.substring(start, pos)
            return if ('.' in s || 'e' in s || 'E' in s) s.toDouble() else s.toLong()
        }
    }

    @Suppress("UNCHECKED_CAST")
    fun parseMetaFromMap(dbPath: String, rows: Map<String, String>): DbMetadata {
        val monthsRaw = (Cursor(rows["months_json"] ?: "[]").parseValue() as? List<Map<String, Any?>>).orEmpty()
        val months = monthsRaw.mapNotNull { m ->
            val k = m["key"]?.toString() ?: return@mapNotNull null
            val lbl = m["label"]?.toString() ?: k
            MonthItem(k, lbl)
        }
        val datesRaw = (Cursor(rows["dates_json"] ?: "[]").parseValue() as? List<Any?>).orEmpty()
        val dates = datesRaw.mapNotNull { it?.toString() }
        val symsRaw = (Cursor(rows["symbols_json"] ?: "[]").parseValue() as? List<Map<String, Any?>>).orEmpty()
        val symbols = symsRaw.mapNotNull { s ->
            val sym = s["symbol"]?.toString() ?: return@mapNotNull null
            val grp = s["group"]?.toString() ?: "F&O Stock"
            val n50 = s["is_nifty50"] == true
            SymbolItem(sym, grp, n50)
        }
        return DbMetadata(
            dbPath = dbPath,
            schemaVersion = rows["schema_version"] ?: "1",
            generatedAt = rows["generated_at"] ?: "",
            scope = rows["scope"] ?: "all",
            totalFiles = (rows["total_files"] ?: "0").toIntOrNull() ?: dates.size,
            fromMonth = rows["from_month"] ?: (months.firstOrNull()?.key ?: ""),
            toMonth = rows["to_month"] ?: (months.lastOrNull()?.key ?: ""),
            months = months,
            dates = dates,
            symbols = symbols,
        )
    }

    @Suppress("UNCHECKED_CAST")
    fun parseStringMap(json: String?): Map<String, String> {
        if (json.isNullOrBlank()) return emptyMap()
        val parsed = Cursor(json).parseValue() as? Map<String, Any?> ?: return emptyMap()
        val out = LinkedHashMap<String, String>(parsed.size)
        for ((k, v) in parsed) {
            if (v != null) out[k] = v.toString()
        }
        return out
    }

    private fun appendEscaped(sb: StringBuilder, s: String) {
        sb.append('"')
        for (ch in s) {
            when (ch) {
                '"' -> sb.append("\\\"")
                '\\' -> sb.append("\\\\")
                '\b' -> sb.append("\\b")
                '\u000C' -> sb.append("\\f")
                '\n' -> sb.append("\\n")
                '\r' -> sb.append("\\r")
                '\t' -> sb.append("\\t")
                else -> if (ch.code < 0x20) {
                    sb.append("\\u").append(ch.code.toString(16).padStart(4, '0'))
                } else {
                    sb.append(ch)
                }
            }
        }
        sb.append('"')
    }

    fun encodeMonths(months: List<MonthItem>): String {
        val sb = StringBuilder(months.size * 32 + 4)
        sb.append('[')
        months.forEachIndexed { idx, m ->
            if (idx > 0) sb.append(',')
            sb.append("{\"key\":")
            appendEscaped(sb, m.key)
            sb.append(",\"label\":")
            appendEscaped(sb, m.label)
            sb.append('}')
        }
        sb.append(']')
        return sb.toString()
    }

    fun encodeStringList(items: List<String>): String {
        val sb = StringBuilder(items.size * 14 + 4)
        sb.append('[')
        items.forEachIndexed { idx, item ->
            if (idx > 0) sb.append(',')
            appendEscaped(sb, item)
        }
        sb.append(']')
        return sb.toString()
    }

    fun encodeSymbols(symbols: List<SymbolItem>): String {
        val sb = StringBuilder(symbols.size * 64 + 4)
        sb.append('[')
        symbols.forEachIndexed { idx, s ->
            if (idx > 0) sb.append(',')
            sb.append("{\"symbol\":")
            appendEscaped(sb, s.symbol)
            sb.append(",\"group\":")
            appendEscaped(sb, s.group)
            sb.append(",\"is_nifty50\":")
            sb.append(if (s.isNifty50) "true" else "false")
            sb.append('}')
        }
        sb.append(']')
        return sb.toString()
    }

    fun encodeStringMap(map: Map<String, String>): String {
        val sb = StringBuilder(map.size * 48 + 4)
        sb.append('{')
        var first = true
        for ((k, v) in map) {
            if (!first) sb.append(',')
            first = false
            appendEscaped(sb, k)
            sb.append(':')
            appendEscaped(sb, v)
        }
        sb.append('}')
        return sb.toString()
    }
}

class AndroidSqliteReader(private val dbPath: String) : SlimDbAccess {
    private val lock = Any()
    private val db: SQLiteDatabase = SQLiteDatabase.openDatabase(
        dbPath,
        null,
        SQLiteDatabase.OPEN_READONLY or SQLiteDatabase.NO_LOCALIZED_COLLATORS,
    )

    override fun getMetadata(): DbMetadata = synchronized(lock) {
        val rows = HashMap<String, String>()
        db.rawQuery("SELECT key, value FROM meta_info", null).use { cur ->
            while (cur.moveToNext()) {
                rows[cur.getString(0)] = cur.getString(1)
            }
        }
        if (!rows.containsKey("months_json") || !rows.containsKey("symbols_json")) {
            throw IllegalStateException("Selected SQLite file is missing Straddle Lab mobile metadata tables.")
        }
        return MiniJson.parseMetaFromMap(dbPath, rows)
    }

    override fun loadMonthForSymbols(ym: String, symbols: Set<String>?): Map<String, Map<String, SlimDay>> =
        synchronized(lock) {
            val out = HashMap<String, MutableMap<String, SlimDay>>()
            if (symbols != null && symbols.isEmpty()) return out

            if (symbols != null && symbols.size <= 8) {
                val placeholders = symbols.joinToString(",") { "?" }
                val args = arrayOf(ym, *symbols.toTypedArray())
                db.rawQuery(
                    "SELECT sym, payload FROM month_blobs WHERE ym = ? AND sym IN ($placeholders)",
                    args,
                ).use { cur ->
                    while (cur.moveToNext()) {
                        val sym = cur.getString(0)
                        val blob = cur.getBlob(1)
                        BinaryMonthDecoder.decodeSymbolMonth(blob, out, sym)
                    }
                }
                return out
            }

            db.rawQuery(
                "SELECT sym, payload FROM month_blobs WHERE ym = ?",
                arrayOf(ym),
            ).use { cur ->
                while (cur.moveToNext()) {
                    val sym = cur.getString(0)
                    if (symbols != null && sym !in symbols) continue
                    val blob = cur.getBlob(1)
                    BinaryMonthDecoder.decodeSymbolMonth(blob, out, sym)
                }
            }
            return out
        }

    override fun close() {
        synchronized(lock) {
            if (db.isOpen) db.close()
        }
    }
}

class AndroidWritableSqliteDb(dbPath: String) : WritableMobileDb {
    private val db: SQLiteDatabase

    init {
        File(dbPath).parentFile?.mkdirs()
        db = SQLiteDatabase.openDatabase(
            dbPath,
            null,
            SQLiteDatabase.OPEN_READWRITE or SQLiteDatabase.CREATE_IF_NECESSARY or SQLiteDatabase.NO_LOCALIZED_COLLATORS,
        )
    }

    override fun ensureSchema() {
        db.rawQuery("PRAGMA journal_mode=DELETE;", null).use { it.moveToFirst() }
        db.rawQuery("PRAGMA synchronous=NORMAL;", null).use { it.moveToFirst() }
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS meta_info (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """.trimIndent(),
        )
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS month_blobs (
                ym TEXT NOT NULL,
                sym TEXT NOT NULL,
                payload BLOB NOT NULL,
                PRIMARY KEY (ym, sym)
            )
            """.trimIndent(),
        )
    }

    override fun readMetaMap(): Map<String, String> {
        val rows = LinkedHashMap<String, String>()
        db.rawQuery("SELECT key, value FROM meta_info", null).use { cur ->
            while (cur.moveToNext()) {
                rows[cur.getString(0)] = cur.getString(1)
            }
        }
        return rows
    }

    override fun readMonthBlobs(ym: String): MutableMap<String, MutableMap<String, SlimDay>> {
        val out = HashMap<String, MutableMap<String, SlimDay>>()
        db.rawQuery("SELECT sym, payload FROM month_blobs WHERE ym = ?", arrayOf(ym)).use { cur ->
            while (cur.moveToNext()) {
                BinaryMonthDecoder.decodeSymbolMonth(cur.getBlob(1), out, cur.getString(0))
            }
        }
        return out
    }

    override fun listStoredMonths(): List<String> {
        val out = ArrayList<String>()
        db.rawQuery("SELECT DISTINCT ym FROM month_blobs ORDER BY ym ASC", null).use { cur ->
            while (cur.moveToNext()) {
                out += cur.getString(0)
            }
        }
        return out
    }

    override fun writeMonthAndMeta(
        ym: String,
        encodedBlobs: Map<String, ByteArray>,
        metaEntries: Map<String, String>,
    ) {
        db.beginTransaction()
        try {
            db.execSQL("DELETE FROM month_blobs WHERE ym = ?", arrayOf(ym))
            val insertBlob = db.compileStatement("INSERT INTO month_blobs (ym, sym, payload) VALUES (?, ?, ?)")
            try {
                for ((sym, payload) in encodedBlobs) {
                    insertBlob.clearBindings()
                    insertBlob.bindString(1, ym)
                    insertBlob.bindString(2, sym)
                    insertBlob.bindBlob(3, payload)
                    insertBlob.executeInsert()
                }
            } finally {
                insertBlob.close()
            }
            upsertMetaInTx(metaEntries)
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    override fun writeMetaOnly(metaEntries: Map<String, String>) {
        db.beginTransaction()
        try {
            upsertMetaInTx(metaEntries)
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    private fun upsertMetaInTx(metaEntries: Map<String, String>) {
        val stmt = db.compileStatement("INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)")
        try {
            for ((k, v) in metaEntries) {
                stmt.clearBindings()
                stmt.bindString(1, k)
                stmt.bindString(2, v)
                stmt.executeInsert()
            }
        } finally {
            stmt.close()
        }
    }

    override fun close() {
        if (db.isOpen) db.close()
    }
}
