"""The tools the agent may call.

The agent never writes SQL. It can only call the fixed functions below, and each
function runs one prepared query with the arguments checked first. The database is
opened read-only, so even a mistake in a tool cannot change the data.

Every tool returns a small dictionary (never a huge table), and an error is returned
as {"error": "..."} so the agent can read it and try again.
"""
import json
import sqlite3
from pathlib import Path

DATABASES = ("mitdb", "qtdb")
STATUSES = ("pass", "warn", "fail")
MAX_LIMIT = 50


def open_readonly(path):
    """Open the SQLite file so that nothing can be written."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------- helpers

class ToolError(Exception):
    """A problem with the arguments of a tool call (reported to the agent, not a crash)."""


def _check_database(database):
    if database is not None and database not in DATABASES:
        raise ToolError(f"database must be one of {list(DATABASES)}, not {database!r}")


def _check_limit(limit):
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
        raise ToolError(f"limit must be a whole number from 1 to {MAX_LIMIT}")


def _find_record(conn, database, name):
    _check_database(database)
    if database is None:
        raise ToolError("database is required")
    row = conn.execute("SELECT * FROM records WHERE database = ? AND name = ?", (database, str(name))).fetchone()
    if row is None:
        similar = [r["name"] for r in conn.execute(
            "SELECT name FROM records WHERE database = ? AND name LIKE ? ORDER BY name LIMIT 5",
            (database, f"%{name}%"))]
        raise ToolError(f"no record {name!r} in {database}" + (f"; similar names: {similar}" if similar else ""))
    return row


def _left_out(conn):
    """Annotation files that a demo database does not contain (empty for the full database)."""
    try:
        return sorted(row[0] for row in conn.execute("SELECT annotator FROM demo_excluded"))
    except sqlite3.OperationalError:       # no such table: this is the full database
        return []


def _worst_status(conn, record_id):
    row = conn.execute("SELECT worst_status FROM record_quality WHERE record_id = ?", (record_id,)).fetchone()
    return row["worst_status"] if row else "not checked"


# ---------------------------------------------------------------- the tools

def dataset_summary(conn):
    """How many records each database has, and how many records pass, warn or fail the quality checks."""
    databases = [dict(row) for row in conn.execute(
        "SELECT database, COUNT(*) AS records, MIN(fs) AS fs_min, MAX(fs) AS fs_max, "
        "ROUND(AVG(duration_s) / 60, 1) AS average_minutes FROM records GROUP BY database ORDER BY database")]
    quality = {}
    for row in conn.execute(
            "SELECT r.database, q.worst_status, COUNT(*) AS n FROM record_quality q "
            "JOIN records r ON r.id = q.record_id GROUP BY 1, 2"):
        quality.setdefault(row["database"], {})[row["worst_status"]] = row["n"]
    return {"databases": databases, "records_by_worst_quality_status": quality}


def list_records(conn, database=None, limit=20, offset=0):
    """List records (name, sampling rate, length, worst quality status), 20 per call by default."""
    _check_database(database)
    _check_limit(limit)
    if not isinstance(offset, int) or offset < 0:
        raise ToolError("offset must be a whole number from 0")
    where, args = ("WHERE r.database = ?", [database]) if database else ("", [])
    total = conn.execute(f"SELECT COUNT(*) FROM records r {where}", args).fetchone()[0]
    rows = conn.execute(
        "SELECT r.database, r.name, r.fs, ROUND(r.duration_s / 60, 1) AS minutes, "
        f"COALESCE(q.worst_status, 'not checked') AS worst_status FROM records r "
        f"LEFT JOIN record_quality q ON q.record_id = r.id {where} ORDER BY r.database, r.name LIMIT ? OFFSET ?",
        args + [limit, offset]).fetchall()
    return {"total_records": total, "offset": offset, "records": [dict(row) for row in rows]}


def get_record(conn, database, name):
    """Metadata of one record: sampling rate, length, age, sex, channels, annotation files and quality status."""
    record = _find_record(conn, database, name)
    channels = [row["name"] for row in conn.execute(
        "SELECT name FROM channels WHERE record_id = ? ORDER BY idx", (record["id"],))]
    annotations = [dict(row) for row in conn.execute(
        "SELECT a.annotator, n.kind, n.description, COUNT(*) AS count FROM annotations a "
        "JOIN annotators n ON n.extension = a.annotator AND n.database = ? "
        "WHERE a.record_id = ? GROUP BY a.annotator ORDER BY a.annotator", (database, record["id"]))]
    result = {"database": database, "name": record["name"], "sampling_rate_hz": record["fs"],
              "samples": record["n_samples"], "duration_minutes": round(record["duration_s"] / 60, 1),
              "age": record["age"], "sex": record["sex"], "channels": channels,
              "annotation_files": annotations, "worst_quality_status": _worst_status(conn, record["id"])}
    left_out = _left_out(conn) if database == "qtdb" else []
    if left_out:
        result["note"] = f"This is the small demo database. These annotation files exist but are not in it: {left_out}"
    return result


def get_quality_report(conn, database, name, include_passed=False):
    """The quality checks of one record. By default only checks that did not pass."""
    record = _find_record(conn, database, name)
    condition = "" if include_passed else "AND status != 'pass'"
    rows = conn.execute(
        "SELECT check_name, target, status, value, detail FROM quality_checks "
        f"WHERE record_id = ? {condition} ORDER BY status DESC, check_name, target", (record["id"],)).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM quality_checks WHERE record_id = ?", (record["id"],)).fetchone()[0]
    return {"database": database, "name": record["name"], "worst_status": _worst_status(conn, record["id"]),
            "checks_run": total, "checks": [dict(row) for row in rows]}


def find_records(conn, check_name=None, status=None, database=None, limit=20):
    """Find records with a given quality problem, for example check_name='clipping', status='fail'."""
    _check_database(database)
    _check_limit(limit)
    if status is not None and status not in STATUSES:
        raise ToolError(f"status must be one of {list(STATUSES)}")
    known = [row[0] for row in conn.execute("SELECT DISTINCT check_name FROM quality_checks ORDER BY 1")]
    if check_name is not None and check_name not in known:
        raise ToolError(f"unknown check_name {check_name!r}; the checks are {known}")
    conditions, args = ["1 = 1"], []
    for column, value in (("q.check_name", check_name), ("q.status", status), ("r.database", database)):
        if value is not None:
            conditions.append(f"{column} = ?")
            args.append(value)
    if status is None:
        conditions.append("q.status != 'pass'")
    where = " AND ".join(conditions)
    total = conn.execute(
        f"SELECT COUNT(*) FROM quality_checks q JOIN records r ON r.id = q.record_id WHERE {where}", args).fetchone()[0]
    rows = conn.execute(
        "SELECT r.database, r.name, q.check_name, q.target, q.status, q.detail FROM quality_checks q "
        f"JOIN records r ON r.id = q.record_id WHERE {where} ORDER BY q.status DESC, r.database, r.name LIMIT ?",
        args + [limit]).fetchall()
    return {"total_matches": total, "shown": len(rows), "matches": [dict(row) for row in rows]}


def count_annotations(conn, database, name, annotator=None, symbol=None):
    """Count the annotations of a record, optionally only one annotation file (for example 'atr') or one symbol (for example 'V')."""
    record = _find_record(conn, database, name)
    left_out = _left_out(conn) if database == "qtdb" else []
    if annotator in left_out:
        raise ToolError(f"annotation file {annotator!r} is not in this demo database, so it cannot be counted")
    conditions, args = ["record_id = ?"], [record["id"]]
    if annotator is not None:
        conditions.append("annotator = ?")
        args.append(str(annotator))
    if symbol is not None:
        conditions.append("symbol = ?")
        args.append(str(symbol))
    count = conn.execute(f"SELECT COUNT(*) FROM annotations WHERE {' AND '.join(conditions)}", args).fetchone()[0]
    result = {"database": database, "name": record["name"], "annotator": annotator, "symbol": symbol, "count": count}
    if annotator is None and left_out:
        result["note"] = f"The count leaves out the annotation files {left_out}, which are not in the demo database"
    return result


# ---------------------------------------------------------------- what the agent sees

def _schema(function, description, properties=None, required=()):
    return {"type": "function", "function": {
        "name": function.__name__, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": list(required),
                       "additionalProperties": False}}}


_DB = {"type": "string", "enum": list(DATABASES), "description": "mitdb (MIT-BIH Arrhythmia) or qtdb (QT Database)"}
_NAME = {"type": "string", "description": "record name, for example '100' (mitdb) or 'sel100' (qtdb)"}

TOOL_SCHEMAS = [
    _schema(dataset_summary, "Overview: number of records per database and how many records pass, warn or fail the quality checks."),
    _schema(list_records, "List records with sampling rate, length in minutes and worst quality status.",
            {"database": _DB, "limit": {"type": "integer", "description": "1 to 50, default 20"},
             "offset": {"type": "integer", "description": "skip this many records, default 0"}}),
    _schema(get_record, "Metadata of one record: sampling rate, length, age, sex, channels, annotation files, quality status.",
            {"database": _DB, "name": _NAME}, ["database", "name"]),
    _schema(get_quality_report, "Quality checks of one record. By default only the checks that did not pass.",
            {"database": _DB, "name": _NAME, "include_passed": {"type": "boolean", "description": "also list passed checks"}},
            ["database", "name"]),
    _schema(find_records, "Find records with a quality problem. Filter by check name and status. Check names: "
            "metadata, signal_length, missing_values, flat_run, clipping, amplitude, annotations_in_range, "
            "annotations_sorted, annotation_symbols, beat_intervals, has_annotations, signal_readable.",
            {"check_name": {"type": "string"}, "status": {"type": "string", "enum": list(STATUSES)},
             "database": _DB, "limit": {"type": "integer", "description": "1 to 50, default 20"}}),
    _schema(count_annotations, "Count the annotations of one record, optionally for one annotation file (atr, man, q1c, pu0 ...) or one symbol (N, V, A ...).",
            {"database": _DB, "name": _NAME, "annotator": {"type": "string"}, "symbol": {"type": "string"}},
            ["database", "name"]),
]

TOOLS = {function.__name__: function for function in
         (dataset_summary, list_records, get_record, get_quality_report, find_records, count_annotations)}

MAX_RESULT_CHARS = 6000


def call_tool(conn, name, arguments):
    """Run one tool call from the agent. Returns a JSON text; problems become {"error": ...}.

    arguments: the JSON text from the model (or a dictionary)
    """
    if name not in TOOLS:
        return json.dumps({"error": f"unknown tool {name!r}; the tools are {sorted(TOOLS)}"})
    try:
        kwargs = json.loads(arguments) if isinstance(arguments, str) and arguments.strip() else (arguments or {})
        if not isinstance(kwargs, dict):
            raise ToolError("the arguments must be a JSON object")
        result = TOOLS[name](conn, **kwargs)
    except ToolError as error:
        result = {"error": str(error)}
    except json.JSONDecodeError:
        result = {"error": "the arguments are not valid JSON"}
    except TypeError as error:  # a missing or an unknown argument
        result = {"error": f"wrong arguments for {name}: {error}"}
    text = json.dumps(result, default=str)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + ' ... [cut: the result was too long, use a smaller limit or filters]'
    return text
