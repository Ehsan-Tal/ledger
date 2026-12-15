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
    r["cover"] = images.cover_info(c, kind, r)["cover"]
    return r

def list_groups(c, kind, view=1, q="", page=1, per=15):
    w, a = ["name LIKE ?"], [f"%{q}%"]
    if kind == "franchise":
        if view == 1: w.append("finalized=0")
        elif view == 2: w.append("finalized=1")
        elif view == 3: w.append("EXISTS(SELECT 1 FROM item WHERE franchise_id=franchise.franchise_id AND active=0 AND finished IS NULL)")
    where = " AND ".join(w)
    total = c.execute(f"SELECT COUNT(*) FROM {kind} WHERE {where}", a).fetchone()[0]
    rows = [dict(r) for r in c.execute(f"SELECT * FROM {kind} WHERE {where} ORDER BY name LIMIT ? OFFSET ?", a + [per, (page - 1) * per])]
    return {"items": [_decorate(c, kind, r) for r in rows], "total": total, "page": page, "per_page": per}

def get_group(c, kind, gid):
    r = c.execute(f"SELECT * FROM {kind} WHERE {ID[kind]}=?", (gid,)).fetchone()
    if not r: raise ValueError("Not found")
    r = dict(r)
    r["backlinks"] = [dict(x) for x in (c.execute("SELECT series_id, name FROM series WHERE franchise_id=? ORDER BY name", (gid,))
                      if kind == "franchise" else c.execute("SELECT item_id, name FROM item WHERE series_id=? ORDER BY name", (gid,)))]
    return r

def create_group(c, kind, d):
    if not (d.get("name") or "").strip(): raise ValueError("Name is required")
    gid = uid()
    if kind == "franchise":
        c.execute("INSERT INTO franchise(franchise_id, name) VALUES(?,?)", (gid, d["name"]))
        c.execute("INSERT INTO series(series_id, name, franchise_id) VALUES(?,?,?)", (uid(), f"{d['name']}: The Main Series", gid))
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
