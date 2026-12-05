"""Live scorecard: logs each day's signal, then checks 30/90/180 days later whether it beat the Nifty."""
import datetime as dt
from pathlib import Path
import pandas as pd, yfinance as yf

ROOT = Path(__file__).parent
LOG = ROOT / "data" / "signals_log.csv"
HORIZONS = (30, 90, 180)


def log_signal(date, sym, price, signal, action, nifty):
    row = pd.DataFrame([{"date": date, "symbol": sym, "price": price, "signal": signal, "action": action, "nifty": nifty}])
    if LOG.exists():
        old = pd.read_csv(LOG)
        if ((old["date"] == date) & (old["symbol"] == sym)).any():
            return
        row = pd.concat([old, row])
    row.to_csv(LOG, index=False)


def _history(symbols):
    out = {}
    for s in symbols:
        try:
            h = yf.Ticker("^NSEI" if s == "NIFTY" else s + ".NS").history(period="2y", auto_adjust=True)["Close"]
            h.index = pd.DatetimeIndex(h.index).tz_localize(None).normalize()
            out[s] = h
        except Exception:
            pass
    return out


def _at(h, d):
    x = h[h.index >= pd.Timestamp(d)]
    return float(x.iloc[0]) if len(x) else None


def evaluate(today=None, hist=None):
    if not LOG.exists():
        return
    log = pd.read_csv(LOG)
    today = pd.Timestamp(today or dt.date.today())
    hist = hist or _history(set(log["symbol"]) | {"NIFTY"})
    rows = []
    for _, r in log.iterrows():
        d0 = pd.Timestamp(r["date"])
        for h in HORIZONS:
            d1 = d0 + pd.Timedelta(days=h)
            s, n = hist.get(r["symbol"]), hist.get("NIFTY")
            if d1 > today or s is None or n is None or not r["nifty"]:
                continue
            p1, n1 = _at(s, d1), _at(n, d1)
            if p1 is None or n1 is None:
                continue
            ret, nret = (p1 / r["price"] - 1) * 100, (n1 / r["nifty"] - 1) * 100
            alpha = ret - nret
            sig = str(r["signal"])
            hit = alpha > 0 if sig == "BUY" else (alpha < 0 if sig == "SELL" else abs(alpha) <= 5)
            rows.append({"signal": sig, "days": h, "ret": ret, "alpha": alpha, "hit": hit})
    out = ["# Live scorecard", "",
           "Did past signals beat the Nifty? BUY hit = outperformed, SELL hit = underperformed, HOLD hit = within 5 pts of Nifty.", ""]
    if not rows:
        out.append("_No signals are old enough yet. First results appear 30 days after the first run._")
    else:
        df = pd.DataFrame(rows)
        g = df.groupby(["signal", "days"]).agg(signals=("hit", "size"), hit_rate_pct=("hit", lambda x: round(x.mean() * 100)),
                                               avg_return_pct=("ret", "mean"), avg_vs_nifty_pct=("alpha", "mean")).round(1).reset_index()
        out.append(g.to_markdown(index=False))
        out.append("\n_Small samples are noisy. Judge the model after 50+ signals per row._")
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / "SCORECARD.md").write_text("\n".join(out))
