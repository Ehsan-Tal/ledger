# ledger

note! run.sh runs locally for quicker tests. the Dockerfile runs the app proper
with Python 3.14; the local launcher continues to support Python 3.10+.

## Backups

Docker Compose runs a separate backup service. It creates a full backup daily
at `02:00` UTC by default. If the service starts after that time and no backup
exists for the day, it creates one immediately. Each dated ZIP contains a
SQLite-consistent database snapshot, all image files, and SHA-256 checksums.
The archive is verified (including SQLite integrity) before it replaces a
backup for that date or older backups are pruned. The newest seven dated
archives are kept.

By default, archives are written to `./backups` on the host. Change the
destination with `BACKUP_DIR` when starting Compose; for example, set it to a
mounted network-share path such as `/mnt/ledger-backups`. Mount the network
share on the Docker host first and make sure the directory exists and is
writable by UID 1000 (the container's app user). Compose fails if the chosen
destination directory is missing rather than creating it silently.
`BACKUP_TIME` changes the daily UTC time in `HH:MM` format.

```sh
docker compose up -d
docker compose logs backup
docker compose run --rm --no-deps backup python -m backend.backup verify /backups/ledger-YYYY-MM-DD.zip
```

The scheduler logs a success only after creating and verifying an archive.
`verify` can be run at any time and exits nonzero if the ZIP, any checksum, or
the database integrity check fails.

To restore, stop the app first so it cannot write to the database, then restore
an explicitly selected dated archive. The command validates the archive before
changing data; the old database and images are preserved under a
`.pre-restore-*` directory in the Docker data volume.

```sh
docker compose stop ddledger
docker compose run --rm --no-deps backup python -m backend.backup restore --backup /backups/ledger-YYYY-MM-DD.zip --yes
docker compose up -d ddledger
```

Keep the backup destination on separate storage from the Docker data volume.
For stronger redundancy, point `BACKUP_DIR` at an independently mounted or
remote-backed share, and periodically copy verified archives offsite.

Solution to my need to mark or make a record what I watched/read/listened to/did/played/did in a way much faster than making it in Notion and much prettier than using the terminal. (posters and local networks)

This is claude's handiwork. I've made ones before, and they worked which is why I bring lots of data to it. Will have to decouple the database since in case I hand in poorly thought out instructions, or delete the data myself.

The page is separated into 4 tabs. Library contains sections for the main activity types and can group items by finished status and subtype; configure group levels and order in section Machinery. Tooling groups tool records into one section per subtype and keeps records without a subtype under Uncategorized. Collections contains franchises, series, and Artists. Artists have selectable roles, including Novelist, and an optional custom hex color for their chips. Role values are not restricted by the database, so adding future choices does not require a database migration. Artists assigned to a Franchise are inherited by its Series and Items unless a Series or Item has its own Artists; direct assignments override inherited ones. Artist cards have their own covers and list associated items, including inherited associations. Items have major types (defines the mode of interaction) and subtypes which deal more in grouping similar attributes, e.g., movies, comics, outdoor activities. Items can also have a signed origin year (negative values are BCE; zero is displayed as 0).

Genre choices are managed in Settings and can be assigned to Items, Franchises, Series, and Artists. An Item with no direct Genres inherits from its Series, then its Franchise, then its effective assigned Artists; choosing Genres directly overrides inheritance. Genre is available in view filters, sorting, and grouping.

Settings also lets you add Artist roles and item subtypes linked to a Type.

Settings includes an image cleanup scan for orphaned files, unused or missing image records, and pixel-identical duplicates. Select candidates individually or by category; duplicate cleanup redirects cover references to a keeper image before removing the duplicate.

Settings job logs are open by default and show timestamped, color-coded entries with per-job record and file counts.

Returning to Sections, each has Views which further discern the items on display via queries built by filters and options and sorted in ways the user can modify but that do have defaults. View 1, seeing/recently so. View 2, finished. View 3, default no filters. View 4, Lapsed. View 5, the items of View 1 that are next in line in their series. View 6, potential ones (helpful for randomized pickings). The wheel starts with Potential enabled and supports grouped AND/OR conditions for Potential, Active, Finished, Latest, Reminder, Subtype, Series, origin year, and searchable Artist selections (including empty/not-empty). Its Unfinished items preset matches items with a Latest date and no Finished date. Filters are saved per section, and matching covers load in the background.

Each item has a card to let the user modify values and take actions, like adding a sequel, making a franchise or series out of it, etc. Year can be sorted and filtered (including ranges), and effective Artist assignments can filter sections and the wheel. CSV item transfers include the year and directly assigned Artist names as a JSON array in one cell (inherited Artists are not exported as direct assignments); absent columns leave existing values unchanged.

One action a press can have depending on sections- googling "When is X coming out?".

Lots more stuff. Lots more to be done. Really have to work on defining everything with names to reduce inference and inefficient token usage. Ideally too, using the Claude Desktop app so I can cowork more effectively.

The frontend is a travesty, and several features seem easy enough to add in- and I'd rather save tokens for the annoying to implement.

It's hosted using docker and it's just very fun!
