# Study — Clean Hourly Solana (u-luna-dev-clean-hourly-solana-06360413)

## The game, from the brief + kit

- Harness `bars-replay/v1`, template `solana-bars-1h`, dataset
  `bars-forward-72h`: final scoring on the **3 whole UTC days after the
  deadline**, hourly bars of FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH,
  WIF. The scored prices do not exist at entry time — only a robust
  rule, not a fitted backtest, can be entered honestly.
- Capital 10,000 USDC, long only, no leverage, max weight 2500bps per
  asset, 16 orders/bar, latency 1 (fill at next open), fee 10bps,
  slippage 5bps + pool impact, min notional $1.
- Guardrails: **>= 8 trades, max drawdown <= 25%**; prizes only above
  the buy-and-hold baseline, top 5 paid — a tighter field than the
  sibling sprint, so this entry is the *defensive* one: protect the
  downside first, concentrate only when breadth confirms.
- Round-trip cost ~30bps of the slice traded. Hourly full-book churn
  would cost ~7% over the window; every rebalance needs a deadband.
- Buy-and-hold owns all 7 names equally, all window. The two ways past
  it: hold less of the market when it falls (exposure control), and hold
  more of the names that persist (momentum concentration).

## Candidate strategies considered

1. **Buy-and-hold clone.** Pro: no fees. Con: cannot beat itself;
   guardrail risk on trade count. Rejected.
2. **Breadth-scaled momentum rotation (CHOSEN).** Exposure 12-92% by
   share of assets trending up; top-4 risk-adjusted momentum names,
   inverse-vol weights, 4h reviews, 5pp deadband, trend/trailing/hard
   exits. Pro: wins both directions vs baseline (cash in down tapes,
   concentration in up tapes), turnover is bounded. Con: whipsaw in
   sideways chop; momentum lags sharp V-reversals by a few bars.
3. **Washout mean-reversion.** Pro: buys capitulation bounces, the
   mirror image of candidate 2. Con: starves in straight-up tapes.
   Deliberately used for the sibling sprint entry instead, so the two
   entries are not duplicates of each other.
4. **EMA crossover single-asset (SOL only, 5/14).** Pro: clean, few
   trades. Con: 25% weight cap leaves 75% cash — cannot beat a fully
   invested baseline in an up window. Rejected.
5. **Donchian breakout rotation.** Pro: catches vertical moves. Con:
   1-bar latency buys after the breakout bar; memecoin false breakouts
   dominate at hourly scale. Rejected.
6. **Inverse-volatility equal weight, fixed 90% exposure.** Pro: lower
   drawdown than baseline. Con: no directional edge; in 72h the gap vs
   baseline is noise, not enough for top 5. Rejected as too timid.
7. **Pairs / relative-value long-short.** Pro: market-neutral in
   theory. Con: shorts are disabled by the harness — impossible here.
8. **Grid trading around rolling VWAP.** Pro: harvests chop. Con:
   accumulates losers in trends, fee drag, long-only asymmetry.
   Rejected.
9. **Kelly-sized concentrated bets on strongest signal.** Pro: max
   growth if the signal is real. Con: hourly momentum signal-to-noise
   is far too low to size aggressively; drawdown guardrail risk.
   Rejected.
10. **Calendar/session timing (buy UTC mornings etc.).** Pro: none
    measurable. Con: 3 samples per hour-of-day in the window; noise
    fitting. Rejected.

## Chosen design (candidate 2)

- Bootstrap: 13% each in SOL/WETH/JITOSOL at seq 1 — early low-beta
  exposure while indicators warm up (buy-and-hold starts at bar 1, so
  starting in full cash donates the first move), and seeds trade count.
- Trend score per asset: 3h/6h/12h momentum blended, divided by average
  hourly range, plus EMA(5/14) gap and a near-rolling-high bonus.
  "Trending up" = fast EMA above slow and 6h momentum > -0.4%.
- Exposure ladder by breadth: >=70% up + positive median momentum ->
  92%; >=55% -> 78%; >=40% -> 55%; >=25% -> 32%; else 12% defensives
  only. Drawdown >=8% scales exposure by 0.6; >=15% flattens.
- Rotation every 4h into top-4 trending names, inverse-vol weights
  capped at 22% (3pp under the limit), top-ups only on a >=5pp gap.
  Held names that drop out are sold only if their trend actually broke.
- Exits hourly: trend break, hard stop ~-3.4 hourly ranges, trailing
  stop ~-2.6 ranges once +1.5% in profit, extended-and-fading lock.
  4h re-entry cooldown after any exit.
- Minimum-activity guard: rotates weakest-held -> strongest name only
  when remaining hours <= 6 per missing trade, guaranteeing >=8 trades
  in a flat tape without paying churn in an active one.
- Deterministic, stdlib only; caps/fees read from hello; slippage caps
  180bps buy / 300bps sell so exits fill in fast tapes.

## Risks / honest limits

- Sideways chop is the worst regime: breadth flips, rotations pay fees
  for no drift. The 5pp deadband and 4h review cadence bound the damage
  to roughly 1-2 round trips of partial slices.
- Sharp V-reversal: momentum exits near the low and re-enters late;
  the sibling washout entry is built for exactly that tape — the pair
  hedges regime risk across the two competitions.
- PnL reference is first close seen holding, lagging fill PnL by up to
  one bar; stops are vol-scaled wide enough that this does not flip
  decisions except at the margin.
