"""Institutional / smart-money + market-mood signals.
Sources: NSE public JSON endpoints (shareholding, bulk/block deals, announcements,
FII/DII flows, delivery %), Yahoo Finance (fund holders, earnings, VIX, Nifty).
Every source is optional: if one fails or NSE blocks the request, that part is
skipped and the rest of the report still works."""
import os, time, functools, datetime as dt
from pathlib import Path
import requests, pandas as pd, yfinance as yf

ROOT = Path(__file__).parent
HDR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
       "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9",
       "Referer": "https://www.nseindia.com/"}
_S, _FAILS = None, 0
IMPORTANT = ["result", "acquisition", "order", "dividend", "pledge", "resign", "penalty", "rating", "fund raise",
             "merger", "allotment", "buyback", "demerger", "fraud", "sebi", "insolvency", "default", "bonus", "split"]


def fnum(x):
    try:
        return float(str(x).replace(",", ""))
    except Exception:
        return None


def nse(url, params=None):
    global _S, _FAILS
    if _FAILS >= 4:
        return None
    for attempt in range(2):
        try:
            if _S is None:
                _S = requests.Session(); _S.headers.update(HDR)
                _S.get("https://www.nseindia.com", timeout=15)
            r = _S.get(url, params=params, timeout=20)
            if r.status_code == 200:
                return r.json()
            _S = None
        except Exception:
            _S = None
        time.sleep(2)
    _FAILS += 1
    return None


# ---------- market mood (once per run) ----------
def _last_close(tkr, period="6mo"):
    h = yf.Ticker(tkr).history(period=period)["Close"]
    return h


@functools.lru_cache(maxsize=1)
def market_mood():
    m = {"nifty": None, "nifty_3m": None, "vix": None, "fii5": None, "dii5": None, "buy_bar_add": 0, "lines": []}
    try:
        n = _last_close("^NSEI")
        m["nifty"] = float(n.iloc[-1]); m["nifty_3m"] = float(n.iloc[-1] / n.iloc[-63] - 1) * 100
    except Exception:
        pass
    try:
        m["vix"] = float(_last_close("^INDIAVIX", "5d").iloc[-1])
    except Exception:
        pass
    # FII/DII daily flows, stored so we can sum the last 5 sessions
    f = ROOT / "data" / "market_flows.csv"
    j = nse("https://www.nseindia.com/api/fiidiiTradeReact")
    if isinstance(j, list) and j:
        try:
            fii = next((fnum(x.get("netValue")) for x in j if "FII" in str(x.get("category", "")).upper()), None)
            dii = next((fnum(x.get("netValue")) for x in j if "DII" in str(x.get("category", "")).upper()), None)
            day = str(j[0].get("date"))
            old = pd.read_csv(f) if f.exists() else pd.DataFrame(columns=["date", "fii_net", "dii_net"])
            if day not in set(old["date"].astype(str)) and fii is not None and dii is not None:
                pd.concat([old, pd.DataFrame([{"date": day, "fii_net": fii, "dii_net": dii}])]).to_csv(f, index=False)
        except Exception:
            pass
    if f.exists():
        try:
            d = pd.read_csv(f).tail(5)
            m["fii5"], m["dii5"] = float(d["fii_net"].sum()), float(d["dii_net"].sum())
        except Exception:
            pass
    if m["vix"] and m["vix"] > 22: m["buy_bar_add"] += 1
    if m["fii5"] is not None and m["fii5"] < -10000: m["buy_bar_add"] += 1
    L = m["lines"]
    if m["nifty"]: L.append(f"Nifty {m['nifty']:.0f} (3M {m['nifty_3m']:+.1f}%)")
    if m["vix"]: L.append(f"India VIX {m['vix']:.1f}" + (" (high fear)" if m["vix"] > 22 else ""))
    if m["fii5"] is not None: L.append(f"FII net last 5 sessions Rs{m['fii5']:,.0f} cr, DII Rs{m['dii5']:,.0f} cr")
    if m["buy_bar_add"]: L.append(f"Market caution: BUY bar raised by {m['buy_bar_add']}")
    return m


@functools.lru_cache(maxsize=1)
def _large_deals():
    j = nse("https://www.nseindia.com/api/snapshot-capital-market-largedeal") or {}
    out = []
    for k in ("BULK_DEALS_DATA", "BLOCK_DEALS_DATA"):
        for x in j.get(k, []) or []:
            x["kind"] = "bulk" if k.startswith("BULK") else "block"; out.append(x)
    return out


def _seen(state, bucket, sym):
    return set(state.setdefault(bucket, {}).setdefault(sym, []))


def _remember(state, bucket, sym, s):
    state[bucket][sym] = list(s)[-500:]


# ---------- per stock ----------
def collect(sym, tk, p, state):
    score, lines, alerts = 0, [], []
    mood = market_mood()

    # 1) relative strength vs Nifty
    if mood["nifty_3m"] is not None and p.get("ret_3m") is not None:
        rs = p["ret_3m"] - mood["nifty_3m"]
        lines.append(f"**Relative strength vs Nifty (3M):** {rs:+.1f} pts")
        score += 1 if rs > 5 else (-1 if rs < -5 else 0)

    # 2) mutual fund / institutional holders (Yahoo)
    try:
        for label, attr in (("Mutual funds", "mutualfund_holders"), ("Institutions", "institutional_holders")):
            df = getattr(tk, attr)
            if df is not None and len(df):
                add = int((df.get("pctChange", pd.Series(dtype=float)) > 0).sum())
                cut = int((df.get("pctChange", pd.Series(dtype=float)) < 0).sum())
                top = ", ".join(str(x) for x in df["Holder"].head(4))
                lines.append(f"**{label}:** {len(df)} holders listed; {add} adding, {cut} reducing. Top: {top}")
                if label == "Mutual funds" and len(df) >= 3:
                    score += 1 if add > cut else (-1 if cut > 2 * max(add, 1) else 0)
    except Exception:
        pass
    try:
        mh = tk.major_holders
        if mh is not None and len(mh) and "Value" in mh.columns:
            d = mh["Value"].to_dict()
            if d.get("institutionsPercentHeld") is not None:
                lines.append(f"**Ownership:** insiders {float(d.get('insidersPercentHeld') or 0)*100:.1f}%, "
                             f"institutions {float(d['institutionsPercentHeld'])*100:.1f}%")
    except Exception:
        pass

    # 3) promoter holding trend (NSE shareholding pattern)
    try:
        j = nse("https://www.nseindia.com/api/corporate-share-holdings-master", {"index": "equities", "symbol": sym})
        rows = j if isinstance(j, list) else (j or {}).get("data", [])
        vals = []
        for r in rows:
            pr, d = fnum(r.get("pr_and_prgrp")), pd.to_datetime(r.get("date"), dayfirst=True, errors="coerce")
            if pr is not None and pd.notna(d): vals.append((d, pr))
        vals.sort(reverse=True)
        if len(vals) >= 2:
            ref = vals[min(3, len(vals) - 1)]
            ch = vals[0][1] - ref[1]
            lines.append(f"**Promoter holding:** {vals[0][1]:.2f}% ({ch:+.2f} pts since {ref[0]:%b %Y})")
            score += 1 if ch > 0.5 else (-1 if ch < -1 else 0)
            if ch < -2: alerts.append(f"Promoter holding fell {ch:.1f} pts")
    except Exception:
        pass

    # 4) bulk / block deals
    try:
        seen = _seen(state, "seen_deal", sym)
        net = 0.0
        mine = [x for x in _large_deals() if str(x.get("symbol", "")).upper() == sym]
        for x in mine[:6]:
            q, px = fnum(x.get("qty")) or 0, fnum(x.get("watp")) or 0
            val = q * px / 1e7
            side = str(x.get("buySell", "")).upper()
            net += val if side.startswith("B") else -val
            lines.append(f"- {x['kind'].title()} deal: {x.get('clientName')} {side} {q:,.0f} @ Rs{px:.0f} (~Rs{val:.1f} cr)")
            key = f"{x.get('date')}|{x.get('clientName')}|{q}"
            if key not in seen and val >= 25:
                alerts.append(f"{x['kind'].title()} deal: {x.get('clientName')} {side} ~Rs{val:.0f} cr")
            seen.add(key)
        _remember(state, "seen_deal", sym, seen)
        if net > 10: score += 1
        elif net < -10: score -= 1
    except Exception:
        pass

    # 5) official exchange announcements
    try:
        seen = _seen(state, "seen_ann", sym)
        j = nse("https://www.nseindia.com/api/corporate-announcements", {"index": "equities", "symbol": sym})
        shown = 0
        for a in (j or [])[:10] if isinstance(j, list) else []:
            desc = str(a.get("desc", "")); txt = str(a.get("attchmntText", ""))[:160]
            key = f"{a.get('an_dt')}|{desc}"
            if shown < 5:
                lines.append(f"- Filing ({a.get('an_dt')}): {desc} - {txt}"); shown += 1
            if key not in seen and any(w in (desc + txt).lower() for w in IMPORTANT):
                alerts.append(f"Filing: {desc} - {txt[:100]}")
            seen.add(key)
        _remember(state, "seen_ann", sym, seen)
    except Exception:
        pass

    # 6) delivery % (today)
    try:
        j = nse("https://www.nseindia.com/api/quote-equity", {"symbol": sym, "section": "trade_info"})
        dp = fnum(((j or {}).get("securityWiseDP") or {}).get("deliveryToTradedQuantity"))
        if dp is not None:
            lines.append(f"**Delivery today:** {dp:.0f}% of traded quantity" + (" (strong)" if dp > 60 else ""))
    except Exception:
        pass

    # 7) quarterly results trend + next earnings date
    try:
        q = tk.quarterly_income_stmt
        if q is not None and q.shape[1] >= 5:
            def yoy(row):
                r = q.loc[row]; return (float(r.iloc[0]) / float(r.iloc[4]) - 1) * 100
            rev, pat = yoy("Total Revenue"), yoy("Net Income")
            lines.append(f"**Latest quarter YoY:** revenue {rev:+.0f}%, net profit {pat:+.0f}%")
            score += 1 if (rev > 10 and pat > 10) else (-1 if pat < -10 else 0)
    except Exception:
        pass
    try:
        ed = (tk.calendar or {}).get("Earnings Date")
        if ed: lines.append(f"**Next earnings:** {ed[0] if isinstance(ed, (list, tuple)) else ed}")
    except Exception:
        pass

    return {"score": max(-4, min(4, score)), "lines": [f"_Market:_ " + " | ".join(mood["lines"])] + lines, "alerts": alerts}


def notify(sym, alerts):
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (tok and chat and alerts):
        return
    try:
        requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                      data={"chat_id": chat, "text": f"{sym}\n" + "\n".join(f"- {a}" for a in alerts)[:3500]}, timeout=15)
    except Exception as e:
        print(f"[warn] telegram failed: {e}")
