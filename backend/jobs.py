"""Single-worker job queue with progress, ETA and a log, for slow imports/exports."""
import threading, time
from concurrent.futures import ThreadPoolExecutor
from . import db

_pool = ThreadPoolExecutor(max_workers=1)  # one job at a time; the rest wait in the queue
JOBS = {}

def submit(kind, fn):
    j = {"id": db.uid(), "kind": kind, "status": "queued", "progress": 0.0, "log": [], "started": None, "finished": None, "result": None, "_file": None}
    JOBS[j["id"]] = j
    for k in list(JOBS)[:-20]: del JOBS[k]
    def run():
        j["status"], j["started"] = "running", time.time()
        def prog(done, total): j["progress"] = done / total if total else 1.0
        def log(m, level=None): j["log"].append(f"{db.now()} " + (f"[{level}] " if level else "") + m)
        try:
            r = fn(prog, log)
            if isinstance(r, bytes): j["_file"], r = r, None
            j["result"], j["status"], j["progress"] = r, "done", 1.0
        except Exception as e:
            j["status"] = "failed"; log(f"ERROR: {db.explain(e)}")
        j["finished"] = time.time()
    _pool.submit(run)
    return j

def view(j, full=False):
    d = {k: v for k, v in j.items() if not k.startswith("_") and (full or k != "result")}
    el = ((j["finished"] or time.time()) - j["started"]) if j["started"] else 0
    p = j["progress"]
    d["elapsed"] = round(el, 1)
    d["eta"] = round(el * (1 - p) / p, 1) if j["status"] == "running" and p > 0 else None
    return d
