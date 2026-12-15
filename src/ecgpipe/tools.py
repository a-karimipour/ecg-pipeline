"""The tools the agent may call.

The agent never writes SQL. It can only call the fixed functions below, and each
function runs one prepared query with the arguments checked first. The database is
opened read-only, so even a mistake in a tool cannot change the data.

Every tool returns a small dictionary (never a huge table), and an error is returned
as {"error": "..."} so the agent can read it and try again.

The arguments of each tool are described once, as a Pydantic model (see "the arguments"
below). The same model checks the arguments the LLM sends and produces the JSON schema
the LLM is shown, so the two cannot disagree.
"""
import json
import sqlite3
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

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


def _find_record(conn, database, name):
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
    notes = []
    if annotator is None:
        notes.append("annotator was not given, so this counts ALL annotation files of the record together; "
                     "to count one file, call again with annotator, for example 'atr'")
        if left_out:
            notes.append(f"it leaves out the annotation files {left_out}, which are not in the demo database")
    if notes:
        result["note"] = "; ".join(notes).capitalize()
    return result


# ---------------------------------------------------------------- the arguments

DatabaseName = Literal["mitdb", "qtdb"]          # keep in step with DATABASES
Status = Literal["pass", "warn", "fail"]         # keep in step with STATUSES
_DB_TEXT = "mitdb (MIT-BIH Arrhythmia) or qtdb (QT Database)"


class Arguments(BaseModel):
    """Base of all argument models. An argument the tool does not have is an error, not ignored.

    Numbers are accepted as record names (the model may send 100 instead of "100"), but
    integers must really be integers: 1.5, "5" and true are rejected.
    """
    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)


class NoArguments(Arguments):
    pass


class ListRecordsArguments(Arguments):
    database: Optional[DatabaseName] = Field(None, description=_DB_TEXT)
    limit: int = Field(20, strict=True, ge=1, le=MAX_LIMIT, description=f"1 to {MAX_LIMIT}, default 20")
    offset: int = Field(0, strict=True, ge=0, description="skip this many records, default 0")


class RecordArguments(Arguments):
    database: DatabaseName = Field(description=_DB_TEXT)
    name: str = Field(description="record name, for example '100' (mitdb) or 'sel100' (qtdb)")


class QualityReportArguments(RecordArguments):
    include_passed: bool = Field(False, strict=True, description="also list passed checks")


class FindRecordsArguments(Arguments):
    check_name: Optional[str] = None
    status: Optional[Status] = None
    database: Optional[DatabaseName] = Field(None, description=_DB_TEXT)
    limit: int = Field(20, strict=True, ge=1, le=MAX_LIMIT, description=f"1 to {MAX_LIMIT}, default 20")


class CountAnnotationsArguments(RecordArguments):
    annotator: Optional[str] = Field(
        None, description="annotation file, for example 'atr'. Required when the question names a file; "
                          "if it is missing, all annotation files are counted together")
    symbol: Optional[str] = Field(None, description="beat symbol, for example 'V' or 'N'")


# ---------------------------------------------------------------- what the agent sees

def _simple(node):
    """Make a Pydantic JSON schema plain, as the LLM services expect it.

    Pydantic adds titles, and writes an optional argument as anyOf [real type, null].
    Here a missing argument just means "not given", so both are removed.
    """
    if isinstance(node, list):
        return [_simple(item) for item in node]
    if not isinstance(node, dict):
        return node
    node = dict(node)
    for options in [node.pop("anyOf", None)]:
        if options:                                   # keep the real type, drop "null"
            node.update(next(option for option in options if option.get("type") != "null"))
    node.pop("title", None)
    node.pop("default", None)
    return {key: _simple(value) if key != "properties" else {name: _simple(spec) for name, spec in value.items()}
            for key, value in node.items()}


def _schema(function, description, arguments):
    parameters = _simple(arguments.model_json_schema())
    parameters.setdefault("properties", {})
    parameters.setdefault("required", [])
    return {"type": "function", "function": {
        "name": function.__name__, "description": description, "parameters": parameters}}


# each tool: the function, the arguments it accepts, and what the LLM is told about it
_TOOL_TABLE = [
    (dataset_summary, NoArguments,
     "Overview: number of records per database and how many records pass, warn or fail the quality checks."),
    (list_records, ListRecordsArguments,
     "List records with sampling rate, length in minutes and worst quality status."),
    (get_record, RecordArguments,
     "Metadata of one record: sampling rate, length, age, sex, channels, annotation files, quality status."),
    (get_quality_report, QualityReportArguments,
     "Quality checks of one record. By default only the checks that did not pass."),
    (find_records, FindRecordsArguments,
     "Find records with a quality problem. Filter by check name and status. Check names: "
     "metadata, signal_length, missing_values, flat_run, clipping, amplitude, annotations_in_range, "
     "annotations_sorted, annotation_symbols, beat_intervals, has_annotations, signal_readable."),
    (count_annotations, CountAnnotationsArguments,
     "Count the annotations of one record, optionally for one annotation file (atr, man, q1c, pu0 ...) or one symbol (N, V, A ...)."),
]

TOOL_SCHEMAS = [_schema(function, text, model) for function, model, text in _TOOL_TABLE]
TOOLS = {function.__name__: function for function, _, _ in _TOOL_TABLE}
ARGUMENT_MODELS = {function.__name__: model for function, model, _ in _TOOL_TABLE}


def _describe(error):
    """A ValidationError as one short sentence the LLM can act on."""
    parts = []
    for problem in error.errors():
        where = ".".join(str(item) for item in problem["loc"]) or "arguments"
        parts.append(f"{where}: {problem['msg']}")
    return "; ".join(parts)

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
        checked = ARGUMENT_MODELS[name](**kwargs)         # Pydantic: types, ranges, allowed values
        result = TOOLS[name](conn, **checked.model_dump())
    except ToolError as error:
        result = {"error": str(error)}
    except json.JSONDecodeError:
        result = {"error": "the arguments are not valid JSON"}
    except ValidationError as error:
        result = {"error": f"wrong arguments for {name}: {_describe(error)}"}
    text = json.dumps(result, default=str)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + ' ... [cut: the result was too long, use a smaller limit or filters]'
    return text
