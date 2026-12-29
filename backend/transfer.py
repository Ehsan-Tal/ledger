"""Import/export: items CSV and full-data zip (SQLite snapshot + images)."""
import csv, io, json, shutil, sqlite3, tempfile, zipfile
from pathlib import Path
from . import artists, db, images, services as svc
from .db import to_iso

COLS = ["item_id", "name", "type", "subtype", "franchise", "series", "latest", "started", "finished", "link",
        "active", "potential", "consumable", "measurable", "increment", "cumulative", "total", "year", "artists", "cover_url"]
INTS, BOOLS = {"increment", "cumulative", "total", "year"}, {"active", "potential", "consumable", "measurable"}
B = {"1": 1, "true": 1, "yes": 1, "0": 0, "false": 0, "no": 0}

def export_types_csv(c):
    """One row per subtype with its type's words; types without subtypes get a row too. Export only."""
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["type", "past_word", "gerundive_word", "subtype", "unit", "subunit"])
    q = """SELECT t.name, t.past_word, t.gerundive_word, s.name, s.unit, s.subunit
           FROM type t LEFT JOIN subtype s ON s.type_id = t.type_id
           UNION ALL SELECT NULL, NULL, NULL, s.name, s.unit, s.subunit FROM subtype s WHERE s.type_id IS NULL
           ORDER BY 1, 4"""
    for r in c.execute(q): w.writerow(["" if v is None else v for v in r])
    return out.getvalue()

def export_csv(c):
    out = io.StringIO(); w = csv.writer(out); w.writerow(COLS)
    q = """SELECT i.*, t.name AS type, s.name AS subtype, f.name AS franchise, se.name AS series, im.source_url AS cover_url
      FROM item i LEFT JOIN type t ON t.type_id=i.type_id LEFT JOIN subtype s ON s.subtype_id=i.subtype_id
      LEFT JOIN franchise f ON f.franchise_id=i.franchise_id LEFT JOIN series se ON se.series_id=i.series_id
      LEFT JOIN image im ON im.image_id=i.cover_image_id ORDER BY i.created_at"""
    for r in c.execute(q):
        row = dict(r)
        row["artists"] = json.dumps(artists.item_artist_data(c, row["item_id"])["direct_artist_names"], ensure_ascii=False)
        w.writerow(["" if row[k] is None else row[k] for k in COLS])
    return out.getvalue()

def _clean(c, row, ex, *, create_missing_artists=False):
    d = {}
    for col in COLS[1:-1]:
        if col not in row or row[col] is None: continue  # absent column: leave the field alone
        v = (row[col] or "").strip() or None
        if col == "type":
            if v:
                r = c.execute("SELECT type_id FROM type WHERE name=?", (v.lower(),)).fetchone()
                if not r: raise ValueError(f"Unknown type '{v}'")
                d["type_id"] = r[0]
        elif col == "subtype":
            tid = d.get("type_id") or (ex or {}).get("type_id")
            r = v and c.execute("SELECT subtype_id FROM subtype WHERE name=? AND type_id IS ?", (v, tid)).fetchone()
            if v and not r: raise ValueError(f"Unknown subtype '{v}'")
            d["subtype_id"] = r[0] if r else None
        elif col in ("franchise", "series"):
            r = v and c.execute(f"SELECT {col}_id FROM {col} WHERE name=?", (v,)).fetchone()
            if v and not r: raise ValueError(f"Unknown {col} '{v}'")
            d[f"{col}_id"] = r[0] if r else None
        elif col in ("latest", "started", "finished"): d[col] = to_iso(v)
        elif col == "artists": d["artist_ids"] = artists.resolve_names(c, v, create_missing=create_missing_artists)[0]
        elif col in INTS: d[col] = int(v) if v is not None else None
        elif col in BOOLS:
            if v is not None:
                if v.lower() not in B: raise ValueError(f"Bad boolean '{v}' in {col}")
                d[col] = B[v.lower()]
        else: d[col] = v
    if not ex and (not d.get("name") or not d.get("type_id")): raise ValueError("New items need a name and a type")
    return d

def import_csv(c, text, progress=None, log=None):
    rd = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    unknown = [h for h in (rd.fieldnames or []) if h and h not in COLS]
    res = {"inserted": 0, "updated": 0, "failed": [], "dropped": [], "dropped_columns": unknown}
    rows = list(rd)
    for line, row in enumerate(rows, start=2):
        row = {k: v for k, v in row.items() if k}
        progress and progress(line - 2, len(rows)); c.execute("SAVEPOINT r")
        try:
            iid = (row.get("item_id") or "").strip(); ex = svc.get_item(c, iid) if iid else None
            d = _clean(c, row, ex)
            if ex: svc.update_item(c, iid, d)
            else: iid = svc.create_item(c, d)["item_id"]
            url = (row.get("cover_url") or "").strip()
            if url:
                cur = c.execute("SELECT im.source_url FROM item i JOIN image im ON im.image_id=i.cover_image_id WHERE i.item_id=?", (iid,)).fetchone()
                if not cur or cur[0] != url:
                    images.set_cover(c, "item", iid, images.fetch(url), url); svc.log_event(c, iid, "Cover updated")
            c.execute("RELEASE r")
            res["updated" if ex else "inserted"] += 1
            res["dropped"] += [{"line": line, "column": h, "value": row[h]} for h in unknown if row.get(h)]
        except Exception as e:
            c.execute("ROLLBACK TO r"); c.execute("RELEASE r")
            msg = db.explain(e); res["failed"].append({"line": line, "error": msg, "row": row}); log and log(f"Line {line}: {msg}", "err")
    log and log(f"Inserted {res['inserted']}, updated {res['updated']}, failed {len(res['failed'])}")
    return res

_ARCHIVE_TABLES = {
    "items": "item", "series": "series", "franchises": "franchise", "artists": "artist",
    "item_artists": "item_artist", "franchise_artists": "franchise_artist",
    "series_artists": "series_artist", "artist_roles": "artist_role", "images": "image",
    "item_events": "item_events", "item_history": "item_history", "types": "type",
    "subtypes": "subtype", "series_items": "series_item", "configuration": "configuration",
    "genres": "genre", "item_genres": "item_genre", "franchise_genres": "franchise_genre",
    "series_genres": "series_genre", "artist_genres": "artist_genre",
}

def _archive_counts(c):
    tables = {row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {
        key: c.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] if table in tables else 0
        for key, table in _ARCHIVE_TABLES.items()
    }

def export_zip(progress=None, on_summary=None):
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as td:
        snap = Path(td) / "ledger.db"
        src, dst = db.connect(), sqlite3.connect(snap); src.backup(dst); dst.close(); src.close()
        counts_db = sqlite3.connect(snap)
        counts = _archive_counts(counts_db); counts_db.close()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "ledger.db")
            files = list(images.IMG_DIR.glob("*"))
            for k, p in enumerate(files):
                z.write(p, f"images/{p.name}"); progress and progress(k + 1, len(files))
            if on_summary:
                counts["image_files"] = sum(p.is_file() for p in files)
                on_summary(counts)
            z.writestr("manifest.json", json.dumps({"app": "ddledger", "exported_at": db.now()}))
    return buf.getvalue()

def import_zip(raw, progress=None):
    try: z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile: raise ValueError("Not a zip file")
    if "ledger.db" not in z.namelist(): raise ValueError("Not a DD Ledger export")
    with tempfile.TemporaryDirectory() as td:
        z.extract("ledger.db", td)
        t = sqlite3.connect(Path(td) / "ledger.db")
        ok = t.execute("PRAGMA integrity_check").fetchone()[0]
        counts = _archive_counts(t); t.close()
        if ok != "ok": raise ValueError("Corrupt database in zip")
        shutil.rmtree(images.IMG_DIR, ignore_errors=True); images.IMG_DIR.mkdir(parents=True)
        names = z.namelist()
        counts["image_files"] = sum(
            n.startswith("images/") and Path(n).name and "/" not in n[7:] for n in names
        )
        for k, n in enumerate(names):  # flat names only: no path traversal
            if n.startswith("images/") and Path(n).name and "/" not in n[7:]:
                (images.IMG_DIR / Path(n).name).write_bytes(z.read(n))
            progress and progress(k + 1, len(names))
        shutil.copy(Path(td) / "ledger.db", db.DB_PATH)
    db.init()  # runs any newer migrations on the imported data
    c = db.connect(); images.repair_thumbs(c); c.commit(); c.close()
    return counts
