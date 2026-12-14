"""Tests for the importer. They build small synthetic PhysioNet records, so they run offline."""
import numpy as np
import pytest
import wfdb

from helpers import make_record
from ecgpipe.db import connect
from ecgpipe import importer
from ecgpipe.importer import import_database, kind_of, parse_header_comments, read_annotators


@pytest.fixture
def conn():
    connection = connect(":memory:")
    yield connection
    connection.close()


def test_parse_header_comments():
    assert parse_header_comments(["69 M 1085 1629 x1", "Aldomet"]) == (69, "M")
    assert parse_header_comments(["32 F 1011 654 x1"]) == (32, "F")
    assert parse_header_comments(["Not available"]) == (None, None)
    assert parse_header_comments([]) == (None, None)


def test_beat_database_is_imported(tmp_path, conn):
    make_record(tmp_path, "mitdb", "rec1", 360, 3600, ["69 M 1085 1629 x1"],
                {"atr": ([100, 500, 900], ["N", "V", "N"])})

    import_database(conn, "mitdb", tmp_path, names=["rec1"], fetch=False)

    record = conn.execute("SELECT * FROM records WHERE name = 'rec1'").fetchone()
    assert record["fs"] == 360
    assert record["n_samples"] == 3600
    assert record["duration_s"] == pytest.approx(10.0)
    assert (record["age"], record["sex"]) == (69, "M")
    channels = [row["name"] for row in conn.execute("SELECT name FROM channels ORDER BY idx")]
    assert channels == ["MLII", "V5"]
    annotations = conn.execute("SELECT annotator, sample, symbol, kind FROM annotations ORDER BY sample").fetchall()
    assert [(a["annotator"], a["sample"], a["symbol"], a["kind"]) for a in annotations] == [
        ("atr", 100, "N", "beat"), ("atr", 500, "V", "beat"), ("atr", 900, "N", "beat")]


def test_wave_database_with_several_annotators(tmp_path, conn):
    make_record(tmp_path, "qtdb", "sel1", 250, 2500, ["54 F 1000 1000 x1"],
                {"pu0": ([20, 30, 40], ["(", "p", ")"]),
                 "q1c": ([22, 31], ["(", "p"])})

    import_database(conn, "qtdb", tmp_path, names=["sel1"], fetch=False)

    per_annotator = {row["annotator"]: row["n"] for row in conn.execute(
        "SELECT annotator, COUNT(*) AS n FROM annotations GROUP BY annotator")}
    assert per_annotator == {"pu0": 3, "q1c": 2}
    kinds = {row["kind"] for row in conn.execute("SELECT DISTINCT kind FROM annotations")}
    assert kinds == {"wave"}


def test_two_databases_share_one_structure(tmp_path, conn):
    make_record(tmp_path, "mitdb", "a", 360, 3600, ["60 M 1 1 x1"], {"atr": ([10], ["N"])})
    make_record(tmp_path, "qtdb", "b", 250, 2500, ["50 F 1 1 x1"], {"pu0": ([10], ["N"])})

    import_database(conn, "mitdb", tmp_path, names=["a"], fetch=False)
    import_database(conn, "qtdb", tmp_path, names=["b"], fetch=False)

    rows = conn.execute("SELECT database, fs FROM records ORDER BY database").fetchall()
    assert [(r["database"], r["fs"]) for r in rows] == [("mitdb", 360), ("qtdb", 250)]


def test_importing_twice_does_not_duplicate(tmp_path, conn):
    make_record(tmp_path, "mitdb", "rec1", 360, 3600, ["69 M 1 1 x1"],
                {"atr": ([100, 500], ["N", "N"])})

    import_database(conn, "mitdb", tmp_path, names=["rec1"], fetch=False)
    import_database(conn, "mitdb", tmp_path, names=["rec1"], fetch=False)

    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM annotations").fetchone()[0] == 2


def test_unreadable_annotation_file_is_logged_and_import_continues(tmp_path, conn, monkeypatch):
    make_record(tmp_path, "mitdb", "rec1", 360, 3600, ["69 M 1 1 x1"],
                {"atr": ([100], ["N"]), "bad": ([200], ["N"])})

    # wfdb does not fail on corrupt files (it reads garbage), so we force the error here
    real_rdann = wfdb.rdann

    def failing_rdann(path, extension, *args, **kwargs):
        if extension == "bad":
            raise ValueError("cannot read this file")
        return real_rdann(path, extension, *args, **kwargs)

    monkeypatch.setattr(wfdb, "rdann", failing_rdann)

    import_database(conn, "mitdb", tmp_path, names=["rec1"], fetch=False)

    # the good annotation file is imported ...
    assert conn.execute("SELECT COUNT(*) FROM annotations WHERE annotator = 'atr'").fetchone()[0] == 1
    # ... and the problem is written to the log instead of stopping the import
    log = conn.execute("SELECT message FROM import_log").fetchall()
    assert len(log) == 1 and "'bad'" in log[0]["message"]


def test_download_is_retried_after_a_temporary_server_error(tmp_path, monkeypatch):
    calls = []

    def flaky_download(database, folder):
        calls.append(database)
        if len(calls) < 3:
            raise RuntimeError("502 Bad Gateway")

    monkeypatch.setattr(importer, "_fetch_and_extract", flaky_download)
    monkeypatch.setattr(importer.time, "sleep", lambda seconds: None)

    importer.download("mitdb", tmp_path)

    assert len(calls) == 3  # two failures, then success


def test_download_gives_up_after_all_attempts(tmp_path, monkeypatch):
    def always_failing(database, folder):
        raise RuntimeError("502 Bad Gateway")

    monkeypatch.setattr(importer, "_fetch_and_extract", always_failing)
    monkeypatch.setattr(importer.time, "sleep", lambda seconds: None)

    with pytest.raises(RuntimeError):
        importer.download("mitdb", tmp_path, attempts=3)


def test_complete_files_are_not_downloaded_again(tmp_path, conn, monkeypatch):
    make_record(tmp_path, "mitdb", "rec1", 360, 3600, ["69 M 1 1 x1"], {"atr": ([100], ["N"])})
    (tmp_path / "mitdb" / "RECORDS").write_text("rec1\n")  # every PhysioNet zip contains this file
    assert importer.is_downloaded("mitdb", tmp_path, ["rec1"])
    assert not importer.is_downloaded("mitdb", tmp_path, ["rec1", "rec2"])  # rec2 is missing

    def must_not_be_called(*args, **kwargs):
        raise AssertionError("downloaded although all files are there")

    monkeypatch.setattr(importer, "download", must_not_be_called)
    import_database(conn, "mitdb", tmp_path, names=["rec1"])  # fetch=True by default
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1


def test_zip_with_one_top_folder_is_unpacked_flat(tmp_path):
    import zipfile
    zip_path = tmp_path / "db.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("qtdb-1.0.0/RECORDS", "sel1\n")
        archive.writestr("qtdb-1.0.0/sel1.hea", "header")

    importer.extract_zip(zip_path, tmp_path / "qtdb")

    assert (tmp_path / "qtdb" / "RECORDS").read_text() == "sel1\n"
    assert (tmp_path / "qtdb" / "sel1.hea").exists()


def test_record_list_is_read_from_the_downloaded_records_file(tmp_path):
    (tmp_path / "qtdb").mkdir()
    (tmp_path / "qtdb" / "RECORDS").write_text("sel100\nsel102\n\n")
    assert importer._record_list("qtdb", tmp_path) == ["sel100", "sel102"]


def test_stray_files_that_are_not_in_the_annotators_file_are_ignored(tmp_path, conn):
    make_record(tmp_path, "mitdb", "rec1", 360, 3600, ["69 M 1 1 x1"], {"atr": ([100], ["N"])})
    # backup files like these are inside the PhysioNet zip files, but are not annotation files
    (tmp_path / "mitdb" / "rec1.at_").write_bytes(b"old backup")
    (tmp_path / "mitdb" / "rec1.hea-").write_bytes(b"old backup")

    import_database(conn, "mitdb", tmp_path, names=["rec1"], fetch=False)

    assert [row["annotator"] for row in conn.execute("SELECT DISTINCT annotator FROM annotations")] == ["atr"]
    assert conn.execute("SELECT COUNT(*) FROM import_log").fetchone()[0] == 0


def test_annotators_file_is_read_and_stored(tmp_path, conn):
    folder = tmp_path / "qtdb"
    folder.mkdir()
    (folder / "ANNOTATORS").write_text(
        "atr\treference beat annotations\n"
        "q1c\tmanually determined boundaries, annotator 1 (second pass)\n")
    assert read_annotators("qtdb", tmp_path) == {
        "atr": "reference beat annotations",
        "q1c": "manually determined boundaries, annotator 1 (second pass)"}
    assert kind_of("reference beat annotations for selected beats only") == "beat"
    assert kind_of("automatically determined boundaries (based on both signals)") == "wave"
