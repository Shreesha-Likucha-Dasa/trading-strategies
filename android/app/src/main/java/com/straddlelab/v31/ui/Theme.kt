package com.straddlelab.v31.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object LabColors {
    val Bg = Color(0xFFF6F7F9)
    val Surface = Color(0xFFFFFFFF)
    val SurfaceMuted = Color(0xFFF1F5F9)
    val Border = Color(0xFFE5E7EB)
    val BorderStrong = Color(0xFFD1D5DB)
    val Text = Color(0xFF111827)
    val TextMuted = Color(0xFF6B7280)
    val TextSoft = Color(0xFF9CA3AF)
    val Accent = Color(0xFF0F172A)
    val Blue = Color(0xFF2563EB)
    val BlueBg = Color(0xFFEFF6FF)
    val Green = Color(0xFF059669)
    val GreenBg = Color(0xFFECFDF5)
    val Red = Color(0xFFDC2626)
    val RedBg = Color(0xFFFEF2F2)
    val Amber = Color(0xFFB45309)
    val AmberBg = Color(0xFFFFFBEB)

    val LegPalette = listOf(
        Color(0xFF2563EB),
        Color(0xFFD97706),
        Color(0xFF7C3AED),
        Color(0xFF0891B2),
        Color(0xFFDB2777),
        Color(0xFF65A30D),
    )
}

private val LightColors = lightColorScheme(
    primary = LabColors.Accent,
    onPrimary = Color.White,
    secondary = LabColors.Blue,
    onSecondary = Color.White,
    background = LabColors.Bg,
    onBackground = LabColors.Text,
    surface = LabColors.Surface,
    onSurface = LabColors.Text,
    surfaceVariant = LabColors.SurfaceMuted,
    onSurfaceVariant = LabColors.TextMuted,
    outline = LabColors.BorderStrong,
    error = LabColors.Red,
)

@Composable
fun StraddleLabTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = LightColors,
        content = content,
    )
}
