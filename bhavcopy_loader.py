"""NSE F&O Bhavcopy loader supporting UDiFF (and Legacy) zipped/unzipped CSVs."""

from __future__ import annotations

from collections import OrderedDict
import csv
import io
import math
import os
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from cache_store import DEFAULT_CACHE_DB, PersistentCache, compute_dir_signature


# NIFTY 50 constituents (standard NSE ticker symbols; matched dynamically against Bhavcopy)
NIFTY_50_STOCKS = {
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
    "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL",
    "BPCL", "BRITANNIA", "CIPLA", "COALINDIA", "DRREDDY",
    "EICHERMOT", "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK",
    "HDFCLIFE", "HEROMOTOCO", "HINDALCO", "HINDUNILVR", "ICICIBANK",
    "INDUSINDBK", "INFY", "ITC", "JIOFIN", "JSWSTEEL",
    "KOTAKBANK", "LT", "M&M", "MARUTI", "NESTLEIND",
    "NTPC", "ONGC", "POWERGRID", "RELIANCE", "SBILIFE",
    "SBIN", "SHRIRAMFIN", "SUNPHARMA", "TATACONSUM", "TATAMOTORS",
    "TATASTEEL", "TCS", "TECHM", "TITAN", "TRENT",
    "ULTRACEMCO", "WIPRO",
}

INDEX_PRIORITY = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"]

MONTH_NAMES = [
    "", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]


@dataclass(frozen=True)
class OptionRow:
    """Single option contract quote from a daily Bhavcopy."""

    symbol: str
    inst_type: str
    expiry: str
    strike: float
    option_type: str  # "CE" or "PE"
    open: float
    high: float
    low: float
    close: float
    prev_close: float
    underlying: float
    settlement: float
    volume: int
    lot_size: int


@dataclass
class DaySymbolData:
    """All option and futures quotes for a single symbol on a single trading date."""

    trade_date: str
    symbol: str
    underlying_close: float
    lot_size: int
    futures_by_expiry: Dict[str, Tuple[float, float]]  # expiry -> (open, close)
    options_by_expiry: Dict[str, Dict[Tuple[float, str], OptionRow]]  # expiry -> {(strike, opt_type): OptionRow}


@dataclass
class BhavcopyIndex:
    """Metadata index of a Bhavcopy directory."""

    root_path: str
    files_by_date: Dict[str, str]          # YYYY-MM-DD -> filepath
    months: List[Dict[str, str]]           # [{"key": "2026-10", "label": "Oct 2026", "year": 2026, "month": 10}, ...]
    symbols: List[Dict[str, object]]       # [{"symbol": "NIFTY", "group": "Index", "is_nifty50": False, ...}]
    total_files: int
    date_min: Optional[str]
    date_max: Optional[str]
    dir_sig: str = ""


_DATE_PATTERNS = [
    re.compile(r"(\d{4}-\d{2}-\d{2})"),                 # 2026-10-01_fo_bhavcopy.zip
    re.compile(r"(\d{8})"),                             # BhavCopy_NSE_FO_0_0_0_20261001_F_0000.csv.zip
    re.compile(r"fo(\d{2}[A-Za-z]{3}\d{4})bhav", re.I), # fo01OCT2026bhav.csv.zip
]


def _extract_date_from_filename(filename: str) -> Optional[str]:
    base = os.path.basename(filename)
    m = _DATE_PATTERNS[0].search(base)
    if m:
        return m.group(1)
    m = _DATE_PATTERNS[1].search(base)
    if m:
        s = m.group(1)
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    m = _DATE_PATTERNS[2].search(base)
    if m:
        try:
            dt = datetime.strptime(m.group(1).upper(), "%d%b%Y").date()
            return dt.isoformat()
        except ValueError:
            return None
    return None


def _parse_float(val: str) -> float:
    if not val:
        return 0.0
    try:
        return float(val)
    except ValueError:
        return 0.0


def _parse_int(val: str) -> int:
    if not val:
        return 0
    try:
        return int(float(val))
    except ValueError:
        return 0


def _open_bhav_csv(filepath: str):
    """Yield (header_list, csv_reader) from a .zip or .csv bhavcopy file."""
    if filepath.lower().endswith(".zip"):
        zf = zipfile.ZipFile(filepath, "r")
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            zf.close()
            raise ValueError(f"No CSV file inside archive: {filepath}")
        raw = zf.open(csv_names[0], "r")
        wrapper = io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
        return (zf, raw, wrapper, csv.reader(wrapper))
    f = open(filepath, "r", encoding="utf-8", errors="replace")
    return (None, None, f, csv.reader(f))


def _close_handles(handles) -> None:
    zf, raw, wrapper, _ = handles
    for h in (wrapper, raw, zf):
        if h is not None:
            try:
                h.close()
            except Exception:
                pass


def _normalize_legacy_date(raw_dt: str) -> str:
    raw_dt = raw_dt.strip()
    if len(raw_dt) == 10 and raw_dt[4] == "-":
        return raw_dt
    upper = raw_dt.upper()
    for fmt in ("%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(upper, fmt).date().isoformat()
        except ValueError:
            continue
    return raw_dt


def _resolve_lot_from_gcd_and_est(oi_gcd: int, est_lot: float) -> int:
    """Resolve exact NSE lot size from OI/ChgInOI GCD and Futures value/contract estimate."""
    if oi_gcd > 1 and est_lot > 0:
        if oi_gcd >= est_lot:
            ratio = round(oi_gcd / est_lot)
            if ratio >= 1 and oi_gcd % ratio == 0 and abs((oi_gcd // ratio) - est_lot) / max(est_lot, 1.0) < 0.2:
                return oi_gcd // ratio
        else:
            mult = max(1, round(est_lot / oi_gcd))
            cand = oi_gcd * mult
            if abs(cand - est_lot) / max(est_lot, 1.0) < 0.2:
                return cand
        return max(1, round(est_lot))
    if oi_gcd > 1:
        return oi_gcd
    if est_lot > 0:
        return max(1, round(est_lot))
    return 1


def derive_legacy_lot_sizes_from_file(filepath: str) -> Dict[str, int]:
    """Derive per-symbol lot sizes from a legacy NSE F&O Bhavcopy file (lacking NewBrdLotQty)."""
    handles = _open_bhav_csv(filepath)
    oi_gcd: Dict[str, int] = {}
    best_fut: Dict[str, Tuple[int, float]] = {}
    try:
        reader = handles[3]
        header = next(reader, None)
        if not header:
            return {}
        col = {h.strip(): i for i, h in enumerate(header)}
        if "INSTRUMENT" not in col or "SYMBOL" not in col:
            return {}
        i_tp = col["INSTRUMENT"]
        i_sym = col["SYMBOL"]
        i_cls = col.get("CLOSE")
        i_stl = col.get("SETTLE_PR")
        i_cts = col.get("CONTRACTS")
        i_val = col.get("VAL_INLAKH")
        i_oi = col.get("OPEN_INT")
        i_coi = col.get("CHG_IN_OI")

        for row in reader:
            tp = row[i_tp]
            if tp not in ("FUTIDX", "FUTSTK", "OPTIDX", "OPTSTK"):
                continue
            sym = row[i_sym]
            if i_oi is not None:
                v = abs(_parse_int(row[i_oi]))
                if v > 0:
                    oi_gcd[sym] = math.gcd(oi_gcd.get(sym, 0), v)
            if i_coi is not None:
                v = abs(_parse_int(row[i_coi]))
                if v > 0:
                    oi_gcd[sym] = math.gcd(oi_gcd.get(sym, 0), v)
            if tp in ("FUTIDX", "FUTSTK") and i_cts is not None and i_val is not None:
                cts = _parse_int(row[i_cts])
                val = _parse_float(row[i_val])
                cls = _parse_float(row[i_cls]) if i_cls is not None else 0.0
                stl = _parse_float(row[i_stl]) if i_stl is not None else 0.0
                px = cls if cls > 0 else stl
                if cts > 0 and val > 0 and px > 0 and (sym not in best_fut or cts > best_fut[sym][0]):
                    best_fut[sym] = (cts, (val * 100000.0) / (cts * px))
    finally:
        _close_handles(handles)

    return {
        sym: _resolve_lot_from_gcd_and_est(oi_gcd.get(sym, 0), best_fut[sym][1] if sym in best_fut else 0.0)
        for sym in (set(oi_gcd) | set(best_fut))
    }


class BhavcopyStore:
    """Scans and caches NSE F&O Bhavcopy files from a configurable directory."""

    def __init__(self, root_path: str, cache: Optional[PersistentCache] = None, max_days_in_ram: int = 24):
        self.root_path = os.path.abspath(root_path)
        self.cache = cache if cache is not None else PersistentCache(DEFAULT_CACHE_DB)
        self.index: Optional[BhavcopyIndex] = None
        # Bounded LRU memory cache: keeps peak RAM small across multi-year runs
        self._max_days_in_ram = max(4, int(max_days_in_ram))
        self._day_cache: OrderedDict[str, Dict[str, DaySymbolData]] = OrderedDict()
        self._vol_cache: Dict[str, Dict[str, Tuple[float, Optional[float]]]] = {}
        self.scan()

    def scan(self) -> BhavcopyIndex:
        """Scan root_path recursively for bhavcopy .zip/.csv files and extract dates & symbols."""
        if not os.path.isdir(self.root_path):
            raise FileNotFoundError(f"Bhavcopy directory not found: {self.root_path}")

        files_by_date: Dict[str, str] = {}
        for dirpath, _, filenames in os.walk(self.root_path, followlinks=True):
            for fname in sorted(filenames):
                lower = fname.lower()
                if not (lower.endswith(".zip") or lower.endswith(".csv")):
                    continue
                full_path = os.path.join(dirpath, fname)
                dt = _extract_date_from_filename(fname)
                if dt is None:
                    dt = _peek_trade_date(full_path)
                if dt:
                    files_by_date.setdefault(dt, full_path)

        dir_sig = compute_dir_signature(files_by_date)
        cached_idx = self.cache.get_index(self.root_path, dir_sig)
        if cached_idx is not None:
            self.index = cached_idx
            return self.index

        sorted_dates = sorted(files_by_date.keys())
        month_keys = sorted({d[:7] for d in sorted_dates})
        months = []
        for ym in month_keys:
            y, m = int(ym[:4]), int(ym[5:7])
            months.append({
                "key": ym,
                "label": f"{MONTH_NAMES[m]} {y}",
                "year": y,
                "month": m,
            })

        symbols = self._discover_symbols(files_by_date, sorted_dates)
        self.index = BhavcopyIndex(
            root_path=self.root_path,
            files_by_date=files_by_date,
            months=months,
            symbols=symbols,
            total_files=len(sorted_dates),
            date_min=sorted_dates[0] if sorted_dates else None,
            date_max=sorted_dates[-1] if sorted_dates else None,
            dir_sig=dir_sig,
        )
        self.cache.put_index(self.root_path, dir_sig, self.index)
        return self.index

    def _discover_symbols(
        self, files_by_date: Dict[str, str], sorted_dates: List[str]
    ) -> List[Dict[str, object]]:
        if not sorted_dates:
            return []

        # Sample first and last file to quickly gather all active symbols in the dataset
        sample_dates = [sorted_dates[0]]
        if len(sorted_dates) > 1:
            sample_dates.append(sorted_dates[-1])

        found: Dict[str, str] = {}  # symbol -> "Index" | "Stock"
        for dt in sample_dates:
            handles = _open_bhav_csv(files_by_date[dt])
            try:
                reader = handles[3]
                header = next(reader, None)
                if not header:
                    continue
                col = {h.strip(): i for i, h in enumerate(header)}
                if "FinInstrmTp" in col and "TckrSymb" in col:
                    tp_i, sym_i = col["FinInstrmTp"], col["TckrSymb"]
                    for row in reader:
                        tp = row[tp_i]
                        if tp == "IDO":
                            found[row[sym_i]] = "Index"
                        elif tp == "STO" and row[sym_i] not in found:
                            found[row[sym_i]] = "Stock"
                elif "INSTRUMENT" in col and "SYMBOL" in col:
                    tp_i, sym_i = col["INSTRUMENT"], col["SYMBOL"]
                    for row in reader:
                        tp = row[tp_i]
                        if tp == "OPTIDX":
                            found[row[sym_i]] = "Index"
                        elif tp == "OPTSTK" and row[sym_i] not in found:
                            found[row[sym_i]] = "Stock"
            finally:
                _close_handles(handles)

        result: List[Dict[str, object]] = []
        # 1. Indices (NIFTY first)
        for idx_sym in INDEX_PRIORITY:
            if idx_sym in found:
                result.append({"symbol": idx_sym, "group": "Index", "is_nifty50": False})
        for sym in sorted(found):
            if found[sym] == "Index" and sym not in INDEX_PRIORITY:
                result.append({"symbol": sym, "group": "Index", "is_nifty50": False})

        # 2. NIFTY 50 stocks present in bhavcopy
        for sym in sorted(found):
            if found[sym] == "Stock" and sym in NIFTY_50_STOCKS:
                result.append({"symbol": sym, "group": "NIFTY 50", "is_nifty50": True})

        # 3. Other F&O stocks present in bhavcopy
        for sym in sorted(found):
            if found[sym] == "Stock" and sym not in NIFTY_50_STOCKS:
                result.append({"symbol": sym, "group": "F&O Stock", "is_nifty50": False})

        return result

    def get_dates_in_month_range(self, from_month: str, to_month: str) -> List[str]:
        """Return sorted trading dates where YYYY-MM is between from_month and to_month inclusive."""
        if not self.index:
            return []
        if from_month > to_month:
            from_month, to_month = to_month, from_month
        return [
            d for d in sorted(self.index.files_by_date.keys())
            if from_month <= d[:7] <= to_month
        ]

    def get_symbol_day(self, trade_date: str, symbol: str) -> Optional[DaySymbolData]:
        """Load and LRU-cache all options/futures rows for `symbol` on `trade_date`."""
        if not self.index or trade_date not in self.index.files_by_date:
            return None
        day_map = self._day_cache.get(trade_date)
        if day_map is not None:
            self._day_cache.move_to_end(trade_date)
            return day_map.get(symbol)
        day_map = self._load_full_day(trade_date)
        self._day_cache[trade_date] = day_map
        while len(self._day_cache) > self._max_days_in_ram:
            self._day_cache.popitem(last=False)
        return day_map.get(symbol)

    def get_day_loaded(self, trade_date: str) -> Dict[str, DaySymbolData]:
        """Return full symbol map for `trade_date` using the bounded LRU cache."""
        if not self.index or trade_date not in self.index.files_by_date:
            return {}
        day_map = self._day_cache.get(trade_date)
        if day_map is not None:
            self._day_cache.move_to_end(trade_date)
            return day_map
        day_map = self._load_full_day(trade_date)
        self._day_cache[trade_date] = day_map
        while len(self._day_cache) > self._max_days_in_ram:
            self._day_cache.popitem(last=False)
        return day_map

    def _load_full_day(self, trade_date: str) -> Dict[str, DaySymbolData]:
        """Load one day from persistent SQLite cache or parse the Bhavcopy file and persist."""
        filepath = self.index.files_by_date[trade_date]
        cached = self.cache.get_day(filepath)
        if cached is not None:
            return cached
        by_symbol = parse_bhavcopy_day(trade_date, filepath)
        self.cache.put_day(filepath, trade_date, by_symbol)
        return by_symbol


def _peek_trade_date(filepath: str) -> Optional[str]:
    handles = _open_bhav_csv(filepath)
    try:
        reader = handles[3]
        header = next(reader, None)
        if not header:
            return None
        col_map = {h.strip(): i for i, h in enumerate(header)}
        dt_idx = col_map.get("TradDt", col_map.get("TIMESTAMP"))
        if dt_idx is None:
            return None
        first = next(reader, None)
        if not first:
            return None
        return _normalize_legacy_date(first[dt_idx])
    finally:
        _close_handles(handles)


def parse_bhavcopy_day(trade_date: str, filepath: str) -> Dict[str, DaySymbolData]:
    """Parse one day's bhavcopy file into per-symbol DaySymbolData structures."""
    handles = _open_bhav_csv(filepath)
    by_symbol: Dict[str, DaySymbolData] = {}
    try:
        reader = handles[3]
        header = next(reader, None)
        if not header:
            return by_symbol
        col = {h.strip(): i for i, h in enumerate(header)}

        if "FinInstrmTp" in col:
            i_tp = col["FinInstrmTp"]
            i_sym = col["TckrSymb"]
            i_exp = col["XpryDt"]
            i_strk = col["StrkPric"]
            i_opt = col["OptnTp"]
            i_opn = col["OpnPric"]
            i_hgh = col["HghPric"]
            i_lw = col["LwPric"]
            i_cls = col["ClsPric"]
            i_prv = col["PrvsClsgPric"]
            i_und = col["UndrlygPric"]
            i_stl = col["SttlmPric"]
            i_vol = col["TtlTradgVol"]
            i_lot = col["NewBrdLotQty"]

            for row in reader:
                tp = row[i_tp]
                if tp not in ("IDO", "STO", "IDF", "STF"):
                    continue
                sym = row[i_sym]
                exp = row[i_exp]
                opn = _parse_float(row[i_opn])
                cls = _parse_float(row[i_cls])
                und = _parse_float(row[i_und])
                lot = _parse_int(row[i_lot])

                sd = by_symbol.get(sym)
                if sd is None:
                    sd = DaySymbolData(
                        trade_date=trade_date,
                        symbol=sym,
                        underlying_close=und,
                        lot_size=lot,
                        futures_by_expiry={},
                        options_by_expiry={},
                    )
                    by_symbol[sym] = sd
                else:
                    if sd.underlying_close <= 0 and und > 0:
                        sd.underlying_close = und
                    if sd.lot_size <= 0 and lot > 0:
                        sd.lot_size = lot

                if tp in ("IDF", "STF"):
                    sd.futures_by_expiry[exp] = (opn, cls)
                else:
                    opt_tp = row[i_opt]
                    if opt_tp not in ("CE", "PE"):
                        continue
                    strike = _parse_float(row[i_strk])
                    opt_row = OptionRow(
                        symbol=sym,
                        inst_type=tp,
                        expiry=exp,
                        strike=strike,
                        option_type=opt_tp,
                        open=opn,
                        high=_parse_float(row[i_hgh]),
                        low=_parse_float(row[i_lw]),
                        close=cls,
                        prev_close=_parse_float(row[i_prv]),
                        underlying=und,
                        settlement=_parse_float(row[i_stl]),
                        volume=_parse_int(row[i_vol]),
                        lot_size=lot,
                    )
                    exp_map = sd.options_by_expiry.get(exp)
                    if exp_map is None:
                        exp_map = {}
                        sd.options_by_expiry[exp] = exp_map
                    exp_map[(strike, opt_tp)] = opt_row
        else:
            i_tp = col["INSTRUMENT"]
            i_sym = col["SYMBOL"]
            i_exp = col["EXPIRY_DT"]
            i_strk = col["STRIKE_PR"]
            i_opt = col["OPTION_TYP"]
            i_opn = col["OPEN"]
            i_hgh = col["HIGH"]
            i_lw = col["LOW"]
            i_cls = col["CLOSE"]
            i_stl = col.get("SETTLE_PR", col["CLOSE"])
            i_cts = col.get("CONTRACTS")
            i_val = col.get("VAL_INLAKH")
            i_oi = col.get("OPEN_INT")
            i_coi = col.get("CHG_IN_OI")
            i_vol = i_cts if i_cts is not None else i_oi

            oi_gcd: Dict[str, int] = {}
            best_fut: Dict[str, Tuple[int, float]] = {}
            pending_opts: Dict[str, List[Tuple[str, str, float, str, float, float, float, float, float, int]]] = {}

            for row in reader:
                tp = row[i_tp]
                if tp not in ("OPTIDX", "OPTSTK", "FUTIDX", "FUTSTK"):
                    continue
                sym = row[i_sym]
                exp = _normalize_legacy_date(row[i_exp])
                opn = _parse_float(row[i_opn])
                cls = _parse_float(row[i_cls])
                stl = _parse_float(row[i_stl])

                if i_oi is not None:
                    v = abs(_parse_int(row[i_oi]))
                    if v > 0:
                        oi_gcd[sym] = math.gcd(oi_gcd.get(sym, 0), v)
                if i_coi is not None:
                    v = abs(_parse_int(row[i_coi]))
                    if v > 0:
                        oi_gcd[sym] = math.gcd(oi_gcd.get(sym, 0), v)

                sd = by_symbol.get(sym)
                if sd is None:
                    sd = DaySymbolData(
                        trade_date=trade_date,
                        symbol=sym,
                        underlying_close=0.0,
                        lot_size=1,
                        futures_by_expiry={},
                        options_by_expiry={},
                    )
                    by_symbol[sym] = sd

                if tp in ("FUTIDX", "FUTSTK"):
                    sd.futures_by_expiry[exp] = (opn, cls)
                    if sd.underlying_close <= 0 and cls > 0:
                        sd.underlying_close = cls
                    if i_cts is not None and i_val is not None:
                        cts = _parse_int(row[i_cts])
                        val = _parse_float(row[i_val])
                        px = cls if cls > 0 else stl
                        if cts > 0 and val > 0 and px > 0 and (sym not in best_fut or cts > best_fut[sym][0]):
                            best_fut[sym] = (cts, (val * 100000.0) / (cts * px))
                else:
                    opt_tp = row[i_opt]
                    if opt_tp not in ("CE", "PE"):
                        continue
                    strike = _parse_float(row[i_strk])
                    pending_opts.setdefault(sym, []).append((
                        tp, exp, strike, opt_tp, opn,
                        _parse_float(row[i_hgh]), _parse_float(row[i_lw]), cls, stl,
                        _parse_int(row[i_vol]) if i_vol is not None else 0,
                    ))

            for sym, sd in by_symbol.items():
                sym_lot = _resolve_lot_from_gcd_and_est(
                    oi_gcd.get(sym, 0), best_fut[sym][1] if sym in best_fut else 0.0
                )
                sd.lot_size = sym_lot
                for (tp, exp, strike, opt_tp, opn, hgh, lw, cls, stl, vol) in pending_opts.get(sym, ()):
                    opt_row = OptionRow(
                        symbol=sym,
                        inst_type=tp,
                        expiry=exp,
                        strike=strike,
                        option_type=opt_tp,
                        open=opn,
                        high=hgh,
                        low=lw,
                        close=cls,
                        prev_close=cls,
                        underlying=sd.underlying_close,
                        settlement=stl,
                        volume=vol,
                        lot_size=sym_lot,
                    )
                    exp_map = sd.options_by_expiry.get(exp)
                    if exp_map is None:
                        exp_map = {}
                        sd.options_by_expiry[exp] = exp_map
                    exp_map[(strike, opt_tp)] = opt_row
    finally:
        _close_handles(handles)
    return by_symbol


def cache_bhavcopy_file(filepath: str, cache: Optional[PersistentCache] = None) -> bool:
    """Parse and persist a single Bhavcopy file into SQLite cache if not already cached."""
    c = cache if cache is not None else PersistentCache(DEFAULT_CACHE_DB)
    if c.is_day_cached(filepath):
        return False
    dt = _extract_date_from_filename(filepath) or _peek_trade_date(filepath)
    if not dt:
        return False
    day_data = parse_bhavcopy_day(dt, filepath)
    c.put_day(filepath, dt, day_data)
    return True
