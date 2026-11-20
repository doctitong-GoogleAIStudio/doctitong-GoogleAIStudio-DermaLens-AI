"""Generates the launcher-icon mipmaps and splash-screen logos from the new "AI Dermatologist" artwork.

Produces the same 20 entries the Emergent build ships:
  mipmap-{mdpi..xxxhdpi}-v4/ic_launcher.webp             48dp   full logo (legacy square icon)
  mipmap-{...}-v4/ic_launcher_round.webp                 48dp   logo at 86%, circle-cropped
  mipmap-{...}-v4/ic_launcher_foreground.webp            108dp  logo at 66dp centred (adaptive icon;
                                                                launchers show the inner 72dp, so the
                                                                wordmark + tagline clear a circular mask)
  drawable-{...}-v4/splashscreen_logo.png                288dp  transparent canvas, logo 200dp wide
                                                                (expo-splash-screen imageWidth: 200)
Returns {aab_entry_name: bytes}; the APK entries are matched by (size, crc) against the AAB.
"""
import io, os
from PIL import Image, ImageDraw

SRC_PNG = r"C:\Users\User\Downloads\AI Dermatologist New Logo.png"
DENSITIES = {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4}
LEGACY_DP, ADAPTIVE_DP, SPLASH_CANVAS_DP, SPLASH_LOGO_DP = 48, 108, 288, 200
FOREGROUND_SCALE = 66 / 108
ROUND_INSET = 0.86

_src = Image.open(SRC_PNG).convert("RGBA")
_bg = _src.getpixel((0, 0))[:3] + (255,)  # the artwork's own near-white margin colour


def _fit(size, scale, bg=_bg):
    canvas = Image.new("RGBA", (size, size), bg)
    inner = max(1, round(size * scale))
    logo = _src.resize((inner, inner), Image.LANCZOS)
    off = (size - inner) // 2
    canvas.alpha_composite(logo, (off, off))
    return canvas


def _circle(im):
    size = im.size[0]; ss = 4
    mask = Image.new("L", (size * ss, size * ss), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * ss - 1, size * ss - 1), fill=255)
    out = im.copy(); out.putalpha(mask.resize((size, size), Image.LANCZOS))
    return out


def _webp(im):
    b = io.BytesIO(); im.save(b, "WEBP", lossless=True, quality=100, method=6); return b.getvalue()


def _png(im):
    b = io.BytesIO(); im.save(b, "PNG", optimize=True); return b.getvalue()


def generate(preview_dir=None):
    out = {}
    for dens, mult in DENSITIES.items():
        legacy, adaptive = int(LEGACY_DP * mult), int(ADAPTIVE_DP * mult)
        out[f"base/res/mipmap-{dens}-v4/ic_launcher.webp"] = _webp(_fit(legacy, 1.0))
        out[f"base/res/mipmap-{dens}-v4/ic_launcher_round.webp"] = _webp(_circle(_fit(legacy, ROUND_INSET)))
        out[f"base/res/mipmap-{dens}-v4/ic_launcher_foreground.webp"] = _webp(_fit(adaptive, FOREGROUND_SCALE))
        canvas = int(SPLASH_CANVAS_DP * mult)
        out[f"base/res/drawable-{dens}-v4/splashscreen_logo.png"] = _png(_fit(canvas, SPLASH_LOGO_DP / SPLASH_CANVAS_DP, (0, 0, 0, 0)))
    if preview_dir:
        os.makedirs(preview_dir, exist_ok=True)
        fg = _fit(432, FOREGROUND_SCALE)
        _circle(fg.crop((72, 72, 360, 360))).save(os.path.join(preview_dir, "preview-adaptive-circle.png"))
        _circle(_fit(192, ROUND_INSET)).save(os.path.join(preview_dir, "preview-round.png"))
        _fit(192, 1.0).save(os.path.join(preview_dir, "preview-legacy.png"))
        _fit(1152, SPLASH_LOGO_DP / SPLASH_CANVAS_DP, (0, 0, 0, 0)).save(os.path.join(preview_dir, "preview-splash.png"))
    return out


if __name__ == "__main__":
    files = generate("icon-preview")
    for k, v in files.items(): print(f"{k:60} {len(v):>8,} bytes")
