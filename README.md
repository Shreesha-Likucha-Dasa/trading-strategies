# NSE F&O Options Simulator & Strategy Lab (V1 · V2 · V3 · All-Weather)

A pure-Python NSE F&O Bhavcopy backtesting suite and multi-version web visualizer featuring exact **Zerodha 2026 brokerage & statutory taxes**, persistent SQLite caching, Black-Scholes IV/IVP/HV20 analytics, V3 **MFE Profit Lock + SL-Triggered Phoenix Recovery** for Long Straddles, and the **All-Weather 4-Engine Portfolio**.

---

## Project Architecture

| Version | Server | Engine | UI Folder | Default Port | Focus |
| :--- | :--- | :--- | :--- | :---: | :--- |
| **V1** | `app.py` | `backtester.py` | `static/` | `8765` | Classic positional monthly ATM short straddle + SL modes |
| **V2** | `app_v2.py` | `backtester_v2.py` | `static_v2/` | `8766` | Theta-window entries, Long/Short straddles, OTM strangles, wings, profit targets & IV overlays |
| **V3** | `app_v3.py` | `backtester_v3.py` | `static_v3/` | `8767` | V2 Core + **MFE Profit Lock & SL-Triggered Phoenix Recovery** (>95% Index Long WR) |
| **All-Weather** | `app_all_weather.py` | `backtester_all_weather.py` | `static_all_weather/` | `8768` | **All-Weather 4-Engine Portfolio** visualizer (monthly index + weekly trend spreads + NIFTY 50 stock basket) |

Supporting modules:
* `bhavcopy_loader.py` — Parses NSE UDiFF & Legacy `.zip`/`.csv` F&O Bhavcopy archives into structured daily option/futures chains.
* `cache_store.py` — SQLite cache (`.cache/straddle_cache.sqlite`) for parsed day chains, daily IV maps, and backtest results.
* `iv_metrics.py` — Pure-stdlib Black-Scholes Implied Volatility, IV Percentile (`IVP`), 20-day Historical Volatility (`HV20`), `IV/HV`, and `10D Trend%`.
* `zerodha_charges.py` — Exact Zerodha F&O options cost breakdown (`₹20/order`, `0.15%` sell STT, `0.03503%` NSE txn, IPFT, SEBI, stamp duty, `18%` GST, and ~22% SPAN+Exposure margin estimator).
* `nsebavdownload.py` — Resumable NSE F&O Bhavcopy downloader that saves daily `.zip` archives into `nse_fo_bhavcopy/YYYY/MM/`.
* `strategy_research_backtest.py` — Standalone CLI research script reproducing the 4-engine backtest across Base and Harsh-Slippage scenarios.

---

## Quick Start

### 1. Download NSE F&O Bhavcopy Data (if not already present)
Configure `START_DATE` / `END_DATE` in `nsebavdownload.py` and run:
```bash
python3 nsebavdownload.py
```
This populates `nse_fo_bhavcopy/` and pre-warms `.cache/straddle_cache.sqlite`.

### 2. Launch Any Simulator UI
```bash
# V1: Classic Positional Short Straddle
python3 app.py              # http://127.0.0.1:8765

# V2: Enhanced Short/Long Straddle, Strangle & Iron-Fly Lab
python3 app_v2.py           # http://127.0.0.1:8766
python3 app_v2.py --show-iv # Includes IV, IVP%, HV20, IV/HV, and 10D Trend columns

# V3: V2 Core + MFE Profit Lock & SL-Triggered Phoenix Recovery
python3 app_v3.py           # http://127.0.0.1:8767

# All-Weather: 4-Engine Portfolio Visualizer
python3 app_all_weather.py  # http://127.0.0.1:8768
```

### 3. Run CLI Backtest & Unit Tests
```bash
# Reproduce V3 4-Engine research results (Base + Harsh Slippage + IS/OOS)
python3 strategy_research_backtest.py

# Existing unit tests
python3 test_backtester.py
python3 test_backtester_v2.py
```

---

## Strategy Reference

### V1 Strategies (`backtester.py` / `app.py`)
Positional **Monthly ATM Short Straddle** (sell 1 ATM CE + 1 ATM PE on a chosen day of month or exact date, hold to monthly expiry or stop-loss):
* **SL Modes** (where `X = max(CE, PE)` and `Y = min(CE, PE)`):
  * `per_leg`: Independent SL on each leg at `entry + k × Y`.
  * `x_leg_only`: Stop out the entire straddle if the higher-premium leg (`X`) hits `X + k × Y`.
  * `combined`: Exit both legs if combined premium reaches `X + Y + k × Y`.
* **SL Multipliers (`k`)**: `0.20`, `0.25 (Y/4)`, `0.30`, `0.40`, `0.50 (Y/2)`, `0.60`, `0.75`, `1.00`.
* **Scopes**: Single symbol (Index or Stock), `All NIFTY 50`, or `All F&O Stocks`.

---

### V2 Strategies (`backtester_v2.py` / `app_v2.py`)
Extends V1 with **6 built-in strategy presets** plus customizable overlays ("toppings"):

| Preset ID | Strategy | Side | Entry Timing | Strikes & Wings | Stop Loss | Exit / Target |
| :--- | :--- | :---: | :---: | :--- | :--- | :--- |
| `dte7_atm_pt40` | **7-DTE ATM + 40% Profit Target** | Short | 7 DTE | ATM Straddle | Per-leg `Y × 0.75` | `40%` Profit Target or Expiry |
| `dte7_otm1_pt35` | **7-DTE OTM+1 Strangle + 35% PT** | Short | 7 DTE | `OTM+1` Strangle | Per-leg `Y × 0.75` | `35%` Profit Target or Expiry |
| `day1_ironfly_pt20` | **Day-1 Iron Fly (Wing±1) + 20% PT** | Short | Day 1 | ATM short + `Wing ±1` long | Off (wing-capped) | `20%` Profit Target or Expiry |
| `day1_long_atm` | **Day-1 Long Straddle (SL Y/2)** | Long | Day 1 | ATM Straddle | Per-leg `Y × 0.50` | Expiry |
| `day1_long_atm_exit4` | **Day-1 Long Straddle (Exit 4-DTE)** | Long | Day 1 | ATM Straddle | Per-leg `Y × 0.50` | Exit `4-DTE` before expiry |
| `day1_long_atm_nosl` | **Day-1 Long Straddle (No SL)** | Long | Day 1 | ATM Straddle | Off | Expiry |

Additional V2 custom toppings:
* **Entry Timing**: `N` trading days before monthly expiry (`DTE 1–20`), `Day of Month`, or `Exact Date`.
* **Strike & Wing Offsets**: `ATM`, `OTM+1`, `OTM+2`; protective wings `±1` to `±3` strikes (Iron Fly / Iron Condor).
* **Whipsaw Guard (`move_to_cost`)**: Moves the surviving leg's SL to its entry cost once the first leg stops out.
* **IV Metrics (`--show-iv`)**: Computes entry ATM `IV%`, `IVP%`, `HV20%`, `IV/HV`, and `10D Trend%`.

---

### V3 Strategies (`backtester_v3.py` / `app_v3.py`)
Clones V2 (`backtester_v2.py` / `app_v2.py` untouched) and adds Long Straddle loss-negation overlays:
* **MFE Profit-Floor Lock (`mfe_lock_trig`, `mfe_lock_floor`)**: Once combined Long Straddle MTM reaches `+45%` of entry debit, raises the surviving leg's SL on subsequent days to lock at least `+2%` net profit, eliminating whipsaw reversals without capping big runners.
* **SL-Triggered Phoenix Recovery (`sl_recovery_rounds`)**: When a Long trade closes at a net loss (`Both Legs SL` or `Expiry`), automatically clubs:
  * **Round 1 (Same-Month Shield)**: Enters `OTM+1` short strangle (or 7D trend-filtered directional side if `|7D trend| > 2.5%`) for the remainder of the expiry (`>= 3` trading days), with `0.75×Y` SL, `35%` PT, and Whipsaw Guard (`move_to_cost`).
  * **Rounds 2–K (7-DTE Phoenix Rounds)**: If net loss remains, deploys at most 1 round per subsequent monthly expiry at the `7-DTE` theta sweet spot (`40%` PT, `0.75×Y` SL, Whipsaw Guard, `±2.5%`–`3.0%` 7D trend filter, bounded lot cap).

---

### All-Weather 4-Engine Strategies (`backtester_all_weather.py` / `app_all_weather.py` & `strategy_research_backtest.py`)
The V3 system combines **four low-correlation engines** designed to minimize losing months while generating steady returns across calm, trending, and volatile regimes.

#### The 4 Strategy Engines
1. **`E1` — BANKNIFTY Monthly 14-DTE ATM Short Straddle**
   * **Entry**: `14 trading days` before monthly expiry, ATM CE + PE (`volume >= 100`).
   * **Stop Loss & Target**: Per-leg SL at `entry + 0.75 × min(CE, PE)`; `40%` combined Profit Target, else hold to expiry.
2. **`E2` — NIFTY Monthly 14-DTE OTM+2 Short Strangle**
   * **Entry**: `14 trading days` before monthly expiry, `OTM+2` (`±100 pts`) CE + PE (`volume >= 100`).
   * **Stop Loss & Target**: Per-leg SL at `entry + 0.75 × min(CE, PE)`; hold remaining leg(s) to expiry (`0%` PT cap).
3. **`E3` — NIFTY Weekly 3-DTE Trend-Filtered Credit Spread / Iron Condor**
   * **Entry**: `3 trading days` before each weekly expiry, `OTM+2` short strike(s) hedged with `Wing ±8` (`400 pt`) long wing(s).
   * **Backward-Looking Trend Filter** (no lookahead):
     * **Uptrend** (`spot > SMA10 × 1.008` and `5D return > +0.5%`): sell **Bull Put Spread** only.
     * **Downtrend** (`spot < SMA10 × 0.992` and `5D return < -0.5%`): sell **Bear Call Spread** only.
     * **Sideways**: sell full **Iron Condor**.
   * **Stop Loss**: Combined MTM stop-loss at `-125%` of net credit collected (checked on open gap and close).
4. **`E4` — Top-10 NIFTY 50 Calm High-IV/HV Stock Strangles**
   * **Entry**: `7 trading days` before monthly expiry across NIFTY 50 constituents passing backward-looking filters:
     * Liquidity: `volume >= 200` on ATM and `OTM+1` CE & PE.
     * Calm trend: `|10-day spot return| <= 5.0%`.
     * Volatility edge: `ATM IV / HV20 >= 0.95`, ranked descending by `IV/HV`, selecting the **Top 10** stocks (`OTM+1` short strangle, 1 lot each).
   * **Stop Loss & Target**: Per-leg SL at `+75%` of each leg's own entry premium; combined `45%` Profit Target.

#### V3 Capital-Tier Presets & Backtest Performance
Evaluated across **14 complete-data NSE Bhavcopy months** (`2025-02`, `2025-07`, `2025-08`, and `2026-01`–`2026-11`; `200` trades total), with **Walk-Forward split** (`In-Sample`: first 8 months, `Out-of-Sample`: last 6 months `2026-06`–`2026-11`):

| Tier / Engine | Est. Margin | Base Net P&L (₹) | Base Ann. ROI | Base Losing Months | Base Worst Month | Harsh Stress Net P&L* (₹) | Harsh Losing Months | Harsh Worst Month |
| :--- | ---: | ---: | ---: | :---: | ---: | ---: | :---: | ---: |
| **E1**: `BANKNIFTY 14D ATM` | ₹3.78L | +1,76,210 | 39.9% | `0 / 14` | +4,227 | +1,56,841 | `0 / 14` | +2,709 |
| **E2**: `NIFTY 14D OTM+2` | ₹3.57L | +1,25,007 | 30.0% | `0 / 14` | +3,254 | +1,09,824 | `0 / 14` | +2,056 |
| **E3**: `NIFTY Weekly Trend Spread` | ₹1.13L | +1,61,487 | 122.1% | `1 / 14` | -17,079 | +1,55,816 | `1 / 14` | -17,735 |
| **E4**: `Top-10 NIFTY50 Calm IV/HV` | ₹12.90L | +3,44,211 | 22.9% | `1 / 14` | -9,503 | +2,85,265 | `2 / 14` | -16,813 |
| **Tier 2**: `Index Core Duo (E1+E2)` | **₹7.36L** | **+3,01,218** | **35.1%** | **`0 / 14`** | **+10,088** | **+2,66,665** | **`0 / 14`** | **+7,365** |
| **Tier 3**: `Index Trio (E1+E2+E3)` | **₹8.49L** | **+4,62,705** | **46.7%** | **`1 / 14`** | **-6,591** | **+4,22,480** | **`1 / 14`** | **-10,370** |
| **Tier 4**: `All-Weather 4-Engine` | **₹21.39L** | **+8,06,915** | **32.3%** | **`0 / 14`** | **+25,610** | **+7,07,745** | **`0 / 14`** | **+16,341** |

*\*Harsh Stress adds `+3%` adverse SL fill slippage and `+0.5%` round-trip slippage per leg on top of exact 2026 Zerodha statutory charges (`₹28,755`).*

---

## Notes & Caveats
* **Daily OHLC Simulation**: Backtests use daily NSE Bhavcopy OHLC quotes rather than 1-minute intraday bars; gap opens above SL are filled at `open`, and intraday touches are modeled at `SL` (plus `+3%` in Harsh Stress mode).
* **Overnight Tail Risk**: `E1`, `E2`, and `E4` hold unhedged short options overnight (`E3` uses protective wings). In live deployment, consider far-OTM catastrophe wings if required by your risk policy.
* **Dynamic Files Excluded from Git**: `.cache/`, `__pycache__/`, and `nse_fo_bhavcopy/` are excluded via `.gitignore` and generated/populated locally.
