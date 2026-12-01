"""Unit and integration tests for NSE Short Straddle Backtester."""

import json
import os
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from app import AppState, make_handler
from backtester import _compute_sl_setup, pick_monthly_expiry, run_batch_straddle_backtest, run_straddle_backtest
from bhavcopy_loader import BhavcopyStore, cache_bhavcopy_file
from cache_store import PersistentCache
from zerodha_charges import calculate_straddle_charges


BHAV_2026 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nse_fo_bhavcopy", "2026")


class TestBhavcopyAndCharges(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = BhavcopyStore(BHAV_2026)

    def test_months_discovered_strictly_from_folder(self) -> None:
        months = [m["key"] for m in self.store.index.months]
        expected_dirs = sorted(
            f"2026-{d}" for d in os.listdir(BHAV_2026)
            if os.path.isdir(os.path.join(BHAV_2026, d)) and os.listdir(os.path.join(BHAV_2026, d))
        )
        self.assertEqual(months, expected_dirs)
        self.assertGreaterEqual(self.store.index.total_files, 38)

        # Verify a subset folder with only 2 months exposes strictly those 2 months
        with tempfile.TemporaryDirectory() as tmpdir:
            for m in ("10", "11"):
                os.symlink(os.path.join(BHAV_2026, m), os.path.join(tmpdir, m))
            sub_store = BhavcopyStore(tmpdir, cache=PersistentCache(os.path.join(tmpdir, "c.sqlite")))
            self.assertEqual([m["key"] for m in sub_store.index.months], ["2026-10", "2026-11"])

    def test_symbols_include_nifty_and_nifty50_stocks(self) -> None:
        syms = {s["symbol"]: s["group"] for s in self.store.index.symbols}
        self.assertEqual(syms.get("NIFTY"), "Index")
        self.assertEqual(syms.get("RELIANCE"), "NIFTY 50")
        self.assertEqual(syms.get("HDFCBANK"), "NIFTY 50")
        self.assertGreater(len(syms), 200)

    def test_monthly_expiry_selection(self) -> None:
        nifty_exps = [
            "2026-10-06", "2026-10-13", "2026-10-19", "2026-10-27",
            "2026-11-03", "2026-11-09", "2026-11-17", "2026-11-23",
            "2026-12-01", "2026-12-29",
        ]
        self.assertEqual(pick_monthly_expiry("2026-10-01", nifty_exps), "2026-10-27")
        self.assertEqual(pick_monthly_expiry("2026-10-27", nifty_exps), "2026-10-27")
        self.assertEqual(pick_monthly_expiry("2026-10-28", nifty_exps), "2026-11-23")
        self.assertEqual(pick_monthly_expiry("2026-11-25", nifty_exps), "2026-12-29")

    def test_sl_setup_x_gt_y_both_directions(self) -> None:
        s1 = _compute_sl_setup(ce_entry=120.0, pe_entry=80.0, sl_mult=0.5)
        self.assertEqual(s1["x_leg"], "CE")
        self.assertEqual(s1["y_leg"], "PE")
        self.assertEqual(s1["x_sl"], 160.0)
        self.assertEqual(s1["y_sl"], 120.0)

        s2 = _compute_sl_setup(ce_entry=60.0, pe_entry=140.0, sl_mult=0.2)
        self.assertEqual(s2["x_leg"], "PE")
        self.assertEqual(s2["y_leg"], "CE")
        self.assertEqual(s2["sl_offset"], 12.0)
        self.assertEqual(s2["x_sl"], 152.0)
        self.assertEqual(s2["y_sl"], 72.0)

    def test_zerodha_charges_math(self) -> None:
        c = calculate_straddle_charges(100.0, 80.0, 90.0, 70.0, qty=65)
        self.assertEqual(c.brokerage, 80.0)
        sell_val = 180.0 * 65
        buy_val = 160.0 * 65
        self.assertAlmostEqual(c.stt, sell_val * 0.0015, places=4)
        self.assertAlmostEqual(c.stamp_duty, buy_val * 0.00003, places=4)
        self.assertGreater(c.total, 80.0)

    def test_backtest_start_of_month_lots_and_sl_modes(self) -> None:
        r1 = run_straddle_backtest(
            self.store, "NIFTY", "2026-10", "2026-11", lots=1, sl_mult=0.5, sl_mode="per_leg"
        )
        r2 = run_straddle_backtest(
            self.store, "NIFTY", "2026-10", "2026-11", lots=2, sl_mult=0.5, sl_mode="per_leg"
        )
        self.assertEqual(r1["summary"]["total_trades"], 2)
        self.assertEqual(r1["trades"][0]["entry_date"], "2026-10-01")
        self.assertEqual(r1["trades"][0]["expiry"], "2026-10-27")
        self.assertEqual(r1["trades"][1]["entry_date"], "2026-11-02")
        self.assertEqual(r1["trades"][1]["expiry"], "2026-11-23")
        self.assertEqual(r1["summary"]["lot_size"], 65)
        self.assertEqual(r2["summary"]["qty"], 130)
        self.assertAlmostEqual(r2["summary"]["gross_pnl"], r1["summary"]["gross_pnl"] * 2, places=1)

        # Single month range
        roct = run_straddle_backtest(
            self.store, "RELIANCE", "2026-10", "2026-10", lots=1, sl_mult=0.2, sl_mode="per_leg"
        )
        self.assertEqual(roct["summary"]["total_trades"], 1)
        self.assertEqual(roct["summary"]["lot_size"], 500)
        self.assertGreater(roct["summary"]["est_margin"], 0)

        # Combined and X-leg-only SL modes
        rc = run_straddle_backtest(
            self.store, "HDFCBANK", "2026-10", "2026-11", lots=1, sl_mult=0.3, sl_mode="combined"
        )
        rx = run_straddle_backtest(
            self.store, "HDFCBANK", "2026-10", "2026-11", lots=1, sl_mult=0.5, sl_mode="x_leg_only"
        )
        self.assertEqual(rc["summary"]["total_trades"], 2)
        self.assertEqual(rx["summary"]["total_trades"], 2)

    def test_custom_entry_day_and_exact_entry_date(self) -> None:
        # Day 12 of each month
        r_day = run_straddle_backtest(
            self.store, "NIFTY", "2026-10", "2026-11", lots=1, sl_mult=0.5, entry_day=12
        )
        self.assertEqual(r_day["summary"]["total_trades"], 2)
        self.assertEqual(r_day["trades"][0]["entry_date"], "2026-10-12")
        self.assertEqual(r_day["trades"][1]["entry_date"], "2026-11-12")

        # Exact date in the middle of October
        r_exact = run_straddle_backtest(
            self.store, "NIFTY", "2026-10", "2026-11", lots=1, sl_mult=0.5, entry_date="2026-10-08"
        )
        self.assertEqual(r_exact["summary"]["total_trades"], 1)
        self.assertEqual(r_exact["trades"][0]["entry_date"], "2026-10-08")
        self.assertEqual(r_exact["trades"][0]["expiry"], "2026-10-27")

    def test_batch_all_stocks_backtest(self) -> None:
        rb = run_batch_straddle_backtest(
            self.store, "nifty50", "2026-10", "2026-11", lots=1, sl_mult=0.5, sl_mode="per_leg"
        )
        self.assertTrue(rb["is_batch"])
        self.assertGreaterEqual(rb["summary"]["total_stocks"], 50)
        self.assertEqual(len(rb["stocks"]), rb["summary"]["total_stocks"])
        self.assertGreater(rb["summary"]["total_charges"], 0)

        rb_all = run_batch_straddle_backtest(
            self.store, "all_stocks", "2026-10", "2026-11", lots=1, sl_mult=0.5, entry_date="2026-10-12"
        )
        self.assertGreater(rb_all["summary"]["total_stocks"], 200)
        self.assertEqual(rb_all["stocks"][0]["trades"][0]["entry_date"], "2026-10-12")

    def test_http_endpoints(self) -> None:
        state = AppState(BHAV_2026)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/meta") as resp:
                meta = json.loads(resp.read().decode("utf-8"))
                self.assertIn("2026-10", [m["key"] for m in meta["months"]])
                self.assertIn("2026-11", [m["key"] for m in meta["months"]])
                self.assertEqual(len(meta["trading_dates"]), meta["total_files"])

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/backtest",
                data=json.dumps({
                    "scope": "nifty50",
                    "from_month": "2026-10",
                    "to_month": "2026-11",
                    "lots": 1,
                    "sl_mult": 0.5,
                    "sl_mode": "per_leg",
                    "entry_day": 5,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(res["is_batch"])
                self.assertGreaterEqual(res["summary"]["total_stocks"], 50)
        finally:
            server.shutdown()
            server.server_close()

    def test_persistent_cache_across_runs_and_download_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "test_cache.sqlite")
            cache = PersistentCache(db_path)

            sample_zip = os.path.join(BHAV_2026, "10", "2026-10-01_fo_bhavcopy.zip")
            self.assertTrue(cache_bhavcopy_file(sample_zip, cache=cache))
            # Second call is a no-op since file is already cached
            self.assertFalse(cache_bhavcopy_file(sample_zip, cache=cache))
            self.assertTrue(cache.is_day_cached(sample_zip))

            # First AppState run -> computes and stores on disk
            s1 = AppState(BHAV_2026, cache_db_path=db_path)
            payload = {
                "scope": "single",
                "symbol": "NIFTY",
                "from_month": "2026-10",
                "to_month": "2026-11",
                "lots": 1,
                "sl_mult": 0.5,
                "sl_mode": "per_leg",
                "entry_day": 1,
            }
            r1 = s1.run_backtest(payload)
            self.assertFalse(r1["cached"])

            # In-memory hit
            r1_mem = s1.run_backtest(payload)
            self.assertTrue(r1_mem["cached"])

            # Fresh AppState instance (simulating process restart) -> hits SQLite disk cache
            s2 = AppState(BHAV_2026, cache_db_path=db_path)
            r2 = s2.run_backtest(payload)
            self.assertTrue(r2["cached"])
            self.assertEqual(r2["summary"]["net_pnl"], r1["summary"]["net_pnl"])


if __name__ == "__main__":
    unittest.main()
