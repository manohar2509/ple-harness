"""Second-review card T56: patterns that must stay linear, faults over real HTTP, and old Python. No model is used."""

import ast
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MODEL_NAME", "test-model")

MODULES = ["harness", "config", "solids", "clauses", "checks", "intake", "classify", "taskbridge", "core.errors", "core.tools",
           "core.schema", "core.gateway", "core.context", "core.util", "core.actions", "core.budget", "stages.intake",
           "stages.quality", "stages.limits", "stages.verdicts", "stages.recheck", "stages.improve", "stages.basis"]
SHAPES = ["a ", "1.", "a.", "- ", "(1) ", "x/", "| ", "no ", "the model ", "\n", " ", "A-1 ", "=", "**", "[", "{\"a\":"]


def patterns():
  import importlib
  seen = {}
  for name in MODULES:
    module = importlib.import_module(name)
    for key, value in list(vars(module).items()):
      values = [value] + (list(vars(value).values()) if isinstance(value, type) and value.__module__ == name else [])
      for found in values:
        if isinstance(found, re.Pattern) and isinstance(found.pattern, str):
          seen.setdefault((found.pattern, found.flags), (f"{name}.{key}", found))
  # these are only ever tried at the start of one line of a reply (.match), where they cannot run through the text again
  lines = ("OUTPUTS_LINE", "RULES_LINE", "SCORED_LINE", ".OPENS")
  return [(name, p) for name, p in seen.values() if not name.endswith(lines)]


def cost(pattern, text):
  start = time.perf_counter()
  for n, _ in enumerate(pattern.finditer(text)):
    if n > 2000:
      break
  return time.perf_counter() - start


class Scaling(unittest.TestCase):
  def test_no_pattern_of_the_serve_process_grows_much_faster_than_its_text(self):
    slow = []
    for name, pattern in patterns():
      for shape in SHAPES:
        small = cost(pattern, (shape * 10_000)[:10_000])
        if small < 0.04:
          continue
        large = cost(pattern, (shape * 20_000)[:20_000])
        if large > 0.2 and large > 3 * small:
          slow.append(f"{name} on {shape!r}: {small:.2f} s then {large:.2f} s")
          break
    self.assertEqual([], slow)


class OldPython(unittest.TestCase):
  def test_every_program_held_as_text_parses_as_python_3_8(self):
    count = 0
    for path in [*ROOT.glob("*.py"), *ROOT.glob("core/*.py"), *ROOT.glob("stages/*.py")]:
      for node in ast.walk(ast.parse(path.read_text())):
        text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
        if "\nimport " not in "\n" + text or "\n" not in text.strip():
          continue
        try:
          ast.parse(text)
        except SyntaxError:
          continue  # prose that says "import", or a part of a program
        count += 1
        with self.subTest(file=path.name, line=node.lineno):
          ast.parse(text, feature_version=(3, 8))
          self.assertNotRegex(text, r"\.remove(?:prefix|suffix)\(")
    self.assertGreaterEqual(count, 5)


class Faulty(BaseHTTPRequestHandler):
  """One fault of an endpoint before the answer."""

  mode, seen = "", 0

  def log_message(self, *args):
    pass

  def chunk(self, content, finish):
    one = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m",
           "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}]}
    self.wfile.write(f"data: {json.dumps(one)}\n\n".encode())

  def do_POST(self):
    self.rfile.read(int(self.headers["content-length"]))
    kind = type(self)
    kind.seen += 1
    if kind.mode == "http400" and kind.seen == 1:
      body = b'{"error": {"message": "something about this request was not liked"}}'
      self.send_response(400)
      self.send_header("content-type", "application/json")
      self.send_header("content-length", str(len(body)))
      self.end_headers()
      self.wfile.write(body)
      return
    self.send_response(200)
    self.send_header("content-type", "text/event-stream")
    self.end_headers()
    if kind.mode == "badjson" and kind.seen == 1:
      self.wfile.write(b"data: {not json\n\n")
      return
    if kind.mode == "ping":  # a keep-alive with no data, in every stream
      self.wfile.write(b"event: ping\ndata:\n\nevent: ping\n\n")
    if kind.mode == "filter2" and kind.seen <= 2:
      self.chunk("", "content_filter")
    else:
      self.chunk("The answer is 42.", "stop")
    self.wfile.write(b"data: [DONE]\n\n")


class Faults(unittest.TestCase):
  def test_each_fault_still_ends_with_the_answer(self):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Faulty)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    self.addCleanup(server.shutdown)
    os.environ.update(MODEL_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1", MODEL_API_KEY="x", REASONING_EFFORT="off",
                      REVIEW_PASS="0", LIMITS_CHECK="0", RECHECK="0", ASK_LIST="0")
    import serve
    import test_protocol as protocol
    from core import gateway
    gateway.LADDER_PAUSE = 0
    for mode, requests in (("badjson", 2), ("http400", 2), ("filter2", 3), ("ping", 1)):
      with self.subTest(mode), tempfile.TemporaryDirectory() as workdir:
        Faulty.mode, Faulty.seen, protocol.WORKSPACE[0] = mode, 0, workdir
        task = json.dumps({"type": "task", "instruction": "Say the answer.", "workdir": workdir})

        async def solve(session):
          return await serve.Agent(session).run()

        got = asyncio.run(protocol.talk(solve, task, "shell"))
        self.assertEqual("done", got[-1]["type"], got[-1])
        self.assertIn("The answer is 42.", got[-1]["final_message"])
        self.assertGreaterEqual(Faulty.seen, requests)


if __name__ == "__main__":
  unittest.main(verbosity=2)
