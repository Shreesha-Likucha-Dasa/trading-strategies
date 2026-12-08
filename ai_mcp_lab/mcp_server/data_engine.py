"""DuckDB Point-in-Time Market Data & Simulation Clock Engine.

All queries strictly respect `self.sim_time` (`timestamp <= sim_time`), preventing
any future lookahead leakage during historical AI backtesting.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import duckdb

from ai_mcp_lab.mcp_server.news_provider import NewsProvider
from ai_mcp_lab.mcp_server.option_analytics import (
    bs_price_and_greeks,
    compute_max_pain,
    compute_technicals,
    implied_volatility,
    safe_eval_quant,
)


DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "nifty_1m_data" / "data"
DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[1] / ".cache"


def _ensure_ist_iso(ts: str) -> str:
    s = ts.strip()
    if "T" not in s and " " in s:
        s = s.replace(" ", "T", 1)
    if "+" not in s and "Z" not in s:
        s += "+05:30"
    return s


class ReplayDataStore:
    """Thread-safe DuckDB data store gated by a point-in-time simulation clock."""

    def __init__(
        self,
        data_dir: Path = DEFAULT_DATA_DIR,
        cache_dir: Path = DEFAULT_CACHE_DIR,
    ):
        self.data_dir = Path(data_dir)
        self.spot_parquet = self.data_dir / "index" / "NIFTY.parquet"
        self.options_dir = self.data_dir / "options" / "NIFTY"
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.news_provider = NewsProvider(self.cache_dir / "news_cache.sqlite")
        self._lock = threading.RLock()
        self._conn = duckdb.connect(database=":memory:")
        self._conn.execute("SET TimeZone='Asia/Kolkata'")

        self.sim_time_iso: str = "2024-06-04T09:30:00+05:30"
        self.include_web_news: bool = True

        self._expiry_files: dict[str, Path] = {}
        self._sorted_expiries: list[str] = []
        self._refresh_expiries()

    def _refresh_expiries(self) -> None:
        if not self.options_dir.exists():
            self._expiry_files = {}
            self._sorted_expiries = []
            return
        files = sorted(self.options_dir.glob("*.parquet"))
        self._expiry_files = {p.stem: p for p in files}
        self._sorted_expiries = sorted(self._expiry_files.keys())

    def set_sim_time(self, timestamp_iso: str) -> dict[str, Any]:
        with self._lock:
            self.sim_time_iso = _ensure_ist_iso(timestamp_iso)
            return {"sim_time": self.sim_time_iso}

    def get_data_summary(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT
                    MIN(trading_day) AS min_day,
                    MAX(trading_day) AS max_day,
                    COUNT(DISTINCT trading_day) AS trading_days,
                    COUNT(*) AS total_rows
                FROM read_parquet('{self.spot_parquet.as_posix()}')
                WHERE strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                """
            ).fetchone()
            return {
                "symbol": "NIFTY",
                "data_dir": str(self.data_dir),
                "min_date": row[0],
                "max_date": row[1],
                "trading_days": int(row[2] or 0),
                "spot_bars": int(row[3] or 0),
                "expiry_files": len(self._sorted_expiries),
                "sim_time": self.sim_time_iso,
            }

    def get_trading_days(self, start_date: str, end_date: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT DISTINCT trading_day
                FROM read_parquet('{self.spot_parquet.as_posix()}')
                WHERE trading_day >= ? AND trading_day <= ?
                  AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                ORDER BY trading_day
                """,
                [start_date, end_date],
            ).fetchall()
            return [r[0] for r in rows]

    def _nearest_expiry(self, sim_date: str) -> Optional[str]:
        for exp in self._sorted_expiries:
            if exp >= sim_date:
                return exp
        return None

    def get_market_status(self, symbol: str = "NIFTY") -> dict[str, Any]:
        with self._lock:
            ts_str = self.sim_time_iso
            sim_dt = datetime.fromisoformat(ts_str)
            sim_date = sim_dt.date().isoformat()

            today_row = self._conn.execute(
                f"""
                SELECT
                    FIRST(open ORDER BY timestamp) AS day_open,
                    MAX(high) AS day_high,
                    MIN(low) AS day_low,
                    LAST(close ORDER BY timestamp) AS spot_ltp,
                    LAST(strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%Y-%m-%dT%H:%M:%S+05:30') ORDER BY timestamp) AS bar_ts
                FROM read_parquet('{self.spot_parquet.as_posix()}')
                WHERE trading_day = ?
                  AND timestamp <= CAST(? AS TIMESTAMPTZ)
                  AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                """,
                [sim_date, ts_str],
            ).fetchone()

            prev_row = self._conn.execute(
                f"""
                SELECT LAST(close ORDER BY timestamp) AS prev_close
                FROM read_parquet('{self.spot_parquet.as_posix()}')
                WHERE trading_day = (
                    SELECT MAX(trading_day)
                    FROM read_parquet('{self.spot_parquet.as_posix()}')
                    WHERE trading_day < ?
                      AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                )
                  AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                """,
                [sim_date],
            ).fetchone()

            spot_ltp = float(today_row[3]) if today_row and today_row[3] is not None else 0.0
            day_open = float(today_row[0]) if today_row and today_row[0] is not None else spot_ltp
            day_high = float(today_row[1]) if today_row and today_row[1] is not None else spot_ltp
            day_low = float(today_row[2]) if today_row and today_row[2] is not None else spot_ltp
            prev_close = float(prev_row[0]) if prev_row and prev_row[0] is not None else None
            chg_pct = (
                round(((spot_ltp - prev_close) / prev_close) * 100.0, 2)
                if prev_close and spot_ltp
                else None
            )

            nearest_exp = self._nearest_expiry(sim_date)
            dte_days = None
            if nearest_exp:
                dte_days = (datetime.strptime(nearest_exp, "%Y-%m-%d").date() - sim_dt.date()).days

            hm = sim_dt.strftime("%H:%M")
            is_open = ("09:15" <= hm <= "15:29") and (spot_ltp > 0)

            return {
                "symbol": symbol,
                "as_of": today_row[4] if today_row and today_row[4] else ts_str,
                "sim_clock": ts_str,
                "mode": "historical_replay",
                "is_market_open": is_open,
                "spot_ltp": round(spot_ltp, 2),
                "day_open": round(day_open, 2),
                "day_high": round(day_high, 2),
                "day_low": round(day_low, 2),
                "prev_close": round(prev_close, 2) if prev_close is not None else None,
                "day_change_pct": chg_pct,
                "nearest_expiry": nearest_exp,
                "dte_days": dte_days,
            }

    def get_spot_candles(
        self,
        symbol: str = "NIFTY",
        interval: str = "5m",
        lookback: int = 50,
    ) -> dict[str, Any]:
        with self._lock:
            ts_str = self.sim_time_iso
            sim_dt = datetime.fromisoformat(ts_str)
            # Pull enough calendar days so 50+ bars are always present
            days_back = 120 if interval == "1d" else 10
            min_day = (sim_dt.date() - timedelta(days=days_back)).isoformat()
            max_day = sim_dt.date().isoformat()

            raw = self._conn.execute(
                f"""
                SELECT
                    strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%Y-%m-%dT%H:%M:%S+05:30') AS ts,
                    open, high, low, close, volume, trading_day
                FROM read_parquet('{self.spot_parquet.as_posix()}')
                WHERE trading_day >= ? AND trading_day <= ?
                  AND timestamp <= CAST(? AS TIMESTAMPTZ)
                  AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                ORDER BY timestamp
                """,
                [min_day, max_day, ts_str],
            ).fetchall()

            bars_1m = [
                {
                    "timestamp": r[0],
                    "open": round(float(r[1]), 2),
                    "high": round(float(r[2]), 2),
                    "low": round(float(r[3]), 2),
                    "close": round(float(r[4]), 2),
                    "volume": int(r[5] or 0),
                    "trading_day": r[6],
                }
                for r in raw
            ]

            if interval == "1m":
                out = bars_1m[-lookback:]
            elif interval in ("5m", "15m"):
                step = 5 if interval == "5m" else 15
                out = _resample_bars(bars_1m, step)[-lookback:]
            elif interval == "1d":
                out = _resample_daily(bars_1m)[-lookback:]
            else:
                out = bars_1m[-lookback:]

            # Strip internal trading_day field for clean MCP JSON
            clean = [
                {k: v for k, v in b.items() if k != "trading_day"}
                for b in out
            ]
            return {
                "symbol": symbol,
                "interval": interval,
                "as_of": ts_str,
                "count": len(clean),
                "candles": clean,
            }

    def get_technical_indicators(self, symbol: str = "NIFTY") -> dict[str, Any]:
        with self._lock:
            ts_str = self.sim_time_iso
            sim_dt = datetime.fromisoformat(ts_str)
            sim_date = sim_dt.date().isoformat()
            min_day = (sim_dt.date() - timedelta(days=6)).isoformat()

            raw = self._conn.execute(
                f"""
                SELECT
                    strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%Y-%m-%dT%H:%M:%S+05:30') AS ts,
                    open, high, low, close, volume, trading_day
                FROM read_parquet('{self.spot_parquet.as_posix()}')
                WHERE trading_day >= ? AND trading_day <= ?
                  AND timestamp <= CAST(? AS TIMESTAMPTZ)
                  AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                ORDER BY timestamp
                """,
                [min_day, sim_date, ts_str],
            ).fetchall()

            bars = [
                {
                    "timestamp": r[0],
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "volume": int(r[5] or 0),
                    "trading_day": r[6],
                }
                for r in raw
            ]
            intraday = [b for b in bars if b["trading_day"] == sim_date]
            tech = compute_technicals(bars[-375:], intraday)
            tech["symbol"] = symbol
            return tech

    def get_option_chain(
        self,
        symbol: str = "NIFTY",
        strike_window: int = 6,
        expiry: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._lock:
            ts_str = self.sim_time_iso
            sim_dt = datetime.fromisoformat(ts_str)
            sim_date = sim_dt.date().isoformat()
            target_expiry = expiry or self._nearest_expiry(sim_date)
            if not target_expiry or target_expiry not in self._expiry_files:
                return {"error": f"No option chain available for expiry {target_expiry} on {sim_date}"}

            status = self.get_market_status(symbol)
            spot = status["spot_ltp"]
            if spot <= 0:
                return {"error": f"No spot quote available up to {ts_str}"}

            atm_strike = round(spot / 50.0) * 50.0
            min_strike = atm_strike - strike_window * 50.0
            max_strike = atm_strike + strike_window * 50.0

            opt_path = self._expiry_files[target_expiry].as_posix()

            # Latest snapshot <= sim_time for each strike & option_type on sim_date
            rows = self._conn.execute(
                f"""
                WITH filtered AS (
                    SELECT
                        strike,
                        option_type,
                        close,
                        open_interest,
                        volume,
                        timestamp
                    FROM read_parquet('{opt_path}')
                    WHERE trading_day = ?
                      AND timestamp <= CAST(? AS TIMESTAMPTZ)
                      AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                ),
                latest AS (
                    SELECT
                        strike,
                        option_type,
                        LAST(close ORDER BY timestamp) AS ltp,
                        LAST(open_interest ORDER BY timestamp) AS oi,
                        FIRST(open_interest ORDER BY timestamp) AS open_oi,
                        SUM(volume) AS cum_vol
                    FROM filtered
                    GROUP BY strike, option_type
                )
                SELECT
                    strike,
                    option_type,
                    ltp,
                    oi,
                    oi - open_oi AS oi_chg,
                    cum_vol
                FROM latest
                ORDER BY strike, option_type
                """,
                [sim_date, ts_str],
            ).fetchall()

            exp_dt = datetime.strptime(target_expiry, "%Y-%m-%d").replace(
                hour=15, minute=30, tzinfo=sim_dt.tzinfo
            )
            t_years = max((exp_dt - sim_dt).total_seconds() / (365.0 * 86400.0), 1.0 / (365.0 * 24.0))

            by_strike: dict[float, dict[str, Any]] = {}
            total_ce_oi = 0
            total_pe_oi = 0
            total_ce_vol = 0
            total_pe_vol = 0

            for strike_val, opt_type, ltp, oi, oi_chg, cum_vol in rows:
                k = float(strike_val)
                ltp_f = round(float(ltp), 2) if ltp is not None else 0.0
                oi_i = int(oi or 0)
                oi_chg_i = int(oi_chg or 0)
                vol_i = int(cum_vol or 0)

                if opt_type == "CE":
                    total_ce_oi += oi_i
                    total_ce_vol += vol_i
                else:
                    total_pe_oi += oi_i
                    total_pe_vol += vol_i

                if min_strike <= k <= max_strike:
                    entry = by_strike.setdefault(k, {"strike": k})
                    iv = implied_volatility(ltp_f, spot, k, t_years, opt_type)
                    greeks = bs_price_and_greeks(spot, k, t_years, iv or 0.16, opt_type)
                    prefix = "ce" if opt_type == "CE" else "pe"
                    entry[f"{prefix}_ltp"] = ltp_f
                    entry[f"{prefix}_oi"] = oi_i
                    entry[f"{prefix}_oi_chg"] = oi_chg_i
                    entry[f"{prefix}_vol"] = vol_i
                    entry[f"{prefix}_iv"] = round(iv * 100.0, 2) if iv is not None else None
                    entry[f"{prefix}_delta"] = greeks["delta"]
                    entry[f"{prefix}_theta"] = greeks["theta"]

            # Compute Max Pain across all available strikes in that expiry slice
            all_strike_oi: dict[float, dict[str, int]] = {}
            for strike_val, opt_type, _, oi, _, _ in rows:
                k = float(strike_val)
                s_entry = all_strike_oi.setdefault(k, {"strike": k, "ce_oi": 0, "pe_oi": 0})
                if opt_type == "CE":
                    s_entry["ce_oi"] = int(oi or 0)
                else:
                    s_entry["pe_oi"] = int(oi or 0)

            max_pain = compute_max_pain(list(all_strike_oi.values()))
            strikes_list = [by_strike[k] for k in sorted(by_strike.keys())]
            atm_row = by_strike.get(atm_strike, {})
            atm_ivs = [v for v in (atm_row.get("ce_iv"), atm_row.get("pe_iv")) if v is not None]
            atm_iv = round(sum(atm_ivs) / len(atm_ivs), 2) if atm_ivs else None

            pcr_oi = round(total_pe_oi / total_ce_oi, 3) if total_ce_oi > 0 else None
            pcr_vol = round(total_pe_vol / total_ce_vol, 3) if total_ce_vol > 0 else None

            return {
                "symbol": symbol,
                "expiry": target_expiry,
                "as_of": ts_str,
                "spot_ltp": spot,
                "atm_strike": atm_strike,
                "atm_iv": atm_iv,
                "pcr_oi": pcr_oi,
                "pcr_vol": pcr_vol,
                "max_pain": max_pain,
                "total_ce_oi": total_ce_oi,
                "total_pe_oi": total_pe_oi,
                "strikes": strikes_list,
            }

    def get_news_and_events(
        self,
        query: str = "NIFTY 50 India stock market",
    ) -> dict[str, Any]:
        with self._lock:
            sim_date = datetime.fromisoformat(self.sim_time_iso).date().isoformat()
            nearest_exp = self._nearest_expiry(sim_date)
            return self.news_provider.get_news_and_events(
                as_of_iso=self.sim_time_iso,
                query=query,
                include_web_news=self.include_web_news,
                nearest_expiry=nearest_exp,
            )

    def run_quant_calc(
        self,
        expression: str,
        variables: Optional[dict[str, float]] = None,
    ) -> dict[str, Any]:
        return safe_eval_quant(expression, variables)

    # ------------------------------------------------------------------
    # Backtester Execution Helpers (minute-by-minute forward evaluation)
    # ------------------------------------------------------------------

    def load_spot_bars_range(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT
                    strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%Y-%m-%dT%H:%M:%S+05:30') AS ts,
                    open, high, low, close, trading_day
                FROM read_parquet('{self.spot_parquet.as_posix()}')
                WHERE trading_day >= ? AND trading_day <= ?
                  AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                ORDER BY timestamp
                """,
                [start_date, end_date],
            ).fetchall()
            return [
                {
                    "timestamp": r[0],
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "trading_day": r[5],
                }
                for r in rows
            ]

    def load_option_bars_forward(
        self,
        expiry: str,
        strike: float,
        option_type: str,
        start_ts_iso: str,
        end_date: str,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if expiry not in self._expiry_files:
                return []
            opt_path = self._expiry_files[expiry].as_posix()
            rows = self._conn.execute(
                f"""
                SELECT DISTINCT
                    strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%Y-%m-%dT%H:%M:%S+05:30') AS ts,
                    open, high, low, close, trading_day
                FROM read_parquet('{opt_path}')
                WHERE strike = ?
                  AND option_type = ?
                  AND timestamp >= CAST(? AS TIMESTAMPTZ)
                  AND trading_day <= ?
                  AND strftime(timestamp AT TIME ZONE 'Asia/Kolkata', '%H:%M') BETWEEN '09:15' AND '15:29'
                ORDER BY ts
                """,
                [int(round(strike)), option_type.upper(), _ensure_ist_iso(start_ts_iso), end_date],
            ).fetchall()
            return [
                {
                    "timestamp": r[0],
                    "open": float(r[1]),
                    "high": float(r[2]),
                    "low": float(r[3]),
                    "close": float(r[4]),
                    "trading_day": r[5],
                }
                for r in rows
            ]


def _resample_bars(bars_1m: list[dict[str, Any]], step: int) -> list[dict[str, Any]]:
    if not bars_1m:
        return []
    out = []
    # Group by trading_day first so bars never bridge across overnight sessions
    by_day: dict[str, list[dict[str, Any]]] = {}
    for b in bars_1m:
        by_day.setdefault(b["trading_day"], []).append(b)
    for day in sorted(by_day.keys()):
        day_bars = by_day[day]
        for i in range(0, len(day_bars), step):
            chunk = day_bars[i : i + step]
            if chunk:
                out.append(
                    {
                        "timestamp": chunk[-1]["timestamp"],
                        "open": chunk[0]["open"],
                        "high": max(x["high"] for x in chunk),
                        "low": min(x["low"] for x in chunk),
                        "close": chunk[-1]["close"],
                        "volume": sum(x["volume"] for x in chunk),
                    }
                )
    return out


def _resample_daily(bars_1m: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_day: dict[str, list[dict[str, Any]]] = {}
    for b in bars_1m:
        by_day.setdefault(b["trading_day"], []).append(b)
    out = []
    for day in sorted(by_day.keys()):
        chunk = by_day[day]
        out.append(
            {
                "timestamp": chunk[-1]["timestamp"],
                "open": chunk[0]["open"],
                "high": max(x["high"] for x in chunk),
                "low": min(x["low"] for x in chunk),
                "close": chunk[-1]["close"],
                "volume": sum(x["volume"] for x in chunk),
            }
        )
    return out
