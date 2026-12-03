"""Zero-dependency native OOXML (.xlsx) Excel exporter for Straddle Strategy Lab V3.1.

Produces clean multi-sheet workbooks with frozen header panes, auto-filters,
INR currency formatting, conditional green/red P&L styling, auto-fitted widths,
and bold TOTAL summary rows using only Python standard library modules.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape


# Style indices in xl/styles.xml
ST_DEFAULT = 0
ST_TITLE = 1
ST_SUBTITLE = 2
ST_SECTION = 3
ST_HDR = 4
ST_HDR_NUM = 5
ST_TEXT = 6
ST_TEXT_ALT = 7
ST_INT = 8
ST_INT_ALT = 9
ST_INR = 10
ST_INR_ALT = 11
ST_INR_POS = 12
ST_INR_POS_ALT = 13
ST_INR_NEG = 14
ST_INR_NEG_ALT = 15
ST_PCT = 16
ST_PCT_ALT = 17
ST_TOTAL_TEXT = 18
ST_TOTAL_INT = 19
ST_TOTAL_INR = 20
ST_TOTAL_INR_POS = 21
ST_TOTAL_INR_NEG = 22
ST_TOTAL_PCT = 23


def _col_letter(col_idx_1based: int) -> str:
    res = []
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res.append(chr(65 + rem))
    return "".join(reversed(res))


def _sanitize_sheet_name(name: str) -> str:
    clean = re.sub(r"[\[\]:*?/\\]", " ", name).strip()
    return (clean or "Sheet")[:31]


def _styles_xml() -> str:
    # numFmtId 164 = INR currency, 165 = percentage with 1 decimal (already scaled 0-100), 166 = integer
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="3">
    <numFmt numFmtId="164" formatCode="&quot;₹&quot;#,##0.00;[Red]-&quot;₹&quot;#,##0.00"/>
    <numFmt numFmtId="165" formatCode="0.0&quot;%&quot;"/>
    <numFmt numFmtId="166" formatCode="#,##0"/>
  </numFmts>
  <fonts count="8">
    <font><sz val="10"/><name val="Calibri"/><color rgb="FF111827"/></font>
    <font><b/><sz val="14"/><name val="Calibri"/><color rgb="FF0F172A"/></font>
    <font><sz val="10"/><name val="Calibri"/><color rgb="FF6B7280"/></font>
    <font><b/><sz val="11"/><name val="Calibri"/><color rgb="FF1E3A8A"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FFFFFFFF"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FF059669"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FFDC2626"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/><color rgb="FF0F172A"/></font>
  </fonts>
  <fills count="5">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF0F172A"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFEFF6FF"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF8FAFC"/></patternFill></fill>
  </fills>
  <borders count="4">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFE5E7EB"/></left>
      <right style="thin"><color rgb="FFE5E7EB"/></right>
      <top style="thin"><color rgb="FFE5E7EB"/></top>
      <bottom style="thin"><color rgb="FFE5E7EB"/></bottom>
    </border>
    <border>
      <left style="thin"><color rgb="FFCBD5E1"/></left>
      <right style="thin"><color rgb="FFCBD5E1"/></right>
      <top style="medium"><color rgb="FF0F172A"/></top>
      <bottom style="double"><color rgb="FF0F172A"/></bottom>
    </border>
    <border>
      <bottom style="thin"><color rgb="FFBFDBFE"/></bottom>
    </border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="24">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>
    <xf numFmtId="0" fontId="3" fillId="3" borderId="3" xfId="0" applyFont="1" applyFill="1" applyBorder="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="4" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="0" fontId="4" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="4" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="166" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="166" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="5" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="5" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="6" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="6" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="7" fillId="4" borderId="2" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="166" fontId="7" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="7" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="5" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="6" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="7" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


class _Sheet:
    """Minimal OOXML worksheet collector tracking column widths and freeze panes."""

    def __init__(self, name: str, freeze_row: int = 0, auto_filter_row: Optional[int] = None, auto_filter_cols: int = 0):
        self.name = _sanitize_sheet_name(name)
        self.rows: List[Tuple[int, List[Tuple[int, Any, int]]]] = []  # (row_idx, [(col_idx, val, style_id)])
        self.col_widths: Dict[int, float] = {}
        self.row_heights: Dict[int, float] = {}
        self.freeze_row = freeze_row
        self.auto_filter_row = auto_filter_row
        self.auto_filter_cols = auto_filter_cols

    def add_row(self, values: List[Tuple[Any, int]], row_idx: Optional[int] = None, height: Optional[float] = None) -> int:
        if row_idx is None:
            row_idx = (self.rows[-1][0] + 1) if self.rows else 1
        cells: List[Tuple[int, Any, int]] = []
        for c_i, (val, style) in enumerate(values, start=1):
            cells.append((c_i, val, style))
            text_len = len(str(val if val is not None else ""))
            if style in (ST_INR, ST_INR_ALT, ST_INR_POS, ST_INR_POS_ALT, ST_INR_NEG, ST_INR_NEG_ALT, ST_TOTAL_INR, ST_TOTAL_INR_POS, ST_TOTAL_INR_NEG):
                text_len = max(text_len + 5, 13)
            elif style in (ST_HDR, ST_HDR_NUM):
                text_len += 3
            self.col_widths[c_i] = min(48.0, max(self.col_widths.get(c_i, 8.0), text_len + 2.5))
        self.rows.append((row_idx, cells))
        if height is not None:
            self.row_heights[row_idx] = height
        return row_idx

    def to_xml(self) -> str:
        sheet_view = '<sheetViews><sheetView workbookViewId="0">'
        if self.freeze_row > 0:
            sheet_view += f'<pane ySplit="{self.freeze_row}" topLeftCell="A{self.freeze_row + 1}" activePane="bottomLeft" state="frozen"/>'
        sheet_view += "</sheetView></sheetViews>"

        cols_xml = ""
        if self.col_widths:
            col_tags = [
                f'<col min="{ci}" max="{ci}" width="{w:.1f}" customWidth="1"/>'
                for ci, w in sorted(self.col_widths.items())
            ]
            cols_xml = f"<cols>{''.join(col_tags)}</cols>"

        rows_xml = []
        for r_idx, cells in self.rows:
            ht = f' ht="{self.row_heights[r_idx]}" customHeight="1"' if r_idx in self.row_heights else ""
            c_xml = []
            for c_idx, val, st in cells:
                ref = f"{_col_letter(c_idx)}{r_idx}"
                if val is None or val == "":
                    c_xml.append(f'<c r="{ref}" s="{st}"/>')
                elif isinstance(val, (int, float)) and not isinstance(val, bool):
                    c_xml.append(f'<c r="{ref}" s="{st}"><v>{val}</v></c>')
                else:
                    txt = escape(str(val))
                    c_xml.append(f'<c r="{ref}" s="{st}" t="inlineStr"><is><t>{txt}</t></is></c>')
            rows_xml.append(f'<row r="{r_idx}"{ht}>{"".join(c_xml)}</row>')

        af_xml = ""
        if self.auto_filter_row and self.auto_filter_cols > 0 and self.rows:
            last_row = self.rows[-1][0]
            end_col = _col_letter(self.auto_filter_cols)
            af_xml = f'<autoFilter ref="A{self.auto_filter_row}:{end_col}{last_row}"/>'

        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"{sheet_view}"
            '<sheetFormatPr defaultRowHeight="19"/>'
            f"{cols_xml}"
            f"<sheetData>{''.join(rows_xml)}</sheetData>"
            f"{af_xml}"
            "</worksheet>"
        )


def _signed_inr_style(val: float, alt: bool, total: bool = False) -> int:
    if total:
        return ST_TOTAL_INR_POS if val > 0 else (ST_TOTAL_INR_NEG if val < 0 else ST_TOTAL_INR)
    if val > 0:
        return ST_INR_POS_ALT if alt else ST_INR_POS
    if val < 0:
        return ST_INR_NEG_ALT if alt else ST_INR_NEG
    return ST_INR_ALT if alt else ST_INR


def _build_xlsx_bytes(sheets: List[_Sheet]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        overrides = [
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        wb_sheets = []
        wb_rels = [
            '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        ]
        for idx, sh in enumerate(sheets, start=1):
            overrides.append(
                f'<Override PartName="/xl/worksheets/sheet{idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            wb_sheets.append(f'<sheet name="{escape(sh.name)}" sheetId="{idx}" r:id="rId{idx}"/>')
            wb_rels.append(
                f'<Relationship Id="rId{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{idx}.xml"/>'
            )
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", sh.to_xml().encode("utf-8"))

        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f"{''.join(overrides)}"
            "</Types>"
        )
        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        )
        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(wb_sheets)}</sheets>"
            "</workbook>"
        )
        wb_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(wb_rels)}"
            "</Relationships>"
        )

        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml.encode("utf-8"))
        zf.writestr("xl/styles.xml", _styles_xml().encode("utf-8"))
    return buf.getvalue()


def _leg_desc(leg: Dict[str, Any], idx: int) -> str:
    side = "Long" if leg.get("side") == "long" else "Short"
    timing = leg.get("entry_timing") or "dte"
    if timing == "dte":
        t_txt = f"{leg.get('dte_target', 7)} DTE"
    elif timing == "exact_date":
        t_txt = str(leg.get("entry_date") or "")
    else:
        t_txt = f"Day {leg.get('entry_day', 1)}"
    sl_txt = f"SL k={leg.get('sl_mult', 0.75)}" if leg.get("use_sl", True) else "No SL"
    pt = float(leg.get("profit_target_pct") or 0)
    pt_txt = f"PT {pt:g}%" if pt > 0 else "No PT"
    ex = int(leg.get("exit_before_dte") or 0)
    ex_txt = f"Exit {ex}-DTE" if ex > 0 else "Hold Expiry"
    ph = int(leg.get("sl_recovery_rounds") or 0)
    ph_txt = f" · Phoenix-{ph}R" if ph > 0 else ""
    return f"{leg.get('name') or f'Leg {idx + 1}'}: {side} · {t_txt} · {leg.get('lots_mult', 1)}× · {sl_txt} · {pt_txt} · {ex_txt}{ph_txt}"


def build_v3_1_excel_workbook(result: Dict[str, Any], legs: Optional[List[Dict[str, Any]]] = None) -> bytes:
    """Build a polished multi-sheet .xlsx workbook from any V3.1 single or batch backtest result."""
    s = result.get("summary") or {}
    is_batch = bool(result.get("is_batch"))
    is_combo = bool(result.get("is_combo"))
    legs_list = legs or []

    # Sheet 1: Dashboard & Strategy Summary
    sh_sum = _Sheet("Dashboard")
    sh_sum.add_row([(f"Straddle Strategy Lab V3.1 — {s.get('symbol', 'Backtest')}", ST_TITLE)], height=26)
    sh_sum.add_row([(f"Period: {s.get('from_month', '')} to {s.get('to_month', '')}  |  Base Lots: {s.get('lots', 1)}", ST_SUBTITLE)], height=18)
    sh_sum.add_row([("", ST_DEFAULT)], height=10)

    if legs_list:
        sh_sum.add_row([("Strategy Configuration", ST_SECTION), ("", ST_SECTION)], height=22)
        for i, lg in enumerate(legs_list):
            sh_sum.add_row([(f"Leg {i + 1}", ST_TEXT), (_leg_desc(lg, i), ST_TEXT)])
        sh_sum.add_row([("", ST_DEFAULT)], height=10)

    sh_sum.add_row([("Performance KPI Summary", ST_SECTION), ("Value", ST_SECTION)], height=22)
    kpis: List[Tuple[str, Any, int]] = [
        ("Net P&L (After Zerodha)", round(float(s.get("net_pnl") or 0), 2), _signed_inr_style(float(s.get("net_pnl") or 0), False, total=True)),
        ("Total Net Profit (Winning Trades/Cycles)", round(float(s.get("total_profit") or 0), 2), ST_INR_POS),
        ("Total Net Loss (Losing Trades/Cycles)", round(float(s.get("total_loss") or 0), 2), ST_INR_NEG),
        ("Gross P&L", round(float(s.get("gross_pnl") or 0), 2), _signed_inr_style(float(s.get("gross_pnl") or 0), False)),
        ("Total Zerodha Charges", round(float(s.get("total_charges") or 0), 2), ST_INR),
        ("Profit Factor", s.get("profit_factor") if s.get("profit_factor") is not None else "∞", ST_TEXT),
        ("Total Trades / Cycles", int(s.get("total_trades") or 0), ST_INT),
        ("Wins", int(s.get("wins") or 0), ST_INT),
        ("Losses", int(s.get("losses") or 0), ST_INT),
        ("Win Rate %", float(s.get("win_rate") or 0), ST_PCT),
        ("SL Hits", int(s.get("sl_hits") or 0), ST_INT),
        ("Max Drawdown", round(float(s.get("max_drawdown") or 0), 2), ST_INR_NEG),
        ("Est. Margin / Capital", round(float(s.get("est_margin") or 0), 2), ST_INR),
        ("ROI %", float(s.get("roi_pct") or 0), ST_PCT),
    ]
    if is_batch:
        kpis.extend([
            ("Total Stocks", int(s.get("total_stocks") or 0), ST_INT),
            ("Profitable Stocks", int(s.get("profitable_stocks") or 0), ST_INT),
            ("Losing Stocks", int(s.get("losing_stocks") or 0), ST_INT),
            ("Winning Stocks Net P&L", round(float(s.get("winning_stocks_pnl") or 0), 2), ST_INR_POS),
            ("Losing Stocks Net P&L", round(float(s.get("losing_stocks_pnl") or 0), 2), ST_INR_NEG),
        ])
    for idx_k, (lbl, val, st_id) in enumerate(kpis):
        sh_sum.add_row([(lbl, ST_TEXT_ALT if idx_k % 2 else ST_TEXT), (val, st_id)])

    # Per-leg comparison table inside Dashboard for Combo mode
    leg_sums = s.get("leg_summaries") or []
    if is_combo and leg_sums:
        sh_sum.add_row([("", ST_DEFAULT)], height=10)
        sh_sum.add_row([("Strategy Leg Comparison", ST_SECTION)] + [("", ST_SECTION)] * 9, height=22)
        sh_sum.add_row([
            ("Strategy Leg", ST_HDR), ("Side", ST_HDR), ("Trades", ST_HDR_NUM), ("Wins", ST_HDR_NUM),
            ("Losses", ST_HDR_NUM), ("Win Rate", ST_HDR_NUM), ("Net Profit", ST_HDR_NUM),
            ("Net Loss", ST_HDR_NUM), ("Net P&L", ST_HDR_NUM), ("ROI %", ST_HDR_NUM),
        ], height=22)
        for li, ls in enumerate(leg_sums):
            alt = li % 2 == 1
            t_st = ST_TEXT_ALT if alt else ST_TEXT
            i_st = ST_INT_ALT if alt else ST_INT
            p_st = ST_PCT_ALT if alt else ST_PCT
            sh_sum.add_row([
                (ls["name"], t_st), (ls["side"].title(), t_st),
                (int(ls["total_trades"]), i_st), (int(ls["wins"]), i_st), (int(ls["losses"]), i_st),
                (float(ls["win_rate"]), p_st),
                (round(float(ls.get("total_profit") or 0), 2), ST_INR_POS_ALT if alt else ST_INR_POS),
                (round(float(ls.get("total_loss") or 0), 2), ST_INR_NEG_ALT if alt else ST_INR_NEG),
                (round(float(ls["net_pnl"]), 2), _signed_inr_style(float(ls["net_pnl"]), alt)),
                (float(ls.get("roi_pct") or 0), p_st),
            ])
        sh_sum.add_row([
            ("Combined Portfolio", ST_TOTAL_TEXT), ("Combined", ST_TOTAL_TEXT),
            (int(s.get("total_trades") or 0), ST_TOTAL_INT), (int(s.get("wins") or 0), ST_TOTAL_INT), (int(s.get("losses") or 0), ST_TOTAL_INT),
            (float(s.get("win_rate") or 0), ST_TOTAL_PCT),
            (round(float(s.get("total_profit") or 0), 2), ST_TOTAL_INR_POS),
            (round(float(s.get("total_loss") or 0), 2), ST_TOTAL_INR_NEG),
            (round(float(s.get("net_pnl") or 0), 2), _signed_inr_style(float(s.get("net_pnl") or 0), False, total=True)),
            (float(s.get("roi_pct") or 0), ST_TOTAL_PCT),
        ], height=22)

    # Zerodha Charges Breakdown
    chg = s.get("charges_breakdown") or {}
    sh_sum.add_row([("", ST_DEFAULT)], height=10)
    sh_sum.add_row([("Zerodha Charges Breakdown", ST_SECTION), ("Amount (₹)", ST_SECTION)], height=22)
    for idx_c, (clbl, ckey) in enumerate([
        ("Brokerage", "brokerage"), ("STT", "stt"), ("NSE Exchange Txn", "exchange_txn"),
        ("IPFT", "ipft"), ("SEBI Charges", "sebi_charges"), ("Stamp Duty", "stamp_duty"), ("GST", "gst"),
    ]):
        sh_sum.add_row([(clbl, ST_TEXT_ALT if idx_c % 2 else ST_TEXT), (round(float(chg.get(ckey) or 0), 2), ST_INR_ALT if idx_c % 2 else ST_INR)])
    sh_sum.add_row([("Total Charges", ST_TOTAL_TEXT), (round(float(chg.get("total") or 0), 2), ST_TOTAL_INR)], height=22)

    sheets: List[_Sheet] = [sh_sum]

    if is_batch:
        sheets.extend(_build_batch_sheets(result, s))
    elif is_combo:
        sheets.extend(_build_combo_single_sheets(result, s))
    else:
        sheets.append(_build_plain_single_sheet(result, s))

    return _build_xlsx_bytes(sheets)


def _build_plain_single_sheet(result: Dict[str, Any], s: Dict[str, Any]) -> _Sheet:
    trades = result.get("trades") or []
    headers = [
        ("Entry Date", ST_HDR), ("Exit Date", ST_HDR), ("Expiry", ST_HDR), ("Strike", ST_HDR),
        ("IV %", ST_HDR_NUM), ("IVP %", ST_HDR_NUM),
        ("CE Entry", ST_HDR_NUM), ("PE Entry", ST_HDR_NUM), ("CE Exit", ST_HDR_NUM), ("PE Exit", ST_HDR_NUM),
        ("SL Leg", ST_HDR), ("SL Trigger", ST_HDR_NUM), ("Gross (₹)", ST_HDR_NUM),
        ("Zerodha (₹)", ST_HDR_NUM), ("Net P&L (₹)", ST_HDR_NUM), ("Margin / Cap (₹)", ST_HDR_NUM), ("Status", ST_HDR),
    ]
    sh = _Sheet("Trade Log", freeze_row=1, auto_filter_row=1, auto_filter_cols=len(headers))
    sh.add_row(headers, height=23)
    for i, t in enumerate(trades):
        alt = i % 2 == 1
        t_st = ST_TEXT_ALT if alt else ST_TEXT
        n_st = ST_INR_ALT if alt else ST_INR
        p_st = ST_PCT_ALT if alt else ST_PCT
        strike_lbl = str(t["atm_strike"]) if t["ce_strike"] == t["pe_strike"] else f"{t['pe_strike']}/{t['ce_strike']}"
        sh.add_row([
            (t["entry_date"], t_st), (t["exit_date"], t_st), (t["expiry"], t_st), (strike_lbl, t_st),
            (float(t["iv"]) if t.get("iv") is not None else None, p_st),
            (float(t["ivp"]) if t.get("ivp") is not None else None, p_st),
            (round(float(t["ce_entry"]), 2), n_st), (round(float(t["pe_entry"]), 2), n_st),
            (round(float(t["ce_exit"]), 2), n_st), (round(float(t["pe_exit"]), 2), n_st),
            (str(t["x_leg"]), t_st), (round(float(t["x_sl"]), 2), n_st),
            (round(float(t["gross_pnl"]), 2), _signed_inr_style(float(t["gross_pnl"]), alt)),
            (round(float(t["charges"]["total"]), 2), n_st),
            (round(float(t["net_pnl"]), 2), _signed_inr_style(float(t["net_pnl"]), alt)),
            (round(float(t["est_margin"]), 2), n_st),
            (str(t["exit_reason"]), t_st),
        ])
    sh.add_row([
        (f"TOTAL ({s.get('total_trades', 0)} trades: {s.get('wins', 0)}W / {s.get('losses', 0)}L)", ST_TOTAL_TEXT),
        (f"Profit: ₹{s.get('total_profit', 0):,.2f}", ST_TOTAL_INR_POS),
        (f"Loss: ₹{s.get('total_loss', 0):,.2f}", ST_TOTAL_INR_NEG),
        ("", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT),
        ("", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT),
        ("", ST_TOTAL_TEXT),
        (round(float(s.get("gross_pnl") or 0), 2), _signed_inr_style(float(s.get("gross_pnl") or 0), False, total=True)),
        (round(float(s.get("total_charges") or 0), 2), ST_TOTAL_INR),
        (round(float(s.get("net_pnl") or 0), 2), _signed_inr_style(float(s.get("net_pnl") or 0), False, total=True)),
        (round(float(s.get("est_margin") or 0), 2), ST_TOTAL_INR),
        (f"{s.get('win_rate', 0)}% WR", ST_TOTAL_TEXT),
    ], height=22)
    return sh


def _build_combo_single_sheets(result: Dict[str, Any], s: Dict[str, Any]) -> List[_Sheet]:
    trades = result.get("trades") or []
    leg_sums = s.get("leg_summaries") or []
    headers = [("Month", ST_HDR), ("Entry -> Exit", ST_HDR), ("Expiry", ST_HDR), ("IV %", ST_HDR_NUM), ("IVP %", ST_HDR_NUM)]
    for i, ls in enumerate(leg_sums):
        headers.append((f"L{i + 1}: {ls['name']}", ST_HDR_NUM))
    headers.extend([
        ("Gross (₹)", ST_HDR_NUM), ("Zerodha (₹)", ST_HDR_NUM), ("Combined Net (₹)", ST_HDR_NUM),
        ("Peak Margin (₹)", ST_HDR_NUM), ("Status", ST_HDR),
    ])
    sh_cyc = _Sheet("Combined Cycle Log", freeze_row=1, auto_filter_row=1, auto_filter_cols=len(headers))
    sh_cyc.add_row(headers, height=23)

    for idx, t in enumerate(trades):
        alt = idx % 2 == 1
        t_st = ST_TEXT_ALT if alt else ST_TEXT
        n_st = ST_INR_ALT if alt else ST_INR
        p_st = ST_PCT_ALT if alt else ST_PCT
        row: List[Tuple[Any, int]] = [
            (t["month"], t_st),
            (f"{t['entry_date']} -> {t['exit_date']}", t_st),
            (t["expiry"], t_st),
            (float(t["iv"]) if t.get("iv") is not None else None, p_st),
            (float(t["ivp"]) if t.get("ivp") is not None else None, p_st),
        ]
        for cell in (t.get("legs") or []):
            if cell is None:
                row.append((None, n_st))
            else:
                row.append((round(float(cell["net_pnl"]), 2), _signed_inr_style(float(cell["net_pnl"]), alt)))
        row.extend([
            (round(float(t["gross_pnl"]), 2), _signed_inr_style(float(t["gross_pnl"]), alt)),
            (round(float(t["charges"]["total"]), 2), n_st),
            (round(float(t["net_pnl"]), 2), _signed_inr_style(float(t["net_pnl"]), alt)),
            (round(float(t["est_margin"]), 2), n_st),
            (str(t["exit_reason"]), t_st),
        ])
        sh_cyc.add_row(row)

    tot_row: List[Tuple[Any, int]] = [
        (f"TOTAL ({s.get('total_trades', 0)} cycles: {s.get('wins', 0)}W / {s.get('losses', 0)}L)", ST_TOTAL_TEXT),
        (round(float(s.get("total_profit") or 0), 2), ST_TOTAL_INR_POS),
        (round(float(s.get("total_loss") or 0), 2), ST_TOTAL_INR_NEG),
        (float(s["avg_iv"]) if s.get("avg_iv") is not None else None, ST_TOTAL_PCT),
        (float(s["avg_ivp"]) if s.get("avg_ivp") is not None else None, ST_TOTAL_PCT),
    ]
    for ls in leg_sums:
        tot_row.append((round(float(ls["net_pnl"]), 2), _signed_inr_style(float(ls["net_pnl"]), False, total=True)))
    tot_row.extend([
        (round(float(s.get("gross_pnl") or 0), 2), _signed_inr_style(float(s.get("gross_pnl") or 0), False, total=True)),
        (round(float(s.get("total_charges") or 0), 2), ST_TOTAL_INR),
        (round(float(s.get("net_pnl") or 0), 2), _signed_inr_style(float(s.get("net_pnl") or 0), False, total=True)),
        (round(float(s.get("est_margin") or 0), 2), ST_TOTAL_INR),
        (f"{s.get('win_rate', 0)}% WR", ST_TOTAL_TEXT),
    ])
    sh_cyc.add_row(tot_row, height=22)

    # Sheet 3: Per-Leg Execution Detail
    d_headers = [
        ("Month", ST_HDR), ("Leg #", ST_HDR), ("Strategy", ST_HDR), ("Side", ST_HDR),
        ("Entry Date", ST_HDR), ("Exit Date", ST_HDR), ("Expiry", ST_HDR), ("Strikes", ST_HDR),
        ("CE Entry/Exit", ST_HDR), ("PE Entry/Exit", ST_HDR),
        ("Gross (₹)", ST_HDR_NUM), ("Charges (₹)", ST_HDR_NUM), ("Net P&L (₹)", ST_HDR_NUM),
        ("Margin (₹)", ST_HDR_NUM), ("Exit Reason", ST_HDR),
    ]
    sh_det = _Sheet("Leg Trade Details", freeze_row=1, auto_filter_row=1, auto_filter_cols=len(d_headers))
    sh_det.add_row(d_headers, height=23)
    d_idx = 0
    for t in trades:
        for li, cell in enumerate(t.get("legs") or []):
            if cell is None:
                continue
            alt = d_idx % 2 == 1
            d_idx += 1
            t_st = ST_TEXT_ALT if alt else ST_TEXT
            n_st = ST_INR_ALT if alt else ST_INR
            sh_det.add_row([
                (t["month"], t_st), (f"L{li + 1}", t_st), (cell["name"], t_st), (cell["side"].title(), t_st),
                (cell["entry_date"], t_st), (cell["exit_date"], t_st), (cell["expiry"], t_st),
                (f"{cell['pe_strike']}/{cell['ce_strike']}", t_st),
                (f"{cell['ce_entry']:.1f} -> {cell['ce_exit']:.1f}", t_st),
                (f"{cell['pe_entry']:.1f} -> {cell['pe_exit']:.1f}", t_st),
                (round(float(cell["gross_pnl"]), 2), _signed_inr_style(float(cell["gross_pnl"]), alt)),
                (round(float(cell["charges_total"]), 2), n_st),
                (round(float(cell["net_pnl"]), 2), _signed_inr_style(float(cell["net_pnl"]), alt)),
                (round(float(cell["est_margin"]), 2), n_st),
                (str(cell["exit_reason"]), t_st),
            ])
    return [sh_cyc, sh_det]


def _build_batch_sheets(result: Dict[str, Any], s: Dict[str, Any]) -> List[_Sheet]:
    stocks = result.get("stocks") or []
    is_combo = bool(result.get("is_combo"))
    leg_sums = s.get("leg_summaries") or []

    headers = [
        ("Stock", ST_HDR), ("Group", ST_HDR), ("Lot Size", ST_HDR_NUM), ("Margin / Cap (₹)", ST_HDR_NUM),
        ("Avg IV %", ST_HDR_NUM), ("Avg IVP %", ST_HDR_NUM),
        ("Trades", ST_HDR_NUM), ("Wins", ST_HDR_NUM), ("Losses", ST_HDR_NUM), ("Win Rate", ST_HDR_NUM),
        ("Net Profit (₹)", ST_HDR_NUM), ("Net Loss (₹)", ST_HDR_NUM),
    ]
    if is_combo:
        for i, ls in enumerate(leg_sums):
            headers.append((f"L{i + 1}: {ls['name']}", ST_HDR_NUM))
    headers.extend([("Gross (₹)", ST_HDR_NUM), ("Zerodha (₹)", ST_HDR_NUM), ("Net P&L (₹)", ST_HDR_NUM), ("ROI %", ST_HDR_NUM)])

    sh_b = _Sheet("All Stocks Results", freeze_row=1, auto_filter_row=1, auto_filter_cols=len(headers))
    sh_b.add_row(headers, height=23)

    for idx, r in enumerate(stocks):
        alt = idx % 2 == 1
        t_st = ST_TEXT_ALT if alt else ST_TEXT
        i_st = ST_INT_ALT if alt else ST_INT
        n_st = ST_INR_ALT if alt else ST_INR
        p_st = ST_PCT_ALT if alt else ST_PCT
        row: List[Tuple[Any, int]] = [
            (r["symbol"], t_st), (r["group"], t_st), (int(r["lot_size"]), i_st),
            (round(float(r["est_margin"]), 2), n_st),
            (float(r["avg_iv"]) if r.get("avg_iv") is not None else None, p_st),
            (float(r["avg_ivp"]) if r.get("avg_ivp") is not None else None, p_st),
            (int(r["total_trades"]), i_st), (int(r["wins"]), i_st), (int(r["losses"]), i_st), (float(r["win_rate"]), p_st),
            (round(float(r.get("total_profit") or 0), 2), ST_INR_POS_ALT if alt else ST_INR_POS),
            (round(float(r.get("total_loss") or 0), 2), ST_INR_NEG_ALT if alt else ST_INR_NEG),
        ]
        if is_combo:
            for val in (r.get("leg_nets") or []):
                row.append((round(float(val), 2), _signed_inr_style(float(val), alt)))
        row.extend([
            (round(float(r["gross_pnl"]), 2), _signed_inr_style(float(r["gross_pnl"]), alt)),
            (round(float(r["total_charges"]), 2), n_st),
            (round(float(r["net_pnl"]), 2), _signed_inr_style(float(r["net_pnl"]), alt)),
            (float(r["roi_pct"]), p_st),
        ])
        sh_b.add_row(row)

    tot_margin = sum(float(r["est_margin"]) for r in stocks)
    tot_trades = sum(int(r["total_trades"]) for r in stocks)
    tot_wins = sum(int(r["wins"]) for r in stocks)
    tot_losses = sum(int(r["losses"]) for r in stocks)
    tot_profit = sum(float(r.get("total_profit") or 0) for r in stocks)
    tot_loss = sum(float(r.get("total_loss") or 0) for r in stocks)
    tot_gross = sum(float(r["gross_pnl"]) for r in stocks)
    tot_chg = sum(float(r["total_charges"]) for r in stocks)
    tot_net = sum(float(r["net_pnl"]) for r in stocks)
    tot_wr = round(tot_wins / tot_trades * 100.0, 1) if tot_trades else 0.0
    tot_roi = round(tot_net / tot_margin * 100.0, 2) if tot_margin > 0 else 0.0

    tot_row: List[Tuple[Any, int]] = [
        (f"TOTAL ({len(stocks)} stocks)", ST_TOTAL_TEXT), ("All Groups", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT),
        (round(tot_margin, 2), ST_TOTAL_INR),
        ("", ST_TOTAL_TEXT), ("", ST_TOTAL_TEXT),
        (tot_trades, ST_TOTAL_INT), (tot_wins, ST_TOTAL_INT), (tot_losses, ST_TOTAL_INT), (tot_wr, ST_TOTAL_PCT),
        (round(tot_profit, 2), ST_TOTAL_INR_POS), (round(tot_loss, 2), ST_TOTAL_INR_NEG),
    ]
    if is_combo:
        for li in range(len(leg_sums)):
            lsum = sum(float((r.get("leg_nets") or [])[li]) for r in stocks if len(r.get("leg_nets") or []) > li)
            tot_row.append((round(lsum, 2), _signed_inr_style(lsum, False, total=True)))
    tot_row.extend([
        (round(tot_gross, 2), _signed_inr_style(tot_gross, False, total=True)),
        (round(tot_chg, 2), ST_TOTAL_INR),
        (round(tot_net, 2), _signed_inr_style(tot_net, False, total=True)),
        (tot_roi, ST_TOTAL_PCT),
    ])
    sh_b.add_row(tot_row, height=22)

    # Sheet 3: Stock Monthly Trades
    m_headers = [
        ("Stock", ST_HDR), ("Month", ST_HDR), ("Entry -> Exit", ST_HDR), ("Expiry", ST_HDR),
        ("Gross (₹)", ST_HDR_NUM), ("Charges (₹)", ST_HDR_NUM), ("Net P&L (₹)", ST_HDR_NUM), ("Status", ST_HDR),
    ]
    if is_combo:
        for i, ls in enumerate(leg_sums):
            m_headers.insert(4 + i, (f"L{i + 1} Net (₹)", ST_HDR_NUM))
    sh_m = _Sheet("Stock Monthly Breakdown", freeze_row=1, auto_filter_row=1, auto_filter_cols=len(m_headers))
    sh_m.add_row(m_headers, height=23)

    m_idx = 0
    for r in stocks:
        for t in (r.get("trades") or []):
            alt = m_idx % 2 == 1
            m_idx += 1
            t_st = ST_TEXT_ALT if alt else ST_TEXT
            n_st = ST_INR_ALT if alt else ST_INR
            mrow: List[Tuple[Any, int]] = [
                (r["symbol"], t_st), (t["month"], t_st),
                (f"{t['entry_date']} -> {t['exit_date']}", t_st), (t["expiry"], t_st),
            ]
            if is_combo:
                for c in (t.get("legs") or []):
                    if c is None:
                        mrow.append((None, n_st))
                    else:
                        mrow.append((round(float(c["net_pnl"]), 2), _signed_inr_style(float(c["net_pnl"]), alt)))
            mrow.extend([
                (round(float(t["gross_pnl"]), 2), _signed_inr_style(float(t["gross_pnl"]), alt)),
                (round(float(t["charges"]["total"]), 2), n_st),
                (round(float(t["net_pnl"]), 2), _signed_inr_style(float(t["net_pnl"]), alt)),
                (str(t["exit_reason"]), t_st),
            ])
            sh_m.add_row(mrow)

    return [sh_b, sh_m]
