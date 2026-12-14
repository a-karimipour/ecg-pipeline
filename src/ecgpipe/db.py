"""The SQLite database: one structure for ECG records from different sources.

The signals themselves stay in their original PhysioNet files (they are large).
The database holds what we need to ask questions: which records exist, how they
were recorded, which annotations they have, and later the quality checks.
"""
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id          INTEGER PRIMARY KEY,
    database    TEXT NOT NULL,          -- source, for example 'mitdb' or 'qtdb'
    name        TEXT NOT NULL,          -- record name inside the source
    path        TEXT NOT NULL,          -- where the signal files are on disk
    fs          REAL NOT NULL,          -- sampling rate in Hz
    n_samples   INTEGER NOT NULL,
    duration_s  REAL NOT NULL,
    age         INTEGER,                -- from the header comments, if present
    sex         TEXT,                   -- 'M' or 'F', if present
    comments    TEXT,                   -- header comments as they are
    UNIQUE (database, name)
);

CREATE TABLE IF NOT EXISTS channels (
    record_id   INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,       -- position of the channel in the record
    name        TEXT NOT NULL,          -- for example 'MLII' or 'V5'
    units       TEXT,
    PRIMARY KEY (record_id, idx)
);

-- The annotation files of each database, as documented in its ANNOTATORS file
CREATE TABLE IF NOT EXISTS annotators (
    database    TEXT NOT NULL,
    extension   TEXT NOT NULL,          -- file extension, for example 'atr' or 'q1c'
    description TEXT NOT NULL,          -- for example 'manually determined boundaries, annotator 1'
    kind        TEXT NOT NULL,          -- 'beat' or 'wave' (see below)
    PRIMARY KEY (database, extension)
);

-- One table for all annotation types. 'kind' tells what the symbol means:
--   beat : one mark per heartbeat (for example N, V, A)
--   wave : boundary or peak of a P, QRS or T wave
CREATE TABLE IF NOT EXISTS annotations (
    record_id   INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    annotator   TEXT NOT NULL,          -- file extension, see the annotators table
    sample      INTEGER NOT NULL,       -- position in samples from the start
    symbol      TEXT NOT NULL,
    kind        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_annotations_record ON annotations(record_id, annotator);

-- Problems found while importing (for example an annotation file that cannot be read)
CREATE TABLE IF NOT EXISTS import_log (
    database    TEXT NOT NULL,
    name        TEXT NOT NULL,
    message     TEXT NOT NULL
);

-- Result of one automatic quality check
CREATE TABLE IF NOT EXISTS quality_checks (
    record_id   INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    check_name  TEXT NOT NULL,          -- for example 'flat_run' or 'annotations_in_range'
    target      TEXT NOT NULL,          -- 'record', 'channel:MLII' or 'annotator:atr'
    status      TEXT NOT NULL,          -- 'pass', 'warn' or 'fail'
    value       REAL,                   -- the measured number, if there is one
    detail      TEXT NOT NULL           -- a sentence that explains the result
);
CREATE INDEX IF NOT EXISTS idx_quality_record ON quality_checks(record_id);

-- The worst result per record: fail, then warn, then pass
CREATE VIEW IF NOT EXISTS record_quality AS
SELECT record_id,
       CASE MAX(CASE status WHEN 'fail' THEN 2 WHEN 'warn' THEN 1 ELSE 0 END)
            WHEN 2 THEN 'fail' WHEN 1 THEN 'warn' ELSE 'pass' END AS worst_status
FROM quality_checks
GROUP BY record_id;
"""


def connect(path):
    """Open the database (created if it does not exist) and make sure the tables exist."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn
