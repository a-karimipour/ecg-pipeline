"""Tests for the agent's tools: correct answers, clear errors, and no way to change the data."""
import json
import sqlite3

import pytest

from ecgpipe import tools


@pytest.fixture
def conn(demo_db):
    connection = tools.open_readonly(demo_db)
    yield connection
    connection.close()


def run(conn, tool, **arguments):
    """Call a tool and read its JSON answer. ('tool' is not called 'name' because some tools have a 'name' argument.)"""
    return json.loads(tools.call_tool(conn, tool, json.dumps(arguments)))


def test_database_is_read_only(conn):
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM records")


def test_dataset_summary(conn):
    result = run(conn, "dataset_summary")
    assert {row["database"]: row["records"] for row in result["databases"]} == {"mitdb": 1, "qtdb": 1}
    assert result["records_by_worst_quality_status"] == {"mitdb": {"pass": 1}, "qtdb": {"fail": 1}}


def test_list_records(conn):
    result = run(conn, "list_records")
    assert result["total_records"] == 2
    assert [(r["database"], r["name"], r["worst_status"]) for r in result["records"]] == [
        ("mitdb", "good", "pass"), ("qtdb", "sel_bad", "fail")]
    assert run(conn, "list_records", database="qtdb")["total_records"] == 1
    assert len(run(conn, "list_records", limit=1)["records"]) == 1


def test_get_record(conn):
    result = run(conn, "get_record", database="mitdb", name="good")
    assert result["sampling_rate_hz"] == 250 and result["age"] == 50 and result["sex"] == "M"
    assert result["channels"] == ["MLII", "V5"]
    assert result["annotation_files"][0]["annotator"] == "atr" and result["annotation_files"][0]["count"] == 20


def test_header_comments_are_not_passed_to_the_agent(conn):
    # free text from the data files could contain instructions, so it is not returned at all
    assert "no age here" not in tools.call_tool(conn, "get_record", json.dumps({"database": "qtdb", "name": "sel_bad"}))


def test_get_quality_report_shows_only_problems_by_default(conn):
    result = run(conn, "get_quality_report", database="qtdb", name="sel_bad")
    names = {(c["check_name"], c["target"], c["status"]) for c in result["checks"]}
    assert ("flat_run", "channel:MLII", "fail") in names
    assert ("metadata", "record", "warn") in names
    assert all(c["status"] != "pass" for c in result["checks"])
    everything = run(conn, "get_quality_report", database="qtdb", name="sel_bad", include_passed=True)
    assert len(everything["checks"]) == everything["checks_run"] > len(result["checks"])


def test_find_records(conn):
    result = run(conn, "find_records", check_name="flat_run", status="fail")
    assert result["total_matches"] == 1
    assert result["matches"][0]["name"] == "sel_bad"
    assert run(conn, "find_records", check_name="flat_run", status="pass")["total_matches"] == 3  # 3 other channels
    # without a status, only problems (warn and fail) are returned
    assert all(m["status"] != "pass" for m in run(conn, "find_records")["matches"])


def test_count_annotations(conn):
    assert run(conn, "count_annotations", database="mitdb", name="good")["count"] == 20
    assert run(conn, "count_annotations", database="mitdb", name="good", symbol="V")["count"] == 10
    assert run(conn, "count_annotations", database="mitdb", name="good", annotator="pu0")["count"] == 0


def test_a_count_without_annotator_says_that_it_counts_all_files(conn):
    # a model once reported such a total as "the atr count" (eval question Q09)
    total = run(conn, "count_annotations", database="mitdb", name="good")
    assert "all annotation files" in total["note"]
    one_file = run(conn, "count_annotations", database="mitdb", name="good", annotator="atr")
    assert "note" not in one_file and one_file["count"] == 20


def test_unknown_record_gives_an_error_with_similar_names(conn):
    result = run(conn, "get_record", database="qtdb", name="bad")
    assert "no record 'bad'" in result["error"] and "sel_bad" in result["error"]


@pytest.mark.parametrize("tool, arguments", [
    ("get_record", {"database": "nope", "name": "x"}),          # unknown database
    ("list_records", {"limit": 0}),                              # limit too small
    ("list_records", {"limit": 1000}),                           # limit too large
    ("find_records", {"status": "terrible"}),                    # unknown status
    ("find_records", {"check_name": "made_up"}),                 # unknown check
    ("get_record", {"database": "mitdb"}),                       # missing argument
    ("get_record", {"database": "mitdb", "name": "good", "x": 1}),  # unknown argument
])
def test_bad_arguments_return_an_error_instead_of_failing(conn, tool, arguments):
    assert "error" in run(conn, tool, **arguments)


@pytest.mark.parametrize("tool, arguments, expected_in_message", [
    ("list_records", {"limit": 1000}, "limit"),                       # names the argument
    ("list_records", {"limit": 5.5}, "limit"),                        # not a whole number
    ("list_records", {"limit": True}, "limit"),                       # true is not a number here
    ("list_records", {"limit": "5"}, "limit"),                        # text is not a number
    ("find_records", {"status": "terrible"}, "status"),
    ("get_record", {"database": "mitdb"}, "name"),                    # missing argument is named
    ("get_record", {"database": "mitdb", "name": "good", "x": 1}, "x"),  # unknown argument is named
    ("get_quality_report", {"database": "mitdb", "name": "good", "include_passed": "yes"}, "include_passed"),
])
def test_argument_errors_name_the_wrong_argument(conn, tool, arguments, expected_in_message):
    assert expected_in_message in run(conn, tool, **arguments)["error"]


def test_a_number_is_accepted_as_a_record_name(conn):
    # the model may send 100 instead of "100"; the record does not exist here, but the arguments are fine
    assert "no record '100'" in run(conn, "get_record", database="mitdb", name=100)["error"]


def test_the_schema_comes_from_the_argument_models():
    schema = {s["function"]["name"]: s["function"]["parameters"] for s in tools.TOOL_SCHEMAS}
    assert schema["get_record"]["required"] == ["database", "name"]
    assert schema["list_records"]["properties"]["limit"]["maximum"] == tools.MAX_LIMIT
    assert schema["find_records"]["properties"]["status"]["enum"] == list(tools.STATUSES)
    assert all(s["additionalProperties"] is False for s in schema.values())
    # the allowed values in the models and in the constants must agree
    assert list(tools.DatabaseName.__args__) == list(tools.DATABASES)


def test_unknown_tool_and_broken_json(conn):
    assert "error" in json.loads(tools.call_tool(conn, "drop_everything", "{}"))
    assert "error" in json.loads(tools.call_tool(conn, "get_record", "{not json"))
    assert "error" in json.loads(tools.call_tool(conn, "get_record", "[1, 2]"))


def test_sql_in_an_argument_is_just_text(conn):
    result = run(conn, "get_record", database="mitdb", name="good'; DROP TABLE records; --")
    assert "error" in result
    assert run(conn, "dataset_summary")["databases"]            # the table is still there


def test_long_results_are_cut(conn, monkeypatch):
    monkeypatch.setattr(tools, "MAX_RESULT_CHARS", 100)
    assert "[cut" in tools.call_tool(conn, "list_records", "{}")


def test_every_tool_has_a_schema_and_the_other_way_round():
    assert {schema["function"]["name"] for schema in tools.TOOL_SCHEMAS} == set(tools.TOOLS)
