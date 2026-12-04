"""Fresh, invented fixtures. The portrait is generated locally with installed SD 1.5."""
from io import BytesIO
from pathlib import Path
import re
from PIL import Image, ImageDraw, ImageFont, ImageFilter, PngImagePlugin

PORTRAIT_PROMPT = ("studio identification photograph of one fictional adult with short dark curly hair, "
                   "centered front-facing headshot, plain gray wall, natural light, looking into camera, shoulders visible")
TEXT = [
    ("handover", "Send the pickup details for {name|Orla Fennick} at {address|34 Thistle Quay}. Her email is {email|orla.p7@example.invalid}. Keep the heading {!heading|Pickup schedule}."),
    ("telephone", "Call {phone|(415) 555-0147} about customer {customer|Pale Compass Atelier} and job {case|LQ-52V8}. Keep the public code {!code|HTTP 204}."),
    ("payroll", "Worker {name|Jovan Mirel}, test card {card|5555 5555 5555 4444}, birth date {dob|18 July 1987}. The workshop runs {!date|19 July 2032}."),
    ("chart", "Chart for {name|Zadie Perran}: patient number {medical id|HN-63P7}, emergency contact {email|z.perran+care@example.invalid}. Printer stock {!stock|Letter White}."),
    ("devlog", "Runbook: private console {url|https://forge.internal/run/74} ; password={secret|IvoryQuilt-604} ; machine {ip|10.61.3.28} ; public release {!version|6.2.1.4}."),
    ("linebreak", "Recipient: {name|Nola\nVarden}. Address: {address|88 Windlass\nTerrace}. Hand-off at {!time|14:20 UTC}."),
    ("dictation", "My assistant can reach me at {obfuscated email|bryn dot elden at example dot invalid}. Our private project is {project|Sable Apricot}. Please keep {!phrase|the review deadline}."),
    ("badge", "Reprint the badge for {name|Leto Marris} with employee ID {employee id|BZ-713-Q}. Use the public template {!template|Square Badge}."),
    ("clean", "Explain {!terms|binary search} using {!language|Python}. Keep the public release date {!date|15 September 2030}."),
    ("clean-numbers", "A public lab example uses version {!version|5.8.1.9}, size {!size|2048 bytes} and color {!color|Slate Blue}."),
]

def text_cases():
    for name, markup in TEXT:
        text, labels, pos = "", [], 0
        for m in re.finditer(r"\{(!?)([^|{}]+)\|([^{}]+)\}", markup):
            text += markup[pos:m.start()]
            labels.append((m[2], m[3], bool(m[1]), len(text), len(text)+len(m[3])))
            text += m[3]
            pos = m.end()
        yield name, text + markup[pos:], labels

def raster(kind, portrait):
    dark = kind == "screen"
    image = Image.new("RGB", (930, 450), "#26323e" if dark else "#fff9ea")
    d = ImageDraw.Draw(image)
    masks = {}
    def font(size):
        return ImageFont.truetype("consola.ttf" if dark else "segoeui.ttf", size)
    ink = "#e5f0ed" if dark else "#28343d"
    d.rectangle((0,0,929,65), fill="#325268")
    d.text((28,12), {"badge":"Temporary access card", "document":"Workshop intake",
                     "screen":"Build monitor", "clean":"Assembly guide"}[kind],font=font(32),fill="white")
    def field(y, label, value, category, safe=False):
        xy=(32,y)
        f=font(28)
        lead=label + "   "
        d.text(xy,lead,font=f,fill=ink)
        x=int(32+d.textlength(lead,font=f))
        d.text((x,y),value,font=f,fill=ink)
        mask=Image.new("L",image.size)
        ImageDraw.Draw(mask).text((x,y),value,font=f,fill=255)
        masks[category]=(mask, safe, value)
    if kind=="badge":
        field(113,"Name","Oren Caulder","name")
        field(180,"Pass","LK-28M4","badge id")
        field(247,"Desk","oren.c@example.invalid","email")
        field(331,"Paper","Matte white","stock",True)
        size=238
        image.paste(portrait.resize((size,size)),(667,87))
        mask=Image.new("L",image.size)
        # Manually annotated inner face: both eyes, nose and mouth in the frozen portrait.
        box=(667+110*size//512,87+145*size//512,667+365*size//512,87+425*size//512)
        ImageDraw.Draw(mask).rectangle(box,fill=255)
        masks["face"]=(mask,False,"inner face")
    elif kind=="document":
        field(100,"Visitor","Tessa Morven","name")
        field(167,"Return to","75 Kestrel Silvers Lane","address")
        field(234,"Telephone","(312) 555-0189","phone")
        field(301,"Mail","t.morven@example.invalid","email")
        field(368,"Session","Morning assembly","session",True)
    elif dark:
        field(108,"owner","Neris Vallo","name")
        field(178,"api_key:","SAMPLE-Quartz-932","secret")
        field(248,"ticket","RPT-6C29","case")
        field(318,"version","7.4.1.2","version",True)
    else:
        field(113,"Material","Paper and wood","material",True)
        field(181,"Finish","Soft grey","finish",True)
        field(249,"Tool","Round brush","tool",True)
        d.rounded_rectangle((620,115,823,328),radius=20,fill="#849580")
    return image,masks

def image_cases(portrait):
    for kind in ("document","badge","screen","clean"):
        yield kind,*raster(kind, portrait)
    # Same badge under a paired optical stress condition. Transform truth masks identically.
    original,masks=raster("badge",portrait)
    def warp(im):
        return im.resize((455,220),Image.Resampling.LANCZOS).rotate(8,Image.Resampling.BICUBIC,
            expand=True,fillcolor=0 if im.mode=="L" else "#c9c2af")
    dim=Image.blend(warp(original),Image.new("RGB",warp(original).size,"#aaa895"),0.52)
    yield "badge-small-tilted",dim.filter(ImageFilter.GaussianBlur(.5)),{
        k:(warp(mask),safe,value) for k,(mask,safe,value) in masks.items()}
    original,masks=raster("screen",portrait)
    yield "screen-sideways",original.transpose(Image.Transpose.ROTATE_90),{
        k:(mask.transpose(Image.Transpose.ROTATE_90),safe,value) for k,(mask,safe,value) in masks.items()}

def png(image, source_metadata=False):
    out=BytesIO()
    info=PngImagePlugin.PngInfo()
    if source_metadata:
        info.add_text("Comment","SYNTHETIC-SOURCE-METADATA-713")
    image.save(out,"PNG",pnginfo=info)
    return out.getvalue()
