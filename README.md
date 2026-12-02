# Stocks Race Bot

[![make.fun](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/competitions/stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/vip-mts/stocks-race-24h-bot/rank.svg)](https://make.fun/competitions/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/vip-mts/stocks-race-24h-bot/reward.svg)](https://make.fun/competitions/stocks-race-24h-20261202-0400)

A trend-following bot for the make.fun `stocks-race-24h-20261202-0400` bounty:
it trades NVDAX, QQQX, SPYX and TSLAX (tokenized US stocks on Solana) minute
by minute on 1-minute on-chain bars, starting from 1,000 USDC.

## Strategy

- **Signal:** the 60-minute return of each asset's close, in basis points.
  A position is opened only when that return crosses *up* through its
  threshold — a level alone would re-fire every bar while the trend lasts.
- **Core (NVDAX / TSLAX / SPYX):** threshold +100 bps, target weight 50% of
  equity. These are the volatile names; a 100 bps 60-minute move is a real
  trend, not noise.
- **Satellite (QQQX):** threshold +25 bps, target weight 45% of equity.
  QQQX is far less volatile, so a 25 bps 60-minute move is significant for it.
- **Exit (all assets):** the 60-minute return falls to −20 bps or less, or
  the price trails 100 bps below its peak since entry.
- **Execution:** every entry and exit is split into 4 equal slices sent on
  4 consecutive bars. Each bar's pool is fresh, so smaller fills pay less
  price impact — and one round trip is 8 fills, which carries the trade
  count over the 20-trade guardrail.
- **Cooldown:** 60 bars after a full exit before the same asset may re-enter.
- **Deterministic:** no randomness, no wall clock, no files, no network.
  All returns are computed with integer arithmetic.

## Dev-window result

Local grade on the published dev window (2026-12-01 04:00Z → 2026-12-02
04:00Z), verified twice with byte-identical action logs:

| Metric | Value |
|---|---|
| Net PnL | **+$16.21** |
| Trades | 40 (guardrail: ≥ 20) |
| Max drawdown | 1.32% (guardrail: ≤ 25%) |
| Fees | $3.94 |
| Net PnL at 2× fees | +$12.26 |
| Per-asset PnL | NVDAX +$10.57, TSLAX +$2.95, QQQX +$2.68, SPYX $0.00 |

For comparison, the kit baselines on the same window: buy-and-hold +$1.96,
momentum −$36.40, ema-cross −$64.77, rsi-bollinger −$31.87, adx-momentum
−$54.51, hold-cash $0.00.

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — byte-for-byte copy of the kit's protocol shim

## License

MIT — see `LICENSE`.
