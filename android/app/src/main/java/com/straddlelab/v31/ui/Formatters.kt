package com.straddlelab.v31.ui

import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToLong

object Formatters {
    private fun groupIndianDigits(intPart: Long): String {
        val s = intPart.toString()
        if (s.length <= 3) return s
        val last3 = s.takeLast(3)
        val rest = s.dropLast(3)
        val sb = StringBuilder()
        var rem = rest.length
        var i = 0
        if (rem % 2 != 0) {
            sb.append(rest[0])
            i = 1
            if (i < rest.length) sb.append(',')
        }
        while (i < rest.length) {
            sb.append(rest[i]).append(rest[i + 1])
            i += 2
            if (i < rest.length) sb.append(',')
        }
        sb.append(',').append(last3)
        return sb.toString()
    }

    fun formatInr(valNum: Double, withSign: Boolean = false): String {
        val negative = valNum < -0.004
        val absVal = abs(valNum)
        val totalPaise = (absVal * 100.0).roundToLong()
        val rupees = totalPaise / 100L
        val paise = (totalPaise % 100L).toString().padStart(2, '0')
        val grouped = "${groupIndianDigits(rupees)}.$paise"
        return when {
            negative -> "-₹$grouped"
            withSign && valNum > 0.004 -> "+₹$grouped"
            else -> "₹$grouped"
        }
    }

    fun formatInrInt(valNum: Double, withSign: Boolean = false): String {
        val negative = valNum < -0.4
        val rupees = abs(valNum).roundToLong()
        val grouped = groupIndianDigits(rupees)
        return when {
            negative -> "-₹$grouped"
            withSign && valNum > 0.4 -> "+₹$grouped"
            else -> "₹$grouped"
        }
    }

    fun formatInrCompact(valNum: Double, withSign: Boolean = false): String {
        val absVal = abs(valNum)
        if (absVal >= 100_000.0) {
            val lakhs = String.format(Locale.US, "%.2f", absVal / 100_000.0)
            val prefix = when {
                valNum < 0 -> "-"
                withSign && valNum > 0 -> "+"
                else -> ""
            }
            return "${prefix}₹${lakhs} L"
        }
        return formatInr(valNum, withSign = withSign)
    }
}
