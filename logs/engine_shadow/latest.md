# Engine shadow v1.3.1 — 2026-12-14

Forward record of the frozen engines from **2026-12-01** (offense_lab rules; no real money). Balanced is the fixed C3 book (trial 51); live regime (context): `neutral`.

## What each engine says

| Engine | State | Since | Switch today | Holds from the next session |
|---|---|---|---|---|
| O11 O9, 50-day exit only when credit confirms (−8% stop unconditional) | **DEFENSE** | 2026-12-07 | no | SGOV 60%, GLD 20%, TLT 20% |
| O9 O7, fast exit (QQQ < 50d or −8%) to Balanced, slow re-entry | **DEFENSE** | 2026-12-07 | no | SGOV 60%, GLD 20%, TLT 20% |
| O7 Three-state O2: Offense / Balanced (mixed) / Defense (SPY < 200d) | **DEFENSE** | 2026-12-07 | no | SGOV 60%, GLD 20%, TLT 20% |

## Reference line — CM crash mode (trial 57, fragile pass, NOT adopted)

- Says **BALANCED** since 2026-12-01. **Differs from O11** (DEFENSE).
- Crash flag last fired: 2026-11-20.
- Monitored only: it never changes the model book or the Decision page.

## Since the start

| Book | Return % | Max drawdown % | Drawdown now % |
|---|---|---|---|
| O11 | -0.41 | -1.44 | -1.27 |
| CM (reference, not adopted) | -3.31 | -4.15 | -4.15 |
| O9 | -0.41 | -1.44 | -1.27 |
| O7 | -0.41 | -1.44 | -1.27 |
| SPY | -5.63 | -5.65 | -5.65 |
| MODEL_BOOK | -0.33 | -1.44 | -1.23 |

Judged at the monthly review against the offense-lab bar; a short record proves little either way.

*engine_shadow.py v1.3.1. Research, not personalized advice.*
