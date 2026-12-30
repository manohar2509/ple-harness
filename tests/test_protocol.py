"""The evaluator's protocol, through serve_forever and a real websockets client."""

import asyncio
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
import socket
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from websockets.asyncio.client import connect  # noqa: E402

import taskbridge  # noqa: E402

WORKSPACE = [""]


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
          elif after == "shell":
            done = subprocess.run(["bash", "-c", msg["command"]], capture_output=True, cwd=WORKSPACE[0])
            out = (done.stdout + done.stderr).decode("utf-8", "replace")
            await ws.send(json.dumps({"type": "result", "id": msg["id"], "ok": True, "exit_code": done.returncode,
                                      "output": out[:100_000], "truncated": len(out) > 100_000, "timed_out": False}))
          else:
            await ws.send("not json")  # an unreadable line does not end the run
            await ws.send(json.dumps({"type": "result", "id": msg["id"], "ok": True, "exit_code": 0,
                                      "stdout": "out", "stderr": ""}))
        elif msg["type"] in ("read_file", "write_file"):
          path = os.path.join(WORKSPACE[0], msg["path"])
          try:
            if msg["type"] == "write_file":
              os.makedirs(os.path.dirname(path), exist_ok=True)
              data = base64.b64decode(msg["content_b64"])
              with open(path, "ab" if msg.get("append") else "wb") as f:
                f.write(data)
              reply = {"ok": True, "size": len(data)}
            else:
              data = Path(path).read_bytes()
              reply = {"ok": True, "content_b64": base64.b64encode(data).decode(), "size": len(data), "truncated": False}
          except OSError as exc:
            reply = {"ok": False, "error": str(exc)}
          await ws.send(json.dumps({"type": "result", "id": msg["id"], **reply}))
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


class Model(BaseHTTPRequestHandler):
  """Two calls in one reply, their arguments split over chunks, a usage chunk; then the answer."""

  def log_message(self, *args):
    pass

  def do_POST(self):
    body = json.loads(self.rfile.read(int(self.headers["content-length"])))
    self.send_response(200)
    self.send_header("content-type", "text/event-stream")
    self.end_headers()
    ran = any(m.get("role") == "tool" for m in body["messages"])
    call = lambda i, **f: {"tool_calls": [{"index": i, **f}]}
    deltas = [{"content": "The file is written."}] if ran or not body.get("tools") else [
        call(0, id="a", type="function", function={"name": "bash", "arguments": '{"command": "mkdir -p out && ec'}),
        call(1, id="b", type="function", function={"name": "bash", "arguments": '{"command": "pwd"}'}),
        call(0, function={"arguments": 'ho 7 > out/n.txt"}'})]
    chunks = [{"choices": [{"index": 0, "delta": d, "finish_reason": None}]} for d in deltas]
    chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop" if ran else "tool_calls"}]})
    chunks.append({"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}})
    for chunk in chunks:
      chunk.update(id="x", object="chat.completion.chunk", created=0, model="m")
      self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
    self.wfile.write(b"data: [DONE]\n\n")


class WholeRun(unittest.TestCase):
  def test_the_agent_in_a_task_folder_below_the_working_directory(self):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    self.addCleanup(server.shutdown)
    os.environ.update(MODEL_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1", MODEL_NAME="test-model",
                      MODEL_API_KEY="x", REASONING_EFFORT="off", REVIEW_PASS="0", LIMITS_CHECK="0", RECHECK="0", ASK_LIST="0")
    import serve
    with tempfile.TemporaryDirectory() as workdir:
      WORKSPACE[0] = workdir
      Path(workdir, "task").mkdir()
      task = json.dumps({"type": "task", "instruction": f"You are working in {workdir}/task. Write a number to `out/n.txt`.",
                         "workdir": workdir})
      got = asyncio.run(talk(serve.solve, task, "shell"))
      self.assertEqual("7\n", Path(workdir, "task", "out", "n.txt").read_text())
      written = [p.read_text().strip() for p in Path(workdir).rglob("n.txt")]
    self.assertEqual("done", got[-1]["type"], got[-3:])
    self.assertIn("The file is written.", got[-1]["final_message"])
    self.assertEqual(["7"], written)  # the arguments came in pieces, and both calls of the reply ran


if __name__ == "__main__":
  unittest.main(verbosity=2)
