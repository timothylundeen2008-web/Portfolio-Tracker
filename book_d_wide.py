"""book_d_wide.py  (v1.0 — 2026-12-29)
───────────────────────────────────────
Book D on ALL US-LISTED STOCKS, paper only (claude/book_d_lab2_2026-12-29.md, part 2). Same engine, same nightly record
(book_d.main), its own folder: data/book_d_wide. Only the hunting ground, the higher costs and the industry groups differ.

  W0  starter only · WP  press early with shares · WE  press early with calls

The list: Nasdaq Trader's daily file of every US-listed security, without funds, preferreds, warrants, units, rights, notes and
blank-check companies; then those that trade enough. It is rebuilt after the booking (--list) when it is a week old. The nightly rules still apply their own $10 and $25M limits. Industry groups are the first two digits of the
SEC's industry code, read only for stocks that could be ordered.

Run:  python book_d_wide.py             (second half of the Book D workflow)
      python book_d_wide.py --list      (afterwards: a new list when it is a week old)
      python book_d_wide.py --selftest
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

import book_d as bd

VERSION = "v1.0"
OUT_DIR, LOG_DIR = Path("data/book_d_wide"), Path("logs/book_d_wide")
DEAR = {"cost": 0.0010, "call_spread": 0.08}
LINES = {"W0": {"press": None, **DEAR}, "WP": {"press": "price", **DEAR}, "WE": {"press": "price", "calls": True, **DEAR}}
WORDS = {"W0": "Starter only", "WP": "Press early, shares", "WE": "Press early, calls"}
LIST_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
MAX_AGE, MIN_LIST, MIN_LIQUID, MIN_SCAN = 7, 3000, 700, 0.80
KEEP_PRICE, KEEP_DOLLARS = 7.0, 12_000_000.0                      # looser than the nightly rule, so a rising stock is already on the list
MAX_LOOKUPS, SINGLES = 300, 60
UNREAD = "UNREAD"
UNITS = re.compile(r"\b(common|partner\w*|depositary|subordinate voting|limited)\b.*\bunits?\b|\bunits?\b.*\b(limited partner|partnership interest)", re.I)
NOT_COMMON = re.compile(r"\b(warrants?|rights?|(?<!^)preferred|preference|notes?|debentures?|bonds?|etns?|etfs?|funds?|index|acquisition corp|acquisition company|"
                        r"acquisitions? (?:co|inc|ltd|limited|holdings?)|blank check|when.issued|contingent value|tracking stock|subordinated|perpetual|(?<!american )depositary shares?,? (?:each )?representing (?:a |an )?(?:1/|interest))\b|%", re.I)
BARRED = ("6770", "6221", "6189")                                 # blank checks, commodity and crypto trusts, asset-backed paper


def common(name: str) -> bool:
    """A company's ordinary shares (or its foreign shares traded here), judged by the security's name."""
    if re.search(r"\bunits?\b", name, re.I) and (not UNITS.search(name) or re.search(r"warrant", name, re.I)):
        return False
    if re.search(r"american depositary", name, re.I) and not re.search(r"%|warrant|\bnotes?\b", name, re.I):
        return True
    return not NOT_COMMON.search(name)


def parse_list(text: str) -> list:
    """Nasdaq Trader's nasdaqtraded.txt -> [ticker in Yahoo's form]. Refuses a file that is not the full list."""
    rows = [r.split("|") for r in text.splitlines() if "|" in r]
    head = rows[0]
    ix = {k: head.index(k) for k in ("Nasdaq Traded", "Symbol", "Security Name", "ETF", "Test Issue")}
    out = set()
    for r in rows[1:]:
        if len(r) < len(head) or r[ix["Nasdaq Traded"]] != "Y" or r[ix["ETF"]] == "Y" or r[ix["Test Issue"]] != "N":
            continue
        s, name = r[ix["Symbol"]].strip(), r[ix["Security Name"]]
        if not common(name) or not re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", s):
            continue
        out.add(s.replace(".", "-"))
    if len(out) < MIN_LIST:
        raise ValueError(f"only {len(out)} common stocks in the list")
    return sorted(out)


def liquid(bars: dict) -> list:
    """Stocks that trade enough to be worth a nightly look: median of the last 40 sessions."""
    out = []
    for t, b in bars.items():
        b = b.tail(40)
        if len(b) >= 20 and b["Traded"].iloc[-1] >= KEEP_PRICE and float((b["Close"] * b["Volume"]).median()) >= KEEP_DOLLARS:
            out.append(t)
    return sorted(out)


def saved(out_dir: Path) -> tuple:
    p = out_dir / "universe.csv"
    if not p.exists():
        return [], None
    d = pd.read_csv(p, dtype=str, keep_default_na=False)          # "NA" is a ticker
    return list(d["ticker"]), date.fromisoformat(d["made"].iloc[0])


def refresh(out_dir: Path, today: date, listing: Callable, scan: Callable) -> int:
    """A new list when there is none or it is a week old. A failed refresh keeps the old one."""
    old, made = saved(out_dir)
    if old and (today - made).days < MAX_AGE:
        print(f"[book_d_wide] the list of {made} is still good: {len(old)} stocks")
        return 0
    try:
        names = listing()
        bars = scan(names, (today - timedelta(days=90)).isoformat())
        if len(bars) < MIN_SCAN * len(names):
            raise ValueError(f"prices for only {len(bars)} of {len(names)} stocks")
        new = liquid(bars)
        if len(new) < max(MIN_LIQUID, 0.6 * len(old)):
            raise ValueError(f"only {len(new)} stocks trade enough, {len(old)} before")
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out_dir / "universe.csv.tmp"
        pd.DataFrame({"ticker": new, "made": today.isoformat()}).to_csv(tmp, index=False)
        tmp.replace(out_dir / "universe.csv")
        codes = bd._json(out_dir / "industry.json")
        if codes:                                                 # a blank check that has since bought a real company gets a new code
            bd._put(out_dir / "industry.json", {t: c for t, c in codes.items() if c not in BARRED})
        print(f"[book_d_wide] new list: {len(new)} of {len(names)} US stocks trade enough")
        return 0
    except Exception as e:
        print(f"[book_d_wide] THE LIST WAS NOT REFRESHED ({type(e).__name__}: {e})" + (f"; the one of {made} stays in use" if old else ""))
        return 1


def groups(P: dict, k0: int, path: Path, sec_get: Callable, limit: int = MAX_LOOKUPS) -> dict:
    """{ticker: industry group} for the stocks that could be ordered from session k0 - 1 on; looked up once, then remembered.
    A stock whose industry has not been read yet cannot be ordered, nor can a fund or blank check that slipped through by name."""
    known = bd._json(path)
    a = max(k0 - 1, 0)
    ok = P["lead_base"][a:] & (np.nan_to_num(P["rs"][a:], nan=-1.0) >= bd.RS_MIN)
    best = np.where(ok, P["rs"][a:], -1.0).max(axis=0)
    want = [int(j) for j in np.argsort(-best, kind="stable") if best[j] >= 0]
    todo = [P["tick"][j] for j in want if P["tick"][j] not in known][:limit]
    if todo:
        try:
            import edgar_probe as ep
            cik = {str(r["ticker"]).upper(): int(r["cik_str"]) for r in json.loads(sec_get(ep.TICKERS_URL)).values()}
        except Exception as e:
            print(f"[book_d_wide] the SEC's ticker file was not read ({type(e).__name__}); {len(todo)} stocks cannot be ordered tonight")
            cik, todo = {}, []
        for t in todo:
            c = cik.get(t)
            if c is None:
                known[t] = ""                                     # not a company the SEC lists under this ticker
                continue
            try:
                known[t] = str(json.loads(sec_get(SUBMISSIONS_URL.format(cik=c))).get("sic") or "")
            except Exception as e:
                print(f"[book_d_wide] {t}: industry not read ({type(e).__name__})")      # asked again next time
        bd._put(path, dict(sorted(known.items())))
    out, lead = {}, np.array(P["lead_base"], dtype=bool)          # a copy: the panel's own array can be read-only
    for j, t in enumerate(P["tick"]):
        sic = known.get(t)
        if sic is None or sic in BARRED:
            lead[a:, j] = False
        out[t] = UNREAD if sic is None else f"SIC{sic[:2]}" if sic else f"OTHER:{t}"
    P["lead_base"] = lead
    return out


def nasdaq_list() -> list:
    import requests
    r = requests.get(LIST_URL, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return parse_list(r.text)


def make_list(today: Optional[date] = None, out_dir: Path = OUT_DIR) -> int:
    return refresh(out_dir, today or date.today(), nasdaq_list, lambda names, start: bd.fetch_prices(names, start, singles=0)[0])


def main(expected: Optional[date] = None, out_dir: Path = OUT_DIR, log_dir: Path = LOG_DIR, sec_get: Optional[Callable] = None, **kw) -> int:
    box = {}

    def sec(url: str) -> bytes:
        if "c" not in box:
            import edgar_probe as ep
            box["c"] = ep.SEC(os.environ.get("SEC_CONTACT_EMAIL", "").strip())
        return box["c"].get(url)

    def universe() -> list:
        names, _ = saved(out_dir)
        if not names:
            raise ValueError("no list of stocks yet")
        return [{"ticker": t, "sector": f"OTHER:{t}"} for t in names]
    try:
        mine = tuple({t for v in (bd._json(out_dir / "state.json").get("lines") or {}).values() for t in (*v["pos"], *v["opt"], *v["todo"].get("orders", []))})
    except Exception:
        mine = ()                                                 # book_d.main reports an unreadable record
    kw.setdefault("fetch", lambda syms: bd.fetch_prices(syms, bd.FETCH_START, singles=SINGLES, must=("SPY", *mine)))
    return bd.main(expected=expected, out_dir=out_dir, log_dir=log_dir, universe=universe, lines_cfg=LINES, words=WORDS,
                   regroup=lambda P, k0: groups(P, k0, out_dir / "industry.json", sec_get or sec), title="Book D on all US stocks", **kw)


# ── selftest (offline) ──────────────────────────────────────────────────────

def selftest() -> dict:
    import contextlib
    import io
    import tempfile
    global MIN_LIST, MIN_LIQUID
    f = []
    ck = lambda ok, m: None if ok else f.append(m)
    keep = (MIN_LIST, MIN_LIQUID)
    try:
        head = "Nasdaq Traded|Symbol|Security Name|Listing Exchange|Market Category|ETF|Round Lot Size|Test Issue|Financial Status|CQS Symbol|NASDAQ Symbol|NextShares"
        row = lambda s, n, etf="N", test="N", y="Y": f"{y}|{s}|{n}|Q|Q|{etf}|100|{test}|N||{s}|N"
        good = [("AAPL", "Apple Inc. - Common Stock"), ("BRK.B", "Berkshire Hathaway Inc. New Common Stock"), ("TSM", "Taiwan Semiconductor American Depositary Shares"), ("NA", "Nano Labs Ltd Class A Ordinary Shares"),
                ("UNIT", "Uniti Group Inc. - Common Stock"), ("BIDU", "Baidu, Inc. - American Depositary Shares, each representing 8 ordinary share"),
                ("PFBC", "Preferred Bank - Common Stock"), ("ET", "Energy Transfer LP Common Units"), ("BIP", "Brookfield Infrastructure Partners LP Limited Partnership Units"),
                ("ITUB", "Itau Unibanco Banco Holding SA American Depositary Shares (Each repstg 1 Preferred Share)"), ("HALF", "Half Plc American Depositary Shares, each representing 1/2 ordinary share")]
        bad = [("SPY", "SPDR S&P 500 ETF Trust"), ("ABCW", "Abc Inc. - Warrant"), ("ABCU", "Abc Corp Unit"), ("ABCR", "Abc Corp - Rights"), ("XYZP", "Xyz 6.5% Series A Preferred"), ("SPAC", "Big Acquisition Corp. Class A Ordinary Shares"),
               ("NOTE", "Some Bank Senior Notes due 2030"), ("BAC$K", "Bank of America Depositary shares"), ("CEF", "Some Income Fund Common Shares"), ("DEPP", "Big Bank Depositary Shares, each representing 1/1000th interest in a share of Series B"), ("SPCU", "Spac Corp Units, each consisting of one common share and one warrant")]
        txt = "\n".join([head] + [row(s, n) for s, n in good + bad] + [row("ETFX", "Something Trust", etf="Y"), row("ZTST", "Test Stock", test="Y"), row("NOTR", "Halted Inc. - Common Stock", y="N"), "File Creation Time: 1229202617:31|||||||||||"])
        MIN_LIST = 5
        ck(parse_list(txt) == sorted(s.replace(".", "-") for s, _ in good), f"common stocks and ADRs only: {parse_list(txt)}")
        MIN_LIST = 100
        try:
            parse_list(txt); f.append("a short list must be refused")
        except ValueError:
            pass
        days = pd.bdate_range("2026-10-01", periods=60)
        b = lambda px, vol, n=60: pd.DataFrame({"Close": float(px), "Volume": float(vol), "Traded": float(px)}, index=days[:n])
        ck(liquid({"BIG": b(50, 1e6), "THIN": b(50, 1e5), "LOW": b(5, 1e8), "NEW": b(50, 1e6, 10)}) == ["BIG"], "enough trading, a real price and some history")
        # the weekly list
        MIN_LIQUID = 2
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            d = Path(td)
            calls = []
            lst = lambda: (calls.append(1), ["AA", "BB", "CC", "NA"])[1]
            every = lambda n, s: {t: b(50, 1e6) for t in n}
            ck(refresh(d, date(2027, 1, 4), lst, every) == 0 and saved(d) == (["AA", "BB", "CC", "NA"], date(2027, 1, 4)), "a first list, and the ticker NA survives the file")
            ck(refresh(d, date(2027, 1, 10), lst, every) == 0 and len(calls) == 1, "six days later it is reused")
            ck(refresh(d, date(2027, 1, 11), lst, lambda n, s: {t: b(50, 1e6) for t in n[:3]}) == 1 and len(calls) == 2 and len(saved(d)[0]) == 4, "a poor refresh keeps the old list and says so")
            ck(refresh(d, date(2027, 1, 11), lst, lambda n, s: {t: b(50, 1e6 if t in ("AA", "BB", "CC") else 1) for t in n}) == 0 and saved(d) == (["AA", "BB", "CC"], date(2027, 1, 11)), "a good refresh replaces it")
            ck(refresh(d / "none", date(2027, 1, 4), lambda: 1 / 0, every) == 1 and not (d / "none").exists(), "no list at all fails")
            # industry groups
            P = {"tick": ["AA", "BB", "CC", "DD", "EE"], "lead_base": np.array([[1, 1, 1, 0, 1]] * 3, bool), "rs": np.array([[95.0, 90, 99, 99, 60]] * 3)}
            base = P["lead_base"].copy()
            asked = []
            def sg(url):
                asked.append(url)
                if "company_tickers" in url:
                    return json.dumps({"0": {"ticker": "AA", "cik_str": 1}, "1": {"ticker": "BB", "cik_str": 2}, "2": {"ticker": "CC", "cik_str": 3}}).encode()
                if url.endswith("0000000002.json"):
                    raise RuntimeError("down")
                return json.dumps({"sic": "2836" if "0001" in url else "7372"}).encode()
            g = groups(P, 2, d / "ind.json", sg)
            P = {**P, "lead_base": base.copy()}
            ck(g == {"AA": "SIC28", "BB": UNREAD, "CC": "SIC73", "DD": UNREAD, "EE": UNREAD} and len(asked) == 4 and "CIK0000000003" in asked[1], f"groups for possible orders only, strongest first: {g} {len(asked)}")
            n = len(asked)
            groups(P, 2, d / "ind.json", sg)
            ck(len(asked) == n + 2, "known groups are not asked for again; a failed one is")
            n = len(asked)
            ck(list(groups(P, 2, d / "two.json", sg, limit=1).values()) == [UNREAD, UNREAD, "SIC73", UNREAD, UNREAD] and len(asked) == n + 2, "look-ups a night are limited; the rest cannot be ordered")
            ck(P["lead_base"][1:].sum(axis=0).tolist() == [0, 0, 2, 0, 0] and P["lead_base"][0].tolist() == base[0].tolist(), "only a stock with a known industry can be ordered")
            P = {**P, "lead_base": base.copy()}
            g = groups(P, 2, d / "two.json", lambda u: 1 / 0)
            ck(g["CC"] == "SIC73" and g["AA"] == g["BB"] == UNREAD, f"an SEC outage keeps what is known: {g}")
            P2 = {**P, "lead_base": base.copy()}
            P2["lead_base"].flags.writeable = False
            (d / "six.json").write_text(json.dumps({"AA": "6221", "BB": "6770", "CC": "6022"}))
            groups(P2, 2, d / "six.json", sg)
            ck(not P2["lead_base"][1:, :2].any() and P2["lead_base"][1:, 2].all() and P2["lead_base"][0, 0], "blank checks and commodity trusts cannot be ordered")
        # the record itself
        rng = np.random.default_rng(3)
        idx = pd.bdate_range("2025-03-03", "2027-01-29")
        def mk(dr, sd):
            c = 40 * np.exp(np.cumsum(rng.normal(dr, sd, len(idx))))
            o = np.r_[c[0], c[:-1]]
            return pd.DataFrame({"Open": o, "High": np.maximum(o, c) * 1.006, "Low": np.minimum(o, c) * 0.994, "Close": c, "Volume": 5e6, "Traded": c}, index=idx)
        full = {f"T{i:02d}": mk(0.002 - i * 0.0001, 0.011) for i in range(20)}
        full["SPY"] = mk(0.001, 0.002)
        MIN_LIST, MIN_LIQUID = 5, 5
        with tempfile.TemporaryDirectory() as td:
            o_ = Path(td) / "o"
            cut = lambda n, d_: {t: full[t][full[t].index <= pd.Timestamp(d_)] for t in n if t in full}
            sg2 = lambda url: json.dumps({str(i): {"ticker": t, "cik_str": i + 1} for i, t in enumerate(full)} if "company_tickers" in url else {"sic": "7372"}).encode()
            with contextlib.redirect_stdout(io.StringIO()):
                ck(main(expected=date(2026, 12, 31), out_dir=Path(td) / "e", log_dir=Path(td) / "l", sec_get=sg2) == 1, "without a list nothing is booked")
                refresh(o_, date(2026, 12, 29), lambda: [t for t in full if t != "SPY"], lambda n, s_: {t: full[t] for t in n})
            rc = []
            for x in [str(d_.date()) for d_ in idx if d_ >= pd.Timestamp("2026-12-30")]:
                with contextlib.redirect_stdout(io.StringIO()):
                    rc.append(main(expected=date.fromisoformat(x), out_dir=o_, log_dir=Path(td) / "l", sec_get=sg2,
                                   fetch=lambda syms, x=x: (cut(syms, x), {}), vix_fetch=lambda: pd.Series(17.0, index=idx), quote=lambda *a: 1 / 0))
            S, st = bd._json(o_ / "status.json"), bd._json(o_ / "state.json")
            ck(set(rc) == {0} and S["started"] and set(S["lines"]) == set(LINES) and S["error"] is None and not S["warnings"], f"the record runs night after night: {set(rc)} {S.get('warnings')}")
            ck(0 < len(st["lines"]["W0"]["trades"]) and max(len(v["pos"]) for v in st["lines"].values()) <= bd.SECTOR_MAX, "one industry: at most three stocks")
            t0 = st["lines"]["W0"]["trades"][0]
            ck(abs(t0["paid"] - t0["shares0"] * t0["entry"] * 1.001) < 0.01, "the higher cost is charged")
            nav = pd.read_csv(o_ / "nav.csv")
            ck(list(nav.columns) == ["date", "W0", "WP", "WE", "SPY"] and nav["date"].iloc[0] == "2026-12-31", "its own record from the same start")
    finally:
        MIN_LIST, MIN_LIQUID = keep
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=1))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(make_list() if "--list" in sys.argv else main())
