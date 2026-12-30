"""The task applications end to end against five fake servers: declarations, calls, failures."""

import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

from classify import is_read_only  # noqa: E402
import core.tools as tool_module  # noqa: E402
from harness import Agent  # noqa: E402
from fake_mcp import APPS, GATEWAY, SERVERS, VERBS, Apps  # noqa: E402
from test_bad_request import violations  # noqa: E402

READS = set(VERBS[:8])


def connect(server):
  agent = Agent(server)
  with patch.object(tool_module, "MCP_START_WAITS", (0.01, 0.01)):
    asyncio.run(agent.connect_mcp())
  return agent


def call(agent, name, **args):
  return asyncio.run(agent.run_tool("mcp_call", {"tool": f"office0__{name}", "arguments": args}))


class Applications(unittest.TestCase):
  def test_every_declaration_of_every_server_is_one_the_endpoint_takes(self):
    for label, tools in SERVERS.items():
      agent = connect(Apps(tools))
      for declared in agent.tools:
        made = declared["function"]
        self.assertRegex(made["name"], r"^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$")
        self.assertEqual([], violations(made["parameters"]), f"{label} {made['name']}")

  def test_every_tool_is_listed_and_callable_through_the_broker(self):
    for label, tools in SERVERS.items():
      server = Apps(tools)
      agent = connect(server)
      self.assertEqual(len(tools), len(agent.mcp), label)
    server = Apps(SERVERS["cad"])
    self.assertIn("done", call(connect(server), "get_tree", node={"child": {}}))  # a schema that refers to itself

  def test_an_answer_behind_a_progress_notification_is_read(self):
    self.assertIn("done", call(connect(Apps(SERVERS["cad"], sse=True)), "list_models"))

  def test_a_change_that_ran_and_answered_502_is_not_sent_again(self):
    server = Apps(SERVERS["email"])
    agent = connect(server)
    server.fail["tools/call"] = ["run then 502"]
    self.assertIn("error", call(agent, "send_message", to="a@example.com"))
    self.assertEqual(["send_message"], server.ran)

  def test_a_read_that_answered_502_is_sent_again(self):
    server = Apps(SERVERS["email"])
    agent = connect(server)
    server.fail["tools/call"] = ["run then 502"]
    self.assertIn("done", call(agent, "search_messages", query="x"))
    self.assertEqual(["search_messages"] * 2, server.ran)

  def test_a_lost_session_is_replaced(self):
    server = Apps(SERVERS["email"])
    agent = connect(server)
    server.sessions.clear()
    self.assertIn("done", call(agent, "search_messages", query="x"))

  def test_each_fault_of_a_server_is_an_answer_the_worker_can_read(self):
    for knob, expected in (("slow", "done"), ("image", ""), ("sse error", "error"), ("closed", "error")):
      with self.subTest(knob):
        server = Apps(SERVERS["email"])
        agent = connect(server)
        server.fail["tools/call"] = [knob, knob]
        said = call(agent, "send_message", to="a@example.com")
        self.assertIsInstance(said, str)
        self.assertIn(expected, said)

  def test_a_session_refused_with_400_is_replaced(self):
    server = Apps(SERVERS["email"])
    agent = connect(server)
    server.fail["tools/call"] = ["session 400"]
    self.assertIn("done", call(agent, "search_messages", query="x"))

  def test_a_server_that_refuses_at_first_is_reached(self):
    server = Apps(SERVERS["sheet"])
    server.fail["initialize"] = ["refuse"]
    self.assertEqual(2, len(connect(server).mcp))

  def test_reads_and_changes_in_both_namings_of_a_gateway(self):
    wrong = [t["name"] for t in GATEWAY
             if is_read_only(t) != (t["name"].split("_")[1 if t["name"].split("_")[0] in APPS else 0] in READS)]
    self.assertEqual([], wrong)


if __name__ == "__main__":
  unittest.main(verbosity=2)
