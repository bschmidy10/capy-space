"""Generate Capy Space's app, web, tray and Command Palette artwork with Pillow.

Run from the project root with venv\\Scripts\\python.exe app\\make_icons.py.
The raster assets and inline SVG use the same contours on a 128-unit grid.
"""
from pathlib import Path
from typing import NamedTuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

APP = Path(__file__).resolve().parent
ASSETS = APP / "assets"
WEB = APP / "web"
PALETTE = APP.parent / "cmdpal" / "MyRecallCmdPal" / "Assets"
S = 1024
K = S // 128
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
STATES = ("normal", "paused", "meeting", "starting", "error")
RESAMPLE = Image.Resampling.LANCZOS

MIDNIGHT = "#0A0B12"
FUR = "#F4CC99"
SUN = "#FFE4B9"
FUR_SHADE = "#D59A72"
PEACH = "#E7B081"
CLAY = "#C58B69"
INK = "#422E32"
UMBER = "#895744"
IVORY = "#FFF3DB"
MANDARIN = "#FF8843"
ORANGE_SHADE = "#DC683D"
ORBIT = "#C5B7EF"


def oval(cx, cy, rx, ry):
    # Four cubic arcs keep eye shapes identical in Pillow and SVG.
    kx, ky = round(rx * 0.5523, 2), round(ry * 0.5523, 2)
    return (
        (cx + rx, cy),
        (cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry),
        (cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy),
        (cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry),
        (cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy),
    )


# Paths use a 128-unit grid: a starting point followed by lines or cubic arcs.
NEAR_EAR = (
    (25, 49), (20, 44, 18, 36, 21, 31), (24, 27, 30, 28, 35, 32),
    (39, 35, 40, 39, 40, 44), (33, 50),
)
NEAR_CUP = (
    (28, 43), (25, 41, 23, 36, 25, 34), (28, 32, 32, 35, 35, 40),
    (31, 41), (29, 44),
)
FAR_EAR = (
    (77, 41), (77, 34, 80, 27, 86, 26), (91, 24, 94, 28, 92, 34),
    (91, 38, 89, 41, 86, 44),
)
FAR_CUP = (
    (82, 37), (82, 33, 85, 29, 88, 30), (90, 31, 88, 36, 86, 38),
    (84, 37), (82, 38),
)
HEAD = (
    (12, 84), (12, 67, 18, 51, 32, 41), (41, 34, 53, 32, 64, 32),
    (80, 31, 92, 40, 99, 52), (102, 57, 107, 60, 111, 62),
    (116, 65, 120, 69, 120, 74), (120, 85),
    (120, 90, 117, 94, 113, 97), (107, 107, 84, 114, 59, 114),
    (36, 114, 12, 106, 12, 84),
)
# Face planes follow the upper-left light. Their outside edges meet the ink
# silhouette; the two interior cuts on the muzzle stay open.
BROW_LIGHT = (
    (13, 76), (16, 61, 24, 48, 38, 39), (46, 34, 56, 32, 65, 32),
    (72, 32, 76, 33, 80, 35), (67, 35, 55, 39, 47, 45),
    (34, 52), (25, 58, 18, 69, 13, 76),
)
JAW_SHADE = (
    (12, 82), (18, 94, 32, 99, 45, 99), (57, 99, 67, 95, 76, 89),
    (87, 79), (96, 69, 98, 57, 91, 45), (88, 40),
    (93, 44, 96, 48, 99, 52), (102, 57, 107, 60, 111, 62),
    (116, 65, 120, 69, 120, 74), (120, 85), (120, 90, 117, 94, 113, 97),
    (107, 107, 84, 114, 59, 114), (36, 114, 12, 106, 12, 82),
)
SNOUT = (
    (52, 87), (53, 79, 60, 75, 73, 72), (87, 69, 99, 63, 106, 61),
    (113, 62, 120, 69, 120, 74), (120, 85), (120, 90, 116, 94, 111, 96),
    (106, 98), (100, 99, 96, 98, 92, 96), (86, 102, 80, 104, 72, 104),
    (58, 104, 50, 98, 52, 87),
)
MUZZLE_SHADE = (
    (52, 90), (59, 93, 67, 93, 75, 90), (90, 82), (103, 80),
    (114, 76), (120, 72), (120, 85),
    (120, 90, 116, 94, 111, 96), (106, 98), (100, 99, 96, 98, 92, 96),
    (86, 102, 80, 104, 72, 104), (60, 104, 51, 98, 52, 90),
)
MUZZLE_FOLD = (
    (52, 89), (51, 83, 56, 77, 63, 75), (59, 78),
    (55, 81, 54, 85, 52, 89),
)
NEAR_EYE = (
    (35.6, 66), (35.1, 61, 38.3, 56.8, 42.7, 56.8), (46.9, 56.8, 50.3, 60, 50.5, 64.4),
    (50.8, 69.8, 47.8, 73.2, 43.7, 73.2), (39.8, 73.2, 36.1, 70.3, 35.6, 66),
)
FAR_EYE = (
    (78, 56.5), (77.8, 52.1, 80.2, 48.8, 83.7, 48.8), (87.1, 48.8, 89.9, 51.7, 90, 55.9),
    (90.1, 60.1, 87.8, 63, 84.5, 63.1), (81.2, 63.2, 78.2, 60.5, 78, 56.5),
)
LEFT_NOSTRIL = (
    (75, 80), (77, 77, 82, 78, 86, 81), (87, 84),
    (85, 86, 81, 85, 78, 83), (75, 82),
)
RIGHT_NOSTRIL = (
    (102, 76), (102, 73, 107, 69, 112, 69), (112, 72),
    (111, 74, 107, 77, 104, 77),
)
SMILE = (
    (79, 96), (83, 99, 89, 96, 92, 92), (95, 95, 101, 93, 105, 90),
)
CLEFT = ((92, 92), (92, 89))
FRUIT = (
    (46, 23), (46, 17, 50, 13, 56, 14), (60, 15),
    (65, 13, 70, 16, 71, 22), (72, 29, 68, 34, 60, 34),
    (52, 35, 46, 31, 46, 23),
)
FRUIT_SHADE = (
    (48, 29), (53, 31, 62, 28, 66, 24), (68, 22, 69, 19, 69, 18),
    (74, 24, 70, 34, 60, 34), (54, 35, 50, 33, 48, 29),
)
RING_BACK = (
    (38.76, 30.47),
    (38.38, 29.3, 40.17, 27.47, 43.76, 25.39),
    (47.34, 23.31, 52.41, 21.15, 57.86, 19.38),
    (63.31, 17.61, 68.69, 16.38, 72.81, 15.95),
    (76.93, 15.53, 79.46, 15.95, 79.84, 17.13),
)
RING_FRONT = (
    (79.84, 17.13),
    (80.22, 18.3, 78.43, 20.13, 74.84, 22.21),
    (71.26, 24.29, 66.19, 26.45, 60.74, 28.22),
    (55.29, 29.99, 49.91, 31.22, 45.79, 31.65),
    (41.67, 32.07, 39.14, 31.65, 38.76, 30.47),
)


class Shape(NamedTuple):
    contour: tuple
    fill: str | None = None
    stroke: str | None = None
    width: float = 0


def face_layers(compact):
    # Keep fine highlights and the near muzzle fold for the larger illustration.
    outline = 4.6 if compact else 3.6
    if compact:
        near_eye = (Shape(oval(43, 67, 8.5, 8.4), INK),)
        far_eye = (Shape(oval(84, 59, 7.3, 7.4), INK),)
    else:
        near_eye = (Shape(NEAR_EYE, INK), Shape(oval(40.9, 62.3, 1.9, 1.9), IVORY))
        far_eye = (Shape(FAR_EYE, INK), Shape(oval(82.3, 53.6, 1.6, 1.6), IVORY))
    face = [Shape(HEAD, FUR)]
    if not compact:
        face.append(Shape(BROW_LIGHT, SUN))
    face.extend((Shape(JAW_SHADE, FUR_SHADE), Shape(SNOUT, PEACH), Shape(MUZZLE_SHADE, CLAY)))
    if not compact:
        face.append(Shape(MUZZLE_FOLD, UMBER))
    face.append(Shape(HEAD, stroke=INK, width=outline))

    mouth = [Shape(LEFT_NOSTRIL, INK), Shape(RIGHT_NOSTRIL, INK),
             Shape(SMILE, stroke=INK, width=3.6 if compact else 2.15)]
    if not compact:
        mouth.append(Shape(CLEFT, stroke=INK, width=2.15))

    ring_width = 4 if compact else 2.25
    ring = RING_BACK + RING_FRONT[1:]
    # Redraw only the part of the near rim that crosses the fruit. This keeps
    # the ink and lavender continuous through both narrow ends of the ellipse.
    crossing = (RING_FRONT[1][-2:], *RING_FRONT[2:-1])
    planet = [Shape(ring, stroke=INK, width=ring_width + 2),
              Shape(ring, stroke=ORBIT, width=ring_width), Shape(FRUIT, MANDARIN)]
    if not compact:
        planet.append(Shape(FRUIT_SHADE, ORANGE_SHADE))
    planet.extend((Shape(FRUIT, stroke=INK, width=2.4),
                   Shape(crossing, stroke=INK, width=ring_width + 2),
                   Shape(RING_FRONT, stroke=ORBIT, width=ring_width)))
    return (
        ("ears", (Shape(FAR_EAR, FUR_SHADE, INK, outline), Shape(FAR_CUP, UMBER),
                  Shape(NEAR_EAR, FUR, INK, outline), Shape(NEAR_CUP, UMBER))),
        ("", face), ("eyes", near_eye), ("eyes", far_eye), ("", mouth), ("orange", planet),
    )


def blank():
    return Image.new("RGBA", (S, S))


def box(coords):
    return tuple(round(v * K) for v in coords)


def paint(draw, shape):
    contour = shape.contour
    x, y = contour[0]
    points = [box((x, y))]
    for segment in contour[1:]:
        if len(segment) == 2:
            x, y = segment
            points.append(box(segment))
            continue
        ax, ay, bx, by, ex, ey = segment
        for step in range(1, 25):
            t = step / 24
            u = 1 - t
            points.append(box((
                u**3*x + 3*u*u*t*ax + 3*u*t*t*bx + t**3*ex,
                u**3*y + 3*u*u*t*ay + 3*u*t*t*by + t**3*ey,
            )))
        x, y = ex, ey
    if shape.fill:
        draw.polygon(points, fill=shape.fill)
    if shape.stroke:
        if shape.fill and points[-1] != points[0]:
            points.append(points[0])
        width = round(shape.width * K)
        draw.line(points, fill=shape.stroke, width=width, joint="curve")
        # Pillow draws butt caps. Match the round ends and joins of the SVG.
        radius = width / 2
        for x, y in (points[0], points[-1]):
            draw.ellipse((x-radius, y-radius, x+radius, y+radius), fill=shape.stroke)


def mark(bold=False, tile=True):
    im = blank()
    draw = ImageDraw.Draw(im)
    inset = 1 if bold else 3
    if tile:
        draw.rounded_rectangle(box((inset, inset, 128-inset, 128-inset)), 27*K, fill=MIDNIGHT)
    for _, shapes in face_layers(bold):
        for shape in shapes:
            paint(draw, shape)
    return im


def down(im, size):
    return im.resize((size, size), RESAMPLE)


def tray(state, compact):
    if state == "normal":
        return down(compact, 64)

    # Shift the capy up and left to keep its eyes clear of the status badge.
    im = blank()
    base = compact
    if state == "paused":
        base = ImageOps.colorize(compact.convert("L"), "#283047", "#D9DAE5").convert("RGBA")
        base.putalpha(compact.getchannel("A"))
    im.alpha_composite(down(base, 110*K), (0, 0))
    d = ImageDraw.Draw(im)
    if state == "error":
        d.rounded_rectangle(box((65, 66, 127, 127)), 17*K, fill=MIDNIGHT)
        d.rounded_rectangle(box((69, 70, 125, 125)), 13*K, fill="#A72E41")
        d.rounded_rectangle(box((90, 73, 101, 96)), 4*K, fill=IVORY)
        d.ellipse(box((90, 105, 101, 116)), fill=IVORY)
    else:
        fill = {"paused": "#485D66", "meeting": "#B83346", "starting": "#FFBD58"}[state]
        d.ellipse(box((63, 64, 128, 128)), fill=MIDNIGHT)
        d.ellipse(box((68, 69, 125, 125)), fill=fill)
        if state == "paused":
            for x in (80, 100):
                d.rounded_rectangle(box((x, 80, x+11, 111)), K, fill=IVORY)
        elif state == "meeting":
            d.ellipse(box((83, 83, 106, 106)), fill=IVORY)
        else:
            # Clock hands in dark ink stay distinct from the error exclamation.
            d.line([box(p) for p in ((92, 76), (92, 99), (109, 99))],
                   fill=MIDNIGHT, width=8*K, joint="curve")
    return down(im, 64)


def palette_assets(full, compact):
    PALETTE.mkdir(exist_ok=True)
    # Keep the package's existing canvas sizes, including its unqualified
    # aliases, which use the same bitmap dimensions as the scale-200 files.
    logos = {"LockScreenLogo": (48, 48), "SplashScreen": (1240, 600),
             "Square150x150Logo": (300, 300), "Square44x44Logo": (88, 88),
             "StoreLogo": (100, 100), "Wide310x150Logo": (620, 300)}
    for name, (w, h) in logos.items():
        size = h if w == h else round(h*.8)
        canvas = Image.new("RGBA", (w, h))
        canvas.alpha_composite(down(full, size), ((w-size)//2, (h-size)//2))
        for suffix in ("", ".scale-200"):
            dest = PALETTE / f"{name}{suffix}.png"
            canvas.save(dest)
    target = PALETTE / "Square44x44Logo.targetsize-24_altform-unplated.png"
    down(compact, 24).save(target)


def preview(frames, trays):
    sheet = Image.new("RGBA", (828, 651), "#f2efe9")
    d = ImageDraw.Draw(sheet)
    label = ImageFont.load_default(size=15)
    small = ImageFont.load_default(size=13)
    d.text((24, 16), "Capy Space", font=ImageFont.load_default(size=24), fill="#28263b")
    sheet.alpha_composite(frames[256].resize((168, 168), RESAMPLE), (18, 52))
    d.text((212, 55), "Windows icon frames", font=label, fill="#3f4054")
    x = 212
    for n in (128, 96, 64, 48, 40, 32, 24, 20, 16):
        sheet.alpha_composite(frames[n], (x, 144-n//2))
        d.text((x+n//2, 217), str(n), font=small, anchor="ma", fill="#555666")
        x += n+14
    d.rectangle((0, 250, 827, 433), fill="#202136")
    d.text((24, 267), "Tray", font=label, fill="#f2efe9")
    d.text((24, 299), "32 px", font=small, fill="#c1bfd1")
    d.text((24, 339), "16 px", font=small, fill="#c1bfd1")
    d.text((24, 379), "16 px at 3x", font=small, fill="#c1bfd1")
    for col, (state, im) in enumerate(trays.items()):
        cx = 168+col*144
        d.text((cx, 268), state.capitalize(), font=label, anchor="ma", fill="#f2efe9")
        tiny = down(im, 16)
        sheet.alpha_composite(down(im, 32), (cx-16, 292))
        sheet.alpha_composite(tiny, (cx-8, 338))
        sheet.alpha_composite(tiny.resize((48, 48), Image.Resampling.NEAREST), (cx-24, 367))
    d.text((24, 458), "16 px on light", font=small, fill="#555666")
    for col, im in enumerate(trays.values()):
        sheet.alpha_composite(down(im, 16), (160+col*144, 456))
    full_bare, compact_bare = mark(tile=False), mark(bold=True, tile=False)
    for x, bg, ink, name in ((0, "#F8F7FB", "#393342", "Light"),
                             (414, "#101116", "#EFEAF4", "Dark")):
        d.rectangle((x, 501, x+413, 650), fill=bg)
        d.text((x+24, 514), f"{name} surface", font=label, fill=ink)
        sheet.alpha_composite(down(full_bare, 96), (x+16, 540))
        d.text((x+126, 551), "Bare mascot", font=small, fill=ink)
        d.text((x+126, 594), "App icon", font=small, fill=ink)
        for i, n in enumerate((16, 24, 32)):
            cx = x + 246 + 58*i
            d.text((cx, 517), f"{n} px", font=small, anchor="ma", fill=ink)
            sheet.alpha_composite(down(compact_bare, n), (cx-n//2, 561-n//2))
            sheet.alpha_composite(frames[n], (cx-n//2, 604-n//2))
    sheet.convert("RGB").save(ASSETS / "preview.png")


def svg_path(contour, close):
    commands = ["M" + " ".join(f"{v:g}" for v in contour[0])]
    for segment in contour[1:]:
        command = "L" if len(segment) == 2 else "C"
        commands.append(command + " ".join(f"{v:g}" for v in segment))
    return "".join(commands) + ("Z" if close else "")


def svg_face(compact):
    lines = ['<g class="cbody">']
    for name, shapes in face_layers(compact):
        if name:
            lines.append(f'  <g class="{name}">')
        for shape in shapes:
            indent = "    " if name else "  "
            stroke = ""
            if shape.stroke:
                stroke = (f' stroke="{shape.stroke}" stroke-width="{shape.width:g}"'
                          ' stroke-linejoin="round" stroke-linecap="round"')
            path = svg_path(shape.contour, bool(shape.fill))
            lines.append(f'{indent}<path fill="{shape.fill or "none"}"{stroke} d="{path}"/>')
        if name:
            lines.append("  </g>")
    lines.append("</g>")
    return "\n".join(lines)


def sync_web_artwork():
    # Only the marked block belongs to the generator. Preserve the rest of this
    # shared source file byte-for-byte, including the original newline style.
    begin = b"// Capy artwork generated by app/make_icons.py."
    end = b"// End generated Capy artwork."
    target = WEB / "ui.js"
    source = target.read_bytes()
    if source.count(begin) != 1 or source.count(end) != 1:
        raise ValueError("Expected one generated Capy artwork block in ui.js")
    before, block = source.split(begin)
    current, after = block.split(end)
    newline = b"\r\n" if b"\r\n" in current else b"\n"
    lines = ["", "const capyArt = {", f'  midnight: "{MIDNIGHT}",',
             f'  full: `{svg_face(False)}`,', f'  compact: `{svg_face(True)}`,', "};", ""]
    replacement = "\n".join(lines).encode("ascii").replace(b"\n", newline)
    if replacement != current:
        if target.read_bytes() != source:
            raise RuntimeError("ui.js changed during icon generation")
        target.write_bytes(before + begin + replacement + end + after)


def main():
    ASSETS.mkdir(exist_ok=True)
    sync_web_artwork()
    full, compact = mark(), mark(bold=True)
    frames = {n: down(compact if n <= 32 else full, n) for n in ICO_SIZES}
    frames[256].save(ASSETS / "myrecall.ico", sizes=[im.size for im in frames.values()],
                     append_images=[im for n, im in frames.items() if n != 256])
    down(full, 512).save(ASSETS / "icon-512.png")
    down(full, 192).save(WEB / "icon-192.png")
    frames[32].save(WEB / "favicon-32.png")
    trays = {state: tray(state, compact) for state in STATES}
    for state, im in trays.items():
        im.save(ASSETS / f"tray-{state}.png")
    palette_assets(full, compact)
    preview(frames, trays)


if __name__ == "__main__":
    main()
