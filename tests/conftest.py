"""Shared test setup: a small database with one good and one bad record."""
import numpy as np
import pytest

from helpers import make_record
from ecgpipe import quality
from ecgpipe.db import connect
from ecgpipe.importer import import_database

FS = 250


def ecg_like(seed, seconds=20):
    t = np.arange(seconds * FS) / FS
    return np.sin(2 * np.pi * 1.2 * t) + 0.05 * np.random.default_rng(seed).normal(size=t.size)


@pytest.fixture
def demo_db(tmp_path):
    """Path of a SQLite file with record 'good' (mitdb, all checks pass) and 'sel_bad' (qtdb, a flat channel)."""
    good = np.column_stack([ecg_like(1), ecg_like(2)])
    bad = good.copy()
    bad[1000:1000 + 3 * FS, 0] = 0.3                      # 3 seconds flat in channel MLII
    beats = list(range(0, 20 * FS, FS))
    make_record(tmp_path, "mitdb", "good", FS, len(good), ["50 M 1 1 x1"],
                {"atr": (beats, ["N"] * 10 + ["V"] * 10)}, signal=good)
    make_record(tmp_path, "qtdb", "sel_bad", FS, len(bad), ["no age here"],
                {"pu0": ([20, 30, 40], ["(", "p", ")"])}, signal=bad)
    path = tmp_path / "demo.db"
    conn = connect(str(path))
    import_database(conn, "mitdb", tmp_path, names=["good"], fetch=False)
    import_database(conn, "qtdb", tmp_path, names=["sel_bad"], fetch=False)
    quality.run_all(conn)
    conn.close()
    return path
