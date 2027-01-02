"""Application logic: events, card actions, finish/repeat/reopen, queries."""
import calendar, datetime as dt, json, re
from .db import FMT, now, uid, to_iso
from . import genres, images, ordering, seriesorder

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
    past, name = t.get("past_word"), item["name"]
    if kind == "press":
        if not past or not name: return "Did it"
        return f"I {past} {name}"
    if kind == "want": return f"Pined for {name}" if name else "Wanted it"
    if kind == "reopen":
        return f"Starting {name or 'it'} again"
    if kind == "reclose": return f"Un-restarting {name}."
    if kind == "change": return f"{title(kw['field'])}: {kw['old']} -> {kw['new']}"
    return "Did it"

def get_item(c, item_id):
    item = _row(c, "SELECT * FROM item WHERE item_id=?", item_id)
    if item:
        from . import artists
        item.update(artists.item_artist_data(c, item_id))
        item.update(genres.item_genre_data(c, item_id))
        counts = c.execute("""SELECT COUNT(*) AS list_count,
            COUNT(latest) AS progress_count FROM subitem WHERE item_id=?""", (item_id,)).fetchone()
        item.update(dict(counts))
        item["subunit"] = c.execute(
            "SELECT subunit FROM subtype WHERE subtype_id=?", (item.get("subtype_id"),)
        ).fetchone()[0] if item.get("subtype_id") else None
    return item

def press(c, item_id):
    it = get_item(c, item_id); t = now()
    c.execute("UPDATE item SET latest=?, started=COALESCE(started,?), last_modified_at=? WHERE item_id=?",
              (t, t, t, item_id))
    log_event(c, item_id, event_message(c, it, "press"))
    subitem_id = None
    if it["measurable"]:
        subitem_id = create_subitem(c, item_id, {"latest": t})["id"]
    elif it["consumable"]:
        row = c.execute("""SELECT id FROM subitem WHERE item_id=? AND latest IS NULL
            ORDER BY position ASC, id ASC LIMIT 1""", (item_id,)).fetchone()
        if row:
            c.execute("UPDATE subitem SET latest=? WHERE id=?", (t, row[0]))
    result = get_item(c, item_id)
    result["subitem_id"] = subitem_id
    return result

def _subitem_dict(c, row):
    item = dict(row)
    cover = c.execute("SELECT storage_key,thumb_key FROM image WHERE image_id=?", (item["cover_id"],)).fetchone() if item["cover_id"] else None
    item["cover"] = (cover[1] or cover[0]) if cover else None
    item["cover_full"] = cover[0] if cover else None
    return item

def get_subitem(c, subitem_id):
    row = c.execute("SELECT * FROM subitem WHERE id=?", (subitem_id,)).fetchone()
    return _subitem_dict(c, row) if row else None

def list_subitems(c, item_id):
    rows = c.execute("SELECT * FROM subitem WHERE item_id=? ORDER BY position DESC, id DESC", (item_id,)).fetchall()
    return [_subitem_dict(c, row) for row in rows]

def _subitem_position(c, item_id):
    return c.execute("SELECT MAX(position) FROM subitem WHERE item_id=?", (item_id,)).fetchone()[0]

def create_subitem(c, item_id, data=None):
    data = data or {}
    if not c.execute("SELECT 1 FROM item WHERE item_id=?", (item_id,)).fetchone():
        raise ValueError("Unknown item")
    position = data.get("position")
    if position in (None, ""):
        position = max(0, _subitem_position(c, item_id) or 0) + 1
    if isinstance(position, bool) or not isinstance(position, int):
        raise ValueError("Position must be an integer")
    name, note, link = data.get("name"), data.get("note"), data.get("link")
    if name is not None and (not isinstance(name, str) or len(name) > 100):
        raise ValueError("Name must be text of 100 characters or fewer")
    if note is not None and (not isinstance(note, str) or len(note) > 280):
        raise ValueError("Note must be text of 280 characters or fewer")
    if link is not None and not isinstance(link, str):
        raise ValueError("Link must be text")
    latest, air_date = to_iso(data.get("latest")), to_iso(data.get("air_date"))
    sid = c.execute("""INSERT INTO subitem(position,name,latest,air_date,note,link,created,item_id)
        VALUES(?,?,?,?,?,?,?,?)""", (position, name, latest, air_date, note, link, now(), item_id)).lastrowid
    return get_subitem(c, sid)

def create_subitems(c, item_id, count, starting_position):
    if not c.execute("SELECT 1 FROM item WHERE item_id=?", (item_id,)).fetchone():
        raise ValueError("Unknown item")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("Count must be a positive integer")
    if isinstance(starting_position, bool) or not isinstance(starting_position, int):
        raise ValueError("Starting position must be an integer")
    if starting_position < 1:
        raise ValueError("Starting position must be positive")
    maximum = _subitem_position(c, item_id)
    if maximum is not None and starting_position <= maximum:
        starting_position = max(0, maximum) + 1
    return [
        create_subitem(c, item_id, {"position": starting_position + offset})
        for offset in range(count)
    ]

def subitem_summary(c, item_id):
    row = c.execute("""SELECT COUNT(*) AS total,
        COUNT(NULLIF(TRIM(name),'')) AS names,
        COUNT(NULLIF(TRIM(note),'')) AS notes,
        COUNT(NULLIF(TRIM(link),'')) AS links,
        COUNT(cover_id) AS covers
        FROM subitem WHERE item_id=?""", (item_id,)).fetchone()
    return dict(row)

def delete_subitems(c, item_id):
    summary = subitem_summary(c, item_id)
    summary["deleted"] = c.execute("DELETE FROM subitem WHERE item_id=?", (item_id,)).rowcount
    return summary

def update_subitem(c, subitem_id, data):
    old = get_subitem(c, subitem_id)
    if not old:
        raise ValueError("Unknown subitem")
    target_item = data.get("item_id", old["item_id"])
    if not c.execute("SELECT 1 FROM item WHERE item_id=?", (target_item,)).fetchone():
        raise ValueError("Unknown item")
    moved = target_item != old["item_id"]
    position = data.get("position", old["position"])
    if position in (None, ""):
        position = max(0, _subitem_position(c, target_item) or 0) + 1 if moved else old["position"]
    if isinstance(position, bool) or not isinstance(position, int):
        raise ValueError("Position must be an integer")
    values = {"position": position, "item_id": target_item}
    for key, maximum in (("name", 100), ("note", 280)):
        if key in data:
            value = data[key]
            if value is not None and (not isinstance(value, str) or len(value) > maximum):
                raise ValueError(f"{key.title()} must be text of {maximum} characters or fewer")
            values[key] = value
    if "link" in data:
        if data["link"] is not None and not isinstance(data["link"], str):
            raise ValueError("Link must be text")
        values["link"] = data["link"]
    if "latest" in data:
        values["latest"] = to_iso(data["latest"])
    if "air_date" in data:
        values["air_date"] = to_iso(data["air_date"])
    c.execute("UPDATE subitem SET position=?,item_id=?,name=?,note=?,link=?,latest=?,air_date=? WHERE id=?",
              (values["position"], values["item_id"], values.get("name", old["name"]),
               values.get("note", old["note"]), values.get("link", old["link"]),
               values.get("latest", old["latest"]), values.get("air_date", old["air_date"]), subitem_id))
    return get_subitem(c, subitem_id)

def delete_subitem(c, subitem_id):
    c.execute("DELETE FROM subitem WHERE id=?", (subitem_id,))

def next_name(name):
    m = re.search(r"(\d+)\s*$", name or "")
    return name[:m.start(1)] + str(int(m.group(1)) + 1) if m else name

def finish(c, item_id):
    t = now()
    c.execute("UPDATE item SET latest=?, finished=?, active=0, last_modified_at=? WHERE item_id=?", (t, t, t, item_id))
    log_event(c, item_id, "Finished")
    it = get_item(c, item_id)
    nv = seriesorder.nav(c, item_id); nxt = nv and nv["next"]
    return {"item": it, "next_item_id": nxt["item_id"] if nxt else None, "suggested_name": next_name(it["name"])}

def create_item(c, d):
    _fr(c, d); t = now(); iid = uid()
    year = d.get("year")
    if year is not None and (isinstance(year, bool) or not isinstance(year, int)):
        raise ValueError("Year must be an integer")
    for k in ("latest", "started", "finished", "dated"):
        d[k] = to_iso(d.get(k))
    active, potential = d.get("active", 1), d.get("potential", 0)
    if active and potential:
        potential = 0
    consumable, measurable = d.get("consumable", 1), d.get("measurable", 0)
    if consumable and measurable:
        raise ValueError("An item cannot be both consumable and measurable")
    c.execute("""INSERT INTO item(item_id,name,type_id,subtype_id,franchise_id,series_id,latest,started,finished,
      dated,link,active,potential,consumable,measurable,created_at,last_modified_at,year)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
      (iid, d.get("name"), d.get("type_id"), d.get("subtype_id"), d.get("franchise_id"), d.get("series_id"),
       d["latest"], d["started"], d["finished"], d["dated"], d.get("link"), active,
       potential, consumable, measurable, t, t, year))
    if "artist_ids" in d or "artist_names_to_create" in d:
        from . import artists
        artist_ids = list(d.get("artist_ids") or [])
        artist_ids.extend(artists.create_names(c, d.get("artist_names_to_create", [])))
        artists.set_item_artists(c, iid, artist_ids)
    if "genre_ids" in d:
        genres.set_entity_genres(c, "item", iid, d["genre_ids"])
    if d.get("series_id"): seriesorder.place(c, iid, d["series_id"])
    return get_item(c, iid)

EDITABLE = {"name","type_id","subtype_id","franchise_id","series_id","latest","started","finished","reminder","link",
            "active","potential","consumable","measurable","year"}
DATES = {"latest","started","finished","reminder"}

def update_item(c, item_id, d):
    _fr(c, d); old = get_item(c, item_id); sets, vals = [], []
    consumable = d.get("consumable", old["consumable"])
    measurable = d.get("measurable", old["measurable"])
    if consumable and measurable:
        raise ValueError("An item cannot be both consumable and measurable")
    active = d.get("active", old["active"])
    potential = d.get("potential", old["potential"])
    if active and potential:
        if "potential" in d and "active" not in d:
            d["active"] = 0
        else:
            d["potential"] = 0
    if 'franchise_id' in d and 'series_id' not in d and old['series_id'] and d['franchise_id'] != old['franchise_id']: d['series_id'] = None
    for k, v in d.items():
        if k not in EDITABLE: continue
        if k == "year" and v is not None and (isinstance(v, bool) or not isinstance(v, int)):
            raise ValueError("Year must be an integer")
        if k in DATES: v = to_iso(v)
        if old[k] != v:
            sets.append(f"{k}=?"); vals.append(v)
            log_event(c, item_id, event_message(c, old, "change", field=k.replace("_id", "").replace("_", " "),
                                                old=old[k], new=v))
    if sets:
        c.execute(f"UPDATE item SET {','.join(sets)}, last_modified_at=? WHERE item_id=?", (*vals, now(), item_id))
    new = get_item(c, item_id); seriesorder.set_series(c, item_id, old["series_id"], new["series_id"])
    if "artist_ids" in d or "artist_names_to_create" in d:
        from . import artists
        artist_ids = list(d.get("artist_ids") or [])
        artist_ids.extend(artists.create_names(c, d.get("artist_names_to_create", [])))
        artists.set_item_artists(c, item_id, artist_ids)
        new = get_item(c, item_id)
    if "genre_ids" in d:
        genres.set_entity_genres(c, "item", item_id, d["genre_ids"])
        new = get_item(c, item_id)
    return new

def continue_item(c, item_id):
    it = get_item(c, item_id)
    keys = ("type_id", "subtype_id", "franchise_id", "series_id", "measurable", "consumable")
    new = create_item(c, {"name": next_name(it["name"]), "active": 1, **{k: it[k] for k in keys}})
    return get_item(c, new["item_id"])

def reopen(c, item_id):
    it = get_item(c, item_id)
    if c.execute("SELECT 1 FROM item_history WHERE item_id=? AND restored_at IS NULL", (item_id,)).fetchone():
        raise ValueError("Already reopened")
    c.execute("INSERT INTO item_history VALUES(?,?,?,?,?,?,NULL)",
              (uid(), item_id, it["latest"], it["started"], it["finished"], now()))
    c.execute("UPDATE item SET latest=NULL, started=NULL, finished=NULL, active=1, repeat=repeat+1, last_modified_at=? WHERE item_id=?", (now(), item_id))
    c.execute("UPDATE subitem SET latest=NULL WHERE item_id=?", (item_id,))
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
STRIP_STATUS_ORDER = ("potential", "future", "finished", "in_progress", "lapsed")
DEFAULT_STRIP_SETTINGS = {"in_progress_weeks": 2, "lapsed_months": 3, "disabled": []}

def strip_settings(c, section=None):
    settings = DEFAULT_STRIP_SETTINGS.copy()
    for key in ("global", section):
        if not key: continue
        row = c.execute("SELECT value FROM configuration WHERE key=?", (f"strip_status:{key}",)).fetchone()
        if row:
            override = json.loads(row[0])
            if not isinstance(override, dict): raise ValueError(f"Invalid strip status settings for {key}")
            settings.update(override)
    if any(type(settings.get(key)) is not int or settings[key] < 0
           for key in ("in_progress_weeks", "lapsed_months")):
        raise ValueError("Strip status date windows must be non-negative whole numbers")
    if not isinstance(settings.get("disabled"), list) or not set(settings["disabled"]) <= set(STRIP_STATUS_ORDER):
        raise ValueError("Invalid disabled strip statuses")
    return settings

def _item_date(value):
    return dt.date.fromisoformat(value[:10]) if value else None

def _months_before(day, months):
    month = day.month - 1 - months
    year = day.year + month // 12
    month = month % 12 + 1
    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))

def strip_status(it, settings=None, today=None):
    settings = settings or DEFAULT_STRIP_SETTINGS
    today = today or dt.datetime.now(dt.timezone.utc).date()
    disabled = set(settings["disabled"])
    latest, finished = _item_date(it.get("latest")), _item_date(it.get("finished"))
    active = bool(it.get("active"))
    potential = bool(it.get("potential"))
    checks = (
        ("potential", potential),
        ("future", not active and latest is None and finished is None),
        ("finished", finished is not None),
        ("in_progress", latest is not None and today - dt.timedelta(weeks=settings["in_progress_weeks"]) <= latest <= today),
        ("lapsed", latest is not None and (not active or _months_before(today, settings["lapsed_months"]) <= latest <= today)),
    )
    return next((status for status, matches in checks if matches and status not in disabled), None)

WORDS = {"Season": "seasons", "Part": "parts", "Vol.": "volumes"}

def break_up(c, item_id, count, word):
    """Split one item into `count` numbered items ("Name Season 1" ...). The original becomes #1; the rest keep its type, subtype, franchise and series."""
    it = get_item(c, item_id)
    if not it: raise ValueError("Unknown item")
    if not (it["name"] or "").strip(): raise ValueError("The item needs a name first")
    if not 2 <= count <= 100: raise ValueError("Choose between 2 and 100")
    sub = c.execute("SELECT name FROM subtype WHERE subtype_id=?", (it["subtype_id"],)).fetchone()
    if ordering.number(it["name"], sub and sub[0]) is not None:
        raise ValueError(f"'{it['name']}' already ends with a number, so breaking it up would make the series order ambiguous")
    if word not in WORDS or ordering.number(f"x {word} 1", sub and sub[0]) is None:
        raise ValueError(f"'{word}' numbering isn't used for this subtype (it would not be ordered); use Part")
    names = [f"{it['name']} {word} {i}" for i in range(1, count + 1)]
    taken = [n for n in names if c.execute("SELECT 1 FROM item WHERE name=? COLLATE NOCASE", (n,)).fetchone()]
    if taken: raise ValueError("These names already exist: " + ", ".join(taken[:5]))
    update_item(c, item_id, {"name": names[0]})
    if it["series_id"]: seriesorder.place(c, item_id, it["series_id"])  # now numbered, so it slots in by number
    log_event(c, item_id, f"Broken up into {count} {WORDS[word]}")
    out = [get_item(c, item_id)]
    for n in names[1:]:
        new = create_item(c, {"name": n, "active": 1, **{k: it[k] for k in ("type_id", "subtype_id", "franchise_id", "series_id", "link", "measurable", "consumable")}})
        log_event(c, new["item_id"], f"Split from {it['name']}"); out.append(new)
    return out

def make_franchise(c, item_id):
    """A franchise named after the item (reusing its cover) with the default series, both assigned to the item."""
    from . import groups
    it = get_item(c, item_id)
    if not it: raise ValueError("Unknown item")
    if it["franchise_id"] or it["series_id"]: raise ValueError("This item already belongs to a franchise or series")
    if not (it["name"] or "").strip(): raise ValueError("The item needs a name first")
    fid = groups.create_group(c, "franchise", {"name": it["name"]})["franchise_id"]
    sid = c.execute("SELECT series_id FROM series WHERE franchise_id=?", (fid,)).fetchone()[0]
    if it["cover_image_id"]: c.execute("UPDATE franchise SET cover_image_id=? WHERE franchise_id=?", (it["cover_image_id"], fid))
    new = update_item(c, item_id, {"franchise_id": fid, "series_id": sid})
    log_event(c, item_id, f"Made franchise '{it['name']}' with its default series")
    return {"item": new, "franchise_id": fid, "series_id": sid}

def add_adjacent(c, item_id, direction, name):
    """Create an item in the same series as `item_id`, placed directly before ("previous") or after ("next") it."""
    it = get_item(c, item_id)
    if not it or not it["series_id"]: raise ValueError("This item isn't in a series")
    if direction not in ("previous", "next"): raise ValueError("direction must be previous or next")
    name = (name or "").strip()
    if not name: raise ValueError("Give the new item a name")
    new = create_item(c, {"name": name, "active": 1, **{k: it[k] for k in ("type_id", "subtype_id", "franchise_id", "series_id", "measurable", "consumable")}})
    seriesorder.move_adjacent(c, new["item_id"], item_id, direction == "previous")
    log_event(c, new["item_id"], f"Added as the {direction} item to {it['name']}")
    return new

def add_months(d, n):
    import calendar
    m = d.month - 1 + n; y = d.year + m // 12; m = m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))  # Dec 31 + 2 months -> Feb 28/29

def kick_the_can(c, item_id, months=2):
    """Deactivate the item and set its reminder to `months` months from now."""
    import datetime as dt
    if not get_item(c, item_id): raise ValueError("Unknown item")
    due = add_months(dt.datetime.now(dt.timezone.utc), months).strftime(FMT)
    c.execute("UPDATE item SET reminder=?, active=0, last_modified_at=? WHERE item_id=?", (due, now(), item_id))
    log_event(c, item_id, f"Kicked the can: reminder set for {due[:10]}")
    return get_item(c, item_id)
