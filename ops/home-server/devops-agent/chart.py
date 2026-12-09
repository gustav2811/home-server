#!/usr/bin/python3
"""Charts for the chat: a small PNG renderer on Pillow (no matplotlib on the server). Runs as the agent user.

  chart.py spec <spec.json> <out.png>
      spec: {"title": "...", "subtitle": "...", "unit": "°C", "kind": "line" | "bar",
             "series": [{"name": "Core 0", "points": [["2026-12-09T06:00:00Z", 52.0], ...]}],   # line: ISO time or number x
             "bars": [["Immich", 120.5], ["Jellyfin", 80]],                                      # bar
             "lines": [{"label": "limit", "y": 90}]}                                             # optional reference lines
  chart.py beszel <ops-beszel.json> <out.png> [--title T] [--keys a,b,c] [--unit U]
      straight from `ops beszel <metric> <hours>` output (save it to a file first); every numeric field becomes a series.

Then send it: sudo -n /opt/home-server-devops/bin/ops send-image <out.png> "<caption>"
"""
import json
import math
import sys
import time
from datetime import datetime, timezone

from PIL import Image, ImageDraw, ImageFont

W, H = 1600, 900
PAD_L, PAD_R, PAD_T, PAD_B = 120, 60, 175, 110
BG, PANEL, GRID, AXIS, TEXT, MUTED = "#15171c", "#1c1f26", "#2a2e37", "#3a3f4b", "#e9ecf1", "#9aa3b2"
PALETTE = ["#5b9cf5", "#f2a541", "#43c59e", "#e5626b", "#b28cf5", "#56c7d8", "#d9d45b", "#f07fb9", "#8fa3bf", "#7ed37a"]


def font(size: int, bold: bool = False):
    for name in (("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), "LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow: fixed bitmap font
        return ImageFont.load_default()


def parse_x(x):
    if isinstance(x, (int, float)):
        return float(x), False
    s = str(x).replace("Z", "+00:00")
    return datetime.fromisoformat(s).timestamp(), True


def nice_ticks(lo: float, hi: float, n: int = 6) -> list[float]:
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / max(n - 1, 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw), default=raw)
    start = math.floor(lo / step) * step
    ticks, v = [], start
    while v <= hi + step * 0.5 and len(ticks) < 20:
        ticks.append(round(v, 10))
        v += step
    return ticks


def fmt(v: float) -> str:
    if abs(v) >= 1000:
        return f"{v / 1000:.1f}k"
    return f"{v:.0f}" if abs(v - round(v)) < 1e-9 or abs(v) >= 100 else f"{v:.1f}"


def header(d: ImageDraw.ImageDraw, spec: dict) -> None:
    d.text((PAD_L, 42), str(spec.get("title") or "")[:90], fill=TEXT, font=font(44, True))
    sub = str(spec.get("subtitle") or "")
    if sub:
        d.text((PAD_L, 98), sub[:140], fill=MUTED, font=font(26))


def legend_rows(d: ImageDraw.ImageDraw, names: list[str]) -> list[list[tuple[int, str]]]:
    """Lay the legend out left to right, wrapping to new rows (indexes keep each series' colour)."""
    f, rows, row, x = font(24), [], [], PAD_L
    for i, name in enumerate(names[:10]):
        w = 36 + int(d.textlength(name[:28], font=f)) + 34
        if row and x + w > W - PAD_R:
            rows.append(row)
            row, x = [], PAD_L
        row.append((i, name[:28]))
        x += w
    return rows + ([row] if row else [])


def legend(d: ImageDraw.ImageDraw, rows: list[list[tuple[int, str]]], top: int) -> None:
    f = font(24)
    for r, row in enumerate(rows):
        x, y = PAD_L, top + r * 34
        for i, name in row:
            c = PALETTE[i % len(PALETTE)]
            d.rounded_rectangle((x, y + 6, x + 26, y + 18), radius=4, fill=c)
            d.text((x + 36, y), name, fill=TEXT, font=f)
            x += 36 + int(d.textlength(name, font=f)) + 34


def line_chart(spec: dict) -> Image.Image:
    series = [s for s in spec.get("series") or [] if s.get("points")][:10]
    if not series:
        raise SystemExit("no series with points")
    pts, is_time = [], False
    for s in series:
        row = []
        for x, y in s["points"]:
            if y is None:
                continue
            xv, t = parse_x(x)
            is_time = is_time or t
            row.append((xv, float(y)))
        pts.append(row)
    xs = [x for row in pts for x, _ in row]
    ys = [y for row in pts for _, y in row] + [float(r["y"]) for r in spec.get("lines") or [] if isinstance(r.get("y"), (int, float))]
    x0, x1 = min(xs), max(xs) if max(xs) > min(xs) else min(xs) + 1
    yt = nice_ticks(min(ys), max(ys))
    y0, y1 = yt[0], yt[-1]
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    header(d, spec)
    rows = legend_rows(d, [str(s.get("name") or f"series {i + 1}") for i, s in enumerate(series)])
    L, R, T, B = PAD_L, W - PAD_R, PAD_T, H - PAD_B - 34 * (len(rows) - 1)  # room for every legend row below the axis
    d.rounded_rectangle((L - 20, T - 20, R + 20, B + 20), radius=18, fill=PANEL)
    sx = lambda x: L + (x - x0) / (x1 - x0) * (R - L)  # noqa: E731
    sy = lambda y: B - (y - y0) / ((y1 - y0) or 1) * (B - T)  # noqa: E731
    f = font(22)
    unit = str(spec.get("unit") or "")
    for v in yt:
        y = sy(v)
        d.line((L, y, R, y), fill=GRID, width=1)
        label = fmt(v) + (f" {unit}" if unit and v == yt[-1] else "")
        d.text((L - 14 - d.textlength(label, font=f), y - 12), label, fill=MUTED, font=f)
    for i in range(6):
        xv = x0 + (x1 - x0) * i / 5
        x = sx(xv)
        if is_time:
            lt = time.localtime(xv)
            label = time.strftime("%H:%M" if x1 - x0 <= 36 * 3600 else "%d %b", lt)
        else:
            label = fmt(xv)
        d.line((x, B, x, B + 8), fill=AXIS, width=2)
        d.text((x - d.textlength(label, font=f) / 2, B + 14), label, fill=MUTED, font=f)
    for r in spec.get("lines") or []:
        if isinstance(r.get("y"), (int, float)):
            y = sy(float(r["y"]))
            for xx in range(L, R, 18):
                d.line((xx, y, min(xx + 9, R), y), fill="#e5626b", width=2)
            d.text((R - 10 - d.textlength(str(r.get("label", ""))[:30], font=f), y - 30), str(r.get("label", ""))[:30], fill="#e5626b", font=f)
    for i, row in enumerate(pts):
        c = PALETTE[i % len(PALETTE)]
        xy = [(sx(x), sy(y)) for x, y in sorted(row)]
        if len(xy) > 1:
            d.line(xy, fill=c, width=4, joint="curve")
        elif xy:
            d.ellipse((xy[0][0] - 5, xy[0][1] - 5, xy[0][0] + 5, xy[0][1] + 5), fill=c)
    legend(d, rows, B + 58)
    return img


def bar_chart(spec: dict) -> Image.Image:
    bars = [(str(k)[:30], float(v)) for k, v in (spec.get("bars") or [])[:24] if isinstance(v, (int, float))]
    if not bars:
        raise SystemExit("no bars")
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    header(d, spec)
    L, R, T, B = PAD_L + 220, W - PAD_R - 220, PAD_T, H - 60
    d.rounded_rectangle((PAD_L - 20, T - 20, W - PAD_R + 20, B + 20), radius=18, fill=PANEL)
    hi = max(v for _, v in bars) or 1
    f = font(24)
    row = min((B - T) / len(bars), 84)
    top = T + ((B - T) - row * len(bars)) / 2  # a few bars sit together in the middle, not spread out
    unit = str(spec.get("unit") or "")
    for i, (label, v) in enumerate(bars):
        h = min(row * 0.62, 48)
        y = top + i * row + (row - h) / 2
        c = PALETTE[i % len(PALETTE)] if spec.get("colors") == "each" else PALETTE[0]
        d.text((L - 20 - d.textlength(label, font=f), y + h / 2 - 13), label, fill=TEXT, font=f)
        d.rounded_rectangle((L, y, L + max(4, (R - L) * v / hi), y + h), radius=8, fill=c)
        value = (f"{v:,.0f}" if abs(v) >= 100 else fmt(v)) + (f" {unit}" if unit else "")
        d.text((L + (R - L) * v / hi + 14, y + h / 2 - 13), value, fill=MUTED, font=f)
    return img


def from_beszel(data: dict, keys: list[str] | None) -> list[dict]:
    """ops beszel output -> series: every numeric field (and each container's CPU) over time."""
    series: dict[str, list] = {}
    for p in data.get("points") or []:
        t = p.get("t")
        values = {k: v for k, v in p.items() if k != "t"}
        if isinstance(values.get("containers"), dict):
            values = {n: (c or {}).get("mem_mb") for n, c in values["containers"].items()}
        for k, v in values.items():
            if isinstance(v, (int, float)) and (not keys or k in keys):
                series.setdefault(k, []).append([t, v])
    return [{"name": k.replace("_", " "), "points": v} for k, v in series.items()]


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[0] not in ("spec", "beszel"):
        print(__doc__, file=sys.stderr)
        return 2
    with open(argv[1]) as fh:
        data = json.load(fh)
    if argv[0] == "beszel":
        opts = dict(zip(argv[3::2], argv[4::2]))
        keys = [k for k in opts.get("--keys", "").split(",") if k] or None
        hours = data.get("hours")
        spec = {"title": opts.get("--title") or f"{str(data.get('metric', '')).title()}, last {hours:g} h" if hours else "",
                "subtitle": f"Beszel, {data.get('resolution')} points, local time", "unit": opts.get("--unit", ""),
                "kind": "line", "series": from_beszel(data, keys)}
    else:
        spec = data
    img = bar_chart(spec) if spec.get("kind") == "bar" else line_chart(spec)
    img.save(argv[2], "PNG", optimize=True)
    print(f"wrote {argv[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
