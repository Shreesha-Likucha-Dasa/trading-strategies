"""Verification suite for V3.1 multi-strategy combiner strictly on 2026 data."""

from __future__ import annotations

import json
import os
import shutil
import threading
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.server import ThreadingHTTPServer

from app_v3_1 import AppStateV3_1, STATIC_DIR, make_handler
from backtester_v3 import run_v3_backtest
from backtester_v3_1 import (
    COMBO_LONG_EXIT7_SHORT7_PRESET,
    V3_1_PRESETS,
    run_v3_1_backtest,
)
from bhavcopy_loader import BhavcopyStore
from cache_store import PersistentCache


def _validate_xlsx(xlsx_bytes: bytes, expected_min_sheets: int = 2) -> list[str]:
    assert len(xlsx_bytes) > 500
    import io
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        bad = zf.testzip()
        assert bad is None, f"corrupt zip member: {bad}"
        names = zf.namelist()
        sheet_names = [n for n in names if n.startswith("xl/worksheets/sheet")]
        assert len(sheet_names) >= expected_min_sheets
        for n in names:
            if n.endswith(".xml") or n.endswith(".rels"):
                ET.fromstring(zf.read(n))
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        return [el.attrib.get("name", "") for el in wb.iter() if el.tag.endswith("}sheet")]


def _verify_refresh_and_full_index() -> None:
    # 1. Verify full 2021-2026 directory indexing sees all 71 months (including complete 2023 & 2024)
    all_db = "/tmp/test_v3_1_full_idx.sqlite"
    if os.path.exists(all_db):
        os.remove(all_db)
    full_store = BhavcopyStore("nse_fo_bhavcopy", cache=PersistentCache(all_db))
    m_keys = [m["key"] for m in full_store.index.months]
    for yr in ("2021", "2022", "2023", "2024", "2025"):
        yr_months = [k for k in m_keys if k.startswith(yr + "-")]
        assert len(yr_months) == 12, f"{yr} incomplete: {yr_months}"
    assert len([k for k in m_keys if k.startswith("2026-")]) >= 11
    print(f"[OK] Full index check: {full_store.index.total_files} files across {len(m_keys)} months (2021-2026 complete)")
    if os.path.exists(all_db):
        os.remove(all_db)

    # 2. Verify AppStateV3_1.get_meta() auto-refreshes when a new year/month zip appears on disk
    tmp_dir = "/tmp/test_v3_1_refresh_bhav"
    tmp_db = "/tmp/test_v3_1_refresh.sqlite"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    os.makedirs(tmp_dir, exist_ok=True)
    shutil.copy("nse_fo_bhavcopy/2023/01/2023-01-02_fo_bhavcopy.zip", os.path.join(tmp_dir, "2023-01-02_fo_bhavcopy.zip"))
    st_r = AppStateV3_1(tmp_dir, cache_db_path=tmp_db)
    assert [m["key"] for m in st_r.get_meta()["months"]] == ["2023-01"]
    shutil.copy("nse_fo_bhavcopy/2024/01/2024-01-01_fo_bhavcopy.zip", os.path.join(tmp_dir, "2024-01-01_fo_bhavcopy.zip"))
    assert [m["key"] for m in st_r.get_meta()["months"]] == ["2023-01", "2024-01"]
    shutil.rmtree(tmp_dir, ignore_errors=True)
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    print("[OK] Dynamic folder refresh picks up newly added 2024 data automatically")

    # 3. Verify UI markup/CSS fixes for brand badge, full stock width & Excel buttons
    html = open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8").read()
    css = open(os.path.join(STATIC_DIR, "styles.css"), encoding="utf-8").read()
    assert 'id="refreshDataBtn"' in html and 'id="exportSingleBtn"' in html and 'id="exportBatchBtn"' in html
    assert "min-width: 54px;" in css and "padding-right: 12px;" in css
    print("[OK] UI fixes verified (brand badge width, unclipped Stock input, Refresh + Excel buttons)")


def main() -> None:
    _verify_refresh_and_full_index()

    db_path = "/tmp/test_v3_1_2026.sqlite"
    if os.path.exists(db_path):
        os.remove(db_path)

    st = AppStateV3_1("nse_fo_bhavcopy/2026", cache_db_path=db_path)
    meta = st.get_meta()
    assert any(p["id"] == "combo_long_exit7_short7" for p in meta["presets"]), "missing combo preset"
    assert len(meta["dates"]) > 0, "dates must be populated"

    # 1. Verify Combo Preset (Day-1 Long No SL Exit 7D + 7-DTE Short 40% PT) on 2026 NIFTY
    res_combo = st.run_backtest({
        "scope": "single",
        "symbol": "NIFTY",
        "from_month": "2026-01",
        "to_month": "2026-11",
        "lots": 1,
        "legs": COMBO_LONG_EXIT7_SHORT7_PRESET["legs"],
    })
    assert "error" not in res_combo, res_combo.get("error")
    s = res_combo["summary"]
    assert res_combo["is_combo"] is True
    assert s["total_trades"] == 11
    assert s["wins"] == 8 and s["losses"] == 3
    assert abs((s["total_profit"] + s["total_loss"]) - s["net_pnl"]) < 0.05
    leg_sum = sum(ls["net_pnl"] for ls in s["leg_summaries"])
    assert abs(leg_sum - s["net_pnl"]) < 0.05, f"leg sum {leg_sum} != net {s['net_pnl']}"
    # Sequential handoff should keep peak concurrent margin below simple sum
    assert s["est_margin"] < s["margin_sum"], "expected concurrent margin < sum for sequential relay"
    print(
        f"[OK] Combo NIFTY 2026: {s['wins']}W/{s['losses']}L ({s['win_rate']}%) | "
        f"Net={s['net_pnl']:.2f} (Profit=+{s['total_profit']:.2f}, Loss={s['total_loss']:.2f}, PF={s['profit_factor']})"
    )

    # 3. Verify 3-leg arbitrary custom combination with independent params & lots_mult
    legs_3 = [
        COMBO_LONG_EXIT7_SHORT7_PRESET["legs"][0],
        {**COMBO_LONG_EXIT7_SHORT7_PRESET["legs"][1], "lots_mult": 2, "profit_target_pct": 35.0},
        {
            "name": "Extra IronFly",
            "side": "short",
            "lots_mult": 1,
            "entry_timing": "day_of_month",
            "entry_day": 1,
            "wing_steps": 1,
            "use_sl": False,
            "profit_target_pct": 20.0,
        },
    ]
    res_3 = st.run_backtest({
        "scope": "single", "symbol": "NIFTY",
        "from_month": "2026-01", "to_month": "2026-11", "lots": 1, "legs": legs_3,
    })
    assert "error" not in res_3 and len(res_3["summary"]["leg_summaries"]) == 3
    s3 = res_3["summary"]
    assert abs(sum(ls["net_pnl"] for ls in s3["leg_summaries"]) - s3["net_pnl"]) < 0.05
    print(f"[OK] 3-Leg Custom NIFTY 2026: Net={s3['net_pnl']:.2f} (Profit=+{s3['total_profit']:.2f}, Loss={s3['total_loss']:.2f})")

    # 2b. Verify Cross-Stock Combo (Leg 1 ICICIBANK + Leg 2 NIFTY), plus batch-bypass when all legs explicit
    legs_cross = [
        {**COMBO_LONG_EXIT7_SHORT7_PRESET["legs"][0], "symbol": "ICICIBANK"},
        {**COMBO_LONG_EXIT7_SHORT7_PRESET["legs"][1], "symbol": "NIFTY"},
    ]
    res_cross = st.run_backtest({
        "scope": "nifty50", "symbol": "ALL NIFTY 50",
        "from_month": "2026-01", "to_month": "2026-11", "lots": 1, "legs": legs_cross,
    })
    assert "error" not in res_cross and res_cross["is_batch"] is False and res_cross["is_combo"] is True
    sc = res_cross["summary"]
    assert sc["is_cross_stock"] is True and sc["symbol"] == "ICICIBANK + NIFTY", sc
    assert sc["leg_summaries"][0]["symbol"] == "ICICIBANK" and sc["leg_summaries"][1]["symbol"] == "NIFTY"
    assert abs(sum(ls["net_pnl"] for ls in sc["leg_summaries"]) - sc["net_pnl"]) < 0.05
    res_icici_l1 = run_v3_1_backtest(st.store, "ICICIBANK", "2026-01", "2026-11", legs=[COMBO_LONG_EXIT7_SHORT7_PRESET["legs"][0]], base_lots=1)
    assert abs(sc["leg_summaries"][0]["net_pnl"] - res_icici_l1["summary"]["net_pnl"]) < 0.05
    assert abs(sc["leg_summaries"][1]["net_pnl"] - s["leg_summaries"][1]["net_pnl"]) < 0.05
    print(
        f"[OK] Cross-Stock Combo ICICIBANK + NIFTY 2026: {sc['wins']}W/{sc['losses']}L | "
        f"Net={sc['net_pnl']:.2f} (L1={sc['leg_summaries'][0]['net_pnl']:.2f}, L2={sc['leg_summaries'][1]['net_pnl']:.2f})"
    )

    # 3. Verify 0 regression on V3 single strategy (long_phoenix_6)
    p6 = dict(next(p for p in V3_1_PRESETS if p["id"] == "long_phoenix_6"))
    res_v3_direct = run_v3_backtest(
        st.store, "NIFTY", "2026-01", "2026-11",
        side=p6["side"], lots=1, sl_mult=p6["sl_mult"], use_sl=p6["use_sl"], sl_mode=p6["sl_mode"],
        entry_timing=p6["entry_timing"], dte_target=p6["dte_target"], entry_day=p6["entry_day"],
        otm_steps=p6["otm_steps"], wing_steps=p6["wing_steps"], profit_target_pct=p6["profit_target_pct"],
        move_to_cost=p6["move_to_cost"], exit_before_dte=p6["exit_before_dte"],
        mfe_lock_trig=p6["mfe_lock_trig"], mfe_lock_floor=p6["mfe_lock_floor"],
        comb_sl_pct=p6["comb_sl_pct"], sl_recovery_rounds=p6["sl_recovery_rounds"],
        rec_r1_otm=p6["rec_r1_otm"], rec_r2_otm=p6["rec_r2_otm"], rec_dte=p6["rec_dte"],
        rec_sl_mult=p6["rec_sl_mult"], rec_r1_pt=p6["rec_r1_pt"], rec_r2_pt=p6["rec_r2_pt"],
        rec_mtc=p6["rec_mtc"], rec_trend_thresh=p6["rec_trend_thresh"],
        rec_r1_cap=p6["rec_r1_cap"], rec_r2_cap=p6["rec_r2_cap"],
    )
    res_v3_1_single = run_v3_1_backtest(st.store, "NIFTY", "2026-01", "2026-11", legs=[p6], base_lots=1)
    assert res_v3_direct["summary"]["net_pnl"] == res_v3_1_single["summary"]["net_pnl"]
    assert "total_profit" in res_v3_1_single["summary"] and "total_loss" in res_v3_1_single["summary"]
    print(f"[OK] V3 Zero-Regression Phoenix-6: Net={res_v3_1_single['summary']['net_pnl']:.2f}")

    # 4. Verify Batch Combo on All NIFTY 50 Stocks (2026 data only)
    res_batch = st.run_backtest({
        "scope": "nifty50",
        "symbol": "ALL NIFTY 50",
        "from_month": "2026-01",
        "to_month": "2026-11",
        "lots": 1,
        "legs": COMBO_LONG_EXIT7_SHORT7_PRESET["legs"],
    })
    assert "error" not in res_batch and res_batch["is_batch"] and res_batch["is_combo"]
    sb = res_batch["summary"]
    assert sb["total_stocks"] > 40
    assert abs((sb["winning_stocks_pnl"] + sb["losing_stocks_pnl"]) - sb["net_pnl"]) < 0.2
    assert abs((sb["total_profit"] + sb["total_loss"]) - sb["net_pnl"]) < 0.5
    print(
        f"[OK] Batch Combo NIFTY50 2026 ({sb['total_stocks']} stocks): Net={sb['net_pnl']:.2f} | "
        f"WinStocks=+{sb['winning_stocks_pnl']:.2f} LossStocks={sb['losing_stocks_pnl']:.2f} | "
        f"Leg1={sb['leg_summaries'][0]['net_pnl']:.2f} Leg2={sb['leg_summaries'][1]['net_pnl']:.2f}"
    )

    # 5. Verify HTTP endpoints & static files via ephemeral ThreadingHTTPServer
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        for path in ["/", "/app.js", "/styles.css", "/api/meta"]:
            with urllib.request.urlopen(base + path, timeout=5) as resp:
                assert resp.status == 200
                body = resp.read()
                if path == "/api/meta":
                    data = json.loads(body.decode("utf-8"))
                    assert len(data["presets"]) == len(V3_1_PRESETS)
        req = urllib.request.Request(
            base + "/api/backtest",
            data=json.dumps({
                "scope": "single", "symbol": "NIFTY",
                "from_month": "2026-01", "to_month": "2026-11", "lots": 1,
                "legs": COMBO_LONG_EXIT7_SHORT7_PRESET["legs"],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["cached"] is True
            assert payload["summary"]["net_pnl"] == s["net_pnl"]

        # Export Excel checks for Single Combo, Cross-Stock Combo, Single Plain, and Batch Combo
        for label, exp_body, exp_sheets in [
            ("Combo Single", {"result": res_combo, "legs": COMBO_LONG_EXIT7_SHORT7_PRESET["legs"]}, ["Dashboard", "Combined Cycle Log", "Leg Trade Details"]),
            ("Cross-Stock Combo", {"result": res_cross, "legs": legs_cross}, ["Dashboard", "Combined Cycle Log", "Leg Trade Details"]),
            ("Plain Single", {"result": res_v3_1_single, "legs": [p6]}, ["Dashboard", "Trade Log"]),
            ("Batch Combo", {"result": res_batch, "legs": COMBO_LONG_EXIT7_SHORT7_PRESET["legs"]}, ["Dashboard", "All Stocks Results", "Stock Monthly Breakdown"]),
        ]:
            ereq = urllib.request.Request(
                base + "/api/export_excel",
                data=json.dumps(exp_body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(ereq, timeout=15) as eresp:
                assert eresp.status == 200
                assert "spreadsheetml.sheet" in eresp.headers.get("Content-Type", "")
                sheets = _validate_xlsx(eresp.read(), expected_min_sheets=len(exp_sheets))
                assert sheets == exp_sheets, f"{label} sheet mismatch: {sheets}"
                print(f"[OK] Excel export verified for {label}: {sheets}")
        print(f"[OK] HTTP server static & API checks passed on ephemeral port {port}")
    finally:
        server.shutdown()
        server.server_close()

    if os.path.exists(db_path):
        os.remove(db_path)
    print("ALL V3.1 TESTS PASSED")


if __name__ == "__main__":
    main()
