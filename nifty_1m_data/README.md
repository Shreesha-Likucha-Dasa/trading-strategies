# NIFTY 1-Minute Spot & Option Chain Data (`nifty_1m_data`)

Self-contained workspace for downloading and validating **NIFTY 1-minute OHLCV + Open Interest** Parquet files from Hugging Face (`thetrademarkk/india-index-options-1m`), without modifying any existing scripts in the parent repository.

All downloaded Parquet files are stored inside `nifty_1m_data/data/`.

---

## 1. Setup (Isolated Virtualenv)

```bash
cd nifty_1m_data
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## 2. Download NIFTY Data from Hugging Face

*(Optional)* Set a free read-only Hugging Face token (`hf_...`) for faster downloads and higher rate limits:

```bash
export HF_TOKEN="hf_your_token_here"
```

```bash
# Preview which NIFTY files exist in the dataset (no download)
python3 download_nifty_1m.py --dry-run

# Quick test: download spot + first 5 option expiry files
python3 download_nifty_1m.py --max-files 6

# Download all NIFTY 1m spot + expired option chain files into ./data/ (4 parallel threads by default)
python3 download_nifty_1m.py

# Adjust parallel threads (e.g. 6) or filter option expiries by year
python3 download_nifty_1m.py --workers 6
python3 download_nifty_1m.py --start-year 2025 --end-year 2026 --options-only --manifest-path data/download_manifest_2025_2026.json
```

A `data/download_manifest.json` file is written after completion, and already-downloaded valid Parquet files are automatically skipped on re-runs.

---

## 3. Validate Data Authenticity & Integrity

```bash
# Preview or run permanent deduplication on downloaded option Parquet files
python3 deduplicate_options.py --dry-run
python3 deduplicate_options.py

# Validate downloaded Parquet files and cross-check 30 overlapping days
# (read-only) against ../nse_fo_bhavcopy/
python3 validate_nifty_1m.py

# Cross-check ALL overlapping Bhavcopy days (slower, exhaustive)
python3 validate_nifty_1m.py --sample-bhav-days 0
```

### What `validate_nifty_1m.py` Checks
1. **Parquet & Schema Integrity:** Verifies readable footers, required columns, and absence of nulls/NaNs.
2. **OHLCV & Timestamp Sanity:** Verifies `high >= max(open, close)`, `low <= min(open, close)`, non-negative volume/OI, no duplicate timestamps, NSE regular market hours (`09:15`–`15:30` IST), and daily bar completeness (~375 bars/day for spot).
3. **Option-Chain Structural Sanity:** Checks strike monotonicity across CE/PE chains at `15:15` IST.
4. **Ground-Truth NSE Bhavcopy Cross-Check (Read-Only):** Compares daily 1-minute High, Low, Close/LTP, EOD Open Interest, and Spot vs. `../nse_fo_bhavcopy/` (both Legacy and UDiFF formats).

Outputs:
- `validation_report.md`
- `validation_report.json`

### Understanding Verdicts & Backtesting Notes
* **`PARTIAL_SPOT_ONLY`:** Only `data/index/NIFTY.parquet` is downloaded so far; no option files were found in `data/options/NIFTY/`.
* **Duplicate option rows (`FAIL` on `duplicate_keys`):** The source Hugging Face option Parquet files contain exact duplicate rows (identical across all 12 columns). Always deduplicate before backtesting or summing volume:
  ```python
  df = df.drop_duplicates(subset=["timestamp", "strike", "option_type", "expiry"])
  ```
* **Market hours filter:** Spot and option files include pre-open (`09:00`–`09:14`), post-close settlement (`15:31`–`16:00`), and Muhurat trading bars. Filter your backtester to regular NSE hours (`09:15`–`15:29` IST).

---

## 4. How to View / Query `.parquet` Files

`.parquet` is a compressed binary columnar format (not plain text like `.csv`). Use the `.venv` Python environment to inspect or export it:

### Peek with Pandas
```bash
python3 -c "
import pandas as pd
df = pd.read_parquet('data/index/NIFTY.parquet')
print(df.head(10))
print('Rows:', len(df))
"
```

### Query Option Chains with DuckDB (Fast SQL, Low RAM)
```bash
python3 -c "
import duckdb
print(duckdb.sql(\"\"\"
    SELECT DISTINCT timestamp, strike, option_type, open, high, low, close, volume, open_interest
    FROM 'data/options/NIFTY/2023-09-07.parquet'
    WHERE trading_day = '2023-09-07'
      AND strike = 19550 AND option_type = 'CE'
    ORDER BY timestamp
    LIMIT 10
\"\"\").df())
"
```

### Export One Day to CSV (for Excel / LibreOffice)
```bash
python3 -c "
import pandas as pd
df = pd.read_parquet('data/options/NIFTY/2023-09-07.parquet')
df = df.drop_duplicates(subset=['timestamp', 'strike', 'option_type', 'expiry'])
df[df['trading_day'] == '2023-09-07'].to_csv('nifty_2023-09-07.csv', index=False)
print('Saved nifty_2023-09-07.csv')
"
```
