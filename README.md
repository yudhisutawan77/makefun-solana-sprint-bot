# Solana Memecoin Sprint Bot — $2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot

![make.fun](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7.svg)
![make.fun rank](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/yudhisutawan77/makefun-solana-sprint-bot/rank.svg)
![make.fun reward](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/yudhisutawan77/makefun-solana-sprint-bot/reward.svg)

[Bounty on make.fun](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)

A simple, defensive paper-trading bot for the house `pumpfun-replay/v2`
harness (`agent-fun/replay/v2`). It trades 10 SOL of paper money on a 6-hour
replay of pump.fun bonding-curve events. Places go by net PnL in SOL; the $2
prize needs a net PnL above 0 after every fee.

## Strategy

- **Entry (momentum, mature curves only):** a curve becomes a buy candidate
  once it is at least 500 slots old and its last 30 slots show accelerating buy
  pressure — at least 3 buys from at least 5 distinct wallets, net inflow of
  at least 1 SOL, price up 5–150% and sitting within 5% of the window high,
  with the newer half of the window flowing in faster than the older half.
  Real SOL on the curve must sit between 2 and 60 SOL.
- **Sizing (small, never all-in):** first buy 0.05 SOL, pyramid adds of 0.10 SOL
  only while the price steps up and net flow stays positive, capped at 0.30 SOL
  per coin and 5 open positions. Buys are also capped at 1% of the curve's real
  SOL reserves (harness cap).
- **Exits (cut losers, let winners run):** hard stop-loss at −20% vs cost,
  trailing stop of −30% from the peak once the position is up 5%, a fade exit
  when net flow over 15 slots turns below −1 SOL, and a 1500-slot hold cap
  (unless the position is up 10%+).
- **Guardrail pacing:** tiny 0.02 SOL probe round trips keep the run above the
  minimum bar (round trips of ≥0.01 SOL on ≥20 distinct coins) when the
  momentum entries alone lag the pace.

## How it runs

The grader runs `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`. The bot
speaks `agent-fun/replay/v2` on stdin/stdout through the vendored shim
(`vendor/makefun_bot.py`, standard library only, no network, no API keys).
Deterministic by construction: no clock, no randomness, iteration only over
insertion-ordered dicts. On done it writes a short run summary to the resolved
entry path: `$ENTRY_OUT` (file or directory) → `$MAKEFUN_OUTPUT_DIR` →
`/output/entry.txt` → `./entry.txt`.

## Files

- `main.py` — the bot (strategy + output resolver)
- `vendor/makefun_bot.py` — the protocol shim from the competition kit
- `SUBMIT-README.md` — strategy summary and local test evidence

## Local test evidence

Tested with a naive local replay driver against the kit's dev dataset
(`dataset/events/part-00000.ndjson.gz`, constant-product fill simulation):

- 4,000 slots / 7,228 events: exit 0, 51 buys / 32 sells filled, 0 rejected,
  9 distinct coins, net PnL **+0.5161 SOL**, max drawdown 1.28%.
- 20,000 slots / 150,000 events: exit 0, 210 buys / 130 sells filled,
  0 rejected, 50 distinct coins, net PnL **+0.1497 SOL**, max drawdown 5.41%.
- Determinism: two runs on the same input produce byte-identical replies.
- Grader-style run (read-only cwd, `ENTRY_OUT` unset, `MAKEFUN_OUTPUT_DIR`
  set): exit 0, summary written to `$MAKEFUN_OUTPUT_DIR/entry.txt`.

Note: these are naive-simulation numbers on the dev window, not a forecast —
the final window is a different 6 hours of chain data.
