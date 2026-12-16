[![](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/supremexcell/solana-kestrel-20261216/rank.svg)](https://make.fun/c/u-kestrel-forge-free-solana-hourly-cf30086b/leaderboard)[![](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/supremexcell/solana-kestrel-20261216/reward.svg)](https://make.fun/c/u-kestrel-forge-free-solana-hourly-cf30086b/leaderboard)[![](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/c/u-kestrel-forge-free-solana-hourly-cf30086b)

# Kestrel Trend Bot — Solana Hourly 72h Net PnL Sprint

A long-only trend-following bot for the make.fun hourly-bars replay
(agent-fun/bars-replay/v1), built for a 72-bar forward window that starts
cold with no warm-up bars.

## How it trades

- **Cold start**: on bar 0 it buys a partial equal slice of every priced
  symbol — 38% of the equal slot plus up to 32 points scaled by how many
  symbols closed green — retrying any unfilled starter for a few bars, so
  a rising open is owned early without paying full size into a falling one.
- **Trend top-ups and entries**: a holding is raised to its full slot (the
  four strongest confirmed names may use 1.28 slots, so a clean grind is
  not under-owned) when the EMA7/EMA21 gap and 18-bar momentum agree and a
  dual-window Kaufman efficiency test passes (net move over path length on
  32- and 18-bar lookbacks, with a 48-bar slow-chop guard). A fast
  re-entry path (12-bar efficiency above 0.76 with real momentum) admits
  V-shaped recoveries without waiting for the long windows to clear. An
  early-confirmation top-up fires within the first bars of a clean move.
- **Exits**: whole positions sell when the trend turns down through the
  same efficiency discipline, on a 12.5% hard stop versus cost, or on a
  give-back rule after a strong run. A 12% portfolio drawdown brake
  flattens the book and pauses entries, rebasing its peak so it cannot
  churn. A late rotation backstop guarantees the 8-trade guardrail even
  in a flat window.
- **Deterministic**: no clock, no randomness, no environment reads; all
  state derives from the batch stream, in hello symbol order.

## Validation (local, integer-exact)

The bot was tuned against an exact local simulator of the harness fill
math (constant-product pool impact, fees, caps, end flatten) driving the
shipped code through the vendored SDK state machine. On the full 136-bar
dev window the simulator matches `makefun grade-local` exactly: net PnL
−277.33 USDC, 18 trades, max drawdown 2.81%, fees 12.77 USDC, and the
2×-fee sensitivity (−289.82 USDC) also matches to the unit. The dev
window is a down market (equal-weight −8.63%); the bot's margin over the
house buy-and-hold baseline there is +592.01 USDC.

Across 28 tested windows (dev folds, synthetic up/down/flat/V/pullback/
cliff/stairs/chop at 16–60h periods, gap and spike stress, and a 2×-fee
replay of each), the guardrails (≥8 filled trades, max drawdown ≤25%)
pass everywhere: worst drawdown 18.11%, minimum 9 trades. Margins over
buy-and-hold: clean +20% grind −1.54 USDC (essentially tied), +30% grind
−54.91, pullback −70.22, noisy uptrend −146.55, downtrend +1898.48,
V-shape +910.15, stairs +1696.10. Honest weak spots: 24–42h chop
(−392 to −730) and spike noise (−649), where range legs look like trends
at these window lengths. `grade-local` run twice gives identical
`result_sha256` and action-log hashes.

Run by the grader as `python3 -P -s main.py`; the protocol shim in
`vendor/makefun_bars.py` is the kit SDK, vendored unchanged.
