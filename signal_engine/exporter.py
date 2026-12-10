"""Zero-dependency native OOXML (.xlsx) Excel exporter for Flagship Straddle Signal Engine."""

from __future__ import annotations

import io
import zipfile
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape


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
ST_TOTAL_INR = 19
ST_TOTAL_INR_POS = 20
ST_TOTAL_INR_NEG = 21


def _col_letter(col_idx_1based: int) -> str:
    res = []
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res.append(chr(65 + rem))
    return "".join(reversed(res))


def _styles_xml() -> str:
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
    <fill><patternFill patternType="solid"><fgColor rgb="FF0F172A"/></fill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF9FAFB"/></fill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF1F5F9"/></fill></fill>
  </fills>
  <borders count="3">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFE5E7EB"/></left>
      <right style="thin"><color rgb="FFE5E7EB"/></right>
      <top style="thin"><color rgb="FFE5E7EB"/></top>
      <bottom style="thin"><color rgb="FFE5E7EB"/></bottom>
    </border>
    <border>
      <top style="thin"><color rgb="FF0F172A"/></top>
      <bottom style="double"><color rgb="FF0F172A"/></bottom>
    </border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="22">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="4" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="0" fontId="4" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="166" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="166" fontId="0" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="0" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="5" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="5" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="6" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="6" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="165" fontId="0" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="0" fontId="7" fillId="4" borderId="2" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="left" vertical="center"/></xf>
    <xf numFmtId="164" fontId="7" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="5" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
    <xf numFmtId="164" fontId="6" fillId="4" borderId="2" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="right" vertical="center"/></xf>
  </cellXfs>
</styleSheet>"""


class _Sheet:
    def __init__(self, name: str, freeze_row: int = 0):
        self.name = name[:31]
        self.freeze_row = freeze_row
        self.rows: List[Tuple[int, List[Tuple[Any, int]], float]] = []
        self.col_widths: Dict[int, float] = {}

    def add_row(self, cells: List[Tuple[Any, int]], height: float = 19.0) -> None:
        r_idx = len(self.rows) + 1
        self.rows.append((r_idx, cells, height))
        for c_idx, (val, _) in enumerate(cells, start=1):
            if val is not None:
                txt = f"₹{val:,.2f}" if isinstance(val, (int, float)) else str(val)
                self.col_widths[c_idx] = max(self.col_widths.get(c_idx, 10.0), min(46.0, len(txt) + 4.0))

    def to_xml(self) -> str:
        cols_xml = "<cols>" + "".join(
            f'<col min="{i}" max="{i}" width="{self.col_widths[i]:.1f}" customWidth="1"/>'
            for i in sorted(self.col_widths)
        ) + "</cols>" if self.col_widths else ""
        freeze_xml = (
            f'<sheetViews><sheetView workbookViewId="0"><pane ySplit="{self.freeze_row}" '
            f'topLeftCell="A{self.freeze_row + 1}" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
            if self.freeze_row > 0
            else '<sheetViews><sheetView workbookViewId="0"/></sheetViews>'
        )
        rows_xml = []
        for r_idx, cells, height in self.rows:
            c_xml = []
            for c_idx, (val, st) in enumerate(cells, start=1):
                ref = f"{_col_letter(c_idx)}{r_idx}"
                if val is None or val == "":
                    c_xml.append(f'<c r="{ref}" s="{st}"/>')
                elif isinstance(val, bool):
                    c_xml.append(f'<c r="{ref}" s="{st}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>')
                elif isinstance(val, (int, float)):
                    c_xml.append(f'<c r="{ref}" s="{st}"><v>{val}</v></c>')
                else:
                    c_xml.append(f'<c r="{ref}" s="{st}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>')
            rows_xml.append(f'<row r="{r_idx}" ht="{height}" customHeight="1">{"".join(c_xml)}</row>')
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"{freeze_xml}{cols_xml}<sheetData>{''.join(rows_xml)}</sheetData></worksheet>"
        )


def _signed_inr(val: float, alt: bool = False, total: bool = False) -> int:
    if total:
        return ST_TOTAL_INR_POS if val > 0 else (ST_TOTAL_INR_NEG if val < 0 else ST_TOTAL_INR)
    if val > 0:
        return ST_INR_POS_ALT if alt else ST_INR_POS
    if val < 0:
        return ST_INR_NEG_ALT if alt else ST_INR_NEG
    return ST_INR_ALT if alt else ST_INR


def build_signal_excel_workbook(payload: Dict[str, Any]) -> bytes:
    """Export Signal Backtest Summary, Calibration Buckets, and Historic Hit/Miss Log to .xlsx."""
    sm = payload.get("filtered_summary") or payload.get("summary") or {}
    base = payload.get("baseline_summary") or {}
    is_oos = payload.get("is_vs_oos") or {}
    buckets = payload.get("calibration") or []
    trades = payload.get("filtered_trades") or payload.get("trades") or []

    sh1 = _Sheet("Signal Summary")
    sh1.add_row([("Flagship Straddle Signal Engine · Validation Report", ST_TITLE)], height=24)
    sh1.add_row([(
        f"Scope: {payload.get('scope_label', '')} | Strategy: {payload.get('strategy_mode', '')} | "
        f"Exit: {payload.get('exit_mode', '')} | Threshold >= {payload.get('threshold', 0)} | "
        f"{payload.get('from_month', '')} to {payload.get('to_month', '')}",
        ST_SUBTITLE,
    )], height=18)
    sh1.add_row([("", ST_DEFAULT)])
    sh1.add_row([("Signal Filtered vs. Baseline", ST_SECTION), ("Filtered", ST_HDR_NUM), ("Unfiltered Baseline", ST_HDR_NUM)])
    for lbl, fk, bk, is_inr, is_pct in [
        ("Total Trades", "total_trades", "total_trades", False, False),
        ("Wins (Hits)", "wins", "wins", False, False),
        ("Win Rate %", "win_rate", "win_rate", False, True),
        ("Net P&L (After Zerodha)", "net_pnl", "net_pnl", True, False),
        ("Expectancy / Trade", "expectancy", "expectancy", True, False),
        ("Profit Factor", "profit_factor", "profit_factor", False, False),
        ("Max Drawdown", "max_drawdown", "max_drawdown", True, False),
        ("Capital Saved (Filtered Losers)", "capital_saved", "capital_saved", True, False),
    ]:
        fv = sm.get(fk)
        bv = base.get(bk)
        fst = _signed_inr(float(fv or 0)) if is_inr else (ST_PCT if is_pct else ST_INT)
        bst = _signed_inr(float(bv or 0)) if is_inr else (ST_PCT if is_pct else ST_INT)
        sh1.add_row([(lbl, ST_TEXT), (fv if fv is not None else "—", fst), (bv if bv is not None else "—", bst)])

    sh1.add_row([("", ST_DEFAULT)])
    sh1.add_row([("In-Sample (2021–2024) vs Out-of-Sample (2025–2026)", ST_SECTION), ("2021–2024 IS", ST_HDR_NUM), ("2025–2026 OOS", ST_HDR_NUM)])
    ins = is_oos.get("in_sample") or {}
    oos = is_oos.get("out_of_sample") or {}
    for lbl, k, is_inr, is_pct in [
        ("Trades", "total_trades", False, False),
        ("Win Rate %", "win_rate", False, True),
        ("Expectancy / Trade", "expectancy", True, False),
        ("Profit Factor", "profit_factor", False, False),
        ("Net P&L (After Zerodha)", "net_pnl", True, False),
    ]:
        iv = ins.get(k)
        ov = oos.get(k)
        sh1.add_row([
            (lbl, ST_TEXT),
            (iv if iv is not None else "—", _signed_inr(float(iv or 0)) if is_inr else (ST_PCT if is_pct else ST_INT)),
            (ov if ov is not None else "—", _signed_inr(float(ov or 0)) if is_inr else (ST_PCT if is_pct else ST_INT)),
        ])

    sh2 = _Sheet("Score Calibration", freeze_row=2)
    sh2.add_row([("Score Bucket Calibration", ST_TITLE)], height=22)
    sh2.add_row([
        ("Score Bucket", ST_HDR), ("Trades", ST_HDR_NUM), ("Hits", ST_HDR_NUM),
        ("Win Rate %", ST_HDR_NUM), ("Expectancy (₹)", ST_HDR_NUM), ("Profit Factor", ST_HDR_NUM),
        ("Total Net P&L", ST_HDR_NUM),
    ], height=21)
    for i, b in enumerate(buckets):
        alt = i % 2 == 1
        sh2.add_row([
            (b["label"], ST_TEXT_ALT if alt else ST_TEXT),
            (b["trades"], ST_INT_ALT if alt else ST_INT),
            (b["wins"], ST_INT_ALT if alt else ST_INT),
            (b["win_rate"], ST_PCT_ALT if alt else ST_PCT),
            (b["expectancy"], _signed_inr(float(b["expectancy"]), alt)),
            (b["profit_factor"] if b["profit_factor"] is not None else "—", ST_PCT_ALT if alt else ST_PCT),
            (b["net_pnl"], _signed_inr(float(b["net_pnl"]), alt)),
        ])

    sh3 = _Sheet("Hit & Miss Log", freeze_row=2)
    sh3.add_row([(f"Historic Predictions Log ({len(trades)} Trades)", ST_TITLE)], height=22)
    sh3.add_row([
        ("Entry Date", ST_HDR), ("Symbol", ST_HDR), ("Predicted Signal", ST_HDR),
        ("Score", ST_HDR_NUM), ("Strike / Expiry", ST_HDR), ("Entry Debit/Credit", ST_HDR_NUM),
        ("Peak MTM %", ST_HDR_NUM), ("Exit Date", ST_HDR), ("Exit Reason", ST_HDR),
        ("Net P&L (After Zerodha)", ST_HDR_NUM), ("Outcome", ST_HDR),
    ], height=21)
    for i, t in enumerate(trades):
        alt = i % 2 == 1
        t_st = ST_TEXT_ALT if alt else ST_TEXT
        sh3.add_row([
            (t["entry_date"], t_st),
            (t["symbol"], t_st),
            (t["signal_label"], t_st),
            (t["score"], ST_INT_ALT if alt else ST_INT),
            (f"{t['strike']} / {t['expiry']}", t_st),
            (t["entry_value"], ST_INR_ALT if alt else ST_INR),
            (t["peak_mtm_pct"], ST_PCT_ALT if alt else ST_PCT),
            (t["exit_date"], t_st),
            (t["exit_reason"], t_st),
            (t["net_pnl"], _signed_inr(float(t["net_pnl"]), alt)),
            (t["outcome"], t_st),
        ])

    sheets = [sh1, sh2, sh3]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        ov = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        zf.writestr("[Content_Types].xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>{ov}</Types>')
        zf.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        s_tags = "".join(f'<sheet name="{escape(s.name)}" sheetId="{i}" r:id="rId{i}"/>' for i, s in enumerate(sheets, start=1))
        zf.writestr("xl/workbook.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>{s_tags}</sheets></workbook>')
        r_tags = "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1))
        r_tags += f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        zf.writestr("xl/_rels/workbook.xml.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{r_tags}</Relationships>')
        zf.writestr("xl/styles.xml", _styles_xml())
        for i, s in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", s.to_xml())
    return buf.getvalue()
