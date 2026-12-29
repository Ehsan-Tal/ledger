"""Single-worker job queue with progress, ETA and a log, for slow imports/exports."""
import threading, time
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from . import db

_pool = ThreadPoolExecutor(max_workers=1)  # one job at a time; the rest wait in the queue
JOBS = {}

@dataclass
class JobOutput:
    result: object = None
    file: bytes | None = None

def submit(kind, fn):
    j = {"id": db.uid(), "kind": kind, "status": "queued", "progress": 0.0, "log": [], "summary": [], "started": None, "finished": None, "result": None, "_file": None}
    JOBS[j["id"]] = j
    for k in list(JOBS)[:-20]: del JOBS[k]
    def run():
        j["status"], j["started"] = "running", time.time()
        def prog(done, total): j["progress"] = done / total if total else 1.0
        def log(m, level=None): j["log"].append(f"{db.now()} " + (f"[{level}] " if level else "") + m)
        try:
            r = fn(prog, log)
            if isinstance(r, JobOutput):
                j["_file"], r = r.file, r.result
            elif isinstance(r, bytes): j["_file"], r = r, None
            j["result"], j["status"], j["progress"] = r, "done", 1.0
            j["summary"] = _summary(kind, r)
            log("Job completed successfully", "ok")
        except Exception as e:
            j["status"] = "failed"; log(f"ERROR: {db.explain(e)}", "err")
        j["finished"] = time.time()
    _pool.submit(run)
    return j

def _summary(kind, result):
    if not isinstance(result, dict): return []
    count = lambda key: int(result.get(key) or 0)
    if kind == "csv-import":
        rows = [f"Items: {count('inserted')} inserted, {count('updated')} updated, {len(result.get('failed', []))} failed"]
    elif kind == "csv-insert":
        rows = [f"Items: {count('inserted')} inserted, {count('skipped')} skipped, {len(result.get('failed', []))} failed",
                f"Created: {count('franchises_created')} franchises, {count('series_created')} series"]
    elif kind == "csv-update":
        inserted = f", {count('inserted')} inserted" if result.get("inserted") is not None else ""
        rows = [f"Rows: {count('updated')} updated{inserted}, {len(result.get('failed', []))} failed",
                f"Covers: {count('covers_ok')} set, {count('covers_failed')} failed"]
    elif kind in ("zip-export", "zip-import"):
        rows = [f"Contents: {count('items')} items, {count('subitems')} subitems, {count('series')} series, {count('franchises')} franchises, "
                f"{count('images')} image records, {count('item_events')} events, {count('item_history')} history records"]
        rows.append(f"Other records: {count('types')} types, {count('subtypes')} subtypes, "
                    f"{count('series_items')} series links, {count('configuration')} settings")
        if "image_files" in result: rows.append(f"Image files: {count('image_files')}")
    else:
        rows = []
    dropped = len(result.get("dropped", []))
    columns = len(result.get("dropped_columns", []))
    if dropped or columns: rows.append(f"Skipped data: {dropped} cells, {columns} columns")
    return rows

def view(j, full=False):
    d = {k: v for k, v in j.items() if not k.startswith("_") and (full or k != "result")}
    el = ((j["finished"] or time.time()) - j["started"]) if j["started"] else 0
    p = j["progress"]
    d["elapsed"] = round(el, 1)
    d["eta"] = round(el * (1 - p) / p, 1) if j["status"] == "running" and p > 0 else None
    return d
