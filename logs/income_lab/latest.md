# Income lab (Book C, paper only): 2026-12-27

*income_lab.py v1.0.4. Rules: claude/book_c_income_draft_2026-12-26.md. Research, not personalized advice.*

**Verdict: no mix passed; Book C holds safe bonds only (I0) on paper.**
Passed: none. Covered calls earned a place: no. Safe bonds alone do NOT meet bars 1 to 3.

Covered-call history before 2002 (I3, I4): daily moves from the S&P 500 (x0.62 up, x0.70 down) before 2002-03-22, reset to the covered-call index's own published yearly returns (2000 +24.1%, 2001 +6.0%, early 2002 +3.2%); Cboe's put-write file was not used: 556 of 557 sessions have no row (first: 1999-12-31, 2000-01-03, 2000-01-04, 2000-01-05, 2000-01-06). Year-ends match Cboe's published returns, days between them are approximate: read a pass or fail by under 4 points as marginal. This shape tends to understate the 2000-02 fall by 1 to 2 points of the covered-call slice.

| Mix | Return/yr** | Worst fall | Lowest paycheck* | Value after 10 yrs*, median / worst | Beats I0: all / first / second half | Result |
|---|---|---|---|---|---|---|
| I0 Safe bonds only (hurdle) | 4.01% | -13.80% | 70.6% of start | 77.2% / 50.8% |  | hurdle |
| I1 40% S&P 500 | 5.59% | -23.54% | 82.6% of start | 92.7% / 65.4% | 82.4% / 64.7% / 100.0% | FAIL: 1 drop |
| I2 40% SCHD | 5.63% | -26.40% | 83.9% of start | 89.4% / 72.4% | 73.5% / 47.1% / 100.0% | FAIL: 1 drop, 3 principal, 4 hurdle |
| I3 40% covered calls | 4.27% | -17.39% | 85.8% of start | 77.5% / 62.5% | 51.5% / 3.9% / 99.0% | FAIL: 3 principal, 4 hurdle |
| I4 60% covered calls | 4.70% | -25.59% | 83.3% of start | 80.2% / 65.7% | 56.4% / 12.7% / 100.0% | FAIL: 1 drop, 3 principal, 4 hurdle |
| I5 40% O11 engine | 5.87% | -10.41% | 87.0% of start | 90.2% / 77.8% | 79.9% / 59.8% / 100.0% | FAIL: 4 hurdle |

*After inflation. 204 start months (1999-12 to 2016-11); they overlap heavily, so only two to three are independent.
Bars: fall shallower than 20%; paycheck at least 80%; value at least 90% / 65%; beats I0 in at least 60% of start months, in all and each half.
**Before inflation and withdrawals. I5 uses O11, whose rules were chosen on much of this same history: a pass there is weaker evidence.

Covered calls against I1 (needs 60%): I3 10.3%, I4 7.4%.

## Bad markets (before withdrawals)

| Mix | 2000-02 | 2008 | 2020 | 2022 |
|---|---|---|---|---|
| I0 | 31.5% | 10.1% | 1.9% | -11.8% |
| I1 | -10.3% | -22.6% | -13.0% | -14.6% |
| I2 | -4.3% | -25.6% | -12.3% | -10.6% |
| I3 | -0.4% | -13.4% | -11.4% | -11.6% |
| I4 | -10.7% | -22.6% | -17.6% | -14.0% |
| I5 | 10.6% | 0.4% | -2.5% | -9.0% |

## The 5-year build phase (after inflation, nothing withdrawn)

| Mix | Worst | Median | Stretches that lost value |
|---|---|---|---|
| I0 | -19.7% | 8.5% | 30.3% |
| I1 | -12.5% | 15.8% | 3.4% |
| I2 | -15.9% | 15.8% | 6.8% |
| I3 | -10.1% | 9.4% | 18.9% |
| I4 | -13.0% | 9.8% | 12.1% |
| I5 | -0.7% | 16.2% | 0.4% |

## Other starting paychecks (report only)

| Mix | 3.5%: bars failed | 4.5%: bars failed |
|---|---|---|
| I1 | 1 drop | 1 drop, 2 paycheck, 3 principal |
| I2 | 1 drop, 4 hurdle | 1 drop, 2 paycheck, 3 principal, 4 hurdle |
| I3 | 3 principal, 4 hurdle | 2 paycheck, 3 principal, 4 hurdle |
| I4 | 1 drop, 3 principal, 4 hurdle | 1 drop, 2 paycheck, 3 principal, 4 hurdle |
| I5 | none | 2 paycheck, 3 principal, 4 hurdle |

## Income funds from the video: 0% until eligible (report only)

| Fund | Owns | Since | Pays/yr | Total return/yr | What it owns | Same-risk mix | Worst fall, fund / owns | Status |
|---|---|---|---|---|---|---|---|---|
| TSPY | SPY | 2024-08-16 | 15.0% | 13.9% | 14.6% | 13.8% | -18.0% / -18.8% | not yet: 28 months of history (needs 36); does not beat its same-risk mix by 0.5 pt/yr throughout |
| GPIX | SPY | 2023-10-30 | 8.7% | 20.3% | 22.1% | 20.0% | -17.5% / -18.8% | not yet: does not beat its same-risk mix by 0.5 pt/yr throughout |
| SPYI | SPY | 2022-08-31 | 12.4% | 13.5% | 17.1% | 14.4% | -16.5% / -18.8% | not yet: does not beat its same-risk mix by 0.5 pt/yr throughout |
| QQQI | QQQ | 2024-01-31 | 14.9% | 15.5% | 18.3% | 16.3% | -20.0% / -22.8% | not yet: 35 months of history (needs 36); does not beat its same-risk mix by 0.5 pt/yr throughout |
| GPIQ | QQQ | 2023-10-30 | 10.8% | 22.3% | 24.8% | 22.4% | -21.1% / -22.8% | not yet: does not beat its same-risk mix by 0.5 pt/yr throughout |
| JEPQ | QQQ | 2022-05-05 | 11.8% | 13.9% | 17.7% | 14.6% | -20.1% / -22.8% | not yet: does not beat its same-risk mix by 0.5 pt/yr throughout |
| QYLD | QQQ | 2013-12-13 | 11.3% | 8.1% | 18.3% | 12.2% | -24.8% / -35.1% | not yet: does not beat its same-risk mix by 0.5 pt/yr throughout |
| IWMI | IWM | 2024-06-26 | 15.6% | 12.5% | 13.6% | 12.0% | -23.9% / -27.5% | not yet: 30 months of history (needs 36); does not beat its same-risk mix by 0.5 pt/yr throughout |
| XLEI | XLE | 2025-07-31 | 21.8% | 24.5% | 32.1% | 22.8% | -15.0% / -18.7% | not yet: 17 months of history (needs 36); does not beat its same-risk mix by 0.5 pt/yr throughout |
| WEEI | XLE | 2024-05-02 | 12.3% | 12.9% | 15.6% | 13.4% | -18.8% / -20.1% | not yet: 32 months of history (needs 36); does not beat its same-risk mix by 0.5 pt/yr throughout |
| IGLD | GLD | 2021-03-05 | 11.2% | 9.0% | 13.6% | 11.9% | -32.7% / -34.9% | not yet: does not beat its same-risk mix by 0.5 pt/yr throughout |
| IAUI | GLD | 2025-06-06 | 12.6% | 0.4% | 4.8% | 5.2% | -31.0% / -34.9% | not yet: 19 months of history (needs 36); does not beat its same-risk mix by 0.5 pt/yr throughout |

Sources used: SPY: SPY 2000-01 to 2026-12; SCHD: VIVAX 2000-01 to 2003-11, DVY 2003-11 to 2011-10, SCHD 2011-10 to 2026-12; NOTE: VFITX 2000-01 to 2026-12; TIPS: VFITX 2000-01 to 2000-06, VIPSX 2000-06 to 2003-12, TIP 2003-12 to 2010-08, SCHP 2010-08 to 2026-12; BILL: ^IRX 2000-01 to 2007-05, BIL 2007-05 to 2020-06, SGOV 2020-06 to 2026-12; BXM: PUT_STANDIN 2000-01 to 2002-03, CBOE_BXM 2002-03 to 2026-12.

Most of these funds have only lived through a rising market. With 12 funds, one can pass by luck.
