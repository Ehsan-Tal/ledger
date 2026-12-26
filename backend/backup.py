"""Daily, verifiable full-data backups for DD Ledger."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile

FORMAT_VERSION = 1
RETENTION_DAYS = 7


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        _update_digest(digest, source)
    return digest.hexdigest()


def _update_digest(digest, source):
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)


def _check_database(path):
    connection = sqlite3.connect(path)
    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise ValueError(f"Database integrity check failed: {result}")
    finally:
        connection.close()


def verify_backup(archive):
    """Validate archive structure, member checksums, and SQLite integrity."""
    archive = Path(archive)
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            if len(names) != len(set(names)):
                raise ValueError("Backup contains duplicate archive paths")
            if "manifest.json" not in names or "ledger.db" not in names:
                raise ValueError("Backup is missing its manifest or database")
            manifest = json.loads(bundle.read("manifest.json"))
            if manifest.get("format_version") != FORMAT_VERSION:
                raise ValueError("Unsupported backup format")
            expected = manifest.get("checksums")
            if not isinstance(expected, dict) or set(expected) != set(names) - {"manifest.json"}:
                raise ValueError("Backup manifest does not match archive contents")
            for name, checksum in expected.items():
                if name != "ledger.db" and (
                    not name.startswith("images/")
                    or not name[7:]
                    or Path(name).name != name[7:]
                ):
                    raise ValueError(f"Unexpected backup path: {name}")
                digest = hashlib.sha256()
                with bundle.open(name) as member:
                    _update_digest(digest, member)
                if digest.hexdigest() != checksum:
                    raise ValueError(f"Checksum mismatch: {name}")
            with tempfile.TemporaryDirectory() as temporary:
                database = Path(temporary) / "ledger.db"
                with bundle.open("ledger.db") as source, database.open("wb") as target:
                    shutil.copyfileobj(source, target)
                _check_database(database)
            return manifest
    except (OSError, zipfile.BadZipFile, json.JSONDecodeError, KeyError) as error:
        raise ValueError(f"Could not verify backup {archive}: {error}") from error


def _archive_members(data_dir, database_snapshot):
    members = {"ledger.db": database_snapshot}
    image_dir = data_dir / "images"
    if image_dir.is_symlink():
        raise ValueError(f"Refusing to back up image directory symlink: {image_dir}")
    if image_dir.exists():
        for image in image_dir.iterdir():
            if image.is_symlink():
                raise ValueError(f"Refusing to back up image symlink: {image}")
            if image.is_file():
                members[f"images/{image.name}"] = image
    return members


def create_backup(data_dir, backup_dir, day=None, retention=RETENTION_DAYS):
    """Write and verify one dated backup, then prune older dated backups."""
    data_dir, backup_dir = Path(data_dir), Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    day = day or dt.datetime.now(dt.timezone.utc).date()
    destination = backup_dir / f"ledger-{day.isoformat()}.zip"
    if not (data_dir / "ledger.db").is_file():
        raise FileNotFoundError(f"Database not found: {data_dir / 'ledger.db'}")
    with tempfile.TemporaryDirectory() as workspace:
        snapshot = Path(workspace) / "ledger.db"
        source = sqlite3.connect(data_dir / "ledger.db")
        target = sqlite3.connect(snapshot)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        _check_database(snapshot)
        members = _archive_members(data_dir, snapshot)
        checksums = {name: _sha256(path) for name, path in members.items()}
        manifest = {
            "app": "ddledger",
            "format_version": FORMAT_VERSION,
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "checksums": checksums,
        }

        fd, temporary_name = tempfile.mkstemp(prefix=".ledger-backup-", suffix=".zip", dir=backup_dir)
        os.close(fd)
        temporary_archive = Path(temporary_name)
        try:
            with zipfile.ZipFile(temporary_archive, "w", zipfile.ZIP_DEFLATED) as bundle:
                for name, path in members.items():
                    bundle.write(path, name)
                bundle.writestr("manifest.json", json.dumps(manifest, sort_keys=True))
            verify_backup(temporary_archive)
            os.replace(temporary_archive, destination)
        finally:
            temporary_archive.unlink(missing_ok=True)

    _prune_backups(backup_dir, retention)
    return destination


def _prune_backups(backup_dir, retention):
    candidates = sorted(
        (path for path in backup_dir.glob("ledger-????-??-??.zip")
         if _is_backup_date(path)),
        reverse=True,
    )
    for old in candidates[retention:]:
        old.unlink()


def _is_backup_date(path):
    try:
        dt.date.fromisoformat(path.stem.removeprefix("ledger-"))
        return True
    except ValueError:
        return False


def restore_backup(archive, data_dir):
    """Restore a verified archive, preserving the previous data in a recovery directory."""
    archive, data_dir = Path(archive), Path(data_dir)
    verify_backup(archive)
    data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".restore-stage-", dir=data_dir) as temporary:
        stage = Path(temporary)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extract("ledger.db", stage)
            image_dir = stage / "images"
            image_dir.mkdir()
            for name in bundle.namelist():
                if name.startswith("images/"):
                    with bundle.open(name) as source, (image_dir / name[7:]).open("wb") as target:
                        shutil.copyfileobj(source, target)

        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        recovery = data_dir / f".pre-restore-{stamp}"
        recovery.mkdir()
        old_database, old_images = data_dir / "ledger.db", data_dir / "images"
        moved_database = moved_images = installed_database = installed_images = False
        try:
            if old_database.exists():
                os.replace(old_database, recovery / "ledger.db")
                moved_database = True
            if old_images.exists():
                os.replace(old_images, recovery / "images")
                moved_images = True
            os.replace(stage / "ledger.db", old_database)
            installed_database = True
            os.replace(image_dir, old_images)
            installed_images = True
        except Exception:
            if installed_images:
                shutil.rmtree(old_images)
            if installed_database:
                old_database.unlink()
            if moved_database:
                os.replace(recovery / "ledger.db", old_database)
            if moved_images:
                os.replace(recovery / "images", old_images)
            recovery.rmdir()
            raise
    if any(recovery.iterdir()):
        return recovery
    recovery.rmdir()
    return None


def _next_run_time(value):
    try:
        hour, minute = (int(part) for part in value.split(":"))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except ValueError as error:
        raise ValueError("BACKUP_TIME must use 24-hour HH:MM format (UTC)") from error
    now = dt.datetime.now(dt.timezone.utc)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += dt.timedelta(days=1)
    return target


def _schedule(data_dir, backup_dir, backup_time):
    _next_run_time(backup_time)
    while True:
        now = dt.datetime.now(dt.timezone.utc)
        today = backup_dir / f"ledger-{now.date().isoformat()}.zip"
        if today.exists():
            verify_backup(today)
            print(f"Verified today's backup: {today}", flush=True)
            target = _next_run_time(backup_time)
            time.sleep(max(1, (target - dt.datetime.now(dt.timezone.utc)).total_seconds()))
            continue
        scheduled_today = now.replace(
            hour=int(backup_time.split(":")[0]),
            minute=int(backup_time.split(":")[1]),
            second=0,
            microsecond=0,
        )
        if scheduled_today > now:
            time.sleep((scheduled_today - now).total_seconds())
        else:
            created = create_backup(data_dir, backup_dir)
            print(f"Backup created and verified: {created}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    subparsers.add_parser("schedule", help="Run daily backups at BACKUP_TIME (UTC)")
    create = subparsers.add_parser("create", help="Create and verify today's backup")
    create.add_argument("--date", type=dt.date.fromisoformat, help="Backup date (YYYY-MM-DD)")
    verify = subparsers.add_parser("verify", help="Verify a backup archive")
    verify.add_argument("archive")
    restore = subparsers.add_parser("restore", help="Restore a verified archive")
    restore.add_argument("--backup", required=True, help="Backup archive to restore")
    restore.add_argument("--yes", action="store_true", help="Confirm the restore operation")
    args = parser.parse_args(argv)
    data_dir = Path(os.environ.get("LEDGER_DATA_DIR", "data"))
    backup_dir = Path(os.environ.get("BACKUP_DIR", "backups"))

    if args.action == "schedule":
        _schedule(data_dir, backup_dir, os.environ.get("BACKUP_TIME", "02:00"))
    elif args.action == "create":
        path = create_backup(data_dir, backup_dir, args.date)
        print(f"Backup created and verified: {path}")
    elif args.action == "verify":
        manifest = verify_backup(args.archive)
        print(f"Backup verified: {args.archive} ({manifest['created_at']})")
    elif args.action == "restore":
        if not args.yes:
            parser.error("restore requires --yes after stopping the ddledger service")
        recovery = restore_backup(args.backup, data_dir)
        print(f"Restore complete. Previous data preserved at: {recovery or 'none'}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Backup operation failed: {error}", file=sys.stderr)
        sys.exit(1)
