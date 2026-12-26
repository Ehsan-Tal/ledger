"""Mass update of items / franchises / series: export a CSV for chosen properties (optionally with cover columns), then re-import it."""
import csv, io, json
from urllib.parse import urlparse
from . import artists, db, groups, images, services as svc, transfer

PROPS = {"item": ["name", "type", "subtype", "franchise", "series", "latest", "started", "finished", "link",
                  "active", "potential", "consumable", "measurable", "increment", "cumulative", "total", "year", "artists"],
         "franchise": ["name", "finalized"], "series": ["name", "franchise"]}
ID = {"item": "item_id", "franchise": "franchise_id", "series": "series_id"}
KIND = {v: k for k, v in ID.items()}
QUERY = {"item": """SELECT i.*, t.name AS type, s.name AS subtype, f.name AS franchise, se.name AS series FROM item i
                    LEFT JOIN type t ON t.type_id=i.type_id LEFT JOIN subtype s ON s.subtype_id=i.subtype_id
                    LEFT JOIN franchise f ON f.franchise_id=i.franchise_id LEFT JOIN series se ON se.series_id=i.series_id ORDER BY i.name COLLATE NATSORT""",
         "franchise": "SELECT f.* FROM franchise f ORDER BY f.name COLLATE NATSORT",
         "series": "SELECT se.*, f.name AS franchise FROM series se LEFT JOIN franchise f ON f.franchise_id=se.franchise_id ORDER BY se.name COLLATE NATSORT"}

def export_update(c, kind, props, covers):
    bad = [p for p in props if p not in PROPS[kind]]
    if bad: raise ValueError(f"Unknown properties: {', '.join(bad)}")
    if covers not in ("none", "all", "missing"): raise ValueError("covers must be none, all or missing")
    if not props and covers == "none": raise ValueError("Choose at least one property or covers")
    out = io.StringIO(); w = csv.writer(out); cv = covers != "none"
    w.writerow([ID[kind]] + props + (["image_url", "image_key"] if cv else []))
    for r in c.execute(QUERY[kind]).fetchall():
        r = dict(r)
        if covers == "missing" and images.cover_info(c, kind, r)["cover"]: continue  # shown cover (own or inherited) counts as "has a cover"
        values = []
        for prop in props:
            if kind == "item" and prop == "artists":
                value = json.dumps(artists.item_artist_data(c, r["item_id"])["direct_artist_names"], ensure_ascii=False)
            else:
                value = r[prop]
            values.append("" if value is None else value)
        w.writerow([r[ID[kind]]] + values + (["", ""] if cv else []))
    return out.getvalue()

def precheck(text, imgs):
    rd = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    hdr = [h.strip().lower() for h in next(rd, [])]
    idc = sorted({h for h in hdr if h in KIND}, key=hdr.index)
    if not idc: raise ValueError("The CSV needs one id column: item_id, franchise_id or series_id. Export it with this service first.")
    if len(idc) > 1: raise ValueError(f"The CSV has more than one id column ({', '.join(idc)}). Keep exactly one of item_id, franchise_id or series_id.")
    if "image_key" in hdr and not imgs:
        i = hdr.index("image_key")
        if any(len(r) > i and r[i].strip() for r in rd):
            raise ValueError("This CSV uses image_key: send the images as a folder (or zipped folder) named new_images.")
    return idc[0]

def _v(row, k): return (row.get(k) or "").strip() or None

def _group_props(c, kind, row):
    d = {}
    if row.get("name") is not None: d["name"] = row["name"].strip()
    if kind == "franchise" and row.get("finalized") is not None:
        v = row["finalized"].strip().lower()
        if v and v not in transfer.B: raise ValueError(f"Bad boolean '{v}' in finalized")
        d["finalized"] = transfer.B.get(v, 0)
    if kind == "series" and row.get("franchise") is not None:
        v = row["franchise"].strip()
        if v:
            r = c.execute("SELECT franchise_id FROM franchise WHERE name=? COLLATE NOCASE", (v,)).fetchone()
            if not r: raise ValueError(f"Unknown franchise '{v}'")
            d["franchise_id"] = r[0]
    return d

def _cover(c, kind, gid, key, url, imgs):
    if key:  # image_key takes precedence over image_url
        raw = imgs.get(key) or next((v for k, v in imgs.items() if k.lower() == key.lower()), None)
        if raw is None: raise ValueError("file not found in new_images")
        src = None  # same process as a device upload
    else:
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.netloc: raise ValueError("not a valid URL")
        raw, src = images.fetch(url), url  # same process as the website's fetch button
    images.set_cover(c, kind, gid, raw, src)
    if kind == "item": svc.log_event(c, gid, "Cover updated")

def run(c, text, imgs, progress=None, log=None):
    log = log or (lambda m, level=None: None); progress = progress or (lambda a, b: None)
    idcol = precheck(text, imgs); kind = KIND[idcol]
    rd = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rd.fieldnames = [(h or "").strip().lower() for h in rd.fieldnames]
    known = set(PROPS[kind]) | {idcol, "image_url", "image_key"}
    unknown = [h for h in rd.fieldnames if h and h not in known]
    if unknown: log("Ignored columns: " + ", ".join(unknown))
    if imgs and "image_key" not in rd.fieldnames: log("Images were sent but the CSV has no image_key column; ignoring them")
    rows = list(rd)
    res = {"inserted": None, "updated": 0, "failed": [], "dropped": [], "dropped_columns": unknown, "covers_ok": 0, "covers_failed": 0}
    for line, row in enumerate(rows, start=2):
        row = {k: v for k, v in row.items() if k}; progress(line - 2, len(rows)); c.execute("SAVEPOINT r")
        gid = _v(row, idcol)
        try:
            if not gid: raise ValueError(f"{idcol} is empty")
            ex = svc.get_item(c, gid) if kind == "item" else groups.get_group(c, kind, gid)
            if not ex: raise ValueError(f"Unknown {idcol} '{gid}'")
            if kind == "item":
                item_row = {k: row[k] for k in PROPS["item"] if k in row}
                if not (item_row.get("artists") or "").strip():
                    item_row.pop("artists", None)
                d = transfer._clean(c, item_row, ex, create_missing_artists=True)
                if d: svc.update_item(c, gid, d)
            else:
                d = _group_props(c, kind, {k: row[k] for k in PROPS[kind] if k in row})
                if d: groups.update_group(c, kind, gid, d)
                if kind == "series" and "franchise_id" in d:
                    item_ids = [r[0] for r in c.execute("SELECT item_id FROM item WHERE series_id=?", (gid,))]
                    for item_id in item_ids:
                        svc.update_item(c, item_id, {"franchise_id": d["franchise_id"]})
            c.execute("RELEASE r"); res["updated"] += 1
        except Exception as e:
            c.execute("ROLLBACK TO r"); c.execute("RELEASE r")
            msg = db.explain(e); res["failed"].append({"line": line, "error": msg, "row": row}); log(f"Line {line}: {msg}", "err"); continue
        key, url = _v(row, "image_key"), _v(row, "image_url")  # blank image cells never remove a cover
        if not (key or url): continue
        label = f"image_key '{key}'" if key else f"image_url '{url}'"
        if key and url: log(f"Line {line}: image_url ignored, image_key takes precedence")
        c.execute("SAVEPOINT cv")
        try:
            _cover(c, kind, gid, key, url, imgs); c.execute("RELEASE cv")
            res["covers_ok"] += 1; log(f"Line {line}: {label} -> cover set", "ok")
        except Exception as e:
            c.execute("ROLLBACK TO cv"); c.execute("RELEASE cv"); res["covers_failed"] += 1
            msg = f"{type(e).__name__}: {e}" if not isinstance(e, ValueError) else str(e)
            res["failed"].append({"line": line, "error": f"Cover: {msg}", "row": row}); log(f"Line {line}: {label}: {msg}", "err")
    progress(len(rows), len(rows))
    log(f"Updated {res['updated']} rows, {len(res['failed'])} failures; covers ok {res['covers_ok']}, failed {res['covers_failed']}")
    return res
