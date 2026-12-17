"""Local tests: real serve.py and openai client, a fake model server, real bash."""
import asyncio, base64, io, json, os, shutil, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.environ.get("HARNESS", os.path.dirname(HERE))
ROOT = os.environ.get("TASKS_ROOT", os.path.dirname(HARNESS))  # holds dev-task-briefs/, if present

script = []      # functions: request body -> ("text", s) | ("call", name, args) | ("http", code, msg)
requests = []

class H(BaseHTTPRequestHandler):
  def log_message(self, *a): pass
  def do_POST(self):
    body = json.loads(self.rfile.read(int(self.headers["content-length"])))
    requests.append(body)
    step = script.pop(0)(body) if script else ("text", "Notes: " + "the task, what was read, what was written to output/report.docx, and what is left. " * 4 if body["messages"][-1].get("content") == serve.SUMMARY_PROMPT else "Done.")
    if step[0] == "http":
      data = json.dumps({"error": {"message": step[2]}}).encode()
      self.send_response(step[1]); self.send_header("content-type", "application/json")
      if len(step) > 3: self.send_header("retry-after", str(step[3]))
      self.send_header("content-length", str(len(data))); self.end_headers(); self.wfile.write(data); return
    self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
    if step[0] == "length":
      delta, finish = {"content": ""}, "length"
    elif step[0] == "text":
      delta, finish = {"content": step[1]}, "stop"
    elif step[0] == "textlen":
      delta, finish = {"content": step[1]}, "length"
    elif step[0] == "rawcall":  # the arguments exactly as sent, valid JSON or not
      delta = {"tool_calls": [{"index": 0, "id": f"c{len(requests)}", "type": "function",
               "function": {"name": step[1], "arguments": step[2]}}]}
      finish = "tool_calls"
    elif step[0] == "calltext":
      delta = {"content": step[3], "tool_calls": [{"index": 0, "id": f"c{len(requests)}", "type": "function",
               "function": {"name": step[1], "arguments": json.dumps(step[2])}}]}
      finish = "tool_calls"
    else:
      delta = {"tool_calls": [{"index": 0, "id": f"c{len(requests)}", "type": "function",
               "function": {"name": step[1], "arguments": json.dumps(step[2])}}]}
      finish = "tool_calls"
    for chunk in ({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]},):
      chunk.update(id="x", object="chat.completion.chunk", created=0, model="m")
      self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
    self.wfile.write(b"data: [DONE]\n\n")

server = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ.update(MODEL_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1", MODEL_NAME="test-model",
                  MODEL_API_KEY="x", REASONING_EFFORT="off", DRAFT_AFTER_CALLS="0")
sys.path.insert(0, HARNESS)
import serve, taskbridge
from PIL import Image
def setg(name, value):
  setattr(serve, name, value)
  for n, m in list(sys.modules.items()):
    if m is not None and n.split(".")[0] in {"common", "core", "stages", "harness"} and hasattr(m, name):
      setattr(m, name, value)
setg("RETRY_WAITS", (0.01, 0.01))
setg("CHECK_ROUNDS", 0)
# The first scripted runs were recorded before the ledger gate and the reviewer's shell
# guard existed, and some of them have the reviewer change files to prove the restore.
# They run with both off; every later scenario sets the flags it needs itself.
# PROFILE=production leaves the harness defaults (those old runs then differ).
if os.environ.get("PROFILE") != "production":
  setg("LEDGER_REQUIRED", False)
  setg("REVIEW_BASH_GUARD", False)
  setg("INCUMBENT", False)
  setg("COMPACT_TX", False)
  setg("UNREAD_PAGING", False)
  # recorded before the completion audit: the separate finish gates
  setg("AUDIT", False)
  setg("FAULTS_CONTENT_ONLY", False)

# scripted runs finish within a second, so they would always meet the early-finish round and the long empty-turn
# run; the scenarios for those two set them on themselves. Most scripted runs also answer without any tool,
# which the start nudge would always meet; its scenarios set it on themselves (scenarios_audit.py).
setg("EARLY_ROUNDS", 0)
setg("EMPTY_PERSIST", 2)
setg("START_ROUNDS", 0)
setg("READ_GUARD", False)  # scripted runs write first; the guard's own scenarios set it on themselves
# The completion audit replaces the separate finish gates (unread, requirement list, output, code
# checks, early finish, instruction, claims). The scenarios of those gates run with it off.
AUDIT_DEFAULT = serve.AUDIT
def old_gates(): setg("AUDIT", False)
def new_gates(): setg("AUDIT", AUDIT_DEFAULT)

import atexit
MADE = []  # the folders the scenarios make, removed when the run ends
atexit.register(lambda: [shutil.rmtree(p, ignore_errors=True) for p in MADE])

class Session:
  mcp_servers = []
  def __init__(self, instruction="do it", left=20000.0, env=None):
    self.workdir = os.path.realpath(tempfile.mkdtemp(prefix="ws_"))
    MADE.append(self.workdir)
    self.instruction, self.left, self.limits, self.final_message = instruction, left, {}, ""
    self.logs, self.env = [], env
  def time_left(self): return self.left
  async def log(self, t): self.logs.append(t)
  async def usage(self, *a): pass
  async def exec(self, command, timeout_sec=120):
    p = subprocess.run(["bash", "-c", command], cwd=self.workdir, capture_output=True,
                       timeout=timeout_sec, env=self.env or os.environ)
    return {"ok": True, "exit_code": p.returncode, "output": (p.stdout + p.stderr).decode("utf-8", "replace"), "timed_out": False}
  async def read_result(self, path):
    try: data = open(os.path.join(self.workdir, path), "rb").read()
    except OSError as e: return {"ok": False, "error": str(e)}
    cut = len(data) > 10_000_000
    return {"ok": True, "content_b64": base64.b64encode(data[:10_000_000]).decode(), "size": len(data), "truncated": cut}
  async def read_file(self, path):
    r = await self.read_result(path)
    if not r["ok"]: raise taskbridge.TaskError(r["error"])
    if r["truncated"]: raise taskbridge.TaskError("too big")
    return base64.b64decode(r["content_b64"])
  async def write_file(self, path, data, append=False):
    path = os.path.join(self.workdir, path); os.makedirs(os.path.dirname(path), exist_ok=True)
    data = data.encode() if isinstance(data, str) else data
    open(path, "ab" if append else "wb").write(data); return os.path.getsize(path)

results = []
def check(name, ok, detail=""):
  results.append(ok); print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))

GOLD = []
def norm(o, ws):
  return json.loads(json.dumps(o).replace(ws.replace("\\", "\\\\"), "WS"))
def snap(tag, session, out):
  GOLD.append(norm({"tag": tag, "out": out, "final": session.final_message, "logs": session.logs, "requests": list(requests)}, session.workdir))
def run(session, steps):
  script[:] = steps; requests.clear()
  agent = serve.Agent(session)
  async def go(): return agent, await agent.run()
  try:
    r = asyncio.run(go())
  except Exception as e:
    snap(f"run{len(GOLD)}-exc-{type(e).__name__}", session, str(e)); raise
  snap(f"run{len(GOLD)}", session, r[1])
  return r

say = lambda t: (lambda body: ("text", t))
call = lambda n, **a: (lambda body: ("call", n, a))
fail = lambda code, msg="down": (lambda body: ("http", code, msg))

# --- retries and errors
a, out = run(Session(), [fail(503)] * 6 + [say("Finished.")])
check("outage longer than the retry list is waited out", out == "Finished.", f"{len(requests)} requests")
try: run(Session(left=None), [fail(503)] * 6); check("no deadline: gives up", False)
except Exception as e: check("no deadline: gives up", "503" in str(e))
a, out = run(Session(), [call("bash", command="echo hi"), fail(401, "bad key")])
check("unrecoverable error ends with explicit uncertainty, not a crash", "Completion and verification could not be confirmed" in out and any("for good" in l for l in a.session.logs))
try: run(Session(), [fail(401, "bad key")]); check("error before any reply still raises", False)
except Exception: check("error before any reply still raises", True)
a, out = run(Session("read `task.md` there first"), [say("Finished.")])
check("missing task.md does not crash", out == "Finished.", a.session.logs[0][:60])

# --- final answer checks
legit = ["Memo issued. Recommended next steps for the owner are listed in section 5.",
         "Replaced every TODO flag in the source register with the confirmed values.",
         "Two items must be completed by the applicant before PTO can issue.",
         "I will not certify this; let me know if a different basis applies."]
check("legitimate final answers accepted", not any(serve.ANNOUNCES_WORK.search(t) for t in legit))
check("announcements of work caught", all(serve.ANNOUNCES_WORK.search(t) for t in
      ["Next, I will write the workbook.", "Let me start by reading the files.", "I'll now create the report.", "Let's begin."]))
old_gates()  # the separate output gate (the completion audit's own scenarios are in scenarios_audit.py)
a, out = run(Session("Write `output/a.csv` and save it as report.docx."),
             [say("All done."), call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say("Done, a.csv only.")])
nudge = requests[1]["messages"][-1]["content"]
check("missing deliverables are pointed out once", "output/a.csv" in nudge and "report.docx" in nudge and out == "Done, a.csv only.", nudge[:90])
new_gates()
a, out = run(Session("Write `output/a.csv`."), [call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say("Done.")])
check("no nudge when the file exists", len(requests) == 2 and out == "Done.")
sys_prompt = requests[0]["messages"][0]["content"]
check("prompt says to keep scratch files in /tmp", "/tmp/ple_work" in sys_prompt)

# --- compaction
async def rewrites():
  setg("COMPACT_AT_TOKENS", 20000); setg("KEEP_RECENT_RESULTS", 12)
  script[:] = []; requests.clear()
  a = serve.Agent(Session())
  a.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "i"},
                {"role": "user", "content": "TASKSPEC " + "q" * 5000}]
  a.pinned, changed, worst = 3, 0, 0
  for turn in range(40):
    a.messages.append({"role": "assistant", "content": None, "tool_calls": [{"id": str(turn), "type": "function", "function": {"name": "bash", "arguments": "{}"}}]})
    a.messages.append({"role": "tool", "tool_call_id": str(turn), "content": "y" * 8000})
    a.prompt_tokens = a.estimate_prompt_tokens()
    before = [str(m["content"]) for m in a.messages]
    if a.prompt_tokens > a.compact_at(): await a.compact()
    changed += before != [str(m["content"]) for m in a.messages]
    worst = max(worst, a.prompt_tokens)
  notes = [r for r in requests if r["messages"][-1]["content"] == serve.SUMMARY_PROMPT]
  uncut = all("removed to save context" not in str(r["messages"][3:8]) for r in notes[:1])
  return a, changed, worst, len(notes), uncut
a, changed, worst, n, uncut = asyncio.run(rewrites())
check("history rewritten rarely (was 28 of 40 turns)", changed <= 8, f"{changed} of 40, {n} notes calls, peak {worst} tokens")
check("prompt stays under the threshold", worst <= 20000)
check("pinned task file survives notes", a.messages[2]["content"].startswith("TASKSPEC"))
check("notes are written from uncut results", uncut)
setg("COMPACT_AT_TOKENS", 150000); setg("KEEP_RECENT_RESULTS", 12)
e = "request (33100 tokens) exceeds the available context size (32768 tokens), try increasing it"
ag = serve.Agent(Session())
check("llama.cpp overflow: window and prompt learned", ag.learn_context(e) and (ag.context_window, ag.prompt_tokens) == (32768, 33100))

# --- images
s = Session()
img = Image.new("RGBA", (4000, 3000), (0, 0, 0, 0)); img.paste((255, 0, 0, 255), (0, 0, 2000, 1500))
img.save(os.path.join(s.workdir, "plan.png"))
def shown(url): return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
a, out = run(s, [call("view_image", path="plan.png"), call("view_image", path="plan.png", region=[0.5, 0.5, 1, 1]),
                 call("read_file", path="plan.png"), say("Looked.")])
msgs = requests[1]["messages"]
check("image follows the tool result as a user message", msgs[-2]["role"] == "tool" and msgs[-1]["role"] == "user" and msgs[-1]["content"][-1]["type"] == "image_url")
full = shown(msgs[-1]["content"][-1]["image_url"]["url"])
check("image shrunk to the longest side", max(full.size) == serve.IMAGE_MAX_SIDE, str(full.size))
check("transparent areas are white", full.getpixel((full.width - 5, full.height - 5)) == (255, 255, 255))
zoom = shown(requests[2]["messages"][-1]["content"][-1]["image_url"]["url"])
check("region zooms into the right quarter", zoom.getpixel((5, 5)) == (255, 255, 255) and zoom.size == (2000, 1500), str(zoom.size))
check("read_file on an image points to view_image", "view_image" in requests[3]["messages"][-1]["content"])
check("image counted as tokens, not base64 length", a.estimate_prompt_tokens() < 8000, str(a.estimate_prompt_tokens()))
a, out = run(s, [call("view_image", path="nope.png"), call("view_image", path="plan.png", region=[1, 0, 0, 1]), say("x")])
check("bad path and bad region return errors", requests[1]["messages"][-1]["content"].startswith("error") and requests[2]["messages"][-1]["content"].startswith("error"))
setg("IMAGE_HOLD", 8)
a, out = run(s, [call("view_image", path="plan.png")] * 12 + [say("Looked.")])
held = sum(len(serve.image_parts(m)) for m in a.messages)
check("old images dropped past the limit", held <= serve.MAX_IMAGES, f"{held} held after 12 views")
setg("IMAGE_HOLD", 24)
a, out = run(s, [call("view_image", path="plan.png"), fail(500, "image input is not supported - hint: provide the mmproj"), say("Text only.")])
last = requests[-1]
check("endpoint without vision: images removed and run continues with disclosed limits", out.startswith("Text only.") and "unverified" in out and "image_url" not in json.dumps(last)
      and "view_image" not in [t["function"]["name"] for t in last["tools"]])
noise = Image.frombytes("RGB", (2100, 2100), __import__("random").Random(1).randbytes(2100 * 2100 * 3)); noise.save(os.path.join(s.workdir, "big.png"))
a, out = run(s, [call("view_image", path="big.png"), say("ok")])
check("file over 10 MB is read in parts", requests[1]["messages"][-1]["role"] == "user", f"{os.path.getsize(os.path.join(s.workdir,'big.png'))} bytes")

# --- PDF plumbing with stand-in renderers (no real PDF library here)
fake = tempfile.mkdtemp(); MADE.append(fake)
open(os.path.join(fake, "pymupdf.py"), "w").write('''
import struct, zlib
class Rect:
  def __init__(s, x0, y0, x1, y1): s.x0, s.y0, s.width, s.height = x0, y0, x1 - x0, y1 - y0
class Matrix:
  def __init__(s, a, b): s.z = a
class Pix:
  def __init__(s, size): s.size = size
  def save(s, out):
    # The task-side python3 need not be the host test interpreter. Keep this
    # stand-in renderer standard-library-only, so it tests PDF routing rather
    # than the availability of Pillow in a second Python installation.
    def chunk(kind, data):
      return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    width, height = s.size
    raw = (bytes([0]) + bytes([0, 0, 255]) * width) * height
    with __import__("builtins").open(out, "wb") as f:
      f.write(bytes([137, 80, 78, 71, 13, 10, 26, 10])
              + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
              + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
class Page:
  rect = Rect(0, 0, 1000, 500)
  def get_pixmap(s, matrix, clip, alpha): return Pix((int(clip.width * matrix.z), int(clip.height * matrix.z)))
class Doc(list): pass
def open(path): return Doc([Page(), Page()])
''')
p = Session(env={**os.environ, "PYTHONPATH": fake})
open(os.path.join(p.workdir, "d w.pdf"), "wb").write(b"%PDF-1.4\x00")
a, out = run(p, [call("view_image", path="d w.pdf", page=2, region=[0, 0, 0.5, 1]), call("view_image", path="d w.pdf", page=9), say("ok")])
m = requests[1]["messages"]
got = shown(m[-1]["content"][-1]["image_url"]["url"]).size if m[-1]["role"] == "user" else m[-1]["content"]
check("PDF page and region reach the renderer", got == (2000, 2000), str(got))
check("PDF page out of range is an error", "2 page(s)" in requests[2]["messages"][-1]["content"])

# --- other request formats
items = serve.response_input([{"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "image_url", "image_url": {"url": "data:x"}}]}])
check("Responses API gets input_image", [c["type"] for c in items[0]["content"]] == ["input_text", "input_image"])
setg("CACHE_MARK", True)
mk = serve.marked([{"role": "system", "content": "s"}, {"role": "user", "content": [{"type": "text", "text": "a"}]}])
check("Claude cache mark on a content list", "cache_control" in mk[-1]["content"][-1])
setg("CACHE_MARK", False)

# --- requirement list
import zipfile
old_gates()
s = Session()
open(os.path.join(s.workdir, "crit.md"), "w").write("4.2.1 Minimum headroom is 2,600 mm.\nTable 7-3 clearance 460 mm.\n")
with zipfile.ZipFile(os.path.join(s.workdir, "spec.docx"), "w") as z:
  z.writestr("word/document.xml", "<w:p><w:r><w:t>5.1 Flow 1.5 m/s</w:t></w:r></w:p>")
items = [{"source": "crit.md", "clause": "4.2.1", "requirement": "headroom", "value": "2600 mm", "kind": "hard"},
         {"source": "spec.docx", "clause": "5.1", "requirement": "flow", "value": "1.5 m/s"},
         {"source": "crit.md", "clause": "9.9", "requirement": "bad clause", "value": "46 mm"},
         {"source": "none.pdf", "clause": "1", "requirement": "no file"}]
a, out = run(s, [call("record_requirements", items=items), say("Done."),
                 call("record_requirements", items=[{"id": f"R00{i}", "status": "met"} for i in range(1, 5)]), say("Checked.")])
r = requests[1]["messages"][-1]["content"]
check("good entries pass the source check", "R001:" not in r and "R002:" not in r, r.replace("\n", " / ")[:200])
check("wrong clause, value and file are reported", "R003: clause not found in the source; value not found in the source: 46" in r and "R004: there is no source file" in r, r)
check("open requirements are sent back once", "4 recorded requirements" in requests[2]["messages"][-1]["content"] and out == "Checked.")
saved = json.load(open(serve.LEDGER_PATH if False else os.path.join(s.workdir, serve.LEDGER_PATH)))
check("list is saved with statuses", len(saved) == 4 and all(e["status"] == "met" for e in saved) and saved[0]["value"] == "2600 mm")
check("list follows the notes", "R001 | met | hard | crit.md | 4.2.1 | headroom | 2600 mm" in a.ledger_note())
async def again():
  await a.record_requirements([items[0]]); return len(a.ledger)
check("recording the same requirement updates it", asyncio.run(again()) == 4)
new_gates()

# --- checker
setg("CHECK_ROUNDS", 1)
import time
def mk(): return call("bash", command="sleep 1; echo good > out.txt")
s = Session()
a, out = run(s, [mk(), say("Made out.txt."),
   call("bash", command="echo vandal > out.txt; echo junk > extra.txt"),
   call("write_file", path="note.md", content="x"),
   call("write_file", path="/tmp/ple_check/n.md", content="x"),
   say("out.txt is wrong. VERDICT: FIX"), call("bash", command="echo better > out.txt"), say("Fixed out.txt.")])
read = lambda n: open(os.path.join(s.workdir, n)).read()
check("checker starts from a fresh context", len(requests[2]["messages"]) == 2 and "Made out.txt." in requests[2]["messages"][1]["content"] and "out.txt" in requests[2]["messages"][1]["content"])
check("checker has only review tools", {t["function"]["name"] for t in requests[2]["tools"]} == {"bash","read_file","write_file","view_image"})
check("checker cannot write in the workspace", "under /tmp only" in requests[4]["messages"][-1]["content"])
check("checker's changes are undone before repair", requests[6]["messages"][-1]["content"].startswith("An independent checker") and out == "Fixed out.txt." and read("out.txt") == "better\n" and not os.path.exists(os.path.join(s.workdir, "extra.txt")), f"{read('out.txt')!r}")
setg("REVIEW_BASH_GUARD", False); setg("INCUMBENT", False)
s = Session()
a, out = run(s, [mk(), say("Made it."), call("read_file", path="out.txt"), say("All good. VERDICT: PASS")])
check("a pass keeps the worker's answer and files", out == "Made it." and s.final_message == "Made it." and read("out.txt") == "good\n" and len(requests) == 4)
a, out = run(Session(), [mk(), say("Made it."), fail(401, "bad key"), fail(401, "bad key")])
check("a failing checker preserves the answer and states that review remains unverified", out.startswith("Made it.")
      and "independent review did not establish" in out and a.verdict.get("state") == "UNKNOWN")
a, out = run(Session(left=600.0), [mk(), say("Made it.")])
check("no check when little time is left", len(requests) == 2)
setg("CHECK_ROUNDS", 0)

# --- named outputs across every dev instruction
import glob
found = {os.path.basename(os.path.dirname(f)): serve.named_outputs(open(f).read()) for f in glob.glob(f"{ROOT}/dev-task-briefs/tasks/*/instruction.md")}
if found:
  check("output paths parsed from the dev briefs", len(found) >= 1 and all(isinstance(v, (list, set, tuple, dict)) for v in found.values()), f"{sum(bool(v) for v in found.values())} of {len(found)} briefs name files")
for k, v in sorted(found.items()):
  if v: print("     ", k[:28].ljust(28), v)

exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenarios_extra.py")).read())
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenarios_mcp.py")).read())
exec(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenarios_audit.py")).read())
print(f"\n{sum(results)}/{len(results)} passed")
if os.environ.get("GOLDEN_OUT"):
  json.dump(GOLD, open(os.environ["GOLDEN_OUT"], "w"), indent=1, sort_keys=True)
raise SystemExit(0 if all(results) else 1)
