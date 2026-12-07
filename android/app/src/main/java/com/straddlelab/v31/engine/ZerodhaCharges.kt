package com.straddlelab.v31.engine

import com.straddlelab.v31.data.ZerodhaCostBreakdown
import java.math.BigDecimal
import java.math.RoundingMode

object ZerodhaCharges {
    const val BROKERAGE_PER_ORDER = 20.0
    const val STT_SELL_RATE = 0.0015
    const val NSE_TXN_RATE = 0.0003503
    const val NSE_IPFT_RATE = 0.000005
    const val SEBI_RATE = 0.000001
    const val STAMP_BUY_RATE = 0.00003
    const val GST_RATE = 0.18
    const val EST_MARGIN_PCT = 0.22

    fun round2(v: Double): Double =
        if (!v.isFinite()) v else BigDecimal(v).setScale(2, RoundingMode.HALF_EVEN).toDouble()

    fun round4(v: Double): Double =
        if (!v.isFinite()) v else BigDecimal(v).setScale(4, RoundingMode.HALF_EVEN).toDouble()

    fun calculateStraddleCharges(
        sellCe: Double,
        sellPe: Double,
        buyCe: Double,
        buyPe: Double,
        qty: Int,
        ceExpiredWorthless: Boolean = false,
        peExpiredWorthless: Boolean = false,
    ): ZerodhaCostBreakdown {
        val sellVal = (sellCe + sellPe) * qty
        val buyVal = (buyCe + buyPe) * qty
        val turnover = sellVal + buyVal

        var orders = 2
        if (!ceExpiredWorthless) orders += 1
        if (!peExpiredWorthless) orders += 1

        val brokerage = orders * BROKERAGE_PER_ORDER
        val stt = sellVal * STT_SELL_RATE
        val exchangeTxn = turnover * NSE_TXN_RATE
        val ipft = turnover * NSE_IPFT_RATE
        val sebiCharges = turnover * SEBI_RATE
        val stampDuty = buyVal * STAMP_BUY_RATE
        val gst = (brokerage + exchangeTxn + ipft + sebiCharges) * GST_RATE
        val total = brokerage + stt + exchangeTxn + ipft + sebiCharges + stampDuty + gst

        return ZerodhaCostBreakdown(
            brokerage = round2(brokerage),
            stt = round2(stt),
            exchangeTxn = round2(exchangeTxn),
            ipft = round2(ipft),
            sebiCharges = round2(sebiCharges),
            stampDuty = round2(stampDuty),
            gst = round2(gst),
            total = round2(total),
        )
    }

    data class ChargeLeg(
        val isSell: Boolean,
        val entry: Double,
        val exit: Double,
        val expiredWorthless: Boolean,
    )

    fun calculateLegsCharges(legs: List<ChargeLeg>, qty: Int): ZerodhaCostBreakdown {
        var sellVal = 0.0
        var buyVal = 0.0
        var orders = 0
        for (lg in legs) {
            orders += 1
            if (!lg.expiredWorthless) orders += 1
            if (lg.isSell) {
                sellVal += lg.entry * qty
                buyVal += lg.exit * qty
            } else {
                buyVal += lg.entry * qty
                sellVal += lg.exit * qty
            }
        }
        val turnover = sellVal + buyVal
        val brokerage = orders * BROKERAGE_PER_ORDER
        val stt = sellVal * STT_SELL_RATE
        val exchangeTxn = turnover * NSE_TXN_RATE
        val ipft = turnover * NSE_IPFT_RATE
        val sebiCharges = turnover * SEBI_RATE
        val stampDuty = buyVal * STAMP_BUY_RATE
        val gst = (brokerage + exchangeTxn + ipft + sebiCharges) * GST_RATE
        val total = brokerage + stt + exchangeTxn + ipft + sebiCharges + stampDuty + gst
        return ZerodhaCostBreakdown(
            brokerage = round2(brokerage),
            stt = round2(stt),
            exchangeTxn = round2(exchangeTxn),
            ipft = round2(ipft),
            sebiCharges = round2(sebiCharges),
            stampDuty = round2(stampDuty),
            gst = round2(gst),
            total = round2(total),
        )
    }

    fun estimateStraddleMargin(strike: Double, qty: Int): Double =
        round2(strike * qty * EST_MARGIN_PCT)
}
