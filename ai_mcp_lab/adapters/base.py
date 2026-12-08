"""Generic Middle Interface (Canonical Market & Broker Adapter Contract).

Any market/broker backend — Historical Replay MCP, Dhan MCP, or Zerodha Kite MCP —
implements this canonical interface so the AI Trading Agent and UI remain 100% decoupled
from broker-specific schemas and symbol conventions.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class Candle(BaseModel):
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: int = 0


class MarketStatus(BaseModel):
    symbol: str = "NIFTY"
    as_of: str
    mode: Literal["historical_replay", "dhan_live", "kite_live"] = "historical_replay"
    is_market_open: bool
    spot_ltp: float
    day_open: float
    day_high: float
    day_low: float
    prev_close: Optional[float] = None
    day_change_pct: Optional[float] = None
    nearest_expiry: Optional[str] = None
    dte_days: Optional[int] = None


class OptionStrikeRow(BaseModel):
    strike: float
    ce_ltp: Optional[float] = None
    ce_oi: int = 0
    ce_oi_chg: int = 0
    ce_vol: int = 0
    ce_iv: Optional[float] = None
    ce_delta: Optional[float] = None
    ce_theta: Optional[float] = None
    pe_ltp: Optional[float] = None
    pe_oi: int = 0
    pe_oi_chg: int = 0
    pe_vol: int = 0
    pe_iv: Optional[float] = None
    pe_delta: Optional[float] = None
    pe_theta: Optional[float] = None


class OptionChainSnapshot(BaseModel):
    symbol: str = "NIFTY"
    expiry: str
    as_of: str
    spot_ltp: float
    atm_strike: float
    atm_iv: Optional[float] = None
    pcr_oi: Optional[float] = None
    pcr_vol: Optional[float] = None
    max_pain: Optional[float] = None
    total_ce_oi: int = 0
    total_pe_oi: int = 0
    strikes: list[OptionStrikeRow] = Field(default_factory=list)


class NewsItem(BaseModel):
    published_at: str
    title: str
    source: str
    impact: Literal["HIGH", "MEDIUM", "LOW"] = "MEDIUM"
    sentiment_hint: Literal["BULLISH", "BEARISH", "NEUTRAL", "VOLATILE"] = "NEUTRAL"
    granularity: Literal["minute", "day", "calendar"] = "day"
    url: Optional[str] = None


class NewsSnapshot(BaseModel):
    as_of: str
    events_today: list[str] = Field(default_factory=list)
    upcoming_events: list[str] = Field(default_factory=list)
    headlines: list[NewsItem] = Field(default_factory=list)
    lookahead_note: str = "Strictly filtered to events/news <= as_of."


class AISignal(BaseModel):
    """Canonical structured trading signal returned by the AI Agent."""

    timestamp: str
    signal: Literal["BUY", "SELL", "NO_TRADE"]
    option_action: Literal["BUY_CE", "BUY_PE", "SELL_CE", "SELL_PE", "NONE"] = "NONE"
    strike: Optional[float] = None
    expiry: Optional[str] = None
    entry_option_price: Optional[float] = None
    spot_sl: Optional[float] = None
    option_sl_pct: Optional[float] = Field(
        default=None,
        description="Stop loss percentage on option premium (e.g. 25 means exit if option loses 25%).",
    )
    option_target_pct: Optional[float] = Field(
        default=None,
        description="Profit target percentage on option premium (e.g. 50 means exit at +50% gain).",
    )
    spot_target: Optional[float] = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reasoning: str = Field(
        ...,
        description="Clear, concise explanation referencing price action, technicals, option chain, and news.",
    )
    key_factors: list[str] = Field(default_factory=list)


class MarketBrokerAdapter(ABC):
    """Generic Middle Interface implemented by Historical Replay, Dhan MCP, and Kite MCP."""

    adapter_name: str = "base"
    mode: str = "historical_replay"

    @abstractmethod
    async def connect(self) -> None:
        """Initialize connection to the underlying MCP server / broker."""

    @abstractmethod
    async def close(self) -> None:
        """Cleanly shut down MCP sessions/connections."""

    async def set_sim_time(self, timestamp_iso: str) -> None:
        """Set simulation clock for replay adapters (no-op for live brokers)."""
        return None

    @abstractmethod
    async def list_tools(self) -> list[dict[str, Any]]:
        """Return canonical MCP tool schemas exposed to the AI Agent."""

    @abstractmethod
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Invoke a canonical MCP tool by name with JSON arguments."""

    @abstractmethod
    async def health_check(self) -> dict[str, Any]:
        """Return connectivity status, data range, and available tools."""
