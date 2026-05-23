# Full Plan: Live Trading Execution Layer for TradingAgents

## Context

TradingAgents currently generates high-quality trade signals (Buy / Overweight / Hold / Underweight / Sell) with entry price, stop-loss, and position sizing guidance — but does nothing with them. This plan adds a complete autonomous execution layer:

- **Stock screener** scans S&P 500 + NASDAQ 100 each morning and picks the top 5 candidates by momentum
- **Portfolio state** is fetched from Alpaca and injected into agent prompts so agents reason with real account constraints
- **Order sizing** computes exact share count: `shares = (portfolio × 2% risk) ÷ (entry − stop_loss)`
- **Risk guards** enforce hard limits in code before any order is placed
- **Execution** places market orders + stop-loss on Alpaca paper account, then logs fill details to memory
- **Sell logic** closes the full existing position when signal is Sell/Underweight
- **International stocks** (e.g. RELIANCE.NS) get full analysis but execution is skipped — signals logged for manual action
- **`tradingagents live` CLI command** runs the full daily loop with a Rich portfolio dashboard

**Broker:** Alpaca (paper trading by default; live opt-in via env var)  
**Sizing:** Risk-based fixed fractional (2% risk per trade, 10% max per position, 20% min cash reserve)  
**Max open positions:** 5 (default; configurable)  
**Exit:** Full position close on Sell or Underweight signal

---

## Full Daily Flow

```
9:00 AM ET — MarketScheduler wakes
    ↓
MomentumScreener.scan(n=5)
  → fetches S&P500 + NASDAQ100 components (cached 24h, via Wikipedia + parsel)
  → batch-downloads 20-day OHLCV + volume via yfinance
  → scores: 0.5×price_momentum + 0.3×volume_ratio + 0.2×RSI_score
  → filters: RSI 40–70, volume > 1.5× avg, price > $5, market cap > $2B
  → returns top 5 tickers
    ↓
For each ticker:
  ├─ broker.get_account() → PortfolioSnapshot (injected into agents)
  ├─ ta.propagate(ticker, date, portfolio_state=snapshot.dict())
  │     → Analysts → Debate → Research Mgr → Trader → Risk Debate → Portfolio Mgr
  │     → returns (final_state, signal)
  └─ execution_engine.execute(ticker, date, final_state, signal)
        ├─ signal == "Hold" → skip, log
        ├─ signal == "Sell/Underweight" + open position → close full position
        ├─ signal == "Buy/Overweight" → size order → risk guard → place order → stop-loss
        ├─ international ticker → skip execution, log signal for manual review
        └─ append_execution_record() to memory log
    ↓
CLI dashboard refreshes every 4 seconds
```

---

## Critical Files

### Files to Modify
| File | What Changes |
|---|---|
| `tradingagents/default_config.py` | Add broker, sizing, risk guard, screener config keys + env overrides |
| `tradingagents/agents/utils/agent_states.py` | Add `portfolio_state: Optional[dict]` to `AgentState` |
| `tradingagents/graph/propagation.py` | Accept `portfolio_state` in `create_initial_state()` |
| `tradingagents/graph/trading_graph.py` | Accept optional `ExecutionEngine`; fetch portfolio state at propagate() start; call engine after graph |
| `tradingagents/agents/trader/trader.py` | Inject portfolio context (cash, buying power, existing position) into prompt |
| `tradingagents/agents/risk_mgmt/aggressive_debator.py` | Inject portfolio summary into debate context |
| `tradingagents/agents/risk_mgmt/conservative_debator.py` | Inject portfolio summary into debate context |
| `tradingagents/agents/risk_mgmt/neutral_debator.py` | Inject portfolio summary into debate context |
| `tradingagents/agents/managers/portfolio_manager.py` | Extend `past_context` block with current portfolio state |
| `tradingagents/agents/utils/memory.py` | Add `append_execution_record()` method |
| `tradingagents/graph/reflection.py` | Accept optional `execution_record` in `reflect_on_final_decision()` |
| `cli/main.py` | Add `@app.command() live` with Rich Live portfolio dashboard |
| `pyproject.toml` | Add `alpaca-py>=0.26.0` as optional dep under `[live]` extra |
| `.env.example` | Document `TRADINGAGENTS_BROKER_*` and `TRADINGAGENTS_WATCHLIST` env vars |

### New Files to Create
```
tradingagents/agents/utils/portfolio_state.py   # Pydantic models (Position, PortfolioSnapshot, ExecutionRecord, SizingResult)

tradingagents/screener/__init__.py
tradingagents/screener/momentum.py              # MomentumScreener — S&P500+NDX100 scanner
tradingagents/screener/utils.py                 # Index component fetching, caching

tradingagents/brokers/__init__.py
tradingagents/brokers/base.py                   # Abstract BrokerClient
tradingagents/brokers/alpaca.py                 # Alpaca implementation (paper + live)
tradingagents/brokers/paper_sim.py              # Local zero-credential simulator
tradingagents/brokers/factory.py                # create_broker_client()

tradingagents/execution/__init__.py
tradingagents/execution/sizing.py               # Risk-based order sizing engine
tradingagents/execution/risk_guard.py           # Hard limit checks (5 guards)
tradingagents/execution/engine.py               # ExecutionEngine orchestrator

tradingagents/execution/scheduler.py            # NYSE market-hours scheduler

tests/test_screener.py
tests/test_sizing.py
tests/test_risk_guard.py
tests/test_paper_sim.py
tests/test_execution_engine.py
tests/test_memory_execution_record.py
```

---

## Step-by-Step Implementation

### Step 1 — Pydantic Models (`tradingagents/agents/utils/portfolio_state.py`)

No LangGraph deps. Pure Pydantic.

```python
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
    positions: Dict[str, Position]   # keyed by ticker symbol
    day_pnl: float
    day_pnl_pct: float
    timestamp: datetime

class ExecutionRecord(BaseModel):
    ticker: str
    trade_date: str
    action: str                      # "Buy" / "Sell" / "Hold"
    signal: str                      # raw PM rating (e.g. "Overweight")
    order_id: Optional[str]
    shares_requested: float
    shares_filled: float
    target_price: Optional[float]    # entry_price from TraderProposal markdown
    fill_price: Optional[float]
    slippage_pct: Optional[float]
    stop_loss_order_id: Optional[str]
    stop_loss_price: Optional[float]
    cash_before: float
    cash_after: float
    portfolio_value_after: float
    status: str                      # "filled" / "rejected" / "skipped" / "error" / "analysis_only"
    rejection_reason: Optional[str]
    executed_at: Optional[datetime]
    is_international: bool = False   # True → analysis logged, execution skipped

class SizingResult(BaseModel):
    shares: float
    dollar_value: float
    risk_dollars: float
    portfolio_value: float
```

---

### Step 2 — Configuration (`tradingagents/default_config.py`)

Add to `DEFAULT_CONFIG`:

```python
# --- Broker ---
"broker_provider":        "paper_sim",   # "alpaca" | "paper_sim"
"paper_trading":          True,          # Alpaca paper vs live endpoint
"broker_api_key":         None,          # from env; NEVER logged
"broker_secret":          None,          # from env; NEVER logged
"broker_base_url":        None,          # None = SDK default per mode

# --- Order Sizing (risk-based) ---
"sizing_method":          "fixed_fractional",
"max_position_pct":       0.10,          # max 10% of portfolio per ticker
"risk_per_trade_pct":     0.02,          # risk 2% of portfolio per trade
"min_cash_reserve_pct":   0.20,          # always keep ≥20% in cash

# --- Hard Risk Guards ---
"max_open_positions":     5,             # max simultaneous open positions
"daily_loss_limit_pct":   0.05,          # halt all trading if day P&L < -5%
"min_order_dollars":      10.0,          # skip orders below $10

# --- Stock Screener ---
"screener_n_candidates":  5,             # how many tickers to analyze per day
"screener_cache_hours":   24,            # how long to cache index components
"screener_min_price":     5.0,           # filter out penny stocks
"screener_min_market_cap_b": 2.0,        # minimum $2B market cap (billions)
"screener_volume_ratio_min": 1.5,        # minimum volume vs 5-day avg
"screener_rsi_min":       40,
"screener_rsi_max":       70,
```

New `_ENV_OVERRIDES` entries:
```python
"TRADINGAGENTS_BROKER_PROVIDER":      "broker_provider",
"TRADINGAGENTS_PAPER_TRADING":        "paper_trading",
"TRADINGAGENTS_BROKER_API_KEY":       "broker_api_key",
"TRADINGAGENTS_BROKER_SECRET":        "broker_secret",
"TRADINGAGENTS_BROKER_BASE_URL":      "broker_base_url",
"TRADINGAGENTS_MAX_POSITION_PCT":     "max_position_pct",
"TRADINGAGENTS_RISK_PER_TRADE_PCT":   "risk_per_trade_pct",
"TRADINGAGENTS_MAX_OPEN_POSITIONS":   "max_open_positions",
"TRADINGAGENTS_DAILY_LOSS_LIMIT_PCT": "daily_loss_limit_pct",
"TRADINGAGENTS_SCREENER_N":           "screener_n_candidates",
```

---

### Step 3 — Market Momentum Screener (`tradingagents/screener/momentum.py`)

```python
class MomentumScreener:
    """Scans S&P500 + NASDAQ100 daily and returns top N tickers by momentum score."""

    def scan(self, n: int = 5, as_of_date: str = None) -> List[str]:
        candidates = self._get_index_components()         # ~600 tickers, cached 24h
        raw = self._batch_download(candidates)            # yfinance batch OHLCV
        scored = self._score_and_filter(raw)              # momentum formula
        return [sym for sym, _ in scored[:n]]

    def _get_index_components(self) -> List[str]:
        # Scrapes S&P500 from Wikipedia using parsel (already a dependency)
        # Scrapes NASDAQ100 from Wikipedia
        # Merges, deduplicates, caches to disk for screener_cache_hours hours
        # Cache path: config["data_cache_dir"] / "screener_components.json"

    def _batch_download(self, tickers: List[str]) -> pd.DataFrame:
        # yfinance.download(tickers, period="21d", interval="1d", group_by="ticker")
        # Returns multi-level DataFrame with OHLCV per ticker

    def _score_and_filter(self, data: pd.DataFrame) -> List[Tuple[str, float]]:
        # For each ticker:
        #   price_momentum = (close_today - close_20d_ago) / close_20d_ago
        #   volume_ratio   = avg_volume_5d / avg_volume_20d
        #   rsi_score      = normalized_rsi (higher score for RSI between 50-65)
        #   score = 0.5 * price_momentum + 0.3 * volume_ratio + 0.2 * rsi_score
        #
        # Filter out: price < min_price, market_cap < min_market_cap, 
        #             RSI < rsi_min or RSI > rsi_max, volume_ratio < volume_ratio_min
        # Sort descending by score
        # Return [(ticker, score), ...]
```

**RSI computation** reuses `stockstats` (already a dependency via `tradingagents/dataflows/stockstats_utils.py`).

**Market cap filtering** uses `yfinance.Ticker(sym).fast_info.market_cap` — batch-fetched with a thread pool to stay within rate limits.

---

### Step 4 — Broker Layer

**`tradingagents/brokers/base.py`** — Abstract base:
```python
class BrokerClient(ABC):
    @abstractmethod
    def get_account(self) -> PortfolioSnapshot: ...

    @abstractmethod
    def get_open_orders(self, ticker: str = None) -> List[dict]: ...

    @abstractmethod
    def place_order(self, symbol: str, qty: float, side: str,
                    order_type: str, limit_price=None, stop_price=None,
                    time_in_force: str = "day") -> dict: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool: ...

    @abstractmethod
    def wait_for_fill(self, order_id: str, timeout_s: float = 30.0) -> dict: ...

    def is_us_ticker(self, symbol: str) -> bool:
        """US tickers have no exchange suffix (no dot). International have .NS, .T, etc."""
        return "." not in symbol
```

**`tradingagents/brokers/alpaca.py`** — Alpaca implementation:
- Imports `alpaca-py`: `from alpaca.trading.client import TradingClient`
- Paper URL: `https://paper-api.alpaca.markets` (default when `paper_trading=True`)
- Live URL: `https://api.alpaca.markets` (only when `paper_trading=False`)
- `get_account()`: maps Alpaca account object → `PortfolioSnapshot`
- `get_open_orders(ticker)`: calls `trading_client.get_orders(GetOrdersRequest(symbol=ticker, status="open"))`
- `wait_for_fill()`: polls `get_order_by_id()` every 0.5s up to `timeout_s`; wraps timeout in `BrokerTimeoutError`

**`tradingagents/brokers/paper_sim.py`** — Local simulator:
- Maintains `_portfolio: dict` in memory; initialized with `starting_cash` from config (default $100,000)
- Fills market orders instantly at last yfinance close price for the ticker
- `get_open_orders()` returns open stop orders from an internal `_open_orders` list
- Requires zero credentials; is the `paper_sim` default

**`tradingagents/brokers/factory.py`**:
```python
_BROKER_MAP = {"alpaca": AlpacaBrokerClient, "paper_sim": PaperSimBrokerClient}

def create_broker_client(config: dict) -> BrokerClient:
    provider = config.get("broker_provider", "paper_sim")
    cls = _BROKER_MAP.get(provider)
    if not cls:
        raise ValueError(f"Unknown broker: {provider}. Choose from: {list(_BROKER_MAP)}")
    return cls(config)
```

---

### Step 5 — Order Sizing Engine (`tradingagents/execution/sizing.py`)

Pure Python. No broker calls. No LLM.

```python
class OrderSizer:
    def compute(self, snapshot: PortfolioSnapshot, ticker: str,
                entry_price: float, stop_loss: Optional[float],
                signal: str) -> SizingResult:

        pv = snapshot.portfolio_value
        risk_per_trade = pv * self.risk_per_trade_pct       # e.g. $2,000

        # Risk-based shares (uses stop-loss distance as denominator)
        if stop_loss and entry_price > stop_loss > 0:
            risk_gap = entry_price - stop_loss              # e.g. $10
            shares = risk_per_trade / risk_gap              # e.g. 200 shares
        else:
            # Fallback: use max_position_pct sizing
            shares = (pv * self.max_position_pct) / entry_price

        # Cap 1: max position concentration
        existing_val = snapshot.positions.get(ticker, Position(...)).market_value
        max_new_dollars = (pv * self.max_position_pct) - existing_val
        shares = min(shares, max(0, max_new_dollars / entry_price))

        # Cap 2: cash reserve floor
        reserve = pv * self.min_cash_reserve_pct
        available_cash = snapshot.cash - reserve
        shares = min(shares, max(0, available_cash / entry_price))

        # Round to whole shares (Alpaca supports fractional but we keep it simple)
        shares = math.floor(shares)

        return SizingResult(
            shares=shares,
            dollar_value=shares * entry_price,
            risk_dollars=risk_per_trade,
            portfolio_value=pv,
        )
```

---

### Step 6 — Risk Guard (`tradingagents/execution/risk_guard.py`)

Five hard checks run in order. First failure returns `(False, reason)` immediately.

```python
class RiskGuard:
    def check_all(self, ticker, signal, sizing, snapshot) -> tuple[bool, str]:
        for check in [
            self._check_daily_loss_limit,
            self._check_max_open_positions,
            self._check_max_concentration,
            self._check_min_cash_reserve,
            self._check_min_order_size,
        ]:
            ok, reason = check(ticker, signal, sizing, snapshot)
            if not ok:
                return False, reason
        return True, "ok"

    def _check_daily_loss_limit(self, ...):
        # Halt ALL trading if today's P&L is below limit (both buys and sells)
        if snapshot.day_pnl_pct < -self.daily_loss_limit_pct:
            return False, f"Daily loss limit: {snapshot.day_pnl_pct:+.1%} < -{self.daily_loss_limit_pct:.0%}"
        return True, ""

    def _check_max_open_positions(self, ...):
        # Blocks new BUY entries only; SELL always passes this check
        if signal not in ("Buy", "Overweight"):
            return True, ""
        if len(snapshot.positions) >= self.max_open_positions:
            return False, f"Max open positions reached: {self.max_open_positions}"
        return True, ""

    def _check_max_concentration(self, ...):
        existing = snapshot.positions.get(ticker, Position(...)).market_value
        total_after = existing + sizing.dollar_value
        if total_after / snapshot.portfolio_value > self.max_position_pct:
            return False, f"Would exceed max position {self.max_position_pct:.0%} for {ticker}"
        return True, ""

    def _check_min_cash_reserve(self, ...):
        reserve = snapshot.portfolio_value * self.min_cash_reserve_pct
        cash_after = snapshot.cash - sizing.dollar_value
        if cash_after < reserve:
            return False, f"Cash after trade ${cash_after:,.0f} below reserve ${reserve:,.0f}"
        return True, ""

    def _check_min_order_size(self, ...):
        if sizing.dollar_value < self.min_order_dollars:
            return False, f"Order ${sizing.dollar_value:.2f} below minimum ${self.min_order_dollars}"
        return True, ""
```

---

### Step 7 — Execution Engine (`tradingagents/execution/engine.py`)

Central orchestrator. Called OUTSIDE the LangGraph graph.

```python
class ExecutionEngine:
    def __init__(self, config, broker: BrokerClient, memory_log: TradingMemoryLog):
        self.broker = broker
        self.sizer = OrderSizer(config)
        self.risk_guard = RiskGuard(config)
        self.memory_log = memory_log

    def execute(self, ticker, trade_date, final_state, signal) -> ExecutionRecord:
        # Check if international ticker (no execution, analysis only)
        if not self.broker.is_us_ticker(ticker):
            record = self._analysis_only_record(ticker, trade_date, signal)
            self.memory_log.append_execution_record(record)
            return record

        snapshot = self.broker.get_account()        # fresh snapshot for execution
        action = self._signal_to_action(signal)     # "Buy" / "Sell" / "Hold"

        # ── Hold ───────────────────────────────────────────────
        if action == "Hold":
            return self._skipped_record(ticker, trade_date, signal, snapshot)

        # ── Sell: close full existing position ─────────────────
        if action == "Sell":
            existing = snapshot.positions.get(ticker)
            if not existing:
                return self._skipped_record(ticker, trade_date, signal, snapshot,
                                            reason="No open position to sell")
            # Cancel any open stop-loss for this ticker first
            for open_order in self.broker.get_open_orders(ticker):
                self.broker.cancel_order(open_order["id"])
            order = self.broker.place_order(ticker, existing.qty, "sell", "market")
            fill  = self.broker.wait_for_fill(order["id"])
            record = self._build_sell_record(fill, existing, snapshot, signal)
            self.memory_log.append_execution_record(record)
            return record

        # ── Buy ────────────────────────────────────────────────
        proposal = self._parse_trader_proposal(final_state["trader_investment_plan"])
        entry_price = proposal.entry_price or self._fetch_live_price(ticker)
        stop_loss   = proposal.stop_loss

        sizing = self.sizer.compute(snapshot, ticker, entry_price, stop_loss, signal)
        ok, reason = self.risk_guard.check_all(ticker, signal, sizing, snapshot)

        if not ok:
            record = self._rejected_record(ticker, trade_date, signal, snapshot, reason)
            self.memory_log.append_execution_record(record)
            return record

        order = self.broker.place_order(ticker, sizing.shares, "buy", "market")
        fill  = self.broker.wait_for_fill(order["id"])

        # Place stop-loss immediately after fill confirmation
        sl_order_id = None
        if stop_loss and fill.get("status") == "filled":
            sl_order = self.broker.place_order(
                ticker, sizing.shares, "sell", "stop", stop_price=stop_loss
            )
            sl_order_id = sl_order.get("id")

        record = self._build_buy_record(fill, sizing, proposal, snapshot, signal, sl_order_id)
        self.memory_log.append_execution_record(record)
        return record

    def _signal_to_action(self, signal: str) -> str:
        return {"Buy": "Buy", "Overweight": "Buy",
                "Hold": "Hold",
                "Underweight": "Sell", "Sell": "Sell"}.get(signal, "Hold")

    def _parse_trader_proposal(self, markdown: str) -> SimpleNamespace:
        """Extract entry_price and stop_loss from render_trader_proposal() markdown output."""
        # Uses regex on "**Entry Price**: $X" and "**Stop Loss**: $X" patterns
        # Returns namespace with .entry_price and .stop_loss (float or None)

    def _fetch_live_price(self, ticker: str) -> float:
        """Fallback: get last close price from yfinance if Trader didn't specify entry."""
        import yfinance as yf
        return yf.Ticker(ticker).fast_info.last_price
```

---

### Step 8 — Timing Fix: Portfolio State Injection (`tradingagents/graph/trading_graph.py`)

**Critical timing:** Portfolio state must be fetched BEFORE `_run_graph()` so agents can reason with it. Then execution engine re-fetches a fresh snapshot for order execution (prices may move during analysis).

```python
class TradingAgentsGraph:
    def __init__(self, ..., execution_engine=None):
        self.execution_engine = execution_engine   # None = analysis-only mode

    def propagate(self, company_name, trade_date, asset_type="stock"):
        # ── NEW: pre-fetch portfolio state for agent injection ──
        portfolio_state = None
        if self.execution_engine is not None:
            snapshot = self.execution_engine.broker.get_account()
            portfolio_state = snapshot.model_dump(mode="json")  # dict for LangGraph

        # ── existing logic ── (pass portfolio_state through)
        final_state, signal = self._run_graph(
            company_name, trade_date, asset_type, portfolio_state=portfolio_state
        )

        # ── NEW: execute after analysis ──
        if self.execution_engine is not None:
            self.execution_engine.execute(
                ticker=company_name,
                trade_date=trade_date,
                final_state=final_state,
                signal=signal,
            )

        return final_state, signal

    def _run_graph(self, company_name, trade_date, asset_type="stock", portfolio_state=None):
        past_context = self.memory_log.get_past_context(company_name)
        init_state = self.propagator.create_initial_state(
            company_name, trade_date, asset_type, past_context,
            portfolio_state=portfolio_state    # NEW
        )
        # ... rest unchanged ...
```

---

### Step 9 — AgentState Extension (`tradingagents/agents/utils/agent_states.py`)

```python
class AgentState(MessagesState):
    # ... all existing fields unchanged ...
    portfolio_state: Optional[dict]   # serialized PortfolioSnapshot; None in analysis-only mode
```

`Optional[dict]` not `Optional[PortfolioSnapshot]` because LangGraph serializes TypedDict to JSON for checkpointing — Pydantic models are not natively serializable in that pipeline.

---

### Step 10 — Propagation Extension (`tradingagents/graph/propagation.py`)

```python
def create_initial_state(self, company_name, trade_date, asset_type="stock",
                          past_context="", portfolio_state=None):   # NEW param
    return {
        ...existing keys...,
        "portfolio_state": portfolio_state,    # NEW
    }
```

---

### Step 11 — Portfolio Context in Agent Prompts

**Reusable helper** (add to `tradingagents/agents/utils/portfolio_state.py`):
```python
def format_portfolio_context(state: dict, ticker: str) -> str:
    """Format portfolio snapshot for injection into agent prompts."""
    raw = state.get("portfolio_state")
    if not raw:
        return ""
    snap = PortfolioSnapshot.model_validate(raw)
    existing = snap.positions.get(ticker)
    ctx = (
        f"\nPortfolio context:\n"
        f"- Total value: ${snap.portfolio_value:,.2f} | "
        f"Cash: ${snap.cash:,.2f} | "
        f"Buying power: ${snap.buying_power:,.2f} | "
        f"Today P&L: {snap.day_pnl_pct:+.1%} | "
        f"Open positions: {len(snap.positions)}\n"
    )
    if existing:
        ctx += (
            f"- Existing {ticker}: {existing.qty} shares "
            f"@ avg ${existing.avg_entry_price:.2f} "
            f"(current P&L: {existing.unrealized_pnl_pct:+.1%})\n"
        )
    return ctx
```

**`tradingagents/agents/trader/trader.py`** — append `format_portfolio_context(state, company_name)` to user message content. The Trader can then provide accurate dollar-based `position_sizing` in `TraderProposal`.

**`tradingagents/agents/risk_mgmt/aggressive_debator.py` / `conservative_debator.py` / `neutral_debator.py`** — prepend `format_portfolio_context(state, company_name)` to the debate context. Conservative analyst now knows if daily loss limit is near or positions are concentrated.

**`tradingagents/agents/managers/portfolio_manager.py`** — extend the `lessons_line` block:
```python
portfolio_line = format_portfolio_context(state, company_name)
# Add alongside past_context in the system/human message
```

---

### Step 12 — Memory Log Extension (`tradingagents/agents/utils/memory.py`)

New method `append_execution_record()`:
- Finds the most recent pending entry for `ticker + trade_date`
- Inserts an `EXECUTION:` section before `<!-- ENTRY_END -->`
- Uses atomic write: temp file + `os.replace()` (same pattern as existing `update_with_outcome()`)
- Silently no-ops if no matching pending entry found

**Extended entry format in memory log:**
```
[2025-05-20 | AAPL | Buy | pending]

DECISION:
{portfolio_manager_full_decision}

EXECUTION:
status=filled | shares=33 @ fill=$185.12 | slippage=0.065% | stop=$175.00 | cash_after=$82,450

<!-- ENTRY_END -->
```

For international tickers:
```
EXECUTION:
status=analysis_only | international_ticker=true | signal=Buy | manual_action_required=true
```

Update `Reflector.reflect_on_final_decision()` to accept `execution_record: Optional[dict] = None`. When present, add execution quality to prompt: fill vs target price, slippage bps. Existing signature unchanged (backward compatible via default None).

---

### Step 13 — Market Scheduler (`tradingagents/execution/scheduler.py`)

```python
EASTERN = pytz.timezone("America/New_York")
NYSE_OPEN = time(9, 30)
MARKET_DATA_READY = time(9, 0)   # Screener runs 30min before open

class MarketScheduler:
    def is_market_open(self, now: datetime = None) -> bool:
        now = now or datetime.now(EASTERN)
        return (now.weekday() < 5                     # Mon–Fri
                and NYSE_OPEN <= now.time() <= time(16, 0))

    def seconds_until_ready(self, now: datetime = None) -> float:
        """Seconds until 9:00 AM ET next trading day."""
        ...

    def run_once(self, screener: MomentumScreener, analyze_fn: Callable[[str], None],
                 trade_date: str) -> None:
        """Run screener + full analysis loop for today. Blocking."""
        tickers = screener.scan(n=self.config["screener_n_candidates"])
        for ticker in tickers:
            analyze_fn(ticker)

    def run_daily_loop(self, screener, analyze_fn) -> None:
        """Blocking loop: wait for 9:00 AM ET each day, run once, sleep until next day."""
        while True:
            wait = self.seconds_until_ready()
            if wait > 0:
                time.sleep(wait)
            trade_date = datetime.now(EASTERN).strftime("%Y-%m-%d")
            self.run_once(screener, analyze_fn, trade_date)
            time.sleep(60 * 60 * 16)   # sleep 16h until next morning check
```

---

### Step 14 — CLI `live` Command (`cli/main.py`)

New `@app.command()`:
```
tradingagents live [OPTIONS]

Options:
  --n-stocks INT        Number of stocks to scan (default: 5)
  --broker TEXT         Broker: alpaca | paper_sim (default: paper_sim)
  --paper / --live      Paper vs live mode (default: --paper)
  --once                Run analysis once then exit (no daily loop)
  --provider TEXT       LLM provider (default: openai)
  --deep-model TEXT     Deep thinking model
  --quick-model TEXT    Quick thinking model
```

**Rich Live dashboard layout:**
```
┌─ Portfolio ───────────────────────────────────────────────────────────┐
│  Value: $102,450   Cash: $28,300   Buying Power: $28,300              │
│  Day P&L: +$1,240 (+1.23%)   Open Positions: 2 / 5                   │
├─ Open Positions ──────────────┬─ Today's Signals ─────────────────────┤
│ AAPL  33sh  +2.3%  $6,109     │ ✓ AAPL   Buy    → Filled 33sh $185.12 │
│ NVDA  20sh  -0.8%  $17,600    │ ✓ NVDA   Hold   → Skipped             │
│                               │ ⟳ TSLA   Analyzing...                 │
│                               │ · MSFT   Queued                       │
│                               │ · META   Queued                       │
├─ Activity Log ────────────────────────────────────────────────────────┤
│ 09:01 Screener: top 5 → AAPL, NVDA, TSLA, MSFT, META                 │
│ 09:02 AAPL analysis complete: Buy @ $185 sl=$175                      │
│ 09:02 AAPL order: 33sh filled @ $185.12 (0.065% slippage)             │
│ 09:02 AAPL stop-loss placed @ $175                                    │
│ 09:04 NVDA analysis complete: Hold → Skipped                          │
└───────────────────────────────────────────────────────────────────────┘
```

Refresh rate: 4 seconds (same as existing `analyze` command via `rich.live.Live`).

---

### Step 15 — Dependencies (`pyproject.toml`)

```toml
[project.optional-dependencies]
live = [
    "alpaca-py>=0.26.0",     # Alpaca broker client
    "pytz>=2025.2",          # already in core deps; listed here for clarity
]

# Install: pip install "tradingagents[live]"
```

`alpaca-py` is imported lazily inside `tradingagents/brokers/alpaca.py` `__init__()` so the package stays importable without it. A clear `ImportError` is raised pointing to `pip install "tradingagents[live]"`.

---

## Reusable Existing Functions

| Existing function | File | How reused |
|---|---|---|
| `render_trader_proposal()` | `tradingagents/agents/schemas.py` | Defines markdown format; `_parse_trader_proposal()` reads its output |
| `parse_rating()` | `tradingagents/agents/utils/rating.py` | Used inside `_signal_to_action()` for normalization |
| `TradingMemoryLog.store_decision()` | `tradingagents/agents/utils/memory.py` | Called before execution; new `append_execution_record()` extends same file |
| `route_to_vendor()` pattern | `tradingagents/dataflows/interface.py` | Replicated exactly in `tradingagents/brokers/factory.py` |
| `StatsCallbackHandler` | `cli/stats_handler.py` | Pattern reused for live activity log callbacks |
| `stockstats_utils` | `tradingagents/dataflows/stockstats_utils.py` | RSI computation in screener |
| `parsel` (already dep) | — | Scraping S&P500 + NASDAQ100 components from Wikipedia |
| SQLite checkpointer | `tradingagents/graph/checkpointer.py` | Already handles crash recovery; `live` command enables checkpoint |

---

## Implementation Order (Sequenced by Dependencies)

| Step | Files | Depends on |
|---|---|---|
| 1 | `portfolio_state.py` | — |
| 2 | `default_config.py` additions | — |
| 3 | `brokers/base.py`, `brokers/paper_sim.py`, `brokers/factory.py` | Step 1 |
| 4 | `agent_states.py`, `propagation.py` (portfolio_state field) | Step 1 |
| 5 | `screener/momentum.py`, `screener/utils.py` | Step 2 |
| 6 | `execution/sizing.py`, `execution/risk_guard.py` | Steps 1, 2 |
| 7 | `brokers/alpaca.py` | Steps 1, 3 |
| 8 | `memory.py` (`append_execution_record`) | Step 1 |
| 9 | `reflection.py` (optional execution_record) | Step 8 |
| 10 | `execution/engine.py` | Steps 3, 6, 7, 8 |
| 11 | `trading_graph.py` (attach engine + timing fix) | Steps 4, 10 |
| 12 | Agent prompt injections (`trader.py`, 3 risk debaters, `portfolio_manager.py`) | Steps 1, 4 |
| 13 | `execution/scheduler.py` | Steps 5, 10 |
| 14 | `cli/main.py` (`live` command) | Steps 10, 13 |
| 15 | `pyproject.toml`, `.env.example` | — |
| 16 | All tests | Steps 1–14 |

---

## Verification

### Unit Tests
- `tests/test_screener.py` — mock yfinance batch download; verify scoring formula; verify RSI/volume filters; verify cache invalidation
- `tests/test_sizing.py` — 12+ parametrized cases: normal buy, near cash floor, max concentration cap, existing position subtracted, missing stop-loss fallback, sells (sizing skipped)
- `tests/test_risk_guard.py` — each of 5 guards in isolation; combined all-pass; daily loss halts before concentration; sell bypasses max_open_positions check
- `tests/test_paper_sim.py` — $100k seed; buy → position appears; sell → position removed; stop order tracked; cancel works
- `tests/test_execution_engine.py` — mock broker; Hold → no `place_order`; rejected → no `place_order`; Buy → correct qty + stop placed; Sell → cancel stop + close position; international → analysis_only record
- `tests/test_memory_execution_record.py` — write pending entry; call `append_execution_record()`; `load_entries()` returns EXECUTION section with correct values

### Backward Compatibility Test
```bash
pytest tests/ -m "not integration" -x
```
All existing tests must pass unchanged. `execution_engine=None` is the default — zero behavioral change for existing users.

### End-to-End Paper Trading Test (paper_sim, no credentials)
```python
config = {**DEFAULT_CONFIG, "broker_provider": "paper_sim"}
broker  = create_broker_client(config)
memory  = TradingMemoryLog(config)
engine  = ExecutionEngine(config, broker, memory)
ta      = TradingAgentsGraph(execution_engine=engine)

final_state, signal = ta.propagate("AAPL", "2025-05-20")
account = broker.get_account()
assert "AAPL" in account.positions or signal == "Hold"
entries = memory.load_entries()
assert any(e["ticker"] == "AAPL" and "EXECUTION" in e for e in entries)
```

### Screener Smoke Test
```python
screener = MomentumScreener(config)
tickers = screener.scan(n=5)
assert len(tickers) == 5
assert all("." not in t for t in tickers)  # all US tickers
```

### CLI Smoke Test
```bash
pip install ".[live]"
export TRADINGAGENTS_BROKER_PROVIDER=paper_sim
tradingagents live --once --n-stocks 1 --provider openai
```
Verify: screener runs, 1 stock analyzed, Rich dashboard renders, execution record in memory log.

### Alpaca Paper Integration Test (gated behind `@pytest.mark.integration`)
- Requires `TRADINGAGENTS_BROKER_API_KEY` + `TRADINGAGENTS_BROKER_SECRET` in env
- Verifies: `get_account()` returns non-zero portfolio, `place_order()` accepted, order status polling, cancel works
- Never runs in CI unless env vars are set

---

## Key Design Decisions

**Why fetch portfolio state twice?**  
Once before `_run_graph()` so agents reason with current constraints. Once inside `execute()` for execution accuracy (prices drift during the ~2 min analysis). The two snapshots are intentional.

**Why `Optional[dict]` in AgentState?**  
LangGraph serializes TypedDict to JSON for SQLite checkpointing. Pydantic models are not natively JSON-serializable through that pipeline. Dict + `model_validate()` inside each agent keeps the LangGraph boundary clean.

**Why paper_sim as the default broker_provider?**  
No credentials needed, fills instantly, zero financial risk. Users explicitly opt into Alpaca by setting `TRADINGAGENTS_BROKER_PROVIDER=alpaca`. Live trading requires additionally setting `TRADINGAGENTS_PAPER_TRADING=false`.

**Why is execution outside the LangGraph graph?**  
Broker I/O (order placement, fill polling) inside the graph would add latency and network calls to every node execution, pollute the checkpoint state, and make analysis-only runs slower. Keeping execution as a post-graph wrapper maintains clean separation.

**Why `format_portfolio_context()` as a shared helper?**  
Five agents need the same portfolio context formatted consistently. A shared utility avoids duplicating the `model_validate()` + formatting logic across five files.

**Why RSI 40–70 for screener?**  
Below 40 = technically weak (avoid catching falling knives). Above 70 = overbought (avoid buying tops). The 40–70 range selects stocks with momentum without being extended.
