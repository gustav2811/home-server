"""Pictures for Kino's eyes: what a title, a shelf or a viewer's Home actually looks like, as one JPEG each.

Kino reads images with its Read tool; these sheets put the live artwork on its desk so it can judge covers,
billboard fit and the look of a row with its own eyes instead of from metadata. Pure rendering: the caller
fetches the images (Jellyfin) and writes the result to the desk. Fonts come from shelf_covers.
"""
import io

from PIL import Image, ImageDraw

from shelf_covers import font, load

BG = (18, 16, 14)
INK = (239, 231, 218)
MUTED = (169, 159, 144)
ACCENT = (214, 166, 86)
PANEL = (35, 32, 28)


def _jpeg(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


def _cover(img: Image.Image | None, w: int, h: int) -> Image.Image:
    """Fill w x h like CSS background-size: cover (crop, never stretch)."""
    if img is None:
        tile = Image.new("RGB", (w, h), PANEL)
        d = ImageDraw.Draw(tile)
        d.text((w // 2, h // 2), "no image", font=font("kicker", max(14, w // 12)), fill=MUTED, anchor="mm")
        return tile
    scale = max(w / img.width, h / img.height)
    rs = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
    left, top = (rs.width - w) // 2, (rs.height - h) // 2
    return rs.crop((left, top, left + w, top + h))


def _logo(data: bytes | None, max_w: int, max_h: int) -> Image.Image | None:
    if not data:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        img = img.convert("RGBA")
    except Exception:
        return None
    img.thumbnail((max_w, max_h), Image.LANCZOS)
    return img


def _clip(draw, text: str, f, max_w: int) -> str:
    if draw.textlength(text, font=f) <= max_w:
        return text
    while text and draw.textlength(text + "…", font=f) > max_w:
        text = text[:-1]
    return text + "…"


def billboard_tile(backdrop: bytes | None, logo: bytes | None, title: str, kicker: str, w: int = 960, h: int = 420) -> Image.Image:
    """One billboard slide the way Home draws it: backdrop, left-hand darkening, logo (or the title) and a kicker."""
    tile = _cover(load(backdrop) if backdrop else None, w, h)
    shade = Image.new("L", (w, 1))
    for x in range(w):
        shade.putpixel((x, 0), max(0, min(235, int(235 * (1 - x / (w * 0.72))))))
    tile.paste(Image.new("RGB", (w, h), BG), (0, 0), shade.resize((w, h)))
    d = ImageDraw.Draw(tile)
    x, y = 36, h - 160
    d.text((x, y - 40), " ".join(kicker.upper()), font=font("kicker", 18), fill=ACCENT)
    lg = _logo(logo, int(w * 0.42), 110)
    if lg:
        tile.paste(lg, (x, y - 10 + (110 - lg.height)), lg)
    else:
        d.text((x, y), _clip(d, title, font("serif", 54), int(w * 0.5)), font=font("serif", 54), fill=INK)
        d.text((x, y + 70), "(no logo)", font=font("kicker", 16), fill=MUTED)
    if not backdrop:
        d.text((w - 30, 24), "NO BACKDROP: can't open the billboard", font=font("kicker", 18), fill=(222, 98, 78), anchor="ra")
    return tile


def title_sheet(title: str, facts: str, poster: bytes | None, backdrop: bytes | None, logo: bytes | None) -> bytes:
    """`look <id>`: the poster as cards show it, and the title as a billboard slide."""
    W, H = 1480, 560
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((30, 22), _clip(d, title, font("serif", 34), W - 60), font=font("serif", 34), fill=INK)
    d.text((30, 66), _clip(d, facts, font("kicker", 18), W - 60), font=font("kicker", 18), fill=MUTED)
    img.paste(_cover(load(poster) if poster else None, 300, 450), (30, 100))
    d.text((30 + 150, 100 + 450 + 4), "poster (cards)", font=font("kicker", 14), fill=MUTED, anchor="ma")
    img.paste(billboard_tile(backdrop, logo, title, "Picked for you", 1100, 450), (350, 100))
    d.text((350 + 550, 100 + 450 + 4), "billboard (Home)", font=font("kicker", 14), fill=MUTED, anchor="ma")
    return _jpeg(img)


def grid_sheet(heading: str, note: str, cover: bytes | None, posters: list[tuple[str, bytes | None]], cols: int = 6) -> bytes:
    """`look-shelf`: the shelf's cover (as the Collections row shows it) and its members, numbered, in order."""
    tw, th, gap = 170, 255, 14
    rows = max(1, -(-len(posters) // cols))
    left = 30 + 300 + 40
    W = left + cols * (tw + gap) + 20
    H = max(100 + 450 + 50, 100 + rows * (th + 46) + 20)
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((30, 22), _clip(d, heading, font("serif", 34), W - 60), font=font("serif", 34), fill=INK)
    d.text((30, 66), _clip(d, note, font("kicker", 18), W - 60), font=font("kicker", 18), fill=MUTED)
    img.paste(_cover(load(cover) if cover else None, 300, 450), (30, 100))
    d.text((30 + 150, 100 + 450 + 6), "cover", font=font("kicker", 14), fill=MUTED, anchor="ma")
    for n, (name, data) in enumerate(posters):
        x, y = left + (n % cols) * (tw + gap), 100 + (n // cols) * (th + 46)
        img.paste(_cover(load(data) if data else None, tw, th), (x, y))
        f = font("kicker", 14)
        d.text((x, y + th + 6), _clip(d, f"{n + 1}. {name}", f, tw), font=f, fill=INK)
    return _jpeg(img)


def home_sheet(viewer: str, slides: list[tuple[str, str, bytes | None, bytes | None]],
               rows: list[tuple[str, list[tuple[str, bytes | None]]]]) -> bytes:
    """`look-home`: the first billboard slides small, then each row as a strip of its first posters."""
    sw, sh, gap = 480, 210, 12
    pw, ph = 120, 180
    per_row = 9
    W = 30 * 2 + max(len(slides[:3]), 1) * (sw + gap)
    W = max(W, 30 * 2 + per_row * (pw + gap))
    H = 90 + (sh + 34) * (2 if len(slides) > 3 else 1) + len(rows) * (ph + 70) + 30
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((30, 22), f"Home for {viewer}", font=font("serif", 34), fill=INK)
    d.text((30, 64), "billboard slides in order, then the rows as they stack (first posters of each)", font=font("kicker", 16), fill=MUTED)
    y = 90
    for n, (title, kicker, backdrop, logo) in enumerate(slides[:6]):
        x = 30 + (n % 3) * (sw + gap)
        if n == 3:
            y += sh + 34
        img.paste(billboard_tile(backdrop, logo, title, kicker, sw, sh), (x, y))
        d.text((x, y + sh + 4), _clip(d, f"slide {n + 1}: {title}", font("kicker", 14), sw), font=font("kicker", 14), fill=INK)
    y += sh + 40
    for name, posters in rows:
        d.text((30, y), name, font=font("serif", 24), fill=INK)
        d.line((30, y + 32, 90, y + 32), fill=ACCENT, width=2)
        for n, (title, data) in enumerate(posters[:per_row]):
            x = 30 + n * (pw + gap)
            img.paste(_cover(load(data) if data else None, pw, ph), (x, y + 40))
        y += ph + 70
    return _jpeg(img)
