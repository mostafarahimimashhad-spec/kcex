import os
import json
import requests
from datetime import datetime, timedelta, timezone

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

CAL_URL = "https://economic-calendar.tradingview.com/events"
CAL_HEADERS = {
    "Origin": "https://www.tradingview.com",
    "Referer": "https://www.tradingview.com/",
    "User-Agent": "Mozilla/5.0",
}
COUNTRIES = "US,EU,GB,JP,AU,NZ,CA,CH"
STATE_FILE = "sent.json"
MAX_MESSAGES = 5

KEY_WORDS = ("cpi", "inflation", "payroll", "employment", "unemployment",
             "gdp", "retail sales", "pmi", "interest rate", "jobless", "pce",
             "consumer confidence")
INVERSE = ("unemployment", "jobless")

# name, base, quote, yahoo symbol
PAIRS = [
    ("EURUSD", "EUR", "USD", "EURUSD=X"),
    ("GBPUSD", "GBP", "USD", "GBPUSD=X"),
    ("AUDUSD", "AUD", "USD", "AUDUSD=X"),
    ("NZDUSD", "NZD", "USD", "NZDUSD=X"),
    ("USDJPY", "USD", "JPY", "JPY=X"),
    ("USDCAD", "USD", "CAD", "CAD=X"),
    ("USDCHF", "USD", "CHF", "CHF=X"),
    ("XAUUSD", "XAU", "USD", "GC=F"),
]
MAIN_USD = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]


def send(text):
    if not TOKEN or not CHAT_ID:
        print(text)
        return
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text[:3900]},
        timeout=20,
    )
    print("telegram:", r.status_code)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return []


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state[-500:], f)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def fetch_events(now, back=2, fwd=1):
    params = {
        "from": iso(now - timedelta(hours=back)),
        "to": iso(now + timedelta(hours=fwd)),
        "countries": COUNTRIES,
    }
    r = requests.get(CAL_URL, params=params, headers=CAL_HEADERS, timeout=25)
    r.raise_for_status()
    return r.json().get("result", [])


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def important(e):
    imp = e.get("importance", -1)
    if imp >= 1:
        return True
    title = (e.get("title") or "").lower()
    return imp == 0 and any(k in title for k in KEY_WORDS)


def is_inverse(e):
    title = (e.get("title") or "").lower()
    return any(k in title for k in INVERSE)


def pairs_for(cur):
    if cur == "USD":
        return [p for p in PAIRS if p[0] in MAIN_USD]
    return [p for p in PAIRS if cur in (p[1], p[2])]


def price_atr(symbol):
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        r = requests.get(
            url,
            params={"interval": "15m", "range": "2d"},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20,
        )
        q = r.json()["chart"]["result"][0]["indicators"]["quote"][0]
        rows = [(h, l, c) for h, l, c in zip(q["high"], q["low"], q["close"])
                if h is not None and l is not None and c is not None]
        if len(rows) < 20:
            return None
        trs = []
        for i in range(1, len(rows)):
            h, l, _ = rows[i]
            pc = rows[i - 1][2]
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        atr = sum(trs[-14:]) / 14
        return rows[-1][2], atr
    except Exception:
        return None


def fmt(p):
    if p >= 1000:
        return f"{p:.2f}"
    if p >= 100:
        return f"{p:.3f}"
    return f"{p:.5f}"


def trade_lines(cur, direction):
    """direction +1 = currency strengthens, -1 = weakens"""
    out = []
    for name, base, quote, sym in pairs_for(cur):
        up = direction if cur == base else -direction
        side = "خرید 🟢" if up > 0 else "فروش 🔴"
        line = f"• {name}: {side}"
        pa = price_atr(sym)
        if pa:
            price, atr = pa
            dist = 1.5 * atr
            sl = price - dist if up > 0 else price + dist
            tp = price + 2 * dist if up > 0 else price - 2 * dist
            line += f"\n   ورود ~{fmt(price)} | حد ضرر {fmt(sl)} | حد سود {fmt(tp)} (۱:۲)"
        else:
            line += "\n   (قیمت در دسترس نبود؛ بدون حد ضرر/سود)"
        out.append(line)
    return out


def num(v):
    return v if isinstance(v, (int, float)) else None


def impact_label(e):
    return "زیاد 🔥" if e.get("importance", -1) >= 1 else "متوسط"


def post_message(e):
    a, f, p = num(e.get("actual")), num(e.get("forecast")), num(e.get("previous"))
    if a is None or f is None or a == f:
        return None
    base = max(abs(f), abs(p) if p is not None else 0, 0.1)
    r = abs(a - f) / base
    if r < 0.03:
        return None
    strength = "قوی" if r >= 0.15 else "متوسط" if r >= 0.05 else "ضعیف"
    better = a > f
    if is_inverse(e):
        better = not better
    direction = 1 if better else -1
    cur = e.get("currency", "")
    verdict = f"{cur} تقویت می‌شود 📈" if direction > 0 else f"{cur} تضعیف می‌شود 📉"
    lines = [
        f"📰 خبر منتشر شد: {e.get('title')} ({cur})",
        f"واقعی: {a} | پیش‌بینی: {f} | قبلی: {p if p is not None else '-'}",
        f"اهمیت: {impact_label(e)} | سورپرایز: {strength}",
        f"🔮 پیش‌بینی: {verdict}",
        "",
    ]
    lines += trade_lines(cur, direction)
    lines.append("\n⚠️ تخمین بر پایه خبر است، نه تضمین سود.")
    return "\n".join(lines)


def pre_message(e, now):
    f, p = num(e.get("forecast")), num(e.get("previous"))
    if f is None or p is None or f == p:
        return None
    mins = int((parse_time(e["date"]) - now).total_seconds() // 60)
    cur = e.get("currency", "")
    better = f > p
    if is_inverse(e):
        better = not better
    lean = f"{cur} متمایل به تقویت" if better else f"{cur} متمایل به تضعیف"
    return (
        f"⏰ {mins} دقیقه تا خبر: {e.get('title')} ({cur})\n"
        f"پیش‌بینی: {f} | قبلی: {p} | اهمیت: {impact_label(e)}\n"
        f"انتظار اولیه: {lean}\n"
        f"احتیاط: نوسان شدید در لحظه انتشار."
    )


def main():
    now = datetime.now(timezone.utc)
    state = load_state()
    try:
        events = fetch_events(now)
    except Exception as ex:
        print("calendar fail:", ex)
        save_state(state)
        return

    sent = 0
    events.sort(key=lambda e: e.get("date", ""))
    for e in events:
        if sent >= MAX_MESSAGES:
            break
        if not important(e) or not e.get("date"):
            continue
        t = parse_time(e["date"])
        eid = str(e.get("id"))
        if e.get("actual") is not None and t <= now:
            key = "post-" + eid
            if key in state:
                continue
            msg = post_message(e)
            state.append(key)
            if msg:
                send(msg)
                sent += 1
        elif now < t <= now + timedelta(minutes=45):
            key = "pre-" + eid
            if key in state:
                continue
            msg = pre_message(e, now)
            state.append(key)
            if msg:
                send(msg)
                sent += 1
    save_state(state)
    print("done, sent:", sent)


def digest():
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        events = fetch_events(start, back=0, fwd=24)
    except Exception as ex:
        send(f"خلاصه صبحگاهی: خطا در دریافت تقویم ({type(ex).__name__})")
        return
    day = [e for e in events if important(e) and e.get("date")]
    day.sort(key=lambda e: e["date"])
    if not day:
        send(f"☀️ خلاصه خبرهای امروز ({start:%Y-%m-%d})\nخبر مهمی ثبت نشده است.")
        return
    lines = [f"☀️ خلاصه خبرهای مهم امروز ({start:%Y-%m-%d}) — ساعت UTC", ""]
    for e in day[:15]:
        t = parse_time(e["date"])
        mark = "🔥" if e.get("importance", -1) >= 1 else "•"
        f, p = e.get("forecast"), e.get("previous")
        lines.append(
            f"{mark} {t:%H:%M} | {e.get('currency')} | {e.get('title')}\n"
            f"    پیش‌بینی: {f if f is not None else '-'} | قبلی: {p if p is not None else '-'}"
        )
    lines.append("\n🔥 = اهمیت زیاد. هنگام انتشار، سیگنال جداگانه می‌آید.")
    send("\n".join(lines))


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "digest":
        digest()
    else:
        main()
