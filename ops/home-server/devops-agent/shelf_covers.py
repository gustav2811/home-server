"""Shelf covers for the curator's own collections: 1000x1500 posters in a magazine / festival-programme style.

Three templates, picked per shelf by the agent:
  mosaic   up to nine member posters in a grid, a dark fade, a big condensed title and an italic blurb
  feature  one member backdrop across the top, a colour band sampled from it, a heavy geometric title
  type     no pictures: an accent colour, a huge stacked title, a rule, and a short programme of titles and years

Pure rendering: the caller fetches the member images and uploads the result. Fonts are the Ubuntu packages
fonts-bebas-neue, fonts-league-spartan and fonts-ebgaramond; without them Pillow's own font is used.
"""
import io
import textwrap

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

W, H = 1000, 1500
TEMPLATES = ("mosaic", "feature", "type")
FONTS = {
    "display": "/usr/share/fonts/opentype/bebas-neue/BebasNeue-Bold.otf",
    "heavy": "/usr/share/fonts/opentype/league-spartan/LeagueSpartan-Black.otf",
    "kicker": "/usr/share/fonts/opentype/league-spartan/LeagueSpartan-SemiBold.otf",
    "serif": "/usr/share/fonts/opentype/ebgaramond/EBGaramond12-Regular.otf",
    "italic": "/usr/share/fonts/opentype/ebgaramond/EBGaramond12-Italic.otf",
}
ACCENTS = {"oxblood": (110, 22, 32), "midnight": (16, 24, 48), "forest": (22, 60, 44), "mustard": (196, 150, 40),
           "teal": (18, 92, 96), "plum": (72, 30, 70), "cream": (238, 228, 206), "noir": (14, 14, 14), "coral": (222, 98, 78)}
KICKER = "THE HOUSE PROGRAMME"


def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(FONTS[kind], size)
    except OSError:
        return ImageFont.load_default(size=size)


def ink_for(rgb: tuple) -> tuple:
    """Black or white text, whichever reads better on this colour."""
    r, g, b = rgb[:3]
    return (20, 20, 20) if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else (245, 241, 232)


def fit(draw: ImageDraw.ImageDraw, text: str, kind: str, max_w: int, start: int, low: int = 40) -> ImageFont.FreeTypeFont:
    size = start
    while size > low:
        f = font(kind, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return font(kind, low)


def lines_for(draw, words: str, kind: str, max_w: int, start: int, max_lines: int = 3) -> tuple[list[str], ImageFont.FreeTypeFont]:
    """Break a title into at most max_lines lines at the largest size that fits."""
    for size in range(start, 40, -6):
        f = font(kind, size)
        lines, line = [], ""
        for word in words.split():
            trial = f"{line} {word}".strip()
            if draw.textlength(trial, font=f) <= max_w:
                line = trial
            else:
                lines.append(line)
                line = word
        lines.append(line)
        if len([x for x in lines if x]) <= max_lines and all(draw.textlength(x, font=f) <= max_w for x in lines):
            return [x for x in lines if x], f
    return textwrap.wrap(words, 18)[:max_lines], font(kind, 40)


def load(data: bytes) -> Image.Image | None:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        return img.convert("RGB")
    except Exception:
        return None


def average(img: Image.Image) -> tuple:
    r, g, b = (int(x) for x in ImageStat.Stat(img.resize((32, 32))).mean[:3])
    return (int(r * 0.55), int(g * 0.55), int(b * 0.55))  # darkened, so white type always reads


def fade(canvas: Image.Image, top: int, colour=(0, 0, 0), strength: int = 235) -> None:
    """A vertical fade to `colour` from `top` to the bottom edge."""
    mask = Image.new("L", (1, H))
    for y in range(H):
        mask.putpixel((0, y), 0 if y < top else min(strength, int(strength * (y - top) / max(1, (H - top) * 0.55))))
    canvas.paste(Image.new("RGB", (W, H), colour), (0, 0), mask.resize((W, H)))


def kicker(draw, x: int, y: int, ink, text: str = KICKER) -> None:
    f = font("kicker", 26)
    draw.text((x, y), " ".join(text), font=f, fill=ink)


def blurb(draw, text: str, x: int, y: int, max_w: int, ink, size: int = 40, max_lines: int = 3) -> int:
    f = font("italic", size)
    words, line, out = (text or "").split(), "", []
    for word in words:
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=f) <= max_w:
            line = trial
        else:
            out.append(line)
            line = word
    out.append(line)
    for i, ln in enumerate([x for x in out if x][:max_lines]):
        draw.text((x, y + i * int(size * 1.25)), ln, font=f, fill=ink)
    return y + max_lines * int(size * 1.25)


def blurb_lines(draw, text: str, max_w: int, size: int, max_lines: int) -> list[str]:
    f = font("italic", size)
    words, line, out = (text or "").split(), "", []
    for word in words:
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=f) <= max_w:
            line = trial
        else:
            out.append(line)
            line = word
    out.append(line)
    return [x for x in out if x][:max_lines]


def text_block(draw, title: str, text: str, programme: list[str], ink, kind: str, start: int, upper: bool, bottom: int,
               x: int = 70, max_lines: int = 3) -> int:
    """Kicker, title, blurb and programme, measured first and anchored so the block ends at `bottom`. Returns its top."""
    lines, f = lines_for(draw, title.upper() if upper else title, kind, W - 2 * x, start, max_lines)
    step = int(f.size * (0.92 if kind == "display" else 1.02))
    blurbs = blurb_lines(draw, text, W - 2 * x - 10, 38, 2)
    prog = programme[:5]
    height = 56 + step * len(lines) + (18 + 48 * len(blurbs) if blurbs else 0) + (24 + 50 * len(prog) if prog else 0)
    y = top = bottom - height
    kicker(draw, x, y, ink)
    y += 56
    for ln in lines:
        draw.text((x, y), ln, font=f, fill=ink)
        y += step
    if blurbs:
        y += 18
        for ln in blurbs:
            draw.text((x + 2, y), ln, font=font("italic", 38), fill=ink)
            y += 48
    if prog:
        y += 24
        for entry in prog:
            draw.text((x + 2, y), entry, font=font("serif", 36), fill=ink)
            y += 50
    return top


def mosaic(title: str, text: str, posters: list[bytes], accent: tuple, programme: list[str] = ()) -> Image.Image:
    imgs = [i for i in (load(p) for p in posters) if i][:9]
    canvas = Image.new("RGB", (W, H), accent)
    if imgs:
        n = 3 if len(imgs) >= 9 else 2
        cw, ch = W // n, int((W // n) * 1.5)
        for k, img in enumerate(imgs[: n * n]):
            canvas.paste(ImageOps.fit(img, (cw, ch), Image.LANCZOS), ((k % n) * cw, (k // n) * ch))
    draw = ImageDraw.Draw(canvas)
    lines, f = lines_for(draw, title.upper(), "display", W - 140, 200, 3)
    block = 56 + int(f.size * 0.92) * len(lines) + (18 + 96 if text else 0)
    shade = accent if sum(accent) < 200 else (10, 10, 10)
    fade(canvas, max(200, H - 80 - block - 380), shade, 248)
    draw = ImageDraw.Draw(canvas)
    text_block(draw, title, text, [], (245, 241, 232), "display", 200, True, H - 80)
    return canvas


def feature(title: str, text: str, backdrop: bytes | None, accent: tuple, programme: list[str] = ()) -> Image.Image:
    img = load(backdrop) if backdrop else None
    band = average(img) if img else accent
    canvas = Image.new("RGB", (W, H), band)
    if img:
        hero = ImageOps.fit(img, (W, 860), Image.LANCZOS, centering=(0.5, 0.4))
        canvas.paste(hero, (0, 0))
        edge = Image.new("L", (W, 860), 0)
        for y in range(600, 860):
            ImageDraw.Draw(edge).line([(0, y), (W, y)], fill=int(255 * (y - 600) / 260))
        canvas.paste(Image.new("RGB", (W, 860), band), (0, 0), edge)
    draw = ImageDraw.Draw(canvas)
    ink = ink_for(band)
    top = text_block(draw, title, text, list(programme), ink, "heavy", 150, False, H - 90)
    draw.line([(70, top + 44), (W - 70, top + 44)], fill=ink, width=3)
    return canvas


def typographic(title: str, text: str, programme: list[str], accent: tuple) -> Image.Image:
    canvas = Image.new("RGB", (W, H), accent)
    draw = ImageDraw.Draw(canvas)
    ink = ink_for(accent)
    kicker(draw, 80, 90, ink)
    draw.line([(80, 140), (W - 80, 140)], fill=ink, width=4)
    words = title.upper().split()
    y = 180
    for word in words[:5]:
        f = fit(draw, word, "display", W - 160, 330, 90)
        draw.text((76, y), word, font=f, fill=ink)
        y += int(f.size * 0.86)
    draw.line([(80, y + 30), (W - 80, y + 30)], fill=ink, width=2)
    y = blurb(draw, text, 80, y + 60, W - 160, ink, 42, 2) + 10
    serif = font("serif", 40)
    for entry in programme[: max(0, (H - 120 - y) // 58)]:
        draw.text((80, y), entry, font=serif, fill=ink)
        y += 58
    return canvas


def render(template: str, title: str, text: str, *, posters: list[bytes] = (), backdrop: bytes | None = None,
           programme: list[str] = (), accent: str = "midnight") -> bytes:
    """Return a JPEG. accent is a name from ACCENTS."""
    colour = ACCENTS.get(accent, ACCENTS["midnight"])
    if template == "mosaic":
        img = mosaic(title, text, list(posters), colour)
    elif template == "feature":
        img = feature(title, text, backdrop, colour, list(programme))
    elif template == "type":
        img = typographic(title, text, list(programme), colour)
    else:
        raise ValueError(f"template is one of {', '.join(TEMPLATES)}")
    img = img.filter(ImageFilter.UnsharpMask(radius=1, percent=40, threshold=3))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90, optimize=True)
    return out.getvalue()
