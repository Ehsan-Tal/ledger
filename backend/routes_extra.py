"""Controller (part 2): collections, covers, item linking, CSV/zip transfer."""
import json, sqlite3
from contextlib import contextmanager
from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from . import db, groups, images, jobs, query, services as svc, transfer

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

router = APIRouter(prefix="/api")

def _g(k):
    if k not in groups.ID: raise HTTPException(404)
    return k

def _k(k):
    if k not in images.TABLE: raise HTTPException(404)
    return k

@router.get("/item-search")
def item_search(type_id: str | None = None, exclude: str | None = None):
    with tx() as c:
        return [dict(r) for r in c.execute("SELECT item_id, name FROM item WHERE (?1 IS NULL OR type_id=?1) AND item_id IS NOT ?2 ORDER BY name LIMIT 300", (type_id, exclude))]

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
    t, k = images.TABLE[_k(kind)]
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

@router.get("/export/types-csv")
def etypes():
    with tx() as c: data = transfer.export_types_csv(c)
    return Response(data, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=types-subtypes.csv"})

@router.get("/export/csv")
def ecsv():
    with tx() as c: data = transfer.export_csv(c)
    return Response(data, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=items.csv"})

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
    if section not in query.SECTIONS or n not in (1, 2, 3, 4): raise HTTPException(404)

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

@router.post("/jobs/{kind}")
async def start_job(kind: str, file: UploadFile | None = File(None)):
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
    elif kind == "zip-export": fn = lambda prog, log: transfer.export_zip(prog)
    elif kind == "zip-import" and raw is not None:
        def fn(prog, log): transfer.import_zip(raw, prog); log("Imported. Reload the page.")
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
