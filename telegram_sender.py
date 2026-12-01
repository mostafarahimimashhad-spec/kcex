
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
        url,
        data=urllib.parse.urlencode(payload).encode("utf-8"),
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result}")

    return result


def send_message(text: str) -> None:
    if not config.TELEGRAM_TOKEN or not config.TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "TELEGRAM_TOKEN and TELEGRAM_CHAT_ID secrets are required"
        )

    _post_telegram(
        "sendMessage",
        {
            "chat_id": config.TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        },
    )


def render_signal_card(
    symbol: str,
    direction: str,
    consensus: dict,
    ticker: dict,
    risk: dict,
    leverage: int,
) -> bytes:
    """Render a clean, text-free high-resolution directional artwork."""

    from PIL import Image, ImageDraw

    # Telegram sendPhoto limit: no more than 10 million pixels.
    W, H = 2500, 3500

    is_long = direction == "LONG"

    top = (5, 116, 75) if is_long else (151, 22, 43)
    bottom = (2, 34, 31) if is_long else (48, 7, 20)
    accent = (99, 255, 190) if is_long else (255, 128, 137)

    im = Image.new("RGB", (W, H))
    pix = im.load()

    # Smooth vertical gradient with subtle center glow.
    for y in range(H):
        t = y / (H - 1)

        base = tuple(
            int(top[i] * (1 - t) + bottom[i] * t)
            for i in range(3)
        )

        for x in range(W):
            dx = (x - W / 2) / (W / 2)

            glow = max(
                0.0,
                1.0 - (dx * dx + (t - 0.40) * (t - 0.40)) ** 0.5,
            ) * 0.10

            pix[x, y] = tuple(
                min(255, int(c + (accent[i] - c) * glow))
                for i, c in enumerate(base)
            )

    d = ImageDraw.Draw(im)

    # Elegant frame.
    d.rounded_rectangle(
        (55, 55, W - 55, H - 55),
        radius=95,
        outline=tuple(int(c * 0.65) for c in accent),
        width=7,
    )

    # Atmospheric orbital lines.
    for inset in (170, 270, 370):
        d.arc(
            (inset, 360, W - inset, H - 360),
            205,
            335,
            fill=tuple(int(c * 0.22) for c in accent),
            width=5,
        )

    cx = W // 2
    cy = H // 2 + 20

    if is_long:

        # LONG: soaring eagle.
        body = (235, 255, 247)
        wing = accent
        dark = (3, 73, 56)

        d.polygon(
            [
                (cx, cy + 470),
                (cx - 155, cy + 215),
                (cx - 780, cy - 210),
                (cx - 1050, cy - 255),
                (cx - 790, cy + 70),
                (cx - 1160, cy - 35),
                (cx - 850, cy + 300),
                (cx - 520, cy + 360),
                (cx - 210, cy + 315),
            ],
            fill=wing,
        )

        d.polygon(
            [
                (cx, cy + 470),
                (cx + 155, cy + 215),
                (cx + 780, cy - 210),
                (cx + 1050, cy - 255),
                (cx + 790, cy + 70),
                (cx + 1160, cy - 35),
                (cx + 850, cy + 300),
                (cx + 520, cy + 360),
                (cx + 210, cy + 315),
            ],
            fill=wing,
        )

        # Wing feather details.
        for sign in (-1, 1):
            for j in range(4):
                x0 = cx + sign * (430 + j * 135)

                d.polygon(
                    [
                        (x0, cy + 40 + j * 32),
                        (x0 + sign * 190, cy + 100 + j * 45),
                        (x0 + sign * 75, cy + 175 + j * 36),
                    ],
                    fill=dark,
                )

        # Eagle body.
        d.polygon(
            [
                (cx - 165, cy - 35),
                (cx + 165, cy - 35),
                (cx + 85, cy + 430),
                (cx, cy + 590),
                (cx - 85, cy + 430),
            ],
            fill=body,
        )

        # Head and beak.
        d.polygon(
            [
                (cx + 75, cy - 35),
                (cx + 265, cy + 35),
                (cx + 100, cy + 105),
            ],
            fill=(255, 219, 128),
        )

        d.polygon(
            [
                (cx - 70, cy + 555),
                (cx, cy + 720),
                (cx + 70, cy + 555),
            ],
            fill=(255, 219, 128),
        )

    else:

        # SHORT: powerful bull.
        horn = (255, 222, 205)

        d.arc(
            (cx - 1020, cy - 600, cx - 120, cy + 440),
            185,
            345,
            fill=horn,
            width=78,
        )

        d.arc(
            (cx + 120, cy - 600, cx + 1020, cy + 440),
            195,
            355,
            fill=horn,
            width=78,
        )

        d.polygon(
            [
                (cx - 650, cy - 210),
                (cx - 390, cy - 365),
                (cx - 160, cy - 290),
                (cx, cy - 345),
                (cx + 160, cy - 290),
                (cx + 390, cy - 365),
                (cx + 650, cy - 210),
                (cx + 525, cy + 360),
                (cx + 260, cy + 610),
                (cx, cy + 720),
                (cx - 260, cy + 610),
                (cx - 525, cy + 360),
            ],
            fill=accent,
        )

        shadow = (86, 13, 30)

        # Bull facial details.
        d.polygon(
            [
                (cx - 430, cy - 120),
                (cx - 190, cy - 235),
                (cx - 95, cy - 80),
                (cx - 270, cy + 25),
            ],
            fill=shadow,
        )

        d.polygon(
            [
                (cx + 430, cy - 120),
                (cx + 190, cy - 235),
                (cx + 95, cy - 80),
                (cx + 270, cy + 25),
            ],
            fill=shadow,
        )

        d.ellipse(
            (cx - 275, cy + 5, cx - 105, cy + 175),
            fill=(24, 8, 18),
        )

        d.ellipse(
            (cx + 105, cy + 5, cx + 275, cy + 175),
            fill=(24, 8, 18),
        )

        d.polygon(
            [
                (cx - 115, cy + 345),
                (cx + 115, cy + 345),
                (cx, cy + 470),
            ],
            fill=shadow,
        )

        d.arc(
            (cx - 150, cy + 350, cx + 150, cy + 570),
            15,
            165,
            fill=horn,
            width=28,
        )

    output = io.BytesIO()

    # JPEG compression keeps the image under Telegram's limits.
    im.save(
        output,
        format="JPEG",
        quality=94,
        optimize=True,
        progressive=True,
        subsampling=0,
    )

    return output.getvalue()


def send_signal_card(
    symbol: str,
    direction: str,
    consensus: dict,
    ticker: dict,
    risk: dict,
    leverage: int,
) -> None:
    """Send directional artwork to Telegram."""

    if not config.TELEGRAM_TOKEN or not config.TELEGRAM_CHAT_ID:
        raise RuntimeError(
            "TELEGRAM_TOKEN and TELEGRAM_CHAT_ID secrets are required"
        )

    image_bytes = render_signal_card(
        symbol,
        direction,
        consensus,
        ticker,
        risk,
        leverage,
    )

    boundary = b"----KCEXSignalCardBoundary7MA4YWxkTrZu0gW"
    body = bytearray()

    def add_field(name: bytes, value: bytes) -> None:
        body.extend(b"--" + boundary + b"\r\n")
        body.extend(
            b'Content-Disposition: form-data; name="'
            + name
            + b'"\r\n\r\n'
        )
        body.extend(value + b"\r\n")

    add_field(
        b"chat_id",
        str(config.TELEGRAM_CHAT_ID).encode("utf-8"),
    )

    body.extend(b"--" + boundary + b"\r\n")

    body.extend(
        b'Content-Disposition: form-data; name="photo"; '
        b'filename="kcex_signal.jpg"\r\n'
        b"Content-Type: image/jpeg\r\n\r\n"
    )

    body.extend(image_bytes)
    body.extend(b"\r\n--" + boundary + b"--\r\n")

    url = (
        f"https://api.telegram.org/bot"
        f"{config.TELEGRAM_TOKEN}/sendPhoto"
    )

    request = urllib.request.Request(
        url,
        data=bytes(body),
        headers={
            "Content-Type": (
                "multipart/form-data; boundary="
                + boundary.decode("ascii")
            ),
            "Content-Length": str(len(body)),
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(
                response.read().decode("utf-8")
            )

        if not result.get("ok"):
            raise RuntimeError(
                f"Telegram sendPhoto rejected image: {result}"
            )

        print(
            f"IMAGE SENT | {symbol} {direction} | "
            f"{len(image_bytes)} bytes | 2500x3500 JPEG"
        )

    except Exception as exc:
        print(
            f"IMAGE DELIVERY ERROR | {symbol} {direction} | "
            f"{type(exc).__name__}: {exc}"
        )
