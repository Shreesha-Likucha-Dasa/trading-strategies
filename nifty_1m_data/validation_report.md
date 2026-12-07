# NIFTY 1-Minute Data Authenticity & Integrity Report

- **Generated (UTC):** 2026-12-07T16:45:53.440816+00:00
- **Data Directory:** `/home/shreesha/Downloads/trading-strategies/nifty_1m_data/data`
- **Bhavcopy Directory:** `/home/shreesha/Downloads/trading-strategies/nse_fo_bhavcopy`
- **Overall Verdict:** **PASS**

## 1. NIFTY Spot (`index/NIFTY.parquet`)
- **Status:** PASS
- **Rows:** 486,050
- **Date Range:** 2021-05-24 to 2026-07-02 (1262 trading days)
- **Days >= 370 bars:** 1251/1262
- **OHLC Violations (High/Low/NonPos):** 0/0/0
- **Duplicate Timestamps:** 0
- **Pre-Open (09:00-09:14) / Post-Close (15:31-15:45) Bars:** 5503/5072
- **Unexpected Out-of-Hours Bars:** 4129
- **Bhavcopy Spot Match (<= 0.5% of UDiFF Underlying):** 100.00% (30/30) (max diff: 0.2243%)

## 2. NIFTY Options (`options/NIFTY/*.parquet`)
- **Status:** PASS
- **Files Checked:** 267 (corrupt: 0)
- **Total Rows:** 77,776,166
- **OHLC Violations (High/Low/Neg):** 0/0/0
- **Duplicate Keys:** 0
- **Strike Monotonicity Violations (15:15 IST):** 62 across 4616 slices

## 3. Official NSE Bhavcopy Cross-Validation
- **Overlapping Trading Days Found:** 1266
- **Days Sampled & Tested:** 30
- **Liquid Option Contracts Compared:** 8,099
- **Daily High Match (<= 1% or ₹1):** 98.72% (7995/8099)
- **Daily Low Match (<= 1% or ₹1):** 99.10% (8026/8099)
- **Close/LTP Match (<= 2% or ₹2):** 89.47% (7246/8099)
- **EOD Open Interest Exact Match:** 11.29% (914/8099)
- **Spot Close <= 0.5% of UDiFF Underlying:** 100.00% (11/11)
