# Pump.fun 6H Paper Bot Sprint — Second-Trade Sniper

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Kroco365/pump-fun-6h-paper-bot-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/Kroco365/pump-fun-6h-paper-bot-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for pump.fun tokens on Solana, built for the
make.fun **Pump.fun 6H Paper Bot Sprint** (`pumpfun-replay/v2`,
`pumpfun-forward-6h`, ranked by net PnL). Paper money only — 10 SOL starting
balance, no real funds ever traded.

## Strategy

Buy every new coin on the batch where its **second trade** appears, sized up
to 0.5 SOL (the harness caps each buy at 1% of the coin's real SOL reserves,
so the position builds over the first batches). Then pyramid the position only
while it is up at least 5% from its blended entry, and exit on any of:

- take-profit at **+15%** vs blended entry,
- stop-loss at **−10%** vs blended entry,
- trailing stop of **−10%** from the peak, only while in profit,
- maximum hold of **7,200 slots** (about 25 minutes) so the five position
  slots keep turning over.

A mint is never re-entered once traded.

## Why this shape

The first trade is the creator's or the first sniper's buy, and its price is
already gone by the time a fill lands two slots later. The second trade
confirms the coin has a second participant and leaves larger real reserves,
so the 1%-of-reserves cap admits a meaningfully larger position — far more
round trips clear the 0.01 SOL guardrail than a first-trade entry manages.
Entries at trade 3 or later, momentum-chasing entries, and launch filters
that skip small coins all scored worse, on the dev window and on rebuilt
copies of it. The parameters were chosen on rebuilt-window (stress) medians
rather than on the single dev window: this variant's stress median matches
the best first-trade variant while its dev score is typical rather than
lucky, and it clears the guardrail with a wide margin.

Two harness behaviours shaped the implementation and are worth knowing:

- A buy above 1% of the decision-time real reserves is **rejected in full**,
  not capped — so every buy is sized to that cap from the latest reserves
  seen. A sell whose curve quote exceeds the fill-time real reserves is
  likewise rejected, so exits are chunked to at most 90% of the current real
  reserves' worth of tokens.
- A buy or sell rejected for a logic reason is not retried until the mint
  trades again (a random 2% tx failure is retried on the next batch), which
  stops rejected orders from piling up.

## Results (dev window, `grade-local`, process driver)

- **Net PnL −0.343 SOL** on 10 SOL paper, 808 fills over 292 coins,
  292 round trips, win rate 14.0%, max drawdown 0.058 SOL.
- Guardrails met: 150 coins hold a round trip of at least 0.01 SOL
  (the final 6h window has roughly a quarter of the dev coins, so about
  37 should qualify — comfortably above the 20-coin minimum).
- Determinism: two executions reproduce the action log byte for byte.
- Stress (10 rebuilt copies of the dev window): median −0.59 SOL,
  p10 −0.93, p90 −0.03; 9 of 10 copies lost money. Honest read: like every
  strategy tested on this window, including the kit's own pilots, this one
  loses on average — its edge is that it loses no worse than the best
  first-trade variant while clearing the guardrail safely and keeping the
  widest path to a positive outlier window.

## Files

- `main.py` — the bot (Python 3.13, standard library only). Reads the
  `agent-fun/replay/v2` NDJSON stream on stdin, writes one reply per batch
  on stdout. Fully deterministic: no randomness, no clock, no network. A
  `params.json` next to it overrides the defaults (used for grading sweeps);
  the submitted commit carries no `params.json`, so the defaults above are
  what runs.

## License

MIT — see [LICENSE](LICENSE).
