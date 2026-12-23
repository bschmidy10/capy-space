"""File search over the index fileindex.py builds: keyword (FTS5) plus meaning (embeddings), fused by rank.

Moved out of myrecall.py unchanged. myrecall imports these names, so `myrecall.files_search` and the rest still work.
"""
from __future__ import annotations

import io
import logging
import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image

import capydb
from osenv import profile_root

if TYPE_CHECKING:
    from myrecall import Embedder

DATA = profile_root() / "data"
log = logging.getLogger("myrecall")


class FileVectors:
    """Cached matrices of file-chunk embeddings, kept current as the index grows.

    Memory: this is the largest thing the service holds (768 floats per chunk), so it is loaded in batches rather
    than as one list of every blob plus a joined copy, new chunks are appended instead of reloading everything on
    each search while the indexer runs, and release() lets the memory guard drop it (the next search reloads)."""

    WIDTH = 768
    BATCH = 4096

    def __init__(self):
        self.lock = threading.Lock()
        self.release()

    def release(self):
        with self.lock:
            self.sig = None
            self.text = self.image = (np.zeros(0, np.int64), np.zeros((0, self.WIDTH), np.float32))
            self.text_cids = np.zeros(0, np.int64)  # chunk id of each row in self.text (for Ask my files)

    def _rows(self, fc, space, after):
        cur = fc.execute("SELECT file_id, emb, id FROM chunks WHERE space=? AND emb IS NOT NULL AND id>? ORDER BY id",
                         (space, after))
        fids, mats, cids = [], [], []
        width = self.WIDTH * 4
        while True:
            batch = cur.fetchmany(self.BATCH)
            if not batch:
                break
            batch = [r for r in batch if r[1] is not None and len(r[1]) == width]
            if not batch:
                continue
            fids.append(np.fromiter((r[0] for r in batch), np.int64, len(batch)))
            cids.append(np.fromiter((r[2] for r in batch), np.int64, len(batch)))
            mats.append(np.frombuffer(b"".join(r[1] for r in batch), np.float32).reshape(-1, self.WIDTH).copy())
        if not mats:
            return np.zeros(0, np.int64), np.zeros((0, self.WIDTH), np.float32), np.zeros(0, np.int64)
        return np.concatenate(fids), np.concatenate(mats), np.concatenate(cids)

    def get(self, fc):
        count, top = fc.execute("SELECT count(*), max(id) FROM chunks").fetchone()
        sig = (count, top)
        with self.lock:
            if sig == self.sig:
                return self.text, self.image
            after = 0
            if self.sig is not None and self.sig[1] is not None and top is not None and top >= self.sig[1]:
                added = fc.execute("SELECT count(*) FROM chunks WHERE id>?", (self.sig[1],)).fetchone()[0]
                if count - self.sig[0] == added:  # only new chunks since the last load: append them
                    after = self.sig[1]
            for space in ("text", "image"):
                ids, mat, cids = self._rows(fc, space, after)
                if after:
                    old_ids, old_mat = getattr(self, space)
                    ids, mat = np.concatenate([old_ids, ids]), np.concatenate([old_mat, mat])
                    if space == "text":
                        cids = np.concatenate([self.text_cids, cids])
                setattr(self, space, (ids, mat))
                if space == "text":
                    self.text_cids = cids
            self.sig = sig
            return self.text, self.image


FILEVEC = FileVectors()


def files_db():
    return capydb.connect(DATA / "files.db", rows=True, timeout=30, check_same_thread=False)


def _highlight(text: str, q: str) -> str:
    terms = [t for t in re.findall(r"\w{3,}", q.lower())]
    low = text.lower()
    pos = min([low.find(t) for t in terms if low.find(t) >= 0] or [0])
    snip = text[max(0, pos - 60): pos + 220].replace("\n", " ")
    for t in sorted(set(terms), key=len, reverse=True):
        snip = re.sub(rf"(?i)\b({re.escape(t)}\w*)", r"[[\1]]", snip)
    return ("… " if pos > 60 else "") + snip


STOPWORDS = set("""a an the of or and for to in on at with from by my me i is are was were be been it its this that
these those some any all find show search look looking file files document documents about like""".split())


def files_search(embedder: Embedder, q: str, limit=40) -> dict:
    if not (DATA / "files.db").exists():
        return {"files": [], "images": []}
    fc = files_db()
    try:
        terms = [t for t in re.findall(r"\w+", q.lower()) if len(t) >= 2 and t not in STOPWORDS]
        fts_rank: dict[int, int] = {}
        best_chunk: dict[int, int] = {}
        loose: set[int] = set()  # matched only some of the words
        for mode, cap in (("AND", 200), ("OR", 30)):
            if not terms or (mode == "OR" and (len(terms) < 2 or len(fts_rank) >= 5)):
                break
            # all words: allow prefixes (invoice -> invoices); some words: exact only (photo must not hit Photoshop)
            fq = " AND ".join(f'"{t}"*' for t in terms) if mode == "AND" else " OR ".join(f'"{t}"' for t in terms)
            rows = fc.execute("SELECT ch.id, ch.file_id FROM chunks_fts JOIN chunks ch ON ch.id = chunks_fts.rowid "
                              "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 1.0, 3.0) LIMIT ?", (fq, cap)).fetchall()
            for r in rows:
                if r["file_id"] not in fts_rank:
                    fts_rank[r["file_id"]] = len(fts_rank)
                    best_chunk[r["file_id"]] = r["id"]
                    if mode == "OR":
                        loose.add(r["file_id"])
        (tids, tmat), (iids, imat) = FILEVEC.get(fc)
        vec_rank: dict[int, int] = {}
        img_rank: dict[int, int] = {}
        img_score: dict[int, float] = {}
        try:
            qv = embedder.embed([f"search_query: {q}"])[0]
            if len(tids):
                sims = tmat @ qv
                # keep only matches close to the best one; unrelated text still scores ~0.55-0.62 with nomic
                near = np.flatnonzero(sims >= max(0.62, float(sims.max()) - 0.07))
                per_file: dict[int, float] = {}
                for fid, s in zip(tids[near].tolist(), sims[near].tolist()):
                    if s > per_file.get(fid, -1):
                        per_file[fid] = s
                vec_rank = {f: i for i, f in enumerate(sorted(per_file, key=lambda f: -per_file[f])[:60])}
            import imagesearch
            qi = imagesearch.query_vector(q) if len(iids) else None  # the photo model's own words (one shared space)
            if qi is not None:
                isims = imat @ qi
                order = np.argsort(-isims)
                # keep the clear leaders of this query among all photos
                cutoff = float(np.median(isims) + 1.5 * isims.std())
                for i in order[:16]:
                    if isims[i] >= cutoff:
                        img_rank[int(iids[i])] = len(img_rank)
                        img_score[int(iids[i])] = float(isims[i])
        except Exception as e:
            log.warning("file semantic search unavailable: %s", e)
        # a partial keyword hit only counts when the meaning also matches
        fts_rank = {f: r for f, r in fts_rank.items() if f not in loose or f in vec_rank or f in img_rank}
        cand = set(fts_rank) | set(vec_rank) | set(img_rank)
        meta = {r["id"]: r for r in fc.execute(
            f"SELECT id, path, name, kind, size, mtime FROM files WHERE id IN ({','.join(map(str, cand)) or '0'})")}
        scores: dict[int, float] = {}
        for f in cand:
            s = 1 / (60 + fts_rank[f]) if f in fts_rank else 0
            s += 1 / (60 + vec_rank[f]) if f in vec_rank else 0
            if f in img_rank:  # how an image looks counts more than stray words found inside it
                s += 1.5 / (60 + img_rank[f])
            scores[f] = s
        top = sorted((f for f in cand if f in meta), key=lambda f: -scores[f])

        def snippet(fid):
            cid = best_chunk.get(fid)
            row = (fc.execute("SELECT text FROM chunks WHERE id=?", (cid,)).fetchone() if cid else
                   fc.execute("SELECT text FROM chunks WHERE file_id=? AND space='text' ORDER BY idx DESC LIMIT 1", (fid,)).fetchone())
            return _highlight(row["text"], q) if row and row["text"] else ""

        def item(fid, how):
            m = meta[fid]
            return {"id": fid, "name": m["name"], "path": m["path"], "folder": str(Path(m["path"]).parent),
                    "kind": m["kind"], "size": m["size"], "mtime": m["mtime"], "match": how}

        docs, images = [], []
        for f in top:
            if meta[f]["kind"] == "image":
                if len(images) < 16:
                    how = "looks like" if f in img_rank else "text in image"
                    images.append({**item(f, how), "score": round(img_score.get(f, 0), 3)})
            elif len(docs) < limit:
                how = "both" if f in fts_rank and f in vec_rank else ("keyword" if f in fts_rank else "meaning")
                docs.append({**item(f, how), "snippet": snippet(f)})
        return {"files": docs, "images": images}
    finally:
        fc.close()


QUESTION_WORDS = set("""what when where which who whom whose why how does do did can could should would will has have had
say says said tell according please there any much many long need needs my our your their is are was were""".split())
PAGE_MARK = re.compile(r"\[p\. (\d+)\]")


def _page_of(fc, file_id: int, idx: int, text: str) -> int | None:
    """PDF page a chunk starts on: its own first marker, else the last marker in the chunks before it."""
    m = PAGE_MARK.search(text)
    if m and m.start() < 40:
        return int(m.group(1))
    for (t,) in fc.execute("SELECT text FROM chunks WHERE file_id=? AND space='text' AND idx BETWEEN 1 AND ? "
                           "ORDER BY idx DESC LIMIT 40", (file_id, idx - 1)):
        found = PAGE_MARK.findall(t)
        if found:
            return int(found[-1])
    return max(1, int(m.group(1)) - 1) if m else None


def files_passages(embedder: Embedder, q: str, k: int = 8, per_file: int = 3) -> list[dict]:
    """Best-matching passages (not whole files) for a question: keyword (FTS5) + meaning (nomic), fused by rank."""
    if not (DATA / "files.db").exists():
        return []
    try:
        import sim
        k = int(sim.harness().get("budget", {}).get("files_k", k))  # SIM-tunable
    except Exception:
        pass
    fc = files_db()
    try:
        terms = [t for t in re.findall(r"\w+", q.lower()) if len(t) >= 2 and t not in STOPWORDS and t not in QUESTION_WORDS]
        fts: dict[int, int] = {}
        for fq in ((" AND ".join(f'"{t}"*' for t in terms)), (" OR ".join(f'"{t}"' for t in terms))):
            if not terms or len(fts) >= 12:
                break
            for (cid,) in fc.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts, 1.0, 3.0) "
                                     "LIMIT 60", (fq,)):
                fts.setdefault(cid, len(fts))
        vec: dict[int, int] = {}
        sim: dict[int, float] = {}
        (tids, tmat), _ = FILEVEC.get(fc)
        cids = FILEVEC.text_cids
        if len(tids):
            qv = embedder.embed([f"search_query: {q}"])[0]
            sims = tmat @ qv
            top = np.argpartition(-sims, 80)[:80] if len(sims) > 80 else np.arange(len(sims))
            for n, i in enumerate(top[np.argsort(-sims[top], kind="stable")]):
                vec[int(cids[i])] = n
            # The meaning score of each candidate only, keyword hits included: an index can hold 200,000 passages.
            wanted = np.flatnonzero(np.isin(cids, np.fromiter(set(fts) | set(vec), dtype=np.int64)))
            sim = dict(zip(cids[wanted].tolist(), sims[wanted].tolist()))
        cand = set(fts) | set(vec)
        if not cand:
            return []
        score = {c: (1 / (20 + fts[c]) if c in fts else 0) + (1 / (20 + vec[c]) if c in vec else 0) for c in cand}
        rows = {r["id"]: r for r in fc.execute(
            "SELECT ch.id, ch.file_id, ch.idx, ch.text, f.name, f.path, f.kind, f.mtime FROM chunks ch JOIN files f ON f.id = ch.file_id "
            f"WHERE ch.id IN ({','.join(map(str, cand))}) AND ch.space='text'")}
        # relevance floor: unrelated text still scores ~0.55-0.6 with nomic, so keep only passages near the best one;
        # a keyword hit gets more slack, but not when its meaning is far off (a stray "design" in a screenshot)
        best = max((sim.get(c, 0) for c in cand), default=0)
        floor_meaning, floor_keyword = max(0.6, best - 0.08), best - 0.15
        out, used = [], {}
        for c in sorted(cand, key=lambda c: -score[c]):
            r = rows.get(c)
            if not r or (r["idx"] == 0 and len(r["text"]) < 120):  # the name-only stub of a file says nothing
                continue
            s = sim.get(c, 0)
            if s < (floor_keyword if c in fts else floor_meaning):
                continue
            if used.get(r["file_id"], 0) >= per_file:
                continue
            used[r["file_id"]] = used.get(r["file_id"], 0) + 1
            page = _page_of(fc, r["file_id"], r["idx"], r["text"]) if r["kind"] == "pdf" else None
            text = PAGE_MARK.sub(lambda m: f"(page {m.group(1)})", r["text"]).strip()
            if r["idx"] == -2:
                text = text.replace("Image description:", "Picture shows:")
            out.append({"cid": c, "file_id": r["file_id"], "name": r["name"], "path": r["path"], "folder": str(Path(r["path"]).parent),
                        "kind": r["kind"], "mtime": r["mtime"], "page": page, "text": text,
                        "match": "both" if c in fts and c in vec else ("keyword" if c in fts else "meaning"),
                        "similarity": round(sim.get(c, 0), 3)})
            if len(out) >= k:
                break
        return out
    finally:
        fc.close()


def file_context(path: str, limit: int = 14000) -> tuple[str, str | None]:
    """(text, image data URL) for a file the user right-clicked: documents as text (scans OCR'd), images for vision."""
    import base64
    import fileindex
    p = Path(path)
    if not p.is_file():
        raise ValueError("file not found")
    if p.suffix.lower() in fileindex.IMG_EXT:
        with Image.open(p) as im:
            from PIL import ImageOps
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((1280, 1280))
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=88)
        return "", "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    text = PAGE_MARK.sub(lambda m: f"(page {m.group(1)})", fileindex.extract_text(p) or "")
    if len(text) > limit:  # long file: beginning and end, which usually carry the gist and the conclusions
        text = text[: int(limit * 0.75)] + "\n\n[… middle of the document skipped …]\n\n" + text[-int(limit * 0.25):]
    return text, None


def files_similar(embedder: Embedder, path: str, k: int = 12) -> dict:
    """Files most like this one: by look for pictures (image vectors), by meaning for documents (text vectors)."""
    p = Path(path)
    out = {"name": p.name, "path": path, "files": [], "images": []}
    if not (DATA / "files.db").exists():
        return out
    fc = files_db()
    try:
        row = fc.execute("SELECT id, kind FROM files WHERE path=? COLLATE NOCASE", (str(p),)).fetchone()
        (tids, tmat), (iids, imat) = FILEVEC.get(fc)
        me = row["id"] if row else -1
        image = (row["kind"] == "image") if row else p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
        if image and row and len(iids):
            sel = imat[iids == me]
            ids, mat = iids, imat
        else:
            sel = tmat[tids == me] if row and len(tids) else np.zeros((0, 768), np.float32)
            if row:  # skip the name-only stub vector: it would just find files with similar names
                rows = fc.execute("SELECT emb FROM chunks WHERE file_id=? AND space='text' AND idx>0 AND emb IS NOT NULL", (me,)).fetchall()
                if rows:
                    sel = np.frombuffer(b"".join(r[0] for r in rows), np.float32).reshape(-1, 768)
            if not len(sel):  # not indexed (yet): read it now
                import fileindex
                text = (fileindex.extract_text(p) or p.stem)[:3000]
                sel = embedder.embed([f"search_document: {p.stem}: {text}"])
            ids, mat = tids, tmat
        if not len(sel) or not len(ids):
            return out
        q = sel.mean(axis=0)
        q /= (np.linalg.norm(q) or 1)
        sims = mat @ q
        best: dict[int, float] = {}
        for fid, s in zip(ids.tolist(), sims.tolist()):
            if fid != me and s > best.get(fid, -1):
                best[fid] = s
        top = sorted(best, key=lambda f: -best[f])[: k * 2]
        meta = {r["id"]: r for r in fc.execute(
            f"SELECT id, path, name, kind, size, mtime FROM files WHERE id IN ({','.join(map(str, top)) or '0'})")}
        for f in top:
            m = meta.get(f)
            if not m or m["path"].lower() == str(p).lower():
                continue
            item = {"id": f, "name": m["name"], "path": m["path"], "folder": str(Path(m["path"]).parent), "kind": m["kind"],
                    "score": round(best[f], 3)}
            (out["images"] if m["kind"] == "image" else out["files"]).append(item)
        out["files"], out["images"] = out["files"][:k], out["images"][:k]
        return out
    finally:
        fc.close()
