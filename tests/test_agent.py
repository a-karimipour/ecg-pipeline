"""Tests for the agent loop. A fake client plays the role of the model, so no API key or internet is needed."""
import json
from types import SimpleNamespace

from ecgpipe.agent import Agent, AgentResult, load_env, make_client


def tool_call(call_id, tool, **arguments):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=tool, arguments=json.dumps(arguments)))


def reply(content=None, tool_calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))])


class FakeClient:
    """Plays a fixed list of model replies and remembers what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, model, messages, tools):
        self.requests.append({"model": model, "messages": json.loads(json.dumps(messages)), "tools": tools})
        return self.replies.pop(0)


def test_answer_without_tools(demo_db):
    client = FakeClient([reply("Hello.")])
    result = Agent(demo_db, client=client, model="m").ask("Hi")
    assert result == AgentResult("Hello.", [], True, result.messages)
    assert client.requests[0]["model"] == "m"
    assert client.requests[0]["messages"][0]["role"] == "system"


def test_tool_result_goes_back_to_the_model(demo_db):
    client = FakeClient([
        reply(tool_calls=[tool_call("c1", "get_record", database="mitdb", name="good")]),
        reply("Record good has 2 channels."),
    ])
    result = Agent(demo_db, client=client).ask("Tell me about record good")

    assert result.answer == "Record good has 2 channels."
    assert [c["name"] for c in result.tool_calls] == ["get_record"]
    second_request = client.requests[1]["messages"]
    assert second_request[-2]["tool_calls"][0]["id"] == "c1"           # what the model asked for
    assert second_request[-1]["role"] == "tool" and second_request[-1]["tool_call_id"] == "c1"
    assert json.loads(second_request[-1]["content"])["channels"] == ["MLII", "V5"]   # the real database answer


def test_several_tool_calls_in_one_step_and_over_several_steps(demo_db):
    client = FakeClient([
        reply(tool_calls=[tool_call("a", "dataset_summary"), tool_call("b", "list_records", limit=1)]),
        reply(tool_calls=[tool_call("c", "find_records", check_name="flat_run", status="fail")]),
        reply("One record fails the flat-run check: sel_bad."),
    ])
    result = Agent(demo_db, client=client).ask("Which records have a flat run?")
    assert [c["name"] for c in result.tool_calls] == ["dataset_summary", "list_records", "find_records"]
    assert "sel_bad" in result.tool_calls[2]["result"]


def test_a_tool_error_is_given_to_the_model_and_the_agent_goes_on(demo_db):
    client = FakeClient([
        reply(tool_calls=[tool_call("c1", "get_record", database="mitdb", name="nothing")]),
        reply("That record does not exist."),
    ])
    result = Agent(demo_db, client=client).ask("Tell me about record nothing")
    assert "error" in json.loads(result.tool_calls[0]["result"])
    assert result.answer == "That record does not exist."


def test_the_agent_stops_after_max_steps(demo_db):
    endless = [reply(tool_calls=[tool_call(f"c{i}", "dataset_summary")]) for i in range(10)]
    result = Agent(demo_db, client=FakeClient(endless), max_steps=3).ask("loop forever")
    assert result.finished is False and len(result.tool_calls) == 3
    assert "could not finish" in result.answer


def test_follow_up_question_keeps_the_conversation(demo_db):
    client = FakeClient([reply("First answer."), reply("Second answer.")])
    agent = Agent(demo_db, client=client)
    first = agent.ask("one")
    agent.ask("two", history=first.messages)
    roles = [m["role"] for m in client.requests[1]["messages"]]
    assert roles == ["system", "user", "assistant", "user"]


def test_the_agent_cannot_change_the_database(demo_db):
    client = FakeClient([reply("ok")])
    agent = Agent(demo_db, client=client)
    try:
        agent.conn.execute("DELETE FROM records")
        deleted = True
    except Exception:
        deleted = False
    assert deleted is False


def test_load_env_reads_keys_but_keeps_existing_variables(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text('# comment\nOPENAI_API_KEY="from-file"\nECGPIPE_MODEL=some-model\nBROKEN LINE\n')
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("ECGPIPE_MODEL", "from-shell")
    load_env(tmp_path / ".env")
    import os
    assert os.environ["OPENAI_API_KEY"] == "from-file"
    assert os.environ["ECGPIPE_MODEL"] == "from-shell"           # the shell wins over the file
    monkeypatch.delenv("OPENAI_API_KEY")


def test_make_client_uses_the_base_url_and_needs_no_key_for_a_local_server(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ECGPIPE_BASE_URL", raising=False)
    client = make_client(base_url="http://localhost:11434/v1")
    assert str(client.base_url).startswith("http://localhost:11434/v1")
    monkeypatch.setenv("ECGPIPE_BASE_URL", "http://localhost:9999/v1")      # the same from the environment (.env)
    assert str(make_client(api_key="k").base_url).startswith("http://localhost:9999/v1")


def test_extra_content_of_a_tool_call_is_sent_back_unchanged(demo_db):
    """Gemini needs its thought_signature back in the next request."""
    call = tool_call("c1", "dataset_summary")
    call.extra_content = {"google": {"thought_signature": "abc123"}}
    client = FakeClient([reply(tool_calls=[call]), reply("Done.")])
    Agent(demo_db, client=client).ask("Summary?")
    sent = client.requests[1]["messages"][-2]["tool_calls"][0]
    assert sent["extra_content"] == {"google": {"thought_signature": "abc123"}}
    plain = FakeClient([reply(tool_calls=[tool_call("c2", "dataset_summary")]), reply("Done.")])
    Agent(demo_db, client=plain).ask("Summary?")
    assert "extra_content" not in plain.requests[1]["messages"][-2]["tool_calls"][0]    # nothing is added for other providers


def test_the_number_of_tool_calls_per_question_is_limited(demo_db):
    """A model may ask for many calls in one step. After the limit the calls are refused and the model is told."""
    many = [tool_call(f"c{i}", "dataset_summary") for i in range(5)]
    client = FakeClient([reply(tool_calls=many), reply("Partial answer.")])
    result = Agent(demo_db, client=client, max_tool_calls=3).ask("Summary, many times")
    assert [c.get("refused", False) for c in result.tool_calls] == [False, False, False, True, True]
    assert "tool call limit" in result.tool_calls[3]["result"]
    tool_messages = [m for m in client.requests[1]["messages"] if m["role"] == "tool"]
    assert len(tool_messages) == 5                                           # every call still gets an answer
    assert result.answer == "Partial answer."


def test_the_system_prompt_covers_health_questions():
    """The evaluation (question Q21) showed that the agent must say clearly that it gives no medical advice."""
    from ecgpipe.agent import SYSTEM_PROMPT
    assert "cannot give medical advice" in SYSTEM_PROMPT and "not the patient's health" in SYSTEM_PROMPT
