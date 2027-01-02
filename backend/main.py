"""Controller: FastAPI routes. Validates, delegates to services, returns JSON."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from fastapi.staticfiles import StaticFiles
from . import db, images, query, seriesorder, services as svc
from .routes_extra import router, tx, Body

app = FastAPI(title="DD Ledger")
db.init()
images.IMG_DIR.mkdir(parents=True, exist_ok=True)
with tx() as _c: images.repair_thumbs(_c)
app.include_router(router)
app.mount('/images', StaticFiles(directory=images.IMG_DIR), name='images')
VENDOR_DIR = Path(__file__).parent.parent / "frontend" / "vendor"
app.mount('/vendor', StaticFiles(directory=VENDOR_DIR), name='vendor')
FONT_DIR = Path(__file__).parent.parent / "frontend" / "fonts"
_RANGE = {"latin-ext": "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C4,U+2113,U+2C60-2C7F,U+A720-A7FF",
          "latin": "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"}

@app.get("/fonts/inter.css")  # built from whatever Inter files are in frontend/fonts (Google Fonts .ttf, or @fontsource .woff2)
def inter_css():
    from urllib.parse import quote
    from fastapi.responses import Response
    faces = []
    for p in sorted(FONT_DIR.rglob("*")):
        rel, n, ext = p.relative_to(FONT_DIR), p.name.lower(), p.suffix.lower()
        if ext not in (".woff2", ".woff", ".ttf") or "static" in rel.parts: continue  # static/ holds single-weight files; the variable font is enough
        google = "variablefont" in n
        sub = "latin-ext" if "-latin-ext-" in n else "latin" if "-latin-" in n else None
        if not google and not (sub and "wght" in n): continue
        fmt = {".woff2": "woff2-variations", ".woff": "woff", ".ttf": "truetype"}[ext]
        faces.append("@font-face{font-family:'Inter Variable';font-style:%s;font-weight:100 900;font-display:swap;src:url('/fonts/%s') format('%s');%s}"
                     % ("italic" if "italic" in n else "normal", quote(rel.as_posix()), fmt, f"unicode-range:{_RANGE[sub]};" if sub else ""))
    return Response("\n".join(faces) + "\n", media_type="text/css", headers={"Cache-Control": "no-cache"})

app.mount('/fonts', StaticFiles(directory=FONT_DIR), name='fonts')

@app.get("/api/types")
def types():
    with tx() as c:
        return {"types": [dict(r) for r in c.execute("SELECT * FROM type")],
                "subtypes": [dict(r) for r in c.execute("SELECT * FROM subtype ORDER BY name COLLATE NATSORT")],
                "unassigned_tools": c.execute("""SELECT COUNT(*) FROM item i JOIN type t ON t.type_id=i.type_id
                    WHERE t.name='tools' AND i.subtype_id IS NULL""").fetchone()[0]}

@app.get("/api/items")
def items(type: str | None = None, view: int = 1, q: str = "", page: int = 1, per_page: int = 15,
          subtype: str | None = None, wheel_pool: bool = False, artists: str | None = None,
          artist_unassigned: bool = False):
    if wheel_pool:
        if type not in query.ITEM_SECTIONS - {"all"}: raise HTTPException(400, "Unsupported item type")
        if page < 1: raise HTTPException(400, "page must be at least 1")
        if per_page not in (6, 15, 30, 60, 90): raise HTTPException(400, "per_page must be 6/15/30/60/90")
        with tx() as c: return query.list_wheel_items(c, type, page, per_page, artists, artist_unassigned)
    if per_page not in (6, 15, 30, 60, 90): raise HTTPException(400, "per_page must be 6/15/30/60/90")
    with tx() as c: return query.list_items(c, type, view, q, page, per_page, subtype, artists, artist_unassigned)

@app.post("/api/items")
def create(b: Body):
    with tx() as c: return svc.create_item(c, b.model_dump())

@app.get("/api/items/{iid}")
def one(iid: str):
    with tx() as c:
        it = svc.get_item(c, iid)
        if not it: raise HTTPException(404)
        it["can_reclose"] = bool(c.execute("SELECT 1 FROM item_history WHERE item_id=? AND restored_at IS NULL", (iid,)).fetchone())
        it["nav"] = seriesorder.nav(c, iid)
        return it

@app.get("/api/items/{iid}/subitems")
def subitems(iid: str):
    with tx() as c:
        if not c.execute("SELECT 1 FROM item WHERE item_id=?", (iid,)).fetchone():
            raise HTTPException(404)
        return svc.list_subitems(c, iid)

@app.post("/api/items/{iid}/subitems")
def subitem_create(iid: str, b: Body):
    with tx() as c: return svc.create_subitem(c, iid, b.model_dump())

@app.get("/api/items/{iid}/subitems/summary")
def subitems_summary(iid: str):
    with tx() as c:
        if not c.execute("SELECT 1 FROM item WHERE item_id=?", (iid,)).fetchone():
            raise HTTPException(404)
        return svc.subitem_summary(c, iid)

@app.post("/api/items/{iid}/subitems/batch")
def subitems_batch_create(iid: str, b: Body):
    data = b.model_dump()
    with tx() as c:
        return svc.create_subitems(c, iid, data.get("count"), data.get("starting_position"))

@app.delete("/api/items/{iid}/subitems")
def subitems_delete(iid: str):
    with tx() as c:
        if not c.execute("SELECT 1 FROM item WHERE item_id=?", (iid,)).fetchone():
            raise HTTPException(404)
        return svc.delete_subitems(c, iid)

@app.get("/api/subitems/{sid}")
def subitem_get(sid: int):
    with tx() as c:
        subitem = svc.get_subitem(c, sid)
        if not subitem: raise HTTPException(404)
        return subitem

@app.patch("/api/subitems/{sid}")
def subitem_patch(sid: int, b: Body):
    with tx() as c: return svc.update_subitem(c, sid, b.model_dump())

@app.delete("/api/subitems/{sid}")
def subitem_delete(sid: int):
    with tx() as c: svc.delete_subitem(c, sid); return {"ok": True}

@app.post("/api/subitems/{sid}/date")
def subitem_date(sid: int):
    with tx() as c:
        if not svc.get_subitem(c, sid): raise HTTPException(404)
        return svc.update_subitem(c, sid, {"latest": db.now()})

@app.patch("/api/items/{iid}")
def patch(iid: str, b: Body):
    with tx() as c: return svc.update_item(c, iid, b.model_dump())

@app.delete("/api/items/{iid}")
def delete(iid: str):
    with tx() as c: seriesorder.remove(c, iid); c.execute("DELETE FROM item WHERE item_id=?", (iid,)); return {"ok": True}

@app.post("/api/items/{iid}/press")
def press(iid: str):
    with tx() as c: return svc.press(c, iid)

@app.post("/api/items/{iid}/event")
def event(iid: str, kind: str = "want"):
    if kind not in ("press", "want"): raise HTTPException(400, "kind must be press or want")
    with tx() as c:
        it = svc.get_item(c, iid); svc.log_event(c, iid, svc.event_message(c, it, kind)); return it

@app.post("/api/items/{iid}/finish")
def finish(iid: str):
    with tx() as c: return svc.finish(c, iid)

@app.post("/api/items/{iid}/reopen")
def reopen(iid: str):
    with tx() as c: return svc.reopen(c, iid)

@app.post("/api/items/{iid}/reclose")
def reclose(iid: str):
    with tx() as c: return svc.reclose(c, iid)

@app.get("/api/items/{iid}/events")  # lazy loaded, newest first
def events(iid: str, before: str | None = None, limit: int = 20):
    with tx() as c:
        sql = "SELECT * FROM item_events WHERE item_id=?" + (" AND occurred_at<?" if before else "") + " ORDER BY occurred_at DESC LIMIT ?"
        args = [iid] + ([before] if before else []) + [limit]
        return [dict(r) for r in c.execute(sql, args)]

class Note(BaseModel):
    note: str

@app.post("/api/items/{iid}/notes")  # a note is its own event
def add_note(iid: str, n: Note):
    if len(n.note) > 140: raise HTTPException(400, "Max 140 characters")
    with tx() as c:
        t = db.now(); eid = db.uid()
        c.execute("INSERT INTO item_events VALUES(?,?,?,?,?,?)", (eid, iid, t, "Note", n.note, t))
        return {"item_event_id": eid}

@app.delete("/api/events/{eid}/note")  # immutable text; deletable only
def del_note(eid: str):
    with tx() as c: c.execute("UPDATE item_events SET note=NULL WHERE item_event_id=?", (eid,)); return {"ok": True}

@app.post("/api/subtypes")
def new_subtype(b: Body):
    d = b.model_dump()
    with tx() as c:
        type_id, name = d.get("type_id"), d.get("name")
        if not isinstance(type_id, str) or not c.execute("SELECT 1 FROM type WHERE type_id=?", (type_id,)).fetchone():
            raise ValueError("Choose a valid Type for the subtype")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Subtype name is required")
        name = name.strip()
        if len(name) > 100:
            raise ValueError("Subtype names must be 100 characters or fewer")
        if c.execute("SELECT 1 FROM subtype WHERE type_id=? AND name=? COLLATE NOCASE", (type_id, name)).fetchone():
            raise ValueError(f"Subtype '{name}' already exists for this Type")
        values = {}
        for key in ("unit", "subunit"):
            value = d.get(key)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{key.title()} must be text")
            value = value.strip() if value is not None else None
            if value is not None and len(value) > 100:
                raise ValueError(f"{key.title()} must be 100 characters or fewer")
            values[key] = value or None
        sid = db.uid()
        c.execute("INSERT INTO subtype VALUES(?,?,?,?,?)", (sid, type_id, name, values["unit"], values["subunit"]))
        return {"subtype_id": sid}

@app.patch("/api/subtypes/{sid}")
def edit_subtype(sid: str, b: Body):
    d = {k: v for k, v in b.model_dump().items() if k in ("name", "unit", "subunit")}
    with tx() as c:
        old = c.execute("SELECT * FROM subtype WHERE subtype_id=?", (sid,)).fetchone()
        if not old: raise ValueError("Unknown subtype")
        if "name" in d:
            name = d["name"]
            if not isinstance(name, str) or not name.strip(): raise ValueError("Subtype name is required")
            name = name.strip()
            if len(name) > 100: raise ValueError("Subtype names must be 100 characters or fewer")
            duplicate = c.execute("""SELECT 1 FROM subtype WHERE type_id IS ? AND name=? COLLATE NOCASE
                AND subtype_id<>?""", (old["type_id"], name, sid)).fetchone()
            if duplicate: raise ValueError(f"Subtype '{name}' already exists for this type")
            d["name"] = name
        for key in ("unit", "subunit"):
            if key not in d: continue
            value = d[key]
            if value is not None and not isinstance(value, str): raise ValueError(f"{key.title()} must be text")
            value = value.strip() if value is not None else None
            if value is not None and len(value) > 100: raise ValueError(f"{key.title()} must be 100 characters or fewer")
            d[key] = value or None
        for key, value in d.items():
            if old[key] != value: c.execute(f"UPDATE subtype SET {key}=? WHERE subtype_id=?", (value, sid))
        return {"ok": True}

@app.delete("/api/subtypes/{sid}")
def del_subtype(sid: str):
    with tx() as c: c.execute("DELETE FROM subtype WHERE subtype_id=?", (sid,)); return {"ok": True}

@app.get("/api/franchises")
def franchises():
    with tx() as c: return [dict(r) for r in c.execute("SELECT * FROM franchise ORDER BY name COLLATE NATSORT")]

@app.get("/api/series")
def series(franchise_id: str):
    with tx() as c: return [dict(r) for r in c.execute("SELECT * FROM series WHERE franchise_id=? ORDER BY name COLLATE NATSORT", (franchise_id,))]

@app.post("/api/franchises")  # a franchise always gets a default series
def new_franchise(b: Body):
    name = b.model_dump().get("name")
    if not name: raise HTTPException(400, "Name required")
    with tx() as c:
        fid, sid = db.uid(), db.uid()
        c.execute("INSERT INTO franchise(franchise_id,name) VALUES(?,?)", (fid, name))
        c.execute("INSERT INTO series(series_id,name,franchise_id) VALUES(?,?,?)", (sid, f"{name}: The Main Series", fid))
        return {"franchise_id": fid, "series_id": sid}

@app.get("/")
def index(): return FileResponse(Path(__file__).parent.parent / "frontend" / "index.html")

@app.get("/favicon.svg", include_in_schema=False)
def favicon():
    return FileResponse(Path(__file__).parent.parent / "frontend" / "favicon.svg")
