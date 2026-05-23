from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, List, Optional

if TYPE_CHECKING:
    from tradingagents.agents.utils.portfolio_state import PortfolioSnapshot


class BrokerTimeoutError(Exception):
    """Raised when wait_for_fill() exceeds its timeout."""


class BrokerClient(ABC):
    """Abstract base for all broker integrations."""

    @abstractmethod
    def get_account(self) -> "PortfolioSnapshot": ...

    @abstractmethod
    def get_open_orders(self, ticker: Optional[str] = None) -> List[dict]: ...

    @abstractmethod
    def place_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        order_type: str,
        limit_price: Optional[float] = None,
        stop_price: Optional[float] = None,
        time_in_force: str = "day",
    ) -> dict: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool: ...

    @abstractmethod
    def wait_for_fill(self, order_id: str, timeout_s: float = 30.0) -> dict: ...

    def is_us_ticker(self, symbol: str) -> bool:
        """US tickers have no exchange suffix (no dot). International have .NS, .T, etc."""
        return "." not in symbol
