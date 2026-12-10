"""Flagship Straddle Conviction Signal & Validation Engine (Sibling to app_v3_1.py)."""

from .store import SignalDataStore, SIGNAL_CACHE_DB, trim_heap
from .scoring import (
    evaluate_signal_row,
    score_long_straddle,
    score_short_straddle,
    LONG_THRESHOLD_DEFAULT,
)
from .live_research import LiveResearchEngine
from .backtest import SignalBacktester, build_live_signal_analysis, scan_live_universe
from .exporter import build_signal_excel_workbook
from .bhav_sync import sync_missing_bhavcopies

__all__ = [
    "SignalDataStore",
    "SIGNAL_CACHE_DB",
    "trim_heap",
    "evaluate_signal_row",
    "score_long_straddle",
    "score_short_straddle",
    "LONG_THRESHOLD_DEFAULT",
    "LiveResearchEngine",
    "SignalBacktester",
    "build_live_signal_analysis",
    "scan_live_universe",
    "build_signal_excel_workbook",
    "sync_missing_bhavcopies",
]
