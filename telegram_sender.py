"""Telegram delivery: high-resolution LONG/SHORT signal cards plus text fallback."""

from __future__ import annotations

import io
import json
import urllib.parse
import urllib.request

import config


def _post_telegram(method: str, payload: dict, timeout: int = 30):
    url = f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}/{method}"
    request = urllib.request.Request(
        url, data=urllib.parse.urlencode(payload).encode("utf-8"), method="POST"
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result}")
    return result


def send_message(text: str) -> None:
    if not config.TELEGRAM_TOKEN or not config.TELEGRAM_CHAT_ID:
        raise RuntimeError("TELEGRAM_TOKEN and TELEGRAM_CHAT_ID secrets are required")
    _post_telegram("sendMessage", {
        "chat_id": config.TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    })


def _font(ImageFont, size: int, bold: bool = False):
    from PIL import ImageFont
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"]
        if bold else
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def render_signal_card(symbol: str, direction: str, consensus: dict,
                       ticker: dict, risk: dict, leverage: int) -> bytes:
    """Render a clean, text-free 2160x2700 directional artwork."""
    from PIL import Image, ImageDraw

    # Portrait high-resolution 4K artwork; intentionally contains no text.
    W, H = 2880, 3840
    is_long = direction == "LONG"
    top = (5, 116, 75) if is_long else (151, 22, 43)
    bottom = (2, 34, 31) if is_long else (48, 7, 20)
    accent = (99, 255, 190) if is_long else (255, 128, 137)
    im = Image.new("RGB", (W, H))
    pix = im.load()

    # Smooth vertical color field with a subtle center glow.
    for y in range(H):
        t = y / (H - 1)
        base = tuple(int(top[i] * (1-t) + bottom[i] * t) for i in range(3))
        for x in range(W):
            dx = (x - W/2) / (W/2)
            glow = max(0.0, 1.0 - (dx*dx + (t-.40)*(t-.40))**0.5) * .10
            pix[x, y] = tuple(min(255, int(c + (accent[i]-c)*glow)) for i,c in enumerate(base))

    d = ImageDraw.Draw(im)
    # Subtle framing and atmospheric orbital lines.
    d.rounded_rectangle((55,55,W-55,H-55), radius=95,
                        outline=tuple(int(c*.65) for c in accent), width=7)
    for inset in (170, 270, 370):
        d.arc((inset, 360, W-inset, H-360), 205, 335,
              fill=tuple(int(c*.22) for c in accent), width=5)

    cx, cy = W//2, H//2 + 20
    if is_long:
        # Large soaring eagle silhouette with swept wings and layered feathers.
        body = (235, 255, 247)
        wing = (accent[0], accent[1], accent[2])
        dark = (3, 73, 56)
        d.polygon([
            (cx,cy+470),(cx-155,cy+215),(cx-780,cy-210),
            (cx-1050,cy-255),(cx-790,cy+70),(cx-1160,cy-35),
            (cx-850,cy+300),(cx-520,cy+360),(cx-210,cy+315)
        ], fill=wing)
        d.polygon([
            (cx,cy+470),(cx+155,cy+215),(cx+780,cy-210),
            (cx+1050,cy-255),(cx+790,cy+70),(cx+1160,cy-35),
            (cx+850,cy+300),(cx+520,cy+360),(cx+210,cy+315)
        ], fill=wing)
        # Feather cuts create a more bird-like wing profile.
        for sign in (-1,1):
            for j in range(4):
                x0 = cx + sign*(430+j*135)
                d.polygon([(x0,cy+40+j*32),(x0+sign*190,cy+100+j*45),
                           (x0+sign*75,cy+175+j*36)], fill=dark)
        d.polygon([(cx-165,cy-35),(cx+165,cy-35),(cx+85,cy+430),
                   (cx,cy+590),(cx-85,cy+430)], fill=body)
        d.polygon([(cx+75,cy-35),(cx+265,cy+35),(cx+100,cy+105)],
                  fill=(255,219,128))
        d.polygon([(cx-70,cy+555),(cx,cy+720),(cx+70,cy+555)],
                  fill=(255,219,128))
    else:
        # Powerful bull head with broad horns and strong angular silhouette.
        horn = (255, 222, 205)
        d.arc((cx-1020,cy-600,cx-120,cy+440), 185, 345, fill=horn, width=78)
        d.arc((cx+120,cy-600,cx+1020,cy+440), 195, 355, fill=horn, width=78)
        d.polygon([
            (cx-650,cy-210),(cx-390,cy-365),(cx-160,cy-290),
            (cx,cy-345),(cx+160,cy-290),(cx+390,cy-365),
            (cx+650,cy-210),(cx+525,cy+360),(cx+260,cy+610),
            (cx,cy+720),(cx-260,cy+610),(cx-525,cy+360)
        ], fill=accent)
        shadow = (86, 13, 30)
        d.polygon([(cx-430,cy-120),(cx-190,cy-235),(cx-95,cy-80),
                   (cx-270,cy+25)], fill=shadow)
        d.polygon([(cx+430,cy-120),(cx+190,cy-235),(cx+95,cy-80),
                   (cx+270,cy+25)], fill=shadow)
        d.ellipse((cx-275,cy+5,cx-105,cy+175), fill=(24,8,18))
        d.ellipse((cx+105,cy+5,cx+275,cy+175), fill=(24,8,18))
        d.polygon([(cx-115,cy+345),(cx+115,cy+345),(cx,cy+470)],
                  fill=shadow)
        d.arc((cx-150,cy+350,cx+150,cy+570), 15, 165, fill=horn, width=28)

    output = io.BytesIO()
    im.save(output, format="PNG", optimize=True)
    return output.getvalue()

def send_signal_card(symbol: str, direction: str, consensus: dict,
                     ticker: dict, risk: dict, leverage: int) -> None:
    """Send image first; fall back to a plain text notification if rendering fails."""
    if not config.TELEGRAM_TOKEN or not config.TELEGRAM_CHAT_ID:
        raise RuntimeError("TELEGRAM_TOKEN and TELEGRAM_CHAT_ID secrets are required")
    try:
        from PIL import ImageFont  # noqa: F401
        image_bytes = render_signal_card(symbol, direction, consensus, ticker, risk, leverage)
        url = f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}/sendPhoto"
        # Multipart upload is required for Telegram photos.
        boundary = b"----KCEXSignalCardBoundary"
        fields = [(b"chat_id", config.TELEGRAM_CHAT_ID.encode())]
        body = b""
        for key, value in fields:
            body += b"--" + boundary + b"\r\nContent-Disposition: form-data; name=\"" + key + b"\"\r\n\r\n" + value + b"\r\n"
        body += (b"--" + boundary + b"\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"signal.png\"\r\nContent-Type: image/png\r\n\r\n" + image_bytes + b"\r\n")
        body += b"--" + boundary + b"--\r\n"
        request = urllib.request.Request(
            url, data=body, headers={"Content-Type": "multipart/form-data; boundary=" + boundary.decode()},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=45) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError(f"Telegram API error: {result}")
    except Exception as exc:
        # Keep delivery reliable if image rendering/upload fails.
        print(f"IMAGE DELIVERY FALLBACK | {type(exc).__name__}: {exc}")
        send_message(
            f"✨ <b>{symbol} | {direction}</b>\n"
            f"اجماع: {(consensus['long_pct'] if direction == 'LONG' else consensus['short_pct']):.1f}%"
        )
