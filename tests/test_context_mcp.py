"""Smaller context and application fixes. Fake servers, no model."""

import asyncio
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

from core.schema import json_objects  # noqa: E402
from core.tools import _app_group, _is_base64_spec  # noqa: E402
from fake_mcp import SERVERS, Apps  # noqa: E402
from test_mcp_apps import call, connect  # noqa: E402


class Fixes(unittest.TestCase):
  def test_values_and_declarations(self):
    self.assertEqual(5, json_objects({"type": "integer"}, 5.0))
    self.assertIsInstance(json_objects({"type": "integer"}, 5.0), int)
    self.assertTrue(_is_base64_spec("data", {"type": "string", "contentEncoding": "base64"}))
    self.assertEqual("invoice", _app_group("get_invoice_lines"))
    self.assertEqual("crm", _app_group("crm_get_record"))

  def test_an_unprefixed_name_and_an_empty_search(self):
    agent = connect(Apps(SERVERS["email"]))
    self.assertIn("done", asyncio.run(agent.run_tool("mcp_call", {"tool": "search_messages", "arguments": {}})))
    self.assertIn("They are about:", agent.find_mcp("zzzz"))

  def test_an_unread_change_is_asked_to_be_read_back_once(self):
    agent = connect(Apps(SERVERS["email"]))
    call(agent, "send_message", to="a@example.com")
    self.assertIn("send_message", agent.unread_changes())
    self.assertEqual("", agent.unread_changes())

  def test_a_change_that_was_read_back_is_not_asked(self):
    agent = connect(Apps(SERVERS["email"]))
    call(agent, "send_message", to="a@example.com")
    call(agent, "search_messages", query="a")
    self.assertEqual("", agent.unread_changes())

  def test_the_receipt_of_a_change_survives_a_cut(self):
    agent = connect(Apps(SERVERS["email"]))
    result = call(agent, "send_message", to="a@example.com")
    agent.receipts[result + "x" * 3000] = "[action send ok: CASE-48213]\n"
    async def keep(text, suffix=".txt"):
      return {"characters": len(text), "incomplete": False, "sha256": "0", "path": "/tmp/x"}
    agent.save_evidence = keep
    self.assertIn("CASE-48213", asyncio.run(agent.stub(result + "x" * 3000)))


if __name__ == "__main__":
  unittest.main(verbosity=2)
