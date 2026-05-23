# Implementation Guide: Live Trading Execution Layer

## Overview

This guide breaks the full implementation into 6 phases, each building on the last. Every phase ends with something you can run and verify before moving forward.

---

## Phase 1 — Foundation (Steps 1–2)
**What we build:** Data contracts + configuration. No running code yet, just the types and settings everything else depends on.

### Stage 1.1 — Pydantic Models
**File:** `tradingagents/agents/utils/portfolio_state.py`

We define 4 models that every other module will import:
- `Position` — one stock holding (symbol, qty, avg cost, P&L)
- `PortfolioSnapshot` — full account state (cash, buying power, all positions, day P&L)
- `ExecutionRecord` — what happened after a signal (filled/rejected/skipped + fill details)
- `SizingResult` — output of the sizing engine (shares, dollar value, risk dollars)

Also add `format_portfolio_context(state, ticker) -> str` — a shared helper all 5 agents will call to format their portfolio context block.

**Execute:**
```bash
python -c "from tradingagents.agents.utils.portfolio_state import PortfolioSnapshot; print('OK')"
```

### Stage 1.2 — Configuration
**File:** `tradingagents/default_config.py`

Add ~20 new keys to `DEFAULT_CONFIG` in 4 groups:
- Broker: `broker_provider`, `paper_trading`, `broker_api_key`, `broker_secret`
- Sizing: `max_position_pct=0.10`, `risk_per_trade_pct=0.02`, `min_cash_reserve_pct=0.20`
- Risk guards: `max_open_positions=5`, `daily_loss_limit_pct=0.05`, `min_order_dollars=10`
- Screener: `screener_n_candidates=5`, `screener_rsi_min=40`, `screener_rsi_max=70`, etc.

Add 10 new `TRADINGAGENTS_*` environment variable mappings.

**Execute:**
```bash
python -c "from tradingagents.default_config import DEFAULT_CONFIG; print(DEFAULT_CONFIG['broker_provider'])"
# → paper_sim
```

---

## Phase 2 — Broker Layer (Steps 3–4)
**What we build:** The interface to trading platforms. After this phase, the system can read your account balance and place simulated orders — with zero real money.

### Stage 2.1 — Abstract Base
**File:** `tradingagents/brokers/base.py`

Defines `BrokerClient` ABC with 5 abstract methods:
- `get_account()` → `PortfolioSnapshot`
- `get_open_orders(ticker)` → list of open orders
- `place_order(symbol, qty, side, type, ...)` → order dict
- `cancel_order(order_id)` → bool
- `wait_for_fill(order_id, timeout_s)` → fill details dict

Also includes `is_us_ticker(symbol)` utility (checks for `.` in symbol — international tickers like `RELIANCE.NS` have a suffix).

### Stage 2.2 — Paper Simulator
**File:** `tradingagents/brokers/paper_sim.py`

Local in-memory simulator. No credentials, no network. Seeds with `$100,000` cash.
- `place_order()` fills instantly at last yfinance close price
- Maintains internal `_positions` dict and `_open_orders` list
- `get_account()` computes current portfolio value from live prices

**Execute:**
```python
from tradingagents.brokers.paper_sim import PaperSimBrokerClient
b = PaperSimBrokerClient({"paper_sim_starting_cash": 100_000})
account = b.get_account()
print(f"Cash: ${account.cash:,.2f}")   # → Cash: $100,000.00

order = b.place_order("AAPL", 10, "buy", "market")
fill = b.wait_for_fill(order["id"])
print(fill["status"])                  # → filled
print(b.get_account().positions)       # → {"AAPL": Position(...)}
```

### Stage 2.3 — Alpaca Client
**File:** `tradingagents/brokers/alpaca.py`

Real Alpaca implementation using `alpaca-py`. Paper mode by default.
- `__init__` reads API key + secret from config (set via env vars)
- `get_account()` maps Alpaca account object → `PortfolioSnapshot`
- `wait_for_fill()` polls every 0.5s up to 30s timeout

**Execute (requires Alpaca paper account):**
```bash
export TRADINGAGENTS_BROKER_PROVIDER=alpaca
export TRADINGAGENTS_BROKER_API_KEY=your_key
export TRADINGAGENTS_BROKER_SECRET=your_secret
python -c "
from tradingagents.brokers.factory import create_broker_client
from tradingagents.default_config import DEFAULT_CONFIG
b = create_broker_client(DEFAULT_CONFIG)
print(b.get_account())
"
```

### Stage 2.4 — Factory
**File:** `tradingagents/brokers/factory.py`

One function: `create_broker_client(config) -> BrokerClient`. Reads `config["broker_provider"]`, instantiates the right class.

**Execute:**
```bash
pytest tests/test_paper_sim.py -v
```

---

## Phase 3 — Execution Core (Steps 5–7)
**What we build:** The three engines that turn a signal into a real order — sizing, risk checking, and execution.

### Stage 3.1 — Order Sizing Engine
**File:** `tradingagents/execution/sizing.py`

Class `OrderSizer` with one public method `compute(snapshot, ticker, entry_price, stop_loss, signal) -> SizingResult`.

The formula:
```
risk_dollars = portfolio_value × 2%               # e.g. $2,000
shares = risk_dollars ÷ (entry_price − stop_loss) # e.g. $2,000 ÷ $10 = 200

# Then apply 3 caps in order:
Cap 1: shares × entry ≤ portfolio × 10%   (max concentration)
Cap 2: cash after trade ≥ portfolio × 20%  (cash reserve floor)
Cap 3: subtract any existing position in same ticker

# Round down to whole shares
```

**Execute:**
```bash
pytest tests/test_sizing.py -v
# Covers: normal buy, near cash floor, max concentration, no stop-loss fallback, etc.
```

### Stage 3.2 — Risk Guard
**File:** `tradingagents/execution/risk_guard.py`

Class `RiskGuard` with `check_all(ticker, signal, sizing, snapshot) -> (bool, reason)`.

Five checks run in order, first failure stops:
1. Daily loss limit (halts all trading if P&L < -5%)
2. Max open positions (blocks buys only when at limit — sells always pass)
3. Max concentration (would exceed 10% per ticker)
4. Cash reserve floor (would drop below 20% cash)
5. Minimum order size (rejects orders < $10)

**Execute:**
```bash
pytest tests/test_risk_guard.py -v
# Each guard tested in isolation + combined scenarios
```

### Stage 3.3 — Execution Engine
**File:** `tradingagents/execution/engine.py`

Class `ExecutionEngine` — the central orchestrator. Takes broker + memory log in constructor. One public method: `execute(ticker, trade_date, final_state, signal) -> ExecutionRecord`.

Full decision tree inside `execute()`:
```
Is ticker international? → log analysis_only, return
Signal == Hold?          → log skipped, return
Signal == Sell?          → cancel stop-loss orders → place market sell → log fill
Signal == Buy?           → parse entry/stop from Trader markdown
                         → compute sizing → risk guard check
                         → place buy order → wait for fill
                         → place stop-loss → log fill
```

Also includes `_parse_trader_proposal()` — regex parser that extracts `entry_price` and `stop_loss` from the `**Entry Price**: $X` / `**Stop Loss**: $X` markdown patterns that `render_trader_proposal()` already produces.

**Execute:**
```bash
pytest tests/test_execution_engine.py -v
# Uses mocked broker — verifies all branches without real orders
```

---

## Phase 4 — Agent Intelligence (Steps 8–12)
**What we build:** Wire portfolio state into the LangGraph pipeline so agents reason about real account constraints. This is what makes the AI actually "trading-aware."

### Stage 4.1 — State Field
**File:** `tradingagents/agents/utils/agent_states.py`

Add one field to `AgentState`:
```python
portfolio_state: Optional[dict]  # serialized PortfolioSnapshot
```
`dict` not `PortfolioSnapshot` because LangGraph serializes state as JSON for checkpointing.

### Stage 4.2 — Propagation Extension
**File:** `tradingagents/graph/propagation.py`

Add `portfolio_state=None` parameter to `create_initial_state()`. Include it in the returned dict. One-line change.

### Stage 4.3 — Graph Timing Fix
**File:** `tradingagents/graph/trading_graph.py`

Two additions to `propagate()`:
1. **Before** `_run_graph()`: if execution engine is attached, call `broker.get_account()` → serialize to dict → pass as `portfolio_state`. Agents now see real cash, positions, and P&L during their analysis.
2. **After** `_run_graph()`: call `execution_engine.execute(...)` with the returned signal.

```python
def propagate(self, company_name, trade_date, asset_type="stock"):
    # NEW: fetch portfolio state for agent injection
    portfolio_state = None
    if self.execution_engine is not None:
        snapshot = self.execution_engine.broker.get_account()
        portfolio_state = snapshot.model_dump(mode="json")

    final_state, signal = self._run_graph(
        company_name, trade_date, asset_type,
        portfolio_state=portfolio_state   # flows into AgentState
    )

    # NEW: execute after analysis
    if self.execution_engine is not None:
        self.execution_engine.execute(company_name, trade_date, final_state, signal)

    return final_state, signal
```

Backward compatible: `execution_engine=None` (the default) leaves existing behavior identical.

### Stage 4.4 — Agent Prompt Injections
**5 files modified** — each adds the same 2-line pattern:

```python
portfolio_ctx = format_portfolio_context(state, company_name)
# then append portfolio_ctx to the prompt/message
```

| File | Why it benefits |
|---|---|
| `tradingagents/agents/trader/trader.py` | Trader sees cash + buying power → gives accurate dollar-based `position_sizing` |
| `tradingagents/agents/risk_mgmt/aggressive_debator.py` | Knows actual cash available to argue for |
| `tradingagents/agents/risk_mgmt/conservative_debator.py` | Sees daily P&L — if near loss limit, argues more cautiously |
| `tradingagents/agents/risk_mgmt/neutral_debator.py` | Gets full picture for balanced sizing recommendation |
| `tradingagents/agents/managers/portfolio_manager.py` | Sees open positions alongside historical lessons |

**Execute:** Run existing `tradingagents analyze` — verify it still works with no execution engine attached.

### Stage 4.5 — Memory Log Extension
**File:** `tradingagents/agents/utils/memory.py`

New method `append_execution_record(record: ExecutionRecord)`:
- Finds the pending entry for the ticker + date
- Inserts an `EXECUTION:` block before `<!-- ENTRY_END -->`
- Atomic write via temp file + `os.replace()` (same pattern already used in `update_with_outcome()`)

Extended memory entry format:
```
[2025-05-20 | AAPL | Buy | pending]

DECISION:
{portfolio manager decision text}

EXECUTION:
status=filled | shares=33 @ fill=$185.12 | slippage=0.065% | stop=$175.00 | cash_after=$82,450

<!-- ENTRY_END -->
```

### Stage 4.6 — Reflection Extension
**File:** `tradingagents/graph/reflection.py`

Add optional `execution_record: Optional[dict] = None` to `reflect_on_final_decision()`. When present, adds execution quality to the reflection prompt:

```
Execution: 33 shares filled @ $185.12 (target: $185.00), slippage: 0.065%
```

This teaches the agent from both the directional call AND execution quality over time.

**Execute:**
```bash
pytest tests/test_memory_execution_record.py tests/test_paper_sim.py -v
```

---

## Phase 5 — Screener + Scheduler (Steps 5, 13)
**What we build:** The autonomous market scanner that replaces a static watchlist. Every morning it picks the top 5 stocks itself.

### Stage 5.1 — Momentum Screener
**Files:** `tradingagents/screener/momentum.py`, `tradingagents/screener/utils.py`

Class `MomentumScreener` with `scan(n=5) -> List[str]`.

Three internal steps:
1. `_get_index_components()` — scrapes S&P 500 + NASDAQ 100 from Wikipedia using `parsel` (already a dependency). Caches result as JSON for 24 hours.
2. `_batch_download()` — fetches 21 days of OHLCV for all ~600 tickers via `yfinance.download()` (single batch call)
3. `_score_and_filter()` — computes per-ticker score and applies filters:

| Filter | Threshold |
|---|---|
| Price | > $5 |
| RSI | 40–70 |
| Volume ratio (5d vs 20d avg) | > 1.5× |
| Market cap | > $2B |

Scoring formula: `0.5 × price_momentum_20d + 0.3 × volume_ratio + 0.2 × rsi_score`

Returns top N tickers sorted by score.

**Execute:**
```python
from tradingagents.screener.momentum import MomentumScreener
from tradingagents.default_config import DEFAULT_CONFIG
s = MomentumScreener(DEFAULT_CONFIG)
print(s.scan(n=5))
# e.g. → ['NVDA', 'META', 'AAPL', 'AVGO', 'MSFT']
```

### Stage 5.2 — Market Scheduler
**File:** `tradingagents/execution/scheduler.py`

Class `MarketScheduler`:
- `is_market_open()` — checks NYSE hours (9:30–16:00 ET, Mon–Fri)
- `seconds_until_ready()` — seconds until 9:00 AM ET next trading day (screener runs 30 min before open)
- `run_once(screener, analyze_fn, trade_date)` — runs screener → loops through tickers → calls `analyze_fn` for each
- `run_daily_loop(screener, analyze_fn)` — blocking loop: sleeps until 9 AM ET, runs once, sleeps 16h

**Execute:**
```python
from tradingagents.execution.scheduler import MarketScheduler
from tradingagents.default_config import DEFAULT_CONFIG
s = MarketScheduler(DEFAULT_CONFIG)
print(s.is_market_open())
print(f"Opens in {s.seconds_until_ready() / 3600:.1f} hours")
```

---

## Phase 6 — CLI + Full Integration (Steps 14–16)
**What we build:** The `tradingagents live` command and the full end-to-end wiring.

### Stage 6.1 — `tradingagents live` Command
**File:** `cli/main.py`

New `@app.command()` named `live`. It:
1. Reads CLI options (broker, paper/live mode, n-stocks, LLM settings)
2. Instantiates: `BrokerClient` → `ExecutionEngine` → `TradingAgentsGraph(execution_engine=engine)` → `MomentumScreener` → `MarketScheduler`
3. Defines `analyze_fn(ticker)` that calls `graph.propagate(ticker, date)` and updates the dashboard
4. If `--once`: calls `scheduler.run_once(...)` then exits
5. Otherwise: calls `scheduler.run_daily_loop(...)` — runs every market day automatically

**CLI usage:**
```bash
tradingagents live [OPTIONS]

Options:
  --n-stocks INT       Number of stocks to scan daily (default: 5)
  --broker TEXT        Broker: alpaca | paper_sim (default: paper_sim)
  --paper / --live     Paper vs live mode (default: --paper)
  --once               Run analysis once then exit
  --provider TEXT      LLM provider (default: openai)
  --deep-model TEXT    Deep thinking model
  --quick-model TEXT   Quick thinking model
```

**Rich Live dashboard (refreshes every 4 seconds):**
```
┌─ Portfolio ────────────────────────────────────────────────────────────┐
│  Value: $102,450   Cash: $28,300   Buying Power: $28,300               │
│  Day P&L: +$1,240 (+1.23%)   Open Positions: 2 / 5                    │
├─ Open Positions ───────────────┬─ Today's Signals ──────────────────────┤
│ AAPL  33sh  +2.3%  $6,109      │ ✓ AAPL   Buy    → Filled 33sh $185.12  │
│ NVDA  20sh  -0.8%  $17,600     │ ✓ NVDA   Hold   → Skipped              │
│                                │ ⟳ TSLA   Analyzing...                  │
│                                │ · MSFT   Queued                        │
│                                │ · META   Queued                        │
├─ Activity Log ─────────────────────────────────────────────────────────┤
│ 09:01 Screener: AAPL, NVDA, TSLA, MSFT, META                          │
│ 09:02 AAPL → Buy @ $185 sl=$175 → 33sh filled @ $185.12 (0.07% slip)  │
│ 09:04 NVDA → Hold → Skipped                                            │
└────────────────────────────────────────────────────────────────────────┘
```

### Stage 6.2 — Dependencies
**File:** `pyproject.toml`

```toml
[project.optional-dependencies]
live = ["alpaca-py>=0.26.0"]

# Install with:
# pip install "tradingagents[live]"
```

`alpaca-py` is imported lazily — package stays importable without it.

### Stage 6.3 — Environment Variables
**File:** `.env.example`

```bash
# Broker (leave BROKER_PROVIDER=paper_sim for local simulator with no credentials)
TRADINGAGENTS_BROKER_PROVIDER=paper_sim    # or: alpaca
TRADINGAGENTS_PAPER_TRADING=true           # set false for live money
TRADINGAGENTS_BROKER_API_KEY=              # Alpaca API key
TRADINGAGENTS_BROKER_SECRET=              # Alpaca secret key

# Risk limits
TRADINGAGENTS_MAX_OPEN_POSITIONS=5
TRADINGAGENTS_RISK_PER_TRADE_PCT=0.02
TRADINGAGENTS_DAILY_LOSS_LIMIT_PCT=0.05
TRADINGAGENTS_MAX_POSITION_PCT=0.10
```

### Stage 6.4 — Full End-to-End Test

**Paper sim (no credentials needed):**
```bash
export TRADINGAGENTS_BROKER_PROVIDER=paper_sim
tradingagents live --once --n-stocks 1 --provider openai
```

**Alpaca paper (requires free Alpaca account):**
```bash
export TRADINGAGENTS_BROKER_PROVIDER=alpaca
export TRADINGAGENTS_BROKER_API_KEY=your_key
export TRADINGAGENTS_BROKER_SECRET=your_secret
tradingagents live --once --n-stocks 2 --paper
```

**Run all unit tests:**
```bash
pytest tests/ -m "not integration" -x -v
```

**Run Alpaca integration tests (requires credentials):**
```bash
pytest tests/ -m integration -v
```

---

## Summary Table

| Phase | What Gets Built | Key Files | Can Verify After |
|---|---|---|---|
| 1 — Foundation | Pydantic models + config | `portfolio_state.py`, `default_config.py` | Import check |
| 2 — Broker Layer | Paper sim + Alpaca + factory | `brokers/` directory | Paper sim round-trip |
| 3 — Execution Core | Sizing + risk guard + engine | `execution/sizing.py`, `risk_guard.py`, `engine.py` | All unit tests pass |
| 4 — Agent Intelligence | Portfolio state in 5 agents + memory | 5 agent files, `memory.py`, `trading_graph.py` | `analyze` command unchanged |
| 5 — Screener + Scheduler | Market scanner + NYSE scheduler | `screener/`, `execution/scheduler.py` | `screener.scan(5)` returns tickers |
| 6 — CLI + Integration | `tradingagents live` command | `cli/main.py`, `pyproject.toml`, `.env.example` | Full daily loop running |

---

## New File Manifest

```
tradingagents/agents/utils/portfolio_state.py   ← Phase 1
tradingagents/brokers/__init__.py               ← Phase 2
tradingagents/brokers/base.py                   ← Phase 2
tradingagents/brokers/alpaca.py                 ← Phase 2
tradingagents/brokers/paper_sim.py              ← Phase 2
tradingagents/brokers/factory.py                ← Phase 2
tradingagents/screener/__init__.py              ← Phase 5
tradingagents/screener/momentum.py              ← Phase 5
tradingagents/screener/utils.py                 ← Phase 5
tradingagents/execution/__init__.py             ← Phase 3
tradingagents/execution/sizing.py               ← Phase 3
tradingagents/execution/risk_guard.py           ← Phase 3
tradingagents/execution/engine.py               ← Phase 3
tradingagents/execution/scheduler.py            ← Phase 5
tests/test_screener.py                          ← Phase 5
tests/test_sizing.py                            ← Phase 3
tests/test_risk_guard.py                        ← Phase 3
tests/test_paper_sim.py                         ← Phase 2
tests/test_execution_engine.py                  ← Phase 3
tests/test_memory_execution_record.py           ← Phase 4
```

## Modified File Manifest

```
tradingagents/default_config.py                 ← Phase 1
tradingagents/agents/utils/agent_states.py      ← Phase 4
tradingagents/graph/propagation.py              ← Phase 4
tradingagents/graph/trading_graph.py            ← Phase 4
tradingagents/agents/trader/trader.py           ← Phase 4
tradingagents/agents/risk_mgmt/aggressive_debator.py   ← Phase 4
tradingagents/agents/risk_mgmt/conservative_debator.py ← Phase 4
tradingagents/agents/risk_mgmt/neutral_debator.py      ← Phase 4
tradingagents/agents/managers/portfolio_manager.py     ← Phase 4
tradingagents/agents/utils/memory.py            ← Phase 4
tradingagents/graph/reflection.py               ← Phase 4
cli/main.py                                     ← Phase 6
pyproject.toml                                  ← Phase 6
.env.example                                    ← Phase 6
```
