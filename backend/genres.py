"""Genre catalog, direct assignments, and inherited item genres."""
from . import db

ENTITIES = {
    "item": ("item_genre", "item_id"),
    "franchise": ("franchise_genre", "franchise_id"),
    "series": ("series_genre", "series_id"),
    "artist": ("artist_genre", "artist_id"),
}


def list_genres(c):
    return [dict(row) for row in c.execute("SELECT genre_id,name FROM genre ORDER BY name COLLATE NATSORT")]


def create_genre(c, name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Genre name is required")
    name = name.strip()
    if len(name) > 100:
        raise ValueError("Genre names must be 100 characters or fewer")
    if any(row[0].casefold() == name.casefold() for row in c.execute("SELECT name FROM genre")):
        raise ValueError(f"Genre '{name}' already exists")
    genre_id = db.uid()
    c.execute("INSERT INTO genre(genre_id,name) VALUES(?,?)", (genre_id, name))
    return {"genre_id": genre_id, "name": name}


def _validate_ids(c, genre_ids):
    if not isinstance(genre_ids, list) or any(not isinstance(value, str) or not value for value in genre_ids):
        raise ValueError("Genres must be a list of IDs")
    ids = list(dict.fromkeys(genre_ids))
    if ids:
        found = {
            row[0] for row in c.execute(
                f"SELECT genre_id FROM genre WHERE genre_id IN ({','.join('?' for _ in ids)})", ids,
            )
        }
        if found != set(ids):
            raise ValueError("One or more selected Genres no longer exist")
    return ids


def set_entity_genres(c, entity, entity_id, genre_ids):
    if entity not in ENTITIES:
        raise ValueError("Unsupported Genre assignment target")
    ids = _validate_ids(c, genre_ids)
    table, key = ENTITIES[entity]
    current = [row[0] for row in c.execute(
        f"SELECT genre_id FROM {table} WHERE {key}=? ORDER BY genre_id", (entity_id,)
    )]
    if current == sorted(ids):
        return False
    c.execute(f"DELETE FROM {table} WHERE {key}=?", (entity_id,))
    c.executemany(
        f"INSERT INTO {table}({key},genre_id) VALUES(?,?)",
        [(entity_id, genre_id) for genre_id in ids],
    )
    if entity == "item":
        c.execute("UPDATE item SET last_modified_at=? WHERE item_id=?", (db.now(), entity_id))
    elif entity == "artist":
        c.execute("UPDATE artist SET last_modified_at=? WHERE artist_id=?", (db.now(), entity_id))
    return True


def _rows(c, sql, params):
    return [dict(row) for row in c.execute(sql, params)]


def entity_genre_data(c, entity, entity_id):
    if entity not in ENTITIES:
        raise ValueError("Unsupported Genre assignment target")
    table, key = ENTITIES[entity]
    rows = _rows(c, f"""SELECT g.genre_id,g.name FROM {table} eg
        JOIN genre g ON g.genre_id=eg.genre_id WHERE eg.{key}=? ORDER BY g.name COLLATE NATSORT""", (entity_id,))
    return {"genre_ids": [row["genre_id"] for row in rows], "genre_names": [row["name"] for row in rows]}


def item_genre_data(c, item_id):
    direct = entity_genre_data(c, "item", item_id)
    effective = _rows(c, """SELECT DISTINCT g.genre_id,g.name,eig.source FROM effective_item_genre eig
        JOIN genre g ON g.genre_id=eig.genre_id WHERE eig.item_id=? ORDER BY g.name COLLATE NATSORT""", (item_id,))
    return {
        **direct,
        "direct_genre_ids": direct["genre_ids"],
        "direct_genre_names": direct["genre_names"],
        "effective_genre_ids": [row["genre_id"] for row in effective],
        "effective_genre_names": [row["name"] for row in effective],
        "genre_source": effective[0]["source"] if effective else None,
    }


def collect_item_parent_genres(c, series_id=None, franchise_id=None, artist_ids=None):
    artist_ids = _validate_artist_ids(c, [] if artist_ids is None else artist_ids)
    if series_id:
        series = c.execute("SELECT franchise_id FROM series WHERE series_id=?", (series_id,)).fetchone()
        if not series:
            raise ValueError("Selected Series no longer exists")
        if franchise_id and franchise_id != series[0]:
            raise ValueError("The selected Series does not belong to that Franchise")
        franchise_id = series[0]
        inherited = entity_genre_data(c, "series", series_id)["genre_ids"]
        if inherited:
            return {"genre_ids": inherited}
    if franchise_id:
        if not c.execute("SELECT 1 FROM franchise WHERE franchise_id=?", (franchise_id,)).fetchone():
            raise ValueError("Selected Franchise no longer exists")
        inherited = entity_genre_data(c, "franchise", franchise_id)["genre_ids"]
        if inherited:
            return {"genre_ids": inherited}
    if not artist_ids and series_id:
        artist_ids = [row[0] for row in c.execute(
            "SELECT artist_id FROM series_artist WHERE series_id=? ORDER BY artist_id", (series_id,)
        )]
    if not artist_ids and franchise_id:
        artist_ids = [row[0] for row in c.execute(
            "SELECT artist_id FROM franchise_artist WHERE franchise_id=? ORDER BY artist_id", (franchise_id,)
        )]
    if not artist_ids:
        return {"genre_ids": []}
    rows = _rows(c, f"""SELECT DISTINCT g.genre_id,g.name FROM artist_genre ag
        JOIN genre g ON g.genre_id=ag.genre_id
        WHERE ag.artist_id IN ({','.join('?' for _ in artist_ids)})
        ORDER BY g.name COLLATE NATSORT""", artist_ids)
    return {"genre_ids": [row["genre_id"] for row in rows]}


def _validate_artist_ids(c, artist_ids):
    if not isinstance(artist_ids, list) or any(not isinstance(value, str) or not value for value in artist_ids):
        raise ValueError("Artists must be a list of IDs")
    ids = list(dict.fromkeys(artist_ids))
    if ids:
        found = {
            row[0] for row in c.execute(
                f"SELECT artist_id FROM artist WHERE artist_id IN ({','.join('?' for _ in ids)})", ids,
            )
        }
        if found != set(ids):
            raise ValueError("One or more selected Artists no longer exist")
    return ids
