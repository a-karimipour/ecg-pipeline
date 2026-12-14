"""Download ECG databases from PhysioNet and import them into one SQLite database.

The two databases differ in sampling rate, annotation type and number of
annotation files per record. This module reads each one and writes the same
tables for both.

Run from the project folder:
    python -m ecgpipe.importer                      # both databases, full
    python -m ecgpipe.importer --limit 5            # first 5 records of each (quick test)
"""
import argparse
import re
import shutil
import tempfile
import time
import urllib.request
import warnings
import zipfile
from pathlib import Path

import wfdb

from .db import connect

# The databases we import (MIT-BIH Arrhythmia Database and QT Database)
DATABASES = ["mitdb", "qtdb"]

# Version of each database on PhysioNet (used for the download address)
VERSIONS = {"mitdb": "1.0.0", "qtdb": "1.0.0"}


def parse_header_comments(comments):
    """Read age and sex from the header comments, for example '69 M 1085 1629 x1'.

    Returns (age, sex). Both are None if the first comment does not look like this.
    """
    if not comments:
        return None, None
    match = re.match(r"\s*(\d+)\s+([MF])\b", comments[0])
    if not match:
        return None, None
    return int(match.group(1)), match.group(2)


def with_retries(action, label, attempts=5, wait_seconds=10):
    """Run action(). PhysioNet sometimes answers with a temporary server error
    (for example 502), so a failed call is tried again after a wait."""
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except Exception as error:
            if attempt == attempts:
                raise
            print(f"{label}: failed ({error}); attempt {attempt} of {attempts}, "
                  f"trying again in {wait_seconds * attempt} s")
            time.sleep(wait_seconds * attempt)


def is_downloaded(database, data_dir, names):
    """True if the ANNOTATORS file is there and every record has its signal file,
    its header and at least one annotation file."""
    folder = Path(data_dir) / database
    if not (folder / "ANNOTATORS").exists():
        return False
    annotators = read_annotators(database, data_dir)
    return all(
        (folder / f"{name}.dat").exists() and (folder / f"{name}.hea").exists()
        and annotation_extensions(folder / name, annotators)
        for name in names
    )


def extract_zip(zip_path, target):
    """Unpack a PhysioNet zip into target. If the zip has one top folder, its content is
    put directly into target, so the record files always end up in data/raw/<database>/."""
    target = Path(target)
    with zipfile.ZipFile(zip_path) as archive:
        top_folders = {name.split("/")[0] for name in archive.namelist() if "/" in name}
        has_one_top_folder = len(top_folders) == 1 and all("/" in n for n in archive.namelist() if not n.endswith("/"))
        with tempfile.TemporaryDirectory() as temporary:
            archive.extractall(temporary)
            source = Path(temporary) / next(iter(top_folders)) if has_one_top_folder else Path(temporary)
            target.mkdir(parents=True, exist_ok=True)
            for item in source.iterdir():
                destination = target / item.name
                if item.is_dir():
                    shutil.copytree(item, destination, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, destination)


def _fetch_and_extract(database, target):
    """Download the zip of one database (one request, served from Amazon S3) and unpack it."""
    url = f"https://physionet.org/content/{database}/get-zip/{VERSIONS[database]}/"
    with tempfile.TemporaryDirectory() as temporary:
        zip_path = Path(temporary) / f"{database}.zip"
        urllib.request.urlretrieve(url, zip_path)  # follows the redirect to S3
        extract_zip(zip_path, target)


def download(database, data_dir, attempts=5, wait_seconds=10):
    """Download one database into data_dir/<database> as a single zip file.

    One request instead of hundreds of small ones: PhysioNet's web pages sometimes
    answer with temporary server errors (502), the zip file on S3 is much more reliable.
    A failed download is tried again after a wait.
    """
    target = Path(data_dir) / database
    with_retries(lambda: _fetch_and_extract(database, target), f"{database} download",
                 attempts, wait_seconds)


def _record_list(database, data_dir=None):
    """Names of all records. Uses the RECORDS file of the downloaded database if it is there."""
    if data_dir is not None:
        records_file = Path(data_dir) / database / "RECORDS"
        if records_file.exists():
            return [line.strip() for line in records_file.read_text().splitlines() if line.strip()]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return wfdb.get_record_list(database)


def kind_of(description):
    """'wave' if the annotation file holds wave boundaries, otherwise 'beat'.

    The descriptions come from the ANNOTATORS file of the database, for example
    'reference beat annotations' or 'manually determined boundaries, annotator 1'.
    """
    return "wave" if "boundaries" in description else "beat"


def read_annotators(database, data_dir):
    """Read the ANNOTATORS file of a downloaded database: {extension: description}.

    Only the files listed there are annotation files. The zip files also contain other
    files (backups such as 'rec.at_', editor files) that must not be imported.
    """
    path = Path(data_dir) / database / "ANNOTATORS"
    annotators = {}
    for line in path.read_text().splitlines():
        if line.strip():
            extension, _, description = line.partition("\t")
            annotators[extension.strip()] = description.strip()
    return annotators


def annotation_extensions(record_path, annotators):
    """The annotation files of a record that are listed in the ANNOTATORS file."""
    record_path = Path(record_path)
    return [file.suffix.lstrip(".") for file in sorted(record_path.parent.glob(record_path.name + ".*"))
            if file.suffix.lstrip(".") in annotators]


def import_record(conn, database, data_dir, name, annotators):
    """Import one record. Any earlier import of the same record is replaced."""
    record_path = Path(data_dir) / database / name

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # wfdb prints harmless deprecation notes
        header = wfdb.rdheader(str(record_path))

    age, sex = parse_header_comments(header.comments)
    comments = "\n".join(header.comments or [])

    conn.execute("DELETE FROM records WHERE database = ? AND name = ?", (database, name))
    cursor = conn.execute(
        "INSERT INTO records (database, name, path, fs, n_samples, duration_s, age, sex, comments) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (database, name, str(record_path), header.fs, header.sig_len,
         header.sig_len / header.fs, age, sex, comments),
    )
    record_id = cursor.lastrowid

    conn.executemany(
        "INSERT INTO channels (record_id, idx, name, units) VALUES (?, ?, ?, ?)",
        [(record_id, i, sig, unit) for i, (sig, unit) in enumerate(zip(header.sig_name, header.units))],
    )

    for extension in annotation_extensions(record_path, annotators):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                annotation = wfdb.rdann(str(record_path), extension)
        except Exception as error:  # a broken file must not stop the whole import
            conn.execute(
                "INSERT INTO import_log (database, name, message) VALUES (?, ?, ?)",
                (database, name, f"annotation file '{extension}' could not be read: {error}"),
            )
            continue
        conn.executemany(
            "INSERT INTO annotations (record_id, annotator, sample, symbol, kind) VALUES (?, ?, ?, ?, ?)",
            [(record_id, extension, int(sample), symbol, kind_of(annotators[extension]))
             for sample, symbol in zip(annotation.sample, annotation.symbol)],
        )


def import_database(conn, database, data_dir, names=None, limit=None, fetch=True):
    """Import a whole database. Returns the number of records imported.

    names: only these records (default: all records of the database)
    limit: only the first N records (for quick tests)
    fetch: download first (set False if the files are already there)
    """
    folder = Path(data_dir) / database
    if fetch and not (folder / "RECORDS").exists():
        download(database, data_dir)  # the zip contains RECORDS and ANNOTATORS
    if names is None:
        names = _record_list(database, data_dir)
    if fetch and not is_downloaded(database, data_dir, names):
        download(database, data_dir)
    if limit is not None:
        names = names[:limit]

    annotators = read_annotators(database, data_dir)
    with conn:
        conn.execute("DELETE FROM annotators WHERE database = ?", (database,))
        conn.executemany(
            "INSERT INTO annotators (database, extension, description, kind) VALUES (?, ?, ?, ?)",
            [(database, ext, text, kind_of(text)) for ext, text in annotators.items()])
    for name in names:
        with conn:  # one transaction per record: a record is imported completely or not at all
            import_record(conn, database, data_dir, name, annotators)
    return len(names)


def main():
    parser = argparse.ArgumentParser(description="Import PhysioNet ECG databases into SQLite.")
    parser.add_argument("--db", default="data/ecg.db", help="SQLite file (default: data/ecg.db)")
    parser.add_argument("--data", default="data/raw", help="folder for downloaded files")
    parser.add_argument("--limit", type=int, help="only the first N records of each database")
    parser.add_argument("--no-download", action="store_true", help="use files that are already there")
    args = parser.parse_args()

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(args.db)
    for database in DATABASES:
        count = import_database(conn, database, args.data, limit=args.limit, fetch=not args.no_download)
        print(f"{database}: {count} records imported")
    problems = conn.execute("SELECT COUNT(*) FROM import_log").fetchone()[0]
    print(f"import problems logged: {problems}")


if __name__ == "__main__":
    main()
