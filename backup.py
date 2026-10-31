"""
Create a local backup of the database and uploads folder.

Usage:
    python backup.py            create a backup now
    python backup.py --if-due   create one only when the newest is older than
                                BACKUP_MAX_AGE_HOURS (default: 24)

Backups are written under backups/<timestamp>/ and older copies are pruned
according to BACKUP_KEEP (default: 14).
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta

import config


BACKUP_DIR = os.path.join(config.BASE_DIR, "backups")
KEEP_BACKUPS = max(1, int(os.environ.get("BACKUP_KEEP", "14")))


def _restrict(path):
    """Best-effort permission restriction for sensitive local files."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o700 if os.path.isdir(path) else 0o600)
        except OSError:
            pass
        return

    try:
        user = subprocess.run(
            ["whoami"], capture_output=True, text=True, check=True
        ).stdout.strip()
        subprocess.run(
            ["icacls", path, "/inheritance:r"],
            capture_output=True,
            check=False,
        )
        subprocess.run(
            ["icacls", path, "/grant", "{0}:F".format(user)],
            capture_output=True,
            check=False,
        )
    except Exception:
        pass


def find_mysqldump():
    configured = os.environ.get("MYSQLDUMP")
    if configured and os.path.isfile(configured):
        return configured

    candidates = [
        r"C:\xampp\mysql\bin\mysqldump.exe",
        shutil.which("mysqldump"),
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def write_defaults_file():
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", suffix=".cnf", delete=False
    )
    try:
        handle.write("[client]\n")
        handle.write("host={0}\n".format(config.DB_CONFIG["host"]))
        handle.write("port={0}\n".format(config.DB_CONFIG["port"]))
        handle.write("user={0}\n".format(config.DB_CONFIG["user"]))
        handle.write("password={0}\n".format(config.DB_CONFIG["password"]))
    finally:
        handle.close()
    return handle.name


def prune_old_backups():
    if not os.path.isdir(BACKUP_DIR):
        return

    folders = sorted(
        [
            os.path.join(BACKUP_DIR, name)
            for name in os.listdir(BACKUP_DIR)
            if os.path.isdir(os.path.join(BACKUP_DIR, name))
        ]
    )
    for old in folders[:-KEEP_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)


def newest_backup_time():
    """Return the creation time of the newest valid backup, if any."""
    if not os.path.isdir(BACKUP_DIR):
        return None

    newest = None
    for name in os.listdir(BACKUP_DIR):
        manifest_path = os.path.join(BACKUP_DIR, name, "manifest.json")
        if not os.path.isfile(manifest_path):
            continue
        try:
            with open(manifest_path, "r", encoding="utf-8") as handle:
                created_at = json.load(handle).get("created_at")
            if not created_at:
                continue
            created = datetime.fromisoformat(created_at)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        if newest is None or created > newest:
            newest = created
    return newest


def main():
    if "--if-due" in sys.argv[1:]:
        max_age_hours = max(
            0, int(os.environ.get("BACKUP_MAX_AGE_HOURS", "24"))
        )
        newest = newest_backup_time()
        if newest is not None and datetime.now() - newest < timedelta(hours=max_age_hours):
            print("Backup is recent; skipping.")
            return 0

    mysqldump = find_mysqldump()
    if not mysqldump:
        print("mysqldump was not found. Set MYSQLDUMP to its full path.")
        return 1

    os.makedirs(BACKUP_DIR, exist_ok=True)
    _restrict(BACKUP_DIR)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = os.path.join(BACKUP_DIR, stamp)
    os.makedirs(target, exist_ok=True)
    _restrict(target)

    sql_path = os.path.join(target, "database.sql")
    defaults_path = write_defaults_file()
    try:
        result = subprocess.run(
            [
                mysqldump,
                "--defaults-extra-file={0}".format(defaults_path),
                "--single-transaction",
                "--skip-lock-tables",
                "--databases",
                config.DB_CONFIG["database"],
                "--result-file={0}".format(sql_path),
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            if os.path.exists(sql_path):
                os.remove(sql_path)
            print("Database backup failed:")
            print(result.stderr.strip() or result.stdout.strip())
            return 1
    finally:
        try:
            os.remove(defaults_path)
        except OSError:
            pass

    uploads_target = os.path.join(target, "uploads")
    if os.path.isdir(config.UPLOAD_FOLDER):
        shutil.copytree(config.UPLOAD_FOLDER, uploads_target)

    manifest = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "database": config.DB_CONFIG["database"],
        "database_dump": "database.sql",
        "uploads_included": os.path.isdir(uploads_target),
    }
    manifest_path = os.path.join(target, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2)

    for path in (sql_path, manifest_path):
        _restrict(path)

    prune_old_backups()
    print("Backup created:", target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
