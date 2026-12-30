"""Generate the raster BreachVerdict brand assets from the same visual system."""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
BRAND = ROOT / "docs" / "brand"
STATIC.mkdir(exist_ok=True)
BRAND.mkdir(parents=True, exist_ok=True)

NIGHT = "#070b18"
INK = "#f8faff"
MUTED = "#9aa9c4"
CYAN = "#22d3ee"
BLUE = "#60a5fa"
VIOLET = "#8b5cf6"
PINK = "#ec4899"
AMBER = "#fbbf24"
GRADIENT = [CYAN, BLUE, VIOLET, PINK]


def rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i : i + 2], 16) for i in (0, 2, 4))


def rgba(value, alpha=255):
    return (*rgb(value), alpha)


def font(size, weight="bold"):
    candidates = {
        "bold": [
            r"C:\Windows\Fonts\segoeuib.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ],
        "semi": [
            r"C:\Windows\Fonts\seguisb.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ],
        "regular": [
            r"C:\Windows\Fonts\segoeui.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ],
    }
    for path in candidates[weight]:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def mix(first, second, amount):
    first, second = rgb(first), rgb(second)
    return tuple(round(a + (b - a) * amount) for a, b in zip(first, second))


def gradient(size, colors=GRADIENT, angle=-28):
    width, height = size
    strip = Image.new("RGBA", (width, 1))
    for x in range(width):
        position = x / max(1, width - 1) * (len(colors) - 1)
        index = min(int(position), len(colors) - 2)
        color = mix(colors[index], colors[index + 1], position - index)
        strip.putpixel((x, 0), (*color, 255))
    image = strip.resize(size, Image.Resampling.BICUBIC)
    rotated = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    left = (rotated.width - width) // 2
    top = (rotated.height - height) // 2
    cropped = rotated.crop((left, top, left + width, top + height))
    opaque = Image.new("RGBA", (width, height), (*rgb(colors[0]), 255))
    opaque.alpha_composite(cropped)
    return opaque


def make_mark(size=1024):
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    outer_norm = [
        (0.5, 0.035),
        (0.92, 0.26),
        (0.92, 0.72),
        (0.5, 0.955),
        (0.08, 0.72),
        (0.08, 0.26),
    ]
    inner_norm = [
        (0.5, 0.165),
        (0.785, 0.315),
        (0.785, 0.655),
        (0.5, 0.81),
        (0.215, 0.655),
        (0.215, 0.315),
    ]
    outer = [(round(x * size), round(y * size)) for x, y in outer_norm]
    inner = [(round(x * size), round(y * size)) for x, y in inner_norm]

    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).polygon(outer, fill=255)
    canvas.alpha_composite(Image.composite(gradient((size, size)), canvas, mask))
    draw = ImageDraw.Draw(canvas)
    draw.polygon(inner, fill=rgb(NIGHT))

    check = [
        (round(0.335 * size), round(0.51 * size)),
        (round(0.46 * size), round(0.635 * size)),
        (round(0.675 * size), round(0.36 * size)),
    ]
    width = max(4, round(0.082 * size))
    draw.line(check, fill=rgb(INK), width=width, joint="curve")
    for x, y in (check[0], check[-1]):
        radius = width / 2
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=rgb(INK))

    cx, cy = round(0.805 * size), round(0.195 * size)
    radius = round(0.07 * size)
    outline = max(2, round(0.038 * size))
    draw.ellipse(
        (cx - radius, cy - radius, cx + radius, cy + radius),
        fill=rgb(AMBER),
        outline=rgb(NIGHT),
        width=outline,
    )
    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def glow_background(size):
    width, height = size
    canvas = Image.new("RGBA", size, rgb(NIGHT))
    glow = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    blobs = [
        (-0.08, 0.05, 0.42, 0.58, CYAN, 120),
        (0.58, -0.1, 0.52, 0.65, VIOLET, 145),
        (0.53, 0.55, 0.4, 0.55, PINK, 95),
    ]
    for x, y, w, h, color, alpha in blobs:
        draw.ellipse(
            (round(x * width), round(y * height), round((x + w) * width), round((y + h) * height)),
            fill=rgba(color, alpha),
        )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=max(35, width // 16)))
    canvas.alpha_composite(glow)

    grid = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(grid)
    step = 64
    for x in range(0, width, step):
        draw.line((x, 0, x, height), fill=(148, 163, 184, 15), width=1)
    for y in range(0, height, step):
        draw.line((0, y, width, y), fill=(148, 163, 184, 15), width=1)
    canvas.alpha_composite(grid)
    return canvas


def gradient_text_mask(canvas, xy, text, text_font, spacing=0):
    mask = Image.new("L", canvas.size, 0)
    draw = ImageDraw.Draw(mask)
    if spacing:
        x, y = xy
        for character in text:
            draw.text((x, y), character, font=text_font, fill=255)
            x += draw.textlength(character, font=text_font) + spacing
    else:
        draw.text(xy, text, font=text_font, fill=255, anchor="ls")
    gradient_layer = gradient(canvas.size, [CYAN, "#818cf8", "#f472b6"], -25)
    return Image.composite(gradient_layer, Image.new("RGBA", canvas.size, (0, 0, 0, 0)), mask)


def tracked_text(canvas, xy, text, text_font, fill, spacing):
    draw = ImageDraw.Draw(canvas)
    x, y = xy
    for character in text:
        draw.text((x, y), character, font=text_font, fill=fill)
        x += draw.textlength(character, font=text_font) + spacing


def draw_lockup(canvas, x, y, mark_size, word_size, tagline=True):
    mark = make_mark(mark_size)
    canvas.alpha_composite(mark, (x, y))
    text_x = x + mark_size + max(18, mark_size // 5)
    baseline = y + int(mark_size * 0.67)
    word_font = font(word_size)
    draw = ImageDraw.Draw(canvas)
    draw.text((text_x, baseline), "Breach", font=word_font, fill=rgb(INK), anchor="ls")
    width = draw.textlength("Breach", font=word_font)
    canvas.alpha_composite(
        gradient_text_mask(canvas, (text_x + width, baseline), "Verdict", word_font),
    )
    if tagline:
        tag_font = font(max(11, int(word_size * 0.235)), "semi")
        tracked_text(
            canvas,
            (text_x + 2, baseline + int(word_size * 0.28)),
            "VENDOR RISK INTELLIGENCE",
            tag_font,
            rgba(MUTED),
            spacing=max(1, int(word_size * 0.055)),
        )
    return text_x, baseline


def make_banner():
    canvas = glow_background((1600, 480))
    text_x, baseline = draw_lockup(canvas, 92, 80, 154, 92)
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (text_x, 315),
        "HHS breach-history screening for healthcare vendor due diligence.",
        font=font(28, "regular"),
        fill=(214, 225, 244),
    )
    draw.rounded_rectangle((text_x, 374, text_x + 126, 382), radius=4, fill=rgb(CYAN))
    draw.rounded_rectangle((text_x + 134, 374, text_x + 224, 382), radius=4, fill=rgb(VIOLET))
    draw.rounded_rectangle((text_x + 232, 374, text_x + 294, 382), radius=4, fill=rgb(PINK))
    canvas.convert("RGB").save(BRAND / "breachverdict-banner.png", optimize=True)


def make_og():
    canvas = glow_background((1200, 630))
    draw_lockup(canvas, 74, 58, 134, 76)
    draw = ImageDraw.Draw(canvas)
    draw.text((76, 388), "Screen a vendor.", font=font(67), fill=rgb(INK), anchor="ls")
    canvas.alpha_composite(
        gradient_text_mask(canvas, (76, 472), "Before you sign.", font(67))
    )
    draw = ImageDraw.Draw(canvas)
    draw.text(
        (78, 500),
        "Free HHS breach preview. Full evidence, action checklist, and PDF reports.",
        font=font(22, "regular"),
        fill=(201, 214, 236),
    )
    tracked_text(
        canvas,
        (78, 578),
        "FREE PREVIEW  ·  FULL EVIDENCE  ·  PDF REPORT",
        font(16, "semi"),
        rgb(CYAN),
        spacing=1.1,
    )
    draw.text(
        (1118, 578),
        "breachverdict.com",
        font=font(18, "semi"),
        fill=(148, 163, 184),
        anchor="ra",
    )
    canvas.convert("RGB").save(STATIC / "og-image.png", optimize=True)


def make_mark_assets():
    mark = make_mark(1024)
    mark.resize((512, 512), Image.Resampling.LANCZOS).save(
        STATIC / "logo-mark.png", optimize=True
    )
    mark.resize((512, 512), Image.Resampling.LANCZOS).save(
        BRAND / "logo-mark.png", optimize=True
    )

    icon = Image.new("RGBA", (180, 180), (0, 0, 0, 0))
    outer = Image.new("L", (180, 180), 0)
    ImageDraw.Draw(outer).rounded_rectangle((0, 0, 179, 179), radius=40, fill=255)
    icon.alpha_composite(Image.composite(gradient((180, 180)), icon, outer))
    inner = Image.new("L", (180, 180), 0)
    ImageDraw.Draw(inner).rounded_rectangle((3, 3, 176, 176), radius=37, fill=255)
    icon.alpha_composite(Image.composite(Image.new("RGBA", (180, 180), rgb(NIGHT)), icon, inner))
    small = mark.resize((133, 133), Image.Resampling.LANCZOS)
    icon.alpha_composite(small, (23, 21))
    icon.save(STATIC / "apple-touch-icon.png", optimize=True)


def make_lockup_png():
    canvas = Image.new("RGBA", (1200, 310), (0, 0, 0, 0))
    draw_lockup(canvas, 28, 36, 170, 100)
    canvas.save(BRAND / "logo-lockup.png", optimize=True)


if __name__ == "__main__":
    make_mark_assets()
    make_banner()
    make_og()
    make_lockup_png()
    print("Generated BreachVerdict brand assets in static/ and docs/brand/.")
