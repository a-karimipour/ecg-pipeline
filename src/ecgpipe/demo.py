"""Build the small demo database that is committed to the repository.

The full database is 160 MB, mostly because of three QT annotation files (pu, pu0, pu1:
about 3.8 million wave marks). The demo keeps everything else: all 153 records, all
channels, all quality-check results and all other annotations. The three left-out files
are listed in the table demo_excluded, so the tools can say so instead of reporting a
wrong count.

Run from the project folder (needs data/ecg.db, see the README):
    python -m ecgpipe.demo
"""
import argparse
import sqlite3
from pathlib import Path

from .db import SCHEMA

LEFT_OUT = ("pu", "pu0", "pu1")
TABLES = ("records", "channels", "annotators", "annotations", "import_log", "quality_checks")


def build_demo(source, target, left_out=LEFT_OUT):
    """Copy the database without the big annotation files. Returns the size of the new file in bytes."""
    source, target = Path(source), Path(target)
    if target.exists():
        target.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.executescript(SCHEMA)
    conn.execute("ATTACH DATABASE ? AS full", (str(source.resolve()),))
    marks = ",".join("?" for _ in left_out)
    for table in TABLES:
        where = f" WHERE annotator NOT IN ({marks})" if table == "annotations" else ""
        conn.execute(f"INSERT INTO main.{table} SELECT * FROM full.{table}{where}", list(left_out) if where else [])
    # the paths and header comments belong to the local machine; the demo does not need them
    conn.execute("UPDATE records SET path = 'not included in the demo', comments = NULL")
    conn.execute("DELETE FROM annotators WHERE extension IN (%s) AND database = 'qtdb'" % marks, list(left_out))
    conn.execute("CREATE TABLE demo_excluded (annotator TEXT NOT NULL)")
    conn.executemany("INSERT INTO demo_excluded VALUES (?)", [(a,) for a in left_out])
    conn.commit()
    conn.execute("DETACH DATABASE full")
    conn.execute("VACUUM")
    conn.close()
    return target.stat().st_size


def main():
    parser = argparse.ArgumentParser(description="Build the small demo database from the full one.")
    parser.add_argument("--source", default="data/ecg.db")
    parser.add_argument("--target", default="demo/ecg_demo.db")
    args = parser.parse_args()
    size = build_demo(args.source, args.target)
    print(f"{args.target}: {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
