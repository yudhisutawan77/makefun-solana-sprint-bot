# SUBMIT-README — Solana Memecoin Sprint Bot

- **Suggested repo:** `makefun-solana-sprint-bot` (owner `yudhisutawan77`)
- **Bounty:** `$2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot`
  (`u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7`), deadline 1 Dec 2026
  19:15 WITA, winner-takes-all, net PnL in SOL decides.
- **Entry point:** `main.py` at repo root; grader runs
  `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`, protocol
  `agent-fun/replay/v2` via vendored `vendor/makefun_bot.py`.

## Strategy (2–4 sentences)

Simple defensive momentum: buy only mature curves (≥500 slots old) whose last
30 slots show accelerating buy pressure from ≥5 distinct wallets (net inflow
≥1 SOL, price +5–150% and near its window high), sized small (0.05 SOL first
buy, pyramid to max 0.30 SOL per coin, max 5 open positions). Every position is
protected by a −20% stop-loss, a −30% trailing stop armed at +5%, a fade exit
on negative net flow, and a 1500-slot hold cap. Tiny 0.02 SOL probe round trips
keep the run above the guardrail minimum (≥20 distinct coins, round trips
≥0.01 SOL each).

## Input / output format

- **Input:** harness `hello` + `batch` JSON lines on stdin (events:
  CreateEvent / TradeEvent / CompleteEvent; marks with latest reserves;
  fills; account). No network, no files read, no API keys.
- **Output:** exactly one `reply` JSON line per batch on stdout (orders:
  buy with `quote_lamports`, sell with `token_amount`, `max_slippage_bps`).
  Diagnostics go to stderr only.
- **Summary file:** on done, a short run summary is written to the resolved
  entry path `$ENTRY_OUT` (file or dir) → `$MAKEFUN_OUTPUT_DIR` →
  `/output/entry.txt` → `./entry.txt`.

## Local test evidence

Naive local replay driver against the kit's dev dataset
(`dataset/events/part-00000.ndjson.gz`, constant-product fill simulation,
kit fee schedule):

| window | exit | buys/sells filled | rejected | coins | net PnL | max DD |
|---|---|---|---|---|---|---|
| 4,000 slots / 7,228 events | 0 | 51 / 32 | 0 | 9 | +0.5161 SOL | 1.28% |
| 20,000 slots / 150,000 events | 0 | 210 / 130 | 0 | 50 | +0.1497 SOL | 5.41% |

- Determinism: two runs on identical input produce byte-identical replies.
- Grader-style run (read-only cwd, `ENTRY_OUT` unset, `MAKEFUN_OUTPUT_DIR`
  set): exit 0, summary written to `$MAKEFUN_OUTPUT_DIR/entry.txt`.
- ENTRY_OUT-as-directory variant: exit 0, summary written to
  `$ENTRY_OUT/entry.txt`.

These are naive-simulation numbers on the dev window, not a forecast — the
final window is a different 6 hours of chain data. Guardrails respected:
max 5 open positions, buys capped at 1% of real reserves, max drawdown far
below the 50% limit in testing.
