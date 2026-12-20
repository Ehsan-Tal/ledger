"""The ordered item list of each series (series_item table)."""
from . import ordering

def members(c, sid, exclude=None):
    return [dict(r) for r in c.execute("""SELECT si.item_id, i.name, s.name AS sub FROM series_item si
        JOIN item i ON i.item_id=si.item_id LEFT JOIN subtype s ON s.subtype_id=i.subtype_id
        WHERE si.series_id=? AND si.item_id IS NOT ? ORDER BY si.position""", (sid, exclude))]

def remove(c, item_id):
    r = c.execute("SELECT series_id, position FROM series_item WHERE item_id=?", (item_id,)).fetchone()
    if r:
        c.execute("DELETE FROM series_item WHERE item_id=?", (item_id,))
        c.execute("UPDATE series_item SET position=position-1 WHERE series_id=? AND position>?", (r[0], r[1]))

def place(c, item_id, series_id):
    remove(c, item_id)
    it = c.execute("SELECT i.name, s.name FROM item i LEFT JOIN subtype s ON s.subtype_id=i.subtype_id WHERE i.item_id=?", (item_id,)).fetchone()
    pos = ordering.position([ordering.number(r["name"], r["sub"]) for r in members(c, series_id)], ordering.number(it[0], it[1]))
    c.execute("UPDATE series_item SET position=position+1 WHERE series_id=? AND position>=?", (series_id, pos))
    c.execute("INSERT INTO series_item(series_id, item_id, position) VALUES(?,?,?)", (series_id, item_id, pos))

def set_series(c, item_id, old, new):
    if old == new: return
    place(c, item_id, new) if new else remove(c, item_id)

def reorder(c, series_id, ids):
    cur = [r["item_id"] for r in members(c, series_id)]
    if len(set(ids)) != len(ids) or sorted(ids) != sorted(cur):
        raise ValueError("The new order must contain exactly the items of this series")
    c.executemany("UPDATE series_item SET position=? WHERE series_id=? AND item_id=?", [(i, series_id, x) for i, x in enumerate(ids)])

def nav(c, item_id):
    r = c.execute("SELECT si.series_id, si.position, se.name FROM series_item si JOIN series se ON se.series_id=si.series_id WHERE si.item_id=?", (item_id,)).fetchone()
    if not r: return None
    sid, pos, name = r
    near = lambda op, order: (lambda x: dict(x) if x else None)(c.execute(
        f"SELECT si.item_id, i.name FROM series_item si JOIN item i ON i.item_id=si.item_id WHERE si.series_id=? AND si.position{op}? ORDER BY si.position {order} LIMIT 1", (sid, pos)).fetchone())
    it = c.execute("SELECT i.name, s.name FROM item i LEFT JOIN subtype s ON s.subtype_id=i.subtype_id WHERE i.item_id=?", (item_id,)).fetchone()
    return {"series_id": sid, "series_name": name, "previous": near("<", "DESC"), "next": near(">", "ASC"),
            "suggest": {"previous": ordering.shift(it[0], it[1], -1), "next": ordering.shift(it[0], it[1], 1)},
            "position": c.execute("SELECT COUNT(*) FROM series_item WHERE series_id=? AND position<=?", (sid, pos)).fetchone()[0],
            "total": c.execute("SELECT COUNT(*) FROM series_item WHERE series_id=?", (sid,)).fetchone()[0]}

def move_adjacent(c, item_id, anchor_id, before):
    """Put an item directly before/after another item of the same series."""
    remove(c, item_id)
    sid, pos = c.execute("SELECT series_id, position FROM series_item WHERE item_id=?", (anchor_id,)).fetchone()
    at = pos if before else pos + 1
    c.execute("UPDATE series_item SET position=position+1 WHERE series_id=? AND position>=?", (sid, at))
    c.execute("INSERT INTO series_item(series_id, item_id, position) VALUES(?,?,?)", (sid, item_id, at))
