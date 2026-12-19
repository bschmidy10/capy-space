"""Makes the Mac menu-bar icon (app/assets/menubar-template*.png) from the app icon: Capy's head as a one-color
silhouette with the eyes, nose and smile cut out, so macOS can draw it as a template image (black or white to match
the menu bar, dimmed when the bar is inactive). Run it again after the app icon changes:

    python tools/menubar_template.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageFilter

ASSETS = Path(__file__).resolve().parents[1] / "app" / "assets"


def silhouette(source: Image.Image) -> Image.Image:
    """Opaque where the artwork is light (Capy and the planet), clear for the dark tile, outlines and face lines."""
    rgba = source.convert("RGBA")
    gray = rgba.convert("L")
    alpha = rgba.getchannel("A")
    mask = gray.point(lambda v: 255 if v > 92 else 0)
    mask = Image.composite(mask, Image.new("L", mask.size, 0), alpha)
    mask = mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))  # drop specks
    box = mask.getbbox()
    if box is None:
        raise SystemExit("the app icon has no light shape to trace")
    mask = mask.crop(box)
    side = max(mask.size)
    square = Image.new("L", (side, side), 0)
    square.paste(mask, ((side - mask.width) // 2, (side - mask.height) // 2))
    out = Image.new("RGBA", square.size, (0, 0, 0, 0))
    out.putalpha(square)
    return out


def main() -> None:
    shape = silhouette(Image.open(ASSETS / "icon-512.png"))
    for name, size in (("menubar-template.png", 18), ("menubar-template@2x.png", 36)):
        # 1 pt of air on each side, as macOS's own menu-bar extras have.
        inner = size - 2 * (size // 18)
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        image.paste(shape.resize((inner, inner), Image.LANCZOS), ((size - inner) // 2, (size - inner) // 2))
        image.save(ASSETS / name, optimize=True)
        print(ASSETS / name)


if __name__ == "__main__":
    main()
