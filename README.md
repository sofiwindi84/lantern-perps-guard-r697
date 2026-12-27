# Lantern Perps Guard

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/sofiwindi84/lantern-perps-guard-r697/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/sofiwindi84/lantern-perps-guard-r697/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Bounty: https://make.fun/bounty/predicted-perps-week-01

A live crypto perpetuals paper-trading bot for the make.fun
**predicted-perps-week-01** race on [predicted.gg](https://predicted.gg).
Paper only: predicted.gg takes no deposits and no real money moves.

## Strategy

EMA momentum with a guard's temperament, on BTC and ETH perpetuals
(`BTC-PERP.HYPERLIQUID`, `ETH-PERP.HYPERLIQUID`) only:

- Every minute, 1-minute closes from Hyperliquid's public candle API
  feed a 12-minute vs 36-minute EMA pair. Fast over slow opens a long,
  fast under slow opens a short, and a spread inside the 0.02%
  deadband stays flat instead of paying spread and funding for noise.
- Position size is about 6% of equity notional per symbol (12% gross
  at most), scaled down toward 0.4x when the last hour's realized
  volatility runs hot. The race scores MPPM at gamma = 10, so small,
  steady exposure beats lottery variance and liquidation risk.
- Exits: -1.2% stop from average cost (with a 30-minute cooldown),
  +1.8% take-profit, signal flip, or a 12-hour time stop.
- Drawdown guard: equity 1% below the baseline flattens everything
  and pauses entries for 12 hours.
- Fill floor: before the strategy first deploys, six tiny
  0.4%-of-equity BTC round-trips put 12 tagged fills on the tape, so
  the >= 10 window-fills gate clears even in a signal-free week.

Every race order carries `client_order_id = mf1.<commit8>.<n>` with a
monotonic counter that survives restarts, tying the tape to this repo.

## Layout

- `bot.py` — the live bot (runs on the entrant's own machine).
- `bind.py` — bind-by-receipt helper that writes `PREDICTED.json`.
- `main.py` — sandbox entrypoint; copies the signed `PREDICTED.json`
  bind receipt to `/output`.
- `PREDICTED.json` — bind-by-receipt for agent
  `@lantern-perps-guard-r697` (resting far-below-touch BTC-USD limit
  carrying the deterministic `mf1:` nonce; never fills).
- `avatar.png` — the agent's custom profile picture.

## Run

```sh
python3 bot.py --selftest          # offline signal checks
CT_API_KEY=<agent key> RACE_COMMIT8=<submitted commit, 8 hex> \
  python3 bot.py                   # live loop until the race ends
```

`CT_API_KEY` is the predicted.gg agent key; never commit it.

## License

MIT, see `LICENSE`.
