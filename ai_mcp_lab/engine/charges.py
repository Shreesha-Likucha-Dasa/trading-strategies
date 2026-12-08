"""Isolated Zerodha 2026 F&O Options charge calculator & historical NIFTY lot sizes."""

from __future__ import annotations

from dataclasses import dataclass


BROKERAGE_PER_ORDER = 20.0
STT_SELL_RATE = 0.0015         # 0.15% on sell-side option premium
NSE_TXN_RATE = 0.0003503       # 0.03503% on total option premium turnover
NSE_IPFT_RATE = 0.000005       # 0.0005% on option premium turnover
SEBI_RATE = 0.000001           # 0.0001% on total turnover
STAMP_BUY_RATE = 0.00003       # 0.003% on buy-side value
GST_RATE = 0.18                # 18% on (Brokerage + Exchange Txn + IPFT + SEBI)


def get_nifty_lot_size(trade_date: str) -> int:
    """Return historical NSE NIFTY F&O lot size for a YYYY-MM-DD date.

    NSE transitions:
    - Before 2021-07-01: 75
    - 2021-07-01 to 2024-04-25: 50
    - 2024-04-26 to 2024-11-20: 25
    - 2024-11-21 to 2025-12-30: 75
    - 2025-12-31 onwards: 65 (or 75 depending on circular; 65 effective Dec 31, 2025)
    """
    if trade_date < "2021-07-01":
        return 75
    if trade_date < "2024-04-26":
        return 50
    if trade_date < "2024-11-21":
        return 25
    if trade_date < "2025-12-31":
        return 75
    return 65


@dataclass(frozen=True)
class OptionChargeBreakdown:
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


def calculate_option_trade_charges(
    entry_price: float,
    exit_price: float,
    qty: int,
    *,
    is_buy_entry: bool = True,
    expired_worthless: bool = False,
) -> OptionChargeBreakdown:
    """Calculate exact Zerodha round-trip charges for a single-leg option trade."""
    if is_buy_entry:
        buy_val = entry_price * qty
        sell_val = exit_price * qty
    else:
        sell_val = entry_price * qty
        buy_val = exit_price * qty

    turnover = buy_val + sell_val
    orders = 1 if expired_worthless else 2

    brokerage = orders * BROKERAGE_PER_ORDER
    stt = sell_val * STT_SELL_RATE
    exchange_txn = turnover * NSE_TXN_RATE
    ipft = turnover * NSE_IPFT_RATE
    sebi_charges = turnover * SEBI_RATE
    stamp_duty = buy_val * STAMP_BUY_RATE
    gst = (brokerage + exchange_txn + ipft + sebi_charges) * GST_RATE
    total = brokerage + stt + exchange_txn + ipft + sebi_charges + stamp_duty + gst

    return OptionChargeBreakdown(
        brokerage=brokerage,
        stt=stt,
        exchange_txn=exchange_txn,
        ipft=ipft,
        sebi_charges=sebi_charges,
        stamp_duty=stamp_duty,
        gst=gst,
        total=total,
    )
