import os
import sys
import json
import requests
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FEEDS = {
    "Fed": "https://www.federalreserve.gov/feeds/press_all.xml",
    "ECB": "https://www.ecb.europa.eu/rss/press.html",
    "FXStreet": "https://www.fxstreet.com/rss/news",
}
HEADERS = {"User-Agent": "Mozilla/5.0 (news-bot test)"}


def send(text):
    if not TOKEN or not CHAT_ID:
        print("Telegram secrets missing")
        print(text)
        return
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text},
        timeout=20,
    )
    print("telegram:", r.status_code)


def test_calendar():
    try:
        r = requests.get(CALENDAR_URL, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return f"Calendar: ERROR {r.status_code}", []
        events = r.json()
    except Exception as e:
        return f"Calendar: FAIL ({type(e).__name__})", []

    now = datetime.now(timezone.utc)
    soon = now + timedelta(hours=24)
    picked = []
    for ev in events:
        if ev.get("impact") not in ("High", "Medium"):
            continue
        try:
            t = datetime.fromisoformat(ev["date"]).astimezone(timezone.utc)
        except Exception:
            continue
        if now <= t <= soon:
            picked.append((t, ev))
    picked.sort(key=lambda x: x[0])
    has_actual = any("actual" in ev for ev in events)
    status = f"Calendar: OK ({len(events)} events, actual field: {has_actual})"
    lines = []
    for t, ev in picked[:8]:
        lines.append(
            f"{t:%H:%M} UTC | {ev.get('country')} | {ev.get('impact')} | "
            f"{ev.get('title')} | forecast {ev.get('forecast') or '-'} | "
            f"previous {ev.get('previous') or '-'}"
        )
    return status, lines


def test_feed(name, url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            return f"{name}: ERROR {r.status_code}", None
        root = ET.fromstring(r.content)
        items = root.findall(".//item")
        title = items[0].findtext("title") if items else None
        return f"{name}: OK ({len(items)} items)", title
    except Exception as e:
        return f"{name}: FAIL ({type(e).__name__})", None


def main():
    parts = ["News source test"]
    cal_status, cal_lines = test_calendar()
    parts.append(cal_status)
    if cal_lines:
        parts.append("Next 24h (High/Medium):")
        parts.extend(cal_lines)
    parts.append("")
    for name, url in FEEDS.items():
        status, title = test_feed(name, url)
        parts.append(status)
        if title:
            parts.append(f"  latest: {title[:90]}")
    send("\n".join(parts)[:3900])


if __name__ == "__main__":
    main()
    sys.exit(0)
