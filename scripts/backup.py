"""Back up the database and user list; keep the newest BACKUP_KEEP copies.

  uv run python scripts/backup.py            # write a backup to BACKUP_DIR
  uv run python scripts/backup.py --verify   # also open the copy and check it

Safe while the application is running (SQLite online backup). Schedule it daily, e.g. with
the systemd timer in deploy/, and copy BACKUP_DIR off the server.
Restore: stop the app, copy a backup over DATABASE (and users.json), start the app.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cursusinfo.config import Settings  # noqa: E402
from cursusinfo.store import Store  # noqa: E402


def run(settings: Settings, verify: bool = False) -> Path:
    if not settings.database.exists():
        # Opening a missing path would create a new, empty database and "back up" nothing.
        raise SystemExit(f"No database at {settings.database}; check DATABASE. Nothing was backed up.")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target_dir = settings.backup_dir / stamp
    db_copy = Store(settings.database).backup(target_dir / "cursusinfo.sqlite3")
    if settings.users_file.exists():
        shutil.copy2(settings.users_file, target_dir / "users.json")
        (target_dir / "users.json").chmod(0o600)
    if verify:
        conn = sqlite3.connect(db_copy)
        try:
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
            n = conn.execute("SELECT COUNT(*) FROM course_input").fetchone()[0]
        finally:
            conn.close()
        if ok != "ok":
            raise SystemExit(f"Backup {db_copy} failed the integrity check: {ok}")
        print(f"Verified: integrity ok, {n} courses with input.")
    # Retention: keep the newest N backup folders.
    folders = sorted((p for p in settings.backup_dir.iterdir() if p.is_dir()), reverse=True)
    for old in folders[settings.backup_keep:]:
        shutil.rmtree(old)
    return target_dir


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--verify", action="store_true")
    args = p.parse_args()
    target = run(Settings(), args.verify)
    print(f"Backup written to {target}")


if __name__ == "__main__":
    main()
