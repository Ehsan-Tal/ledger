"""Franchises and Series (collections). They are not items and have no events."""
from .db import uid
ID = {"franchise": "franchise_id", "series": "series_id"}
from . import images

def _decorate(c, kind, r):
    items = [dict(x) for x in c.execute(f"SELECT started, latest, finished, active FROM item WHERE {ID[kind]}=?", (r[ID[kind]],))]
    if items and all(i["finished"] for i in items): r["strip"] = "purple"
    elif any(i["latest"] for i in items): r["strip"] = "green"
    elif kind == "series" and any(not i["active"] for i in items): r["strip"] = "sand"
    else: r["strip"] = None
    s = [i["started"] for i in items if i["started"]]; l = [i["latest"] for i in items if i["latest"]]
    r["started"], r["latest"] = (min(s) if s else None), (max(l) if l else None)
    ci = images.cover_info(c, kind, r); r["cover"], r["cover_full"] = ci["cover"], ci["original"]
    return r

def list_groups(c, kind, view=1, q="", page=1, per=15):
    w, a = ["name LIKE ?"], [f"%{q}%"]
    if view == 1:  # in progress: would be in the green state, i.e. has at least one unfinished item
        w.append(f"EXISTS(SELECT 1 FROM item WHERE {ID[kind]}={kind}.{ID[kind]} AND finished IS NULL)")
    elif kind == "franchise" and view == 2: w.append("finalized=1")
    elif kind == "franchise" and view == 3: w.append("EXISTS(SELECT 1 FROM item WHERE franchise_id=franchise.franchise_id AND active=0 AND finished IS NULL)")
    where = " AND ".join(w)
    total = c.execute(f"SELECT COUNT(*) FROM {kind} WHERE {where}", a).fetchone()[0]
    rows = [dict(r) for r in c.execute(f"SELECT * FROM {kind} WHERE {where} ORDER BY name COLLATE NATSORT LIMIT ? OFFSET ?", a + [per, (page - 1) * per])]
    return {"items": [_decorate(c, kind, r) for r in rows], "total": total, "page": page, "per_page": per}

def get_group(c, kind, gid):
    r = c.execute(f"SELECT * FROM {kind} WHERE {ID[kind]}=?", (gid,)).fetchone()
    if not r: raise ValueError("Not found")
    r = dict(r)
    r["backlinks"] = [dict(x) for x in (c.execute("""SELECT se.series_id, se.name, se.cover_image_id IS NOT NULL AS has_cover, COALESCE(im.thumb_key, im.storage_key) AS cover FROM series se
                   LEFT JOIN image im ON im.image_id=se.cover_image_id WHERE se.franchise_id=? ORDER BY se.name COLLATE NATSORT""", (gid,))
                      if kind == "franchise" else c.execute("""SELECT i.item_id, i.name, i.cover_image_id IS NOT NULL AS has_cover, COALESCE(im.thumb_key, im.storage_key) AS cover FROM series_item si
                   JOIN item i ON i.item_id=si.item_id LEFT JOIN image im ON im.image_id=i.cover_image_id WHERE si.series_id=? ORDER BY si.position""", (gid,)))]
    if kind == "series":
        f = c.execute("SELECT name FROM franchise WHERE franchise_id=?", (r["franchise_id"],)).fetchone()
        r["franchise_name"] = f[0] if f else None
    return r

def create_group(c, kind, d):
    if not (d.get("name") or "").strip(): raise ValueError("Name is required")
    gid = uid()
    if kind == "franchise":
        c.execute("INSERT INTO franchise(franchise_id, name) VALUES(?,?)", (gid, d["name"]))
        c.execute("INSERT INTO series(series_id, name, franchise_id) VALUES(?,?,?)", (uid(), d.get("series_name") or f"{d['name']}: The Main Series", gid))
    else:
        if not d.get("franchise_id"): raise ValueError("A series needs a franchise")
        c.execute("INSERT INTO series(series_id, name, franchise_id) VALUES(?,?,?)", (gid, d["name"], d["franchise_id"]))
    return {ID[kind]: gid}

def update_group(c, kind, gid, d):
    if "name" in d and not (d["name"] or "").strip(): raise ValueError("Name is required")
    allowed = ("name", "finalized") if kind == "franchise" else ("name", "franchise_id")
    for k in allowed:
        if k in d: c.execute(f"UPDATE {kind} SET {k}=? WHERE {ID[kind]}=?", (d[k], gid))
    return get_group(c, kind, gid)

def delete_group(c, kind, gid):
    if kind == "series":
        r = c.execute("SELECT franchise_id FROM series WHERE series_id=?", (gid,)).fetchone()
        if r and c.execute("SELECT COUNT(*) FROM series WHERE franchise_id=?", (r[0],)).fetchone()[0] <= 1:
            raise ValueError("A franchise cannot delete its only series")
    c.execute(f"DELETE FROM {kind} WHERE {ID[kind]}=?", (gid,))
