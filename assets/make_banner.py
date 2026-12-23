"""Generate the Mo Helper /start banner (assets/start_banner.png)."""

import math
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1280, 720
CX = W // 2

EMERALD = (52, 211, 153)
TEAL = (45, 170, 220)
RED = (235, 65, 65)
WHITE = (244, 252, 250)
MUTED = (148, 176, 182)

FONT_TITLE = os.path.join(HERE, "fonts", "RussoOne-Regular.ttf")
FONT_BOLD = os.path.join(HERE, "fonts", "Tajawal-Bold.ttf")
FONT_MED = os.path.join(HERE, "fonts", "Tajawal-Medium.ttf")


def background() -> Image.Image:
    yy, xx = np.mgrid[0:H, 0:W]
    d2 = (xx - CX) ** 2 + (yy - 280) ** 2
    base = np.zeros((H, W, 3), dtype=float)
    base += np.array([6, 10, 18])[None, None, :]
    base += np.exp(-d2 / (2 * 420.0 ** 2))[:, :, None] * np.array([10, 34, 30])[None, None, :]
    rng = np.random.default_rng(11)
    stars = (rng.random((H, W)) > 0.9992).astype(float)
    base += stars[:, :, None] * 120
    img = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), "RGB").convert("RGBA")

    aurora = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ad = ImageDraw.Draw(aurora)
    ad.ellipse([-260, -180, 500, 260], fill=(30, 120, 90, 46))
    ad.ellipse([760, -220, 1500, 240], fill=(20, 90, 130, 40))
    ad.ellipse([300, 520, 1000, 900], fill=(24, 100, 70, 36))
    aurora = aurora.filter(ImageFilter.GaussianBlur(160))
    img.alpha_composite(aurora)

    grid = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for x in range(0, W + 1, 80):
        gd.line([(x, 0), (x, H)], fill=(120, 200, 170, 7), width=1)
    for y in range(0, H + 1, 80):
        gd.line([(0, y), (W, y)], fill=(120, 200, 170, 7), width=1)
    img.alpha_composite(grid)
    return img


def shield_points(cx: int, cy: int, scale: float = 1.0) -> list[tuple[float, float]]:
    def quad(p0, p1, p2, n=48):
        return [
            (
                (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * p1[0] + t ** 2 * p2[0],
                (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * p1[1] + t ** 2 * p2[1],
            )
            for t in (i / n for i in range(n + 1))
        ]

    top_l = (cx - 165 * scale, cy - 160 * scale)
    top_r = (cx + 165 * scale, cy - 160 * scale)
    bottom = (cx, cy + 208 * scale)
    ctrl_r = (cx + 192 * scale, cy + 32 * scale)
    ctrl_l = (cx - 192 * scale, cy + 32 * scale)
    return (
        [(top_l[0], top_l[1]), (top_r[0], top_r[1])]
        + quad(top_r, ctrl_r, bottom)[1:]
        + quad(bottom, ctrl_l, top_l)[1:-1]
    )


def shield_mask(scale: float = 1.0, cx: int = CX, cy: int = 282) -> Image.Image:
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).polygon(shield_points(cx, cy, scale), fill=255)
    return mask


def gradient_fill(mask: Image.Image, top: tuple, bottom: tuple, alpha: int = 255) -> Image.Image:
    row = np.linspace(0, 1, H)[:, None]
    top_a, bottom_a = np.array(top[:3], float), np.array(bottom[:3], float)
    grad = (top_a * (1 - row) + bottom_a * row)
    arr = np.repeat(grad[:, None, :], W, axis=1).astype(np.uint8)
    m = np.asarray(mask, dtype=float)[:, :, None] / 255.0
    out = (arr * m).astype(np.uint8)
    alpha_arr = (m[:, :, 0] * alpha).astype(np.uint8)
    return Image.fromarray(np.dstack([out, alpha_arr]), "RGBA")


def _circle_mask(cx: int, cy: int, r: int) -> Image.Image:
    m = Image.new("L", (W, H), 0)
    ImageDraw.Draw(m).ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    return m


def draw_hud(img: Image.Image) -> None:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = CX, 282
    for radius, alpha in ((335, 40), (368, 26)):
        for start in range(0, 360, 24):
            d.arc([cx - radius, cy - radius, cx + radius, cy + radius],
                  start, start + 15, fill=(*EMERALD, alpha), width=2)
    d.arc([cx - 352, cy - 352, cx + 352, cy + 352], 150, 210, fill=(*TEAL, 90), width=3)
    d.arc([cx - 352, cy - 352, cx + 352, cy + 352], 330, 30, fill=(*TEAL, 90), width=3)
    for angle in (0, 90, 180, 270):
        a = math.radians(angle)
        d.line([(cx + math.cos(a) * 322, cy + math.sin(a) * 322),
                (cx + math.cos(a) * 348, cy + math.sin(a) * 348)], fill=(*EMERALD, 130), width=4)
    m, ln = 46, 52
    for corner_x, corner_y, sx, sy in ((m, m, 1, 1), (W - m, m, -1, 1), (m, H - m, 1, -1), (W - m, H - m, -1, -1)):
        d.line([(corner_x, corner_y), (corner_x + sx * ln, corner_y)], fill=(*EMERALD, 110), width=3)
        d.line([(corner_x, corner_y), (corner_x, corner_y + sy * ln)], fill=(*EMERALD, 110), width=3)
    img.alpha_composite(layer)


def draw_shield(img: Image.Image) -> None:
    cx, cy = CX, 282
    glow = gradient_fill(shield_mask(1.22), EMERALD, EMERALD)
    glow = glow.filter(ImageFilter.GaussianBlur(52))
    glow.putalpha(glow.split()[3].point(lambda a: int(a * 0.55)))
    img.alpha_composite(glow)

    img.alpha_composite(gradient_fill(shield_mask(1.0), (34, 197, 140), (18, 110, 150)))

    outline = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(outline).line(shield_points(cx, cy), fill=(*WHITE, 220), width=6, joint="curve")
    img.alpha_composite(outline)

    img.alpha_composite(gradient_fill(shield_mask(0.9), (10, 22, 34), (8, 30, 44), alpha=242))
    inner_line = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(inner_line).line(shield_points(cx, cy, 0.9), fill=(*EMERALD, 120), width=3, joint="curve")
    img.alpha_composite(inner_line)

    gloss = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(gloss)
    gd.ellipse([cx - 320, cy - 330, cx + 320, cy - 10], fill=(255, 255, 255, 26))
    gloss = gloss.filter(ImageFilter.GaussianBlur(30))
    gloss.putalpha(Image.composite(gloss.split()[3], Image.new("L", img.size, 0), shield_mask(0.98)))
    img.alpha_composite(gloss)

    eye = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ed = ImageDraw.Draw(eye)
    ex, ey = cx, cy - 12
    ew, eh = 118, 66
    upper = [((ex - ew) + t * (2 * ew), ey - eh * math.sin(math.pi * t)) for t in (i / 48 for i in range(49))]
    lower = [((ex + ew) - t * (2 * ew), ey + eh * math.sin(math.pi * t)) for t in (i / 48 for i in range(49))]
    ed.polygon(upper + lower, fill=(*WHITE, 255))
    iris_r = 42
    ed.ellipse([ex - iris_r, ey - iris_r, ex + iris_r, ey + iris_r], fill=(16, 42, 66, 255))
    iris = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(iris).ellipse([ex - iris_r, ey - iris_r, ex + iris_r, ey + iris_r], fill=(*TEAL, 255))
    iris.putalpha(Image.composite(iris.split()[3], Image.new("L", img.size, 0), _circle_mask(ex, ey, iris_r)))
    img.alpha_composite(iris)
    ed.ellipse([ex - 13, ey - 24, ex + 3, ey - 8], fill=(235, 250, 255, 255))
    img.alpha_composite(eye)

    scan = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(scan).line([(cx - ew + 26, ey + 56), (cx + ew - 26, ey + 56)], fill=(*EMERALD, 200), width=5)
    img.alpha_composite(scan.filter(ImageFilter.GaussianBlur(2)))


def draw_ban_18(img: Image.Image) -> None:
    cx, cy = CX + 235, 408
    r = 74
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([cx - r - 14, cy - r - 14, cx + r + 14, cy + r + 14], fill=(*RED, 130))
    glow = glow.filter(ImageFilter.GaussianBlur(26))
    img.alpha_composite(glow)

    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(22, 10, 12, 250))
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(*RED, 255), width=11)
    font = ImageFont.truetype(FONT_TITLE, 58)
    text = "18+"
    box = d.textbbox((0, 0), text, font=font)
    d.text((cx - (box[2] - box[0]) / 2 - box[0], cy - (box[3] - box[1]) / 2 - box[1]),
           text, font=font, fill=(*RED, 255))
    d.line([cx - r * 0.74, cy + r * 0.74, cx + r * 0.74, cy - r * 0.74], fill=(*RED, 255), width=13)
    img.alpha_composite(layer)


def spaced_text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font, fill, tracking: int) -> None:
    widths = [draw.textbbox((0, 0), ch, font=font)[2] for ch in text]
    total = sum(widths) + tracking * (len(text) - 1)
    x = xy[0] - total / 2
    for ch, w in zip(text, widths):
        draw.text((x, xy[1]), ch, font=font, fill=fill, anchor="lm")
        x += w + tracking


def text_with_glow(img: Image.Image, xy: tuple[int, int], text: str, font, fill, glow_rgba, radius=14) -> None:
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).text(xy, text, font=font, fill=glow_rgba, anchor="mm")
    glow = glow.filter(ImageFilter.GaussianBlur(radius))
    img.alpha_composite(glow)
    ImageDraw.Draw(img).text(xy, text, font=font, fill=fill, anchor="mm")


def vignette(img: Image.Image) -> None:
    yy, xx = np.mgrid[0:H, 0:W]
    d = np.sqrt(((xx - CX) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2)
    v = np.clip(1 - 0.42 * np.clip(d - 0.55, 0, None) ** 2, 0, 1)
    arr = np.asarray(img.convert("RGB"), dtype=float) * v[:, :, None]
    img.paste(Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB"))


def main() -> None:
    img = background()
    draw_hud(img)
    draw_shield(img)
    draw_ban_18(img)

    font_title = ImageFont.truetype(FONT_TITLE, 96)
    font_sub = ImageFont.truetype(FONT_BOLD, 38)
    font_ar = ImageFont.truetype(FONT_BOLD, 44)
    font_small = ImageFont.truetype(FONT_MED, 26)
    d = ImageDraw.Draw(img)

    text_with_glow(img, (CX, 548), "MO HELPER", font_title, WHITE, (*EMERALD, 170))
    spaced_text(d, (CX, 622), "ANTI +18 CONTENT PROTECTION", font_sub, (*EMERALD, 255), 6)
    text_with_glow(img, (CX, 672), "حمايتك من المحتوى الإباحي +18", font_ar, (*MUTED, 255), (0, 0, 0, 0), 3)
    d.text((W - 30, H - 20), "Powered by Blue-Eye AI", font=font_small, fill=(*MUTED, 190), anchor="rm")

    vignette(img)
    out = os.path.join(HERE, "start_banner.png")
    img.convert("RGB").save(out, "PNG")
    print("saved", out)


if __name__ == "__main__":
    main()
