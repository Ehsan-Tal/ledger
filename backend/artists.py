"""Artist records, assignments, and reviewed duplicate transfers."""
from difflib import SequenceMatcher
import json
import re

from . import db, genres, images

ROLES = (
        "Actor", "Animator", "Author", "Comedian", "Comic artist", "Creator",
        "Developer", "Director", "Editor", "Illustrator", "Mangaka", "Musician", "Novelist",
        "Painter", "Playwright", "Poet", "Showrunner", "Writer",
        "Animation Studio", "Development Studio", "Production Studio", "Publishing Studio"
)


def role_options(c):
    row = c.execute("SELECT value FROM configuration WHERE key='artist_roles'").fetchone()
    options = list(json.loads(row[0])) if row else list(ROLES)
    known = {role.casefold() for role in options}
    assigned = sorted(
        (row[0] for row in c.execute("SELECT DISTINCT role FROM artist_role")),
        key=str.casefold,
    )
    options.extend(role for role in assigned if role.casefold() not in known)
    return options


def add_role(c, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Role name is required")
    role = value.strip()
    if len(role) > 100:
        raise ValueError("Role names must be 100 characters or fewer")
    options = role_options(c)
    if any(option.casefold() == role.casefold() for option in options):
        raise ValueError(f"Role '{role}' already exists")
    options.append(role)
    c.execute(
        "INSERT OR REPLACE INTO configuration(key,value) VALUES('artist_roles',?)",
        (json.dumps(options),),
    )
    return role

_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _color(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Color must be a six-digit hex code")
    value = value.strip()
    if not value:
        return None
    if not _HEX_COLOR.fullmatch(value):
        raise ValueError("Color must be a six-digit hex code")
    return value.lower()


def _roles(c, artist_id, options=None):
    selected = {row[0] for row in c.execute(
        "SELECT role FROM artist_role WHERE artist_id=?", (artist_id,)
    )}
    options = options if options is not None else role_options(c)
    return ([role for role in options if role in selected]
            + sorted(selected - set(options), key=str.casefold))


def _set_roles(c, artist_id, roles):
    if not isinstance(roles, list) or any(
        not isinstance(role, str) or not role.strip() for role in roles
    ):
        raise ValueError("Roles must be a list")
    selected = list(dict.fromkeys(role.strip() for role in roles))
    if not set(selected) <= set(role_options(c)):
        raise ValueError("One or more selected roles are not in the Settings role list")
    c.execute("DELETE FROM artist_role WHERE artist_id=?", (artist_id,))
    c.executemany(
        "INSERT INTO artist_role(artist_id,role) VALUES(?,?)",
        [(artist_id, role) for role in selected],
    )


def _artist(c, artist_id):
    row = c.execute("SELECT * FROM artist WHERE artist_id=?", (artist_id,)).fetchone()
    if not row:
        return None
    artist = dict(row)
    artist["roles"] = _roles(c, artist_id)
    artist.update(genres.entity_genre_data(c, "artist", artist_id))
    return artist


def list_artists(c, q="", page=1, per_page=15, view=None):
    if view is None:
        rows = c.execute("SELECT * FROM artist ORDER BY name COLLATE NOCASE").fetchall()
    else:
        from . import query
        spec = query.get_view(c, "artists", view)
        params, where = [], []
        filter_sql = query.build_filter(spec["filter"], params, fields=query.ARTIST_FIELDS)
        if filter_sql:
            where.append(filter_sql)
        order = query.build_sort(
            spec["sorts"] or [query.S("name", "asc", "last")],
            fields=query.ARTIST_FIELDS,
            tie_breaker="artist.artist_id",
        )
        sql = "SELECT artist.* FROM artist" + (" WHERE " + " AND ".join(where) if where else "")
        rows = c.execute(f"{sql} ORDER BY {order}", params).fetchall()
    if q:
        needle = q.casefold().strip()
        ranked = []
        for row in rows:
            name = row["name"].casefold()
            score = 1.0 if needle in name else SequenceMatcher(None, needle, name).ratio()
            if score >= 0.35:
                ranked.append((score, row))
        ranked.sort(key=lambda pair: (-pair[0], pair[1]["name"].casefold()))
        total = len(ranked)
        rows = [row for _, row in ranked[(page - 1) * per_page:page * per_page]]
    else:
        total = len(rows)
        rows = rows[(page - 1) * per_page:page * per_page]
    available_roles = role_options(c)
    items = []
    for row in rows:
        item = dict(row)
        item["roles"] = _roles(c, item["artist_id"], available_roles)
        item.update(genres.entity_genre_data(c, "artist", item["artist_id"]))
        cover = images.cover_info(c, "artist", item)
        item["cover"], item["cover_full"] = cover["cover"], cover["original"]
        items.append(item)
    return {"items": items, "total": total, "page": page, "per_page": per_page}


def get_artist(c, artist_id):
    artist = _artist(c, artist_id)
    if not artist:
        return None
    cover = images.cover_info(c, "artist", artist)
    artist["cover"], artist["cover_full"] = cover["cover"], cover["original"]
    artist["backlinks"] = [
        dict(row) for row in c.execute(
            """SELECT DISTINCT i.item_id, i.name FROM effective_item_artist eia
               JOIN item i ON i.item_id=eia.item_id
               WHERE eia.artist_id=? ORDER BY i.name COLLATE NATSORT""",
            (artist_id,),
        )
    ]
    return artist


def set_item_artists(c, item_id, artist_ids):
    if not isinstance(artist_ids, list) or any(not isinstance(value, str) for value in artist_ids):
        raise ValueError("Artists must be a list of IDs")
    ids = list(dict.fromkeys(artist_ids))
    if ids:
        found = {
            row[0] for row in c.execute(
                f"SELECT artist_id FROM artist WHERE artist_id IN ({','.join('?' for _ in ids)})",
                ids,
            )
        }
        if found != set(ids):
            raise ValueError("One or more selected Artists no longer exist")
    current = [
        row[0] for row in c.execute(
            "SELECT artist_id FROM item_artist WHERE item_id=? ORDER BY artist_id", (item_id,)
        )
    ]
    if current == sorted(ids):
        return
    changed_artist_ids = sorted(set(current) ^ set(ids))
    c.execute("DELETE FROM item_artist WHERE item_id=?", (item_id,))
    c.executemany("INSERT INTO item_artist(item_id, artist_id) VALUES(?,?)", [(item_id, aid) for aid in ids])
    timestamp = db.now()
    c.execute("UPDATE item SET last_modified_at=? WHERE item_id=?", (timestamp, item_id))
    if changed_artist_ids:
        c.execute(
            f"UPDATE artist SET last_modified_at=? WHERE artist_id IN ({','.join('?' for _ in changed_artist_ids)})",
            (timestamp, *changed_artist_ids),
        )


def item_artist_data(c, item_id):
    rows = c.execute(
        """SELECT a.artist_id, a.name, a.color, eia.source FROM effective_item_artist eia
           JOIN artist a ON a.artist_id=eia.artist_id
           WHERE eia.item_id=? ORDER BY a.name COLLATE NOCASE""",
        (item_id,),
    ).fetchall()
    effective_rows = [dict(row) for row in rows]
    direct_rows = [row for row in effective_rows if row["source"] == "item"]
    artist_fields = ("artist_id", "name", "color")
    return {
        "artist_ids": [row["artist_id"] for row in effective_rows],
        "artists": [{key: row[key] for key in artist_fields} for row in effective_rows],
        "artist_names": [row["name"] for row in effective_rows],
        "artist_source": rows[0]["source"] if rows else None,
        "direct_artist_ids": [row["artist_id"] for row in direct_rows],
        "direct_artists": direct_rows,
        "direct_artist_names": [row["name"] for row in direct_rows],
    }


def create_artist(c, name, item_id=None, roles=None, color=None, genre_ids=None):
    name = (name or "").strip()
    if not name:
        raise ValueError("Name is required")
    color = _color(color)
    artist_id, timestamp = db.uid(), db.now()
    c.execute(
        "INSERT INTO artist(artist_id,name,color,created_at,last_modified_at) VALUES(?,?,?,?,?)",
        (artist_id, name, color, timestamp, timestamp),
    )
    if roles is not None:
        _set_roles(c, artist_id, roles)
    if genre_ids is not None:
        genres.set_entity_genres(c, "artist", artist_id, genre_ids)
    if item_id is not None:
        if not c.execute("SELECT 1 FROM item WHERE item_id=?", (item_id,)).fetchone():
            raise ValueError("Unknown item")
        existing = [row[0] for row in c.execute(
            "SELECT artist_id FROM item_artist WHERE item_id=?", (item_id,)
        )]
        set_item_artists(c, item_id, [*existing, artist_id])
    return get_artist(c, artist_id)


def create_names(c, names):
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("New Artists must be a list of names")
    ids = []
    seen = set()
    for raw_name in names:
        name = raw_name.strip()
        folded = name.casefold()
        if not name:
            raise ValueError("Artist names cannot be empty")
        if folded in seen:
            continue
        seen.add(folded)
        row = c.execute("SELECT artist_id FROM artist WHERE name=? COLLATE NOCASE", (name,)).fetchone()
        ids.append(row[0] if row else create_artist(c, name)["artist_id"])
    return ids


def update_artist(c, artist_id, data):
    current = _artist(c, artist_id)
    if not current:
        raise ValueError("Artist not found")
    if "name" in data:
        name = (data["name"] or "").strip()
        if not name:
            raise ValueError("Name is required")
        c.execute("UPDATE artist SET name=?,last_modified_at=? WHERE artist_id=?",
                  (name, db.now(), artist_id))
    if "roles" in data:
        _set_roles(c, artist_id, data["roles"])
        c.execute("UPDATE artist SET last_modified_at=? WHERE artist_id=?", (db.now(), artist_id))
    if "genre_ids" in data:
        genres.set_entity_genres(c, "artist", artist_id, data["genre_ids"])
    if "color" in data:
        color = _color(data["color"])
        if color != current["color"]:
            c.execute("UPDATE artist SET color=?,last_modified_at=? WHERE artist_id=?",
                      (color, db.now(), artist_id))
    return get_artist(c, artist_id)


def delete_artist(c, artist_id):
    if not c.execute("SELECT 1 FROM artist WHERE artist_id=?", (artist_id,)).fetchone():
        raise ValueError("Artist not found")
    item_ids = [row[0] for row in c.execute(
        "SELECT item_id FROM effective_item_artist WHERE artist_id=?", (artist_id,)
    )]
    if item_ids:
        c.execute(f"UPDATE item SET last_modified_at=? WHERE item_id IN ({','.join('?' for _ in item_ids)})",
                  (db.now(), *item_ids))
    c.execute("DELETE FROM artist WHERE artist_id=?", (artist_id,))


def similar_artists(c):
    artists = [dict(row) for row in c.execute("SELECT artist_id,name,last_modified_at FROM artist ORDER BY name COLLATE NOCASE")]
    candidates = []
    for index, left in enumerate(artists):
        for right in artists[index + 1:]:
            score = SequenceMatcher(None, left["name"].casefold(), right["name"].casefold()).ratio()
            if score >= 0.62:
                candidates.append({"artist_a": left, "artist_b": right, "similarity": round(score, 3)})
    return sorted(candidates, key=lambda pair: (-pair["similarity"], pair["artist_a"]["name"].casefold()))


def merge_artists(c, data):
    donor_id, keeper_id = data.get("donor_id"), data.get("keeper_id")
    if not donor_id or not keeper_id or donor_id == keeper_id:
        raise ValueError("Choose two different Artists")
    donor, keeper = _artist(c, donor_id), _artist(c, keeper_id)
    if not donor or not keeper:
        raise ValueError("An Artist changed or disappeared; scan again")
    if (data.get("donor_last_modified_at") != donor["last_modified_at"]
            or data.get("keeper_last_modified_at") != keeper["last_modified_at"]):
        raise ValueError("An Artist changed after the scan; scan again")
    affected = [row[0] for row in c.execute(
        "SELECT item_id FROM effective_item_artist WHERE artist_id=?", (donor_id,)
    )]
    before = c.total_changes
    c.execute(
        """INSERT OR IGNORE INTO item_artist(item_id,artist_id)
           SELECT item_id,? FROM item_artist WHERE artist_id=?""",
        (keeper_id, donor_id),
    )
    for table, key in (("franchise_artist", "franchise_id"), ("series_artist", "series_id")):
        c.execute(
            f"INSERT OR IGNORE INTO {table}({key},artist_id) "
            f"SELECT {key},? FROM {table} WHERE artist_id=?",
            (keeper_id, donor_id),
        )
    roles = list(dict.fromkeys(_roles(c, keeper_id) + _roles(c, donor_id)))
    _set_roles(c, keeper_id, roles)
    genre_ids = list(dict.fromkeys(
        genres.entity_genre_data(c, "artist", keeper_id)["genre_ids"]
        + genres.entity_genre_data(c, "artist", donor_id)["genre_ids"]
    ))
    genres.set_entity_genres(c, "artist", keeper_id, genre_ids)
    if not keeper["color"] and donor["color"]:
        c.execute("UPDATE artist SET color=? WHERE artist_id=?", (donor["color"], keeper_id))
    if c.total_changes > before or roles:
        c.execute("UPDATE artist SET last_modified_at=? WHERE artist_id=?", (db.now(), keeper_id))
    if affected:
        c.execute(f"UPDATE item SET last_modified_at=? WHERE item_id IN ({','.join('?' for _ in affected)})",
                  (db.now(), *affected))
    if not keeper["cover_image_id"] and donor["cover_image_id"] and data.get("retain_donor_cover"):
        c.execute("UPDATE artist SET cover_image_id=?,last_modified_at=? WHERE artist_id=?",
                  (donor["cover_image_id"], db.now(), keeper_id))
    c.execute("DELETE FROM artist WHERE artist_id=?", (donor_id,))
    return {"ok": True, "items_affected": len(affected)}


def resolve_names(c, value, create_missing=False):
    """Resolve a JSON array's names by exact case-insensitive match."""
    import json

    if value in (None, ""):
        names = []
    else:
        try:
            names = json.loads(value)
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError('Artists must be a JSON array of names using straight quotes, e.g. ["James Gunn"]') from error
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError('Artists must be a JSON array of names using straight quotes, e.g. ["James Gunn"]')
    ids, created = [], []
    for raw_name in names:
        name = raw_name.strip()
        if not name:
            raise ValueError("Artist names cannot be empty")
        row = c.execute("SELECT artist_id FROM artist WHERE name=? COLLATE NOCASE", (name,)).fetchone()
        if row:
            artist_id = row[0]
        elif create_missing:
            artist_id = create_artist(c, name)["artist_id"]
            created.append(name)
        else:
            raise ValueError(f"Unknown Artist '{name}'")
        if artist_id not in ids:
            ids.append(artist_id)
    return ids, created
