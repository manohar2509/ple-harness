"""Task applications: no stale session id, a server that starts late is reached, the broker is always there.

A fake server over the session's http. No evaluator, grader or model is used.
"""

import asyncio
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import core.tools as tool_module
from harness import Agent
from test_tool_broker import MemorySession, definition


class Server(MemorySession):
  """Issues session ids and refuses one it no longer knows; `down` methods answer 503."""

  def __init__(self):
    super().__init__([definition("close_case", "close"), definition("get_case", "read")])
    self.sessions, self.down, self.seen, self.ran = set(), {}, [], []

  async def http(self, url, method="POST", headers=None, body=b"", timeout_sec=300):
    message = json.loads(body)
    rpc, sid = message["method"], (headers or {}).get("Mcp-Session-Id")
    self.seen.append((rpc, sid))
    answer = lambda status, result=None, extra=None: {
        "status": status, "headers": extra or {}, "truncated": False,
        "body": b"Session not found" if result is None else
        json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "result": result}).encode()}
    if self.down.get(rpc, 0) > 0:
      self.down[rpc] -= 1
      return answer(503)
    if rpc == "initialize":
      if sid:
        return answer(404)
      sid = f"s{len(self.seen)}"
      self.sessions.add(sid)
      return answer(200, {"protocolVersion": "2025-06-18"}, {"mcp-session-id": sid})
    if sid not in self.sessions:
      return answer(404)
    if rpc == "notifications/initialized":
      return answer(202, {})
    if rpc == "tools/list":
      return answer(200, {"tools": self.tools})
    self.ran.append(message["params"]["name"])
    return answer(200, {"content": [{"type": "text", "text": "done"}]})


class Sessions(unittest.TestCase):
  def connect(self, server):
    agent = Agent(server)
    with patch.object(tool_module, "MCP_START_WAITS", (0.01, 0.01)):
      asyncio.run(agent.connect_mcp())
    return agent

  def call(self, agent, name, **args):
    return asyncio.run(agent.run_tool("mcp_call", {"tool": f"office0__{name}", "arguments": args}))

  def test_a_second_start_does_not_carry_the_old_session(self):
    server = Server()
    server.down = {"tools/list": 1}
    self.assertIn("office0__close_case", self.connect(server).mcp)

  def test_after_a_refused_session_the_next_change_runs(self):
    server = Server()
    agent = self.connect(server)
    server.sessions.clear()
    self.assertIn("did not run", self.call(agent, "close_case", id=1))
    self.assertIn("done", self.call(agent, "close_case", id=1))
    self.assertEqual(["close_case"], server.ran)

  def test_after_a_failed_reopening_nothing_is_sent_without_a_session(self):
    server = Server()
    agent = self.connect(server)
    server.sessions.clear()
    self.call(agent, "close_case", id=1)
    server.down = {"initialize": 1}
    second = self.call(agent, "close_case", id=3)
    self.assertNotIn("unknown outcome", second)
    self.assertIn("done", self.call(agent, "close_case", id=2))
    self.assertEqual(["close_case"], server.ran)

  def test_a_server_that_was_down_at_start_is_reached_later(self):
    server = Server()
    server.down = {"initialize": 3}
    agent = self.connect(server)
    self.assertEqual({}, agent.mcp)
    self.assertIn("mcp_call", [t["function"]["name"] for t in agent.tools])
    agent.mcp_tried_at = -1e9  # half a minute later
    self.assertIn("done", self.call(agent, "close_case", id=1))


if __name__ == "__main__":
  unittest.main(verbosity=2)
