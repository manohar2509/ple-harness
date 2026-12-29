"""The evaluator's protocol, through serve_forever and a real websockets client."""

import asyncio
import json
from pathlib import Path
import socket
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from websockets.asyncio.client import connect  # noqa: E402

import taskbridge  # noqa: E402


async def talk(handler, first, after=None):
  """Sends `first`, answers every exec, and returns what the harness sent."""
  with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
  server = asyncio.create_task(taskbridge.serve_forever(handler, port))
  try:
    for _ in range(100):
      try:
        ws = await connect(f"ws://127.0.0.1:{port}")
        break
      except OSError:
        await asyncio.sleep(0.02)
    got = []
    async with ws:
      await ws.send(first)
      async for frame in ws:
        msg = json.loads(frame)
        got.append(msg)
        if msg["type"] == "exec":
          if after == "cancel":
            await ws.send(json.dumps({"type": "cancel"}))
          else:
            await ws.send("not json")  # an unreadable line does not end the run
            await ws.send(json.dumps({"type": "result", "id": msg["id"], "ok": True, "exit_code": 0,
                                      "stdout": "out", "stderr": ""}))
        if msg["type"] in ("done", "error"):
          break
    return got
  finally:
    server.cancel()
    await asyncio.gather(server, return_exceptions=True)


TASK = json.dumps({"type": "task", "instruction": "List the files.", "workdir": "/app"})


class Protocol(unittest.TestCase):
  def test_a_task_an_exec_and_the_answer(self):
    async def solve(session):
      return (await session.exec("ls"))["stdout"]
    got = asyncio.run(talk(solve, TASK))
    self.assertEqual("out", got[-1]["final_message"], got)

  def test_cancel_still_ends_with_done(self):
    async def solve(session):
      session.final_message = "so far"
      return (await session.exec("sleep 9"))["stdout"]
    got = asyncio.run(talk(solve, TASK, "cancel"))
    self.assertEqual(("done", "so far"), (got[-1]["type"], got[-1]["final_message"]), got)

  def test_a_crash_and_a_wrong_first_message_are_errors(self):
    async def solve(session):
      raise ValueError("boom")
    self.assertIn("boom", asyncio.run(talk(solve, TASK))[-1]["message"])
    self.assertEqual("error", asyncio.run(talk(solve, "{}"))[-1]["type"])


if __name__ == "__main__":
  unittest.main(verbosity=2)
