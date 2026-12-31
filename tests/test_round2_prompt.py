"""Second-review cards for the prompt and the application tools: T64, T69. No model is used."""

import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import config  # noqa: E402
from harness import Agent, prompt_sections  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402


class Sections(unittest.TestCase):
  def test_each_form_gets_only_its_sections(self):
    cases = [  # instruction, application tools, register, limits
        ("Answer the question about the pump curve.", True, False, False),
        ("Review the contract and write `output/memo.md`.", True, False, False),
        ("Deliver a requirements register in `output/register.csv`.", False, True, True),
        ("Write the cable schedule to `output/schedule.xlsx`.", False, False, True),
        ("Pack the results into `output/submission.zip`.", True, False, True),
        ("Route the trays in `output/model.ifc`, as short as possible.", True, False, True),
        ("Size the pump for the plant.", False, False, True),
    ]
    for brief, apps, register, limits in cases:
      got = prompt_sections(brief, apps, scored=False, solids_needed=False)
      self.assertEqual((register, limits), (bool(got["register"]), bool(got["limits"])), brief)

  def test_the_prompt_did_not_grow(self):
    whole = len(config.SYSTEM) + len(config.REGISTER_HINT) + len(config.LIMITS_HINT)
    self.assertLess(whole, 6750)  # 6600 until the rule on changed arrangements and ranges (31 Dec 2026)
    for old in ("or else they, give", "what fixed your inputs", "where nothing may stand", "that very thing"):
      self.assertNotIn(old, config.SYSTEM + config.REGISTER_HINT + config.LIMITS_HINT)


class Applications(unittest.TestCase):
  def test_a_search_for_email_finds_the_mail_tools(self):
    agent = Agent(MemorySession([]))

    class Server:
      name = "apps"

    agent.mcp = {"apps__mail_send": (Server(), {"name": "mail_send", "description": "Send."}),
                 "apps__crane_book": (Server(), {"name": "crane_book", "description": "Book a crane."})}
    self.assertEqual("apps__mail_send", agent.rank_mcp("email")[0][0][0])

  def test_an_id_the_answer_does_not_name_is_asked_for_once(self):
    agent = Agent(MemorySession([]))
    agent.actions = {"k": {"status": "ok", "tool": "apps__ticket_create", "result": '{"id": "WO-4471"}'}}
    self.assertIn("WO-4471", agent.unnamed_ids("Done."))
    self.assertEqual("", agent.unnamed_ids("Done."))


if __name__ == "__main__":
  unittest.main(verbosity=2)
