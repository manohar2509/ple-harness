"""Second-review cards for applications and errors: T42, T43, T52, T53, T61, T62. No model is used."""

import asyncio
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import taskbridge  # noqa: E402
from core import actions, errors, schema, tools  # noqa: E402
from harness import Agent  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402


class Words(unittest.TestCase):
  def test_the_words_of_an_application_are_not_a_failing_connection(self):
    for text in ("the drainage network is locked by another user", "No temporary works design found",
                 "Invalid date format, try again with YYYY-MM-DD", "Feeder F2 exceeds the network capacity",
                 "EOF while parsing the IFC file header"):
      self.assertEqual("permanent", errors.classify(text), text)
    for text in ("temporarily unavailable", "network is unreachable", "temporary failure in name resolution",
                 "unexpected EOF", "HTTP 503"):
      self.assertEqual("transient", errors.classify(text), text)


class Shapes(unittest.TestCase):
  def test_a_recursive_tool_stays_native(self):
    spec = {"type": "object", "properties": {"tree": {"$ref": "#/$defs/n"}},
            "$defs": {"n": {"type": "object", "properties": {"child": {"$ref": "#/$defs/n"}}}}}
    copy = schema.model_schema(spec, marked=True)
    self.assertIsNotNone(copy)
    self.assertIn("JSON object:", json.dumps(copy))

  def test_types_and_formats_fit_the_subset(self):
    spec = {"type": "object", "properties": {
        "cell": {"type": ["string", "number"]},
        "id": {"type": "string", "format": "int64"},
        "at": {"type": "integer", "format": "date-time"},
        "n": {"const": 2},
        "none": {"type": "null"},
        "pair": {"type": "array", "prefixItems": [{"type": "number"}, {"type": "number"}]}}}
    got = schema.model_schema(spec)["properties"]
    self.assertEqual([{"type": "string"}, {"type": "number"}], got["cell"]["anyOf"])
    self.assertNotIn("type", got["cell"])
    self.assertNotIn("format", got["id"])
    self.assertNotIn("format", got["at"])
    self.assertEqual("integer", got["n"]["type"])
    self.assertNotEqual("null", got["none"]["type"])
    self.assertEqual({"type": "number"}, got["pair"]["items"])


class ReadBack(unittest.TestCase):
  def test_a_read_of_the_mail_does_not_read_the_tracker_back(self):
    agent = Agent(MemorySession([]))
    agent.mcp = {"apps__mail_list": (None, {"name": "mail_list", "annotations": {"readOnlyHint": True}})}
    server = object()
    agent._mcp_observations = {id(server): 0}

    async def note():
      await agent.note_action("k", "apps__tracker_update_ticket", {}, "ok", "done", server=server)

    asyncio.run(note())
    agent._mcp_observations[id(server)] = 1
    agent._mcp_app_observations = {(id(server), actions._app_keys("mail")[0]): 1}
    self.assertIn("tracker_update_ticket", agent.unread_changes())


class Receipts(unittest.TestCase):
  def test_the_id_of_a_case_survives_the_turn_meter(self):
    body = json.dumps({"note": "x" * 600, "id": "CASE-48213", "tail": "y" * 600})
    receipt = actions.receipt("apps__case_create", "ok", body)
    self.assertIn("CASE-48213", receipt)
    agent = Agent(MemorySession([]))
    agent.receipts = {body: receipt}
    self.assertEqual(receipt, agent.receipt_of(body + "\n[3 minutes left] hurry"))


class Sessions(unittest.TestCase):
  def test_the_refusals_of_other_servers_are_a_lost_session(self):
    for status, body in ((400, "Bad Request: No valid session ID provided"), (400, "Bad Request: Server not initialized"),
                         (404, "404 page not found")):
      self.assertTrue(taskbridge.session_refused(status, body), body)
    self.assertFalse(taskbridge.session_refused(400, "invalid params"))


class Records(unittest.TestCase):
  def test_requests_read_in_an_application_reach_the_ask_list(self):
    agent = Agent(MemorySession([]))
    agent.messages = [{"role": "system", "content": "s"}]
    agent.session.instruction = "Reply to the request in the project mailbox."
    said = []

    async def side_text(system, user, **kwargs):
      said.append(user)
      return "1. State the pour date.\n2. Name the crane."

    agent.side_text = side_text
    agent.app_records = ["mail_read: Please state the pour date and name the crane. " + "Context. " * 80]
    asyncio.run(agent.list_asks(records=True))
    self.assertEqual(2, len(agent.asks))
    self.assertIn("pour date", said[0])
    self.assertEqual(1, len(agent.messages))


if __name__ == "__main__":
  unittest.main(verbosity=2)
