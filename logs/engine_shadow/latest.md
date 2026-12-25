# Engine shadow v1.3.1 — 2026-12-24

Forward record of the frozen engines from **2026-12-01** (offense_lab rules; no real money). Balanced is the fixed C3 book (trial 51); live regime (context): `neutral`.

## What each engine says

| Engine | State | Since | Switch today | Holds from the next session |
|---|---|---|---|---|
| O11 O9, 50-day exit only when credit confirms (−8% stop unconditional) | **BALANCED** | 2026-12-24 | **yes** (DEFENSE → BALANCED) | VGT 17%, SCHD 14%, GLD 10%, TLT 7%, KMLM 7%, XLE 5% (+11 more) |
| O9 O7, fast exit (QQQ < 50d or −8%) to Balanced, slow re-entry | **BALANCED** | 2026-12-24 | **yes** (DEFENSE → BALANCED) | VGT 17%, SCHD 14%, GLD 10%, TLT 7%, KMLM 7%, XLE 5% (+11 more) |
| O7 Three-state O2: Offense / Balanced (mixed) / Defense (SPY < 200d) | **BALANCED** | 2026-12-24 | **yes** (DEFENSE → BALANCED) | VGT 17%, SCHD 14%, GLD 10%, TLT 7%, KMLM 7%, XLE 5% (+11 more) |

## Reference line — CM crash mode (trial 57, fragile pass, NOT adopted)

- Says **BALANCED** since 2026-12-01. Same state as O11.
- Crash flag last fired: 2026-11-20.
- Monitored only: it never changes the model book or the Decision page.

## Since the start

| Book | Return % | Max drawdown % | Drawdown now % |
|---|---|---|---|
| O11 | -1.06 | -2.07 | -1.92 |
| CM (reference, not adopted) | -0.50 | -4.62 | -1.37 |
| O9 | -1.06 | -2.07 | -1.92 |
| O7 | -1.06 | -2.07 | -1.92 |
| SPY | +0.49 | -6.85 | 0.00 |
| MODEL_BOOK | -0.99 | -2.04 | -1.88 |

Judged at the monthly review against the offense-lab bar; a short record proves little either way.

*engine_shadow.py v1.3.1. Research, not personalized advice.*
