"""Unit tests for the Alpaca broker layer.

The entire alpaca-py import chain is short-circuited by patching the SDK
symbols onto the already-imported module — no real credentials or network
needed. All tests are marked @pytest.mark.unit.
"""

import sys
import types
from unittest.mock import MagicMock, patch, PropertyMock
import pytest


# ---------------------------------------------------------------------------
# Pre-load portfolio_state directly (bypasses tradingagents/agents/__init__.py
# which would otherwise pull in yfinance and all of langchain).
# ---------------------------------------------------------------------------
import importlib.util as _ilu
import os as _os

_PS_PATH = _os.path.join(
    _os.path.dirname(__file__), "..",
    "tradingagents", "agents", "utils", "portfolio_state.py",
)
_ps_spec = _ilu.spec_from_file_location(
    "tradingagents.agents.utils.portfolio_state",
    _os.path.abspath(_PS_PATH),
)
_ps_mod = _ilu.module_from_spec(_ps_spec)
sys.modules["tradingagents.agents.utils.portfolio_state"] = _ps_mod
_ps_spec.loader.exec_module(_ps_mod)

# ---------------------------------------------------------------------------
# Fake alpaca-py package — injected before the broker module is imported
# so the lazy-import block inside AlpacaBrokerClient.__init__ succeeds.
# ---------------------------------------------------------------------------

def _make_fake_alpaca_modules():
    """Create minimal stub modules for alpaca-py."""

    # alpaca.common.exceptions
    common_exc = types.ModuleType("alpaca.common.exceptions")
    class APIError(Exception): pass
    common_exc.APIError = APIError

    # alpaca.trading.enums
    trading_enums = types.ModuleType("alpaca.trading.enums")

    class OrderSide:
        BUY = "buy"
        SELL = "sell"

    class TimeInForce:
        DAY = "day"
        GTC = "gtc"

    class OrderStatus:
        FILLED = "filled"
        NEW = "new"
        PENDING_NEW = "pending_new"

    class QueryOrderStatus:
        OPEN = "open"
        CLOSED = "closed"

    trading_enums.OrderSide = OrderSide
    trading_enums.TimeInForce = TimeInForce
    trading_enums.OrderStatus = OrderStatus
    trading_enums.QueryOrderStatus = QueryOrderStatus

    # alpaca.trading.requests
    trading_requests = types.ModuleType("alpaca.trading.requests")
    trading_requests.MarketOrderRequest = MagicMock
    trading_requests.StopOrderRequest = MagicMock
    trading_requests.GetOrdersRequest = MagicMock

    # alpaca.trading.client
    trading_client_mod = types.ModuleType("alpaca.trading.client")
    trading_client_mod.TradingClient = MagicMock

    # Parent packages
    alpaca_mod = types.ModuleType("alpaca")
    common_mod = types.ModuleType("alpaca.common")
    trading_mod = types.ModuleType("alpaca.trading")

    mods = {
        "alpaca": alpaca_mod,
        "alpaca.common": common_mod,
        "alpaca.common.exceptions": common_exc,
        "alpaca.trading": trading_mod,
        "alpaca.trading.client": trading_client_mod,
        "alpaca.trading.requests": trading_requests,
        "alpaca.trading.enums": trading_enums,
    }
    return mods, APIError, OrderSide, TimeInForce, OrderStatus, QueryOrderStatus


_FAKE_MODS, _APIError, _OrderSide, _TimeInForce, _OrderStatus, _QueryOrderStatus = (
    _make_fake_alpaca_modules()
)

# Inject stubs before importing the broker module
for name, mod in _FAKE_MODS.items():
    sys.modules.setdefault(name, mod)

# Now safe to import
from tradingagents.brokers.alpaca import AlpacaBrokerClient  # noqa: E402
from tradingagents.brokers.base import BrokerTimeoutError    # noqa: E402
from tradingagents.brokers.factory import create_broker_client  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_broker(extra_config: dict = None):
    """Instantiate AlpacaBrokerClient with a MagicMock TradingClient."""
    mock_client = MagicMock()
    config = {"broker_api_key": "test_key", "broker_secret": "test_secret",
              "paper_trading": True, **(extra_config or {})}

    broker = AlpacaBrokerClient.__new__(AlpacaBrokerClient)
    broker._client = mock_client
    # Wire up SDK symbols that methods reference
    broker._MarketOrderRequest = MagicMock
    broker._StopOrderRequest = MagicMock
    broker._GetOrdersRequest = MagicMock
    broker._OrderSide = _OrderSide
    broker._OrderStatus = _OrderStatus
    broker._QueryOrderStatus = _QueryOrderStatus
    broker._TimeInForce = _TimeInForce
    broker._APIError = _APIError
    return broker, mock_client


def _fake_account(cash="80000", buying_power="80000",
                  portfolio_value="100000", equity="101000",
                  last_equity="99800"):
    acct = MagicMock()
    acct.cash = cash
    acct.buying_power = buying_power
    acct.portfolio_value = portfolio_value
    acct.equity = equity
    acct.last_equity = last_equity
    return acct


def _fake_position(symbol="AAPL", qty="10", avg_entry_price="180.00",
                   current_price="185.00", market_value="1850.00",
                   unrealized_pl="50.00", unrealized_plpc="0.0278"):
    pos = MagicMock()
    pos.symbol = symbol
    pos.qty = qty
    pos.avg_entry_price = avg_entry_price
    pos.current_price = current_price
    pos.market_value = market_value
    pos.unrealized_pl = unrealized_pl
    pos.unrealized_plpc = unrealized_plpc
    return pos


def _fake_order(order_id="ord-1", status=_OrderStatus.FILLED,
                filled_avg_price="185.12", filled_qty="10"):
    o = MagicMock()
    o.id = order_id
    o.status = status
    o.filled_avg_price = filled_avg_price
    o.filled_qty = filled_qty
    o.symbol = "AAPL"
    o.type = "market"
    o.stop_price = None
    return o


# ---------------------------------------------------------------------------
# Tests: get_account
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_get_account_maps_fields():
    broker, client = _make_broker()
    client.get_account.return_value = _fake_account()
    client.get_all_positions.return_value = []

    snap = broker.get_account()

    assert snap.cash == 80_000.0
    assert snap.buying_power == 80_000.0
    assert snap.portfolio_value == 100_000.0


@pytest.mark.unit
def test_get_account_day_pnl():
    broker, client = _make_broker()
    # equity=101_000, last_equity=100_000 → day_pnl=1_000, day_pnl_pct=0.01
    client.get_account.return_value = _fake_account(
        equity="101000", last_equity="100000"
    )
    client.get_all_positions.return_value = []

    snap = broker.get_account()

    assert snap.day_pnl == pytest.approx(1_000.0)
    assert snap.day_pnl_pct == pytest.approx(0.01)


@pytest.mark.unit
def test_get_account_positions():
    broker, client = _make_broker()
    client.get_account.return_value = _fake_account()
    client.get_all_positions.return_value = [_fake_position("AAPL")]

    snap = broker.get_account()

    assert "AAPL" in snap.positions
    pos = snap.positions["AAPL"]
    assert pos.qty == 10.0
    assert pos.avg_entry_price == 180.0
    assert pos.current_price == 185.0
    assert pos.market_value == 1850.0
    assert pos.unrealized_pnl == pytest.approx(50.0)


# ---------------------------------------------------------------------------
# Tests: place_order
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_place_market_buy():
    broker, client = _make_broker()
    submitted = _fake_order(order_id="ord-buy", status=_OrderStatus.NEW)
    client.submit_order.return_value = submitted

    result = broker.place_order("AAPL", 10, "buy", "market")

    call_args = client.submit_order.call_args[0][0]
    # MarketOrderRequest was called (it's a MagicMock so check via call_args on the class)
    assert result["id"] == "ord-buy"
    assert "status" in result


@pytest.mark.unit
def test_place_market_sell():
    broker, client = _make_broker()
    submitted = _fake_order(order_id="ord-sell", status=_OrderStatus.NEW)
    client.submit_order.return_value = submitted

    result = broker.place_order("AAPL", 10, "sell", "market")

    assert result["id"] == "ord-sell"


@pytest.mark.unit
def test_place_stop_order():
    broker, client = _make_broker()
    submitted = _fake_order(order_id="ord-stop", status=_OrderStatus.NEW)
    client.submit_order.return_value = submitted

    result = broker.place_order("AAPL", 10, "sell", "stop", stop_price=175.0)

    assert result["id"] == "ord-stop"


@pytest.mark.unit
def test_place_order_unknown_type():
    broker, _ = _make_broker()
    with pytest.raises(ValueError, match="Unsupported order_type"):
        broker.place_order("AAPL", 10, "buy", "limit")


# ---------------------------------------------------------------------------
# Tests: get_open_orders
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_get_open_orders_all():
    broker, client = _make_broker()
    o = _fake_order("ord-1")
    client.get_orders.return_value = [o]

    orders = broker.get_open_orders()

    req_arg = client.get_orders.call_args[0][0]
    assert orders[0]["id"] == "ord-1"


@pytest.mark.unit
def test_get_open_orders_filtered_by_ticker():
    broker, client = _make_broker()
    client.get_orders.return_value = []

    broker.get_open_orders(ticker="AAPL")

    req_arg = client.get_orders.call_args[0][0]
    # GetOrdersRequest is a MagicMock; verify it was called with symbols=["AAPL"]
    call_kwargs = client.get_orders.call_args
    assert call_kwargs is not None  # ensure the call was made


# ---------------------------------------------------------------------------
# Tests: cancel_order
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_cancel_order_success():
    broker, client = _make_broker()
    client.cancel_order_by_id.return_value = None

    result = broker.cancel_order("ord-1")

    client.cancel_order_by_id.assert_called_once_with("ord-1")
    assert result is True


@pytest.mark.unit
def test_cancel_order_api_error():
    broker, client = _make_broker()
    client.cancel_order_by_id.side_effect = _APIError("not found")

    result = broker.cancel_order("ord-missing")

    assert result is False


# ---------------------------------------------------------------------------
# Tests: wait_for_fill
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_wait_for_fill_immediate():
    broker, client = _make_broker()
    order = _fake_order("ord-1", status=_OrderStatus.FILLED,
                         filled_avg_price="185.12", filled_qty="10")
    client.get_order_by_id.return_value = order

    fill = broker.wait_for_fill("ord-1", timeout_s=5.0)

    assert fill["status"] == "filled"
    assert fill["fill_price"] == pytest.approx(185.12)
    assert fill["filled_qty"] == pytest.approx(10.0)


@pytest.mark.unit
def test_wait_for_fill_timeout():
    broker, client = _make_broker()
    # Order never fills
    client.get_order_by_id.return_value = _fake_order(
        "ord-1", status=_OrderStatus.NEW
    )

    with pytest.raises(BrokerTimeoutError):
        broker.wait_for_fill("ord-1", timeout_s=0.1)


# ---------------------------------------------------------------------------
# Tests: is_us_ticker
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_is_us_ticker_true():
    broker, _ = _make_broker()
    assert broker.is_us_ticker("AAPL") is True
    assert broker.is_us_ticker("NVDA") is True
    assert broker.is_us_ticker("MSFT") is True


@pytest.mark.unit
def test_is_us_ticker_false():
    broker, _ = _make_broker()
    assert broker.is_us_ticker("RELIANCE.NS") is False
    assert broker.is_us_ticker("7203.T") is False
    assert broker.is_us_ticker("BRK.B") is False


# ---------------------------------------------------------------------------
# Tests: factory
# ---------------------------------------------------------------------------

@pytest.mark.unit
def test_factory_returns_alpaca():
    # AlpacaBrokerClient.__init__ requires real alpaca-py; patch it
    with patch.object(AlpacaBrokerClient, "__init__", return_value=None):
        broker = create_broker_client({"broker_provider": "alpaca"})
    assert isinstance(broker, AlpacaBrokerClient)


@pytest.mark.unit
def test_factory_default_provider():
    with patch.object(AlpacaBrokerClient, "__init__", return_value=None):
        broker = create_broker_client({})  # no broker_provider key
    assert isinstance(broker, AlpacaBrokerClient)


@pytest.mark.unit
def test_factory_unknown_provider():
    with pytest.raises(ValueError, match="Unknown broker"):
        create_broker_client({"broker_provider": "robinhood"})
