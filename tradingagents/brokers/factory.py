from tradingagents.brokers.alpaca import AlpacaBrokerClient
from tradingagents.brokers.base import BrokerClient

_BROKER_MAP: dict = {
    "alpaca": AlpacaBrokerClient,
}


def create_broker_client(config: dict) -> BrokerClient:
    """Instantiate the configured broker client.

    Reads config["broker_provider"] (default: "alpaca") and returns the
    matching BrokerClient subclass. Raises ValueError for unknown providers.
    """
    provider = config.get("broker_provider", "alpaca")
    cls = _BROKER_MAP.get(provider)
    if not cls:
        raise ValueError(
            f"Unknown broker: {provider!r}. Choose from: {list(_BROKER_MAP)}"
        )
    return cls(config)
