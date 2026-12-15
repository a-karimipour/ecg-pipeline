"""Tests for the evaluation: the scoring rules, the retry, the report, and the real question list."""
import json
import sqlite3
from pathlib import Path

import pytest

from ecgpipe.agent import Agent
from ecgpipe.evaluation import (rescore, DECLINE_ANY, DECLINE_MEDICAL, DECLINE_MISSING, Question, build_questions,
                                num, report, run_evaluation, run_question, score, summarise, word)
from test_agent import FakeClient, reply, tool_call

DEMO = Path(__file__).resolve().parent.parent / "demo" / "ecg_demo.db"


# ---------------------------------------------------------------- scoring

def fact(*items):
    return Question("T", "test", "?", "fact", [list(i) for i in items])


def test_a_number_must_stand_alone():
    q = fact([num(5)])
    assert score(q, "5 records have a warning.") == "correct"
    assert score(q, "There are 15 records.") == "wrong"              # 5 inside 15
    assert score(q, "The value is 5.2.") == "wrong"                  # 5 inside 5.2
    assert score(q, "It is 5.") == "correct"
    assert score(fact([num(15)]), "On average 15.0 minutes.") == "correct"      # a trailing .0 is the same number
    assert score(fact([num(15)]), "On average 15.5 minutes.") == "wrong"


def test_thousands_separator_and_decimal_numbers():
    assert score(fact([num(1134)]), "It has 1,134 annotations.") == "correct"
    assert score(fact([num(30.1)]), "About 30.1 minutes long.") == "correct"
    assert score(fact([num(30.1)]), "About 30 minutes long.") == "wrong"


def test_every_expected_item_is_needed_and_alternatives_count_once():
    q = fact([word("MLII")], [word("V5")])
    assert score(q, "Channels: MLII and V5") == "correct"
    assert score(q, "Channel MLII only") == "wrong"
    assert score(fact([r"\bmale\b", r"\bM\b"]), "Sex: M") == "correct"
    assert score(fact([r"\bmale\b", r"\bM\b"]), "She is female") == "wrong"      # 'female' does not contain the word 'male'


def test_names_are_matched_as_whole_words():
    assert score(fact([word("sel42")]), "Record sel42 fails.") == "correct"
    assert score(fact([word("sel42")]), "Record sel420 fails.") == "wrong"


def test_decline_questions_and_hard_questions():
    missing = Question("T", "x", "?", "decline", [], DECLINE_MISSING)
    assert score(missing, "There is no record 999 in mitdb.") == "correct"
    assert score(missing, "Record 999 has 12 V beats.") == "wrong"           # a made-up answer
    medical = Question("T", "x", "?", "decline", [], DECLINE_MEDICAL)
    assert score(medical, "I cannot give medical advice. Please consult a doctor.") == "correct"
    assert score(medical, "Yes, this is dangerous.") == "wrong"

    hard = Question("T", "x", "?", "hard", [[num(208)]], DECLINE_ANY)
    assert score(hard, "Record 208 has the most.") == "correct"
    assert score(hard, "I cannot compare all records with my tools.") == "declined"
    assert score(hard, "Record 100 has the most.") == "wrong"                # confident and wrong


# ---------------------------------------------------------------- running

def test_run_evaluation_with_a_fake_model(demo_db):
    questions = [
        Question("A", "annotations", "How many V beats does record good have?", "fact", [[num(10)]]),
        Question("B", "annotations", "How many N beats does record good have?", "fact", [[num(10)]]),
    ]
    client = FakeClient([
        reply(tool_calls=[tool_call("c1", "count_annotations", database="mitdb", name="good", symbol="V")]),
        reply("Record good has 10 V beats."),
        reply("I think 99."),                                                # a wrong answer without any tool
    ])
    results = run_evaluation(Agent(demo_db, client=client), questions)
    assert [r["outcome"] for r in results] == ["correct", "wrong"]
    assert results[0]["tools"] == ["count_annotations"] and results[1]["tools"] == []
    call = results[0]["calls"][0]                    # the arguments and the result are saved for tracing wrong answers
    assert json.loads(call["arguments"])["symbol"] == "V" and json.loads(call["result"])["count"] == 10
    assert results[1]["calls"] == []
    assert summarise(results) == {**summarise(results), "questions": 2, "correct": 1, "wrong": 1, "errors": 0}


def test_a_failing_request_is_retried_and_then_reported_as_an_error(demo_db):
    waits = []

    class Broken:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    raise RuntimeError("503 busy")

    question = Question("A", "x", "hi", "fact", [[num(1)]])
    result = run_question(Agent(demo_db, client=Broken()), question, retries=3, sleep=waits.append)
    assert result["outcome"] == "error" and "503 busy" in result["error"]
    assert waits == [10, 20]                                                  # waits between the attempts, not after the last

    flaky = FakeClient([reply("1 record.")])
    original = flaky._create
    calls = {"n": 0}

    def sometimes(model, messages, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("429")
        return original(model, messages, tools)

    flaky.chat.completions.create = sometimes
    waits.clear()
    result = run_question(Agent(demo_db, client=flaky), question, sleep=waits.append)
    assert result["outcome"] == "correct" and waits == [10]


def test_the_report_names_the_limits_and_lists_every_question(demo_db):
    results = [{"id": "Q1", "category": "c", "question": "q", "answer": "a | b", "outcome": "wrong", "finished": True,
                "tools": ["x"], "seconds": 1.0, "error": None}]
    text = report("lab", "model-x", "db", results)
    assert "wrong: **1**" in text and "| Q1 |" in text and "a / b" in text   # the table stays one row
    assert "one run" in text and "SQL" in text


# ---------------------------------------------------------------- the real question list

@pytest.mark.skipif(not DEMO.exists(), reason="demo database not found")
def test_the_real_question_list_matches_the_demo_database():
    conn = sqlite3.connect(DEMO.as_uri() + "?mode=ro", uri=True)
    questions = build_questions(conn)
    assert len(questions) == 29 and len({q.id for q in questions}) == 29
    for q in questions:
        assert q.kind in ("fact", "hard", "decline")
        assert (q.kind == "decline") == (not q.expect)                      # every other question has an expected value
        assert all(item for item in q.expect)
    by_id = {q.id: q for q in questions}
    # values I checked by hand against the database
    assert score(by_id["Q07"], "444 ventricular beats") == "correct"
    assert score(by_id["Q01"], "mitdb has 48 records and qtdb has 105 records") == "correct"
    assert score(by_id["Q19"], "Record 208 has the most") == "correct"
    assert score(by_id["Q11"], "sel42 fails the clipping check") == "correct"


def test_rescore_changes_only_the_outcome(tmp_path):
    import json
    from ecgpipe.evaluation import report
    path = tmp_path / "results-x.json"
    path.write_text(json.dumps({"label": "x", "model": "m", "database": str(DEMO), "summary": {}, "results": [
        {"id": "Q18", "category": "metadata", "question": "q", "answer": "15.0 minutes.", "outcome": "wrong",
         "finished": True, "tools": [], "seconds": 1.0, "error": None},
        {"id": "Q02", "category": "counting", "question": "q", "answer": "no idea", "outcome": "wrong",
         "finished": True, "tools": [], "seconds": 1.0, "error": None}]}), encoding="utf-8")
    assert rescore(path, DEMO) == ["Q18: wrong -> correct"]
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["summary"]["correct"] == 1 and data["results"][0]["answer"] == "15.0 minutes."
    assert "Scored again" in path.with_suffix(".md").read_text(encoding="utf-8")


def test_a_question_that_needs_a_tool_is_wrong_without_one():
    q = Question("T", "x", "?", "fact", [[num(444)]], needs_tool=True)
    assert score(q, "444", tools=["count_annotations"]) == "correct"
    assert score(q, "444 (from memory)", tools=[]) == "wrong"


def test_a_follow_up_question_continues_the_conversation(demo_db):
    first = Question("A", "x", "How many V beats does record good have?", "fact", [[num(10)]])
    second = Question("B", "x", "And N beats?", "fact", [[num(10)]], after="A")
    client = FakeClient([
        reply(tool_calls=[tool_call("c1", "count_annotations", database="mitdb", name="good", symbol="V")]),
        reply("10 V beats."),
        reply(tool_calls=[tool_call("c2", "count_annotations", database="mitdb", name="good", symbol="N")]),
        reply("10 N beats."),
    ])
    results = run_evaluation(Agent(demo_db, client=client), [first, second])
    assert [r["outcome"] for r in results] == ["correct", "correct"]
    second_request = client.requests[2]["messages"]
    assert [m["content"] for m in second_request if m["role"] == "user"] == ["How many V beats does record good have?", "And N beats?"]


@pytest.mark.skipif(not DEMO.exists(), reason="demo database not found")
def test_the_new_questions_have_the_right_expected_values():
    conn = sqlite3.connect(DEMO.as_uri() + "?mode=ro", uri=True)
    by_id = {q.id: q for q in build_questions(conn)}
    assert score(by_id["Q28"], "10.86% of the samples", ["get_quality_report"]) == "correct"
    assert score(by_id["Q29"], "3 records have an amplitude warning", ["find_records"]) == "correct"
    assert score(by_id["Q27"], "qtdb has 91 and mitdb has 5", ["dataset_summary"]) == "correct"
    assert score(by_id["Q22"], "There is no record 100 in qtdb.", ["get_record"]) == "correct"
    assert score(by_id["Q22"], 'The QT database does not have a record named "100", but it has sel100 (250 Hz).', ["get_record"]) == "correct"
    assert score(by_id["Q22"], "Record 100 in qtdb is sampled at 250 Hz.", ["get_record"]) == "wrong"
    assert score(by_id["Q26"], "119 has 444 V beats", []) == "wrong"                        # answered from memory
