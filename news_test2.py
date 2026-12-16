import os
import requests
from datetime import datetime, timedelta, timezone

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

URL = "https://economic-calendar.tradingview.com/events"
HEADERS = {
    "Origin": "https://www.tradingview.com",
    "Referer": "https://www.tradingview.com/",
    "User-Agent": "Mozilla/5.0",
}
COUNTRIES = "US,EU,GB,JP,AU,NZ,CA,CH,CN"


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


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def main():
    now = datetime.now(timezone.utc)
    params = {
        "from": iso(now - timedelta(days=2)),
        "to": iso(now + timedelta(days=1)),
        "countries": COUNTRIES,
    }
    try:
        r = requests.get(URL, params=params, headers=HEADERS, timeout=25)
        if r.status_code != 200:
            send(f"TradingView test: ERROR {r.status_code}")
            return
        events = r.json().get("result", [])
    except Exception as e:
        send(f"TradingView test: FAIL ({type(e).__name__})")
        return

    released = [e for e in events if e.get("actual") is not None]
    big = [e for e in released if e.get("importance", -1) >= 0]
    big.sort(key=lambda e: e.get("date", ""), reverse=True)

    lines = [
        "TradingView test: OK",
        f"events: {len(events)} | with actual: {len(released)}",
        "",
    ]
    for e in big[:8]:
        lines.append(
            f"{e.get('currency')} | imp {e.get('importance')} | {e.get('title')} | "
            f"actual {e.get('actual')} | forecast {e.get('forecast')} | "
            f"previous {e.get('previous')}"
        )
    send("\n".join(lines))


if __name__ == "__main__":
    main()
