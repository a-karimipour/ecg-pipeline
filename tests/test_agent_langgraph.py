"""The LangGraph agent must behave exactly like the hand-written agent.

Each scenario gives both agents the same scripted model replies. We then compare what the
user gets (answer, tool calls, finished) and what was sent to the model (every request).
"""
import json

import pytest

from ecgpipe.agent import Agent
from ecgpipe.agent_langgraph import GraphAgent
from test_agent import FakeClient, reply, tool_call


def scenario_no_tools():
    return [reply("Hello.")], {}


def scenario_one_tool():
    return [reply(tool_calls=[tool_call("c1", "get_record", database="mitdb", name="good")]),
            reply("Record good has 2 channels.")], {}


def scenario_several_calls_and_steps():
    return [reply(tool_calls=[tool_call("a", "dataset_summary"), tool_call("b", "list_records", limit=1)]),
            reply(tool_calls=[tool_call("c", "find_records", check_name="flat_run", status="fail")]),
            reply("One record fails the flat-run check: sel_bad.")], {}


def scenario_tool_error():
    return [reply(tool_calls=[tool_call("c1", "get_record", database="mitdb", name="nothing")]),
            reply("That record does not exist.")], {}


def scenario_endless_loop():
    return [reply(tool_calls=[tool_call(f"c{i}", "dataset_summary")]) for i in range(10)], {"max_steps": 3}


def scenario_too_many_calls():
    many = [tool_call(f"c{i}", "dataset_summary") for i in range(5)]
    return [reply(tool_calls=many), reply("Partial answer.")], {"max_tool_calls": 3}


def scenario_thought_signature():
    call = tool_call("c1", "dataset_summary")
    call.extra_content = {"google": {"thought_signature": "abc123"}}
    return [reply(tool_calls=[call]), reply("Done.")], {}


SCENARIOS = [scenario_no_tools, scenario_one_tool, scenario_several_calls_and_steps, scenario_tool_error,
             scenario_endless_loop, scenario_too_many_calls, scenario_thought_signature]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.__name__)
def test_the_graph_agent_gives_the_same_result_as_the_hand_written_agent(demo_db, scenario):
    outcomes = []
    for agent_class in (Agent, GraphAgent):
        replies, options = scenario()
        client = FakeClient(replies)
        result = agent_class(demo_db, client=client, model="m", **options).ask("question")
        outcomes.append((result, client.requests))
    (expected, expected_requests), (got, got_requests) = outcomes
    assert got == expected                          # answer, tool calls, finished, whole conversation
    assert got_requests == expected_requests        # the model was asked the same things


def test_follow_up_question_keeps_the_conversation(demo_db):
    client = FakeClient([reply("First answer."), reply("Second answer.")])
    agent = GraphAgent(demo_db, client=client)
    first = agent.ask("one")
    second = agent.ask("two", history=first.messages)
    assert [m["role"] for m in client.requests[1]["messages"]] == ["system", "user", "assistant", "user"]
    assert second.answer == "Second answer."


def test_the_graph_has_the_three_nodes_and_the_routes(demo_db):
    agent = GraphAgent(demo_db, client=FakeClient([]))
    nodes = set(agent.graph.get_graph().nodes)
    assert {"model", "tools", "give_up"} <= nodes
    assert agent.after_model({"messages": [{"role": "assistant", "content": "x", "tool_calls": [{}]}]}) == "tools"
    assert agent.after_model({"messages": [{"role": "assistant", "content": "x"}]}) == "__end__"
    assert agent.after_tools({"steps": 2}) == "model" and agent.after_tools({"steps": 6}) == "give_up"
    assert "model" in agent.diagram() and "tools" in agent.diagram()


def test_the_graph_agent_cannot_change_the_database(demo_db):
    agent = GraphAgent(demo_db, client=FakeClient([reply("ok")]))
    with pytest.raises(Exception):
        agent.conn.execute("DELETE FROM records")
