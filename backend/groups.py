"""Franchises and Series (collections). They are not items and have no events."""
from . import genres, query, services as svc
from .db import uid
ID = {"franchise": "franchise_id", "series": "series_id"}
from . import images

def _decorate(c, kind, r):
    items = [dict(x) for x in c.execute(f"SELECT started, latest, finished, active, potential FROM item WHERE {ID[kind]}=?", (r[ID[kind]],))]
    settings = svc.strip_settings(c)
    statuses = {svc.strip_status(item, settings) for item in items}
    r["strip"] = next((status for status in svc.STRIP_STATUS_ORDER if status in statuses), None)
    s = [i["started"] for i in items if i["started"]]; l = [i["latest"] for i in items if i["latest"]]
    r["started"], r["latest"] = (min(s) if s else None), (max(l) if l else None)
    ci = images.cover_info(c, kind, r); r["cover"], r["cover_full"] = ci["cover"], ci["original"]
    r.update(_artist_data(c, kind, r[ID[kind]]))
    r.update(genres.entity_genre_data(c, kind, r[ID[kind]]))
    return r


def _artist_data(c, kind, gid):
    table, key = ("franchise_artist", "franchise_id") if kind == "franchise" else ("series_artist", "series_id")
    direct = [dict(row) for row in c.execute(
        f"""SELECT a.artist_id, a.name FROM {table} ga JOIN artist a ON a.artist_id=ga.artist_id
            WHERE ga.{key}=? ORDER BY a.name COLLATE NOCASE""", (gid,)
    )]
    inherited = []
    if kind == "series":
        inherited = [dict(row) for row in c.execute(
            """SELECT a.artist_id, a.name FROM series se
               JOIN franchise_artist fa ON fa.franchise_id=se.franchise_id
               JOIN artist a ON a.artist_id=fa.artist_id
               WHERE se.series_id=? ORDER BY a.name COLLATE NOCASE""", (gid,)
        )]
    effective = direct
    if kind == "series" and not direct:
        effective = inherited
    return {
        "artist_ids": [row["artist_id"] for row in direct],
        "artist_names": [row["name"] for row in direct],
        "effective_artist_ids": [row["artist_id"] for row in effective],
        "effective_artist_names": [row["name"] for row in effective],
        "inherited_artist_ids": [row["artist_id"] for row in inherited],
        "inherited_artist_names": [row["name"] for row in inherited],
        "artist_inherited": kind == "series" and not direct and bool(effective),
    }


def _set_group_artists(c, kind, gid, artist_ids):
    if not isinstance(artist_ids, list) or any(not isinstance(value, str) for value in artist_ids):
        raise ValueError("Artists must be a list of IDs")
    ids = list(dict.fromkeys(artist_ids))
    if ids:
        found = {
            row[0] for row in c.execute(
                f"SELECT artist_id FROM artist WHERE artist_id IN ({','.join('?' for _ in ids)})",
                ids,
            )
        }
        if found != set(ids):
            raise ValueError("One or more selected Artists no longer exist")
    table, key = ("franchise_artist", "franchise_id") if kind == "franchise" else ("series_artist", "series_id")
    c.execute(f"DELETE FROM {table} WHERE {key}=?", (gid,))
    c.executemany(
        f"INSERT INTO {table}({key},artist_id) VALUES(?,?)",
        [(gid, artist_id) for artist_id in ids],
    )

def list_groups(c, kind, view=1, q="", page=1, per=15):
    w, a = [f"{kind}.name LIKE ?"], [f"%{q}%"]
    if kind == "series" and view == 1:
        w.append("EXISTS(SELECT 1 FROM item WHERE series_id=series.series_id AND finished IS NULL)")
    elif kind == "franchise" and view == 3:
        w.append("EXISTS(SELECT 1 FROM item WHERE franchise_id=franchise.franchise_id AND active=0 AND finished IS NULL)")
    section = "franchises" if kind == "franchise" else "series"
    fields = query.FRANCHISE_FIELDS if kind == "franchise" else query.SERIES_FIELDS
    spec = query.get_view(c, section, view)
    filter_sql = query.build_filter(spec["filter"], a, fields=fields)
    if filter_sql: w.append(filter_sql)
    sorts = spec["sorts"] or [query.S("name", "asc", "last")]
    order = query.build_sort(sorts, fields=fields, tie_breaker=f"{kind}.{ID[kind]}")
    if kind == "series":
        source = "series LEFT JOIN franchise fr ON fr.franchise_id=series.franchise_id"
    else:
        source = kind
    where = " AND ".join(w)
    total = c.execute(f"SELECT COUNT(*) FROM {source} WHERE {where}", a).fetchone()[0]
    rows = [dict(r) for r in c.execute(f"SELECT {kind}.* FROM {source} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", a + [per, (page - 1) * per])]
    return {"items": [_decorate(c, kind, r) for r in rows], "total": total, "page": page, "per_page": per}

def get_group(c, kind, gid):
    r = c.execute(f"SELECT * FROM {kind} WHERE {ID[kind]}=?", (gid,)).fetchone()
    if not r: raise ValueError("Not found")
    r = dict(r)
    r.update(_artist_data(c, kind, gid))
    r.update(genres.entity_genre_data(c, kind, gid))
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
    if "artist_ids" in d:
        _set_group_artists(c, kind, gid, d["artist_ids"])
    if "genre_ids" in d:
        genres.set_entity_genres(c, kind, gid, d["genre_ids"])
    return {ID[kind]: gid}

def update_group(c, kind, gid, d):
    if "name" in d and not (d["name"] or "").strip(): raise ValueError("Name is required")
    allowed = ("name",) if kind == "franchise" else ("name", "franchise_id")
    for k in allowed:
        if k in d: c.execute(f"UPDATE {kind} SET {k}=? WHERE {ID[kind]}=?", (d[k], gid))
    if "artist_ids" in d:
        _set_group_artists(c, kind, gid, d["artist_ids"])
    if "genre_ids" in d:
        genres.set_entity_genres(c, kind, gid, d["genre_ids"])
    return get_group(c, kind, gid)

def delete_group(c, kind, gid):
    if kind == "series":
        r = c.execute("SELECT franchise_id FROM series WHERE series_id=?", (gid,)).fetchone()
        if r and c.execute("SELECT COUNT(*) FROM series WHERE franchise_id=?", (r[0],)).fetchone()[0] <= 1:
            raise ValueError("A franchise cannot delete its only series")
    c.execute(f"DELETE FROM {kind} WHERE {ID[kind]}=?", (gid,))
