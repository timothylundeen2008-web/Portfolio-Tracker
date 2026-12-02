"""
member_breadth.py  (v1.0 — 2026-11-30)
─────────────────────────────────────
Market state for the S&P 500 and the Nasdaq-100: is the INDEX in a bull, correction or bear, and how
many of its MEMBERS are? Display only: no book trades on it (O11 stays the only thing that sets the model
book; breadth signals failed the R1 lab on 2026-11-24). Fixes N125: the brief's breadth panel used a
109-name proxy of sector-ETF top holdings (mega-caps), which read "tailwind" (67% above the 200-day) while
outside sources reported ~60% of S&P 500 members 20% or more below their highs.

Per index (SPY ~ S&P 500, QQQ ~ Nasdaq-100):
  index   distance from its 52-week closing high: Bull (> −10%), Correction (−10% to −20%), Bear (≤ −20%);
          above/below its 200-day; the 200-day rising or falling (20 sessions).
  members % of members ≥ 10% and ≥ 20% below their own 52-week closing high (the standard "correction" and
          "bear" counts), % above their 200-day and 50-day. A member with < 60 sessions of history is left
          out and counted.
  weight  cap-weight vs equal-weight (SPY vs RSP, QQQ vs QQEW) over 1, 3 and 12 months: "Narrow" when the
          cap-weighted index leads by ≥ 3 pts over 3 months, "Broad" when equal-weight leads by ≥ 3 pts.
Membership: S&P 500 = State Street's daily SPY holdings file (the same file the brief reads); Nasdaq-100 =
Wikipedia's constituent table. The last good list is cached; a cached list older than 45 days is not used.
Under 90% of members priced = unavailable (a data failure is never shown as a reading).

v1.0.1 (independent review, before deploy): an index or member whose last bar is not the session is NOT
counted (a stale feed was published as the session's reading); a file with a warning is not "done";
SSGA cash rows dropped by name; Wikipedia footnotes stripped; tz-aware indexes normalised; runs 40 min
after the close so the first run's closes are settled.

Run:  python member_breadth.py            (nightly workflow, writes data/member_breadth/latest.json)
      python member_breadth.py --selftest (offline)
"""
from __future__ import annotations

import io
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

VERSION = "1.0.1"
OUT_DIR = Path("data/member_breadth")
SPY_HOLDINGS_URL = ("https://www.ssga.com/library-content/products/fund-data/"
                    "etfs/us/holdings-daily-us-en-spy.xlsx")
NDX_URL = "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies"
UA = {"User-Agent": "Mozilla/5.0 (portfolio-tracker member_breadth; research use)"}
INDEXES = {"spx": {"name": "S&P 500", "etf": "SPY", "eqw": "RSP", "min_members": 450},
           "ndx": {"name": "Nasdaq-100", "etf": "QQQ", "eqw": "QQEW", "min_members": 90}}
HIGH_WINDOW = 252            # sessions: the 52-week closing high
MIN_HISTORY = 60             # sessions a member needs to be counted
CORRECTION, BEAR = -10.0, -20.0
MIN_COVER = 0.90             # share of members priced, or the reading is unavailable
CACHE_MAX_DAYS = 45
NARROW_PTS = 3.0             # 3-month cap-minus-equal gap that marks a narrow / broad market
MAJORITY = 50.0
EPS = 1e-9                   # thresholds are inclusive (exactly −20% is a bear)


# ── membership ──────────────────────────────────────────────────────────────

def _yf_ticker(t: str) -> str:
    return re.sub(r"[./]", "-", str(t).strip().upper())


def spx_members(raw: bytes) -> list:
    """Every stock ticker in State Street's SPY daily-holdings workbook (cash and futures rows dropped)."""
    grid = pd.read_excel(io.BytesIO(raw), header=None)
    hdr = None
    for i in range(min(len(grid), 40)):
        cells = [str(c).strip().lower() for c in grid.iloc[i].tolist()]
        if "weight" in cells and "ticker" in cells:
            hdr = i
            break
    if hdr is None:
        raise ValueError("SPY holdings: no header row with 'Weight' and 'Ticker'")
    df = grid.iloc[hdr + 1:].copy()
    df.columns = [str(c).strip().lower() for c in grid.iloc[hdr].tolist()]
    df["weight"] = pd.to_numeric(df["weight"], errors="coerce")
    df["ticker"] = df["ticker"].astype(str).str.strip().str.upper()
    name = df["name"].astype(str).str.upper() if "name" in df else pd.Series("", index=df.index)
    df = df[(df["weight"] > 0) & df["ticker"].str.match(r"^[A-Z]{1,5}([.\-/][A-Z]{1,2})?$")
            & ~name.str.contains("DOLLAR|CASH|FUTURE|MONEY MARKET", regex=True)]
    out = sorted({_yf_ticker(t) for t in df["ticker"]})
    if len(out) < INDEXES["spx"]["min_members"]:
        raise ValueError(f"SPY holdings: only {len(out)} stock tickers parsed")
    return out


def ndx_members(html: str) -> list:
    """Tickers from the Wikipedia constituent table (the table whose columns include 'Ticker')."""
    tables = pd.read_html(io.StringIO(html))
    for t in tables:
        cols = [str(c).strip().lower() for c in t.columns]
        if "ticker" in cols and ("company" in cols or "security" in cols):
            tk = (t.iloc[:, cols.index("ticker")].astype(str).str.replace(r"\[.*?\]", "", regex=True)
                  .str.strip().str.upper())
            tk = tk[tk.str.match(r"^[A-Z]{1,5}([.\-][A-Z]{1,2})?$")]
            out = sorted({_yf_ticker(x) for x in tk})
            if len(out) >= INDEXES["ndx"]["min_members"]:
                return out
    raise ValueError("Nasdaq-100: no constituent table with 90+ tickers")


def _default_get(url: str) -> bytes:
    import requests
    r = requests.get(url, timeout=40, headers=UA)
    r.raise_for_status()
    return r.content


def load_members(today: date, get: Callable = _default_get, cache_path: Optional[Path] = None) -> dict:
    """{key: {"tickers", "source", "asof", "live"} or {"error"}}. A live failure falls back to the cached
    list if it is at most CACHE_MAX_DAYS old."""
    cache_path = cache_path or OUT_DIR / "members.json"
    try:
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    except Exception:
        cache = {}
    out, fresh = {}, {}
    for key, url, parse in (("spx", SPY_HOLDINGS_URL, spx_members),
                            ("ndx", NDX_URL, lambda b: ndx_members(b.decode("utf-8", "replace")))):
        try:
            tk = parse(get(url))
            out[key] = {"tickers": tk, "source": url, "asof": today.isoformat(), "live": True}
            fresh[key] = out[key]
        except Exception as e:
            c = cache.get(key) or {}
            age = (today - date.fromisoformat(c["asof"])).days if c.get("asof") else None
            if c.get("tickers") and age is not None and age <= CACHE_MAX_DAYS:
                out[key] = {**c, "live": False, "live_error": f"{type(e).__name__}: {str(e)[:120]}"}
            else:
                out[key] = {"error": f"membership unavailable ({type(e).__name__}: {str(e)[:120]}); "
                                     f"cache {'missing' if age is None else f'{age} days old'}"}
    if fresh:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps({**cache, **fresh}, indent=1))
        except Exception:
            pass
    return out


# ── the readings ────────────────────────────────────────────────────────────

def _closes(prices: dict, t: str) -> pd.Series:
    df = prices.get(t)
    if df is None:
        return pd.Series(dtype=float)
    s = df["Close"] if isinstance(df, pd.DataFrame) else df
    return pd.to_numeric(s, errors="coerce").dropna()


def _last_day(s: pd.Series) -> Optional[str]:
    return str(pd.Timestamp(s.index[-1]).date()) if len(s) else None


def index_state(s: pd.Series, session: Optional[str] = None) -> dict:
    """Distance from the 52-week closing high, the 200-day, and its 20-session slope."""
    if session is not None and _last_day(s) != session:
        return {"available": False, "reason": f"last bar {_last_day(s)}, not the {session} session"}
    if len(s) < 220:
        return {"available": False, "reason": f"{len(s)} sessions of history (need 220)"}
    hi = float(s.iloc[-HIGH_WINDOW:].max())
    dd = (float(s.iloc[-1]) / hi - 1) * 100
    ma = s.rolling(200).mean()
    above = bool(s.iloc[-1] > ma.iloc[-1])
    slope = float(ma.iloc[-1] / ma.iloc[-21] - 1) * 100
    label = "Bear" if dd <= BEAR + EPS else "Correction" if dd <= CORRECTION + EPS else "Bull"
    return {"available": True, "label": label, "from_high_pct": round(dd, 2), "high_date": str(s.iloc[-HIGH_WINDOW:].idxmax().date()),
            "above_200": above, "vs_200_pct": round((float(s.iloc[-1]) / float(ma.iloc[-1]) - 1) * 100, 2),
            "ma200_rising": slope > 0, "ma200_slope_20d_pct": round(slope, 2), "asof": str(s.index[-1].date())}


def members_state(prices: dict, tickers: list, session: Optional[str] = None) -> dict:
    n, dds, a200, n200, a50, n50, short = len(tickers), [], 0, 0, 0, 0, []
    priced, stale = 0, []
    for t in tickers:
        s = _closes(prices, t)
        if len(s) == 0:
            continue
        if session is not None and _last_day(s) != session:
            stale.append(t)                    # halted, delisted or a late feed: never priced for this session
            continue
        priced += 1
        if len(s) < MIN_HISTORY:
            short.append(t)
            continue
        dds.append((float(s.iloc[-1]) / float(s.iloc[-HIGH_WINDOW:].max()) - 1) * 100)
        if len(s) >= 200:
            n200 += 1; a200 += int(s.iloc[-1] > s.iloc[-200:].mean())
        n50 += 1; a50 += int(s.iloc[-1] > s.iloc[-50:].mean())
    cover = priced / n if n else 0.0
    out = {"members": n, "priced": priced, "counted": len(dds), "cover": round(cover, 3), "short_history": short,
           "stale": stale[:25], "stale_n": len(stale)}
    if cover < MIN_COVER or not dds:
        out.update(available=False, reason=f"only {priced} of {n} members priced ({cover:.0%}; need {MIN_COVER:.0%})")
        return out
    d = np.array(dds)
    out.update(available=True,
               pct_correction=round(float((d <= CORRECTION + EPS).mean() * 100), 1),
               pct_bear=round(float((d <= BEAR + EPS).mean() * 100), 1),
               pct_above_200=round(a200 / n200 * 100, 1) if n200 else None,
               pct_above_50=round(a50 / n50 * 100, 1) if n50 else None,
               median_from_high=round(float(np.median(d)), 1))
    return out


def weight_gap(prices: dict, etf: str, eqw: str) -> dict:
    a, b = _closes(prices, etf), _closes(prices, eqw)
    c = pd.concat([a.rename("cap"), b.rename("eq")], axis=1).dropna()
    out = {"available": False}
    if len(c) < 64:
        out["reason"] = f"{eqw} history too short"
        return out
    for lab, n in (("1m", 21), ("3m", 63), ("12m", 252)):
        if len(c) > n:
            rc = float(c["cap"].iloc[-1] / c["cap"].iloc[-1 - n] - 1) * 100
            re_ = float(c["eq"].iloc[-1] / c["eq"].iloc[-1 - n] - 1) * 100
            out[lab] = {"cap": round(rc, 2), "equal": round(re_, 2), "gap": round(rc - re_, 2)}
    g3 = out["3m"]["gap"]
    out.update(available=True, label="Narrow" if g3 >= NARROW_PTS else "Broad" if g3 <= -NARROW_PTS else "Even")
    return out


def combined(ix: dict, mb: dict, wg: dict) -> str:
    parts = []
    if ix.get("available"):
        parts.append(f"Index: {ix['label'].lower()} ({ix['from_high_pct']:+.1f}% from its high, "
                     f"{'above' if ix['above_200'] else 'below'} a {'rising' if ix['ma200_rising'] else 'falling'} 200-day)")
    else:
        parts.append("Index: unavailable")
    if mb.get("available"):
        m = ("majority in bear" if mb["pct_bear"] >= MAJORITY else "majority in correction" if mb["pct_correction"] >= MAJORITY
             else "most members within 10% of their highs")
        parts.append(f"Members: {m} ({mb['pct_bear']:.0f}% down 20%+, {mb['pct_correction']:.0f}% down 10%+)")
    else:
        parts.append("Members: unavailable")
    if wg.get("available"):
        parts.append({"Narrow": "Narrow (cap-weight leading)", "Broad": "Broad (equal-weight leading)",
                      "Even": "Cap and equal weight even"}[wg["label"]] + f" ({wg['3m']['gap']:+.1f} pts over 3 months)")
    return " · ".join(parts)


def build(prices: dict, members: dict, session: date) -> dict:
    out = {"version": VERSION, "session": session.isoformat(),
           "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "indexes": {}}
    for key, cfg in INDEXES.items():
        sess = session.isoformat()
        ix = index_state(_closes(prices, cfg["etf"]), sess)
        m = members.get(key) or {}
        mb = (members_state(prices, m["tickers"], sess) if m.get("tickers")
              else {"available": False, "reason": m.get("error", "membership unavailable")})
        mb["membership"] = {k: m.get(k) for k in ("source", "asof", "live", "live_error") if k in m}
        wg = weight_gap(prices, cfg["etf"], cfg["eqw"])
        if wg.get("available") and any(_last_day(_closes(prices, x)) != sess for x in (cfg["etf"], cfg["eqw"])):
            wg = {"available": False, "reason": f"{cfg['etf']} or {cfg['eqw']} has no {sess} bar"}
        out["indexes"][key] = {"name": cfg["name"], "etf": cfg["etf"], "eqw": cfg["eqw"], "index": ix,
                               "members": mb, "weight": wg, "summary": combined(ix, mb, wg)}
    return out


# ── run ─────────────────────────────────────────────────────────────────────

def main(fetch: Optional[Callable] = None, get: Callable = _default_get, now=None, out_dir: Path = OUT_DIR) -> int:
    import market_time as mt
    now = now or mt.now_et()
    session = mt.latest_opened_session(now)
    if mt.is_trading_day(now.date()) and now.date() == session and now.time() < mt.close_time(session):
        session = mt.last_trading_day(session - pd.Timedelta(days=1).to_pytimedelta())
    members = load_members(now.date(), get, out_dir / "members.json")
    tickers = sorted({t for k in members.values() for t in (k.get("tickers") or [])}
                     | {c[x] for c in INDEXES.values() for x in ("etf", "eqw")})
    if fetch is None:
        import swing_agent
        fetch = lambda tks: swing_agent._default_fetch(tks, period="2y")
    prices = fetch(tickers)
    def _trim(df):
        if not hasattr(df, "index") or not len(df):
            return df
        df = df.copy()
        ix = pd.DatetimeIndex(df.index)
        df.index = ix.tz_localize(None) if ix.tz is not None else ix
        return df[df.index.normalize() <= pd.Timestamp(session)]
    prices = {t: _trim(df) for t, df in prices.items()}
    res = build(prices, members, session)
    spy_last = _closes(prices, "SPY")
    res["price_asof"] = str(spy_last.index[-1].date()) if len(spy_last) else None
    if res["price_asof"] != session.isoformat():
        res["warning"] = f"SPY's last bar is {res['price_asof']}, not the {session} session"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "latest.json").write_text(json.dumps(res, indent=1, default=str))
    for k, v in res["indexes"].items():
        print(f"[member_breadth] {v['name']}: {v['summary']}")
    if res.get("warning"):
        print(f"[member_breadth] WARNING: {res['warning']}")
    return 0


def usable(j, session: Optional[str]) -> tuple:
    """(True, "") when a published file is a usable reading for `session`; else (False, reason)."""
    if not isinstance(j, dict) or not j:
        return False, "member_breadth.py has not published"
    if session is not None and j.get("session") != session:
        return False, f"the published reading is for {j.get('session')}, not {session}"
    if j.get("warning"):
        return False, f"the published reading has a data warning: {j['warning']}"
    ix = j.get("indexes")
    if not isinstance(ix, dict) or not ix or not all(isinstance(v, dict) and v.get("name") for v in ix.values()):
        return False, "the published file has no index readings"
    return True, ""


def load_latest(path: Path = OUT_DIR / "latest.json") -> dict:
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return {}


# ── selftest ────────────────────────────────────────────────────────────────

def selftest() -> dict:
    import tempfile
    f = []
    ix = pd.bdate_range("2025-01-02", periods=300)
    up = pd.Series(np.r_[np.linspace(100, 160, 290), np.full(10, 160.0)], index=ix)   # the high is 160
    s = up.copy(); s.iloc[-1] = 160 * 0.85                       # 15% off the high
    st = index_state(s)
    if st["label"] != "Correction" or abs(st["from_high_pct"] + 15.0) > 1e-6:
        f.append(f"index_state: −15% must read Correction: {st}")
    s2 = up.copy(); s2.iloc[-1] = 160 * 0.80
    if index_state(s2)["label"] != "Bear":
        f.append("index_state: exactly −20% is Bear")
    s3 = up.copy(); s3.iloc[-1] = 160 * 0.9001
    if index_state(s3)["label"] != "Bull":
        f.append("index_state: −9.99% is Bull")
    if not index_state(up)["above_200"] or not index_state(up)["ma200_rising"]:
        f.append("index_state: a steady uptrend is above a rising 200-day")
    if index_state(up.iloc[:100])["available"]:
        f.append("index_state: 100 sessions is not enough history")
    # an old high outside 252 sessions must not count
    old = pd.Series(np.r_[np.full(40, 300.0), np.linspace(100, 120, 260)], index=ix)
    if index_state(old)["from_high_pct"] != 0.0:
        f.append(f"index_state: the high is the 52-week (252-session) high: {index_state(old)}")
    # members
    px = {}
    for i in range(10):
        p = up.copy()
        p.iloc[-1] = 160 * (1 - 0.05 * i)                    # 0%, −5% … −45%
        px[f"M{i}"] = pd.DataFrame({"Close": p})
    px["NEW"] = pd.DataFrame({"Close": up.iloc[-30:]})       # too short: left out, counted
    ms = members_state(px, [f"M{i}" for i in range(10)] + ["NEW"])
    # −10 and below: i = 2..9 -> 8 of 10; −20 and below: i = 4..9 -> 6 of 10
    if (ms["pct_correction"], ms["pct_bear"], ms["counted"], ms["short_history"]) != (80.0, 60.0, 10, ["NEW"]):
        f.append(f"members_state: 80% correction / 60% bear of 10 counted, NEW short: {ms}")
    ms2 = members_state(px, [f"M{i}" for i in range(10)] + ["X1", "X2"])
    if ms2["available"]:
        f.append("members_state: 10 of 12 priced (83%) is below the 90% floor")
    # weight gap
    cap = pd.Series(np.linspace(100, 140, 300), index=ix); eq = pd.Series(np.linspace(100, 100.5, 300), index=ix)
    wg = weight_gap({"SPY": pd.DataFrame({"Close": cap}), "RSP": pd.DataFrame({"Close": eq})}, "SPY", "RSP")
    if wg["label"] != "Narrow" or wg["3m"]["gap"] <= 0:
        f.append(f"weight_gap: cap-weight leading by 3+ pts over 3 months is Narrow: {wg}")
    wg2 = weight_gap({"SPY": pd.DataFrame({"Close": eq}), "RSP": pd.DataFrame({"Close": cap})}, "SPY", "RSP")
    if wg2["label"] != "Broad":
        f.append("weight_gap: equal-weight leading is Broad")
    # summary text
    txt = combined(st, ms, wg)
    if "Index: correction" not in txt or "majority in bear" not in txt or "Narrow" not in txt:
        f.append(f"combined: {txt}")
    # membership parsers
    hdr = ["Name", "Ticker", "Identifier", "SEDOL", "Weight", "Sector", "Shares Held", "Local Currency"]
    rows = [[f"Co {i}", f"T{chr(65 + i % 26)}{chr(65 + i // 26 % 26)}{chr(65 + i // 676)}", "", "", 0.2, "X", 1, "USD"]
            for i in range(503)]
    rows[0][1] = "BRK.B"
    rows += [["US DOLLAR", "CASH_USD", "", "", 0.1, "", 1, "USD"], ["S&P500 EMINI", "ESZ6", "", "", 0.0, "", 1, "USD"]]
    buf = io.BytesIO()
    grid = [["SPDR S&P 500 ETF"] + [None] * 7, [None] * 8, hdr, *rows]
    buf = io.BytesIO(); pd.DataFrame(grid).to_excel(buf, header=False, index=False)
    sp = spx_members(buf.getvalue())
    if len(sp) != 503 or "BRK-B" not in sp or "CASH_USD" in sp:
        f.append(f"spx_members: 503 stocks, BRK.B -> BRK-B, cash dropped ({len(sp)})")
    html = ("<table><tr><th>Ticker</th><th>Company</th></tr>"
            + "".join(f"<tr><td>N{chr(65 + i % 26)}{chr(65 + i // 26)}</td><td>Co</td></tr>" for i in range(101))
            + "</table><table><tr><th>Year</th><th>Close</th></tr><tr><td>2025</td><td>1</td></tr></table>")
    nd = ndx_members(html)
    if len(nd) != 101:
        f.append(f"ndx_members: 101 tickers from the Ticker/Company table ({len(nd)})")
    # cache fallback and expiry
    tmp = Path(tempfile.mkdtemp())
    cp = tmp / "members.json"
    good = {"spx": {"tickers": sp, "source": "x", "asof": "2026-11-01"}, "ndx": {"tickers": nd, "source": "y", "asof": "2026-09-01"}}
    cp.write_text(json.dumps(good))
    def bad(url):
        raise ConnectionError("blocked")
    lm = load_members(date(2026, 11, 30), bad, cp)
    if lm["spx"].get("live") is not False or "tickers" not in lm["spx"] or "error" not in lm["ndx"]:
        f.append(f"load_members: a 29-day cache is used, a 90-day cache is not: {lm['spx'].get('live')}, {list(lm['ndx'])}")
    getter = lambda url: buf.getvalue() if "ssga" in url else html.encode()
    lm2 = load_members(date(2026, 11, 30), getter, cp)
    if not (lm2["spx"]["live"] and lm2["ndx"]["live"]) or json.loads(cp.read_text())["ndx"]["asof"] != "2026-11-30":
        f.append("load_members: a live success is used and refreshes the cache")
    # end to end, offline
    import market_time as mt
    cal = pd.bdate_range(end="2026-11-27", periods=300)
    cal = cal[[mt.is_trading_day(d.date()) for d in cal]]
    rng = np.random.default_rng(3)
    fake = {}
    for t in set(sp) | set(nd) | {"SPY", "QQQ", "RSP", "QQEW"}:
        fake[t] = pd.DataFrame({"Close": 100 * np.exp(np.cumsum(rng.normal(0, 0.012, len(cal))))}, index=cal)
    fake["SPY"] = pd.DataFrame({"Close": np.r_[np.linspace(100, 150, len(cal) - 1), 150 * 0.98, ][:len(cal)]}, index=cal)
    future = pd.DataFrame({"Close": [1.0]}, index=pd.DatetimeIndex(["2026-11-30"]))
    fake["QQQ"] = pd.concat([fake["QQQ"], future])                 # a bar after the session is dropped
    od = tmp / "out"
    from zoneinfo import ZoneInfo
    rc = main(fetch=lambda tks: {t: fake[t] for t in tks if t in fake}, get=getter,
              now=datetime(2026, 11, 29, 20, 0, tzinfo=ZoneInfo("America/New_York")), out_dir=od)
    js = load_latest(od / "latest.json")
    if rc != 0 or js.get("session") != "2026-11-27" or js.get("warning"):
        f.append(f"main: a Sunday run files Friday's session with no warning ({rc}, {js.get('session')}, {js.get('warning')})")
    elif not js["indexes"]["spx"]["members"]["available"] or js["indexes"]["ndx"]["index"]["asof"] != "2026-11-27":
        f.append("main: both indexes computed; QQQ's future bar dropped")
    elif js["indexes"]["spx"]["index"]["label"] != "Bull":
        f.append("main: SPY 2% off its high is Bull")
    # review v1.0.1: stale bars are never a reading
    late = {k: (v if k not in ("SPY",) else v.iloc[:-2]) for k, v in fake.items()}
    od2 = tmp / "out2"
    main(fetch=lambda tks: {t: late[t] for t in tks if t in late}, get=getter,
         now=datetime(2026, 11, 29, 20, 0, tzinfo=ZoneInfo("America/New_York")), out_dir=od2)
    j2 = load_latest(od2 / "latest.json")
    if j2["indexes"]["spx"]["index"].get("available") or not j2.get("warning") or usable(j2, "2026-11-27")[0]:
        f.append("review: an index whose last bar is not the session is unavailable, the file warns and is not usable")
    ms3 = members_state({**px, "OLD": pd.DataFrame({"Close": up.iloc[:-5]})}, [f"M{i}" for i in range(10)] + ["OLD"],
                        str(ix[-1].date()))
    if ms3["stale_n"] != 1 or ms3["priced"] != 10:
        f.append(f"review: a member whose bars stopped is not priced for the session: {ms3.get('stale_n')}, {ms3.get('priced')}")
    if usable([], None)[0] or usable({"session": "x"}, "x")[0] or usable({"session": "x", "indexes": {"a": {}}}, "x")[0]:
        f.append("review: odd file shapes are not usable")
    if not usable(js, "2026-11-27")[0]:
        f.append("review: a clean file is usable")
    rows2 = [r[:] for r in rows]
    rows2[5] = ["US DOLLAR", "USD", "", "", 0.1, "", 1, "USD"]
    buf2 = io.BytesIO(); pd.DataFrame([["SPDR S&P 500 ETF"] + [None] * 7, [None] * 8, hdr, *rows2]).to_excel(buf2, header=False, index=False)
    if "USD" in spx_members(buf2.getvalue()):
        f.append("review: an SSGA cash row named US DOLLAR must not be a member")
    html2 = html.replace("<td>NAA</td>", "<td>NAA[a]</td>")
    if "NAA" not in ndx_members(html2):
        f.append("review: Wikipedia footnotes are stripped from tickers")
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        r = selftest()
        print(json.dumps(r, indent=2, default=str))
        sys.exit(0 if r["ok"] else 1)
    sys.exit(main())
