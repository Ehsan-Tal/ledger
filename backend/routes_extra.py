"""Controller (part 2): collections, covers, item linking, CSV/zip transfer."""
import io, json, sqlite3, zipfile
from contextlib import contextmanager
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pathlib import Path
from pydantic import BaseModel, Field
from . import artists, bulk, db, genres, groups, images, jobs, massupdate, query, seriesorder, services as svc, transfer

@contextmanager
def tx():
    c = db.connect()
    try:
        yield c; c.commit()
    except (ValueError, sqlite3.IntegrityError) as e:
        c.rollback(); raise HTTPException(400, db.explain(e))
    except Exception as e:
        c.rollback(); raise HTTPException(400, f"{type(e).__name__}: {e}")
    finally:
        c.close()

class Body(BaseModel):
    model_config = {"extra": "allow"}

class Url(BaseModel):
    url: str

class DuplicateImageChoice(BaseModel):
    group_id: str
    image_id: str
    keep_image_id: str

class ImageMaintenanceSelection(BaseModel):
    orphaned_files: list[str] = Field(default_factory=list)
    unreferenced_images: list[str] = Field(default_factory=list)
    missing_images: list[str] = Field(default_factory=list)
    duplicates: list[DuplicateImageChoice] = Field(default_factory=list)

router = APIRouter(prefix="/api")

@router.get("/artists")
def artist_list(q: str = "", page: int = 1, per_page: int = 15, view: int | None = None):
    if page < 1 or per_page not in (6, 15, 30, 60, 90):
        raise HTTPException(400, "Invalid page or page size")
    if view is not None and view not in (1, 2, 3, 4):
        raise HTTPException(400, "Invalid Artist view")
    with tx() as c:
        return artists.list_artists(c, q, page, per_page, view)

@router.get("/artist-roles")
def artist_role_list():
    with tx() as c:
        return artists.role_options(c)

@router.post("/artist-roles")
def artist_role_create(b: Body):
    with tx() as c:
        return {"role": artists.add_role(c, b.model_dump().get("name"))}

@router.post("/artists")
def artist_create(b: Body):
    d = b.model_dump()
    if "genre_ids" in d and not isinstance(d["genre_ids"], list):
        raise HTTPException(400, "Genres must be a list of IDs")
    with tx() as c:
        artist = artists.create_artist(c, d.get("name"), d.get("item_id"), d.get("roles"), d.get("color"), d.get("genre_ids"))
        if d.get("item_data") is not None:
            item = svc.create_item(c, d["item_data"])
            c.execute("INSERT OR IGNORE INTO item_artist(item_id,artist_id) VALUES(?,?)",
                      (item["item_id"], artist["artist_id"]))
            artist["created_item"] = svc.get_item(c, item["item_id"])
        return artist

@router.get("/artists/similar-scan")
@router.post("/artists/similar-scan")
def artist_similar_scan():
    with tx() as c:
        versions = {
            row["artist_id"]: row["last_modified_at"]
            for row in c.execute("SELECT artist_id,last_modified_at FROM artist")
        }
        return {"candidates": artists.similar_artists(c), "artist_versions": versions}

@router.post("/artists/merge")
def artist_merge(b: Body):
    with tx() as c:
        return artists.merge_artists(c, b.model_dump())

@router.get("/artists/{artist_id}")
def artist_get(artist_id: str):
    with tx() as c:
        artist = artists.get_artist(c, artist_id)
        if not artist:
            raise HTTPException(404)
        return artist

@router.patch("/artists/{artist_id}")
def artist_patch(artist_id: str, b: Body):
    with tx() as c:
        return artists.update_artist(c, artist_id, b.model_dump())

@router.delete("/artists/{artist_id}")
def artist_delete(artist_id: str):
    with tx() as c:
        artists.delete_artist(c, artist_id)
        return {"ok": True}

@router.get("/genres")
def genre_list():
    with tx() as c:
        return genres.list_genres(c)

@router.post("/genres")
def genre_create(b: Body):
    with tx() as c:
        return genres.create_genre(c, b.model_dump().get("name"))

@router.post("/genres/collect")
def genre_collect(b: Body):
    with tx() as c:
        data = b.model_dump()
        return genres.collect_item_parent_genres(
            c, data.get("series_id"), data.get("franchise_id"), data.get("artist_ids"),
        )

def _g(k):
    if k not in groups.ID: raise HTTPException(404)
    return k

def _k(k):
    if k not in images.TABLE: raise HTTPException(404)
    return k

@router.post("/items/{iid}/continue")
def cont(iid: str):
    with tx() as c: return svc.continue_item(c, iid)

@router.get("/collections/{kind}")
def lg(kind: str, view: int = 1, q: str = "", page: int = 1, per_page: int = 15):
    with tx() as c: return groups.list_groups(c, _g(kind), view, q, page, per_page)

@router.post("/collections/{kind}")
def cg(kind: str, b: Body):
    with tx() as c: return groups.create_group(c, _g(kind), b.model_dump())

@router.get("/collections/{kind}/{gid}")
def gg(kind: str, gid: str):
    with tx() as c: return groups.get_group(c, _g(kind), gid)

@router.patch("/collections/{kind}/{gid}")
def ug(kind: str, gid: str, b: Body):
    with tx() as c: return groups.update_group(c, _g(kind), gid, b.model_dump())

@router.delete("/collections/{kind}/{gid}")
def dg(kind: str, gid: str):
    with tx() as c: groups.delete_group(c, _g(kind), gid); return {"ok": True}

@router.get("/cover/{kind}/{iid}")
def cover(kind: str, iid: str):
    t, k, _ = images.TABLE[_k(kind)]
    with tx() as c:
        r = c.execute(f"SELECT * FROM {t} WHERE {k}=?", (iid,)).fetchone()
        if not r: raise HTTPException(404)
        return images.cover_info(c, kind, dict(r))

@router.post("/cover/{kind}/{iid}/url")
def cover_url(kind: str, iid: str, b: Url):
    with tx() as c: images.set_cover(c, _k(kind), iid, images.fetch(b.url), b.url); return {"ok": True}

@router.post("/cover/{kind}/{iid}/upload")
async def cover_upload(kind: str, iid: str, file: UploadFile = File(...)):
    raw = await file.read()
    with tx() as c: images.set_cover(c, _k(kind), iid, raw); return {"ok": True}

@router.delete("/cover/{kind}/{iid}")
def cover_rm(kind: str, iid: str):
    with tx() as c: images.set_cover(c, _k(kind), iid); return {"ok": True}

@router.get("/images/maintenance")
def image_maintenance_scan():
    with tx() as c: return images.scan_maintenance(c)

@router.post("/images/maintenance/delete")
def image_maintenance_delete(b: ImageMaintenanceSelection):
    with tx() as c:
        keys = images.delete_maintenance_candidates(
            c, {**b.model_dump(), "duplicates": [choice.model_dump() for choice in b.duplicates]}
        )
    errors = []
    for key in keys:
        if Path(key).name != key or key in ("", ".", ".."):
            errors.append(f"Refused unsafe image path: {key}")
            continue
        path = images.IMG_DIR / key
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            errors.append(f"Could not remove {key}: {e}")
    return {"ok": not errors, "cleanup_errors": errors}

@router.get("/export/types-csv")
def etypes():
    with tx() as c: data = transfer.export_types_csv(c)
    return Response(data, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=types-subtypes.csv"})

@router.get("/export/csv")
def ecsv():
    with tx() as c: data = transfer.export_csv(c)
    return Response(data, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=items.csv"})

@router.get("/export/insert-template")
def insert_template():
    return Response(bulk.insert_template(), media_type="text/csv",
                    headers={"Content-Disposition": "attachment; filename=mass-insert-template.csv"})

@router.post("/import/csv")
async def icsv(file: UploadFile = File(...)):
    text = (await file.read()).decode("utf-8-sig", errors="replace")
    with tx() as c: return transfer.import_csv(c, text)

@router.get("/export/zip")
def ezip():
    return Response(transfer.export_zip(), media_type="application/zip", headers={"Content-Disposition": "attachment; filename=ddledger-export.zip"})

@router.post("/import/zip")
async def izip(file: UploadFile = File(...)):
    try: transfer.import_zip(await file.read())
    except ValueError as e: raise HTTPException(400, str(e))
    return {"ok": True}

def _sn(section, n):
    if section in query.ITEM_SECTIONS and n == 6: return
    if section not in query.SECTIONS or n not in ((1, 2) if section in query.TWO_VIEWS else (1, 2, 3, 4, 5) if section in query.FIVE_VIEWS else (1, 2, 3, 4)): raise HTTPException(404)

@router.get("/query-meta")
def qmeta():
    with tx() as c: return query.meta(c)

@router.get("/views/{section}/{n}")
def gview(section: str, n: int):
    _sn(section, n)
    with tx() as c: return query.get_view(c, section, n)

@router.put("/views/{section}/{n}")  # partial bodies merge onto the current view
def pview(section: str, n: int, b: Body):
    _sn(section, n)
    with tx() as c: return query.put_view(c, section, n, b.model_dump())

@router.delete("/views/{section}/{n}")
def rview(section: str, n: int):
    _sn(section, n)
    with tx() as c: query.reset_view(c, section, n); return {"ok": True}

@router.get("/config")
def cfg():
    with tx() as c: return {k: json.loads(v) for k, v in c.execute("SELECT key, value FROM configuration") if not k.startswith("view:")}

@router.put("/config")  # null deletes a key (reset)
def put_cfg(b: Body):
    with tx() as c:
        for k, v in b.model_dump().items():
            if k.startswith("view:"): continue
            if v is None: c.execute("DELETE FROM configuration WHERE key=?", (k,))
            else: c.execute("INSERT OR REPLACE INTO configuration VALUES(?,?)", (k, json.dumps(v)))
    return cfg()

def _subitem_furnishing_ids(c):
    row = c.execute(
        "SELECT value FROM configuration WHERE key='subitem_furnishing_docket'"
    ).fetchone()
    ids = json.loads(row[0]) if row else []
    if not isinstance(ids, list) or any(not isinstance(value, str) for value in ids):
        raise ValueError("Subitem furnishing docket is invalid")
    return list(dict.fromkeys(ids))

@router.get("/subitem-furnishing-docket")
def subitem_furnishing_docket():
    with tx() as c:
        ids = _subitem_furnishing_ids(c)
        if not ids:
            return {"items": []}
        rows = c.execute(
            f"SELECT item_id,name FROM item WHERE item_id IN ({','.join('?' for _ in ids)}) "
            "ORDER BY name COLLATE NATSORT",
            ids,
        )
        return {"items": [dict(row) for row in rows]}

@router.post("/subitem-furnishing-docket")
def request_subitem_furnishing(b: Body):
    item_id = b.model_dump().get("item_id")
    if not isinstance(item_id, str) or not item_id:
        raise HTTPException(400, "item_id is required")
    with tx() as c:
        if not c.execute("SELECT 1 FROM item WHERE item_id=?", (item_id,)).fetchone():
            raise HTTPException(404, "Unknown item")
        ids = _subitem_furnishing_ids(c)
        already_requested = item_id in ids
        if not already_requested:
            ids.append(item_id)
            c.execute(
                "INSERT OR REPLACE INTO configuration(key,value) VALUES(?,?)",
                ("subitem_furnishing_docket", json.dumps(ids)),
            )
        return {"ok": True, "already_requested": already_requested}

@router.delete("/subitem-furnishing-docket/{item_id}")
def remove_subitem_furnishing_request(item_id: str):
    with tx() as c:
        ids = [value for value in _subitem_furnishing_ids(c) if value != item_id]
        if ids:
            c.execute(
                "INSERT OR REPLACE INTO configuration(key,value) VALUES(?,?)",
                ("subitem_furnishing_docket", json.dumps(ids)),
            )
        else:
            c.execute("DELETE FROM configuration WHERE key='subitem_furnishing_docket'")
        return {"ok": True}

@router.get("/export/update")
def eupdate(kind: str, props: str = "", covers: str = "none", filters: str = "{}"):
    if kind not in massupdate.PROPS: raise HTTPException(404)
    try:
        selected_filters = json.loads(filters)
    except json.JSONDecodeError as error:
        raise HTTPException(400, "Invalid item filters") from error
    with tx() as c:
        data = massupdate.export_update(
            c, kind, [p for p in props.split(",") if p], covers, selected_filters
        )
    return Response(data, media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=update-{kind}.csv"})

@router.post("/jobs/csv-update")  # must be declared before /jobs/{kind}
async def start_update(file: UploadFile = File(...), image_files: list[UploadFile] = File([], alias="images"), zip_file: UploadFile | None = File(None, alias="zip")):
    text, imgs = (await file.read()).decode("utf-8-sig", errors="replace"), {}
    for u in image_files:
        name = (u.filename or "").replace("\\", "/")
        if "/" in name and name.split("/")[0] != "new_images": raise HTTPException(400, "The images folder must be named new_images")
        imgs[name.rsplit("/", 1)[-1]] = await u.read()
    if zip_file:
        try: z = zipfile.ZipFile(io.BytesIO(await zip_file.read()))
        except zipfile.BadZipFile: raise HTTPException(400, "Not a zip file")
        names = [n for n in z.namelist() if n.startswith("new_images/") and not n.endswith("/")]
        if not names: raise HTTPException(400, "The zip must contain a folder named new_images")
        for n in names: imgs[n.rsplit("/", 1)[-1]] = z.read(n)
    with tx() as c0: massupdate.precheck(text, imgs)  # fail fast with a clear message
    def fn(prog, log):
        c = db.connect()
        try:
            r = massupdate.run(c, text, imgs, prog, log); c.commit(); return r
        except Exception:
            c.rollback(); raise
        finally:
            c.close()
    return jobs.view(jobs.submit("csv-update", fn))

@router.post("/jobs/{kind}")
async def start_job(kind: str, file: UploadFile | None = File(None), type_: str | None = Form(None, alias="type")):
    raw = await file.read() if file else None
    if kind == "csv-import" and raw is not None:
        text = raw.decode("utf-8-sig", errors="replace")
        def fn(prog, log):
            c = db.connect()
            try:
                r = transfer.import_csv(c, text, prog, log); c.commit(); return r
            except Exception:
                c.rollback(); raise
            finally:
                c.close()
    elif kind == "csv-insert" and raw is not None:
        text = raw.decode("utf-8-sig", errors="replace")
        with tx() as c0: bulk.precheck(c0, text, type_)  # fail fast with a clear message
        def fn(prog, log):
            c = db.connect()
            try:
                r = bulk.bulk_insert(c, text, type_, prog, log); c.commit(); return r
            except Exception:
                c.rollback(); raise
            finally:
                c.close()
    elif kind == "zip-export":
        def fn(prog, log):
            counts = {}
            raw = transfer.export_zip(prog, counts.update)
            return jobs.JobOutput(result=counts, file=raw)
    elif kind == "zip-import" and raw is not None:
        def fn(prog, log):
            counts = transfer.import_zip(raw, prog)
            log("Imported. Reload the page.")
            return counts
    else: raise HTTPException(400, "Unknown job, or a file is missing")
    return jobs.view(jobs.submit(kind, fn))

@router.get("/jobs")
def list_jobs(): return [jobs.view(j) for j in reversed(list(jobs.JOBS.values()))]

@router.get("/jobs/{jid}")
def get_job(jid: str):
    if jid not in jobs.JOBS: raise HTTPException(404)
    return jobs.view(jobs.JOBS[jid], full=True)

@router.get("/jobs/{jid}/download")
def job_file(jid: str):
    j = jobs.JOBS.get(jid)
    if not j or not j["_file"]: raise HTTPException(404)
    return Response(j["_file"], media_type="application/zip", headers={"Content-Disposition": "attachment; filename=ddledger-export.zip"})

class Order(BaseModel):
    item_ids: list[str]

@router.put("/series/{sid}/order")  # manual reorder of a series' items
def series_order(sid: str, b: Order):
    with tx() as c:
        seriesorder.reorder(c, sid, b.item_ids); return groups.get_group(c, "series", sid)

class BreakUp(BaseModel):
    count: int
    word: str

@router.post("/items/{iid}/break-up")
def break_up(iid: str, b: BreakUp):
    with tx() as c: return {"items": svc.break_up(c, iid, b.count, b.word)}

@router.post("/items/{iid}/make-franchise")
def make_franchise(iid: str):
    with tx() as c: return svc.make_franchise(c, iid)

class Pilfer(BaseModel):
    item_id: str

@router.post("/cover/series/{sid}/pilfer")
def pilfer(sid: str, b: Pilfer):
    with tx() as c: images.pilfer(c, sid, b.item_id); return {"ok": True}

class Adjacent(BaseModel):
    direction: str
    name: str

@router.post("/items/{iid}/adjacent")
def adjacent(iid: str, b: Adjacent):
    with tx() as c: return svc.add_adjacent(c, iid, b.direction, b.name)

class PilferSeries(BaseModel):
    series_id: str

@router.post("/cover/franchise/{fid}/pilfer")
def pilfer_franchise(fid: str, b: PilferSeries):
    with tx() as c: images.pilfer_franchise(c, fid, b.series_id); return {"ok": True}

@router.post("/items/{iid}/kick-the-can")
def kick_the_can(iid: str):
    with tx() as c: return svc.kick_the_can(c, iid)
