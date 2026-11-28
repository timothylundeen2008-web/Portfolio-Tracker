"""
markets_publish.py  (v1.0 — 2026-11-28)
──────────────────────────────────────
Publish the Markets bridge (data/markets_summary.json) every evening WITHOUT a browser (fix_status N99).

Until now the bridge was written only when someone opened the Markets dashboard (publish-on-render in
Markets app.py), so a day without a visit left it stale and raised DATA_FAIL (2026-11-28).

This runs the SAME assessment the Markets dashboard runs, from the Markets repository's own modules
(checked out read-only into markets/), and publishes through the Markets repository's own
markets_bridge.publish():
    flags  = macro_flags.get_flags(fetch_fred, key)              (CAPE, concentration, Fed, deficit)
    growth = growth_signals.assess(fetch_fred, key)
    out    = regime_classifier.full_assessment(key, growth=growth, fetch_prices=<live>, **flags)
    markets_bridge.publish(regime, repression, growth, kmlm, targets)
fetch_fred is the Markets fred_client.fetch_fred (the classifier's documented drop-in; the dashboard
uses data_fetcher.fetch_fred, which needs Streamlit). No GitHub credentials are used: the storage
backend falls back to a local write into ./data, and the workflow commits it in this repository.

A data-failure read is not published (markets_bridge v1.1 rule) and the job exits 1 so the run is red.
Run:  python markets_publish.py            (Actions; FRED_API_KEY, MARKETS_DIR)
      python markets_publish.py --selftest (offline)
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

VERSION = "1.0.1"
NOTE = "auto-published by the nightly Markets Bridge workflow (no browser)"
OUT = Path("data/markets_summary.json")


def markets_dir() -> Path:
    return Path(os.environ.get("MARKETS_DIR", "markets/Dashboard/Repression_Dashboard_Claude")).resolve()


def load_modules(mdir: Path) -> dict:
    """Import the Markets modules from the Markets checkout, never this repository's copies."""
    if not (mdir / "markets_bridge.py").exists():
        raise RuntimeError(f"Markets checkout not found at {mdir}")
    local = {p.stem for p in mdir.glob("*.py")}
    for name in local:                       # every Markets module name, e.g. market_time (review m2)
        sys.modules.pop(name, None)
    sys.path.insert(0, str(mdir))
    import fred_client, growth_signals, macro_flags, markets_bridge, regime_classifier, storage_backend
    mods = {"rc": regime_classifier, "mf": macro_flags, "gs": growth_signals, "mb": markets_bridge,
            "sb": storage_backend, "fc": fred_client}
    wrong = [n for n, m in mods.items() if Path(m.__file__).resolve().parent != mdir]
    wrong += [n for n in local if n in sys.modules and getattr(sys.modules[n], "__file__", None)
              and Path(sys.modules[n].__file__).resolve().parent != mdir]
    if wrong:
        raise RuntimeError(f"modules imported from the wrong place: {wrong}")
    return mods


def publish(key: str, mods: dict, fetch_fred=None, fetch_prices=None) -> dict:
    rc, mf, gs, mb, sb = mods["rc"], mods["mf"], mods["gs"], mods["mb"], mods["sb"]
    if sb.backend_status().get("backend") == "github":
        raise RuntimeError("GitHub storage credentials are set in this job; refusing (the workflow commits locally)")
    ff = fetch_fred or (lambda sid, api_key="", start="2015-01-01": mods["fc"].fetch_fred(sid, key, start))
    fp = fetch_prices or rc._inline_fetch_prices
    flags = mf.get_flags(fetch_fred=ff, api_key=key)
    growth = gs.assess(ff, key)
    out = rc.full_assessment(key, fetch_fred=ff, fetch_prices=fp, start="2015-01-01", growth=growth,
                             **mf.classifier_kwargs(flags))
    # review M1: what the read rests on goes INTO the file, not only into the log
    warn = list(flags.get("warnings", []))
    g = growth or {}
    if not g.get("confirmed"):
        warn.append(f"growth {g.get('state')} unconfirmed ({len(g.get('votes', []))} of 4 series; missing "
                    f"{', '.join(g.get('missing', [])) or 'none'})")
    blocked = sorted(t for t, x in (out.get("target_gates") or {}).items() if x.get("state") == "UNAVAILABLE")
    if blocked:
        warn.append(f"entry gates without price data (failed closed, weight parked in SGOV): {', '.join(blocked)}")
    opt = (out.get("data_health") or {}).get("missing_optional") or []
    if opt:
        warn.append(f"optional classifier inputs missing: {', '.join(opt)}")
    notes = NOTE + (" | " + " | ".join(warn) if warn else "")
    res = mb.publish(regime=out["regime"], repression=out["repression"], growth=growth, kmlm=out["kmlm"],
                     targets=out["targets"], notes=notes)
    return {"result": res, "regime": out["regime"].get("key"), "growth": g.get("state"),
            "data_failure": bool(out["regime"].get("data_failure")), "warnings": warn}


def main(fetch_fred=None, fetch_prices=None, mods=None) -> int:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        print("[markets_publish] FRED_API_KEY is not set; nothing published.")
        return 1
    from datetime import datetime, timezone
    started = datetime.now(timezone.utc).replace(microsecond=0)
    try:
        mods = mods or load_modules(markets_dir())
        r = publish(key, mods, fetch_fred=fetch_fred, fetch_prices=fetch_prices)
    except Exception as e:
        print(f"[markets_publish] FAILED: {str(f'{type(e).__name__}: {e}').replace(key, '***')}")
        return 1
    res = r["result"]
    if res.get("skipped"):
        print(f"[markets_publish] NOT published — {res.get('reason')} (regime {res.get('regime')}).")
        return 1
    try:
        j = json.loads(OUT.read_text())
        fresh = datetime.fromisoformat(j["published_at"]) >= started      # review m1: THIS run wrote it
    except Exception:
        j, fresh = {}, False
    if not (res.get("storage") or {}).get("local") or not fresh:
        print(f"[markets_publish] FAILED: {OUT} was not written by this run ({res}).")
        return 1
    for w in r["warnings"]:
        print(f"::warning::{w}")
    print(f"[markets_publish] {VERSION}: published {j['published_at']} — regime {r['regime']}, growth {r['growth']}")
    return 0


def selftest() -> dict:
    import contextlib
    import io
    import tempfile

    import pandas as pd
    f = []
    here = Path(__file__).resolve().parent
    cands = [os.environ.get("MARKETS_DIR", ""), str(here / "markets/Dashboard/Repression_Dashboard_Claude"),
             str(here.parent / "mechanically-architected/Dashboard/Repression_Dashboard_Claude")]
    mdir = next((Path(c).resolve() for c in cands if c and (Path(c) / "markets_bridge.py").exists()), None)
    if mdir is None:
        return {"ok": False, "failures": ["Markets checkout not found (set MARKETS_DIR)"], "version": VERSION}
    saved = {k: v for k, v in os.environ.items() if k.startswith(("GITHUB_", "GH_APP", "BRIDGE_REPO", "DATA_DIR"))}
    for k in saved:
        os.environ.pop(k, None)
    cwd, tmp = os.getcwd(), tempfile.mkdtemp()
    try:
        os.chdir(tmp)
        mods = load_modules(mdir)
        idx = pd.bdate_range("2023-01-02", "2026-11-25")
        m_idx = pd.date_range("2015-01-01", "2026-10-01", freq="MS")

        def ff(sid, api_key="", start="2015-01-01"):
            import numpy as np
            if sid in ("CPIAUCNS", "CPIAUCSL"):
                return pd.Series(np.linspace(240, 330, len(m_idx)), index=m_idx)
            if sid in ("PAYEMS", "RSAFS"):
                return pd.Series(np.linspace(100, 130, len(m_idx)), index=m_idx)
            if sid == "UMCSENT":
                return pd.Series(80.0, index=m_idx)
            if sid == "ICSA":
                return pd.Series(220000.0, index=pd.date_range("2015-01-03", "2026-11-21", freq="W-SAT"))
            if sid == "WALCL":
                return pd.Series(np.linspace(6.7e6, 6.8e6, 40), index=pd.date_range(end="2026-11-19", periods=40, freq="7D"))
            vals = {"DFF": 3.9, "DFII10": 1.8, "T10YIE": 2.3, "DGS10": 4.2, "DGS2": 3.8, "BAMLH0A0HYM2": 3.0,
                    "BAMLC0A0CM": 0.9, "DTWEXBGS": 120.0}
            if sid in vals:
                return pd.Series(vals[sid] + np.sin(np.arange(len(idx)) / 50) * 0.1, index=idx)
            return pd.Series(dtype=float)

        def fp(t, period="1y"):
            import numpy as np
            return pd.Series(100 * np.exp(np.arange(600) * 0.0004), index=pd.bdate_range(end="2026-11-25", periods=600))
        # macro_flags reaches the web for WALCL / holdings / CAPE; offline they fail and fall back to manual values
        mf = mods["mf"]
        old_get = getattr(mf, "get_flags")
        mods["mf"].get_flags = lambda fetch_fred=None, api_key="": old_get(fetch_fred=fetch_fred, api_key=api_key,
                                                                          fetchers={"walcl": lambda: (_ for _ in ()).throw(OSError("offline")),
                                                                                    "holdings": lambda: (_ for _ in ()).throw(OSError("offline")),
                                                                                    "cape": lambda: (_ for _ in ()).throw(OSError("offline"))})
        with contextlib.redirect_stdout(io.StringIO()):
            r = publish("TESTKEY", mods, fetch_fred=ff, fetch_prices=fp)
        mods["mf"].get_flags = old_get
        if not (r["result"].get("storage") or {}).get("local") or not OUT.exists():
            f.append(f"a healthy read must be written to data/markets_summary.json ({r['result']})")
        else:
            j = json.loads(OUT.read_text())
            if not str(j.get("notes", "")).startswith(NOTE) or not j.get("published_at") or not j["regime"].get("key"):
                f.append(f"payload: published_at, regime and the note ({j.get('regime')}, {j.get('notes')})")
            if j.get("growth", {}).get("state") in (None, "UNKNOWN") or j.get("growth", {}).get("confirmed") is not True:
                f.append(f"growth from the composite must be published ({j.get('growth')})")
            if j.get("repression", {}).get("score") is None or j.get("kmlm_stance") is None or not j.get("regime_targets"):
                f.append("repression score, kmlm stance and regime targets must be published")
            miss = j.get("repression", {}).get("missing") or []
            if any("fed_bs" in str(x) or "deficit" in str(x) for x in miss) or "cape" not in j.get("notes", "").lower():
                f.append(f"the flags (stale manual CAPE 42 offline) must reach the classifier and the notes "
                         f"({j['regime'].get('key')}, {j.get('notes')})")
        # a data failure is not published
        OUT.unlink(missing_ok=True)

        def dead(sid, api_key="", start="2015-01-01"):
            return pd.Series(dtype=float)
        mods["mf"].get_flags = lambda fetch_fred=None, api_key="": old_get(fetch_fred=fetch_fred, api_key=api_key,
                                                                          fetchers={"walcl": lambda: (_ for _ in ()).throw(OSError("offline")),
                                                                                    "holdings": lambda: (_ for _ in ()).throw(OSError("offline")),
                                                                                    "cape": lambda: (_ for _ in ()).throw(OSError("offline"))})
        with contextlib.redirect_stdout(io.StringIO()):
            r2 = publish("TESTKEY", mods, fetch_fred=dead, fetch_prices=fp)
        mods["mf"].get_flags = old_get
        if not r2["result"].get("skipped") or OUT.exists():
            f.append("a data-failure read must not be published")
        # GitHub credentials in the job: refuse
        os.environ["GITHUB_TOKEN"] = "x"; os.environ["GITHUB_REPO"] = "a/b"
        try:
            publish("TESTKEY", mods, fetch_fred=ff, fetch_prices=fp)
            f.append("must refuse when GitHub storage credentials are set")
        except RuntimeError:
            pass
        finally:
            os.environ.pop("GITHUB_TOKEN", None); os.environ.pop("GITHUB_REPO", None)
        # main end to end: a healthy read exits 0 with the file written; a data failure exits 1
        OUT.unlink(missing_ok=True)
        os.environ["FRED_API_KEY"] = "TESTKEY"
        mods["mf"].get_flags = lambda fetch_fred=None, api_key="": old_get(fetch_fred=fetch_fred, api_key=api_key,
                                                                          fetchers={"walcl": lambda: (_ for _ in ()).throw(OSError("offline")),
                                                                                    "holdings": lambda: (_ for _ in ()).throw(OSError("offline")),
                                                                                    "cape": lambda: (_ for _ in ()).throw(OSError("offline"))})
        with contextlib.redirect_stdout(io.StringIO()):
            ok_rc = main(fetch_fred=ff, fetch_prices=fp, mods=mods)
            bad_rc = main(fetch_fred=dead, fetch_prices=fp, mods=mods)
        mods["mf"].get_flags = old_get
        if ok_rc != 0 or not OUT.exists():
            f.append(f"main: a healthy read must exit 0 and write the file (rc {ok_rc})")
        # an old file left in place (write went elsewhere) must not pass as this run's publish
        old = json.loads(OUT.read_text()); old["published_at"] = "2020-01-01T00:00:00+00:00"
        OUT.write_text(json.dumps(old))
        sv = mods["mb"].publish
        mods["mb"].publish = lambda **k: {"ok": True, "storage": {"local": True}, "regime": "x"}
        with contextlib.redirect_stdout(io.StringIO()):
            stale_rc = main(fetch_fred=ff, fetch_prices=fp, mods=mods)
        mods["mb"].publish = sv
        if stale_rc != 1:
            f.append("main: a file not written by this run must exit 1")
        if bad_rc != 1:
            f.append(f"main: a data failure must exit 1 (rc {bad_rc})")
        # no key: exit 1
        os.environ.pop("FRED_API_KEY", None)
        with contextlib.redirect_stdout(io.StringIO()):
            if main() != 1:
                f.append("no FRED key must exit 1")
    except Exception as e:
        import traceback
        f.append(f"crashed: {type(e).__name__}: {e} {traceback.format_exc()[-400:]}")
    finally:
        os.chdir(cwd)
        os.environ.update(saved)
    return {"ok": not f, "failures": f, "version": VERSION}


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        out = selftest()
        print(json.dumps(out, indent=2))
        sys.exit(0 if out["ok"] else 1)
    sys.exit(main())
