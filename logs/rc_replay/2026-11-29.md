# Regime classifier replay 1.0.5 — trial 51 — 2026-11-29

Pre-registered in `claude/rc_replay_plan_2026-11-28.md`. Research, not personalized advice.

## RL (O11 + classifier-rotated Balanced, as the live model book runs it) vs FO (O11 + fixed C3): **FAIL**
- Fails: 2005-15: RL CAGR 5.07% vs FO 5.38% (needs +0.5) and max DD -20.0% vs -19.34% (needs shallower at no lower CAGR); 2016-26: RL CAGR 14.34% vs FO 14.41% (needs +0.5) and max DD -12.91% vs -12.94% (needs shallower at no lower CAGR)
- Stable (RO, the 2-close protocol, full window): no
- Guard (replay O11 path = offense_lab O11): gap 0.00e+00; core inputs missing on 0.00% of days
- Window 2005-01-03 → 2026-11-27

| | RL | FO | RO | FG | RG | R | F | B | SPY | 60/40 |
|---|---|---|---|---|---|---|---|---|---|---|
| CAGR full | 9.49% | 9.69% | 9.41% | 9.61% | 9.59% | 9.26% | 10.09% | 10.87% | 10.55% | 7.95% |
| CAGR 2005–15 | 5.07% | 5.38% | 5.12% | 5.24% | 5.07% | 6.54% | 7.25% | 7.63% | 7.06% | 6.45% |
| CAGR 2016–26 | 14.34% | 14.41% | 14.12% | 14.40% | 14.54% | 12.10% | 13.08% | 14.29% | 14.34% | 9.57% |
| Max DD full | -20.00% | -19.34% | -19.86% | -19.35% | -20.00% | -27.41% | -30.41% | -32.83% | -55.19% | -34.70% |
| Max DD 2005–15 | -20.00% | -19.34% | -19.86% | -19.35% | -20.00% | -27.41% | -30.41% | -32.83% | -55.19% | -34.70% |
| Max DD 2016–26 | -12.91% | -12.94% | -12.91% | -13.06% | -12.91% | -17.16% | -20.68% | -21.70% | -33.72% | -21.72% |
| Worst year 2005–15 | -13.00% | -12.18% | -13.04% | -12.39% | -13.00% | -14.36% | -17.52% | -18.73% | -36.80% | -19.97% |
| Worst year 2016–25 | -10.09% | -10.92% | -10.30% | -10.90% | -10.09% | -3.56% | -4.89% | -8.65% | -18.18% | -15.62% |
| Sharpe full | 0.82 | 0.83 | 0.81 | 0.82 | 0.82 | 0.89 | 0.9 | 0.88 | 0.63 | 0.72 |
| Turnover (×) | 17503.5 | 15639.0 | 16687.0 | 15697.0 | 17423.0 | 12933.5 | 0.0 | 0.0 |  |  |

Books: RL = O11 + rotated gated Balanced, switching on the first close (trial 51, the live model book); FO = O11 + fixed C3 ungated (as validated); RO = RL with 2-close confirmation (the documented protocol; stability check); FG = O11 + fixed C3 gated; RG = RL with the Markets growth composite (caveat: first-release payroll and retail levels mix vintages across benchmark revisions); R / F / B = RL's rotated book / fixed C3 / base with no engine. Rotated Balanced books use that session's targets (as the live book); the engine state lags one session.
Known deviation: live passes top-20 concentration (manual 50.8% in 2026); no history exists, so the replay's valuation guard runs on CAPE alone.

## Regimes (from 2005)
- RL's Balanced book changed on 1696 days; regime changes: RL 685, RO 346
- Share of days (RL): credit_stress 34.0%, inflationary_repression 24.5%, goldilocks 10.6%, liquidity_crisis 9.1%, neutral 6.8%, restrictive_tightening 4.3%, stagflation 4.1%, transition_ambiguous 3.0%, term_premium_repricing 2.8%, hard_repression 0.8%
- With growth (RG): credit_stress 31.8%, inflationary_repression 23.0%, liquidity_crisis 9.1%, goldilocks 7.7%, neutral 6.6%, growth_scare 5.7%, transition_ambiguous 5.1%, restrictive_tightening 4.3%, stagflation 3.2%, term_premium_repricing 2.7%, hard_repression 0.8%
- Growth composite states: NEUTRAL 42.7%, EXPANDING 35.7%, DETERIORATING 10.8%, CONTRACTING 10.8%
- Spells 2007–09, 2020, 2022 (RO, confirmed): 2007-05-25 restrictive_tightening; 2007-07-11 term_premium_repricing; 2007-07-30 credit_stress; 2007-08-14 neutral; 2007-08-16 credit_stress; 2007-09-12 liquidity_crisis; 2007-09-14 credit_stress; 2007-10-02 neutral; 2007-10-25 credit_stress; 2007-11-12 liquidity_crisis; 2007-12-18 credit_stress; 2008-01-02 stagflation; 2008-01-04 credit_stress; 2008-01-10 liquidity_crisis; 2008-02-07 stagflation; 2008-02-11 liquidity_crisis; 2008-02-21 stagflation; 2008-03-06 liquidity_crisis; 2008-03-25 stagflation; 2008-04-22 inflationary_repression; 2008-05-19 credit_stress; 2008-05-29 inflationary_repression; 2008-07-01 liquidity_crisis; 2008-07-22 inflationary_repression; 2008-09-15 liquidity_crisis; 2008-11-04 inflationary_repression; 2008-11-20 liquidity_crisis; 2008-12-12 inflationary_repression; 2008-12-30 credit_stress; 2009-01-05 inflationary_repression; 2009-01-08 credit_stress; 2009-02-25 liquidity_crisis; 2009-03-03 credit_stress; 2009-03-11 liquidity_crisis; 2009-04-03 credit_stress; 2009-07-08 liquidity_crisis; 2009-07-14 credit_stress; 2009-08-21 liquidity_crisis; 2009-08-28 credit_stress; 2009-10-13 liquidity_crisis

## Credit map (BAA10Y → HY-equivalent)
- Overlap 2023-11-28 → 2026-11-24 (746 days); HY [2.59, 4.61], BAA [1.36, 2.02]; tail slopes hi 4.67, lo 4.67 (full 1.00)
- Sanity (not a bar): 2007-06-01: HYeq 2.95 vs ICE ≈ 2.4; 2008-12-15: HYeq 23.65 vs ICE ≈ 21.8; 2020-03-23: HYeq 15.3 vs ICE ≈ 10.9; 2022-07-05: HYeq 6.43 vs ICE ≈ 5.8
- Minimum daily coverage: RL 0.97, FO 0.97, RO 0.97, FG 0.97, R 0.97, F 0.97, B 0.97, RG 0.97
- CAPE: Shiller's file ends; the last value (30.81) is carried forward from 2023-10-31 (771 sessions; RL goldilocks on 342 of them; the guard blocks only at CAPE ≥ 40)
- Data notes: RSAFS: 113 observations predate ALFRED (from its first vintage, usable after a fixed lag); step at the seam 2001-05-01 → 2001-06-01: 292218 → 292897; UMCSENT: 103 observations predate ALFRED (from its first vintage, usable after a fixed lag); step at the seam 1998-07-01 → 1998-08-01: 105.2 → 104.4; ICSA: 1012 observations predate ALFRED (from its first vintage, usable after a fixed lag); step at the seam 2009-05-23 → 2009-05-30: 625000 → 621000; CAPE (Shiller) ends 2023-09-01 at 30.8; carried forward after 2023-10-31

*rc_replay.py 1.0.5*
