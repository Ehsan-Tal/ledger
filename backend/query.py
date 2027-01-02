"""View engine: whitelisted fields -> parameterised SQL for nested filters and multi-level sorts."""
import datetime as dt, json
from .db import FMT
from . import genres, images, services as svc

SECTIONS = {"reading", "daily", "doing", "watching", "listening", "tools", "all", "franchises", "series", "artists"}
ITEM_SECTIONS = SECTIONS - {"franchises", "series", "artists"}
ATOMS = {
    "touch", "event", "want", "confetti", "noaction", "google", "link",
    "party", "mo", "confetti_explosions", "confetti_falling",
    "sparkle_cursor", "balloons", "google_artist",
}
ITEM_PROPS = {"cover", "subtype", "franchise", "series", "link", "started", "latest", "finished", "repeat", "progress", "active"}  # card properties (the name is always shown)
COLL_PROPS = {"cover", "started", "latest"}
# Default press actions per section and view (user-toggleable per view). Empty list = nothing happens.
_ev = {1: ["event"], 2: ["noaction"], 3: ["noaction"], 4: ["want"]}
PRESS = {"reading": {1: ["touch", "confetti"], 2: ["noaction"], 3: ["noaction", "confetti"], 4: ["want", "google"]},
         "doing": _ev, "watching": _ev, "listening": _ev, "daily": {n: ["noaction"] for n in (1, 2, 3, 4)},
         "franchises": {1: ["noaction"], 2: ["noaction"], 3: ["google"], 4: ["noaction"]}}
PRESS["series"] = PRESS["franchises"]
# True for the item that comes right after the last active/finished item of its series, if that item hasn't been started at all.
UP_NEXT = """(CASE WHEN EXISTS (
    SELECT 1 FROM series_item me WHERE me.item_id = i.item_id
      AND i.active = 0 AND i.finished IS NULL AND i.latest IS NULL AND i.started IS NULL
      AND me.position = (SELECT MIN(nx.position) FROM series_item nx WHERE nx.series_id = me.series_id AND nx.position > (
            SELECT MAX(e.position) FROM series_item e JOIN item ei ON ei.item_id = e.item_id
            WHERE e.series_id = me.series_id AND (ei.active = 1 OR ei.finished IS NOT NULL)))
  ) THEN 1 ELSE 0 END)"""
FIVE_VIEWS = {"reading", "doing", "watching"}  # the library sections that have a View 5
TWO_VIEWS = {"tools"}  # ...and the one that only has two by default
GROUPABLE_SECTIONS = {"reading", "daily", "doing", "watching", "listening"}
GROUPING_LEVELS = {
    **{section: {"finished", "subtype", "genre"} for section in GROUPABLE_SECTIONS},
    "tools": {"genre"},
    "franchises": {"genre"}, "series": {"genre"}, "artists": {"genre"},
}
DEFAULT_GROUPING_LEVELS = {
    **{section: ["finished", "subtype"] for section in GROUPABLE_SECTIONS},
    "tools": ["genre"],
    "franchises": ["genre"], "series": ["genre"], "artists": ["genre"],
}

FIELDS = {  # key: (sql expression, kind)
 "name": ("i.name", "text"), "link": ("i.link", "text"),
 "type": ("t.name", "select"), "subtype": ("s.name", "select"), "franchise": ("fr.name", "select"), "series": ("se.name", "select"),
 "latest": ("i.latest", "date"), "started": ("i.started", "date"), "finished": ("i.finished", "date"), "reminder": ("i.reminder", "date"), "created_at": ("i.created_at", "date"),
 "year": ("i.year", "year"),
 "artist": ("(SELECT MIN(a.name) FROM effective_item_artist eia JOIN artist a ON a.artist_id=eia.artist_id WHERE eia.item_id=i.item_id)", "artist"),
 "genre": ("i.item_id", "genre"),
 "active": ("i.active", "bool"), "potential": ("i.potential", "bool"), "up_next": (UP_NEXT, "bool"), "consumable": ("i.consumable", "bool"), "measurable": ("i.measurable", "bool"),
 "repeat": ("i.repeat", "int")}
SERIES_FIELDS = {
    "name": ("series.name", "text"), "franchise": ("fr.name", "select"),
    "genre": ("series.series_id", "genre"),
}
FRANCHISE_FIELDS = {
    "name": ("franchise.name", "text"), "genre": ("franchise.franchise_id", "genre"),
}
ARTIST_FIELDS = {
    "name": ("artist.name", "text"), "genre": ("artist.artist_id", "genre"),
}
GENRE_LINKS = {
    "i.item_id": ("effective_item_genre", "item_id"),
    "series.series_id": ("series_genre", "series_id"),
    "franchise.franchise_id": ("franchise_genre", "franchise_id"),
    "artist.artist_id": ("artist_genre", "artist_id"),
}
GENRE_SORT_EXPRESSIONS = {
    "i.item_id": "(SELECT MIN(g.name COLLATE NATSORT) FROM effective_item_genre eig JOIN genre g ON g.genre_id=eig.genre_id WHERE eig.item_id=i.item_id)",
    "series.series_id": "(SELECT MIN(g.name COLLATE NATSORT) FROM series_genre sg JOIN genre g ON g.genre_id=sg.genre_id WHERE sg.series_id=series.series_id)",
    "franchise.franchise_id": "(SELECT MIN(g.name COLLATE NATSORT) FROM franchise_genre fg JOIN genre g ON g.genre_id=fg.genre_id WHERE fg.franchise_id=franchise.franchise_id)",
    "artist.artist_id": "(SELECT MIN(g.name COLLATE NATSORT) FROM artist_genre ag JOIN genre g ON g.genre_id=ag.genre_id WHERE ag.artist_id=artist.artist_id)",
}
KIND_OPS = {"text": ["empty", "not_empty"], "int": ["empty", "not_empty"], "select": ["show", "hide", "empty", "not_empty"],
            "date": ["within", "older", "empty", "not_empty"], "bool": ["is_true", "is_false", "empty", "not_empty"],
            "year": ["is", "range", "outside", "empty", "not_empty"],
            "artist": ["show", "hide", "empty", "not_empty"],
            "genre": ["show", "hide", "empty", "not_empty"]}

def _cutoff(v):
    n, unit, now = int(v.get("n", 0)), v.get("unit", "days"), dt.datetime.now(dt.timezone.utc)
    if unit == "months":
        m = now.month - 1 - n
        d = now.replace(year=now.year + m // 12, month=m % 12 + 1, day=min(now.day, 28))
    elif unit in ("days", "weeks"): d = now - dt.timedelta(days=n * (7 if unit == "weeks" else 1))
    else: raise ValueError(f"Bad unit '{unit}'")
    return d.strftime(FMT)

def build_filter(node, p, depth=0, fields=None):
    if depth > 6: raise ValueError("Filter groups nested too deeply")
    fields = fields or FIELDS
    if "children" in node:
        parts = [x for x in (build_filter(ch, p, depth + 1, fields) for ch in node["children"]) if x]
        return "(" + (" OR " if node.get("op") == "or" else " AND ").join(parts) + ")" if parts else ""
    if node.get("field") not in fields: raise ValueError(f"Unknown field '{node.get('field')}'")
    expr, kind = fields[node["field"]]; op, v = node.get("op"), node.get("value")
    if op not in KIND_OPS[kind]: raise ValueError(f"'{op}' is not valid for {node['field']}")
    if kind == "genre":
        if expr not in GENRE_LINKS: raise ValueError("Genre filtering is not supported for this field")
        table, key = GENRE_LINKS[expr]
        if op == "empty": return f"NOT EXISTS(SELECT 1 FROM {table} eg WHERE eg.{key}={expr})"
        if op == "not_empty": return f"EXISTS(SELECT 1 FROM {table} eg WHERE eg.{key}={expr})"
        if v is not None and (not isinstance(v, list) or any(not isinstance(value, str) for value in v)):
            raise ValueError("Genre filters must be lists of names")
        vals = list(dict.fromkeys(v or []))
        if not vals: return ""
        p.extend(vals)
        match = f"EXISTS(SELECT 1 FROM {table} eg JOIN genre g ON g.genre_id=eg.genre_id WHERE eg.{key}={expr} AND g.name IN ({','.join('?' * len(vals))}))"
        return f"NOT ({match})" if op == "hide" else match
    if kind == "artist":
        if op == "empty": return "NOT EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id)"
        if op == "not_empty": return "EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id)"
        vals = [str(x) for x in (v or [])]
        if not vals: return ""
        p.extend(vals)
        exists = f"EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id AND eia.artist_id IN ({','.join('?' * len(vals))}))"
        return f"NOT ({exists})" if op == "hide" else exists
    if kind == "year":
        if op == "empty": return "i.year IS NULL"
        if op == "not_empty": return "i.year IS NOT NULL"
        try:
            if op == "is":
                p.append(int(v))
                return "i.year=?"
            lower, upper = int(v["from"]), int(v["to"])
        except (TypeError, ValueError, KeyError) as error:
            raise ValueError("Year filters require integer values") from error
        if lower > upper: raise ValueError("Year range lower bound must not exceed upper bound")
        if op == "range":
            p.extend((lower, upper))
            return "i.year BETWEEN ? AND ?"
        p.extend((lower, upper))
        return "(i.year<? OR i.year>?)"
    if op == "empty": return f"({expr} IS NULL OR {expr}='')"
    if op == "not_empty": return f"({expr} IS NOT NULL AND {expr}!='')"
    if op in ("is_true", "is_false"): return f"{expr}={1 if op == 'is_true' else 0}"
    if op in ("show", "hide"):
        vals = [str(x) for x in (v or [])]
        if not vals: return ""
        p += vals; return f"{expr} {'NOT ' if op == 'hide' else ''}IN ({','.join('?' * len(vals))})" if op == "show" else f"({expr} IS NULL OR {expr} NOT IN ({','.join('?' * len(vals))}))"
    p.append(_cutoff(v or {})); return f"{expr} {'>=' if op == 'within' else '<='} ?"

def build_sort(sorts, fields=None, tie_breaker="i.item_id"):
    fields = fields or FIELDS
    out = []
    for s in (sorts or [])[:10]:
        if s.get("field") not in fields: raise ValueError(f"Unknown sort field '{s.get('field')}'")
        expr, kind = fields[s["field"]]
        if kind == "genre": expr = GENRE_SORT_EXPRESSIONS[expr]
        if kind != "bool": out.append(f"({expr} IS NULL) {'DESC' if s.get('nulls') == 'first' else 'ASC'}")
        out.append(f"{expr}{' COLLATE NATSORT' if kind in ('text', 'select', 'artist', 'genre') else ''} {'DESC' if s.get('dir') == 'desc' else 'ASC'}")
    return ", ".join(out + [tie_breaker])

S = lambda f, d, n: {"field": f, "dir": d, "nulls": n}
G = lambda op, *ch: {"op": op, "children": list(ch)}
C = lambda f, o, v=None: {"field": f, "op": o, "value": v}
LIB_SORT = [S("finished", "desc", "first"), S("latest", "desc", "last"), S("franchise", "asc", "last"),
            S("series", "asc", "last"), S("name", "desc", "last"), S("created_at", "desc", "last")]

def default_view(section, n):
    press = PRESS.get(section, {}).get(n, [])
    if section in ("franchises", "series"):
        return {"sorts": [S("name", "asc", "last")], "filter": G("and"), "per_page": 15, "press": press,
                "card": {"strip": True, "props": ["cover", "started", "latest"]},
                "grouping": {"enabled": False, "levels": DEFAULT_GROUPING_LEVELS[section]}}
    if section == "artists":
        return {"sorts": [S("name", "asc", "last")], "filter": G("and"), "per_page": 15, "press": [],
                "card": {"strip": False, "props": []},
                "grouping": {"enabled": False, "levels": DEFAULT_GROUPING_LEVELS[section]}}
    if n == 6: f = C("potential", "is_true")
    elif section == "daily": f = {1: C("subtype", "show", ["Daily Game"]), 2: C("subtype", "show", ["Substack"]), 3: C("subtype", "show", ["Newspaper"])}.get(n)
    elif section == "all": f = None
    elif section == "tools": f = C("active", "is_true") if n == 1 else None  # View 1: active tools, View 2: all
    else: f = {1: G("or", C("active", "is_true"), C("finished", "within", {"n": 2, "unit": "weeks"})), 2: C("finished", "not_empty"),
               4: G("and", C("active", "is_false"), G("or", C("latest", "not_empty"), C("started", "not_empty")), C("finished", "empty"), C("reminder", "empty")),  # lapsed
               5: G("or", C("up_next", "is_true"), C("reminder", "not_empty"),  # next in store
                  G("and", C("active", "is_false"), C("started", "empty"), C("latest", "empty"), C("finished", "empty"), C("reminder", "empty")))}.get(n)
    d = {"sorts": [S("name", "asc", "last")] if section in ("all", "tools") else LIB_SORT, "filter": f or G("and"), "per_page": 15, "press": press,
         "card": ({"strip": False, "props": ["cover", "subtype", "link", "latest", "active"]} if section == "tools"
                  else {"strip": True, "props": ["cover", "link", "latest", "finished"] + (["subtype"] if section == "all" else [])})}
    if section in GROUPING_LEVELS:
        d["grouping"] = {"enabled": False, "levels": DEFAULT_GROUPING_LEVELS[section]}
    return d

def get_view(c, section, n):
    d = default_view(section, n)
    r = c.execute("SELECT value FROM configuration WHERE key=?", (f"view:{section}:{n}",)).fetchone()
    if r: d.update(json.loads(r[0]))
    d["modified"] = bool(r)
    sz = c.execute("SELECT value FROM configuration WHERE key=?", (f"card_size:{section}",)).fetchone()
    d["card_size"] = json.loads(sz[0]) if sz else None  # section-wide override of the card size limit (250 or 1000); None = default
    return d

def put_view(c, section, n, body):
    if "card_size" in body:  # stored once per section, not per view
        v = body["card_size"]
        if v not in (None, 100, 180, 240, 360, 480, 720) or isinstance(v, bool): raise ValueError("Card size must be 100 180 240 360 480 720")
        if v is None: c.execute("DELETE FROM configuration WHERE key=?", (f"card_size:{section}",))
        else: c.execute("INSERT OR REPLACE INTO configuration VALUES(?,?)", (f"card_size:{section}", json.dumps(v)))
    spec = get_view(c, section, n); spec.pop("modified"); spec.pop("card_size", None)
    spec.update({k: body[k] for k in ("sorts", "filter", "per_page", "press", "card") if k in body})
    if "grouping" in body:
        grouping = body["grouping"]
        if section not in GROUPING_LEVELS or not isinstance(grouping, dict) \
                or set(grouping) != {"enabled", "levels"}:
            raise ValueError("Invalid grouping settings")
        levels = grouping["levels"]
        if not isinstance(grouping["enabled"], bool) or not isinstance(levels, list) \
                or not levels or any(not isinstance(level, str) or level not in GROUPING_LEVELS[section] for level in levels) \
                or len(set(levels)) != len(levels):
            raise ValueError("Grouping needs an enabled flag and one or more unique valid levels")
        spec["grouping"] = {"enabled": grouping["enabled"], "levels": levels}
    if len(spec["sorts"]) > 10: raise ValueError("At most 10 sort levels")
    if spec["per_page"] not in (6, 15, 30, 60, 90): raise ValueError("Bad page size")
    if not set(spec["press"]) <= ATOMS: raise ValueError("Unknown press action")
    card = spec["card"]
    if not isinstance(card, dict) or not isinstance(card.get("strip"), bool) or not isinstance(card.get("props"), list) \
            or not set(card["props"]) <= (COLL_PROPS if section in ("franchises", "series") else ITEM_PROPS): raise ValueError("Bad card options")
    fields = {"series": SERIES_FIELDS, "franchises": FRANCHISE_FIELDS, "artists": ARTIST_FIELDS}.get(section, FIELDS)
    build_filter(spec["filter"], [], fields=fields); build_sort(spec["sorts"], fields=fields)
    c.execute("INSERT OR REPLACE INTO configuration VALUES(?,?)", (f"view:{section}:{n}", json.dumps(spec)))
    return get_view(c, section, n)

def reset_view(c, section, n):
    c.execute("DELETE FROM configuration WHERE key=?", (f"view:{section}:{n}",))

def meta(c):
    names = lambda sql: [r[0] for r in c.execute(sql)]
    return {"fields": {k: v[1] for k, v in FIELDS.items()}, "ops": KIND_OPS, "options": {
        "type": names("SELECT name FROM type ORDER BY name COLLATE NATSORT"), "subtype": names("SELECT DISTINCT name FROM subtype ORDER BY name COLLATE NATSORT"),
        "franchise": names("SELECT name FROM franchise ORDER BY name COLLATE NATSORT"), "series": names("SELECT name FROM series ORDER BY name COLLATE NATSORT"),
        "genre": names("SELECT name FROM genre ORDER BY name COLLATE NATSORT")}}

def list_items(c, section=None, view=1, q="", page=1, per_page=15, subtype=None, artists=None, artist_unassigned=False):
    spec, p, where = get_view(c, section or "all", view), [], ["1=1"]
    if section: where.append("t.name=?"); p.append(section)
    if subtype == "__unassigned__": where.append("i.subtype_id IS NULL")
    elif subtype: where.append("i.subtype_id=?"); p.append(subtype)
    artist_ids = list(dict.fromkeys(x for x in (artists or "").split(",") if x))
    if artist_unassigned and artist_ids:
        where.append(
            "(NOT EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id) OR "
            f"EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id AND eia.artist_id IN ({','.join('?' * len(artist_ids))})))"
        )
        p.extend(artist_ids)
    elif artist_unassigned:
        where.append("NOT EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id)")
    elif artist_ids:
        where.append(f"EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id AND eia.artist_id IN ({','.join('?' * len(artist_ids))}))")
        p.extend(artist_ids)
    f = build_filter(spec["filter"], p)
    if f: where.append(f)
    if q: where.append("i.name LIKE ?"); p.append(f"%{q}%")
    base = ("FROM item i LEFT JOIN type t ON t.type_id=i.type_id LEFT JOIN subtype s ON s.subtype_id=i.subtype_id "
            "LEFT JOIN franchise fr ON fr.franchise_id=i.franchise_id LEFT JOIN series se ON se.series_id=i.series_id WHERE " + " AND ".join(where))
    total = c.execute("SELECT COUNT(*) " + base, p).fetchone()[0]
    rows = [dict(r) for r in c.execute("SELECT i.*, s.name AS subtype_name, s.subunit, fr.name AS franchise_name, se.name AS series_name, "
                                       "(SELECT COUNT(*) FROM subitem si WHERE si.item_id=i.item_id) AS list_count, "
                                       "(SELECT COUNT(*) FROM subitem si WHERE si.item_id=i.item_id AND si.latest IS NOT NULL) AS progress_count "
                                       + base + " ORDER BY " + build_sort(spec["sorts"]) + " LIMIT ? OFFSET ?",
                                       p + [per_page, (page - 1) * per_page])]
    settings = svc.strip_settings(c, section or "all")
    from . import artists
    for r in rows:
        r["strip"] = svc.strip_status(r, settings); ci = images.cover_info(c, "item", r); r["cover"], r["cover_full"] = ci["cover"], ci["original"]
        r.update(artists.item_artist_data(c, r["item_id"]))
        r.update(genres.item_genre_data(c, r["item_id"]))
    return {"items": rows, "total": total, "page": page, "per_page": per_page}

def list_wheel_items(c, section, page=1, per_page=90, artists_filter=None, artist_unassigned=False):
    base = ("FROM item i LEFT JOIN type t ON t.type_id=i.type_id LEFT JOIN subtype s ON s.subtype_id=i.subtype_id "
            "LEFT JOIN franchise fr ON fr.franchise_id=i.franchise_id LEFT JOIN series se ON se.series_id=i.series_id "
            "WHERE t.name=?")
    args = [section]
    artist_ids = list(dict.fromkeys(x for x in (artists_filter or "").split(",") if x))
    if artist_unassigned and artist_ids:
            base += (
                " AND (NOT EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id) OR "
                f"EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id AND eia.artist_id IN ({','.join('?' * len(artist_ids))})))"
            )
            args.extend(artist_ids)
    elif artist_unassigned:
            base += " AND NOT EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id)"
    elif artist_ids:
            base += f" AND EXISTS(SELECT 1 FROM effective_item_artist eia WHERE eia.item_id=i.item_id AND eia.artist_id IN ({','.join('?' * len(artist_ids))}))"
            args.extend(artist_ids)
    total = c.execute("SELECT COUNT(*) " + base, args).fetchone()[0]
    rows = [dict(r) for r in c.execute(
        "SELECT i.*, s.name AS subtype_name, s.subunit, fr.name AS franchise_name, se.name AS series_name, "
        "(SELECT COUNT(*) FROM subitem si WHERE si.item_id=i.item_id) AS list_count, "
        "(SELECT COUNT(*) FROM subitem si WHERE si.item_id=i.item_id AND si.latest IS NOT NULL) AS progress_count " + base
        + " ORDER BY i.name COLLATE NATSORT, i.item_id LIMIT ? OFFSET ?",
        (*args, per_page, (page - 1) * per_page))]
    settings = svc.strip_settings(c, section)
    from . import artists
    for r in rows:
        r["strip"] = svc.strip_status(r, settings)
        ci = images.cover_info(c, "item", r)
        r["cover"], r["cover_full"] = ci["cover"], ci["original"]
        r.update(artists.item_artist_data(c, r["item_id"]))
        r.update(genres.item_genre_data(c, r["item_id"]))
    return {"items": rows, "total": total, "page": page, "per_page": per_page}
