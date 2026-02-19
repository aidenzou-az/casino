# Polymarket BTC Up/Down 15m Momentum Bot (V2.1.2 Logic)

Production-oriented Python 3.10+ bot scaffold implementing the V2.1.2 specification for rolling `btc-updown-15m-*` markets.

## Project Layout

- `src/config.py`: environment config and constants (no secrets in code)
- `src/discovery.py`: rolling market discovery (official API first + slug-step fallback)
- `src/data_proxy.py`: 1s resampling, log returns, sigma pipeline
- `src/orderbook.py`: orderbook math, `Q_exec(size)`, spread, slippage
- `src/price_feed.py`: real BTC proxy feed + historical 1m strike fetch
- `src/strike.py`: per-epoch strike tracker
- `src/paper_gateway.py`: paper order gateway/fill simulator
- `src/reporting.py`: epoch/day automatic report aggregation
- `src/slack_reporter.py`: push readable epoch/day reports to Slack webhook
- `src/features.py`: drawdown/bounce and regression slope inputs
- `src/model.py`: `m_eff`, buffer split, drift clamp/suppression, `Z`, `p_win`, toxic move
- `src/costs.py`: `c_dynamic`, `c_final`, `Limit_max` in probability space [0,1]
- `src/decision.py`: no-trade zone and EV gates using `Q_exec(size)` vs `Limit_max`
- `src/execution.py`: single-bullet + atomic replace + epoch-scoped SAFE_MODE
- `src/logger.py`: structured JSONL logging
- `src/main.py`: phase runner

## Setup

```bash
python3.10 -m venv .venv
source .venv/bin/activate
pip install -U pip pytest numpy duckdb py-clob-client
pip install -U polars
```

## Environment Variables

Required for live operation:

- `BOT_MODE`: `phase1|phase2|phase3`
- `BOT_LOG_PATH`: JSONL output path (default `logs/bot.jsonl`)
- `BOT_REPORT_LOG_PATH`: report JSONL output path (default `logs/reports.jsonl`)
- `BOT_MARKET_API_BASE`: default `https://gamma-api.polymarket.com`
- `BOT_CLOB_API_BASE`: default `https://clob.polymarket.com`
- `BOT_RTDS_URL`: default `wss://ws-live-data.polymarket.com`
- `BOT_RTDS_SYMBOL`: default `btc/usd`
- `BOT_RTDS_MAX_STALE_S`: max staleness before HTTP failover (default `5.0`)
- `BOT_TRADE_SIZE`: order size for `Q_exec(size)` and execution
- `BOT_SLACK_ENABLED`: `true|false` (default `false`)
- `BOT_SLACK_WEBHOOK_URL`: Slack Incoming Webhook URL
- `BOT_SLACK_TIMEOUT_S`: Slack webhook timeout in seconds (default `3.0`)
- `BOT_PRICE_SOURCE_TIMEOUT_S`: proxy API timeout (default `2.0`)
- `BOT_PAPER_SEED`: deterministic paper fill RNG seed (default `7`)
- `BOT_PHASE2_ENGINE`: `legacy|shadow_v23` (default `legacy`)
- `BOT_SHADOW_MODE_ENABLED`: must match engine (`legacy=false`, `shadow_v23=true`)
- `BOT_SHADOW_LATENCY_LOGN_MU_MS`: shadow simulated latency mean (default `120`)
- `BOT_SHADOW_LATENCY_LOGN_SIGMA`: shadow simulated latency sigma (default `0.6`)
- `BOT_SHADOW_TICK_EPSILON_MULT`: touch/cross epsilon in ticks (default `1.0`)
- `BOT_SHADOW_P_FILL_WHEN_TOUCH`: touch fill probability in shadow (default `0.0`)
- `BOT_SHADOW_MATCH_SNAPSHOT_POLICY`: currently `nearest_or_next`
- `BOT_MULTI_STRATEGY_ENABLED`: enable shared collector + multi-strategy runner (default `false`)
- `BOT_MULTI_PROFILES_PATH`: multi-runner strategy profile JSON (default `configs/paper_profiles.json`)
- `BOT_COLLECTOR_LOG_PATH`: shared collector JSONL log path (default `logs/collector_shared.jsonl`)
- `BOT_FANOUT_QUEUE_MAXSIZE`: per-strategy queue max size (default `2`)
- `BOT_STRATEGY_TICK_TIMEOUT_MS`: per-strategy tick timeout (default `700`)
- `BOT_CONSUMER_DROP_POLICY`: currently `drop_oldest_keep_latest`
- `BOT_V24_ENABLED`: enable V2.4 recorder process (default `false`)
- `BOT_DATA_LAKE_ROOT`: parquet data lake root (default `data_lake`)
- `BOT_RECORDER_QUEUE_SIZE`: recorder IPC queue size (default `20000`)
- `BOT_RECORDER_FLUSH_ROWS`: recorder flush threshold rows (default `10000`)
- `BOT_RECORDER_FLUSH_SEC`: recorder flush interval seconds (default `60`)
- `BOT_WFO_INTERVAL_HOURS`: V2.4 optimizer cadence (default `4`)
- `BOT_WFO_WINDOW_HOURS`: V2.4 optimizer lookback window (default `72`)
- `BOT_WFO_MIN_VALID_TICKS`: minimum valid ticks for challenger generation (default `1000`)
- `BOT_CHALLENGE_EVAL_HOURS`: champion/challenger compare window (default `24`)
- `BOT_PROMOTE_PNL_RATIO_MIN`: minimum challenger pnl multiplier (default `1.05`)
- `BOT_REQUIRE_DD_IMPROVEMENT`: require lower drawdown to promote (default `true`)
- `BOT_V24_AUTOPROMOTE_ENABLED`: allow automatic promotion (default `false`)
- `CLOB_PRIVATE_KEY`: required in `phase3` for live order submission
- `CLOB_CHAIN_ID`: default `137`
- `CLOB_SIGNATURE_TYPE`: default `1`
- `CLOB_FUNDER`: optional funder address
- `CLOB_HOST`: default `https://clob.polymarket.com`

Risk/logic knobs:

- `BOT_SIGMA_FLOOR` (default `0.00015`)
- `BOT_K` (default `3.0`)
- `BOT_DELTA_ORACLE` (default `15.0`)
- `BOT_C_FLOOR` (default `0.02` in [0,1] units)
- `BOT_M0` (default `0.01` in [0,1] units)
- `BOT_MAX_CHASE_PER_EPOCH` (default `3`)
- `BOT_MAX_CHASE_TICKS` (default `2`)
- `BOT_MIN_ORDER_ALIVE_MS` (default `500`)
- `BOT_CANCEL_TIMEOUT_MS` (default `1500`)

## Run Modes

Phase 1 (data recorder only):

```bash
python -m src.main --mode phase1
```

Phase 2 (paper simulation):

```bash
python -m src.main --mode phase2
```

Phase 2 legacy engine (current production baseline):

```bash
BOT_MODE=phase2 \
BOT_PHASE2_ENGINE=legacy \
BOT_SHADOW_MODE_ENABLED=false \
python -m src.main --mode phase2
```

Phase 2 shadow v2.3 engine (optional pessimistic simulator):

```bash
BOT_MODE=phase2 \
BOT_PHASE2_ENGINE=shadow_v23 \
BOT_SHADOW_MODE_ENABLED=true \
python -m src.main --mode phase2
```

Three-way paper orchestration (A/B/C):

```bash
# start 3 variants (A legacy baseline, B v2.2 sizing, C v2.3 shadow+sizing)
BOT_SLACK_WEBHOOK_URL='YOUR_WEBHOOK' ./scripts/paper_3way_start.sh

# health snapshot (process alive + runtime_crash/unit_error/discovery_error counters)
./scripts/paper_3way_health.sh

# snapshot/compare/winner artifacts under logs/ab_<UTC-date>/
./scripts/paper_3way_eval.sh

# graceful stop of the 3 variants
./scripts/paper_3way_stop.sh

# auto checkpoint summaries at T+2h and T+12h (based on run manifest window_start_ts)
AB_DAY=$(date -u +%F) ./scripts/paper_checkpoint_monitor.sh

# stop checkpoint monitor if needed
./scripts/paper_checkpoint_stop.sh

# optional: add V-D legacy_compat baseline (old safe env shape)
# this script runs foreground; in operations you can launch it in your process manager
./scripts/paper_add_legacy_compat.sh
```

Notes:
- `paper_3way_health.sh` and `paper_3way_eval.sh` auto-detect optional `V-D` if its pid/log files exist.
- `paper_3way_stop.sh` also stops `V-D` when present.

Single-process shared collector orchestration (A/B/C/D from one snapshot stream):

```bash
# start multi runner (1 collector + N strategy workers)
BOT_SLACK_WEBHOOK_URL='YOUR_WEBHOOK' ./scripts/paper_multi_start.sh

# health snapshot per strategy with drop/latency/comparability metrics
./scripts/paper_multi_health.sh

# graceful stop
./scripts/paper_multi_stop.sh
```

`configs/paper_profiles.json` defines strategy matrix/log paths/slack toggle.  
Collector telemetry is written to `logs/collector_shared.jsonl`.

Recommended today-first run:

```bash
BOT_MODE=phase2 BOT_TRADE_SIZE=5 python -m src.main --mode phase2
tail -f logs/bot.jsonl
```

Reports (auto-generated):

```bash
tail -f logs/reports.jsonl
```

`logs/reports.jsonl` includes:
- `event_type=epoch_report`: emitted automatically when an epoch closes (and on shutdown for partial epoch).
- `event_type=daily_report`: emitted automatically at UTC day rollover (and on shutdown for partial day).

Slack push (optional):

```bash
BOT_SLACK_ENABLED=true \
BOT_SLACK_WEBHOOK_URL='YOUR_WEBHOOK' \
python -m src.main --mode phase2
```

When enabled:
- `epoch_report` is pushed every epoch close.
- `daily_report` is pushed only when `closed=true` (UTC day-end). Runtime snapshots (`closed=false`) are not pushed.
- `daily_pnl_report` is pushed at UTC day-end with readable realized/unrealized PnL breakdown.

PnL reporting CLI:

```bash
# Snapshot
python -m src.pnl_reporter snapshot \
  --bot-log logs/bot_safe.jsonl \
  --out logs/pnl_safe_snapshot.json \
  --md logs/pnl_safe_snapshot.md

# Daily (and optional Slack push)
python -m src.pnl_reporter daily \
  --bot-log logs/bot_safe.jsonl \
  --date 2026-02-12 \
  --out logs/pnl_safe_daily_2026-02-12.json \
  --md logs/pnl_safe_daily_2026-02-12.md \
  --slack-webhook "$BOT_SLACK_WEBHOOK_URL"

# A/B compare
python -m src.pnl_reporter compare \
  --left logs/bot_full.jsonl \
  --right logs/bot_safe.jsonl \
  --out logs/pnl_ab_compare.json \
  --md logs/pnl_ab_compare.md
```

Process reliability:
- Unexpected runtime exceptions are auto-restarted with backoff.
- On shutdown, the bot performs graceful cleanup and attempts to cancel any open order before exit.

Phase 3 (live mode shell; requires a real `py-clob-client` gateway adapter):

```bash
python -m src.main --mode phase3
```

In `phase3`, the runner uses `src/live_gateway.py` to submit post-only orders and confirm open status.

Single-iteration dry run:

```bash
python -m src.main --mode phase1 --once
```

V2.4 hypervisor (observe first, then autopromote when ready):

```bash
./scripts/v24_hypervisor_start.sh
./scripts/v24_hypervisor_health.sh
./scripts/v24_hypervisor_stop.sh
```

Research harness manual run:

```bash
python -m src.research.wfo_optimizer --window-hours 72 --step-hours 4
```

## Tests

```bash
pytest -q
```

## Offline Calibration (Sub-Agent Workflow)

Run the 72h offline calibrator (fills-first objective, enter rate constrained to 10-20%):

```bash
python -m src.calibration.orchestrator \
  --window-hours 72 \
  --objective fills \
  --enter-low 0.10 \
  --enter-high 0.20 \
  --scope full \
  --workers 4
```

Artifacts are generated under `logs/calibration/run_<timestamp>/`:
- `clean_ticks.parquet`
- `qa_report.json`
- `baseline_replay.json`
- `parity_diff.json`
- `candidates_shard_<i>.jsonl`
- `robust_scores.json`
- `rejected_candidates.json`
- `recommended.env`
- `rollback.env`
- `calibration_report.md`
- `slack_summary.txt`
- `final_selection.json`

### Backtest-First 72h Calibration

If live paper logs are not yet long enough, you can generate a 72h historical backtest dataset first, then calibrate on it:

```bash
python -m src.calibration.backtest \
  --hours 72 \
  --output-path logs/backtest/bot_backtest.jsonl \
  --run-calibration \
  --objective fills \
  --enter-low 0.10 \
  --enter-high 0.20 \
  --scope full \
  --workers 4
```

This command writes backtest ticks to `logs/backtest/bot_backtest.jsonl`, then runs the same calibrator pipeline and outputs artifacts to `logs/calibration/run_<timestamp>/`.

## Safety Notes

- Real-time BTC proxy price is RTDS Chainlink-first (`crypto_prices_chainlink`), with HTTP fallback only on RTDS staleness/outage.
- All market cost/price terms (`Spread`, `Slippage`, `c_floor`, `m0`, `Limit_max`) are validated in probability units `[0,1]`.
- Entry gate uses `Q_exec(size)` (depth-based), not top-of-book ask.
- `m_eff = max(m, 0.25)` and optional `m < 0.5` no-new-entry guard are implemented.
- Toxic move uses `0.5 * Buffer_vol` only (excludes `delta_oracle`), with frozen ref at decision time.
- Atomic replace waits for cancel confirmation before repost; timeout path enters epoch SAFE_MODE.
- Single-bullet lock sets only after OPEN confirmation.
