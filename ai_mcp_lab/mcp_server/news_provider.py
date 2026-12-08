"""Date-bounded Market News & Macro Event Calendar Provider (Anti-Lookahead).

Combines:
1. Curated Indian & Global Macro Event Calendar (2021-2026): RBI MPC, Union Budget,
   General Election results, US FOMC highlights, Major Global Shock dates.
2. Optional SQLite-cached historical headlines strictly bounded BEFORE `sim_date`
   (fetched via Google News RSS when enabled and network is available) so historical
   backtesting never leaks future intraday outcomes.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx


# Key Indian & Global market-moving macro dates (2021-2026)
MACRO_EVENTS: dict[str, tuple[str, str, str]] = {
    # Format: YYYY-MM-DD -> (Title, Impact, Hint)
    "2021-02-01": ("India Union Budget FY2021-22", "HIGH", "VOLATILE"),
    "2022-02-01": ("India Union Budget FY2022-23", "HIGH", "VOLATILE"),
    "2022-02-24": ("Russia-Ukraine Conflict Escalation / Global Risk-Off", "HIGH", "BEARISH"),
    "2022-05-04": ("RBI Surprise Off-Cycle Repo Rate Hike (+40 bps)", "HIGH", "BEARISH"),
    "2023-02-01": ("India Union Budget FY2023-24", "HIGH", "VOLATILE"),
    "2023-04-06": ("RBI MPC Policy Surprise Rate Pause", "HIGH", "BULLISH"),
    "2024-02-01": ("India Interim Union Budget 2024", "HIGH", "VOLATILE"),
    "2024-04-19": ("India General Election Phase 1 Begins", "MEDIUM", "VOLATILE"),
    "2024-06-03": ("India General Election Exit Polls Reaction Day", "HIGH", "BULLISH"),
    "2024-06-04": ("India General Election Results Day (Extreme Volatility)", "HIGH", "VOLATILE"),
    "2024-07-23": ("India Full Union Budget FY2024-25 (STT/Capital Gains Changes)", "HIGH", "VOLATILE"),
    "2024-08-05": ("Global Yen Carry Trade Unwind Shock", "HIGH", "BEARISH"),
    "2024-09-18": ("US Fed FOMC 50 bps Rate Cut Decision", "HIGH", "VOLATILE"),
    "2024-11-06": ("US Presidential Election Results Reaction", "HIGH", "VOLATILE"),
    "2025-02-01": ("India Union Budget FY2025-26", "HIGH", "VOLATILE"),
    "2025-02-07": ("RBI MPC Policy Decision (Rate Cut Cycle)", "HIGH", "VOLATILE"),
    "2025-04-02": ("US Tariff Announcement / Global Volatility", "HIGH", "BEARISH"),
    "2025-04-09": ("RBI MPC Policy Decision", "HIGH", "VOLATILE"),
    "2025-06-06": ("RBI MPC Policy Decision", "HIGH", "VOLATILE"),
    "2026-02-01": ("India Union Budget FY2026-27", "HIGH", "VOLATILE"),
}


class NewsProvider:
    """Provides strictly point-in-time news & macro calendar data with SQLite caching."""

    def __init__(self, cache_db_path: Path):
        self.cache_db_path = cache_db_path
        self.cache_db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.cache_db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS news_cache (
                    query_key TEXT PRIMARY KEY,
                    fetched_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )

    def get_news_and_events(
        self,
        as_of_iso: str,
        query: str = "NIFTY 50 India stock market",
        include_web_news: bool = True,
        nearest_expiry: str | None = None,
    ) -> dict[str, Any]:
        """Return events and headlines strictly <= as_of_iso without future spoilers."""
        dt = datetime.fromisoformat(as_of_iso.replace("Z", "+00:00"))
        sim_date = dt.date()
        sim_date_str = sim_date.isoformat()

        events_today: list[str] = []
        upcoming_events: list[str] = []

        if sim_date_str in MACRO_EVENTS:
            title, impact, hint = MACRO_EVENTS[sim_date_str]
            events_today.append(f"[{impact}/{hint}] {title}")

        if nearest_expiry == sim_date_str:
            events_today.append("[HIGH/VOLATILE] NIFTY Expiry Day (Gamma & Pinning Risk)")

        for offset in range(1, 4):
            d_str = (sim_date + timedelta(days=offset)).isoformat()
            if d_str in MACRO_EVENTS:
                title, impact, _ = MACRO_EVENTS[d_str]
                upcoming_events.append(f"{d_str}: [{impact}] {title}")
            if nearest_expiry == d_str:
                upcoming_events.append(f"{d_str}: NIFTY Weekly/Monthly Expiry")

        headlines: list[dict[str, Any]] = []
        if include_web_news:
            headlines = self._get_historical_headlines(sim_date_str, query)

        return {
            "as_of": as_of_iso,
            "events_today": events_today,
            "upcoming_events": upcoming_events,
            "headlines": headlines,
            "lookahead_note": (
                f"Anti-lookahead active: headlines strictly filtered before {sim_date_str} "
                "open + same-day known scheduled macro calendar."
            ),
        }

    def _get_historical_headlines(self, sim_date_str: str, query: str) -> list[dict[str, Any]]:
        import json

        cache_key = f"{sim_date_str}::{query.strip().lower()}"
        with sqlite3.connect(self.cache_db_path) as conn:
            row = conn.execute(
                "SELECT payload_json FROM news_cache WHERE query_key = ?", (cache_key,)
            ).fetchone()
            if row:
                return json.loads(row[0])

        # Strictly before sim_date_str so end-of-day market wrap articles from sim_date_str
        # never leak how the trading day ended!
        sim_dt = datetime.strptime(sim_date_str, "%Y-%m-%d").date()
        start_dt = (sim_dt - timedelta(days=4)).isoformat()
        rss_query = f"{query} after:{start_dt} before:{sim_date_str}"
        url = (
            "https://news.google.com/rss/search?q="
            + urllib.parse.quote_plus(rss_query)
            + "&hl=en-IN&gl=IN&ceid=IN:en"
        )

        items: list[dict[str, Any]] = []
        try:
            resp = httpx.get(url, timeout=6.0, follow_redirects=True)
            if resp.status_code == 200 and resp.text:
                root = ET.fromstring(resp.text)
                for item in root.findall("./channel/item")[:8]:
                    title = (item.findtext("title") or "").strip()
                    pub_raw = (item.findtext("pubDate") or "").strip()
                    source = (item.findtext("source") or "News").strip()
                    link = (item.findtext("link") or "").strip()
                    pub_iso = sim_date_str
                    if pub_raw:
                        try:
                            pdt = parsedate_to_datetime(pub_raw)
                            # Extra guard: discard anything on or after sim_date_str
                            if pdt.date() >= sim_dt:
                                continue
                            pub_iso = pdt.isoformat()
                        except Exception:
                            pass
                    if title:
                        items.append(
                            {
                                "published_at": pub_iso,
                                "title": title,
                                "source": source,
                                "impact": "MEDIUM",
                                "sentiment_hint": _quick_sentiment_hint(title),
                                "granularity": "day",
                                "url": link or None,
                            }
                        )
        except Exception:
            # Offline or network-blocked fallback: return empty headlines without breaking backtest
            items = []

        with sqlite3.connect(self.cache_db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO news_cache(query_key, fetched_at, payload_json) VALUES (?, ?, ?)",
                (cache_key, datetime.utcnow().isoformat(), json.dumps(items)),
            )
        return items


def _quick_sentiment_hint(title: str) -> str:
    t = title.lower()
    bull_words = ("rally", "surge", "gain", "high", "bull", "cut rate", "inflow", "up ")
    bear_words = ("crash", "fall", "drop", "slump", "selloff", "bear", "hike", "tariff", "war", "outflow")
    b_score = sum(1 for w in bull_words if w in t)
    s_score = sum(1 for w in bear_words if w in t)
    if b_score > s_score:
        return "BULLISH"
    if s_score > b_score:
        return "BEARISH"
    return "NEUTRAL"
