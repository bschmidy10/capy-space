"""On-device image text for the unlocked clipboard manager, outside capture and AI indexing."""
import io
import threading
from contextlib import closing

from PIL import Image
import clipprivacy
import clipstore
import privacy_session
import redact

_worker = threading.Lock()


def recognize(png, reader):
    if not png or len(png) > clipstore.MAX_IMAGE_BYTES:
        return ""
    with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
        if max(image.size) > clipstore.MAX_IMAGE_SIDE or image.width * image.height > clipstore.MAX_IMAGE_PIXELS:
            return ""
        image.thumbnail((3000, 3000))
        rgb = image.convert("RGB")
    text = reader(rgb).replace("\0", "").strip()
    if not text or redact.unsafe_copy(text):
        return ""
    return text.encode("utf-16-le")[:clipstore.MAX_TEXT * 2].decode("utf-16-le", "ignore")


def fill(app, allowed, limit=16):
    # Work on one image at a time. No transaction spans inference. Never write back
    # to an item removed while recognition was running, or cross an unlock boundary.
    for _ in range(limit):
        if not allowed():
            break
        with closing(app.db()) as c:
            row = c.execute("""SELECT id,protected,digest FROM clips JOIN clip_payloads USING(id)
                WHERE kind='image' AND image_text IS NULL ORDER BY pinned DESC,ts DESC LIMIT 1""").fetchone()
        if not row or not allowed():
            break
        cid, data, digest = row
        try:
            text = recognize(app.decrypt(data), app.ocr)
        except (Image.UnidentifiedImageError, ValueError, Image.DecompressionBombError):
            text = ""
        with privacy_session.gate, closing(app.db()) as c, clipprivacy.writer(c) as checkpoint:
            c.execute("BEGIN IMMEDIATE")
            if not allowed():
                break
            c.execute("""UPDATE clips SET image_text=?,lookup=lookup || ? WHERE id=? AND digest=?
                         AND kind='image' AND image_text IS NULL""",
                      (text, "\n" + clipstore._fold(text) if text else "", cid, digest))
            if not allowed():
                c.rollback()
                break
            if clipstore.prune(c):
                checkpoint()


def start(app, env, current):
    epoch = privacy_session.stamp(env.state)

    def allowed():
        return (env.cfg.get("clipboard_history", True) and app.clip_images_enabled(env.cfg)
                and privacy_session.permitted(env.state, epoch) and current())

    def work():
        try:
            fill(app, allowed)
        except Exception:
            # An unavailable OCR engine or database can be retried on the next refresh.
            return
        finally:
            _worker.release()

    if allowed() and _worker.acquire(blocking=False):
        threading.Thread(target=work, name="clipboard-image-text", daemon=True).start()
