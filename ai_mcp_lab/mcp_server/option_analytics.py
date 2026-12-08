"""Option chain Black-Scholes analytics, technical indicators, and safe quant calculator."""

from __future__ import annotations

import ast
import math
import operator
from typing import Any, Optional


RISK_FREE_RATE = 0.065  # ~6.5% Indian 91-day T-bill proxy


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def bs_price_and_greeks(
    spot: float,
    strike: float,
    t_years: float,
    iv: float,
    option_type: str,
    r: float = RISK_FREE_RATE,
) -> dict[str, float]:
    """Compute Black-Scholes price, delta, gamma, theta (per day), vega."""
    t = max(t_years, 1.0 / (365.0 * 24.0))
    sigma = max(iv, 0.01)
    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (r + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t

    disc = math.exp(-r * t)
    pdf_d1 = _norm_pdf(d1)
    gamma = pdf_d1 / (spot * sigma * sqrt_t)
    vega = spot * pdf_d1 * sqrt_t / 100.0  # per 1% IV change

    if option_type.upper() == "CE":
        price = spot * _norm_cdf(d1) - strike * disc * _norm_cdf(d2)
        delta = _norm_cdf(d1)
        theta_annual = (
            -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) - r * strike * disc * _norm_cdf(d2)
        )
    else:
        price = strike * disc * _norm_cdf(-d2) - spot * _norm_cdf(-d1)
        delta = _norm_cdf(d1) - 1.0
        theta_annual = (
            -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t) + r * strike * disc * _norm_cdf(-d2)
        )

    return {
        "price": round(price, 2),
        "delta": round(delta, 4),
        "gamma": round(gamma, 6),
        "theta": round(theta_annual / 365.0, 2),
        "vega": round(vega, 2),
    }


def implied_volatility(
    market_price: float,
    spot: float,
    strike: float,
    t_years: float,
    option_type: str,
    r: float = RISK_FREE_RATE,
) -> Optional[float]:
    """Solve Black-Scholes implied volatility using bisection (robust across deep ITM/OTM)."""
    if market_price <= 0 or spot <= 0 or strike <= 0:
        return None
    t = max(t_years, 1.0 / (365.0 * 24.0))
    intrinsic = max(0.0, spot - strike) if option_type.upper() == "CE" else max(0.0, strike - spot)
    if market_price <= intrinsic + 0.05:
        return None

    low, high = 0.01, 3.0
    for _ in range(40):
        mid = 0.5 * (low + high)
        est = bs_price_and_greeks(spot, strike, t, mid, option_type, r)["price"]
        if est < market_price:
            low = mid
        else:
            high = mid
        if high - low < 1e-4:
            break
    return round(0.5 * (low + high), 4)


def compute_max_pain(strikes_data: list[dict[str, Any]]) -> Optional[float]:
    """Compute option max-pain strike from CE/PE open interest."""
    if not strikes_data:
        return None
    strikes = [row["strike"] for row in strikes_data]
    best_strike = None
    min_pain = float("inf")
    for expiry_spot in strikes:
        pain = 0.0
        for row in strikes_data:
            k = row["strike"]
            ce_oi = row.get("ce_oi") or 0
            pe_oi = row.get("pe_oi") or 0
            if expiry_spot > k:
                pain += (expiry_spot - k) * ce_oi
            elif expiry_spot < k:
                pain += (k - expiry_spot) * pe_oi
        if pain < min_pain:
            min_pain = pain
            best_strike = k if False else expiry_spot
    return best_strike


def _ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def _rsi(closes: list[float], period: int = 14) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def _atr(candles: list[dict[str, Any]], period: int = 14) -> Optional[float]:
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h = candles[i]["high"]
        l = candles[i]["low"]
        pc = candles[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr_val = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr_val = (atr_val * (period - 1) + tr) / period
    return round(atr_val, 2)


def compute_technicals(
    candles_1m: list[dict[str, Any]],
    intraday_candles: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute exact technical indicators up to sim_time."""
    if not candles_1m:
        return {"error": "No candle data available."}

    closes = [c["close"] for c in candles_1m]
    ema9 = _ema(closes, 9)[-1]
    ema21 = _ema(closes, 21)[-1]
    ema50 = _ema(closes, 50)[-1] if len(closes) >= 50 else None
    rsi14 = _rsi(closes, 14)
    atr14 = _atr(candles_1m, 14)

    last = candles_1m[-1]
    spot = last["close"]

    # Resample 1m to 5m for cleaner intraday swing structure
    candles_5m = []
    for i in range(0, len(candles_1m), 5):
        chunk = candles_1m[i : i + 5]
        if chunk:
            candles_5m.append(
                {
                    "open": chunk[0]["open"],
                    "high": max(x["high"] for x in chunk),
                    "low": min(x["low"] for x in chunk),
                    "close": chunk[-1]["close"],
                }
            )
    closes_5m = [c["close"] for c in candles_5m]
    ema9_5m = _ema(closes_5m, 9)[-1] if len(closes_5m) >= 9 else None
    ema21_5m = _ema(closes_5m, 21)[-1] if len(closes_5m) >= 21 else None
    rsi_5m = _rsi(closes_5m, 14)
    atr_5m = _atr(candles_5m, 14)

    # Intraday metrics (Opening Range 09:15-09:30, Intraday High/Low, VWAP proxy)
    day_high = max((c["high"] for c in intraday_candles), default=spot)
    day_low = min((c["low"] for c in intraday_candles), default=spot)
    day_open = intraday_candles[0]["open"] if intraday_candles else spot

    orb_bars = intraday_candles[:15]
    orb_high = max((c["high"] for c in orb_bars), default=day_high)
    orb_low = min((c["low"] for c in orb_bars), default=day_low)

    # Typical-price average (since NIFTY index spot volume is often 0 in index feed)
    tp_sum = sum((c["high"] + c["low"] + c["close"]) / 3.0 for c in intraday_candles) if intraday_candles else spot
    intraday_twap = tp_sum / len(intraday_candles) if intraday_candles else spot

    # Simple trend classification
    bull_pts = 0
    if spot > ema9:
        bull_pts += 1
    if ema9 > ema21:
        bull_pts += 1
    if ema50 and spot > ema50:
        bull_pts += 1
    if spot > intraday_twap:
        bull_pts += 1
    if spot > orb_high:
        bull_pts += 1

    if bull_pts >= 4:
        regime = "BULLISH"
    elif bull_pts <= 1:
        regime = "BEARISH"
    else:
        regime = "RANGE_OR_MIXED"

    return {
        "as_of": last["timestamp"],
        "spot_close": round(spot, 2),
        "day_open": round(day_open, 2),
        "day_high": round(day_high, 2),
        "day_low": round(day_low, 2),
        "orb_15m_high": round(orb_high, 2),
        "orb_15m_low": round(orb_low, 2),
        "intraday_fair_value_twap": round(intraday_twap, 2),
        "1m_ema9": round(ema9, 2),
        "1m_ema21": round(ema21, 2),
        "1m_ema50": round(ema50, 2) if ema50 is not None else None,
        "1m_rsi14": rsi14,
        "1m_atr14": atr14,
        "5m_ema9": round(ema9_5m, 2) if ema9_5m is not None else None,
        "5m_ema21": round(ema21_5m, 2) if ema21_5m is not None else None,
        "5m_rsi14": rsi_5m,
        "5m_atr14": atr_5m,
        "regime_hint": regime,
        "distance_from_twap_pts": round(spot - intraday_twap, 2),
        "distance_from_day_high_pts": round(day_high - spot, 2),
        "distance_from_day_low_pts": round(spot - day_low, 2),
    }


# Safe AST evaluator for AI Agent's run_quant_calc MCP tool
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_SAFE_FUNCS = {
    "abs": abs,
    "min": min,
    "max": max,
    "round": round,
    "sum": sum,
    "len": len,
    "sqrt": math.sqrt,
    "log": math.log,
    "exp": math.exp,
    "pow": pow,
}


def safe_eval_quant(expression: str, variables: Optional[dict[str, float]] = None) -> dict[str, Any]:
    """Evaluate a mathematical expression safely using an AST whitelist."""
    env: dict[str, Any] = dict(_SAFE_FUNCS)
    if variables:
        for k, v in variables.items():
            if isinstance(v, (int, float, list, tuple)):
                env[str(k)] = v

    def _eval(node: ast.AST) -> Any:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            raise ValueError(f"Unknown variable: {node.id}")
        if isinstance(node, ast.List):
            return [_eval(el) for el in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(_eval(el) for el in node.elts)
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            return _BIN_OPS[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn_name = node.func.id
            if fn_name not in _SAFE_FUNCS:
                raise ValueError(f"Disallowed function: {fn_name}")
            args = [_eval(a) for a in node.args]
            return _SAFE_FUNCS[fn_name](*args)
        raise ValueError(f"Unsupported syntax in expression: {type(node).__name__}")

    tree = ast.parse(expression.strip(), mode="eval")
    result = _eval(tree)
    if isinstance(result, float):
        result = round(result, 6)
    return {"expression": expression, "result": result}
