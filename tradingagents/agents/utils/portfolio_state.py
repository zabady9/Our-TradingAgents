from datetime import datetime
from typing import Dict, Optional

from pydantic import BaseModel


class Position(BaseModel):
    symbol: str
    qty: float
    avg_entry_price: float
    current_price: float
    market_value: float
    unrealized_pnl: float
    unrealized_pnl_pct: float


class PortfolioSnapshot(BaseModel):
    cash: float
    buying_power: float
    portfolio_value: float
    positions: Dict[str, Position] = {}
    day_pnl: float = 0.0
    day_pnl_pct: float = 0.0
    timestamp: Optional[datetime] = None

    def model_post_init(self, __context):
        if self.timestamp is None:
            object.__setattr__(self, "timestamp", datetime.utcnow())


class ExecutionRecord(BaseModel):
    ticker: str
    trade_date: str
    action: str                          # "Buy" / "Sell" / "Hold"
    signal: str                          # raw PM rating e.g. "Overweight"
    order_id: Optional[str] = None
    shares_requested: float = 0.0
    shares_filled: float = 0.0
    target_price: Optional[float] = None    # entry_price from TraderProposal
    fill_price: Optional[float] = None
    slippage_pct: Optional[float] = None
    stop_loss_order_id: Optional[str] = None
    stop_loss_price: Optional[float] = None
    cash_before: float = 0.0
    cash_after: float = 0.0
    portfolio_value_after: float = 0.0
    status: str = "skipped"             # "filled"/"rejected"/"skipped"/"error"/"analysis_only"
    rejection_reason: Optional[str] = None
    executed_at: Optional[datetime] = None
    is_international: bool = False


class SizingResult(BaseModel):
    shares: float
    dollar_value: float
    risk_dollars: float
    portfolio_value: float


def format_portfolio_context(state: dict, ticker: str) -> str:
    """Return a formatted portfolio context block for injection into agent prompts.

    Returns empty string when no portfolio state is available (analysis-only mode).
    """
    raw = state.get("portfolio_state") if state else None
    if not raw:
        return ""

    snap = PortfolioSnapshot.model_validate(raw)
    lines = [
        "\nPortfolio context:",
        f"- Total value: ${snap.portfolio_value:,.2f} | "
        f"Cash: ${snap.cash:,.2f} | "
        f"Buying power: ${snap.buying_power:,.2f} | "
        f"Today P&L: {snap.day_pnl_pct:+.1%} | "
        f"Open positions: {len(snap.positions)}",
    ]

    existing = snap.positions.get(ticker)
    if existing:
        lines.append(
            f"- Existing {ticker}: {existing.qty} shares "
            f"@ avg ${existing.avg_entry_price:.2f} "
            f"(current P&L: {existing.unrealized_pnl_pct:+.1%})"
        )

    return "\n".join(lines) + "\n"
