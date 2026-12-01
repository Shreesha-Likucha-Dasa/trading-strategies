"""Tests for cloned V2 Strategy Lab (preserving original V1 untouched)."""

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from app_v2 import AppStateV2, make_handler
from backtester_v2 import run_v2_backtest, run_v2_batch_backtest
from bhavcopy_loader import BhavcopyStore


BHAV_2026 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nse_fo_bhavcopy", "2026")


class TestBacktesterV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = BhavcopyStore(BHAV_2026)

    def test_nifty50_dte7_pt40_exceeds_90_percent(self) -> None:
        res = run_v2_batch_backtest(
            self.store, "nifty50", "2026-01", "2026-11",
            lots=1, sl_mult=0.75, use_sl=True, sl_mode="per_leg",
            entry_timing="dte", dte_target=7, otm_steps=0, wing_steps=0,
            profit_target_pct=40.0,
        )
        sm = res["summary"]
        self.assertGreaterEqual(sm["stock_win_rate"], 90.0)
        self.assertGreater(sm["net_pnl"], 1_000_000)

    def test_all_stocks_otm1_strangle_and_day1_ironfly(self) -> None:
        r_strangle = run_v2_batch_backtest(
            self.store, "all_stocks", "2026-01", "2026-11",
            lots=1, sl_mult=0.75, use_sl=True,
            entry_timing="dte", dte_target=7, otm_steps=1,
            profit_target_pct=35.0,
        )
        self.assertGreaterEqual(r_strangle["summary"]["stock_win_rate"], 84.0)

        r_fly = run_v2_batch_backtest(
            self.store, "all_stocks", "2026-01", "2026-11",
            lots=1, sl_mult=0.75, use_sl=False,
            entry_timing="day_of_month", entry_day=1, otm_steps=0, wing_steps=1,
            profit_target_pct=20.0,
        )
        self.assertGreaterEqual(r_fly["summary"]["stock_win_rate"], 84.0)

    def test_single_symbol_ironfly_and_profit_target(self) -> None:
        res_no_iv = run_v2_backtest(
            self.store, "NIFTY", "2026-10", "2026-11",
            lots=1, sl_mult=0.75, use_sl=True,
            entry_timing="dte", dte_target=7, profit_target_pct=40.0,
        )
        self.assertEqual(res_no_iv["summary"]["total_trades"], 2)
        self.assertFalse(res_no_iv["is_batch"])
        self.assertNotIn("iv", res_no_iv["trades"][0])

        res = run_v2_backtest(
            self.store, "NIFTY", "2026-10", "2026-11",
            lots=1, sl_mult=0.75, use_sl=True,
            entry_timing="dte", dte_target=7, profit_target_pct=40.0,
            include_iv_metrics=True,
        )
        self.assertIn("iv", res["trades"][0])
        self.assertIsNotNone(res["trades"][0]["iv"])
        self.assertIsNotNone(res["trades"][0]["hv20"])

    def test_long_straddle_single_and_batch(self) -> None:
        r_long = run_v2_backtest(
            self.store, "NIFTY", "2026-10", "2026-11",
            side="long", lots=1, sl_mult=0.5, use_sl=True, sl_mode="per_leg",
            entry_timing="day_of_month", entry_day=1, profit_target_pct=0.0,
        )
        self.assertEqual(r_long["summary"]["total_trades"], 2)
        self.assertEqual(r_long["summary"]["side"], "long")
        t0 = r_long["trades"][0]
        # For long straddle, capital required is exact debit paid (ce_entry + pe_entry) * qty
        self.assertAlmostEqual(
            t0["est_margin"],
            round((t0["ce_entry"] + t0["pe_entry"]) * t0["qty"], 2),
            places=2,
        )
        self.assertLess(t0["x_sl"], t0["x_entry"])

        r_batch = run_v2_batch_backtest(
            self.store, "nifty50", "2026-01", "2026-11",
            side="long", lots=1, sl_mult=0.5, use_sl=True, sl_mode="per_leg",
            entry_timing="day_of_month", entry_day=1, profit_target_pct=0.0,
            exit_before_dte=4,
        )
        self.assertTrue(r_batch["is_batch"])
        self.assertGreater(r_batch["summary"]["net_pnl"], 0)

    def test_v2_http_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            state = AppStateV2(BHAV_2026, cache_db_path=os.path.join(tmpdir, "v2.sqlite"))
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/meta") as resp:
                    meta = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("presets", meta)

                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/backtest",
                    data=json.dumps({
                        "scope": "nifty50",
                        "from_month": "2026-10",
                        "to_month": "2026-11",
                        "lots": 1,
                        "entry_timing": "dte",
                        "dte_target": 7,
                        "sl_mult": 0.75,
                        "profit_target_pct": 40.0,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(res["is_batch"])
                    self.assertFalse(res["cached"])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
