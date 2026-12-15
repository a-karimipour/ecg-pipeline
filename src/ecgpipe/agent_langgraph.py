"""The same agent as in agent.py, written as a LangGraph graph.

agent.py has the loop written by hand. Here the loop is a graph with three nodes:

    START -> model --(the model asked for tools)--> tools --> model ...
                   \\--(the model answered)-------> END
                   tools --(too many model calls)--> give_up --> END

The graph does not change what the agent does. It uses the same system prompt, the same
six read-only tools (tools.py) and the same limits, and it returns the same AgentResult,
so ecgpipe-eval can run the same questions on both agents and we can compare the results.

What the graph adds is that the steps are named and visible: the state (messages, tool
calls, step counter) is one object, each node changes only its own part of it, and the
route after each node is a small function that can be tested alone.

The messages are plain dictionaries in the OpenAI format, as in agent.py. LangChain chat
models are not used, so the provider handling in agent.py (for example the Gemini
thought_signature) stays exactly the same.
"""
import json
import operator
import os
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

from .agent import SYSTEM_PROMPT, AgentResult, _tool_call_message, make_client
from .tools import TOOL_SCHEMAS, call_tool, open_readonly

GIVE_UP_ANSWER = "I could not finish: the question needed more tool calls than allowed."


class State(TypedDict):
    # operator.add means: a node returns only the NEW items and LangGraph appends them
    messages: Annotated[list, operator.add]     # the whole conversation (OpenAI format)
    calls: Annotated[list, operator.add]        # every tool call, in order, for the report
    steps: int                                  # how many times the model was asked for this question
    finished: bool                              # False if we gave up


class GraphAgent:
    """Same use as Agent: GraphAgent(db_path).ask(question) returns an AgentResult."""

    def __init__(self, db_path="data/ecg.db", client=None, model=None, max_steps=6, max_tool_calls=30):
        from .agent import DEFAULT_MODEL
        self.conn = open_readonly(db_path)
        self.model = model or os.environ.get("ECGPIPE_MODEL", DEFAULT_MODEL)
        self.max_steps = max_steps
        self.max_tool_calls = max_tool_calls
        self.client = client if client is not None else make_client()
        self.graph = self._build()

    # ---------------------------------------------------------- the nodes

    def _model_node(self, state):
        """Ask the model. It answers in text or asks for tools."""
        response = self.client.chat.completions.create(
            model=self.model, messages=state["messages"], tools=TOOL_SCHEMAS)
        message = response.choices[0].message
        if message.tool_calls:
            new = {"role": "assistant", "content": message.content,
                   "tool_calls": [_tool_call_message(c) for c in message.tool_calls]}
        else:
            new = {"role": "assistant", "content": message.content}
        return {"messages": [new], "steps": state["steps"] + 1}

    def _tools_node(self, state):
        """Run every tool the model asked for, and give the results back as 'tool' messages."""
        already = sum(not c.get("refused") for c in state["calls"])
        new_messages, new_calls = [], []
        for call in state["messages"][-1]["tool_calls"]:
            name, arguments = call["function"]["name"], call["function"]["arguments"]
            if already >= self.max_tool_calls:
                result = json.dumps({"error": f"tool call limit reached ({self.max_tool_calls} per question); "
                                              "answer with what you have and say that the answer may be incomplete"})
                new_calls.append({"name": name, "arguments": arguments, "result": result, "refused": True})
            else:
                result = call_tool(self.conn, name, arguments)
                new_calls.append({"name": name, "arguments": arguments, "result": result})
                already += 1
            new_messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        return {"messages": new_messages, "calls": new_calls}

    def _give_up_node(self, state):
        return {"messages": [{"role": "assistant", "content": GIVE_UP_ANSWER}], "finished": False}

    # ---------------------------------------------------------- the routes

    @staticmethod
    def after_model(state):
        """Tools asked for -> run them. Otherwise the last message is the answer."""
        return "tools" if state["messages"][-1].get("tool_calls") else END

    def after_tools(self, state):
        """Ask the model again, unless it has used all its steps."""
        return "give_up" if state["steps"] >= self.max_steps else "model"

    # ---------------------------------------------------------- the graph

    def _build(self):
        graph = StateGraph(State)
        graph.add_node("model", self._model_node)
        graph.add_node("tools", self._tools_node)
        graph.add_node("give_up", self._give_up_node)
        graph.add_edge(START, "model")
        graph.add_conditional_edges("model", self.after_model, {"tools": "tools", END: END})
        graph.add_conditional_edges("tools", self.after_tools, {"model": "model", "give_up": "give_up"})
        graph.add_edge("give_up", END)
        return graph.compile()

    def diagram(self):
        """The graph as Mermaid text (for the README)."""
        return self.graph.get_graph().draw_mermaid()

    def ask(self, question, history=None):
        """Answer one question. Pass result.messages as history to ask a follow-up question."""
        messages = list(history) if history else [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.append({"role": "user", "content": question})
        final = self.graph.invoke({"messages": messages, "calls": [], "steps": 0, "finished": True})
        answer = final["messages"][-1]["content"] or ""
        return AgentResult(answer, final["calls"], final["finished"], final["messages"])
