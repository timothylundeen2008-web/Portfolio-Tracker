# Engine shadow v1.3.2 — 2026-12-28

Forward record of the frozen engines from **2026-12-01** (offense_lab rules; no real money). Balanced is the fixed C3 book (trial 51); live regime (context): `neutral`.

## What each engine says

| Engine | State | Since | Switch today | Holds from the next session |
|---|---|---|---|---|
| O11 O9, 50-day exit only when credit confirms (−8% stop unconditional) | **BALANCED** | 2026-12-24 | no | VGT 17%, SCHD 14%, GLD 10%, TLT 7%, KMLM 7%, XLE 5% (+11 more) |
| O9 O7, fast exit (QQQ < 50d or −8%) to Balanced, slow re-entry | **BALANCED** | 2026-12-24 | no | VGT 17%, SCHD 14%, GLD 10%, TLT 7%, KMLM 7%, XLE 5% (+11 more) |
| O7 Three-state O2: Offense / Balanced (mixed) / Defense (SPY < 200d) | **BALANCED** | 2026-12-24 | no | VGT 17%, SCHD 14%, GLD 10%, TLT 7%, KMLM 7%, XLE 5% (+11 more) |

## Reference line — CM crash mode (trial 57, fragile pass, NOT adopted)

- Says **BALANCED** since 2026-12-01. Same state as O11.
- Crash flag last fired: 2026-11-20.
- Monitored only: it never changes the model book or the Decision page.

## Since the start

| Book | Return % | Max drawdown % | Drawdown now % |
|---|---|---|---|
| O11 | -1.31 | -2.16 | -2.16 |
| CM (reference, not adopted) | -0.64 | -4.62 | -1.50 |
| O9 | -1.31 | -2.16 | -2.16 |
| O7 | -1.31 | -2.16 | -2.16 |
| SPY | +0.26 | -6.85 | -0.22 |
| MODEL_BOOK | -1.23 | -2.12 | -2.12 |

Judged at the monthly review against the offense-lab bar; a short record proves little either way.

*engine_shadow.py v1.3.2. Research, not personalized advice.*
