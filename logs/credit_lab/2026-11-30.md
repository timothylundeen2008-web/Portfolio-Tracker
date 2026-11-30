# Credit lab — 2026-11-30 (v1.0.1)

Research, not personalized advice. Pre-registered in claude/credit_lab_2026-11-30.md. Long-term trials 51 → 54.

Window E 2007-07-02 → 2026-11-27; halves E1 → 2016-12-30, E2 2017-01-03 →. O11 unchanged except the credit confirmation; Balanced fixed C3; 5 bp/turnover; 1-session lag. Window and stress returns are measured from the close before each start date; calendar years 2007 (from 07-02) and the current year are partial. The bar is applied to the reported figures (2 decimals). A whipsaw is a return to Offense within 40 sessions of a fast exit.

**RESULT: FAIL — no candidate passes; the live gate stays.** Final per the pre-registration.

| | Credit rule | CAGR E | E1 | E2 | Max DD | Worst yr | Fast exits | Whipsaws | Switches/yr | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| C0 | VWEHX/VFITX, 2 closes (live) | 10.22% | 5.32% | 15.14% | -19.34% | -12.18% | 36 | 29 | 7.88 | baseline |
| C1 | HYG/IEF, 2 closes | 10.02% | 4.57% | 15.51% | -19.34% | -12.18% | 37 | 31 | 7.94 | FAIL |
| C2 | VWEHX/VFITX or HYG/IEF, 2 closes each | 9.66% | 4.22% | 15.15% | -19.34% | -12.18% | 41 | 34 | 8.30 | FAIL |
| C3 | VWEHX/VFITX, 1 close | 10.36% | 5.41% | 15.32% | -19.34% | -12.18% | 36 | 29 | 7.88 | FAIL |
| SPY | — | 10.45% | 6.47% | 14.40% | -55.19% | | | | | |

## Why each candidate passed or failed
- **C1**: A1 CAGR 10.02% < C0 10.22% + 0.3; A2 a half below C0 − 0.05 (E1 4.57 vs 5.32, E2 15.51 vs 15.14); B1 max DD -19.34% not 2.0 pts shallower than C0 -19.34%; B2 CAGR 10.02% < C0 10.22%; B3 a half below C0 − tolerance
- **C2**: A1 CAGR 9.66% < C0 10.22% + 0.3; A2 a half below C0 − 0.05 (E1 4.22 vs 5.32, E2 15.15 vs 15.14); B1 max DD -19.34% not 2.0 pts shallower than C0 -19.34%; B2 CAGR 9.66% < C0 10.22%; B3 a half below C0 − tolerance
- **C3**: A1 CAGR 10.36% < C0 10.22% + 0.3; B1 max DD -19.34% not 2.0 pts shallower than C0 -19.34%

## Stress windows (total return)

| Window | C0 | C1 | C2 | C3 | SPY |
|---|---|---|---|---|---|
| GFC (2007-10-09 → 2009-03-09) | -9.70% | -9.70% | -9.70% | -9.70% | -54.77% |
| Euro / US downgrade (2011-07-22 → 2011-10-03) | -6.09% | -6.09% | -6.09% | -6.09% | -17.84% |
| Oil / China (2015-07-20 → 2016-02-11) | -10.98% | -10.98% | -10.98% | -10.98% | -12.98% |
| Q4 2018 (2018-09-20 → 2018-12-24) | -9.87% | -8.10% | -9.87% | -7.93% | -18.70% |
| Covid (2020-02-19 → 2020-03-23) | -7.34% | -7.34% | -7.34% | -7.34% | -33.40% |
| Rates 2022 (2022-01-03 → 2022-10-12) | -10.83% | -10.83% | -10.83% | -10.83% | -24.06% |
| Yen carry (2024-07-16 → 2024-08-05) | -8.36% | -7.64% | -8.36% | -7.58% | -7.86% |

## Exit timing vs C0 (lead < 0 = earlier; $ = difference on $100k over the next 20 sessions)

**C1** (HYG/IEF, 2 closes)

| C0 exit | Candidate exit | Lead (sessions) | $ vs C0 |
|---|---|---|---|
| — (no exit) | 2009-07-08 |  | -5,452 |
| 2010-02-04 | 2010-01-25 | -8 | +260 |
| 2011-03-16 | 2011-03-11 | -3 | +823 |
| — (no exit) | 2012-06-26 |  | +1,250 |
| — (no exit) | 2012-11-08 |  | -0 |
| 2013-02-26 | — (no exit) |  | +1,313 |
| — (no exit) | 2013-04-18 |  | -4,386 |
| 2013-06-21 | — (no exit) |  | +2,768 |
| 2014-02-04 | 2014-01-28 | -5 | -454 |
| — (no exit) | 2014-04-14 |  | -2,227 |
| 2016-06-15 | 2016-06-14 | -1 | -390 |
| 2018-10-23 | — (no exit) |  | +1,855 |
| 2019-10-03 | 2019-10-02 | -1 | -483 |
| 2020-10-29 | — (no exit) |  | +4,842 |
| 2023-10-05 | 2023-10-25 | 14 | -4,828 |
| 2024-07-29 | 2024-07-30 | 1 | +797 |
| 2024-09-04 | 2024-08-29 | -3 | +1,306 |
| *24 exits on the same day as C0* | | | |

**C2** (VWEHX/VFITX or HYG/IEF, 2 closes each)

| C0 exit | Candidate exit | Lead (sessions) | $ vs C0 |
|---|---|---|---|
| — (no exit) | 2009-07-08 |  | -5,452 |
| 2010-02-04 | 2010-01-25 | -8 | +260 |
| 2011-03-16 | 2011-03-11 | -3 | +823 |
| — (no exit) | 2012-06-26 |  | +1,250 |
| — (no exit) | 2012-11-08 |  | -0 |
| — (no exit) | 2013-04-18 |  | -4,386 |
| 2014-02-04 | 2014-01-28 | -5 | -454 |
| — (no exit) | 2014-04-14 |  | -2,227 |
| 2016-06-15 | 2016-06-14 | -1 | -390 |
| 2019-10-03 | 2019-10-02 | -1 | -483 |
| 2024-09-04 | 2024-08-29 | -3 | +1,306 |
| *30 exits on the same day as C0* | | | |

**C3** (VWEHX/VFITX, 1 close)

| C0 exit | Candidate exit | Lead (sessions) | $ vs C0 |
|---|---|---|---|
| 2011-03-16 | 2011-03-15 | -1 | -287 |
| 2014-02-04 | 2014-01-29 | -4 | +974 |
| 2016-06-15 | 2016-06-14 | -1 | -390 |
| 2016-11-03 | 2016-11-02 | -1 | +94 |
| 2018-10-23 | 2018-10-22 | -1 | +2,026 |
| 2019-10-03 | 2019-10-02 | -1 | -483 |
| 2023-10-05 | 2023-10-04 | -1 | -583 |
| 2024-07-29 | 2024-07-26 | -1 | +866 |
| 2026-02-13 | 2026-02-12 | -1 | -876 |
| *27 exits on the same day as C0* | | | |

## Charter checks (E, calendar years; 2007 partial)

| | Down years beaten | Up years > 10 pts behind | Losing years |
|---|---|---|---|
| C0 | 3 of 4 | 2 | 5 |
| C1 | 3 of 4 | 3 | 5 |
| C2 | 3 of 4 | 4 | 5 |
| C3 | 3 of 4 | 2 | 5 |
