"""View engine: whitelisted fields -> parameterised SQL for nested filters and multi-level sorts."""
import datetime as dt, json
from .db import FMT
from . import images, services as svc

SECTIONS = {"reading", "daily", "doing", "watching", "listening", "tools", "all", "franchises", "series"}
ITEM_SECTIONS = SECTIONS - {"franchises", "series"}
ATOMS = {"touch", "event", "want", "confetti", "noaction", "google", "link"}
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

FIELDS = {  # key: (sql expression, kind)
 "name": ("i.name", "text"), "link": ("i.link", "text"),
 "type": ("t.name", "select"), "subtype": ("s.name", "select"), "franchise": ("fr.name", "select"), "series": ("se.name", "select"),
 "latest": ("i.latest", "date"), "started": ("i.started", "date"), "finished": ("i.finished", "date"), "reminder": ("i.reminder", "date"), "created_at": ("i.created_at", "date"),
 "active": ("i.active", "bool"), "potential": ("i.potential", "bool"), "up_next": (UP_NEXT, "bool"), "consumable": ("i.consumable", "bool"), "measurable": ("i.measurable", "bool"),
 "repeat": ("i.repeat", "int"), "increment": ("i.increment", "int"), "cumulative": ("i.cumulative", "int"), "total": ("i.total", "int")}
KIND_OPS = {"text": ["empty", "not_empty"], "int": ["empty", "not_empty"], "select": ["show", "hide", "empty", "not_empty"],
            "date": ["within", "older", "empty", "not_empty"], "bool": ["is_true", "is_false", "empty", "not_empty"]}

def _cutoff(v):
    n, unit, now = int(v.get("n", 0)), v.get("unit", "days"), dt.datetime.now(dt.timezone.utc)
    if unit == "months":
        m = now.month - 1 - n
        d = now.replace(year=now.year + m // 12, month=m % 12 + 1, day=min(now.day, 28))
    elif unit in ("days", "weeks"): d = now - dt.timedelta(days=n * (7 if unit == "weeks" else 1))
    else: raise ValueError(f"Bad unit '{unit}'")
    return d.strftime(FMT)

def build_filter(node, p, depth=0):
    if depth > 6: raise ValueError("Filter groups nested too deeply")
    if "children" in node:
        parts = [x for x in (build_filter(ch, p, depth + 1) for ch in node["children"]) if x]
        return "(" + (" OR " if node.get("op") == "or" else " AND ").join(parts) + ")" if parts else ""
    if node.get("field") not in FIELDS: raise ValueError(f"Unknown field '{node.get('field')}'")
    expr, kind = FIELDS[node["field"]]; op, v = node.get("op"), node.get("value")
    if op not in KIND_OPS[kind]: raise ValueError(f"'{op}' is not valid for {node['field']}")
    if op == "empty": return f"({expr} IS NULL OR {expr}='')"
    if op == "not_empty": return f"({expr} IS NOT NULL AND {expr}!='')"
    if op in ("is_true", "is_false"): return f"{expr}={1 if op == 'is_true' else 0}"
    if op in ("show", "hide"):
        vals = [str(x) for x in (v or [])]
        if not vals: return ""
        p += vals; return f"{expr} {'NOT ' if op == 'hide' else ''}IN ({','.join('?' * len(vals))})" if op == "show" else f"({expr} IS NULL OR {expr} NOT IN ({','.join('?' * len(vals))}))"
    p.append(_cutoff(v or {})); return f"{expr} {'>=' if op == 'within' else '<='} ?"

def build_sort(sorts):
    out = []
    for s in (sorts or [])[:10]:
        if s.get("field") not in FIELDS: raise ValueError(f"Unknown sort field '{s.get('field')}'")
        expr, kind = FIELDS[s["field"]]
        if kind != "bool": out.append(f"({expr} IS NULL) {'DESC' if s.get('nulls') == 'first' else 'ASC'}")
        out.append(f"{expr}{' COLLATE NATSORT' if kind in ('text', 'select') else ''} {'DESC' if s.get('dir') == 'desc' else 'ASC'}")
    return ", ".join(out + ["i.item_id"])

S = lambda f, d, n: {"field": f, "dir": d, "nulls": n}
G = lambda op, *ch: {"op": op, "children": list(ch)}
C = lambda f, o, v=None: {"field": f, "op": o, "value": v}
LIB_SORT = [S("finished", "desc", "first"), S("latest", "desc", "last"), S("franchise", "asc", "last"),
            S("series", "asc", "last"), S("name", "desc", "last"), S("created_at", "desc", "last")]

def default_view(section, n):
    press = PRESS.get(section, {}).get(n, [])
    if section in ("franchises", "series"): return {"sorts": [], "filter": G("and"), "per_page": 15, "press": press,
                                                    "card": {"strip": True, "props": ["cover", "started", "latest"]}}
    if n == 6: f = C("potential", "is_true")
    elif section == "daily": f = {1: C("subtype", "show", ["Daily Game"]), 2: C("subtype", "show", ["Substack"]), 3: C("subtype", "show", ["Newspaper"])}.get(n)
    elif section == "all": f = None
    elif section == "tools": f = C("active", "is_true") if n == 1 else None  # View 1: active tools, View 2: all
    else: f = {1: G("or", C("active", "is_true"), C("finished", "within", {"n": 2, "unit": "weeks"})), 2: C("finished", "not_empty"),
               4: G("and", C("active", "is_false"), G("or", C("latest", "not_empty"), C("started", "not_empty")), C("finished", "empty"), C("reminder", "empty")),  # lapsed
               5: G("or", C("up_next", "is_true"), C("reminder", "not_empty"),  # next in store
                  G("and", C("active", "is_false"), C("started", "empty"), C("latest", "empty"), C("finished", "empty"), C("reminder", "empty")))}.get(n)
    return {"sorts": [S("name", "asc", "last")] if section in ("all", "tools") else LIB_SORT, "filter": f or G("and"), "per_page": 15, "press": press,
            "card": ({"strip": False, "props": ["cover", "subtype", "link", "latest", "active"]} if section == "tools"
                     else {"strip": True, "props": ["cover", "link", "latest", "finished"] + (["subtype"] if section == "all" else [])})}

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
    if len(spec["sorts"]) > 10: raise ValueError("At most 10 sort levels")
    if spec["per_page"] not in (6, 15, 30, 60, 90): raise ValueError("Bad page size")
    if not set(spec["press"]) <= ATOMS: raise ValueError("Unknown press action")
    card = spec["card"]
    if not isinstance(card, dict) or not isinstance(card.get("strip"), bool) or not isinstance(card.get("props"), list) \
            or not set(card["props"]) <= (COLL_PROPS if section in ("franchises", "series") else ITEM_PROPS): raise ValueError("Bad card options")
    build_filter(spec["filter"], []); build_sort(spec["sorts"])
    c.execute("INSERT OR REPLACE INTO configuration VALUES(?,?)", (f"view:{section}:{n}", json.dumps(spec)))
    return get_view(c, section, n)

def reset_view(c, section, n):
    c.execute("DELETE FROM configuration WHERE key=?", (f"view:{section}:{n}",))

def meta(c):
    names = lambda sql: [r[0] for r in c.execute(sql)]
    return {"fields": {k: v[1] for k, v in FIELDS.items()}, "ops": KIND_OPS, "options": {
        "type": names("SELECT name FROM type ORDER BY name COLLATE NATSORT"), "subtype": names("SELECT DISTINCT name FROM subtype ORDER BY name COLLATE NATSORT"),
        "franchise": names("SELECT name FROM franchise ORDER BY name COLLATE NATSORT"), "series": names("SELECT name FROM series ORDER BY name COLLATE NATSORT")}}

def list_items(c, section=None, view=1, q="", page=1, per_page=15, subtype=None):
    spec, p, where = get_view(c, section or "all", view), [], ["1=1"]
    if section: where.append("t.name=?"); p.append(section)
    if subtype == "__unassigned__": where.append("i.subtype_id IS NULL")
    elif subtype: where.append("i.subtype_id=?"); p.append(subtype)
    f = build_filter(spec["filter"], p)
    if f: where.append(f)
    if q: where.append("i.name LIKE ?"); p.append(f"%{q}%")
    base = ("FROM item i LEFT JOIN type t ON t.type_id=i.type_id LEFT JOIN subtype s ON s.subtype_id=i.subtype_id "
            "LEFT JOIN franchise fr ON fr.franchise_id=i.franchise_id LEFT JOIN series se ON se.series_id=i.series_id WHERE " + " AND ".join(where))
    total = c.execute("SELECT COUNT(*) " + base, p).fetchone()[0]
    rows = [dict(r) for r in c.execute("SELECT i.*, s.name AS subtype_name, fr.name AS franchise_name, se.name AS series_name " + base + " ORDER BY " + build_sort(spec["sorts"]) + " LIMIT ? OFFSET ?",
                                       p + [per_page, (page - 1) * per_page])]
    settings = svc.strip_settings(c, section or "all")
    for r in rows: r["strip"] = svc.strip_status(r, settings); ci = images.cover_info(c, "item", r); r["cover"], r["cover_full"] = ci["cover"], ci["original"]
    return {"items": rows, "total": total, "page": page, "per_page": per_page}
