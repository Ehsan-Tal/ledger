"""Image processing: lossless webp original + .thumb.webp, dedupe by checksum, cover inheritance."""
import hashlib, io
from pathlib import Path
import httpx
from PIL import Image, ImageOps
from .db import now, uid

IMG_DIR = Path("data/images")
MAX = (500, 500)
TABLE = {"item": ("item", "item_id"), "series": ("series", "series_id"), "franchise": ("franchise", "franchise_id")}

def _thumb(im):
    """Scaled copy that fits inside MAX with the aspect ratio kept; None if the image already fits (never upscales)."""
    w, h = im.size; k = min(MAX[0] / w, MAX[1] / h, 1)
    return im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS) if k < 1 else None

def repair_thumbs(c):
    """Idempotent: every image larger than MAX gets a thumbnail that fits MAX; missing or oversized ones are rebuilt."""
    for r in c.execute("SELECT image_id, storage_key, thumb_key FROM image").fetchall():
        p = IMG_DIR / r["storage_key"]
        if not p.exists(): continue
        im = Image.open(p); need = im.width > MAX[0] or im.height > MAX[1]
        tp = IMG_DIR / r["thumb_key"] if r["thumb_key"] else None
        if tp and tp.exists():
            if need and max(Image.open(tp).size[0] - MAX[0], Image.open(tp).size[1] - MAX[1]) <= 0: continue
        elif not need: continue
        im.load(); t = _thumb(im); key = f"{r['image_id']}.thumb.webp" if t else None
        if t: t.save(IMG_DIR / key, "WEBP", quality=85)
        c.execute("UPDATE image SET thumb_key=? WHERE image_id=?", (key, r["image_id"]))

def fetch(url):
    r = httpx.get(url, timeout=15, follow_redirects=True, headers={"User-Agent": "ddledger"})
    r.raise_for_status()
    return r.content

def store(c, raw, source_url=None):
    sha = hashlib.sha256(raw).hexdigest()
    r = c.execute("SELECT image_id FROM image WHERE checksum=?", (sha,)).fetchone()
    if r: return r[0]
    try:
        im = Image.open(io.BytesIO(raw)); im.load()
    except Exception:
        raise ValueError("Not a valid image")
    im = ImageOps.exif_transpose(im)  # phone photos: honour EXIF rotation before dropping metadata
    if im.mode not in ("RGB", "RGBA"): im = im.convert("RGBA")
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    iid = uid(); key = f"{iid}.webp"; thumb = None
    im.save(IMG_DIR / key, "WEBP", lossless=True)
    t = _thumb(im)
    if t: thumb = f"{iid}.thumb.webp"; t.save(IMG_DIR / thumb, "WEBP", quality=85)
    c.execute("INSERT INTO image VALUES(?,?,?,?,?,?,?,?,?,?)",
              (iid, key, thumb, "image/webp", im.width, im.height, (IMG_DIR / key).stat().st_size, source_url, sha, now()))
    return iid

def set_cover(c, kind, id_, raw=None, url=None):
    imid = store(c, raw, url) if raw else None
    t, k = TABLE[kind]
    c.execute(f"UPDATE {t} SET cover_image_id=? WHERE {k}=?", (imid, id_))

def cover_info(c, kind, row):
    """Item -> series -> franchise (series -> franchise; franchise alone). Returns display key + origin."""
    chain, fid = [(kind, row.get("cover_image_id"))], None
    if kind == "item":
        s = c.execute("SELECT cover_image_id, franchise_id FROM series WHERE series_id=?", (row["series_id"],)).fetchone() if row["series_id"] else None
        chain.append(("series", s and s[0])); fid = s[1] if s else row["franchise_id"]
    elif kind == "series": fid = row["franchise_id"]
    if kind != "franchise":
        f = c.execute("SELECT cover_image_id FROM franchise WHERE franchise_id=?", (fid,)).fetchone() if fid else None
        chain.append(("franchise", f and f[0]))
    for src, imid in chain:
        r = imid and c.execute("SELECT storage_key, thumb_key FROM image WHERE image_id=?", (imid,)).fetchone()
        if r: return {"cover": r[1] or r[0], "original": r[0], "from": src}
    return {"cover": None, "original": None, "from": None}

def pilfer(c, series_id, item_id):
    """Reuse a series item's own cover image as the series' cover."""
    r = c.execute("SELECT cover_image_id, series_id FROM item WHERE item_id=?", (item_id,)).fetchone()
    if not r or r[1] != series_id: raise ValueError("That item does not belong to this series")
    if not r[0]: raise ValueError("That item has no cover of its own")
    c.execute("UPDATE series SET cover_image_id=? WHERE series_id=?", (r[0], series_id))

def pilfer_franchise(c, franchise_id, series_id):
    """Reuse the cover of one of a franchise's series (its own cover, not an inherited one) as the franchise's cover."""
    r = c.execute("SELECT cover_image_id, franchise_id FROM series WHERE series_id=?", (series_id,)).fetchone()
    if not r or r[1] != franchise_id: raise ValueError("That series does not belong to this franchise")
    if not r[0]: raise ValueError("That series has no cover of its own")
    c.execute("UPDATE franchise SET cover_image_id=? WHERE franchise_id=?", (r[0], franchise_id))
