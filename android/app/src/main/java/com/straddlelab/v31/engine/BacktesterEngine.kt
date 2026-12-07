package com.straddlelab.v31.engine

import com.straddlelab.v31.data.BacktestResult
import com.straddlelab.v31.data.BacktestSummary
import com.straddlelab.v31.data.BatchStockRow
import com.straddlelab.v31.data.ComboCycleTrade
import com.straddlelab.v31.data.DbMetadata
import com.straddlelab.v31.data.EquityCurvePoint
import com.straddlelab.v31.data.LegCell
import com.straddlelab.v31.data.LegSummary
import com.straddlelab.v31.data.OptionKey
import com.straddlelab.v31.data.RecoveryRoundDetail
import com.straddlelab.v31.data.SlimDay
import com.straddlelab.v31.data.SlimDbAccess
import com.straddlelab.v31.data.SlimOption
import com.straddlelab.v31.data.StrategyLeg
import com.straddlelab.v31.data.SymbolItem
import com.straddlelab.v31.data.TradeResult
import com.straddlelab.v31.data.ZerodhaCostBreakdown
import com.straddlelab.v31.engine.ZerodhaCharges.ChargeLeg
import com.straddlelab.v31.engine.ZerodhaCharges.calculateLegsCharges
import com.straddlelab.v31.engine.ZerodhaCharges.calculateStraddleCharges
import com.straddlelab.v31.engine.ZerodhaCharges.estimateStraddleMargin
import com.straddlelab.v31.engine.ZerodhaCharges.round2
import com.straddlelab.v31.engine.ZerodhaCharges.round4
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min
import kotlin.math.round

class BoundedMonthGetter(
    private val db: SlimDbAccess,
    private var filterSyms: Set<String>?,
    private val maxMonths: Int,
) {
    private val lru = object : LinkedHashMap<String, Map<String, Map<String, SlimDay>>>(maxMonths + 2, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, Map<String, Map<String, SlimDay>>>?): Boolean {
            return size > maxMonths
        }
    }

    fun reset(newFilterSyms: Set<String>?) {
        lru.clear()
        filterSyms = newFilterSyms
    }

    fun ensureMonth(ym: String): Map<String, Map<String, SlimDay>> {
        lru[ym]?.let { return it }
        val loaded = db.loadMonthForSymbols(ym, filterSyms)
        lru[ym] = loaded
        return loaded
    }

    fun getDay(dt: String, sym: String): SlimDay? {
        if (dt.length < 7) return null
        return ensureMonth(dt.substring(0, 7))[dt]?.get(sym)
    }

    fun clear() {
        lru.clear()
    }
}

object BacktesterEngine {

    private data class SlSetup(
        val xLeg: String,
        val xEntry: Double,
        val yLeg: String,
        val yEntry: Double,
        val slOffset: Double,
        val xSl: Double,
        val ySl: Double,
        val combinedSl: Double,
    )

    private fun bisectRight(list: List<String>, target: String): Int {
        var lo = 0
        var hi = list.size
        while (lo < hi) {
            val mid = (lo + hi) ushr 1
            if (list[mid] <= target) lo = mid + 1 else hi = mid
        }
        return lo
    }

    private fun pickMonthlyExpiry(tradeDate: String, expiries: Collection<String>): String? {
        val future = expiries.filter { it >= tradeDate }.sorted()
        if (future.isEmpty()) return null
        val curYm = tradeDate.substring(0, 7)
        val curExps = future.filter { it.substring(0, 7) == curYm }
        if (curExps.isNotEmpty()) return curExps.last()
        val nextYm = future.first().substring(0, 7)
        val nextExps = future.filter { it.substring(0, 7) == nextYm }
        return nextExps.lastOrNull()
    }

    private fun selectAtmStrike(
        expOpts: Map<OptionKey, SlimOption>,
        sortedStrikes: DoubleArray,
        refPrice: Double,
    ): Double? {
        var bestStrike: Double? = null
        var bestMetric = Double.POSITIVE_INFINITY
        for (s in sortedStrikes) {
            val ce = expOpts[OptionKey(s, true)] ?: continue
            val pe = expOpts[OptionKey(s, false)] ?: continue
            if (ce.close > 0.0 && pe.close > 0.0) {
                val metric = if (refPrice > 0.0) abs(s - refPrice) else abs(ce.close - pe.close)
                if (metric < bestMetric) {
                    bestMetric = metric
                    bestStrike = s
                }
            }
        }
        return bestStrike
    }

    private fun computeSlSetup(ceEntry: Double, peEntry: Double, slMult: Double, side: String): SlSetup {
        val xIsCe = ceEntry >= peEntry
        val xLeg = if (xIsCe) "CE" else "PE"
        val xEntry = if (xIsCe) ceEntry else peEntry
        val yLeg = if (xIsCe) "PE" else "CE"
        val yEntry = if (xIsCe) peEntry else ceEntry
        val slOffset = round4(yEntry * slMult)
        return if (side == "long") {
            SlSetup(
                xLeg = xLeg,
                xEntry = round2(xEntry),
                yLeg = yLeg,
                yEntry = round2(yEntry),
                slOffset = round2(slOffset),
                xSl = round2(max(0.05, xEntry - slOffset)),
                ySl = round2(max(0.05, yEntry - slOffset)),
                combinedSl = round2(max(0.05, xEntry + yEntry - slOffset)),
            )
        } else {
            SlSetup(
                xLeg = xLeg,
                xEntry = round2(xEntry),
                yLeg = yLeg,
                yEntry = round2(yEntry),
                slOffset = round2(slOffset),
                xSl = round2(xEntry + slOffset),
                ySl = round2(yEntry + slOffset),
                combinedSl = round2(xEntry + yEntry + slOffset),
            )
        }
    }

    private fun resolveEntryDates(
        meta: DbMetadata,
        symbol: String,
        fromMonth: String,
        toMonth: String,
        leg: StrategyLeg,
        allDates: List<String>,
        datesByMonth: Map<String, List<String>>,
        getter: BoundedMonthGetter,
    ): List<Pair<String, String>> {
        if (allDates.isEmpty()) return emptyList()
        if (leg.entryTiming == "exact_date" && !leg.entryDate.isNullOrBlank()) {
            val dt = allDates.firstOrNull { it >= leg.entryDate } ?: return emptyList()
            val d0 = getter.getDay(dt, symbol) ?: return emptyList()
            if (d0.optionsByExpiry.isEmpty()) return emptyList()
            val exp = pickMonthlyExpiry(dt, d0.optionsByExpiry.keys) ?: return emptyList()
            return listOf(dt to exp)
        }

        val fm = minOf(fromMonth, toMonth)
        val tm = maxOf(fromMonth, toMonth)
        val selectedMonths = meta.months.map { it.key }.filter { it in fm..tm }
        val pairs = ArrayList<Pair<String, String>>(selectedMonths.size)

        for (ym in selectedMonths) {
            val mDates = datesByMonth[ym].orEmpty()
            if (mDates.isEmpty()) continue
            if (leg.entryTiming == "dte") {
                val probe = getter.getDay(mDates[0], symbol) ?: continue
                if (probe.optionsByExpiry.isEmpty()) continue
                val exp = pickMonthlyExpiry(mDates[0], probe.optionsByExpiry.keys) ?: continue
                val endI = bisectRight(allDates, exp)
                val nDte = leg.dteTarget.coerceIn(1, 20)
                if (endI <= nDte) continue
                var dt = allDates[endI - (nDte + 1)]
                if (dt.substring(0, 7) != ym) dt = mDates[0]
                if (dt < exp) pairs += (dt to exp)
            } else {
                val dayNum = leg.entryDay.coerceIn(1, 28)
                val targetStr = "$ym-${dayNum.toString().padStart(2, '0')}"
                val dt = mDates.firstOrNull { it >= targetStr } ?: continue
                val d0 = getter.getDay(dt, symbol) ?: continue
                if (d0.optionsByExpiry.isEmpty()) continue
                val exp = pickMonthlyExpiry(dt, d0.optionsByExpiry.keys) ?: continue
                if (dt <= exp) pairs += (dt to exp)
            }
        }
        return pairs
    }

    private fun trendPctFast(
        sym: String,
        getter: BoundedMonthGetter,
        dt: String,
        allDates: List<String>,
        dateToIdx: Map<String, Int>,
        lookback: Int = 7,
    ): Double {
        val i = dateToIdx[dt] ?: return 0.0
        val j = max(0, i - lookback)
        val dNow = getter.getDay(dt, sym) ?: return 0.0
        val dPrev = getter.getDay(allDates[j], sym) ?: return 0.0
        if (dPrev.underlyingClose <= 0.0) return 0.0
        return (dNow.underlyingClose - dPrev.underlyingClose) / dPrev.underlyingClose * 100.0
    }

    private fun runShortRecoveryRound(
        sym: String,
        rEntryDt: String,
        rExp: String,
        allDates: List<String>,
        dateToIdx: Map<String, Int>,
        getter: BoundedMonthGetter,
        baseQty: Int,
        remLoss: Double,
        otmSteps: Int,
        slMult: Double,
        ptPct: Double,
        mtc: Boolean,
        capMult: Int,
        eff: Double,
        trendThresh: Double,
        roundNum: Int,
    ): RecoveryRoundDetail? {
        val dRec = getter.getDay(rEntryDt, sym) ?: return null
        val rOpts = dRec.optionsByExpiry[rExp] ?: return null
        val rStrikes = dRec.sortedStrikesByExpiry[rExp] ?: return null
        val rAtm = selectAtmStrike(rOpts, rStrikes, dRec.underlyingClose) ?: return null
        val rAi = rStrikes.indexOfFirst { it == rAtm }
        if (rAi < 0) return null

        val rCeK = rStrikes[min(rStrikes.size - 1, rAi + max(0, otmSteps))]
        val rPeK = rStrikes[max(0, rAi - max(0, otmSteps))]
        val rCe0 = rOpts[OptionKey(rCeK, true)] ?: return null
        val rPe0 = rOpts[OptionKey(rPeK, false)] ?: return null
        val rCeE = rCe0.close
        val rPeE = rPe0.close
        if (rCeE <= 0.5 || rPeE <= 0.5) return null

        var sellCe = true
        var sellPe = true
        if (trendThresh > 0.0) {
            val tr = trendPctFast(sym, getter, rEntryDt, allDates, dateToIdx, 7)
            if (tr > trendThresh) sellCe = false
            else if (tr < -trendThresh) sellPe = false
        }

        val netCr = (if (sellCe) rCeE else 0.0) + (if (sellPe) rPeE else 0.0)
        if (netCr <= 0.5) return null

        val targetPerBaseLot = netCr * max(0.05, eff) * baseQty
        val needMult = (remLoss * 1.15) / max(1.0, targetPerBaseLot)
        val rMult = min(max(1, capMult), max(1, ceil(needMult).toInt()))
        val rQty = baseQty * rMult

        val refY = if (sellCe && sellPe) min(rCeE, rPeE) else netCr
        val rOff = refY * slMult
        var rCeSl = rCeE + rOff
        var rPeSl = rPeE + rOff
        var rCeOpen = sellCe
        var rPeOpen = sellPe
        var rCeX = if (sellCe) rCeE else 0.0
        var rPeX = if (sellPe) rPeE else 0.0
        var rCeSlHit = false
        var rPeSlHit = false
        var rExitDt = rEntryDt
        var rReason = "Exp"

        val sI = bisectRight(allDates, rEntryDt)
        val eI = bisectRight(allDates, rExp)
        for (idxDt in sI until eI) {
            val dt2 = allDates[idxDt]
            val c2 = getter.getDay(dt2, sym) ?: continue
            val co2 = c2.optionsByExpiry[rExp].orEmpty()
            val rcr = if (sellCe) co2[OptionKey(rCeK, true)] else null
            val rpr = if (sellPe) co2[OptionKey(rPeK, false)] else null
            if ((sellCe && rcr == null) || (sellPe && rpr == null)) continue

            rExitDt = dt2
            if (rCeOpen && rcr != null) {
                if (rcr.open >= rCeSl && rCeSl > 0.0) {
                    rCeX = rcr.open; rCeSlHit = true; rCeOpen = false
                } else if (rcr.high >= rCeSl) {
                    rCeX = rCeSl; rCeSlHit = true; rCeOpen = false
                } else {
                    rCeX = rcr.close
                }
            }
            if (rPeOpen && rpr != null) {
                if (rpr.open >= rPeSl && rPeSl > 0.0) {
                    rPeX = rpr.open; rPeSlHit = true; rPeOpen = false
                } else if (rpr.high >= rPeSl) {
                    rPeX = rPeSl; rPeSlHit = true; rPeOpen = false
                } else {
                    rPeX = rpr.close
                }
            }
            if (mtc && sellCe && sellPe) {
                if (!rCeOpen && rPeOpen) rPeSl = min(rPeSl, rPeE)
                if (!rPeOpen && rCeOpen) rCeSl = min(rCeSl, rCeE)
            }
            if (!rCeOpen && !rPeOpen) {
                rReason = if (sellCe && sellPe) "BothSL" else "SL"
                break
            }
            val curR = (if (sellCe) (rCeE - rCeX) else 0.0) + (if (sellPe) (rPeE - rPeX) else 0.0)
            if (ptPct > 0.0 && curR >= netCr * (ptPct / 100.0)) {
                rReason = "PT${ptPct.toInt()}"
                break
            }
        }

        val rGross = ((if (sellCe) (rCeE - rCeX) else 0.0) + (if (sellPe) (rPeE - rPeX) else 0.0)) * rQty
        val rExpExit = rExitDt == rExp && !rReason.startsWith("PT")
        val chargeLegs = ArrayList<ChargeLeg>(2)
        if (sellCe) chargeLegs += ChargeLeg(true, rCeE, rCeX, rExpExit && !rCeSlHit && rCeX <= 0.05)
        if (sellPe) chargeLegs += ChargeLeg(true, rPeE, rPeX, rExpExit && !rPeSlHit && rPeX <= 0.05)
        val rChg = calculateLegsCharges(chargeLegs, rQty)
        val rNet = rGross - rChg.total
        val sideTag = when {
            sellCe && sellPe && otmSteps == 0 -> "ATM Straddle"
            sellCe && sellPe -> "Strangle"
            sellPe -> "Short PE"
            else -> "Short CE"
        }
        val marginFactor = if (sellCe && sellPe) 1.0 else 0.65
        val rMargin = round2(estimateStraddleMargin(rAtm, rQty) * marginFactor)
        val strikesStr = when {
            sellCe && sellPe -> "${rPeK.toInt()}PE/${rCeK.toInt()}CE"
            sellPe -> "${rPeK.toInt()}PE"
            else -> "${rCeK.toInt()}CE"
        }
        val fullReason = (if (sellCe && sellPe) "" else if (sellPe) "PE-" else "CE-") + rReason

        return RecoveryRoundDetail(
            round = roundNum,
            entryDate = rEntryDt,
            exitDate = rExitDt,
            expiry = rExp,
            structure = sideTag,
            strikes = strikesStr,
            mult = rMult,
            qty = rQty,
            reason = fullReason,
            grossPnl = round2(rGross),
            charges = rChg,
            netPnl = round2(rNet),
            margin = rMargin,
        )
    }

    private fun runSingleTrade(
        symbol: String,
        entryDt: String,
        expiry: String,
        allDates: List<String>,
        dateToIdx: Map<String, Int>,
        getter: BoundedMonthGetter,
        leg: StrategyLeg,
        lots: Int,
        recEff: Double = 0.28,
    ): TradeResult? {
        val isLong = leg.side == "long"
        val d0 = getter.getDay(entryDt, symbol) ?: return null
        val opts0 = d0.optionsByExpiry[expiry] ?: return null
        val strikes = d0.sortedStrikesByExpiry[expiry] ?: return null
        val atm = selectAtmStrike(opts0, strikes, d0.underlyingClose) ?: return null
        val atmIdx = strikes.indexOfFirst { it == atm }
        if (atmIdx < 0) return null

        val ceIdx = min(strikes.size - 1, atmIdx + max(0, leg.otmSteps))
        val peIdx = max(0, atmIdx - max(0, leg.otmSteps))
        val ceK = strikes[ceIdx]
        val peK = strikes[peIdx]
        val ce0 = opts0[OptionKey(ceK, true)] ?: return null
        val pe0 = opts0[OptionKey(peK, false)] ?: return null
        val ceE = ce0.close
        val peE = pe0.close
        if (ceE <= 0.0 || peE <= 0.0) return null

        var wCeK: Double? = null
        var wPeK: Double? = null
        var wCeE = 0.0
        var wPeE = 0.0
        if (!isLong && leg.wingSteps > 0) {
            val wcK = strikes[min(strikes.size - 1, ceIdx + leg.wingSteps)]
            val wpK = strikes[max(0, peIdx - leg.wingSteps)]
            val wc0 = opts0[OptionKey(wcK, true)] ?: return null
            val wp0 = opts0[OptionKey(wpK, false)] ?: return null
            if (wc0.close <= 0.0 || wp0.close <= 0.0) return null
            wCeK = wcK
            wPeK = wpK
            wCeE = wc0.close
            wPeE = wp0.close
        }

        val lotSize = if (ce0.lotSize > 0) ce0.lotSize else if (d0.lotSize > 0) d0.lotSize else 1
        val qty = lots * lotSize
        val slSetup = computeSlSetup(ceE, peE, leg.slMult, leg.side)
        var ceSl = if (slSetup.xLeg == "CE") slSetup.xSl else slSetup.ySl
        var peSl = if (slSetup.xLeg == "PE") slSetup.xSl else slSetup.ySl

        var ceOpen = true
        var peOpen = true
        var ceX = ceE
        var peX = peE
        var wCeX = wCeE
        var wPeX = wPeE
        var ceExitDt = entryDt
        var peExitDt = entryDt
        var ceSlHit = false
        var peSlHit = false
        var exitDt = entryDt
        var spotExit = d0.underlyingClose
        var exitReason = if (entryDt == expiry) "Monthly Expiry" else "No Follow-up Data"
        val entryBase = if (isLong) (ceE + peE) else ((ceE + peE) - (wCeE + wPeE))
        var peakCombPnl = 0.0
        var mfeLocked = false

        val exitBeforeDte = max(0, leg.exitBeforeDte)
        val startI = bisectRight(allDates, entryDt)
        val endI = bisectRight(allDates, expiry)
        var holdDates = if (startI < endI) allDates.subList(startI, endI) else emptyList()
        if (exitBeforeDte > 0) {
            if (holdDates.size > exitBeforeDte) {
                holdDates = holdDates.subList(0, holdDates.size - exitBeforeDte)
            } else if (holdDates.isNotEmpty()) {
                holdDates = emptyList()
                exitReason = "Exit ${exitBeforeDte}-DTE"
            }
        }

        for (curDt in holdDates) {
            val cur = getter.getDay(curDt, symbol) ?: continue
            val cOpts = cur.optionsByExpiry[expiry].orEmpty()
            val cr = cOpts[OptionKey(ceK, true)]
            val pr = cOpts[OptionKey(peK, false)]
            if (cr == null || pr == null) continue

            exitDt = curDt
            spotExit = cur.underlyingClose

            if (wCeK != null && wPeK != null) {
                cOpts[OptionKey(wCeK, true)]?.let { wCeX = it.close }
                cOpts[OptionKey(wPeK, false)]?.let { wPeX = it.close }
            }

            if (leg.useSl) {
                when (leg.slMode) {
                    "per_leg" -> {
                        if (isLong) {
                            if (ceOpen) {
                                if (cr.open > 0.0 && cr.open <= ceSl) {
                                    ceX = round2(cr.open); ceExitDt = curDt; ceSlHit = true; ceOpen = false
                                } else if (cr.low > 0.0 && cr.low <= ceSl) {
                                    ceX = round2(ceSl); ceExitDt = curDt; ceSlHit = true; ceOpen = false
                                }
                            }
                            if (peOpen) {
                                if (pr.open > 0.0 && pr.open <= peSl) {
                                    peX = round2(pr.open); peExitDt = curDt; peSlHit = true; peOpen = false
                                } else if (pr.low > 0.0 && pr.low <= peSl) {
                                    peX = round2(peSl); peExitDt = curDt; peSlHit = true; peOpen = false
                                }
                            }
                            if (leg.moveToCost) {
                                if (!ceOpen && peOpen) peSl = max(peSl, peE)
                                if (!peOpen && ceOpen) ceSl = max(ceSl, ceE)
                            }
                        } else {
                            if (ceOpen) {
                                if (cr.open >= ceSl && ceSl > 0.0) {
                                    ceX = round2(cr.open); ceExitDt = curDt; ceSlHit = true; ceOpen = false
                                } else if (cr.high >= ceSl) {
                                    ceX = round2(ceSl); ceExitDt = curDt; ceSlHit = true; ceOpen = false
                                }
                            }
                            if (peOpen) {
                                if (pr.open >= peSl && peSl > 0.0) {
                                    peX = round2(pr.open); peExitDt = curDt; peSlHit = true; peOpen = false
                                } else if (pr.high >= peSl) {
                                    peX = round2(peSl); ceExitDt.let { _ -> }; peExitDt = curDt; peSlHit = true; peOpen = false
                                }
                            }
                            if (leg.moveToCost) {
                                if (!ceOpen && peOpen) peSl = min(peSl, peE)
                                if (!peOpen && ceOpen) ceSl = min(ceSl, ceE)
                            }
                        }
                        if (!ceOpen && !peOpen) {
                            exitReason = if (mfeLocked) "MFE Lock SL" else "Both Legs SL"
                            break
                        }
                    }

                    "x_leg_only" -> {
                        val xIsCe = slSetup.xLeg == "CE"
                        val xr = if (xIsCe) cr else pr
                        val otherC = if (xIsCe) pr.close else cr.close
                        val xsl = slSetup.xSl
                        var hitX = false
                        var xEx = 0.0
                        if (isLong) {
                            if (xr.open > 0.0 && xr.open <= xsl) {
                                xEx = round2(xr.open); hitX = true
                            } else if (xr.low > 0.0 && xr.low <= xsl) {
                                xEx = round2(xsl); hitX = true
                            }
                        } else {
                            if (xr.open >= xsl && xsl > 0.0) {
                                xEx = round2(xr.open); hitX = true
                            } else if (xr.high >= xsl) {
                                xEx = round2(xsl); hitX = true
                            }
                        }
                        if (hitX) {
                            val yEx = round2(otherC)
                            if (xIsCe) {
                                ceX = xEx; peX = yEx; ceSlHit = true
                            } else {
                                peX = xEx; ceX = yEx; peSlHit = true
                            }
                            ceExitDt = curDt; peExitDt = curDt
                            ceOpen = false; peOpen = false
                            exitReason = "X-Leg (${slSetup.xLeg}) SL"
                            break
                        }
                    }

                    else -> {
                        val combSl = slSetup.combinedSl
                        val openSum = if (cr.open > 0.0 && pr.open > 0.0) (cr.open + pr.open) else 0.0
                        val closeSum = cr.close + pr.close
                        if (isLong) {
                            val bestLowProxy = min(cr.low + pr.high, cr.high + pr.low)
                            if (openSum > 0.0 && openSum <= combSl) {
                                ceX = round2(cr.open); peX = round2(pr.open)
                                ceExitDt = curDt; peExitDt = curDt; ceOpen = false; peOpen = false
                                exitReason = "Combined SL (Gap)"
                                break
                            }
                            if (closeSum <= combSl || (bestLowProxy > 0.0 && bestLowProxy <= combSl)) {
                                val bce = if (closeSum <= combSl) cr.close else cr.low
                                val bpe = if (closeSum <= combSl) pr.close else pr.high
                                val scale = combSl / max(bce + bpe, 1e-6)
                                ceX = round2(bce * scale); peX = round2(bpe * scale)
                                ceExitDt = curDt; peExitDt = curDt; ceOpen = false; peOpen = false
                                exitReason = "Combined SL"
                                break
                            }
                        } else {
                            val worstProxy = max(cr.high + pr.low, cr.low + pr.high)
                            if (openSum >= combSl) {
                                ceX = round2(cr.open); peX = round2(pr.open)
                                ceExitDt = curDt; peExitDt = curDt; ceOpen = false; peOpen = false
                                exitReason = "Combined SL (Gap)"
                                break
                            }
                            if (closeSum >= combSl || worstProxy >= combSl) {
                                val bce = if (closeSum >= combSl) cr.close else cr.high
                                val bpe = if (closeSum >= combSl) pr.close else pr.low
                                val scale = combSl / max(bce + bpe, 1e-6)
                                ceX = round2(bce * scale); peX = round2(bpe * scale)
                                ceExitDt = curDt; peExitDt = curDt; ceOpen = false; peOpen = false
                                exitReason = "Combined SL"
                                break
                            }
                        }
                    }
                }
            }

            if (ceOpen) {
                ceX = round2(cr.close); ceExitDt = curDt
            }
            if (peOpen) {
                peX = round2(pr.close); peExitDt = curDt
            }

            if (isLong && entryBase > 0.0) {
                val curCombPnl = (ceX - ceE) + (peX - peE)
                peakCombPnl = max(peakCombPnl, curCombPnl)
                if (leg.combSlPct > 0.0 && curCombPnl <= -entryBase * (leg.combSlPct / 100.0)) {
                    ceOpen = false; peOpen = false
                    exitReason = "Comb MTM SL"
                    break
                }
                if (leg.mfeLockTrig > 0.0 && peakCombPnl >= entryBase * (leg.mfeLockTrig / 100.0)) {
                    val targetComb = entryBase * (1.0 + leg.mfeLockFloor / 100.0)
                    if (ceOpen && !peOpen) {
                        val lockCe = round2(targetComb - peX)
                        if (lockCe > ceSl) {
                            ceSl = lockCe
                            mfeLocked = true
                        }
                    } else if (peOpen && !ceOpen) {
                        val lockPe = round2(targetComb - ceX)
                        if (lockPe > peSl) {
                            peSl = lockPe
                            mfeLocked = true
                        }
                    }
                }
            }

            if (leg.profitTargetPct > 0.0 && entryBase > 0.0) {
                val curPnlPts = if (isLong) {
                    (ceX - ceE) + (peX - peE)
                } else {
                    (ceE - ceX) + (peE - peX) + (wCeX - wCeE) + (wPeX - wPeE)
                }
                if (curPnlPts >= entryBase * (leg.profitTargetPct / 100.0)) {
                    exitReason = "Profit Target (${leg.profitTargetPct.toInt()}%)"
                    break
                }
            }
        }

        if (exitReason == "No Follow-up Data" && holdDates.isNotEmpty()) {
            exitReason = if (exitDt == expiry) {
                when {
                    ceSlHit -> "CE SL + Expiry"
                    peSlHit -> "PE SL + Expiry"
                    else -> "Monthly Expiry"
                }
            } else {
                val earlyTag = if (exitBeforeDte > 0) "Exit ${exitBeforeDte}-DTE" else "Period End"
                when {
                    ceSlHit -> "CE SL + $earlyTag"
                    peSlHit -> "PE SL + $earlyTag"
                    else -> earlyTag
                }
            }
        }

        val isExpExit = exitDt == expiry && !exitReason.contains("Profit Target")
        var grossPnl: Double
        var charges: ZerodhaCostBreakdown
        var margin: Double

        if (isLong) {
            grossPnl = ((ceX - ceE) + (peX - peE)) * qty
            charges = calculateStraddleCharges(
                sellCe = ceX, sellPe = peX, buyCe = ceE, buyPe = peE, qty = qty,
                ceExpiredWorthless = isExpExit && !ceSlHit && ceX <= 0.05,
                peExpiredWorthless = isExpExit && !peSlHit && peX <= 0.05,
            )
            margin = round2((ceE + peE) * qty)
        } else {
            val shortPts = (ceE - ceX) + (peE - peX)
            val wingPts = (wCeX - wCeE) + (wPeX - wPeE)
            grossPnl = (shortPts + wingPts) * qty
            charges = calculateStraddleCharges(
                sellCe = ceE, sellPe = peE, buyCe = ceX, buyPe = peX, qty = qty,
                ceExpiredWorthless = isExpExit && !ceSlHit && ceX <= 0.05,
                peExpiredWorthless = isExpExit && !peSlHit && peX <= 0.05,
            )
            if (wCeK != null) {
                val wChg = calculateStraddleCharges(
                    sellCe = wCeX, sellPe = wPeX, buyCe = wCeE, buyPe = wPeE, qty = qty,
                    ceExpiredWorthless = isExpExit && wCeX <= 0.05,
                    peExpiredWorthless = isExpExit && wPeX <= 0.05,
                )
                charges = charges + wChg
            }
            margin = round2(estimateStraddleMargin(atm, qty) * (if (wCeK != null) 0.55 else 1.0))
        }

        var netPnl = grossPnl - charges.total
        val longGrossPnl = round2(grossPnl)
        val longChargesTotal = round2(charges.total)
        val longNetPnl = round2(netPnl)
        val recDetails = ArrayList<RecoveryRoundDetail>()
        var recNetPnl = 0.0
        var recMaxMult = 0
        var recMaxMargin = 0.0

        if (isLong && leg.slRecoveryRounds > 0 && netPnl < 0.0) {
            var curDate = exitDt
            var curExp = expiry
            var rnd = 0
            val triedExps = HashSet<String>()

            val sI = bisectRight(allDates, curDate)
            val eI = bisectRight(allDates, curExp)
            if ((eI - sI) >= 3 && curExp !in triedExps) {
                triedExps += curExp
                val r1 = runShortRecoveryRound(
                    sym = symbol, rEntryDt = curDate, rExp = curExp,
                    allDates = allDates, dateToIdx = dateToIdx, getter = getter,
                    baseQty = qty, remLoss = abs(longNetPnl),
                    otmSteps = leg.recR1Otm, slMult = leg.recSlMult, ptPct = leg.recR1Pt,
                    mtc = leg.recMtc, capMult = leg.recR1Cap, eff = recEff,
                    trendThresh = leg.recTrendThresh, roundNum = 1,
                )
                if (r1 != null) {
                    recDetails += r1
                    recNetPnl += r1.netPnl
                    grossPnl += r1.grossPnl
                    charges += r1.charges
                    recMaxMult = max(recMaxMult, r1.mult)
                    recMaxMargin = max(recMaxMargin, r1.margin)
                    curDate = maxOf(curDate, r1.exitDate)
                    rnd += 1
                }
            }

            while (rnd < leg.slRecoveryRounds && (longNetPnl + recNetPnl) < 0.0) {
                val remLoss = abs(longNetPnl + recNetPnl)
                val dCur = getter.getDay(curDate, symbol) ?: break
                val later = dCur.optionsByExpiry.keys.filter { it > curExp && it !in triedExps }.sorted()
                val nxtExp = later.firstOrNull() ?: break
                triedExps += nxtExp
                if (nxtExp !in dateToIdx) break

                val nxtEi = bisectRight(allDates, nxtExp)
                val nxtEntryI = max(bisectRight(allDates, curDate), nxtEi - (max(1, leg.recDte) + 1))
                if (nxtEntryI >= nxtEi - 1) {
                    curExp = nxtExp
                    curDate = nxtExp
                    continue
                }
                val nxtEntry = allDates[nxtEntryI]
                val rNext = runShortRecoveryRound(
                    sym = symbol, rEntryDt = nxtEntry, rExp = nxtExp,
                    allDates = allDates, dateToIdx = dateToIdx, getter = getter,
                    baseQty = qty, remLoss = remLoss,
                    otmSteps = leg.recR2Otm, slMult = leg.recSlMult, ptPct = leg.recR2Pt,
                    mtc = leg.recMtc, capMult = leg.recR2Cap, eff = recEff,
                    trendThresh = leg.recTrendThresh, roundNum = rnd + 1,
                )
                if (rNext == null) {
                    curExp = nxtExp
                    curDate = nxtExp
                    continue
                }
                recDetails += rNext
                recNetPnl += rNext.netPnl
                grossPnl += rNext.grossPnl
                charges += rNext.charges
                recMaxMult = max(recMaxMult, rNext.mult)
                recMaxMargin = max(recMaxMargin, rNext.margin)
                curExp = nxtExp
                curDate = maxOf(nxtEntry, rNext.exitDate)
                rnd += 1
            }

            netPnl = longNetPnl + recNetPnl
            margin = round2(max(margin, recMaxMargin))
            if (recDetails.isNotEmpty()) {
                val tag = "+Phoenix(${recDetails.size}R ${if (netPnl > 0.0) "OK" else "Part"})"
                exitReason = "$exitReason $tag"
            }
        }

        return TradeResult(
            month = entryDt.substring(0, 7),
            entryDate = entryDt,
            exitDate = exitDt,
            ceExitDate = ceExitDt,
            peExitDate = peExitDt,
            expiry = expiry,
            side = leg.side,
            atmStrike = atm,
            ceStrike = ceK,
            peStrike = peK,
            wingCeStrike = wCeK,
            wingPeStrike = wPeK,
            spotEntry = round2(d0.underlyingClose),
            spotExit = round2(spotExit),
            lots = lots,
            lotSize = lotSize,
            qty = qty,
            ceEntry = round2(ceE),
            peEntry = round2(peE),
            ceExit = round2(ceX),
            peExit = round2(peX),
            xLeg = slSetup.xLeg,
            xEntry = slSetup.xEntry,
            yLeg = slSetup.yLeg,
            yEntry = slSetup.yEntry,
            slOffset = slSetup.slOffset,
            xSl = slSetup.xSl,
            ySl = slSetup.ySl,
            combinedSl = slSetup.combinedSl,
            ceSlHit = ceSlHit,
            peSlHit = peSlHit,
            slHit = ceSlHit || peSlHit || ("SL" in exitReason),
            exitReason = exitReason,
            longGrossPnl = longGrossPnl,
            longCharges = longChargesTotal,
            longNetPnl = longNetPnl,
            recNetPnl = round2(recNetPnl),
            recRoundsUsed = recDetails.size,
            recMaxMult = recMaxMult,
            recDetails = recDetails,
            grossPnl = round2(grossPnl),
            charges = charges,
            netPnl = round2(netPnl),
            estMargin = margin,
        )
    }

    private fun computeProfitLossMetrics(pnls: List<Double>): Triple<Double, Double, Double?> {
        val totProfit = round2(pnls.filter { it > 0.0 }.sum())
        val totLoss = round2(pnls.filter { it <= 0.0 }.sum())
        val pf = if (totLoss < 0.0) round2(totProfit / abs(totLoss)) else null
        return Triple(totProfit, totLoss, pf)
    }

    private fun summarizeSingle(
        trades: List<TradeResult>,
        symbol: String,
        fromMonth: String,
        toMonth: String,
        lots: Int,
    ): BacktestSummary {
        val n = trades.size
        if (n == 0) {
            return BacktestSummary(
                symbol = symbol, fromMonth = fromMonth, toMonth = toMonth, lots = lots,
                totalTrades = 0, wins = 0, losses = 0, winRate = 0.0, slHits = 0,
                grossPnl = 0.0, totalCharges = 0.0, netPnl = 0.0, avgNetPnl = 0.0,
                maxDrawdown = 0.0, estMargin = 0.0, roiPct = 0.0,
                totalProfit = 0.0, totalLoss = 0.0, profitFactor = null,
                chargesBreakdown = ZerodhaCostBreakdown(), equityCurve = emptyList(),
            )
        }
        val wins = trades.count { it.netPnl > 0.0 }
        val slHits = trades.count { it.slHit }
        val gross = round2(trades.sumOf { it.grossPnl })
        val chgTotal = round2(trades.sumOf { it.charges.total })
        val net = round2(trades.sumOf { it.netPnl })
        var aggC = ZerodhaCostBreakdown()
        for (t in trades) aggC += t.charges

        var cum = 0.0
        var peak = 0.0
        var maxDd = 0.0
        val curve = ArrayList<EquityCurvePoint>(n)
        for (t in trades) {
            cum = round2(cum + t.netPnl)
            if (cum > peak) peak = cum
            maxDd = max(maxDd, peak - cum)
            curve += EquityCurvePoint(
                date = t.exitDate, entryDate = t.entryDate, exitDate = t.exitDate,
                month = t.month, netPnl = t.netPnl, cumNetPnl = cum,
                atmStrike = t.atmStrike.toInt().toString(), expiry = t.expiry, exitReason = t.exitReason,
            )
        }

        val avgMargin = trades.sumOf { it.estMargin } / n
        val roiPct = if (avgMargin > 0.0) round2(net / avgMargin * 100.0) else 0.0
        val recTriggered = trades.count { it.recRoundsUsed > 0 }
        val recTotalNet = round2(trades.sumOf { it.recNetPnl })
        val (totProfit, totLoss, pf) = computeProfitLossMetrics(trades.map { it.netPnl })

        return BacktestSummary(
            symbol = symbol,
            fromMonth = fromMonth,
            toMonth = toMonth,
            lots = lots,
            lotSize = trades[0].lotSize,
            qty = trades[0].qty,
            legCount = 1,
            totalTrades = n,
            wins = wins,
            losses = n - wins,
            winRate = round(wins.toDouble() / n * 1000.0) / 10.0,
            slHits = slHits,
            recTriggered = recTriggered,
            recNetPnl = recTotalNet,
            grossPnl = gross,
            totalCharges = chgTotal,
            netPnl = net,
            avgNetPnl = round2(net / n),
            maxDrawdown = round2(maxDd),
            estMargin = round2(avgMargin),
            roiPct = roiPct,
            totalProfit = totProfit,
            totalLoss = totLoss,
            profitFactor = pf,
            chargesBreakdown = aggC,
            equityCurve = curve,
        )
    }

    private fun cyclePeakConcurrentMargin(tradesInCycle: List<TradeResult>): Pair<Double, Double> {
        if (tradesInCycle.isEmpty()) return 0.0 to 0.0
        data class Ev(val date: String, val prio: Int, val delta: Double)
        val events = ArrayList<Ev>(tradesInCycle.size * 2)
        var marginSum = 0.0
        for (t in tradesInCycle) {
            val m = t.estMargin
            marginSum += m
            val ed = t.entryDate
            val xd = t.exitDate.ifBlank { ed }
            if (ed == xd) {
                events += Ev(ed, 2, m)
                events += Ev(xd, 3, -m)
            } else {
                events += Ev(xd, 0, -m)
                events += Ev(ed, 1, m)
            }
        }
        events.sortWith(compareBy<Ev> { it.date }.thenBy { it.prio })
        var active = 0.0
        var peak = 0.0
        for (ev in events) {
            active += ev.delta
            if (active > peak) peak = active
        }
        return round2(peak) to round2(marginSum)
    }

    private fun combineSymbolTrades(
        symbol: String,
        legs: List<StrategyLeg>,
        legTradesList: List<List<TradeResult>>,
        fromMonth: String,
        toMonth: String,
        baseLots: Int,
    ): BacktestResult {
        val legSymbols = legs.map { it.symbol.ifBlank { symbol }.trim().uppercase() }
        val orderedSyms = legSymbols.distinct()
        val isCrossStock = orderedSyms.size > 1
        val displaySymbol = if (isCrossStock) orderedSyms.joinToString(" + ") else symbol

        val cycles = HashMap<Pair<String, String>, HashMap<Int, MutableList<TradeResult>>>()
        for ((legIdx, tList) in legTradesList.withIndex()) {
            for (t in tList) {
                val key = t.month to (if (isCrossStock) "" else t.expiry)
                val bucket = cycles.getOrPut(key) { HashMap() }
                bucket.getOrPut(legIdx) { ArrayList() }.add(t)
            }
        }

        val sortedKeys = cycles.keys.sortedWith(compareBy<Pair<String, String>> { it.first }.thenBy { it.second })
        val combinedTrades = ArrayList<ComboCycleTrade>(sortedKeys.size)
        val legRunPnls = DoubleArray(legs.size)

        for ((ym, expKey) in sortedKeys) {
            val bucket = cycles[ym to expKey] ?: continue
            val allCycleTrades = ArrayList<TradeResult>()
            val legCells = ArrayList<LegCell?>(legs.size)
            var aggCharges = ZerodhaCostBreakdown()
            var gross = 0.0
            var net = 0.0
            var slHits = 0
            var cycleLotSize = 0

            for ((legIdx, leg) in legs.withIndex()) {
                val tGroup = bucket[legIdx].orEmpty()
                if (tGroup.isEmpty()) {
                    legCells += null
                    continue
                }
                allCycleTrades.addAll(tGroup)
                if (!isCrossStock && cycleLotSize == 0) cycleLotSize = tGroup[0].lotSize

                val lgGross = round2(tGroup.sumOf { it.grossPnl })
                val lgNet = round2(tGroup.sumOf { it.netPnl })
                val lgChg = round2(tGroup.sumOf { it.charges.total })
                val lgSl = tGroup.any { it.slHit }
                val lgMargin = round2(tGroup.sumOf { it.estMargin })

                gross += lgGross
                net += lgNet
                legRunPnls[legIdx] = round2(legRunPnls[legIdx] + lgNet)
                if (lgSl) slHits += 1
                for (x in tGroup) aggCharges += x.charges

                val primary = tGroup[0]
                legCells += LegCell(
                    legIdx = legIdx,
                    name = leg.name,
                    symbol = legSymbols[legIdx],
                    side = leg.side,
                    lots = primary.lots,
                    qty = primary.qty,
                    entryDate = primary.entryDate,
                    exitDate = tGroup.last().exitDate,
                    expiry = primary.expiry,
                    atmStrike = primary.atmStrike,
                    ceStrike = primary.ceStrike,
                    peStrike = primary.peStrike,
                    ceEntry = primary.ceEntry,
                    peEntry = primary.peEntry,
                    ceExit = primary.ceExit,
                    peExit = primary.peExit,
                    xLeg = primary.xLeg,
                    xSl = primary.xSl,
                    slHit = lgSl,
                    exitReason = tGroup.joinToString(" / ") { it.exitReason },
                    grossPnl = lgGross,
                    chargesTotal = lgChg,
                    netPnl = lgNet,
                    estMargin = lgMargin,
                    recRoundsUsed = tGroup.sumOf { it.recRoundsUsed },
                    recNetPnl = round2(tGroup.sumOf { it.recNetPnl }),
                    longNetPnl = round2(tGroup.sumOf { it.longNetPnl }),
                )
            }

            if (allCycleTrades.isEmpty()) continue
            val exp = if (isCrossStock) {
                allCycleTrades.map { it.expiry }.filter { it.isNotBlank() }.distinct().sorted().joinToString(" / ")
            } else {
                expKey
            }
            val (peakMargin, sumMargin) = cyclePeakConcurrentMargin(allCycleTrades)
            val entryDt = allCycleTrades.minOf { it.entryDate }
            val exitDt = allCycleTrades.maxOf { it.exitDate }
            val activeCount = legCells.count { it != null }
            val reasons = legCells.filterNotNull().map { it.exitReason }
            val statusLabel = if (legs.size > 2) "$activeCount/${legs.size} Legs" else reasons.joinToString(" + ")

            combinedTrades += ComboCycleTrade(
                month = ym,
                expiry = exp,
                entryDate = entryDt,
                exitDate = exitDt,
                lotSize = cycleLotSize,
                qty = if (cycleLotSize > 0) cycleLotSize * baseLots else 0,
                lots = baseLots,
                grossPnl = round2(gross),
                charges = aggCharges,
                netPnl = round2(net),
                estMargin = peakMargin,
                marginSum = sumMargin,
                slHit = slHits > 0,
                slHits = slHits,
                exitReason = statusLabel,
                legs = legCells,
                legCumPnls = legRunPnls.toList(),
            )
        }

        val n = combinedTrades.size
        if (n == 0) {
            return BacktestResult(
                isBatch = false,
                isCombo = true,
                error = "No valid trades found for $displaySymbol.",
            )
        }

        val wins = combinedTrades.count { it.netPnl > 0.0 }
        val slTotal = combinedTrades.sumOf { it.slHits }
        val grossTot = round2(combinedTrades.sumOf { it.grossPnl })
        val chgTot = round2(combinedTrades.sumOf { it.charges.total })
        val netTot = round2(combinedTrades.sumOf { it.netPnl })
        var aggC = ZerodhaCostBreakdown()
        for (ct in combinedTrades) aggC += ct.charges

        var cum = 0.0
        var peak = 0.0
        var maxDd = 0.0
        val curve = ArrayList<EquityCurvePoint>(n)
        for (t in combinedTrades) {
            cum = round2(cum + t.netPnl)
            if (cum > peak) peak = cum
            maxDd = max(maxDd, peak - cum)
            curve += EquityCurvePoint(
                date = t.month, entryDate = t.entryDate, exitDate = t.exitDate,
                month = t.month, netPnl = t.netPnl, cumNetPnl = cum,
                legCumPnls = t.legCumPnls, atmStrike = t.expiry, expiry = t.expiry, exitReason = t.exitReason,
            )
        }

        val avgMargin = round2(combinedTrades.sumOf { it.estMargin } / n)
        val avgMarginSum = round2(combinedTrades.sumOf { it.marginSum } / n)
        val roiPct = if (avgMargin > 0.0) round2(netTot / avgMargin * 100.0) else 0.0
        val (totProfit, totLoss, pf) = computeProfitLossMetrics(combinedTrades.map { it.netPnl })

        val legSummaries = legs.mapIndexed { legIdx, leg ->
            val tList = legTradesList[legIdx]
            val ln = tList.size
            val lw = tList.count { it.netPnl > 0.0 }
            val lPnls = tList.map { it.netPnl }
            val lNet = round2(lPnls.sum())
            val lGross = round2(tList.sumOf { it.grossPnl })
            val lChg = round2(tList.sumOf { it.charges.total })
            val lMargin = if (ln > 0) round2(tList.sumOf { it.estMargin } / ln) else 0.0
            val (lProf, lLoss, lPf) = computeProfitLossMetrics(lPnls)
            var lCum = 0.0; var lPeak = 0.0; var lDd = 0.0
            for (p in lPnls) {
                lCum = round2(lCum + p)
                lPeak = max(lPeak, lCum)
                lDd = max(lDd, lPeak - lCum)
            }
            LegSummary(
                legIdx = legIdx,
                name = leg.name,
                symbol = legSymbols[legIdx],
                side = leg.side,
                lots = max(1, baseLots * leg.lotsMult),
                lotSize = tList.lastOrNull()?.lotSize ?: 0,
                lotsMult = leg.lotsMult,
                totalTrades = ln,
                wins = lw,
                losses = ln - lw,
                winRate = if (ln > 0) round(lw.toDouble() / ln * 1000.0) / 10.0 else 0.0,
                slHits = tList.count { it.slHit },
                grossPnl = lGross,
                totalCharges = lChg,
                netPnl = lNet,
                estMargin = lMargin,
                maxDrawdown = round2(lDd),
                roiPct = if (lMargin > 0.0) round2(lNet / lMargin * 100.0) else 0.0,
                totalProfit = lProf,
                totalLoss = lLoss,
                profitFactor = lPf,
            )
        }

        val lotSize = if (isCrossStock) 0 else combinedTrades.last().lotSize
        return BacktestResult(
            isBatch = false,
            isCombo = true,
            summary = BacktestSummary(
                symbol = displaySymbol,
                isCrossStock = isCrossStock,
                legSymbols = legSymbols,
                fromMonth = fromMonth,
                toMonth = toMonth,
                lots = baseLots,
                lotSize = lotSize,
                qty = if (lotSize > 0) lotSize * baseLots else 0,
                legCount = legs.size,
                totalTrades = n,
                wins = wins,
                losses = n - wins,
                winRate = round(wins.toDouble() / n * 1000.0) / 10.0,
                slHits = slTotal,
                grossPnl = grossTot,
                totalCharges = chgTot,
                netPnl = netTot,
                avgNetPnl = round2(netTot / n),
                maxDrawdown = round2(maxDd),
                estMargin = avgMargin,
                marginSum = avgMarginSum,
                roiPct = roiPct,
                totalProfit = totProfit,
                totalLoss = totLoss,
                profitFactor = pf,
                chargesBreakdown = aggC,
                equityCurve = curve,
                legSummaries = legSummaries,
            ),
            comboTrades = combinedTrades,
        )
    }

    fun runSingleBacktest(
        db: SlimDbAccess,
        meta: DbMetadata,
        symbol: String,
        fromMonth: String,
        toMonth: String,
        legs: List<StrategyLeg>,
        baseLots: Int = 1,
        onProgress: ((Int, Int, String) -> Unit)? = null,
        isCancelled: () -> Boolean = { false },
    ): BacktestResult {
        if (legs.isEmpty()) {
            return BacktestResult(isBatch = false, isCombo = false, error = "At least one strategy leg is required.")
        }
        val normLegs = legs.mapIndexed { i, lg -> lg.normalized(i) }
        val allDates = meta.dates.sorted()
        val dateToIdx = HashMap<String, Int>(allDates.size * 2)
        allDates.forEachIndexed { idx, d -> dateToIdx[d] = idx }
        val datesByMonth = LinkedHashMap<String, MutableList<String>>()
        for (d in allDates) datesByMonth.getOrPut(d.substring(0, 7)) { ArrayList() }.add(d)

        val effSyms = normLegs.map { it.symbol.ifBlank { symbol }.trim().uppercase() }
        val isCrossStock = effSyms.toSet().size > 1
        var currentGetterSym = effSyms[0]
        val getter = BoundedMonthGetter(db, setOf(currentGetterSym), maxMonths = 24)

        fun switchGetter(symTarget: String) {
            if (currentGetterSym != symTarget) {
                getter.reset(setOf(symTarget))
                currentGetterSym = symTarget
            }
        }

        try {
            if (normLegs.size == 1) {
                val effSym = effSyms[0]
                val lg = normLegs[0]
                val legLots = max(1, baseLots * lg.lotsMult)
                val pairs = resolveEntryDates(meta, effSym, fromMonth, toMonth, lg, allDates, datesByMonth, getter)
                if (pairs.isEmpty()) {
                    return BacktestResult(isBatch = false, isCombo = false, error = "No valid entry dates found for $effSym.")
                }
                val trades = ArrayList<TradeResult>(pairs.size)
                pairs.forEachIndexed { i, (entryDt, exp) ->
                    if (isCancelled()) return BacktestResult(isBatch = false, isCombo = false, error = "Cancelled.")
                    onProgress?.invoke(i, pairs.size, "$effSym · $entryDt")
                    runSingleTrade(effSym, entryDt, exp, allDates, dateToIdx, getter, lg, legLots)?.let { trades += it }
                }
                onProgress?.invoke(pairs.size, pairs.size, "$effSym · Complete")
                if (trades.isEmpty()) {
                    return BacktestResult(isBatch = false, isCombo = false, error = "No valid trades found for $effSym.")
                }
                val sm = summarizeSingle(trades, effSym, fromMonth, toMonth, legLots)
                return BacktestResult(isBatch = false, isCombo = false, summary = sm, trades = trades)
            }

            val legTradesList = ArrayList<List<TradeResult>>(normLegs.size)
            val nLegs = normLegs.size
            for ((legIdx, lg) in normLegs.withIndex()) {
                if (isCancelled()) return BacktestResult(isBatch = false, isCombo = true, error = "Cancelled.")
                val effSym = effSyms[legIdx]
                if (isCrossStock) switchGetter(effSym)
                onProgress?.invoke(legIdx, nLegs, "$effSym · Running ${lg.name}...")
                val legLots = max(1, baseLots * lg.lotsMult)
                val pairs = resolveEntryDates(meta, effSym, fromMonth, toMonth, lg, allDates, datesByMonth, getter)
                val list = ArrayList<TradeResult>(pairs.size)
                for ((entryDt, exp) in pairs) {
                    if (isCancelled()) return BacktestResult(isBatch = false, isCombo = true, error = "Cancelled.")
                    runSingleTrade(effSym, entryDt, exp, allDates, dateToIdx, getter, lg, legLots)?.let { list += it }
                }
                legTradesList += list
            }
            onProgress?.invoke(nLegs, nLegs, "Combining $nLegs legs...")
            return combineSymbolTrades(symbol, normLegs, legTradesList, fromMonth, toMonth, baseLots)
        } finally {
            getter.clear()
        }
    }

    fun runBatchBacktest(
        db: SlimDbAccess,
        meta: DbMetadata,
        scope: String,
        fromMonth: String,
        toMonth: String,
        legs: List<StrategyLeg>,
        baseLots: Int = 1,
        onProgress: ((Int, Int, String) -> Unit)? = null,
        isCancelled: () -> Boolean = { false },
    ): BacktestResult {
        if (legs.isEmpty()) {
            return BacktestResult(isBatch = true, isCombo = false, error = "At least one strategy leg is required.")
        }
        if (meta.symbols.isEmpty()) {
            return BacktestResult(isBatch = true, isCombo = false, error = "No symbols found in DB.")
        }

        val normLegs = legs.mapIndexed { i, lg -> lg.normalized(i) }
        if (normLegs.all { it.symbol.isNotBlank() }) {
            return runSingleBacktest(
                db = db, meta = meta, symbol = normLegs[0].symbol,
                fromMonth = fromMonth, toMonth = toMonth, legs = normLegs,
                baseLots = baseLots, onProgress = onProgress, isCancelled = isCancelled,
            )
        }

        val targets: List<SymbolItem>
        val label: String
        when (scope) {
            "nifty50" -> {
                targets = meta.symbols.filter { it.isNifty50 }
                label = "All NIFTY 50 Stocks"
            }
            "all_stocks" -> {
                targets = meta.symbols.filter { it.group != "Index" }
                label = "All F&O Stocks"
            }
            else -> {
                targets = meta.symbols
                label = "All Symbols"
            }
        }
        val fm = minOf(fromMonth, toMonth)
        val tm = maxOf(fromMonth, toMonth)
        val selectedMonths = meta.months.map { it.key }.filter { it in fm..tm }
        val allDates = meta.dates.sorted()
        val dateToIdx = HashMap<String, Int>(allDates.size * 2)
        allDates.forEachIndexed { idx, d -> dateToIdx[d] = idx }
        val datesByMonth = LinkedHashMap<String, MutableList<String>>()
        for (d in allDates) datesByMonth.getOrPut(d.substring(0, 7)) { ArrayList() }.add(d)

        val fixedSyms = normLegs.mapNotNull { it.symbol.takeIf { s -> s.isNotBlank() } }.toSet()
        val filterSyms = if (scope == "nifty50") targets.map { it.symbol }.toSet() + fixedSyms else null
        // Strict memory bound: keep only 2 months in Android RAM during batch runs
        val getter = BoundedMonthGetter(db, filterSyms, maxMonths = 2)

        val nLegs = normLegs.size
        val nMonths = max(1, selectedMonths.size)
        val nTargets = max(1, targets.size)
        val totalUnits = max(1, nMonths * nTargets * nLegs)
        var doneUnits = 0

        val tradesBySymLeg = HashMap<String, ArrayList<MutableList<TradeResult>>>(targets.size * 2)
        for (s in targets) {
            tradesBySymLeg[s.symbol] = ArrayList<MutableList<TradeResult>>(nLegs).apply {
                repeat(nLegs) { add(ArrayList()) }
            }
        }
        val groupBySym = targets.associate { it.symbol to it.group }
        val fixedMonthCache = HashMap<Pair<Int, String>, List<TradeResult>>()

        try {
            for (ym in selectedMonths) {
                if (isCancelled()) return BacktestResult(isBatch = true, isCombo = nLegs > 1, error = "Cancelled.")
                if (!datesByMonth[ym].isNullOrEmpty()) getter.ensureMonth(ym)
                for ((sIdx, symInfo) in targets.withIndex()) {
                    if (isCancelled()) return BacktestResult(isBatch = true, isCombo = nLegs > 1, error = "Cancelled.")
                    val sym = symInfo.symbol
                    val legBuckets = tradesBySymLeg[sym]!!
                    for ((legIdx, lg) in normLegs.withIndex()) {
                        val isExact = lg.entryTiming == "exact_date" && !lg.entryDate.isNullOrBlank()
                        if (isExact && ym != selectedMonths.firstOrNull()) {
                            doneUnits += 1
                            continue
                        }
                        val subFrom = if (isExact) fm else ym
                        val subTo = if (isExact) tm else ym
                        val effSym = lg.symbol.ifBlank { sym }
                        val legLots = max(1, baseLots * lg.lotsMult)
                        if (lg.symbol.isNotBlank()) {
                            val cKey = legIdx to "$subFrom..$subTo"
                            val cachedList = fixedMonthCache.getOrPut(cKey) {
                                val pairs = resolveEntryDates(meta, effSym, subFrom, subTo, lg, allDates, datesByMonth, getter)
                                val lst = ArrayList<TradeResult>(pairs.size)
                                for ((eDt, eExp) in pairs) {
                                    runSingleTrade(effSym, eDt, eExp, allDates, dateToIdx, getter, lg, legLots)?.let { lst += it }
                                }
                                lst
                            }
                            legBuckets[legIdx].addAll(cachedList)
                        } else {
                            val pairs = resolveEntryDates(meta, effSym, subFrom, subTo, lg, allDates, datesByMonth, getter)
                            for ((eDt, eExp) in pairs) {
                                runSingleTrade(effSym, eDt, eExp, allDates, dateToIdx, getter, lg, legLots)?.let {
                                    legBuckets[legIdx].add(it)
                                }
                            }
                        }
                        doneUnits += 1
                    }
                    if (sIdx % 5 == 0 || sIdx == nTargets - 1) {
                        onProgress?.invoke(doneUnits, totalUnits, "$ym · $sym")
                    }
                }
            }
        } finally {
            getter.clear()
        }

        if (nLegs == 1) {
            val stockRows = ArrayList<BatchStockRow>()
            var aggC = ZerodhaCostBreakdown()
            val monthlyTotals = HashMap<String, Double>()
            val allTradePnls = ArrayList<Double>()

            for (symInfo in targets) {
                val sym = symInfo.symbol
                val tList = tradesBySymLeg[sym]?.get(0).orEmpty()
                if (tList.isEmpty()) continue
                val sm = summarizeSingle(tList, sym, fm, tm, max(1, baseLots * normLegs[0].lotsMult))
                if (sm.totalTrades == 0) continue
                aggC += sm.chargesBreakdown
                for (t in tList) {
                    monthlyTotals[t.month] = (monthlyTotals[t.month] ?: 0.0) + t.netPnl
                    allTradePnls += t.netPnl
                }
                stockRows += BatchStockRow(
                    symbol = sym,
                    group = groupBySym[sym] ?: "F&O Stock",
                    lotSize = sm.lotSize,
                    qty = sm.qty,
                    totalTrades = sm.totalTrades,
                    wins = sm.wins,
                    losses = sm.losses,
                    winRate = sm.winRate,
                    slHits = sm.slHits,
                    totalProfit = sm.totalProfit,
                    totalLoss = sm.totalLoss,
                    grossPnl = sm.grossPnl,
                    totalCharges = sm.totalCharges,
                    netPnl = sm.netPnl,
                    estMargin = sm.estMargin,
                    roiPct = sm.roiPct,
                    singleTrades = tList,
                )
            }
            if (stockRows.isEmpty()) {
                return BacktestResult(isBatch = true, isCombo = false, error = "No valid stock trades found.")
            }
            stockRows.sortByDescending { it.netPnl }
            val nStocks = stockRows.size
            val nPass = stockRows.count { it.netPnl > 0.0 }
            val winStockPnl = round2(stockRows.filter { it.netPnl > 0.0 }.sumOf { it.netPnl })
            val lossStockPnl = round2(stockRows.filter { it.netPnl <= 0.0 }.sumOf { it.netPnl })
            val totTrades = stockRows.sumOf { it.totalTrades }
            val totWins = stockRows.sumOf { it.wins }
            val totSl = stockRows.sumOf { it.slHits }
            val gross = round2(stockRows.sumOf { it.grossPnl })
            val charges = round2(stockRows.sumOf { it.totalCharges })
            val net = round2(stockRows.sumOf { it.netPnl })
            val margin = round2(stockRows.sumOf { it.estMargin })
            val roi = if (margin > 0.0) round2(net / margin * 100.0) else 0.0
            val (totProf, totLoss, pf) = computeProfitLossMetrics(allTradePnls)

            var cum = 0.0; var peak = 0.0; var maxDd = 0.0
            val curve = ArrayList<EquityCurvePoint>(monthlyTotals.size)
            for (ymKey in monthlyTotals.keys.sorted()) {
                val mp = round2(monthlyTotals[ymKey] ?: 0.0)
                cum = round2(cum + mp)
                peak = max(peak, cum)
                maxDd = max(maxDd, peak - cum)
                curve += EquityCurvePoint(
                    date = ymKey, entryDate = ymKey, exitDate = ymKey,
                    month = ymKey, netPnl = mp, cumNetPnl = cum, atmStrike = "$nStocks stocks",
                )
            }
            onProgress?.invoke(totalUnits, totalUnits, "Completed $nStocks stocks")
            return BacktestResult(
                isBatch = true,
                isCombo = false,
                scope = scope,
                scopeLabel = label,
                summary = BacktestSummary(
                    symbol = label, fromMonth = fm, toMonth = tm, lots = baseLots,
                    totalStocks = nStocks, profitableStocks = nPass, losingStocks = nStocks - nPass,
                    stockWinRate = round(nPass.toDouble() / nStocks * 1000.0) / 10.0,
                    winningStocksPnl = winStockPnl, losingStocksPnl = lossStockPnl,
                    totalTrades = totTrades, wins = totWins, losses = totTrades - totWins,
                    winRate = if (totTrades > 0) round(totWins.toDouble() / totTrades * 1000.0) / 10.0 else 0.0,
                    slHits = totSl, grossPnl = gross, totalCharges = charges, netPnl = net,
                    avgNetPnl = round2(net / nStocks), maxDrawdown = round2(maxDd), estMargin = margin,
                    roiPct = roi, totalProfit = totProf, totalLoss = totLoss, profitFactor = pf,
                    chargesBreakdown = aggC, equityCurve = curve,
                ),
                stocks = stockRows,
            )
        }

        // Multi-leg Batch Combo
        val stockRows = ArrayList<BatchStockRow>()
        var aggC = ZerodhaCostBreakdown()
        val monthlyTotals = HashMap<String, Double>()
        val monthlyLegTotals = HashMap<String, DoubleArray>()
        val allCyclePnls = ArrayList<Double>()

        class LegAgg {
            var net = 0.0; var gross = 0.0; var chg = 0.0; var trades = 0; var wins = 0; var losses = 0; var sls = 0; var margin = 0.0
            val pnls = ArrayList<Double>()
        }
        val legAggs = Array(nLegs) { LegAgg() }

        for (symInfo in targets) {
            val sym = symInfo.symbol
            val legLists = tradesBySymLeg[sym] ?: continue
            if (legLists.all { it.isEmpty() }) continue
            val comb = combineSymbolTrades(sym, normLegs, legLists, fm, tm, baseLots)
            if (comb.error != null || comb.comboTrades.isEmpty() || comb.summary == null) continue
            val sm = comb.summary
            val cTrades = comb.comboTrades
            aggC += sm.chargesBreakdown
            for (ct in cTrades) {
                allCyclePnls += ct.netPnl
                monthlyTotals[ct.month] = (monthlyTotals[ct.month] ?: 0.0) + ct.netPnl
                val lt = monthlyLegTotals.getOrPut(ct.month) { DoubleArray(nLegs) }
                for ((li, cell) in ct.legs.withIndex()) {
                    if (cell != null) lt[li] += cell.netPnl
                }
            }
            val legNets = ArrayList<Double>(nLegs)
            for ((li, lsm) in sm.legSummaries.withIndex()) {
                legNets += lsm.netPnl
                val ag = legAggs[li]
                ag.net += lsm.netPnl
                ag.gross += lsm.grossPnl
                ag.chg += lsm.totalCharges
                ag.trades += lsm.totalTrades
                ag.wins += lsm.wins
                ag.losses += lsm.losses
                ag.sls += lsm.slHits
                ag.margin += lsm.estMargin
                for (t in legLists[li]) ag.pnls += t.netPnl
            }

            stockRows += BatchStockRow(
                symbol = sym,
                group = groupBySym[sym] ?: "F&O Stock",
                lotSize = sm.lotSize,
                qty = sm.qty,
                totalTrades = sm.totalTrades,
                wins = sm.wins,
                losses = sm.losses,
                winRate = sm.winRate,
                slHits = sm.slHits,
                totalProfit = sm.totalProfit,
                totalLoss = sm.totalLoss,
                grossPnl = sm.grossPnl,
                totalCharges = sm.totalCharges,
                netPnl = sm.netPnl,
                estMargin = sm.estMargin,
                roiPct = sm.roiPct,
                legNets = legNets,
                comboTrades = cTrades,
            )
        }

        if (stockRows.isEmpty()) {
            return BacktestResult(isBatch = true, isCombo = true, error = "No valid stock trades found.")
        }

        stockRows.sortByDescending { it.netPnl }
        val nStocks = stockRows.size
        val nPass = stockRows.count { it.netPnl > 0.0 }
        val winStockPnl = round2(stockRows.filter { it.netPnl > 0.0 }.sumOf { it.netPnl })
        val lossStockPnl = round2(stockRows.filter { it.netPnl <= 0.0 }.sumOf { it.netPnl })
        val totTrades = stockRows.sumOf { it.totalTrades }
        val totWins = stockRows.sumOf { it.wins }
        val totSl = stockRows.sumOf { it.slHits }
        val gross = round2(stockRows.sumOf { it.grossPnl })
        val charges = round2(stockRows.sumOf { it.totalCharges })
        val net = round2(stockRows.sumOf { it.netPnl })
        val margin = round2(stockRows.sumOf { it.estMargin })
        val roi = if (margin > 0.0) round2(net / margin * 100.0) else 0.0
        val (totProf, totLoss, pf) = computeProfitLossMetrics(allCyclePnls)

        var cum = 0.0; var peak = 0.0; var maxDd = 0.0
        val legCum = DoubleArray(nLegs)
        val curve = ArrayList<EquityCurvePoint>(monthlyTotals.size)
        for (ymKey in monthlyTotals.keys.sorted()) {
            val mp = round2(monthlyTotals[ymKey] ?: 0.0)
            cum = round2(cum + mp)
            peak = max(peak, cum)
            maxDd = max(maxDd, peak - cum)
            val ml = monthlyLegTotals[ymKey] ?: DoubleArray(nLegs)
            for (li in 0 until nLegs) legCum[li] = round2(legCum[li] + ml[li])
            curve += EquityCurvePoint(
                date = ymKey, entryDate = ymKey, exitDate = ymKey, month = ymKey,
                netPnl = mp, cumNetPnl = cum, legCumPnls = legCum.toList(), atmStrike = "$nStocks stocks",
            )
        }

        val legSummaries = normLegs.mapIndexed { li, lg ->
            val ag = legAggs[li]
            val (lProf, lLoss, lPf) = computeProfitLossMetrics(ag.pnls)
            val lm = round2(ag.margin)
            val lNet = round2(ag.net)
            LegSummary(
                legIdx = li, name = lg.name, symbol = lg.symbol, side = lg.side,
                lots = max(1, baseLots * lg.lotsMult), lotSize = 0, lotsMult = lg.lotsMult,
                totalTrades = ag.trades, wins = ag.wins, losses = ag.losses,
                winRate = if (ag.trades > 0) round(ag.wins.toDouble() / ag.trades * 1000.0) / 10.0 else 0.0,
                slHits = ag.sls, grossPnl = round2(ag.gross), totalCharges = round2(ag.chg),
                netPnl = lNet, estMargin = lm, maxDrawdown = 0.0,
                roiPct = if (lm > 0.0) round2(lNet / lm * 100.0) else 0.0,
                totalProfit = lProf, totalLoss = lLoss, profitFactor = lPf,
            )
        }
        onProgress?.invoke(totalUnits, totalUnits, "Combined $nStocks stocks")
        return BacktestResult(
            isBatch = true,
            isCombo = true,
            scope = scope,
            scopeLabel = label,
            summary = BacktestSummary(
                symbol = label, isCrossStock = fixedSyms.isNotEmpty(), fromMonth = fm, toMonth = tm,
                lots = baseLots, legCount = nLegs, totalStocks = nStocks,
                profitableStocks = nPass, losingStocks = nStocks - nPass,
                stockWinRate = round(nPass.toDouble() / nStocks * 1000.0) / 10.0,
                winningStocksPnl = winStockPnl, losingStocksPnl = lossStockPnl,
                totalTrades = totTrades, wins = totWins, losses = totTrades - totWins,
                winRate = if (totTrades > 0) round(totWins.toDouble() / totTrades * 1000.0) / 10.0 else 0.0,
                slHits = totSl, grossPnl = gross, totalCharges = charges, netPnl = net,
                avgNetPnl = round2(net / nStocks), maxDrawdown = round2(maxDd), estMargin = margin,
                roiPct = roi, totalProfit = totProf, totalLoss = totLoss, profitFactor = pf,
                chargesBreakdown = aggC, equityCurve = curve, legSummaries = legSummaries,
            ),
            stocks = stockRows,
        )
    }
}
