"""
cross_asset.py  (v1.2 — December 2026)
======================================
v1.2 (2026-12-28, N153/N154/N155): wording only, no vote changes.
  * Credit: says whether spreads are narrowing or widening, instead of "being
    repriced" on the level alone.
  * Rates: low breakevens rule out an inflation story; they do not prove term
    premium. The 2-year against the 10-year is read when it is supplied.
  * "Majority" only when more than half the live lanes agree.
v1.1 (2026-11-07, fix_status N37/N38):
  * Credit lane: WATCH when HY OAS has widened by HY_MOM_20D_WATCH (+30bp) or
    more over 20 sessions, even below the 350bp line. On 2026-11-06 HY was
    3.48% (+33bp in 20 sessions, widest of the year) and the lane read CALM.
  * Rates lane: the note now shows the 20-session change of DFII10 next to
    the 3-month one, and says so when they point opposite ways. The STATE
    still follows the 3-month momentum (unchanged).
  Both new inputs are optional; callers that do not pass them get v1 results.
The four-way confirmation panel: CREDIT, RATES, VOL, FX.

WHY THIS IS ASSEMBLY, NOT NEW PLUMBING
--------------------------------------
Almost every input already exists. data_fetcher.fetch_all_indicators() already
returns hy_spread, treasury_10y, tips_real_yield, breakeven, dxy_current and
dxy_20d_change_pct, and indicators.py already scores dollar_divergence,
gold_momentum_gate and auction_demand. They are scored INDIVIDUALLY and never
compared to each other.

That gap is what made 2026-07-29 unreadable from the dashboard:

    credit  HY OAS 2.77%              -> CALM
    rates   30y 5.19% (2007 high),
            DFII10 2.44% (18y high)   -> STRESS
    vol     VIX ~18-19                -> CALM
    fx      DXY ~101.3, top of range  -> CALM-ish

Three of four said "no crisis". One said "repricing". THE DIVERGENCE IS THE
SIGNAL, and no panel in the stack could show it because the four readings never
met.

LEAD-LAG WEIGHTING
------------------
A lone dissenter is not equally meaningful in each lane. Credit leads equity
drawdowns by roughly 2-4 weeks because credit dealers reprice ahead of
volatility-targeting strategies; FX and vol are closer to coincident. So a
solitary CREDIT dissent is a warning, while a solitary FX dissent is usually
noise. The panel weights accordingly and says which lane is dissenting rather
than just reporting a count.

Only new series required: VIX (^VIX via the existing yfinance fetcher).
"""

from __future__ import annotations

from typing import Optional

import pandas as pd

CALM, WATCH, STRESS, UNKNOWN = "CALM", "WATCH", "STRESS", "UNKNOWN"

# How much a lone dissent in each lane should worry you. Derived from lead-lag,
# not from conviction.
LANE_WEIGHT = {"credit": 1.00, "rates": 0.80, "vol": 0.55, "fx": 0.40}

LANE_LEAD = {
    "credit": "Leads equity drawdowns by ~2-4 weeks. A lone credit dissent is "
              "the single most actionable divergence on this panel.",
    "rates":  "Rising real yields press on valuations before they show up in "
              "credit or volatility.",
    "vol":    "Roughly coincident. Useful for sizing convexity, weak as a "
              "leading indicator.",
    "fx":     "Roughly coincident, and noisy. Matters mainly as a transmission "
              "channel — dollar strength tightens global conditions and is a "
              "direct headwind to metals.",
}


HY_MOM_20D_WATCH = 0.30      # pp over 20 sessions: slower widening than the 2-week line, but sustained


CREDIT_MOVE_PP = 0.05        # a spread change under 5bp is not a direction


def credit_direction(mom_2w: Optional[float], mom_20d: Optional[float]) -> str:
    """narrowing / widening / mixed / steady / unknown, from the 2-week and 20-session changes (pp)."""
    m = [float(x) for x in (mom_2w, mom_20d) if x is not None and x == x]
    if not m:
        return "unknown"
    up, dn = any(x >= CREDIT_MOVE_PP - 1e-9 for x in m), any(x <= -CREDIT_MOVE_PP + 1e-9 for x in m)
    return "mixed" if up and dn else "widening" if up else "narrowing" if dn else "steady"


CREDIT_DIRECTION_TEXT = {
    "narrowing": "Spreads are narrowing: elevated, but easing.",
    "widening": "Spreads are widening: stress is building.",
    "mixed": "The 2-week and 20-session changes point opposite ways.",
    "steady": "Spreads are holding steady.",
    "unknown": "Direction unknown: no recent change supplied.",
}


def _vote(state: str, reading: str, note: str = "") -> dict:
    return {"state": state, "reading": reading, "note": note}


# --------------------------------------------------------------------------- #
#  Lanes
# --------------------------------------------------------------------------- #
def credit_lane(hy_oas: Optional[float],
                hy_mom_2w: Optional[float] = None,
                hy_mom_20d: Optional[float] = None) -> dict:
    if hy_oas is None:
        return _vote(UNKNOWN, "n/a", "HY OAS unavailable — the credit lane is "
                                     "dark, which is not the same as calm.")
    widening = (hy_mom_2w or 0) > 0.5
    if hy_oas > 5.0:
        return _vote(STRESS, f"{hy_oas:.2f}%",
                     "Beyond the 500bp liquidity-crisis line."
                     + (" And widening fast." if widening else ""))
    if hy_oas > 3.5:
        return _vote(WATCH, f"{hy_oas:.2f}%",
                     "Above the 350bp line. "
                     + CREDIT_DIRECTION_TEXT[credit_direction(hy_mom_2w, hy_mom_20d)])
    if widening:
        return _vote(WATCH, f"{hy_oas:.2f}%",
                     "Level is tight but the 2-week momentum is widening. "
                     "Direction beats level in this lane.")
    if hy_mom_20d is not None and hy_mom_20d >= HY_MOM_20D_WATCH:
        return _vote(WATCH, f"{hy_oas:.2f}%",
                     f"Below 350bp, but spreads have widened {hy_mom_20d * 100:+.0f}bp over 20 "
                     f"sessions (WATCH at +{HY_MOM_20D_WATCH * 100:.0f}bp). Sustained widening "
                     "from a tight level is how credit leads equity drawdowns.")
    tail = (f" 20-session change {hy_mom_20d * 100:+.0f}bp (WATCH at +{HY_MOM_20D_WATCH * 100:.0f}bp)."
            if hy_mom_20d is not None else "")
    return _vote(CALM, f"{hy_oas:.2f}%",
                 "Below 350bp. Read this as late-cycle risk COMPRESSION, not "
                 "safety — it leaves little room to tighten and a great deal "
                 "to widen." + tail)


def rates_lane(long_real: Optional[float],
               long_real_mom_3m: Optional[float],
               breakeven: Optional[float] = None,
               nom_30y: Optional[float] = None,
               long_real_mom_20d: Optional[float] = None,
               nom_2y_mom_20d: Optional[float] = None,
               nom_10y_mom_20d: Optional[float] = None) -> dict:
    """
    Stress in this lane means "the long end is repricing against risk assets".

    Real yields up with low breakevens is not an inflation story. Whether it is
    the expected Fed path or term premium needs the short end as well: a 2-year
    that rises as much as the 10-year points to the Fed path.
    """
    if long_real is None:
        return _vote(UNKNOWN, "n/a", "DFII10 unavailable.")
    if long_real_mom_3m is None:
        return _vote(WATCH, f"{long_real:.2f}%",
                     "⚠ DFII10 momentum unavailable — direction unknown, so "
                     "this lane cannot confirm or deny.")

    rising = long_real_mom_3m > 0
    reading = f"{long_real:.2f}%" + (f" / 30y {nom_30y:.2f}%" if nom_30y else "")
    v = _rates_lane_core(long_real, long_real_mom_3m, breakeven, rising, reading)
    if rising:
        v["note"] += curve_read(nom_2y_mom_20d, nom_10y_mom_20d)
    horizons = f" [DFII10 3-month {long_real_mom_3m * 100:+.0f}bp"
    if long_real_mom_20d is not None:
        horizons += f", 20-session {long_real_mom_20d * 100:+.0f}bp"
        if (long_real_mom_20d > 0) != rising and abs(long_real_mom_20d) >= 0.05:
            horizons += ("; the last 20 sessions run the OTHER way, so the 3-month "
                         + ("repricing is pausing or reversing" if rising else "easing is pausing or reversing"))
    v["note"] = v["note"] + horizons + "]"
    return v


def curve_read(m2: Optional[float], m10: Optional[float]) -> str:
    """What the 20-session moves of the 2-year and 10-year say about the cause (pp)."""
    if m2 is None or m10 is None or m2 != m2 or m10 != m10:
        return ""
    t = f" Over 20 sessions the 2-year moved {m2 * 100:+.0f}bp and the 10-year {m10 * 100:+.0f}bp"
    if m10 < 0.05 and m2 < 0.05:
        return t + ": too small to name a cause."
    if m2 - m10 >= 0.05:
        return t + ": the short end led, which points to the expected Fed path more than term premium."
    if m2 <= 0.5 * m10 and m10 - m2 >= 0.05:
        return t + ": the long end led, which points to term premium more than the Fed path."
    return t + ": both moved, so the cause is mixed."


def _rates_lane_core(long_real, long_real_mom_3m, breakeven, rising, reading) -> dict:

    if rising and long_real > 2.0:
        diag = ("Long real yields rising from an already-high level: duration "
                "headwind and growth-multiple compression.")
        if breakeven is not None:
            if breakeven < 2.35:
                diag += (f" Breakevens at {breakeven:.2f}% are low, so this is "
                         f"not an inflation story: the rise is in real yields. "
                         f"That can come from the expected Fed path or from term "
                         f"premium; breakevens cannot tell the two apart. Rising "
                         f"real yields hurt long TIPS as well as long nominal bonds.")
            else:
                diag += (f" Breakevens {breakeven:.2f}% are also elevated — "
                         f"inflation compensation is contributing, so real "
                         f"assets carry more of the hedge.")
        return _vote(STRESS, reading, diag)

    if rising:
        return _vote(WATCH, reading,
                     "Long real yields rising but still moderate. Duration is a "
                     "foe; not yet a repricing event.")
    if long_real < 1.0:
        return _vote(CALM, reading,
                     "Long real yields low and not rising — the yield-curve-"
                     "control signature. Duration flips from foe to friend here.")
    return _vote(CALM, reading,
                 "Long real yields high but no longer rising. The repricing may "
                 "be done; confirm with auction demand before adding duration.")


def vol_lane(vix: Optional[float]) -> dict:
    if vix is None:
        return _vote(UNKNOWN, "n/a", "VIX unavailable.")
    if vix >= 30:
        return _vote(STRESS, f"{vix:.1f}",
                     "Acute. Protection is expensive; reduce exposure directly "
                     "rather than buying convexity here.")
    if vix >= 21:
        return _vote(WATCH, f"{vix:.1f}",
                     "Above the 21 line that shifts the risk regime toward "
                     "defensive positioning.")
    return _vote(CALM, f"{vix:.1f}",
                 "Derivatives are not pricing acute stress. If equities are "
                 "falling anyway, that combination favours the "
                 "positioning-unwind reading over the macro-break reading — "
                 "and it makes convexity comparatively cheap.")


def fx_lane(dxy: Optional[float], dxy_20d_change_pct: Optional[float],
            dxy_52w_high: Optional[float] = None) -> dict:
    if dxy is None:
        return _vote(UNKNOWN, "n/a", "DXY unavailable.")
    reading = f"{dxy:.1f}"
    near_high = (dxy_52w_high is not None and dxy_52w_high > 0
                 and dxy >= 0.98 * dxy_52w_high)
    chg = dxy_20d_change_pct

    if chg is not None and chg >= 2.5:
        return _vote(STRESS, reading,
                     f"Dollar up {chg:+.1f}% in 20 sessions — a global "
                     f"tightening impulse and a direct headwind to metals and "
                     f"non-US equity.")
    if near_high or (chg is not None and chg >= 1.0):
        return _vote(WATCH, reading,
                     "Dollar firm"
                     + (" and near its 52-week high" if near_high else "")
                     + ". Hedged international exposure is preferable to "
                       "unhedged here, and it is a standing headwind to gold.")
    return _vote(CALM, reading, "Dollar is not a tightening force at present.")


# --------------------------------------------------------------------------- #
#  The panel
# --------------------------------------------------------------------------- #
def divergence(hy_oas=None, hy_mom_2w=None,
               long_real=None, long_real_mom_3m=None, breakeven=None,
               nom_30y=None, vix=None,
               dxy=None, dxy_20d_change_pct=None, dxy_52w_high=None,
               hy_mom_20d=None, long_real_mom_20d=None,
               nom_2y_mom_20d=None, nom_10y_mom_20d=None) -> dict:
    """
    Build all four lanes and diagnose their agreement.

    Returns a dict with:
        lanes           {lane: vote}
        agreement_pct   0-100, share of KNOWN lanes voting with the leading state
        majority        the leading state: CALM | WATCH | STRESS | UNKNOWN (kept under
                        its old name; read has_majority before calling it one)
        has_majority    True only when more than half the live lanes agree
        tied            True when another state has as many votes
        summary         "3 of 4 lanes read WATCH" / "2 WATCH, 1 STRESS, 1 CALM: no majority"
        dissenters      [lane names]
        flag            "" when aligned, otherwise the divergence warning
        headline        one-line summary for the UI
    """
    lanes = {
        "credit": credit_lane(hy_oas, hy_mom_2w, hy_mom_20d),
        "rates": rates_lane(long_real, long_real_mom_3m, breakeven, nom_30y, long_real_mom_20d,
                            nom_2y_mom_20d, nom_10y_mom_20d),
        "vol": vol_lane(vix),
        "fx": fx_lane(dxy, dxy_20d_change_pct, dxy_52w_high),
    }

    known = {k: v for k, v in lanes.items() if v["state"] != UNKNOWN}
    out = {"lanes": lanes, "n_known": len(known), "n_dark": 4 - len(known)}

    if not known:
        out.update(agreement_pct=None, majority=UNKNOWN, dissenters=[], has_majority=False, tied=False,
                   summary="all lanes dark",
                   flag="All four lanes are dark. No cross-asset read is "
                        "possible; the regime call rests on a single input.",
                   headline="Cross-asset: no data")
        return out

    counts: dict[str, int] = {}
    for v in known.values():
        counts[v["state"]] = counts.get(v["state"], 0) + 1
    majority = max(counts, key=lambda k: counts[k])
    agreement = 100.0 * counts[majority] / len(known)
    dissenters = [k for k, v in known.items() if v["state"] != majority]

    top = counts[majority]
    has_majority = 2 * top > len(known)
    tally = ", ".join(f"{n} {st}" for st, n in sorted(counts.items(), key=lambda kv: -kv[1]))
    summary = (f"{top} of {len(known)} lanes read {majority}" if has_majority else f"{tally}: no majority")
    out.update(agreement_pct=round(agreement, 1), majority=majority,
               dissenters=dissenters, has_majority=has_majority,
               tied=sum(1 for n in counts.values() if n == top) > 1, summary=summary)

    if not dissenters:
        out["flag"] = ""
        out["headline"] = (f"Cross-asset ALIGNED: all {len(known)} live lanes "
                           f"read {majority}.")
        return out

    worst = max(dissenters, key=lambda k: LANE_WEIGHT.get(k, 0.5))
    weight = LANE_WEIGHT.get(worst, 0.5)
    severity = ("HIGH" if weight >= 0.9 else
                "MODERATE" if weight >= 0.7 else "LOW")

    # Built on its own line: reusing quotes inside a nested f-string is only
    # legal on Python 3.12+, and the scheduled workflows ran 3.11 -- this
    # module failed to import in every automated log from at least 2026-08-30.
    dissent_str = ", ".join("%s (%s)" % (d, lanes[d]["state"]) for d in dissenters)
    if has_majority:
        out["flag"] = (f"DIVERGENCE ({severity}): {summary}, but {dissent_str} "
                       f"disagree{'s' if len(dissenters) == 1 else ''}. "
                       f"Highest-weight dissenter is {worst.upper()}. {LANE_LEAD.get(worst, '')}")
        out["headline"] = f"Cross-asset SPLIT: {summary}, {worst} dissenting"
    else:
        lane_str = ", ".join("%s (%s)" % (k, v["state"]) for k, v in known.items())
        out["flag"] = (f"DIVERGENCE ({severity}): no majority: {lane_str}. "
                       f"{LANE_LEAD.get(worst, '')}").strip()
        out["headline"] = f"Cross-asset SPLIT: {summary}"
    out["dissent_severity"] = severity
    out["dissent_weight"] = weight
    return out


def from_raw(raw: dict, sig=None, vix: Optional[float] = None,
             dxy_52w_high: Optional[float] = None) -> dict:
    """
    Adapter for the existing data shapes.

    `raw` is fetch_all_indicators()'s dict; `sig` is a SignalSet (or anything
    with the same attribute names). Uses getattr/get defensively so a schema
    change degrades one lane instead of raising — the same pattern as
    checklist_tab._get().
    """
    def g(name, default=None):
        if sig is None:
            return default
        if isinstance(sig, dict):
            return sig.get(name, default)
        return getattr(sig, name, default)

    return divergence(
        hy_oas=g("hy_oas", raw.get("hy_spread")),
        hy_mom_2w=g("hy_oas_mom_2w"),
        long_real=g("long_real_yield", raw.get("tips_real_yield")),
        long_real_mom_3m=g("long_real_mom_3m"),
        breakeven=g("breakeven_10y", raw.get("breakeven")),
        nom_30y=raw.get("treasury_30y"),
        vix=vix,
        dxy=raw.get("dxy_current"),
        dxy_20d_change_pct=raw.get("dxy_20d_change_pct"),
        dxy_52w_high=dxy_52w_high,
    )


def selftest() -> dict:
    """Reproduce 2026-07-29 and confirm the divergence is flagged."""
    d = divergence(hy_oas=2.77, hy_mom_2w=0.0,
                   long_real=2.44, long_real_mom_3m=0.48, breakeven=2.26,
                   nom_30y=5.19, vix=18.5,
                   dxy=101.3, dxy_20d_change_pct=0.4, dxy_52w_high=101.80)
    failures = []
    if not d["flag"]:
        failures.append("No divergence flagged on the 2026-07-29 input set")
    if d["lanes"]["rates"]["state"] != STRESS:
        failures.append(f"Rates lane read {d['lanes']['rates']['state']}, "
                        f"expected STRESS")
    if d["lanes"]["credit"]["state"] != CALM:
        failures.append(f"Credit lane read {d['lanes']['credit']['state']}, "
                        f"expected CALM")
    if "term premium" not in d["lanes"]["rates"]["note"].lower():
        failures.append("Rates lane failed to diagnose term premium from the "
                        "real-yields-up / breakevens-down combination")
    # v1.1: 20-session credit momentum and the rates-lane horizons
    if credit_lane(3.48, 0.22, 0.33)["state"] != WATCH:
        failures.append("HY 3.48% widened +33bp in 20 sessions must read WATCH (2026-11-06)")
    if credit_lane(3.48, 0.22, 0.29)["state"] != CALM:
        failures.append("HY 3.48% with +29bp in 20 sessions must stay CALM")
    if credit_lane(3.48, 0.22)["state"] != CALM:
        failures.append("without the 20-session input the v1 result must be unchanged")
    if credit_lane(3.20, 0.0, 0.30)["state"] != WATCH:
        failures.append("exactly +30bp in 20 sessions must read WATCH (the line is inclusive)")
    r_ = rates_lane(2.60, 0.10, 2.23, 5.25, -0.32)
    if r_["state"] != STRESS or "OTHER way" not in r_["note"] or "-32bp" not in r_["note"]:
        failures.append(f"rates lane must keep the 3-month state and flag the opposite 20-session move: {r_}")
    if "OTHER way" in rates_lane(2.60, 0.10, 2.23, 5.25, 0.02)["note"]:
        failures.append("a 20-session move under 5bp must not be called a reversal")
    if divergence(hy_oas=3.48, hy_mom_2w=0.22, hy_mom_20d=0.33)["lanes"]["credit"]["state"] != WATCH:
        failures.append("divergence() must pass the 20-session credit momentum through")
    # v1.2: direction, cause and majority wording; the votes themselves must not change
    c_ = credit_lane(3.55, -0.10, -0.22)
    if c_["state"] != WATCH or "narrowing" not in c_["note"] or "repriced" in c_["note"]:
        failures.append(f"3.55% and narrowing must read WATCH, easing: {c_}")
    if "widening: stress is building" not in credit_lane(3.80, 0.40, 0.20)["note"]:
        failures.append("3.80% and widening must say so")
    if credit_direction(-0.10, 0.20) != "mixed" or credit_direction(0.02, -0.03) != "steady" \
            or credit_direction(None, None) != "unknown":
        failures.append("credit_direction: mixed / steady / unknown")
    fed_ = rates_lane(2.86, 0.24, 2.17, 5.41, 0.07, 0.22, 0.10)
    if fed_["state"] != STRESS or "Fed path more than term premium" not in fed_["note"] or "this is TERM PREMIUM" in fed_["note"]:
        failures.append(f"2-year leading must point to the Fed path: {fed_}")
    if "term premium more than the Fed path" not in rates_lane(2.86, 0.24, 2.17, 5.41, 0.07, 0.02, 0.20)["note"]:
        failures.append("10-year leading must point to term premium")
    if "cause is mixed" not in curve_read(0.10, 0.10) or "cause is mixed" not in curve_read(0.03, 0.06):
        failures.append("near-equal moves must not name a leader")
    if "Over 20 sessions the 2-year" in rates_lane(2.86, 0.24, 2.17, 5.41, 0.07)["note"]:
        failures.append("without the 2-year no cause may be named")
    t_ = divergence(hy_oas=3.55, hy_mom_2w=-0.10, hy_mom_20d=-0.22, long_real=2.86, long_real_mom_3m=0.24,
                    breakeven=2.17, vix=14.8, dxy=125.9, dxy_20d_change_pct=1.9, dxy_52w_high=125.9)
    if t_["has_majority"] or t_["majority"] != WATCH or t_["agreement_pct"] != 50.0 or "no majority" not in t_["headline"] \
            or "majority WATCH" in t_["headline"] + t_["flag"]:
        failures.append(f"2 of 4 is not a majority: {t_['headline']}")
    m_ = divergence(hy_oas=3.55, long_real=2.86, long_real_mom_3m=-0.1, vix=22.0, dxy=125.9, dxy_52w_high=125.9)
    if not m_["has_majority"] or "3 of 4 lanes read WATCH" not in m_["headline"]:
        failures.append(f"3 of 4 is a majority: {m_['headline']}")
    return {"ok": not failures, "failures": failures,
            "headline": d["headline"], "flag": d["flag"],
            "agreement_pct": d["agreement_pct"],
            "lanes": {k: v["state"] for k, v in d["lanes"].items()}}


if __name__ == "__main__":
    import json
    print(json.dumps(selftest(), indent=2, default=str))
