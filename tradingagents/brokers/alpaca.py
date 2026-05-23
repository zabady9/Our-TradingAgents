import time
from typing import List, Optional

from tradingagents.brokers.base import BrokerClient, BrokerTimeoutError


class AlpacaBrokerClient(BrokerClient):
    """Alpaca broker integration using alpaca-py SDK.

    Defaults to paper trading. Set paper_trading=False in config only for live money.
    All numeric fields returned by the Alpaca SDK are strings — every value is cast
    to float before use.
    """

    def __init__(self, config: dict):
        try:
            from alpaca.trading.client import TradingClient
            from alpaca.trading.requests import (
                GetOrdersRequest,
                MarketOrderRequest,
                StopOrderRequest,
            )
            from alpaca.trading.enums import (
                OrderSide,
                OrderStatus,
                QueryOrderStatus,
                TimeInForce,
            )
            from alpaca.common.exceptions import APIError
        except ImportError:
            raise ImportError(
                "alpaca-py is required for the Alpaca broker. "
                "Install it with: pip install 'tradingagents[live]'"
            )

        # Stash SDK symbols as instance attributes so methods can reference them
        # without re-importing.
        self._TradingClient = TradingClient
        self._MarketOrderRequest = MarketOrderRequest
        self._StopOrderRequest = StopOrderRequest
        self._GetOrdersRequest = GetOrdersRequest
        self._OrderSide = OrderSide
        self._OrderStatus = OrderStatus
        self._QueryOrderStatus = QueryOrderStatus
        self._TimeInForce = TimeInForce
        self._APIError = APIError

        self._client = TradingClient(
            api_key=config.get("broker_api_key"),
            secret_key=config.get("broker_secret"),
            paper=config.get("paper_trading", True),
            url_override=config.get("broker_base_url"),
        )

    # ------------------------------------------------------------------
    # BrokerClient interface
    # ------------------------------------------------------------------

    def get_account(self) -> "PortfolioSnapshot":
        from tradingagents.agents.utils.portfolio_state import Position, PortfolioSnapshot

        acct = self._client.get_account()

        equity = float(acct.equity)
        last_equity = float(acct.last_equity)
        day_pnl = equity - last_equity
        day_pnl_pct = day_pnl / last_equity if last_equity else 0.0

        positions: dict = {}
        for pos in self._client.get_all_positions():
            positions[pos.symbol] = Position(
                symbol=pos.symbol,
                qty=float(pos.qty),
                avg_entry_price=float(pos.avg_entry_price),
                current_price=float(pos.current_price or 0),
                market_value=float(pos.market_value or 0),
                unrealized_pnl=float(pos.unrealized_pl or 0),
                unrealized_pnl_pct=float(pos.unrealized_plpc or 0),
            )

        return PortfolioSnapshot(
            cash=float(acct.cash),
            buying_power=float(acct.buying_power),
            portfolio_value=float(acct.portfolio_value),
            positions=positions,
            day_pnl=day_pnl,
            day_pnl_pct=day_pnl_pct,
        )

    def get_open_orders(self, ticker: Optional[str] = None) -> List[dict]:
        req = self._GetOrdersRequest(
            status=self._QueryOrderStatus.OPEN,
            symbols=[ticker] if ticker else None,
        )
        orders = self._client.get_orders(req)
        return [
            {
                "id": str(o.id),
                "symbol": o.symbol,
                "type": str(o.type),
                "stop_price": str(o.stop_price),
            }
            for o in orders
        ]

    def place_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        order_type: str,
        limit_price: Optional[float] = None,
        stop_price: Optional[float] = None,
        time_in_force: str = "day",
    ) -> dict:
        alpaca_side = (
            self._OrderSide.BUY if side.lower() == "buy" else self._OrderSide.SELL
        )

        if order_type == "market":
            req = self._MarketOrderRequest(
                symbol=symbol,
                qty=qty,
                side=alpaca_side,
                time_in_force=self._TimeInForce.DAY,
            )
        elif order_type == "stop":
            req = self._StopOrderRequest(
                symbol=symbol,
                qty=qty,
                side=alpaca_side,
                stop_price=stop_price,
                time_in_force=self._TimeInForce.GTC,
            )
        else:
            raise ValueError(
                f"Unsupported order_type: {order_type!r}. Use 'market' or 'stop'."
            )

        order = self._client.submit_order(req)
        return {"id": str(order.id), "status": str(order.status)}

    def cancel_order(self, order_id: str) -> bool:
        try:
            self._client.cancel_order_by_id(order_id)
            return True
        except self._APIError:
            return False

    def wait_for_fill(self, order_id: str, timeout_s: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            order = self._client.get_order_by_id(order_id)
            if order.status == self._OrderStatus.FILLED:
                return {
                    "id": str(order.id),
                    "status": "filled",
                    "fill_price": float(order.filled_avg_price or 0),
                    "filled_qty": float(order.filled_qty or 0),
                }
            time.sleep(0.5)
        raise BrokerTimeoutError(
            f"Order {order_id} was not filled within {timeout_s}s"
        )
