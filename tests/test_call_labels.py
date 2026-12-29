"""Every model call is logged under what it was for, also when calls run at the same time."""

import asyncio
from pathlib import Path
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harness  # noqa: E402
from core.gateway import Reply  # noqa: E402


class Session:
  workdir, instruction, final_message, limits, mcp_servers = "/app", "do it", "", {}, []

  def time_left(self):
    return None

  async def log(self, message):
    pass


class Labels(unittest.TestCase):
  def test_side_calls_carry_their_purpose(self):
    agent = harness.Agent(Session())
    seen = []
    agent.event = lambda kind, **fields: seen.append(fields["who"])

    async def complete(*args, **kwargs):
      await asyncio.sleep(0.01)
      await agent.log_call(Reply(), 0.1, True)
      return types.SimpleNamespace(text="x", calls={})

    agent.complete = complete

    async def both():
      await asyncio.gather(agent.side_text("s", "u", who="asks"), agent.side_text("s", "u", who="coverage"))
      await agent.side_text("s", "u")
      agent.role = "checker"
      await agent.side_text("s", "u")

    asyncio.run(both())
    self.assertEqual(["asks", "coverage", "notes", "checker"], seen)


if __name__ == "__main__":
  unittest.main(verbosity=2)
