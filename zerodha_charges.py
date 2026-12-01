"""Zerodha F&O Options brokerage, statutory taxes, and margin estimator."""

from dataclasses import dataclass


@dataclass(frozen=True)
class ZerodhaCostBreakdown:
    """Itemized Zerodha F&O options transaction cost for a round-trip trade."""

    brokerage: float
    stt: float
    exchange_txn: float
    ipft: float
    sebi_charges: float
    stamp_duty: float
    gst: float
    total: float

    def to_dict(self) -> dict[str, float]:
        return {
            "brokerage": round(self.brokerage, 2),
            "stt": round(self.stt, 2),
            "exchange_txn": round(self.exchange_txn, 2),
            "ipft": round(self.ipft, 2),
            "sebi_charges": round(self.sebi_charges, 2),
            "stamp_duty": round(self.stamp_duty, 2),
            "gst": round(self.gst, 2),
            "total": round(self.total, 2),
        }


# Zerodha NSE F&O Options statutory & brokerage rates (2026)
BROKERAGE_PER_ORDER = 20.0        # Flat Rs 20 per executed order
STT_SELL_RATE = 0.0015            # 0.15% on sell-side option premium (effective Apr 2026)
NSE_TXN_RATE = 0.0003503          # 0.03503% on total option premium turnover
NSE_IPFT_RATE = 0.000005          # Rs 50 per crore (0.0005%) on option premium turnover
SEBI_RATE = 0.000001              # Rs 10 per crore on total turnover
STAMP_BUY_RATE = 0.00003          # 0.003% on buy-side value
GST_RATE = 0.18                   # 18% on (Brokerage + Exchange Txn + IPFT + SEBI)
EST_MARGIN_PCT = 0.22             # ~22% SPAN + Exposure margin estimate on straddle notional


def calculate_straddle_charges(
    sell_ce: float,
    sell_pe: float,
    buy_ce: float,
    buy_pe: float,
    qty: int,
    *,
    ce_expired_worthless: bool = False,
    pe_expired_worthless: bool = False,
) -> ZerodhaCostBreakdown:
    """Compute Zerodha round-trip charges for a short straddle (2 sell entries + 2 buy exits).

    Args:
        sell_ce: CE entry sell price per unit.
        sell_pe: PE entry sell price per unit.
        buy_ce: CE exit buy price per unit.
        buy_pe: PE exit buy price per unit.
        qty: Total traded quantity (lots * lot_size).
        ce_expired_worthless: True if CE expired at 0 on expiry (no exit buy order needed).
        pe_expired_worthless: True if PE expired at 0 on expiry (no exit buy order needed).
    """
    sell_val = (sell_ce + sell_pe) * qty
    buy_val = (buy_ce + buy_pe) * qty
    turnover = sell_val + buy_val

    orders = 2  # 2 entry sell orders (CE + PE)
    if not ce_expired_worthless:
        orders += 1
    if not pe_expired_worthless:
        orders += 1

    brokerage = orders * BROKERAGE_PER_ORDER
    stt = sell_val * STT_SELL_RATE
    exchange_txn = turnover * NSE_TXN_RATE
    ipft = turnover * NSE_IPFT_RATE
    sebi_charges = turnover * SEBI_RATE
    stamp_duty = buy_val * STAMP_BUY_RATE
    gst = (brokerage + exchange_txn + ipft + sebi_charges) * GST_RATE
    total = brokerage + stt + exchange_txn + ipft + sebi_charges + stamp_duty + gst

    return ZerodhaCostBreakdown(
        brokerage=brokerage,
        stt=stt,
        exchange_txn=exchange_txn,
        ipft=ipft,
        sebi_charges=sebi_charges,
        stamp_duty=stamp_duty,
        gst=gst,
        total=total,
    )


def estimate_straddle_margin(strike: float, qty: int) -> float:
    """Estimate approximate SPAN + Exposure margin required in Zerodha for 1 short straddle."""
    return round(strike * qty * EST_MARGIN_PCT, 2)
