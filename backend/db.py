"""Model layer: connection, ids, dates, migrations, seeds."""
import sqlite3, uuid
import datetime as dt
from pathlib import Path

DB_PATH = Path("data/ledger.db")
FMT = "%Y-%m-%dT%H:%M:%S.%fZ"

def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime(FMT)

def uid() -> str:
    return str(uuid.uuid4())

def to_iso(v):
    """Attempt to convert a given value to the canonical UTC format. Empty -> None."""
    if v in (None, ""):
        return None
    s = str(v).strip()
    for f in (FMT, "%d-%m-%Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%d/%m/%Y"):
        try:
            d = dt.datetime.strptime(s, f)
            return d.strftime(FMT)
        except ValueError:
            pass
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo:
            d = d.astimezone(dt.timezone.utc)
        return d.strftime(FMT)
    except ValueError:
        raise ValueError(f"Unrecognised date: {v!r}")

def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c

# Append-only list; PRAGMA user_version tracks how many have run.
MIGRATIONS = ["""
CREATE TABLE type(type_id TEXT PRIMARY KEY,
  name TEXT NOT NULL CHECK(name IN('reading','daily','doing','watching','listening')),
  past_word TEXT, gerundive_word TEXT);
CREATE TABLE subtype(subtype_id TEXT PRIMARY KEY,
  type_id TEXT REFERENCES type(type_id) ON DELETE SET NULL,
  name TEXT NOT NULL, unit TEXT, subunit TEXT, UNIQUE(type_id, name));
CREATE TABLE image(image_id TEXT PRIMARY KEY, storage_key TEXT NOT NULL, thumb_key TEXT,
  mime_type TEXT NOT NULL, width INTEGER, height INTEGER, file_size INTEGER, source_url TEXT,
  checksum TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL);
CREATE TABLE franchise(franchise_id TEXT PRIMARY KEY, name TEXT NOT NULL,
  cover_image_id TEXT REFERENCES image(image_id) ON DELETE SET NULL,
  finalized INTEGER DEFAULT 0 CHECK(finalized IN (0,1)));
CREATE TABLE series(series_id TEXT PRIMARY KEY, name TEXT NOT NULL,
  cover_image_id TEXT REFERENCES image(image_id) ON DELETE SET NULL,
  subtype_id TEXT REFERENCES subtype(subtype_id) ON DELETE SET NULL,
  type_id TEXT REFERENCES type(type_id) ON DELETE SET NULL,
  franchise_id TEXT REFERENCES franchise(franchise_id) ON DELETE CASCADE);
CREATE INDEX ix_series_franchise ON series(franchise_id);
CREATE TABLE item(item_id TEXT PRIMARY KEY, name TEXT,
  type_id TEXT REFERENCES type(type_id) ON DELETE SET NULL,
  subtype_id TEXT REFERENCES subtype(subtype_id) ON DELETE SET NULL,
  franchise_id TEXT REFERENCES franchise(franchise_id) ON DELETE SET NULL,
  series_id TEXT REFERENCES series(series_id) ON DELETE SET NULL,
  cover_image_id TEXT REFERENCES image(image_id) ON DELETE SET NULL,
  latest TEXT, started TEXT, finished TEXT, dated TEXT,
  previous_item_id TEXT REFERENCES item(item_id) ON DELETE SET NULL,
  next_item_id TEXT REFERENCES item(item_id) ON DELETE SET NULL,
  active INTEGER DEFAULT 1 CHECK(active IN (0,1)),
  consumable INTEGER DEFAULT 1 CHECK(consumable IN (0,1)),
  measurable INTEGER DEFAULT 1 CHECK(measurable IN (0,1)),
  link TEXT, repeat INTEGER NOT NULL DEFAULT 0 CHECK(repeat >= 0),
  increment INTEGER, cumulative INTEGER, total INTEGER,
  created_at TEXT, last_modified_at TEXT);
CREATE INDEX ix_item_list ON item(type_id, finished, latest);
CREATE INDEX ix_item_franchise ON item(franchise_id);
CREATE INDEX ix_item_series ON item(series_id);
CREATE TABLE item_events(item_event_id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL REFERENCES item(item_id) ON DELETE CASCADE,
  occurred_at TEXT NOT NULL, event_message TEXT NOT NULL,
  note TEXT CHECK(note IS NULL OR length(note) <= 140), note_added_at TEXT NOT NULL);
CREATE INDEX ix_event_item ON item_events(item_id, occurred_at);
CREATE TABLE item_history(item_history_id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL REFERENCES item(item_id) ON DELETE CASCADE,
  latest TEXT, started TEXT, finished TEXT, created_at TEXT, restored_at TEXT);
CREATE TABLE configuration(key TEXT PRIMARY KEY, value TEXT);
"""]

def _unique_names(c):
    """Names of items, franchises and series are unique (case-insensitive). Existing duplicates get ' (2)', ' (3)'... suffixes."""
    for t, k in (("item", "item_id"), ("franchise", "franchise_id"), ("series", "series_id")):
        used = set()
        for r in c.execute(f"SELECT {k}, name FROM {t} WHERE name IS NOT NULL ORDER BY rowid").fetchall():
            n, name = 1, r[1]
            while name.lower() in used:
                n += 1; name = f"{r[1]} ({n})"
            used.add(name.lower())
            if name != r[1]: c.execute(f"UPDATE {t} SET name=? WHERE {k}=?", (name, r[0]))
        c.execute(f"CREATE UNIQUE INDEX ux_{t}_name ON {t}(name COLLATE NOCASE)")

MIGRATIONS.append(_unique_names)

def explain(e):
    s = str(e)
    return "That name is already in use" if "UNIQUE constraint failed" in s and "name" in s else s

TYPES = {"reading": ("read", "reading"), "daily": ("continued with", "continuing with"),
         "doing": ("did", "doing"), "watching": ("watched", "watching"),
         "listening": ("listened", "listening")}
SUBTYPES = {  # name: (unit, subunit)
 "reading": {"Short Stories": (None, None), "Novels": ("Novel", "Pages"), "Books": ("Book", "Pages"),
   "Epics": ("Epic", "Pages"), "Comics": ("Volume", "Issue"), "Comic Serials": (None, None),
   "Manga": ("Volume", "Issue"), "News": ("Newspaper", "Article"), "Poems": (None, None),
   "Reports": (None, None), "Plays": ("Play", "Act")},
 "daily": {"Daily Game": (None, None), "Newspaper": (None, None),
   "Substack": ("Substack", "Article"), "News Aggregator": (None, None)},
 "doing": {"Video Games": ("Game", "Hours"), "Outdoor activity": (None, None), "Indoor activity": (None, None)},
 "watching": {"TV Series": ("Season", "Episode"), "Cartoons": ("Season", "Episode"),
   "Anime": ("Season", "Episode"), "Movies": (None, None), "Short Films": (None, None),
   "Plays": ("Play", "Act"), "Documentaries": (None, None),
   "Paintings and similar visual stills": (None, None)},
 "listening": {"Albums": (None, None), "Podcasts": ("Season", "Episode")},
}

def init():
    c = connect()
    v = c.execute("PRAGMA user_version").fetchone()[0]
    for i, script in enumerate(MIGRATIONS[v:], start=v):
        c.executescript(script) if isinstance(script, str) else script(c)
        c.execute(f"PRAGMA user_version = {i + 1}")
    if not c.execute("SELECT 1 FROM type").fetchone():
        for n, (p, g) in TYPES.items():
            tid = uid()
            c.execute("INSERT INTO type VALUES(?,?,?,?)", (tid, n, p, g))
            for sn, (u, su) in SUBTYPES[n].items():
                c.execute("INSERT INTO subtype VALUES(?,?,?,?,?)", (uid(), tid, sn, u, su))
    c.commit(); c.close()
