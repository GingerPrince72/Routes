"""Atomically replace the single local pre-change backup for Integrated Test."""
from pathlib import Path
import os
import sqlite3
import sys
import tempfile
import zipfile


def snapshot(source, target):
    src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError(f"Invalid SQLite backup: {source.name}")
    finally:
        dst.close()
        src.close()


def main(destination, database, journal):
    app = Path(__file__).resolve().parent
    destination = Path(destination).resolve()
    excluded = {".bak", ".pyc", ".log", ".sqlite", ".sqlite3", ".db"}
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        tmp = Path(tmp)
        arc = tmp / "previous.zip"
        for source, name in [(database, "routes-test.sqlite3"), (journal, "journal.sqlite3")]:
            snapshot(Path(source), tmp / name)
        with zipfile.ZipFile(arc, "w", zipfile.ZIP_DEFLATED) as z:
            for name in ("routes-test.sqlite3", "journal.sqlite3"):
                z.write(tmp / name, "data/" + name)
            for path in sorted(app.rglob("*")):
                rel = path.relative_to(app)
                if (path.is_file() and not path.is_symlink() and path.suffix.lower() not in excluded
                        and not any(part.startswith(".") or part == "__pycache__" for part in rel.parts)):
                    z.write(path, "app/" + rel.as_posix())
            for name in ("Start-IntegratedTest.ps1", "Backup-IntegratedTest.ps1"):
                z.write(app.parent / name, "launcher/" + name)
        with zipfile.ZipFile(arc) as check:
            required = {"app/launch_integrated_trial.py", "data/routes-test.sqlite3", "data/journal.sqlite3"}
            if check.testzip() is not None or not required.issubset(check.namelist()):
                raise RuntimeError("Backup ZIP validation failed")
        os.replace(arc, destination)
    print("Single pre-change backup verified.")


if __name__ == "__main__":
    main(*sys.argv[1:])
