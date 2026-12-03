"""Tests for V3 Strategy Lab (Phoenix Long Recovery on top of V2) & All-Weather Server."""

import json
import os
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from app_all_weather import AppStateV3 as AppStateAllWeather, make_handler as make_aw_handler
from app_v3 import AppStateV3, make_handler
from backtester_v3 import STRATEGY_PRESETS, run_v3_backtest, run_v3_batch_backtest
from bhavcopy_loader import BhavcopyStore


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BHAV_ALL = os.path.join(BASE_DIR, "nse_fo_bhavcopy")
BHAV_2026 = os.path.join(BHAV_ALL, "2026")


class TestBacktesterV3(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store_all = BhavcopyStore(BHAV_ALL)
        cls.store_2026 = BhavcopyStore(BHAV_2026)

    def test_v2_compatibility_preserved(self) -> None:
        r_short = run_v3_backtest(
            self.store_2026, "NIFTY", "2026-10", "2026-11",
            side="short", lots=1, sl_mult=0.75, use_sl=True,
            entry_timing="dte", dte_target=7, profit_target_pct=40.0,
        )
        self.assertEqual(r_short["summary"]["total_trades"], 2)
        self.assertGreater(r_short["summary"]["net_pnl"], 0)

    def test_phoenix6_exceeds_95_pct_on_indices_2025_2026(self) -> None:
        preset = next(p for p in STRATEGY_PRESETS if p["id"] == "long_phoenix_6")
        kw = {k: v for k, v in preset.items() if k not in ("id", "label")}

        r_nf = run_v3_backtest(self.store_all, "NIFTY", "2025-01", "2026-11", **kw)
        s_nf = r_nf["summary"]
        self.assertGreaterEqual(s_nf["win_rate"], 95.0)
        self.assertGreater(s_nf["net_pnl"], 500_000)

        r_bn = run_v3_backtest(self.store_all, "BANKNIFTY", "2025-01", "2026-11", **kw)
        s_bn = r_bn["summary"]
        self.assertGreaterEqual(s_bn["win_rate"], 95.0)
        self.assertGreater(s_bn["net_pnl"], 800_000)

    def test_same_month_shield_and_nifty50_batch(self) -> None:
        r_sm = run_v3_backtest(
            self.store_all, "NIFTY", "2025-01", "2026-11",
            side="long", lots=1, sl_mult=0.5, use_sl=True, sl_mode="per_leg",
            entry_timing="day_of_month", entry_day=1, profit_target_pct=0.0,
            mfe_lock_trig=45.0, mfe_lock_floor=2.0, sl_recovery_rounds=1,
            rec_trend_thresh=2.5, rec_r1_cap=3,
        )
        self.assertGreater(r_sm["summary"]["win_rate"], 60.0)
        self.assertGreater(r_sm["summary"]["net_pnl"], 400_000)

        r_batch = run_v3_batch_backtest(
            self.store_2026, "nifty50", "2026-01", "2026-11",
            side="long", lots=1, sl_mult=0.5, use_sl=True, sl_mode="per_leg",
            entry_timing="day_of_month", entry_day=1, profit_target_pct=0.0,
            mfe_lock_trig=45.0, mfe_lock_floor=2.0, sl_recovery_rounds=6,
            rec_trend_thresh=3.0, rec_r1_cap=3, rec_r2_cap=4,
        )
        self.assertTrue(r_batch["is_batch"])
        self.assertGreater(r_batch["summary"]["win_rate"], 75.0)
        self.assertGreater(r_batch["summary"]["net_pnl"], 3_000_000)

    def test_v3_and_all_weather_http_servers(self) -> None:
        # Reuse warmed cache DB path to keep HTTP integration test brisk
        state = AppStateV3(BHAV_2026, cache_db_path=self.store_2026.cache.db_path)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("Straddle Strategy Lab V3", html)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/meta") as resp:
                meta = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(any(p["id"] == "long_phoenix_6" for p in meta["presets"]))
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/backtest",
                data=json.dumps({
                    "scope": "single",
                    "symbol": "NIFTY",
                    "side": "long",
                    "from_month": "2026-01",
                    "to_month": "2026-11",
                    "lots": 1,
                    "entry_timing": "day_of_month",
                    "entry_day": 1,
                    "sl_mult": 0.5,
                    "use_sl": True,
                    "profit_target_pct": 0.0,
                    "mfe_lock_trig": 45.0,
                    "mfe_lock_floor": 2.0,
                    "sl_recovery_rounds": 6,
                    "rec_trend_thresh": 2.5,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                res = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(res["summary"]["total_trades"], 11)
                self.assertEqual(res["summary"]["win_rate"], 100.0)
        finally:
            server.shutdown()
            server.server_close()

        # Renamed All-Weather server
        aw_state = AppStateAllWeather(BHAV_2026, cache_db_path=self.store_2026.cache.db_path)
        aw_server = ThreadingHTTPServer(("127.0.0.1", 0), make_aw_handler(aw_state))
        aw_port = aw_server.server_address[1]
        threading.Thread(target=aw_server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{aw_port}/api/meta") as resp:
                aw_meta = json.loads(resp.read().decode("utf-8"))
                self.assertIn("presets", aw_meta)
        finally:
            aw_server.shutdown()
            aw_server.server_close()


if __name__ == "__main__":
    unittest.main()
