package com.straddlelab.v31.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.straddlelab.v31.data.EquityCurvePoint
import com.straddlelab.v31.data.LegSummary
import kotlin.math.abs
import kotlin.math.roundToInt

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun EquityCurveChart(
    curve: List<EquityCurvePoint>,
    legSummaries: List<LegSummary>,
    modifier: Modifier = Modifier,
) {
    if (curve.isEmpty()) return

    var selectedIdx by remember(curve) { mutableIntStateOf(curve.lastIndex) }
    val hasMultiLegs = legSummaries.size > 1 && curve.any { it.legCumPnls.isNotEmpty() }
    val lastVal = curve.last().cumNetPnl
    val strokeColor = if (lastVal >= 0.0) LabColors.Green else LabColors.Red
    val fillColor = strokeColor.copy(alpha = 0.11f)

    val allVals = ArrayList<Double>(curve.size * (1 + legSummaries.size) + 1).apply {
        add(0.0)
        for (p in curve) {
            add(p.cumNetPnl)
            if (hasMultiLegs) addAll(p.legCumPnls)
        }
    }
    var minV = allVals.minOrNull() ?: 0.0
    var maxV = allVals.maxOrNull() ?: 0.0
    if (minV == maxV) {
        minV -= 100.0; maxV += 100.0
    }
    val padRange = (maxV - minV) * 0.10
    minV -= padRange
    maxV += padRange

    Column(modifier = modifier.fillMaxWidth()) {
        // Active point summary readout bar (works smoothly on finger drag or tap)
        val activePt = curve[selectedIdx.coerceIn(0, curve.lastIndex)]
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .background(LabColors.SurfaceMuted, RoundedCornerShape(8.dp))
                .border(1.dp, LabColors.Border, RoundedCornerShape(8.dp))
                .padding(horizontal = 10.dp, vertical = 7.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "${activePt.date} · ${activePt.atmStrike}",
                    fontSize = 11.5.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = LabColors.Text,
                )
                Text(
                    text = "Cum: ${Formatters.formatInrCompact(activePt.cumNetPnl, true)}",
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    color = if (activePt.cumNetPnl >= 0) LabColors.Green else LabColors.Red,
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = "Cycle P&L: ${Formatters.formatInr(activePt.netPnl, true)}",
                    fontSize = 11.sp,
                    color = if (activePt.netPnl >= 0) LabColors.Green else LabColors.Red,
                )
                if (hasMultiLegs && activePt.legCumPnls.isNotEmpty()) {
                    Text(
                        text = activePt.legCumPnls.mapIndexed { i, v ->
                            "L${i + 1}:${Formatters.formatInrCompact(v, true)}"
                        }.joinToString(" "),
                        fontSize = 10.5.sp,
                        color = LabColors.TextMuted,
                    )
                }
            }
        }

        Spacer(Modifier.height(10.dp))

        Box(modifier = Modifier.fillMaxWidth()) {
            Canvas(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(185.dp)
                    .pointerInput(curve) {
                        detectTapGestures { pos ->
                            if (curve.size <= 1) {
                                selectedIdx = 0
                            } else {
                                val frac = (pos.x / size.width.toFloat()).coerceIn(0f, 1f)
                                selectedIdx = (frac * (curve.size - 1)).roundToInt().coerceIn(0, curve.lastIndex)
                            }
                        }
                    }
                    .pointerInput(curve) {
                        detectDragGestures { change, _ ->
                            change.consume()
                            if (curve.size > 1) {
                                val frac = (change.position.x / size.width.toFloat()).coerceIn(0f, 1f)
                                selectedIdx = (frac * (curve.size - 1)).roundToInt().coerceIn(0, curve.lastIndex)
                            }
                        }
                    },
            ) {
                val padL = 8.dp.toPx()
                val padR = 8.dp.toPx()
                val padT = 8.dp.toPx()
                val padB = 8.dp.toPx()
                val plotW = (size.width - padL - padR).coerceAtLeast(1f)
                val plotH = (size.height - padT - padB).coerceAtLeast(1f)

                fun xAt(i: Int): Float = if (curve.size == 1) padL + plotW / 2f else padL + (i.toFloat() / (curve.size - 1)) * plotW
                fun yAt(v: Double): Float = padT + (((maxV - v) / (maxV - minV)).toFloat()) * plotH

                // Gridlines
                listOf(maxV, (maxV + minV) / 2.0, minV).forEach { gv ->
                    val gy = yAt(gv)
                    drawLine(
                        color = Color(0xFFE5E7EB),
                        start = Offset(padL, gy),
                        end = Offset(size.width - padR, gy),
                        strokeWidth = 1.dp.toPx(),
                    )
                }

                val zeroY = yAt(0.0).coerceIn(padT, size.height - padB)
                drawLine(
                    color = Color(0xFF94A3B8),
                    start = Offset(padL, zeroY),
                    end = Offset(size.width - padR, zeroY),
                    strokeWidth = 1.dp.toPx(),
                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(8f, 6f)),
                )

                // Area & main curve
                val linePath = Path()
                val areaPath = Path()
                curve.forEachIndexed { idx, p ->
                    val x = xAt(idx)
                    val y = yAt(p.cumNetPnl)
                    if (idx == 0) {
                        linePath.moveTo(x, y)
                        areaPath.moveTo(x, zeroY)
                        areaPath.lineTo(x, y)
                    } else {
                        linePath.lineTo(x, y)
                        areaPath.lineTo(x, y)
                    }
                    if (idx == curve.lastIndex) {
                        areaPath.lineTo(x, zeroY)
                        areaPath.close()
                    }
                }
                if (curve.size > 1) {
                    drawPath(path = areaPath, color = fillColor)
                }

                // Per-leg dashed lines
                if (hasMultiLegs) {
                    legSummaries.forEachIndexed { li, _ ->
                        val legColor = LabColors.LegPalette[li % LabColors.LegPalette.size].copy(alpha = 0.8f)
                        val lp = Path()
                        curve.forEachIndexed { idx, p ->
                            val lv = p.legCumPnls.getOrElse(li) { 0.0 }
                            val x = xAt(idx)
                            val y = yAt(lv)
                            if (idx == 0) lp.moveTo(x, y) else lp.lineTo(x, y)
                        }
                        if (curve.size > 1) {
                            drawPath(
                                path = lp,
                                color = legColor,
                                style = Stroke(
                                    width = 1.6.dp.toPx(),
                                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 6f)),
                                ),
                            )
                        }
                    }
                }

                if (curve.size > 1) {
                    drawPath(
                        path = linePath,
                        color = strokeColor,
                        style = Stroke(width = 2.6.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round),
                    )
                }

                // Dots + selected hairline
                val selIdx = selectedIdx.coerceIn(0, curve.lastIndex)
                val sx = xAt(selIdx)
                val sy = yAt(curve[selIdx].cumNetPnl)
                drawLine(
                    color = LabColors.Accent.copy(alpha = 0.25f),
                    start = Offset(sx, padT),
                    end = Offset(sx, size.height - padB),
                    strokeWidth = 1.dp.toPx(),
                )
                curve.forEachIndexed { idx, p ->
                    val cx = xAt(idx)
                    val cy = yAt(p.cumNetPnl)
                    val r = if (idx == selIdx) 5.dp.toPx() else 2.5.dp.toPx()
                    drawCircle(color = Color.White, radius = r + 1.5.dp.toPx(), center = Offset(cx, cy))
                    drawCircle(color = strokeColor, radius = r, center = Offset(cx, cy))
                }
            }
        }

        // Min / Max / Date labels
        Row(
            modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(curve.first().date, fontSize = 10.5.sp, color = LabColors.TextSoft)
            Text(
                "Range: ${shortScale(minV)} .. ${shortScale(maxV)}",
                fontSize = 10.5.sp,
                color = LabColors.TextSoft,
            )
            Text(curve.last().date, fontSize = 10.5.sp, color = LabColors.TextSoft)
        }

        if (hasMultiLegs) {
            Spacer(Modifier.height(6.dp))
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                LegendChip(color = strokeColor, label = "Combined", bold = true)
                legSummaries.forEachIndexed { li, ls ->
                    val lbl = if (ls.symbol.isNotBlank()) "L${li + 1} (${ls.symbol})" else "L${li + 1}"
                    LegendChip(
                        color = LabColors.LegPalette[li % LabColors.LegPalette.size],
                        label = lbl,
                        bold = false,
                    )
                }
            }
        }
    }
}

@Composable
private fun LegendChip(color: Color, label: String, bold: Boolean) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Box(modifier = Modifier.size(width = 12.dp, height = 3.dp).background(color, RoundedCornerShape(2.dp)))
        Text(
            text = label,
            fontSize = 11.sp,
            fontWeight = if (bold) FontWeight.Bold else FontWeight.Medium,
            color = if (bold) LabColors.Text else LabColors.TextMuted,
        )
    }
}

private fun shortScale(v: Double): String {
    val av = abs(v)
    return when {
        av >= 100_000 -> "₹${String.format(java.util.Locale.US, "%.1f", v / 100_000.0)}L"
        av >= 1_000 -> "₹${String.format(java.util.Locale.US, "%.1f", v / 1_000.0)}k"
        else -> "₹${v.toInt()}"
    }
}
