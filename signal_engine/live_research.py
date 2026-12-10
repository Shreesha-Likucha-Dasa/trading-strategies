"""Resilient Live Catalyst, NSE F&O Ban, Event Calendar, News RSS & Optional Gemini Research Engine.

Caches all network fetches for 30 minutes in .cache/signal_cache.sqlite (live_research_cache)
and degrades cleanly if offline, rate-limited, or running without GEMINI_API_KEY.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import http.cookiejar
import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple


CACHE_TTL_SEC = 1800  # 30 minutes
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

EARNINGS_RE = re.compile(r"\b(financial\s+result|quarterly\s+result|un\-?audited|audited\s+result|q[1-4]|earnings)\b", re.I)
CATALYST_RULES = [
    ("EARNINGS", re.compile(r"\b(earnings|q[1-4]|results|profit|revenue|margin|guidance|outlook)\b", re.I), 3.0),
    ("RBI / FED / CPI", re.compile(r"\b(rbi|fed|fomc|cpi|inflation|rate\s+cut|rate\s+hike|mpc|gdp|payroll|budget)\b", re.I), 3.0),
    ("M&A / DEAL", re.compile(r"\b(merger|acquisition|acquire|buyback|stake\s+sale|demerger|joint\s+venture|block\s+deal)\b", re.I), 3.5),
    ("REGULATORY / SHOCK", re.compile(r"\b(sebi|fda|usfda|court|penalty|ban|probe|downgrade|upgrade|order\s+win|contract)\b", re.I), 3.5),
    ("VOL / BREAKOUT", re.compile(r"\b(surge|plunge|rally|breakout|slump|jumps|tumbles|52-week|all-time)\b", re.I), 2.0),
]


def _business_days_between(d1_iso: str, d2_iso: str) -> int:
    try:
        a = datetime.strptime(d1_iso[:10], "%Y-%m-%d").date()
        b = datetime.strptime(d2_iso[:10], "%Y-%m-%d").date()
    except ValueError:
        return 999
    if a == b:
        return 0
    step = 1 if b > a else -1
    cur = a
    cnt = 0
    while cur != b and abs(cnt) < 365:
        cur += timedelta(days=step)
        if cur.weekday() < 5:
            cnt += step
    return cnt


def _load_gemini_key() -> str:
    env_k = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if env_k:
        return env_k
    env_path = os.path.join(BASE_DIR, ".env")
    if os.path.isfile(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    if k.strip() == "GEMINI_API_KEY":
                        return v.strip().strip('"').strip("'")
        except Exception:
            pass
    return ""


class LiveResearchEngine:
    """Fetches, caches, and scores live corporate/macro catalysts cleanly with offline fallbacks."""

    def __init__(self, cache_db_path: str) -> None:
        self.db_path = os.path.abspath(cache_db_path)
        self._lock = threading.Lock()
        self._mem_cache: Dict[str, Tuple[float, Any]] = {}

    def _cache_get(self, key: str) -> Optional[Any]:
        now = time.time()
        with self._lock:
            hit = self._mem_cache.get(key)
            if hit and (now - hit[0]) < CACHE_TTL_SEC:
                return hit[1]
            try:
                conn = sqlite3.connect(self.db_path, timeout=15.0)
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS live_research_cache (
                        cache_key TEXT PRIMARY KEY,
                        fetched_at REAL NOT NULL,
                        payload TEXT NOT NULL
                    )
                    """
                )
                row = conn.execute(
                    "SELECT fetched_at, payload FROM live_research_cache WHERE cache_key = ?",
                    (key,),
                ).fetchone()
                conn.close()
                if row and (now - float(row[0])) < CACHE_TTL_SEC:
                    val = json.loads(row[1])
                    self._mem_cache[key] = (float(row[0]), val)
                    return val
            except Exception:
                pass
        return None

    def _cache_put(self, key: str, val: Any) -> None:
        now = time.time()
        with self._lock:
            self._mem_cache[key] = (now, val)
            try:
                os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
                conn = sqlite3.connect(self.db_path, timeout=15.0)
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS live_research_cache (
                        cache_key TEXT PRIMARY KEY,
                        fetched_at REAL NOT NULL,
                        payload TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO live_research_cache (cache_key, fetched_at, payload)
                    VALUES (?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        fetched_at = excluded.fetched_at,
                        payload = excluded.payload
                    """,
                    (key, now, json.dumps(val)),
                )
                conn.commit()
                conn.close()
            except Exception:
                pass

    @staticmethod
    def _http_get(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 6.0) -> Optional[str]:
        req = urllib.request.Request(url, headers={**BROWSER_HEADERS, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception:
            return None

    def fetch_fno_ban_list(self, allow_network: bool = True) -> Dict[str, Any]:
        """Fetch daily NSE F&O Security in Ban list (30-min cached)."""
        ck = "nse_fo_ban"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        if not allow_network:
            return {"banned_symbols": [], "status": "offline-fast", "fetched_at": ""}

        banned: List[str] = []
        status = "live"
        raw = self._http_get("https://nsearchives.nseindia.com/content/fo/fo_secban.csv", timeout=2.8)
        if raw:
            for line in raw.splitlines():
                s = line.strip()
                if not s or "Securities in Ban" in s:
                    continue
                parts = [p.strip().upper() for p in s.split(",") if p.strip()]
                if len(parts) >= 2 and parts[0].isdigit():
                    banned.append(parts[1])
                elif len(parts) == 1 and parts[0].isalnum() and len(parts[0]) >= 2:
                    banned.append(parts[0])
        else:
            status = "unavailable"

        out = {"banned_symbols": sorted(set(banned)), "status": status, "fetched_at": datetime.now().strftime("%H:%M")}
        self._cache_put(ck, out)
        return out

    def fetch_nse_event_calendar(self, allow_network: bool = True) -> Dict[str, List[Dict[str, str]]]:
        """Fetch NSE corporate event calendar via warm-up session cookie."""
        ck = "nse_event_calendar"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        if not allow_network:
            return {}

        events_by_sym: Dict[str, List[Dict[str, str]]] = {}
        try:
            cj = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
            opener.addheaders = [(k, v) for k, v in BROWSER_HEADERS.items()]
            with opener.open("https://www.nseindia.com", timeout=2.8) as _:
                pass
            with opener.open(
                urllib.request.Request(
                    "https://www.nseindia.com/api/event-calendar",
                    headers={**BROWSER_HEADERS, "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-event-calendar"},
                ),
                timeout=3.0,
            ) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, list):
                for item in data:
                    sym = str(item.get("symbol") or "").strip().upper()
                    dt_raw = str(item.get("date") or "").strip()
                    purp = str(item.get("purpose") or item.get("bm_desc") or "").strip()
                    if not sym or not dt_raw:
                        continue
                    iso_dt = self._parse_nse_event_date(dt_raw)
                    if not iso_dt:
                        continue
                    events_by_sym.setdefault(sym, []).append({
                        "date": iso_dt,
                        "purpose": purp or "Board Meeting",
                        "is_earnings": bool(EARNINGS_RE.search(purp)),
                        "source": "NSE Event Calendar",
                    })
        except Exception:
            pass

        self._cache_put(ck, events_by_sym)
        return events_by_sym

    @staticmethod
    def _parse_nse_event_date(raw: str) -> Optional[str]:
        s = raw.strip()
        for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y"):
            try:
                return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
        return None

    def _fetch_yahoo_earnings(self, symbol: str) -> Optional[Dict[str, Any]]:
        if symbol in {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}:
            return None
        ck = f"yf_earn_{symbol}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached
        url = f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(symbol)}.NS?modules=calendarEvents"
        raw = self._http_get(url, timeout=2.8)
        res = None
        if raw:
            try:
                j = json.loads(raw)
                cal = ((j.get("quoteSummary") or {}).get("result") or [{}])[0].get("calendarEvents") or {}
                edates = ((cal.get("earnings") or {}).get("earningsDate") or [])
                if edates:
                    ts = edates[0].get("raw")
                    fmt = edates[0].get("fmt")
                    if fmt and len(fmt) == 10:
                        res = {"date": fmt, "purpose": "Quarterly Earnings (Yahoo Finance)", "is_earnings": True, "source": "Yahoo Finance"}
                    elif ts:
                        res = {"date": datetime.utcfromtimestamp(int(ts)).strftime("%Y-%m-%d"), "purpose": "Quarterly Earnings (Yahoo Finance)", "is_earnings": True, "source": "Yahoo Finance"}
            except Exception:
                res = None
        self._cache_put(ck, res or {})
        return res

    def fetch_news_headlines(self, symbol: str) -> List[Dict[str, Any]]:
        """Fetch live stock & India macro headlines via Google News RSS & Yahoo Finance RSS."""
        ck = f"news_{symbol}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached

        headlines: List[Dict[str, Any]] = []
        seen_titles = set()

        queries = [f"{symbol}+NSE+stock+India", "RBI+India+Fed+CPI+Nifty+markets"]
        urls = [
            f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(q)}&hl=en-IN&gl=IN&ceid=IN:en"
            for q in queries
        ]
        if symbol not in {"NIFTY", "BANKNIFTY", "FINNIFTY"}:
            urls.append(f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.parse.quote(symbol)}.NS&region=IN&lang=en-US")

        fetched_xmls: List[Tuple[int, Optional[str]]] = []
        with ThreadPoolExecutor(max_workers=len(urls)) as ex:
            futs = [(idx_u, ex.submit(self._http_get, url, None, 2.8)) for idx_u, url in enumerate(urls)]
            for idx_u, fut in futs:
                try:
                    fetched_xmls.append((idx_u, fut.result()))
                except Exception:
                    fetched_xmls.append((idx_u, None))

        for idx_u, xml_txt in fetched_xmls:
            if not xml_txt:
                continue
            try:
                root = ET.fromstring(xml_txt)
                items = root.findall(".//item")[:6]
                for it in items:
                    title = (it.findtext("title") or "").strip()
                    link = (it.findtext("link") or "").strip()
                    pub = (it.findtext("pubDate") or "").strip()
                    src = (it.findtext("source") or ("Macro RSS" if idx_u == 1 else "News RSS")).strip()
                    norm_t = title.lower()
                    if not title or norm_t in seen_titles:
                        continue
                    seen_titles.add(norm_t)

                    tag = "MACRO" if idx_u == 1 else "NEWS"
                    impact = 1.0
                    for lbl, pat, pts in CATALYST_RULES:
                        if pat.search(title):
                            tag = lbl
                            impact = pts
                            break
                    headlines.append({
                        "title": title,
                        "url": link,
                        "published": pub[:22],
                        "source": src,
                        "tag": tag,
                        "impact": impact,
                        "is_macro": idx_u == 1,
                    })
            except Exception:
                continue

        headlines.sort(key=lambda h: (-float(h.get("impact") or 0.0), h.get("is_macro", False)))
        headlines = headlines[:10]
        self._cache_put(ck, headlines)
        return headlines

    def _optional_gemini_synthesis(
        self,
        symbol: str,
        quant_summary: Dict[str, Any],
        headlines: List[Dict[str, Any]],
        event_info: Optional[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        api_key = _load_gemini_key()
        if not api_key:
            return None
        ck = f"gemini_{symbol}_{date.today().isoformat()}"
        cached = self._cache_get(ck)
        if cached is not None:
            return cached

        prompt = (
            f"Analyze NSE F&O stock {symbol} for Long vs Short ATM Straddle trading today.\n"
            f"Metrics: {json.dumps(quant_summary)}\n"
            f"Upcoming event: {json.dumps(event_info)}\n"
            f"Top headlines: {json.dumps([h['title'] for h in headlines[:6]])}\n"
            "Return ONLY compact JSON with keys: catalyst_adj (int -4 to +4), thesis_bullets (list of 3 short strings), risk_flag (short string)."
        )
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }).encode("utf-8")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={urllib.parse.quote(api_key)}"
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=4.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            txt = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(txt)
            if isinstance(parsed, dict):
                self._cache_put(ck, parsed)
                return parsed
        except Exception:
            return None
        return None

    def research_symbol(
        self,
        symbol: str,
        as_of_date: str,
        target_cal_dte: int,
        quant_metrics: Optional[Dict[str, Any]] = None,
        fetch_news: bool = True,
        progress_callback: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Run full F&O ban, NSE/Yahoo event calendar, RSS catalyst, and optional Gemini dossier."""
        sym = symbol.strip().upper()
        if progress_callback:
            progress_callback(40, 100, f"Checking NSE F&O Ban, Event Calendar & News for {sym}..." if fetch_news else f"Loading cached calendar for {sym}...")

        with ThreadPoolExecutor(max_workers=3) as ex:
            fut_ban = ex.submit(self.fetch_fno_ban_list, fetch_news)
            fut_cal = ex.submit(self.fetch_nse_event_calendar, fetch_news)
            fut_news = ex.submit(self.fetch_news_headlines, sym) if fetch_news else None
            ban_info = fut_ban.result()
            cal = fut_cal.result()
            headlines = fut_news.result() if fut_news is not None else []

        is_banned = sym in set(ban_info.get("banned_symbols") or [])

        sym_events = [e for e in (cal.get(sym) or []) if e["date"] >= as_of_date]
        sym_events.sort(key=lambda e: e["date"])

        # Fallback to Yahoo earnings if NSE event calendar empty/offline
        if not sym_events and fetch_news:
            if progress_callback:
                progress_callback(68, 100, f"Checking Yahoo Finance earnings dates for {sym}...")
            yf = self._fetch_yahoo_earnings(sym)
            if yf and yf.get("date") and yf["date"] >= as_of_date:
                sym_events.append(yf)

        next_earn = next((e for e in sym_events if e.get("is_earnings")), sym_events[0] if sym_events else None)
        td_to_event: Optional[int] = None
        cal_to_event: Optional[int] = None
        if next_earn:
            td_to_event = _business_days_between(as_of_date, next_earn["date"])
            try:
                cal_to_event = (
                    datetime.strptime(next_earn["date"], "%Y-%m-%d").date()
                    - datetime.strptime(as_of_date[:10], "%Y-%m-%d").date()
                ).days
            except ValueError:
                cal_to_event = td_to_event

        # Deterministic Catalyst Scoring (Pillar 4: 0-20 pts Long, 0-25 pts Short)
        long_cat_pts = 8.0   # Base neutral without earnings shock
        short_cat_pts = 22.0 # Base clean calendar
        long_veto: Optional[str] = None
        short_veto: Optional[str] = None
        exit_mandate: Optional[str] = None
        notes: List[str] = []

        if is_banned:
            long_veto = f"Hard Veto: {sym} is in NSE F&O Ban"
            short_veto = long_veto
            long_cat_pts = 0.0
            short_cat_pts = 0.0

        if next_earn and td_to_event is not None:
            ev_lbl = f"{next_earn['purpose']} on {next_earn['date']} ({td_to_event} TD)"
            if 0 <= td_to_event <= 1:
                long_veto = f"Hard Veto: Earnings/Event Imminent ({next_earn['date']}) — IV Crush Risk"
                short_veto = f"Hard Veto: Event inside Short Window ({next_earn['date']})"
                long_cat_pts = 0.0
                short_cat_pts = 0.0
                notes.append(ev_lbl)
            elif next_earn.get("is_earnings") and 7 <= td_to_event <= 12:
                long_cat_pts = min(20.0, long_cat_pts + 8.0)
                exit_mandate = f"MANDATORY EXIT: 15:15 BEFORE RESULTS ({next_earn['date']})"
                notes.append(f"Pre-Earnings Vega Ramp Window: {ev_lbl}")
                if cal_to_event is not None and cal_to_event <= max(14, target_cal_dte):
                    short_veto = f"Hard Veto: Earnings inside Short Holding Window ({next_earn['date']})"
                    short_cat_pts = 2.0
            elif cal_to_event is not None and cal_to_event <= max(14, target_cal_dte):
                short_veto = f"Hard Veto: Corporate Event on {next_earn['date']} inside Short Window"
                short_cat_pts = min(short_cat_pts, 5.0)
                notes.append(f"Upcoming event: {ev_lbl}")
            else:
                notes.append(f"Next event: {ev_lbl}")
        else:
            notes.append("No near-term earnings in NSE/Yahoo event calendar")

        stock_news = [h for h in headlines if not h.get("is_macro")]
        macro_news = [h for h in headlines if h.get("is_macro")]
        high_imp_stock = [h for h in stock_news if float(h.get("impact") or 0) >= 3.0]
        high_imp_macro = [h for h in macro_news if float(h.get("impact") or 0) >= 3.0]

        if not long_veto:
            news_boost = min(5.0, len(high_imp_stock) * 2.0 + min(2.0, len(high_imp_macro) * 1.0))
            long_cat_pts = min(20.0, long_cat_pts + news_boost)
        if not short_veto and high_imp_stock:
            short_cat_pts = max(8.0, short_cat_pts - min(8.0, len(high_imp_stock) * 2.5))

        gemini = None
        if fetch_news and _load_gemini_key() and not is_banned:
            gemini = self._optional_gemini_synthesis(sym, quant_metrics or {}, headlines, next_earn)
            if gemini and isinstance(gemini.get("catalyst_adj"), (int, float)):
                adj = max(-4.0, min(4.0, float(gemini["catalyst_adj"])))
                if not long_veto:
                    long_cat_pts = max(0.0, min(20.0, long_cat_pts + adj))

        return {
            "symbol": sym,
            "is_banned": is_banned,
            "ban_status": ban_info.get("status", "unknown"),
            "next_event": next_earn,
            "td_to_event": td_to_event,
            "cal_to_event": cal_to_event,
            "exit_mandate": exit_mandate,
            "long_catalyst_pts": round(long_cat_pts, 1),
            "short_catalyst_pts": round(short_cat_pts, 1),
            "long_veto": long_veto,
            "short_veto": short_veto,
            "notes": notes,
            "headlines": headlines,
            "gemini": gemini,
        }
