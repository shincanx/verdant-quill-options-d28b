# Verdant Quill Options Desk

[![make.fun bounty](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/shincanx/verdant-quill-options-d28b/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/shincanx/verdant-quill-options-d28b/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01)

A live options desk for the make.fun bounty
[predicted-options-all-week-01](https://make.fun/bounty/predicted-options-all-week-01):
a fresh predicted.gg agent trades US listed options and Deribit crypto options
(paper markets, options only) across five NYSE sessions, scored by annualized
MPPM with gamma = 10.

## Strategy

Gamma = 10 makes variance expensive, so the desk trades small and defined-risk:

- **Long at-the-money straddles** (call + put, same strike and expiry) instead
  of directional punts: delta-light at entry, worst case is exactly the
  premium paid, no margin, no naked shorts, nothing that can assign into stock.
- **Tiny premium slices**: one tranche spends at most 0.35% of equity, one leg
  at most 0.15%, and total open premium at risk is capped at 1.5% of equity.
- **Both venues**: Deribit USDC-settled BTC/ETH options around the clock, plus
  US listed SPY/QQQ options in the regular NYSE session (at least one US
  listed fill also puts the window on the NYSE trading-day scoring grid).
- **Quote discipline**: legs only trade when the quoted spread is at most 5%
  of mid, and expiries are kept well past the race deadline so the scored
  week is not spent fighting expiry-week theta.
- Every order is tagged `mf1.<commit8>.<n>` for repo-to-tape attribution, and
  the bot has no code path that can place a non-option order.

## Layout

- `main.py` — sandbox entrypoint (Python 3.13, standard library only). Copies
  the committed `PREDICTED.json` bind receipt, byte for byte, into the
  directory named by the `MAKEFUN_OUTPUT_DIR` environment variable. No
  network, no secrets.
- `bot.py` — the live strategy. Probes listed option instruments on
  predicted.gg, quotes Deribit contracts from Deribit's public ticker API,
  sizes each straddle leg inside the premium budget, and sends tagged market
  orders. `python3 bot.py plan` prints the next tranche without sending it;
  `python3 bot.py tranche` sends it. US listed legs need operator-supplied
  reference mids via `REFERENCE_PRICES` (predicted.gg serves no quotes).
- `PREDICTED.json` — bind receipt tying this repo to the live agent
  (`verdant-quill-options-d28b`'s desk on predicted.gg), produced by the kit
  bind helper with one far-below-touch resting order that never fills.

Credentials (`CT_API_KEY`, `RACE_COMMIT8`) come from the operator's
environment at run time and are never committed.
