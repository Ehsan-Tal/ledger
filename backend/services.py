"""Application logic: events, card actions, finish/repeat/reopen, queries."""
import re
from .db import now, uid, to_iso
from . import images

def _fr(c, d):
    if d.get('series_id'):
        r = c.execute('SELECT franchise_id FROM series WHERE series_id=?', (d['series_id'],)).fetchone()
        if r:
            if d.get('franchise_id') and d['franchise_id'] != r[0]: raise ValueError('That series does not belong to the selected franchise')
            d['franchise_id'] = r[0]

def _row(c, sql, *a):
    r = c.execute(sql, a).fetchone()
    return dict(r) if r else None

def log_event(c, item_id, msg):
    t = now()
    c.execute("INSERT INTO item_events VALUES(?,?,?,?,NULL,?)", (uid(), item_id, t, msg, t))

def title(s): return s.title() if s else s

def event_message(c, item, kind="press", **kw):
    t = _row(c, "SELECT * FROM type WHERE type_id=?", item["type_id"]) or {}
    st = _row(c, "SELECT * FROM subtype WHERE subtype_id=?", item["subtype_id"]) or {}
    past, name = t.get("past_word"), item["name"]
    if kind == "press":
        if not past or not name: return "Did it"
        unit = st.get("subunit")
        if not unit or not item.get("increment"): return f"I {past} {name}"
        art = "an" if unit[0].lower() in "aeiou" else "a"
        return f"{past[0].upper() + past[1:]} {art} {unit.lower()} of {name} today"
    if kind == "want": return f"Pined for {name}" if name else "Wanted it"
    if kind == "reopen":
        return f"Starting {name or 'it'} again"
    if kind == "reclose": return f"Un-restarting {name}."
    if kind == "change": return f"{title(kw['field'])}: {kw['old']} -> {kw['new']}"
    return "Did it"

def get_item(c, item_id):
    return _row(c, "SELECT * FROM item WHERE item_id=?", item_id)

def press(c, item_id):
    it = get_item(c, item_id); t = now()
    inc = it["increment"]
    cum = (it["cumulative"] or 0) + inc if inc else it["cumulative"]
    c.execute("UPDATE item SET latest=?, started=COALESCE(started,?), cumulative=?, last_modified_at=? WHERE item_id=?",
              (t, t, cum, t, item_id))
    log_event(c, item_id, event_message(c, it, "press"))
    return get_item(c, item_id)

def next_name(name):
    m = re.search(r"(\d+)\s*$", name or "")
    return name[:m.start(1)] + str(int(m.group(1)) + 1) if m else name

def finish(c, item_id):
    t = now()
    c.execute("UPDATE item SET latest=?, finished=?, active=0, last_modified_at=? WHERE item_id=?", (t, t, t, item_id))
    log_event(c, item_id, "Finished")
    it = get_item(c, item_id)
    return {"item": it, "next_item_id": it["next_item_id"], "suggested_name": next_name(it["name"])}

def create_item(c, d):
    _fr(c, d); t = now(); iid = uid()
    for k in ("latest", "started", "finished", "dated"):
        d[k] = to_iso(d.get(k))
    c.execute("""INSERT INTO item(item_id,name,type_id,subtype_id,franchise_id,series_id,latest,started,finished,
      dated,link,increment,cumulative,total,active,consumable,measurable,created_at,last_modified_at)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
      (iid, d.get("name"), d.get("type_id"), d.get("subtype_id"), d.get("franchise_id"), d.get("series_id"),
       d["latest"], d["started"], d["finished"], d["dated"], d.get("link"), d.get("increment"),
       d.get("cumulative"), d.get("total"), d.get("active", 1), d.get("consumable", 1),
       d.get("measurable", 1), t, t))
    return get_item(c, iid)

EDITABLE = {"name","type_id","subtype_id","franchise_id","series_id","latest","started","finished","link",
            "increment","cumulative","total","active","consumable","measurable","previous_item_id","next_item_id"}
DATES = {"latest","started","finished"}

def update_item(c, item_id, d):
    _fr(c, d); old = get_item(c, item_id); sets, vals = [], []
    if 'franchise_id' in d and 'series_id' not in d and old['series_id'] and d['franchise_id'] != old['franchise_id']: d['series_id'] = None
    for k, v in d.items():
        if k not in EDITABLE: continue
        if k in DATES: v = to_iso(v)
        if old[k] != v:
            sets.append(f"{k}=?"); vals.append(v)
            log_event(c, item_id, event_message(c, old, "change", field=k.replace("_id", "").replace("_", " "),
                                                old=old[k], new=v))
    if sets:
        c.execute(f"UPDATE item SET {','.join(sets)}, last_modified_at=? WHERE item_id=?", (*vals, now(), item_id))
    for k, o in (("next_item_id", "previous_item_id"), ("previous_item_id", "next_item_id")):
        if d.get(k): c.execute(f"UPDATE item SET {o}=? WHERE item_id=?", (item_id, d[k]))
    return get_item(c, item_id)

def continue_item(c, item_id):
    it = get_item(c, item_id)
    keys = ("type_id", "subtype_id", "franchise_id", "series_id", "measurable", "consumable", "total")
    new = create_item(c, {"name": next_name(it["name"]), "active": 1, **{k: it[k] for k in keys}})
    c.execute("UPDATE item SET next_item_id=? WHERE item_id=?", (new["item_id"], item_id))
    c.execute("UPDATE item SET previous_item_id=? WHERE item_id=?", (item_id, new["item_id"]))
    return get_item(c, new["item_id"])

def reopen(c, item_id):
    it = get_item(c, item_id)
    if c.execute("SELECT 1 FROM item_history WHERE item_id=? AND restored_at IS NULL", (item_id,)).fetchone():
        raise ValueError("Already reopened")
    c.execute("INSERT INTO item_history VALUES(?,?,?,?,?,?,NULL)",
              (uid(), item_id, it["latest"], it["started"], it["finished"], now()))
    c.execute("UPDATE item SET latest=NULL, started=NULL, finished=NULL, active=1, repeat=repeat+1, last_modified_at=? WHERE item_id=?", (now(), item_id))
    log_event(c, item_id, event_message(c, it, "reopen", started=it["started"], latest=it["latest"], finished=it["finished"]))
    return get_item(c, item_id)

def reclose(c, item_id):
    it = get_item(c, item_id)
    h = _row(c, "SELECT * FROM item_history WHERE item_id=? AND restored_at IS NULL ORDER BY created_at DESC LIMIT 1", item_id)
    if not h: raise ValueError("Nothing to reclose")
    c.execute("UPDATE item SET latest=?, started=?, finished=?, repeat=MAX(repeat-1,0), last_modified_at=? WHERE item_id=?",
              (h["latest"], h["started"], h["finished"], now(), item_id))
    c.execute("UPDATE item_history SET restored_at=? WHERE item_history_id=?", (now(), h["item_history_id"]))
    log_event(c, item_id, event_message(c, it, "reclose"))
    return get_item(c, item_id)

# ---- queries -------------------------------------------------------------
def _two_weeks():
    import datetime as dt
    from .db import FMT
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=14)).strftime(FMT)

def strip_color(it):
    if it["finished"]: return "purple"
    if it["latest"] and it["latest"] >= _two_weeks(): return "green"
    if it["latest"]: return "yellow"
    if not it["active"]: return "sand"
    return None
