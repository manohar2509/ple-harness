"""The entry starts and makes a model call with nothing but what requirements.lock installs.

Every other package of this machine is blocked, as the evaluation build does not have it. A fake model server answers.
"""

from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]

PROBE = r'''
import importlib.abc, importlib.metadata, re, sys
root = sys.argv[1]
norm = lambda name: re.sub(r"[-_.]+", "-", name).lower()
locked = {norm(m) for m in re.findall(r"(?m)^([A-Za-z0-9_.-]+)==", open(root + "/requirements.lock").read())}
allowed = set(sys.stdlib_module_names) | {
    module for module, packages in importlib.metadata.packages_distributions().items()
    if any(norm(p) in locked for p in packages)}
own = {p.stem for p in __import__("pathlib").Path(root).glob("*.py")} | {"core", "stages"}


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        top = name.split(".")[0]
        if top not in allowed | own and not top.startswith("_sysconfigdata"):  # the interpreter's own, named per platform
            raise ModuleNotFoundError(f"{name} is not in requirements.lock", name=name)


sys.meta_path.insert(0, Blocker())
sys.path.insert(0, root)
if len(sys.argv) > 2:
    __import__(sys.argv[2])
    raise SystemExit(0)

import json, os, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Model(BaseHTTPRequestHandler):
    called = False

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        chunk = {"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "m",
                 "choices": [{"index": 0, "delta": {"content": "Done."}, "finish_reason": "stop"}]}
        if not Model.called:
            Model.called = True
            call = {"index": 0, "id": "a", "type": "function", "function": {"name": "bash", "arguments": '{"command": "pwd"}'}}
            chunk["choices"][0] = {"index": 0, "delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}
        body = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ.update(MODEL_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1", MODEL_API_KEY="none",
                  MODEL_NAME="gemini-4-hydrogen")
import asyncio
import serve
import taskbridge
ran = []


class Session:
    workdir, instruction, final_message, limits, mcp_servers = "/app", "do it", "", {}, []

    def time_left(self):
        return None

    async def exec(self, command, timeout_sec=300):
        ran.append(command)
        return {"exit_code": 0, "output": "", "stdout": "", "stderr": ""}

    async def read_file(self, path):
        raise taskbridge.TaskError("no such file")

    async def write_file(self, path, content, *a, **k):
        return None

    async def log(self, text):
        return None

    def __getattr__(self, name):
        async def nothing(*a, **k):
            return None
        return nothing


os.environ.update(RECHECK="0", REVIEW_PASS="0")
text = asyncio.run(serve.Agent(Session()).run())
assert any(c == "pwd" or c.endswith("pwd") for c in ran), ran[-3:]
print(text)
'''


def probe(*extra):
  return subprocess.run([sys.executable, "-I", "-c", PROBE, str(ROOT), *extra], capture_output=True, text=True, timeout=120)


class Clean(unittest.TestCase):
  def test_the_entry_starts_and_calls_the_model_with_the_locked_packages_only(self):
    result = probe()
    self.assertEqual(0, result.returncode, result.stderr[-1500:])
    self.assertEqual("Done.", result.stdout.strip())

  def test_a_package_outside_the_lock_is_blocked(self):
    result = probe("pypdf")
    self.assertNotEqual(0, result.returncode)
    self.assertIn("not in requirements.lock", result.stderr)

  def test_every_pin_of_the_requirements_is_in_the_lock(self):
    lock = (ROOT / "requirements.lock").read_text()
    for pin in (ROOT / "requirements.txt").read_text().split():
      self.assertIn(pin + " ", lock)
    self.assertIn("--require-hashes -r {src}/requirements.lock", (ROOT / "submission.yaml").read_text())


if __name__ == "__main__":
  unittest.main(verbosity=2)
