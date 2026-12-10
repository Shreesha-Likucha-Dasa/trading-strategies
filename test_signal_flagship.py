"""Unit and integration verification tests for the standalone Flagship Signal Engine."""

from datetime import date
import io
import os
import re
import tempfile
import unittest
import zipfile

import numpy as np
import pandas as pd

from signal_engine import (
    LiveResearchEngine,
    SignalBacktester,
    SignalDataStore,
    build_live_signal_analysis,
    build_signal_excel_workbook,
    evaluate_signal_row,
    score_long_straddle,
    score_short_straddle,
    sync_missing_bhavcopies,
)
from signal_engine.store import compute_causal_signal_features


class TestSignalFlagshipEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.bhav_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nse_fo_bhavcopy")
        cls.cache_db = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), ".cache", "signal_cache.sqlite"
        )
        cls.store = SignalDataStore(cls.bhav_dir, cache_db_path=cls.cache_db)

    def test_zero_lookahead_causality(self) -> None:
        """Features and scores on date T must never change when future dates > T are added or scrambled."""
        panel = self.store.get_panel()
        self.assertFalse(panel.empty, "Expected populated Bhavcopy causal panel")

        raw_cols = [
            "date", "month", "symbol", "is_index", "is_nifty50", "spot", "lot_size",
            "long_exp", "long_cal_dte", "long_td_dte", "long_atm",
            "long_ce_c", "long_pe_c", "long_ce_o", "long_pe_o", "long_strad_pct", "long_iv",
            "short_exp", "short_cal_dte", "short_td_dte", "short_atm",
            "short_ce_c", "short_pe_c", "short_strad_pct", "short_iv",
            "sym_opt_vol",
        ]
        sub = panel[panel["symbol"].isin(["NIFTY", "RELIANCE", "INFY", "TCS"])][raw_cols].copy()
        dates = sorted(sub["date"].unique())
        self.assertGreater(len(dates), 320)
        cutoff = dates[300]

        truncated_feat = compute_causal_signal_features(sub[sub["date"] <= cutoff].copy())
        perturbed = sub.copy()
        future_mask = perturbed["date"] > cutoff
        perturbed.loc[future_mask, "spot"] = perturbed.loc[future_mask, "spot"] * 3.5
        perturbed.loc[future_mask, "long_iv"] = 85.0
        perturbed.loc[future_mask, "sym_opt_vol"] = 999999999.0
        perturbed_feat = compute_causal_signal_features(perturbed)

        t_cut = truncated_feat[truncated_feat["date"] == cutoff].sort_values("symbol").reset_index(drop=True)
        p_cut = perturbed_feat[perturbed_feat["date"] == cutoff].sort_values("symbol").reset_index(drop=True)

        self.assertEqual(list(t_cut["symbol"]), list(p_cut["symbol"]))
        for col in [
            "hv20", "ivp_252", "long_iv_hv20", "implied_move_ratio_15d",
            "atr14_pct_rank120", "bbw_pct_rank120", "rng20_pct_rank120", "er_20d", "liq_pct",
        ]:
            np.testing.assert_allclose(
                t_cut[col].to_numpy(dtype=float),
                p_cut[col].to_numpy(dtype=float),
                rtol=1e-12,
                atol=1e-12,
                err_msg=f"Look-ahead leak detected in feature {col}",
            )

        for rec_t, rec_p in zip(t_cut.to_dict("records"), p_cut.to_dict("records")):
            self.assertEqual(score_long_straddle(rec_t)["score"], score_long_straddle(rec_p)["score"])
            self.assertEqual(score_short_straddle(rec_t)["score"], score_short_straddle(rec_p)["score"])

    def test_long_and_short_vetoes_and_hygiene_caps(self) -> None:
        """Verify F&O ban veto, pre-earnings vega ramp mandate, short earnings veto, and DTE/IMR hygiene caps."""
        ideal_long_row = {
            "symbol": "INFY",
            "date": "2025-10-01",
            "spot": 1500.0,
            "lot_size": 400,
            "long_exp": "2025-10-30",
            "long_cal_dte": 29,
            "long_td_dte": 21,
            "long_atm": 1500.0,
            "long_ce_c": 22.0,
            "long_pe_c": 21.0,
            "long_strad_pct": 2.87,
            "long_iv": 18.0,
            "short_exp": "2025-10-14",
            "short_cal_dte": 13,
            "short_td_dte": 9,
            "short_atm": 1500.0,
            "short_ce_c": 14.0,
            "short_pe_c": 14.0,
            "short_strad_pct": 1.87,
            "short_iv": 18.5,
            "ivp_252": 14.0,
            "long_iv_hv20": 0.80,
            "short_iv_hv20": 0.82,
            "implied_move_ratio_15d": 0.58,
            "bbw_pct_rank120": 10.0,
            "atr14_pct_rank120": 12.0,
            "rng20_pct_rank120": 11.0,
            "er_20d": 0.45,
            "pos_20d": 0.50,
            "abs_ret_10d": 1.5,
            "ret_5d": 0.8,
            "liq_pct": 95.0,
        }

        # Historical ideal long setup should score high (>= 85)
        hist_eval = evaluate_signal_row(ideal_long_row, live_research=None, threshold=78, focus="long")
        self.assertTrue(hist_eval["go_ahead"])
        self.assertGreaterEqual(hist_eval["long"]["score"], 85.0)

        # F&O ban vetoes both sides
        banned_res = {
            "is_banned": True,
            "long_catalyst_pts": 0.0,
            "short_catalyst_pts": 0.0,
            "long_veto": "Hard Veto: INFY is in NSE F&O Ban",
            "short_veto": "Hard Veto: INFY is in NSE F&O Ban",
            "notes": ["NSE F&O Ban"],
            "headlines": [],
        }
        ban_eval = evaluate_signal_row(ideal_long_row, live_research=banned_res, threshold=50, focus="auto")
        self.assertFalse(ban_eval["go_ahead"])
        self.assertLessEqual(ban_eval["long"]["score"], 25.0)
        self.assertLessEqual(ban_eval["short"]["score"], 25.0)

        # Hygiene cap: far DTE > 35 cannot clear threshold
        far_dte = dict(ideal_long_row, long_cal_dte=42)
        self.assertLessEqual(score_long_straddle(far_dte)["score"], 56.0)

        # Hygiene cap: overpriced implied move ratio >= 1.05
        high_imr = dict(ideal_long_row, implied_move_ratio_15d=1.12)
        self.assertLessEqual(score_long_straddle(high_imr)["score"], 55.0)

        # LiveResearchEngine synthetic pre-earnings ramp (9 TD before earnings) vs imminent (1 TD)
        with tempfile.TemporaryDirectory() as tmp:
            eng = LiveResearchEngine(os.path.join(tmp, "res_test.sqlite"))
            eng._cache_put("nse_fo_ban", {"status": "ok", "banned_symbols": []})
            eng._cache_put("nse_event_calendar", {
                "INFY": [{"date": "2025-10-14", "purpose": "Financial Results", "is_earnings": True}],
                "TCS": [{"date": "2025-10-02", "purpose": "Financial Results", "is_earnings": True}],
            })
            infy_res = eng.research_symbol("INFY", "2025-10-01", target_cal_dte=29, fetch_news=False)
            self.assertIsNone(infy_res["long_veto"])
            self.assertIsNotNone(infy_res["exit_mandate"])
            self.assertIn("MANDATORY EXIT: 15:15 BEFORE RESULTS", infy_res["exit_mandate"])
            self.assertIsNotNone(infy_res["short_veto"])

            tcs_res = eng.research_symbol("TCS", "2025-10-01", target_cal_dte=29, fetch_news=False)
            self.assertIsNotNone(tcs_res["long_veto"])
            self.assertIsNotNone(tcs_res["short_veto"])

    def test_backtest_validation_and_excel_export(self) -> None:
        """Verify SignalBacktester runs NIFTY dynamic/expiry backtests cleanly and builds a valid xlsx."""
        bt = SignalBacktester(self.store)
        res_dyn = bt.run_validation(
            scope="single", symbol="NIFTY", from_month="2024-01", to_month="2025-12",
            lots=1, strategy_mode="long", exit_mode="dynamic",
        )
        self.assertNotIn("error", res_dyn)
        self.assertGreater(len(res_dyn["all_trades"]), 20)
        sample = res_dyn["all_trades"][0]
        for key in [
            "entry_date", "symbol", "strategy_side", "score", "strike", "expiry",
            "entry_value", "net_pnl", "charges_total", "exit_reason", "outcome",
        ]:
            self.assertIn(key, sample)

        xlsx_bytes = build_signal_excel_workbook({
            "threshold": 78,
            "scope_label": res_dyn["scope_label"],
            "from_month": res_dyn["from_month"],
            "to_month": res_dyn["to_month"],
            "strategy_mode": res_dyn["strategy_mode"],
            "exit_mode": res_dyn["exit_mode"],
            "trades": res_dyn["all_trades"],
        })
        self.assertGreater(len(xlsx_bytes), 2000)
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("xl/workbook.xml", names)
            self.assertIn("xl/worksheets/sheet1.xml", names)
            self.assertIn("xl/worksheets/sheet2.xml", names)
            self.assertIn("xl/worksheets/sheet3.xml", names)

    def test_live_analysis_offline_safe(self) -> None:
        """Verify live single-symbol analysis succeeds gracefully even with offline/disabled RSS fetches."""
        with tempfile.TemporaryDirectory() as tmp:
            eng = LiveResearchEngine(os.path.join(tmp, "res_live.sqlite"))
            res = build_live_signal_analysis(
                self.store, eng, "NIFTY", strategy_focus="auto", threshold=78, include_news=False
            )
            self.assertNotIn("error", res)
            self.assertIn(res["chosen_side"], ("long", "short"))
            self.assertIn("score", res["long"])
            self.assertIn("score", res["short"])

    def test_static_dom_ids_match(self) -> None:
        """Every static el('id') lookup in static_signal/app.js must exist in static_signal/index.html."""
        root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(root, "static_signal", "index.html"), encoding="utf-8") as fh:
            html = fh.read()
        with open(os.path.join(root, "static_signal", "app.js"), encoding="utf-8") as fh:
            js = fh.read()
        html_ids = set(re.findall(r'id="([^"]+)"', html))
        dynamic_ids = {"btEqTip"}
        missing = sorted({ref for ref in re.findall(r'el\("([^"]+)"\)', js) if ref not in html_ids and ref not in dynamic_ids})
        self.assertEqual(missing, [], f"Missing HTML element IDs referenced in app.js: {missing}")

    def test_bhavcopy_incremental_sync(self) -> None:
        """Verify sync_missing_bhavcopies detects missing weekdays, downloads zips safely, and handles offline."""
        csv_sample = (
            "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,"
            "StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,"
            "SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks\n"
            "2026-11-30,2026-11-30,FO,NSE,IDO,1,,NIFTY,,2026-12-29,2026-12-29,25600,CE,NIFTY26DEC25600CE,210,220,190,205,205,200,25610,205,100000,1000,50000,1000000,100,F1,75,\n"
            "2026-11-30,2026-11-30,FO,NSE,IDO,2,,NIFTY,,2026-12-29,2026-12-29,25600,PE,NIFTY26DEC25600PE,200,215,185,195,195,190,25610,195,100000,1000,50000,1000000,100,F1,75,\n"
        )

        def make_zip(dt_iso: str) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(f"BhavCopy_{dt_iso}.csv", csv_sample.replace("2026-11-30", dt_iso))
            return buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            bhav_dir = os.path.join(tmp, "bhav")
            db_path = os.path.join(tmp, "sig.sqlite")
            seed_dir = os.path.join(bhav_dir, "2026", "11")
            os.makedirs(seed_dir, exist_ok=True)
            with open(os.path.join(seed_dir, "2026-11-27_fo_bhavcopy.zip"), "wb") as f:
                f.write(make_zip("2026-11-27"))

            tmp_store = SignalDataStore(bhav_dir, cache_db_path=db_path)

            # 1) Already up-to-date
            r_up = sync_missing_bhavcopies(tmp_store, end_date=date(2026, 11, 27), polite_delay=False)
            self.assertEqual(r_up["status"], "up_to_date")
            self.assertEqual(r_up["downloaded_dates"], [])

            # 2) Downloads 2026-11-30 & treats 2026-12-01 as missing/holiday
            def mock_dl(d: date):
                if d == date(2026, 11, 30):
                    return ("ok", make_zip("2026-11-30"), "UDiFF")
                return ("missing", None, None)

            r_dl = sync_missing_bhavcopies(
                tmp_store, end_date=date(2026, 12, 1), downloader=mock_dl, polite_delay=False
            )
            self.assertEqual(r_dl["status"], "downloaded")
            self.assertEqual(r_dl["downloaded_dates"], ["2026-11-30"])
            self.assertEqual(r_dl["missing_or_holiday"], ["2026-12-01"])
            self.assertTrue(os.path.isfile(os.path.join(bhav_dir, "2026", "11", "2026-11-30_fo_bhavcopy.zip")))

            # 3) Offline network failure handles gracefully
            r_off = sync_missing_bhavcopies(
                tmp_store,
                end_date=date(2026, 12, 4),
                downloader=lambda d: ("error", None, "Connection timed out"),
                polite_delay=False,
            )
            self.assertEqual(r_off["status"], "offline")
            self.assertIn("2026-11-30", r_off["summary"])


if __name__ == "__main__":
    unittest.main()
