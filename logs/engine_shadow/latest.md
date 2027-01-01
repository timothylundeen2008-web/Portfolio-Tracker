# Engine shadow v1.3.2 — 2026-12-31

Forward record of the frozen engines from **2026-12-01** (offense_lab rules; no real money). Balanced is the fixed C3 book (trial 51); live regime (context): `neutral`.

## What each engine says

| Engine | State | Since | Switch today | Holds from the next session |
|---|---|---|---|---|
| O11 O9, 50-day exit only when credit confirms (−8% stop unconditional) | **DEFENSE** | 2026-12-31 | **yes** (BALANCED → DEFENSE) | SGOV 60%, GLD 20%, TLT 20% |
| O9 O7, fast exit (QQQ < 50d or −8%) to Balanced, slow re-entry | **DEFENSE** | 2026-12-31 | **yes** (BALANCED → DEFENSE) | SGOV 60%, GLD 20%, TLT 20% |
| O7 Three-state O2: Offense / Balanced (mixed) / Defense (SPY < 200d) | **DEFENSE** | 2026-12-31 | **yes** (BALANCED → DEFENSE) | SGOV 60%, GLD 20%, TLT 20% |

## Reference line — CM crash mode (trial 57, fragile pass, NOT adopted)

- Says **BALANCED** since 2026-12-01. **Differs from O11** (DEFENSE).
- Crash flag last fired: 2026-11-20.
- Monitored only: it never changes the model book or the Decision page.

## Since the start

| Book | Return % | Max drawdown % | Drawdown now % |
|---|---|---|---|
| O11 | -2.58 | -3.42 | -3.42 |
| CM (reference, not adopted) | -1.91 | -4.62 | -2.76 |
| O9 | -2.58 | -3.42 | -3.42 |
| O7 | -2.58 | -3.42 | -3.42 |
| SPY | -1.80 | -6.85 | -2.27 |
| MODEL_BOOK | -2.50 | -3.39 | -3.39 |

Judged at the monthly review against the offense-lab bar; a short record proves little either way.

*engine_shadow.py v1.3.2. Research, not personalized advice.*
