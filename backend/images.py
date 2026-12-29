"""Image processing: lossless webp original + .thumb.webp, dedupe by checksum, cover inheritance."""
import hashlib, io
from pathlib import Path
import httpx
from PIL import Image, ImageOps
from .db import now, uid

IMG_DIR = Path("data/images")
MAX = (500, 500)
TABLE = {"item": ("item", "item_id", "cover_image_id"), "series": ("series", "series_id", "cover_image_id"),
         "franchise": ("franchise", "franchise_id", "cover_image_id"), "artist": ("artist", "artist_id", "cover_image_id"),
         "subitem": ("subitem", "id", "cover_id")}
IMAGE_TABLES = (("item", "item_id", "Item", "cover_image_id"), ("series", "series_id", "Series", "cover_image_id"),
                ("franchise", "franchise_id", "Franchise", "cover_image_id"), ("artist", "artist_id", "Artist", "cover_image_id"),
                ("subitem", "id", "Subitem", "cover_id"))

def _thumb(im, max_size=MAX):
    """Scaled copy that fits inside MAX with the aspect ratio kept; None if the image already fits (never upscales)."""
    w, h = im.size; k = min(max_size[0] / w, max_size[1] / h, 1)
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

def store(c, raw, source_url=None, thumb_size=MAX):
    sha = hashlib.sha256(raw).hexdigest()
    r = c.execute("SELECT image_id FROM image WHERE checksum=?", (sha,)).fetchone()
    if r:
        iid = r[0]
        if thumb_size != MAX:
            _resize_thumb(c, iid, thumb_size)
        return iid
    try:
        im = Image.open(io.BytesIO(raw)); im.load()
    except Exception:
        raise ValueError("Not a valid image")
    im = ImageOps.exif_transpose(im)  # phone photos: honour EXIF rotation before dropping metadata
    if im.mode not in ("RGB", "RGBA"): im = im.convert("RGBA")
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    iid = uid(); key = f"{iid}.webp"; thumb = None
    im.save(IMG_DIR / key, "WEBP", lossless=True)
    t = _thumb(im, thumb_size)
    if t: thumb = f"{iid}.thumb.webp"; t.save(IMG_DIR / thumb, "WEBP", quality=85)
    c.execute("INSERT INTO image VALUES(?,?,?,?,?,?,?,?,?,?)",
              (iid, key, thumb, "image/webp", im.width, im.height, (IMG_DIR / key).stat().st_size, source_url, sha, now()))
    return iid

def _resize_thumb(c, image_id, size):
    row = c.execute("SELECT storage_key,thumb_key FROM image WHERE image_id=?", (image_id,)).fetchone()
    if not row:
        return
    original = IMG_DIR / row[0]
    if not original.exists():
        raise ValueError("The original image file is missing")
    with Image.open(original) as source:
        source.load()
        thumb = _thumb(source, size)
    key = f"{image_id}.thumb.webp" if thumb else None
    if thumb:
        thumb.save(IMG_DIR / key, "WEBP", quality=85)
    c.execute("UPDATE image SET thumb_key=? WHERE image_id=?", (key, image_id))

def set_cover(c, kind, id_, raw=None, url=None, thumb_size=MAX):
    imid = store(c, raw, url, thumb_size) if raw else None
    t, k, column = TABLE[kind]
    c.execute(f"UPDATE {t} SET {column}=? WHERE {k}=?", (imid, id_))
    if kind == "artist":
        c.execute("UPDATE artist SET last_modified_at=? WHERE artist_id=?", (now(), id_))

def cover_info(c, kind, row):
    """Item -> series -> franchise (series -> franchise; franchise alone). Returns display key + origin."""
    if kind == "subitem":
        imid = row.get("cover_id")
        r = imid and c.execute("SELECT storage_key,thumb_key FROM image WHERE image_id=?", (imid,)).fetchone()
        return {"cover": (r[1] or r[0]) if r else None, "original": r[0] if r else None, "from": "subitem" if r else None}
    chain, fid = [(kind, row.get("cover_image_id"))], None
    if kind == "artist":
        imid = row.get("cover_image_id")
        r = imid and c.execute("SELECT storage_key, thumb_key FROM image WHERE image_id=?", (imid,)).fetchone()
        return {"cover": (r[1] or r[0]) if r else None, "original": r[0] if r else None, "from": "artist" if r else None}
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

def _image_usage(c, image_id):
    used = []
    for table, id_column, label, cover_column in IMAGE_TABLES:
        rows = c.execute(
            f"SELECT {id_column}, name FROM {table} WHERE {cover_column}=? ORDER BY name COLLATE NOCASE",
            (image_id,),
        ).fetchall()
        used.extend({"kind": label, "id": row[0], "name": row[1]} for row in rows)
    return used

def _image_details(c, row):
    return {
        "image_id": row["image_id"],
        "storage_key": row["storage_key"],
        "thumb_key": row["thumb_key"],
        "width": row["width"],
        "height": row["height"],
        "used_by": _image_usage(c, row["image_id"]),
    }

def _image_path(key):
    if not key or Path(key).name != key or key in (".", ".."):
        return None
    return IMG_DIR / key

def scan_maintenance(c):
    """Return file/record cleanup candidates, identifying duplicate decoded image pixels."""
    rows = c.execute("SELECT * FROM image ORDER BY image_id").fetchall()
    referenced_files = {
        key for row in rows for key in (row["storage_key"], row["thumb_key"]) if key
    }
    files = sorted(
        p.name for p in IMG_DIR.iterdir()
        if p.is_file() and p.name not in referenced_files
    ) if IMG_DIR.exists() else []

    unreferenced, missing, duplicate_pixels = [], [], {}
    for row in rows:
        details = _image_details(c, row)
        original = _image_path(row["storage_key"])
        thumb = _image_path(row["thumb_key"])
        original_exists = original is not None and original.is_file()
        thumb_exists = thumb is not None and thumb.is_file()
        if not original_exists and not thumb_exists:
            missing.append(details)
        if not details["used_by"]:
            unreferenced.append(details)
        if original_exists:
            try:
                with Image.open(original) as im:
                    im.load()
                    pixels = im.convert("RGBA")
                    digest = hashlib.sha256(
                        f"{pixels.width}x{pixels.height}:".encode() + pixels.tobytes()
                    ).hexdigest()
                duplicate_pixels.setdefault(digest, []).append(details)
            except (OSError, ValueError):
                continue
    duplicates = [
        {"group_id": key, "images": group}
        for key, group in duplicate_pixels.items() if len(group) > 1
    ]
    return {
        "orphaned_files": files,
        "unreferenced_images": unreferenced,
        "missing_images": missing,
        "duplicates": duplicates,
    }

def delete_maintenance_candidates(c, selection):
    """Revalidate selected candidates and return storage keys to unlink after commit."""
    report = scan_maintenance(c)
    available_orphans = set(report["orphaned_files"])
    orphaned = set(selection.get("orphaned_files", []))
    if not orphaned <= available_orphans:
        raise ValueError("An orphaned file is no longer available for deletion; scan again")

    available_unreferenced = {item["image_id"] for item in report["unreferenced_images"]}
    unreferenced = set(selection.get("unreferenced_images", []))
    if not unreferenced <= available_unreferenced:
        raise ValueError("A selected image is now in use; scan again")

    available_missing = {item["image_id"] for item in report["missing_images"]}
    missing = set(selection.get("missing_images", []))
    if not missing <= available_missing:
        raise ValueError("A selected image record now has an image; scan again")

    replacements = {}
    duplicate_ids = set()
    groups = {group["group_id"]: group["images"] for group in report["duplicates"]}
    for choice in selection.get("duplicates", []):
        image_id, keep_id, group_id = choice["image_id"], choice["keep_image_id"], choice["group_id"]
        group_ids = {image["image_id"] for image in groups.get(group_id, [])}
        if image_id not in group_ids or keep_id not in group_ids or image_id == keep_id:
            raise ValueError("A selected duplicate group has changed; scan again")
        if image_id in replacements:
            raise ValueError("A duplicate image was selected more than once")
        replacements[image_id] = keep_id
        duplicate_ids.add(image_id)

    keepers = set(replacements.values())
    delete_ids = (unreferenced | missing | duplicate_ids) - keepers

    files_to_remove = set(orphaned)
    if delete_ids:
        placeholders = ",".join("?" for _ in delete_ids)
        records = c.execute(
            f"SELECT image_id, storage_key, thumb_key FROM image WHERE image_id IN ({placeholders})",
            tuple(delete_ids),
        ).fetchall()
        if len(records) != len(delete_ids):
            raise ValueError("A selected image record no longer exists; scan again")
        for image_id, keep_id in replacements.items():
            artist_ids = [row[0] for row in c.execute(
                "SELECT artist_id FROM artist WHERE cover_image_id=?", (image_id,)
            )]
            for table, id_column, _, cover_column in IMAGE_TABLES:
                c.execute(f"UPDATE {table} SET {cover_column}=? WHERE {cover_column}=?", (keep_id, image_id))
            if artist_ids:
                c.execute(f"UPDATE artist SET last_modified_at=? WHERE artist_id IN ({','.join('?' for _ in artist_ids)})",
                          (now(), *artist_ids))
        c.execute(f"DELETE FROM image WHERE image_id IN ({placeholders})", tuple(delete_ids))
        files_to_remove.update(key for row in records for key in (row["storage_key"], row["thumb_key"]) if key)

    still_referenced = {
        key for (key,) in c.execute("SELECT storage_key FROM image UNION SELECT thumb_key FROM image WHERE thumb_key IS NOT NULL")
    }
    return sorted(files_to_remove - still_referenced)
