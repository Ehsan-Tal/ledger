"""Model layer: connection, ids, dates, migrations, seeds."""
import re, sqlite3, uuid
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

_DIGITS = re.compile(r"(\d+)")

def natural_key(s):
    """'Vol. 10' sorts after 'Vol. 9': runs of digits compare as whole numbers, text compares case-insensitively."""
    return [int(p) if i % 2 else p for i, p in enumerate(_DIGITS.split((s or "").casefold()))]

def natural_cmp(a, b):
    ka, kb = natural_key(a), natural_key(b)
    return (ka > kb) - (ka < kb)

def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.create_collation("NATSORT", natural_cmp)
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

def _series_order(c):
    """Series own an ordered item list (series_item). The manual previous/next item columns are dropped with their values."""
    import re
    from . import ordering
    c.commit(); c.execute("PRAGMA foreign_keys=OFF")  # needed to rebuild the item table without cascading deletes
    c.execute("""CREATE TABLE series_item(series_id TEXT NOT NULL REFERENCES series(series_id) ON DELETE CASCADE,
        item_id TEXT NOT NULL UNIQUE REFERENCES item(item_id) ON DELETE CASCADE, position INTEGER NOT NULL, PRIMARY KEY(series_id, item_id))""")
    c.execute("CREATE INDEX ix_series_item ON series_item(series_id, position)")
    for (sid,) in c.execute("SELECT series_id FROM series").fetchall():  # backfill: oldest first, same placement rules as live inserts
        order = []
        for iid, name, sub in c.execute("SELECT i.item_id, i.name, s.name FROM item i LEFT JOIN subtype s ON s.subtype_id=i.subtype_id WHERE i.series_id=? ORDER BY i.created_at, i.rowid", (sid,)).fetchall():
            n = ordering.number(name, sub)
            order.insert(ordering.position([m for _, m in order], n), (iid, n))
        c.executemany("INSERT INTO series_item VALUES(?,?,?)", [(sid, iid, k) for k, (iid, _) in enumerate(order)])
    ddl = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='item'").fetchone()[0]
    idx = [r[0] for r in c.execute("SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='item' AND sql IS NOT NULL")]
    new = re.sub(r"\s*(?:previous|next)_item_id\s+TEXT\s+REFERENCES\s+item\(item_id\)\s+ON\s+DELETE\s+SET\s+NULL\s*,?", "", ddl)
    new = re.sub(r'^CREATE TABLE\s+"?item"?\s*\(', "CREATE TABLE item_new(", new, count=1)
    if "previous_item_id" in new or "next_item_id" in new or "item_new" not in new: raise RuntimeError("Could not rewrite the item table definition")
    keep = ",".join(r[1] for r in c.execute("PRAGMA table_info(item)").fetchall() if r[1] not in ("previous_item_id", "next_item_id"))
    c.execute(new); c.execute(f"INSERT INTO item_new({keep}) SELECT {keep} FROM item")
    c.execute("DROP TABLE item"); c.execute("ALTER TABLE item_new RENAME TO item")
    for s in idx: c.execute(s)
    c.commit(); c.execute("PRAGMA foreign_keys=ON")

MIGRATIONS.append(_series_order)
MIGRATIONS.append("ALTER TABLE item ADD COLUMN reminder TEXT;")  # a date like finished/latest/started
MIGRATIONS.append("UPDATE configuration SET value='150' WHERE key LIKE 'card_size:%' AND value='250';")  # the small card option is now 150

def _tools_type(c):
    """Adds the 'tools' type. The type table's CHECK lists the allowed names, so the table is rebuilt (foreign keys off, as for item)."""
    c.commit(); c.execute("PRAGMA foreign_keys=OFF")
    ddl = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='type'").fetchone()[0]
    new = re.sub(r'^CREATE TABLE\s+"?type"?\s*\(', "CREATE TABLE type_new(", ddl.replace("'listening'", "'listening','tools'", 1), count=1)
    if "'tools'" not in new or "type_new" not in new: raise RuntimeError("Could not rewrite the type table definition")
    cols = ",".join(r[1] for r in c.execute("PRAGMA table_info(type)").fetchall())
    c.execute(new); c.execute(f"INSERT INTO type_new({cols}) SELECT {cols} FROM type")
    c.execute("DROP TABLE type"); c.execute("ALTER TABLE type_new RENAME TO type")
    if c.execute("SELECT 1 FROM type").fetchone():  # existing data; a brand-new database gets all its types from the seed
        tid, (past, ger) = uid(), TYPES["tools"]
        c.execute("INSERT INTO type VALUES(?,?,?,?)", (tid, "tools", past, ger))
        for n, (u, su) in SUBTYPES["tools"].items(): c.execute("INSERT INTO subtype VALUES(?,?,?,?,?)", (uid(), tid, n, u, su))
    c.commit(); c.execute("PRAGMA foreign_keys=ON")

MIGRATIONS.append(_tools_type)

def _tooling_subtypes(c):
    row = c.execute("SELECT type_id FROM type WHERE name='tools'").fetchone()
    if not row: return
    c.executemany("INSERT OR IGNORE INTO subtype VALUES(?,?,?,?,?)",
                  [(uid(), row[0], name, None, None) for name in ("Terminal", "Visual Studio Code")])

MIGRATIONS.append(_tooling_subtypes)

def _potential_items(c):
    c.execute("ALTER TABLE item ADD COLUMN potential INTEGER NOT NULL DEFAULT 0 CHECK(potential IN (0,1))")

MIGRATIONS.append(_potential_items)

def _artists_and_year(c):
    c.execute("ALTER TABLE item ADD COLUMN year INTEGER")
    c.execute("CREATE INDEX ix_item_year ON item(year)")
    c.execute("""CREATE TABLE artist(
        artist_id TEXT PRIMARY KEY,
        name TEXT NOT NULL COLLATE NOCASE UNIQUE,
        cover_image_id TEXT REFERENCES image(image_id) ON DELETE SET NULL,
        created_at TEXT NOT NULL,
        last_modified_at TEXT NOT NULL)""")
    c.execute("""CREATE TABLE item_artist(
        item_id TEXT NOT NULL REFERENCES item(item_id) ON DELETE CASCADE,
        artist_id TEXT NOT NULL REFERENCES artist(artist_id) ON DELETE CASCADE,
        PRIMARY KEY(item_id, artist_id))""")
    c.execute("CREATE INDEX ix_item_artist_artist ON item_artist(artist_id, item_id)")

MIGRATIONS.append(_artists_and_year)

#the enum for artists
def _artist_inheritance(c):
    c.execute("""CREATE TABLE artist_role(
        artist_id TEXT NOT NULL REFERENCES artist(artist_id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK(role IN (
            'Actor', 'Animator', 'Author', 'Comedian', 'Comic artist', 'Creator',
            'Developer', 'Director', 'Editor', 'Illustrator', 'Mangaka', 'Musician',
            'Painter', 'Playwright', 'Poet', 'Showrunner', 'Writer',
            'Animation Studio', 'Development Studio', 'Production Studio', 'Publishing Studio')),
        PRIMARY KEY(artist_id, role))""")
    for kind, table, key in (
        ("franchise", "franchise_artist", "franchise_id"),
        ("series", "series_artist", "series_id"),
    ):
        c.execute(f"""CREATE TABLE {table}(
            {key} TEXT NOT NULL REFERENCES {kind}({key}) ON DELETE CASCADE,
            artist_id TEXT NOT NULL REFERENCES artist(artist_id) ON DELETE CASCADE,
            PRIMARY KEY({key}, artist_id))""")
        c.execute(f"CREATE INDEX ix_{table}_artist ON {table}(artist_id, {key})")
    c.execute("""CREATE VIEW effective_item_artist AS
        SELECT i.item_id, ia.artist_id, 'item' AS source
        FROM item i JOIN item_artist ia ON ia.item_id=i.item_id
        UNION ALL
        SELECT i.item_id, sa.artist_id, 'series' AS source
        FROM item i JOIN series_artist sa ON sa.series_id=i.series_id
        WHERE NOT EXISTS(SELECT 1 FROM item_artist ia WHERE ia.item_id=i.item_id)
        UNION ALL
        SELECT i.item_id, fa.artist_id, 'franchise' AS source
        FROM item i
        LEFT JOIN series se ON se.series_id=i.series_id
        JOIN franchise_artist fa ON fa.franchise_id=COALESCE(se.franchise_id,i.franchise_id)
        WHERE NOT EXISTS(SELECT 1 FROM item_artist ia WHERE ia.item_id=i.item_id)
          AND NOT EXISTS(SELECT 1 FROM series_artist sa WHERE sa.series_id=i.series_id)""")

MIGRATIONS.append(_artist_inheritance)

def _artist_colors(c):
    hex_pattern = "'#[0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f][0-9A-Fa-f]'"
    c.execute(
        "ALTER TABLE artist ADD COLUMN color TEXT "
        f"CHECK(color IS NULL OR (length(color)=7 AND color GLOB {hex_pattern}))"
    )

MIGRATIONS.append(_artist_colors)

def _unrestrict_artist_roles(c):
    c.execute("""CREATE TABLE artist_role_new(
        artist_id TEXT NOT NULL REFERENCES artist(artist_id) ON DELETE CASCADE,
        role TEXT NOT NULL,
        PRIMARY KEY(artist_id, role))""")
    c.execute("INSERT INTO artist_role_new SELECT artist_id, role FROM artist_role")
    c.execute("DROP TABLE artist_role")
    c.execute("ALTER TABLE artist_role_new RENAME TO artist_role")

MIGRATIONS.append(_unrestrict_artist_roles)

def _remove_franchise_finalized(c):
    c.commit(); c.execute("PRAGMA foreign_keys=OFF")
    c.execute("""CREATE TABLE franchise_new(
        franchise_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        cover_image_id TEXT REFERENCES image(image_id) ON DELETE SET NULL)""")
    c.execute("""INSERT INTO franchise_new(franchise_id, name, cover_image_id)
        SELECT franchise_id, name, cover_image_id FROM franchise""")
    c.execute("DROP TABLE franchise")
    c.execute("ALTER TABLE franchise_new RENAME TO franchise")
    c.execute("CREATE UNIQUE INDEX ux_franchise_name ON franchise(name COLLATE NOCASE)")
    c.commit(); c.execute("PRAGMA foreign_keys=ON")

MIGRATIONS.append(_remove_franchise_finalized)

def _genres(c):
    c.execute("CREATE TABLE genre(genre_id TEXT PRIMARY KEY, name TEXT NOT NULL)")
    for entity, key in (("item", "item_id"), ("franchise", "franchise_id"),
                        ("series", "series_id"), ("artist", "artist_id")):
        table = f"{entity}_genre"
        c.execute(f"""CREATE TABLE {table}(
            {key} TEXT NOT NULL REFERENCES {entity}({key}) ON DELETE CASCADE,
            genre_id TEXT NOT NULL REFERENCES genre(genre_id) ON DELETE CASCADE,
            PRIMARY KEY({key}, genre_id))""")
        c.execute(f"CREATE INDEX ix_{table}_genre ON {table}(genre_id, {key})")
    c.executemany(
        "INSERT INTO genre(genre_id,name) VALUES(?,?)",
        [(uid(), name) for name in (
            "Action", "Horror", "Sci-fi", "Comedy", "Fantasy", "Mystery", "Management", "Sandbox",
        )],
    )
    c.execute("""CREATE VIEW effective_item_genre AS
        SELECT ig.item_id, ig.genre_id, 'item' AS source
        FROM item_genre ig
        UNION ALL
        SELECT i.item_id, sg.genre_id, 'series' AS source
        FROM item i JOIN series se ON se.series_id=i.series_id
        JOIN series_genre sg ON sg.series_id=se.series_id
        WHERE NOT EXISTS(SELECT 1 FROM item_genre ig WHERE ig.item_id=i.item_id)
        UNION ALL
        SELECT i.item_id, fg.genre_id, 'franchise' AS source
        FROM item i LEFT JOIN series se ON se.series_id=i.series_id
        JOIN franchise_genre fg ON fg.franchise_id=COALESCE(se.franchise_id,i.franchise_id)
        WHERE NOT EXISTS(SELECT 1 FROM item_genre ig WHERE ig.item_id=i.item_id)
          AND NOT EXISTS(SELECT 1 FROM series_genre sg WHERE sg.series_id=i.series_id)
        UNION ALL
        SELECT DISTINCT i.item_id, ag.genre_id, 'artist' AS source
        FROM item i
        JOIN effective_item_artist eia ON eia.item_id=i.item_id
        JOIN artist_genre ag ON ag.artist_id=eia.artist_id
        WHERE NOT EXISTS(SELECT 1 FROM item_genre ig WHERE ig.item_id=i.item_id)
          AND NOT EXISTS(SELECT 1 FROM series_genre sg WHERE sg.series_id=i.series_id)
          AND NOT EXISTS(SELECT 1 FROM franchise_genre fg
              WHERE fg.franchise_id=COALESCE((SELECT se.franchise_id FROM series se WHERE se.series_id=i.series_id),i.franchise_id))""")

MIGRATIONS.append(_genres)

def _subitems(c):
    # Existing items defaulted both flags on; preserve the consumable meaning.
    c.execute("UPDATE item SET measurable=0 WHERE consumable=1 AND measurable=1")
    for column in ("increment", "cumulative", "total"):
        c.execute(f"ALTER TABLE item DROP COLUMN {column}")
    c.execute("""CREATE TABLE subitem(
        id INTEGER PRIMARY KEY NOT NULL,
        position INTEGER NOT NULL DEFAULT 0,
        name TEXT CHECK(name IS NULL OR length(name)<=100),
        latest TEXT,
        note TEXT CHECK(note IS NULL OR length(note)<=280),
        link TEXT,
        created TEXT NOT NULL,
        item_id TEXT NOT NULL REFERENCES item(item_id) ON DELETE CASCADE,
        cover_id TEXT REFERENCES image(image_id) ON DELETE SET NULL)""")
    c.execute("CREATE INDEX ix_subitem_item_position ON subitem(item_id, position, id)")
    c.execute("""CREATE TRIGGER item_flags_insert BEFORE INSERT ON item
        WHEN NEW.consumable=1 AND NEW.measurable=1
        BEGIN SELECT RAISE(ABORT, 'An item cannot be both consumable and measurable'); END""")
    c.execute("""CREATE TRIGGER item_flags_update BEFORE UPDATE OF consumable, measurable ON item
        WHEN NEW.consumable=1 AND NEW.measurable=1
        BEGIN SELECT RAISE(ABORT, 'An item cannot be both consumable and measurable'); END""")

MIGRATIONS.append(_subitems)

def _exclusive_status_flags(c):
    c.execute("UPDATE item SET potential=0 WHERE active=1 AND potential=1")
    c.execute("""CREATE TRIGGER item_status_flags_insert AFTER INSERT ON item
        WHEN NEW.active=1 AND NEW.potential=1
        BEGIN UPDATE item SET potential=0 WHERE item_id=NEW.item_id; END""")
    c.execute("""CREATE TRIGGER item_status_flags_update AFTER UPDATE OF active, potential ON item
        WHEN NEW.active=1 AND NEW.potential=1
        BEGIN UPDATE item SET potential=0 WHERE item_id=NEW.item_id; END""")

MIGRATIONS.append(_exclusive_status_flags)

def _subitem_air_date(c):
    c.execute("ALTER TABLE subitem ADD COLUMN air_date TEXT")

MIGRATIONS.append(_subitem_air_date)

def explain(e):
    s = str(e)
    return "That name is already in use" if "UNIQUE constraint failed" in s and "name" in s else s

TYPES = {"reading": ("read", "reading"), "daily": ("continued with", "continuing with"),
         "doing": ("did", "doing"), "watching": ("watched", "watching"),
         "listening": ("listened", "listening"), "tools": ("used", "using")}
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
 "tools": {n: (None, None) for n in ("Desktop", "Browser", "Phone", "Identity", "Accounts", "Terminal", "Visual Studio Code")},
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
