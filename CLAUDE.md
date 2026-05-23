# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install
pip install .
pip install ".[live]"          # include alpaca-py for live trading (Phase 2+)

# Run CLI
tradingagents                  # interactive analysis
python -m cli.main             # alternative entry point

# Run tests
pytest tests/                  # all tests
pytest tests/ -m "not integration" -x -v   # skip external-service tests, fail fast
pytest tests/test_memory_log.py -v         # single test file
pytest tests/ -k "test_signal" -v          # by name pattern

# Verify a module without triggering the full package __init__ (yfinance required)
python -c "from tradingagents.graph.trading_graph import TradingAgentsGraph; print('OK')"

# Docker
cp .env.example .env
docker compose run --rm tradingagents
```

## Architecture

### Pipeline flow

`TradingAgentsGraph.propagate(ticker, date)` is the single entry point. It:

1. Resolves pending memory-log entries for the ticker (fetches returns + generates reflections via `Reflector`)
2. Optionally recompiles the LangGraph graph with a SQLite checkpointer (`checkpoint_enabled`)
3. Calls `_run_graph()` → `graph.invoke(init_state)` → returns `(final_state, signal)`
4. Writes JSON logs to `~/.tradingagents/logs/<TICKER>/` and appends to the memory log

### LangGraph graph structure

Defined in `tradingagents/graph/setup.py`. Node sequence:

```
Analysts (up to 4, optionally concurrent) → Bull/Bear Researchers (debate loop) →
Research Manager → Trader → Risk Debaters (aggressive/conservative/neutral loop) →
Portfolio Manager → final_trade_decision
```

- `selected_analysts` controls which of the 4 analyst nodes are included
- `analyst_concurrency_limit` controls how many analysts run in parallel (default: 1)
- Debate loops are conditional edges controlled by `ConditionalLogic` (round counters in state)

### State

`AgentState` (in `tradingagents/agents/utils/agent_states.py`) is a `MessagesState` TypedDict that flows through every node. Key fields:
- `company_of_interest`, `trade_date`, `asset_type` — set at init
- `*_report` fields — filled by each analyst node
- `investment_debate_state` / `risk_debate_state` — nested TypedDicts for debate loops
- `trader_investment_plan`, `final_trade_decision` — set by Trader and Portfolio Manager
- `past_context` — memory log context injected before the graph runs
- `portfolio_state: Optional[dict]` — serialized `PortfolioSnapshot` for execution layer (Phase 4+)

Initial state is built by `Propagator.create_initial_state()` in `tradingagents/graph/propagation.py`.

### Data layer

`tradingagents/dataflows/interface.py` is the routing layer. Each tool function (`get_stock_data`, `get_news`, etc.) reads `config["data_vendors"]` / `config["tool_vendors"]` to decide whether to call yfinance or Alpha Vantage. Add a new vendor by adding a branch in `interface.py`; the tool signature stays stable.

`tradingagents/dataflows/config.py` holds a module-level config dict updated at startup via `set_config()`. All dataflow modules read from it.

### LLM clients

`tradingagents/llm_clients/` — each provider has its own client class. `create_llm_client(provider, model, base_url, **kwargs)` is the factory. Provider-specific kwargs (thinking level, reasoning effort) are resolved in `TradingAgentsGraph._get_provider_kwargs()` and passed through.

Two LLM instances are created per run: `deep_thinking_llm` (complex reasoning) and `quick_thinking_llm` (lightweight tasks).

### Configuration

`DEFAULT_CONFIG` in `tradingagents/default_config.py` is the single source of truth. `_ENV_OVERRIDES` maps `TRADINGAGENTS_*` env vars to config keys; `_coerce()` handles type conversion automatically based on the default value type. Always pass `DEFAULT_CONFIG.copy()` to avoid shared state.

### Memory log

`TradingMemoryLog` (`tradingagents/agents/utils/memory.py`) is an append-only markdown file at `~/.tradingagents/memory/trading_memory.md`. Each entry has a `[date | ticker | rating | pending]` header. On the next same-ticker run, `_resolve_pending_entries()` fetches returns and calls `batch_update_with_outcomes()` to write reflections atomically (temp file + `os.replace()`). The Portfolio Manager receives the last few same-ticker decisions + cross-ticker lessons via `past_context`.

### Execution layer (in progress — LIVE_TRADING_PLAN.md)

Planned modules under `tradingagents/brokers/`, `tradingagents/execution/`, `tradingagents/screener/`. The execution engine sits **outside** the LangGraph graph — `propagate()` fetches portfolio state before the graph, then calls `execution_engine.execute()` after it returns. `portfolio_state` is passed into `AgentState` as a plain dict (not a Pydantic model) to stay compatible with LangGraph's JSON checkpointing.

Key models already in place: `tradingagents/agents/utils/portfolio_state.py` — `Position`, `PortfolioSnapshot`, `ExecutionRecord`, `SizingResult`, `format_portfolio_context()`.

## Test conventions

- `conftest.py` auto-injects placeholder API keys so tests don't hang without credentials
- `mock_llm_client` fixture patches `create_llm_client` for tests that instantiate `TradingAgentsGraph`
- Mark real-broker/network tests with `@pytest.mark.integration` — they are excluded from CI by default
- Tests that import from `tradingagents.*` trigger `tradingagents/agents/__init__.py` which imports yfinance; use `importlib.util.spec_from_file_location` to load isolated modules in environments without yfinance installed

## Key invariants

- `broker_api_key` and `broker_secret` default to `None` — never log or print config dicts that may contain them
- Ticker values used as path components must go through `safe_ticker_component()` (`tradingagents/dataflows/utils.py`) before being joined to a filesystem path
- The memory log uses `<!-- ENTRY_END -->` as its hard delimiter — this string must never appear in LLM-generated output
- `execution_engine=None` (default) leaves existing `propagate()` behavior identical — the execution layer is purely additive
