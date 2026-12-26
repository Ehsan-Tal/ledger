"""Mass insertion of items from CSV (insert-only). Unknown franchises/series are created through the regular group channel."""
import csv, io
from . import artists, db, groups, services as svc
from .db import to_iso
from .transfer import B, INTS

KNOWN = ["name", "type", "subtype", "franchise", "series", "latest", "started", "finished", "link",
         "active", "potential", "consumable", "measurable", "increment", "cumulative", "total", "year", "artists"]
BOOLS = {"active", "potential", "consumable", "measurable"}
SERIES_WORD = {"video games": "Games"}  # "Title: The Games"

def insert_template():
    out = io.StringIO()
    csv.writer(out).writerow(KNOWN)
    return out.getvalue()

def _val(row, k): return (row.get(k) or "").strip() or None

def series_name_for(franchise, subtype):
    if not subtype: return f"{franchise}: The Main Series"
    return f"{franchise}: The {SERIES_WORD.get(subtype.lower(), subtype)}"

def _find(c, table, name):
    r = c.execute(f"SELECT {table}_id FROM {table} WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    return r and r[0]

def precheck(c, text, default_type):
    hdr = [h.strip().lower() for h in next(csv.reader(io.StringIO(text.lstrip("\ufeff"))), [])]
    if "name" not in hdr: raise ValueError("The CSV needs a 'name' column")
    if default_type and not c.execute("SELECT 1 FROM type WHERE name=?", (default_type.lower(),)).fetchone():
        raise ValueError(f"Unknown type '{default_type}'")
    if "type" not in hdr and not default_type:
        raise ValueError("The CSV has no 'type' column: choose which type these items are")

def _insert(c, row, default_type, line):
    notes, made = [], [0, 0, 0]
    name = _val(row, "name")
    if not name: raise ValueError("Name is required")
    if c.execute("SELECT 1 FROM item WHERE name=? COLLATE NOCASE", (name,)).fetchone(): return None, notes, made
    tname = _val(row, "type"); tid = None
    if tname:
        r = c.execute("SELECT type_id FROM type WHERE name=?", (tname.lower(),)).fetchone(); tid = r and r[0]
        if not tid and default_type: notes.append(f"Line {line}: type '{tname}' not recognised, using '{default_type}'")
    if not tid:
        if not default_type: raise ValueError(f"Unrecognised type '{tname}'" if tname else "No type given")
        tid = c.execute("SELECT type_id FROM type WHERE name=?", (default_type.lower(),)).fetchone()[0]
    sname, sub = _val(row, "subtype"), None
    if sname:
        sub = c.execute("SELECT subtype_id, name FROM subtype WHERE name=? COLLATE NOCASE AND type_id=?", (sname, tid)).fetchone()
        if not sub: raise ValueError(f"Unknown subtype '{sname}' for this type")
    fname, srname = _val(row, "franchise"), _val(row, "series")
    fid = sid = None
    want = srname or (series_name_for(fname, sub[1] if sub else None) if fname else None)
    if fname:
        fid = _find(c, "franchise", fname)
        if not fid:
            fid = groups.create_group(c, "franchise", {"name": fname, "series_name": want})["franchise_id"]
            made[0] += 1; made[1] += 1; notes.append(f"Created franchise '{fname}' with series '{want}'")
    if want:
        sid = _find(c, "series", want)
        if not sid:
            if not fid: raise ValueError("A series needs a franchise")
            sid = groups.create_group(c, "series", {"name": want, "franchise_id": fid})["series_id"]
            made[1] += 1; notes.append(f"Created series '{want}'")
    d = {"name": name, "type_id": tid, "subtype_id": sub[0] if sub else None, "franchise_id": fid, "series_id": sid,
         "link": _val(row, "link"), "active": 0}
    for k in ("latest", "started", "finished"): d[k] = to_iso(_val(row, k))
    if not d["started"]: d["started"] = d["latest"]
    for k in INTS | {"year"}:
        v = _val(row, k)
        try: d[k] = int(v) if v is not None else None
        except ValueError: raise ValueError(f"Bad number '{v}' in {k}")
    for k in BOOLS:
        v = _val(row, k)
        if v is not None:
            if v.lower() not in B: raise ValueError(f"Bad boolean '{v}' in {k}")
            d[k] = B[v.lower()]
    artist_value = row.get("artists") if "artists" in row else None
    artist_ids, created_artists = artists.resolve_names(c, artist_value, create_missing=True)
    made[2] += len(created_artists)
    notes.extend(f"Created Artist '{artist_name}'" for artist_name in created_artists)
    d["artist_ids"] = artist_ids
    return svc.create_item(c, d), notes, made  # created_at / last_modified_at = now

def bulk_insert(c, text, default_type, progress=None, log=None):
    log = log or (lambda m, level=None: None); progress = progress or (lambda a, b: None)
    precheck(c, text, default_type)
    rd = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    rd.fieldnames = [(h or "").strip().lower() for h in rd.fieldnames]
    unknown = [h for h in rd.fieldnames if h and h not in KNOWN and h != "item_id"]
    if unknown: log("Dropped columns: " + ", ".join(unknown))
    if "item_id" in rd.fieldnames: log("Column item_id ignored: mass insertion always creates new items")
    rows = list(rd); total = len(rows) + 1
    res = {"inserted": 0, "updated": 0, "skipped": 0, "failed": [], "dropped": [], "dropped_columns": unknown,
           "franchises_created": 0, "series_created": 0}
    res["artists_created"] = 0
    for line, row in enumerate(rows, start=2):
        extra = row.pop(None, None)
        if extra is not None:
            row = {k: v for k, v in row.items() if k}
            msg = "More fields than headers; check for a missing comma in the header or an unescaped comma in a value"
            res["failed"].append({"line": line, "error": msg, "row": row})
            log(f"Line {line}: {msg}", "err")
            continue
        row = {k: v for k, v in row.items() if k}
        progress(line - 2, total); c.execute("SAVEPOINT r")
        try:
            item, notes, made = _insert(c, row, default_type, line)
            c.execute("RELEASE r")
        except Exception as e:
            c.execute("ROLLBACK TO r"); c.execute("RELEASE r")
            msg = db.explain(e); res["failed"].append({"line": line, "error": msg, "row": row}); log(f"Line {line}: {msg}", "err")
            continue
        for n in notes: log(n)
        if item is None:
            res["skipped"] += 1; log(f"Line {line}: '{row.get('name')}' already exists, skipped"); continue
        res["inserted"] += 1
        res["franchises_created"] += made[0]; res["series_created"] += made[1]
        res["artists_created"] += made[2]
        res["dropped"] += [{"line": line, "column": h, "value": row[h]} for h in unknown if row.get(h)]
    progress(len(rows), total)
    log(f"Inserted {res['inserted']}, skipped {res['skipped']}, failed {len(res['failed'])}; created {res['franchises_created']} franchises, {res['series_created']} series, {res['artists_created']} Artists")
    return res
