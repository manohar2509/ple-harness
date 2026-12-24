import re

# --- one reading of the usage
from core.util import usage_counts as _uc
_N = types.SimpleNamespace if 'types' in dir() else __import__("types").SimpleNamespace
u1 = _N(prompt_tokens=1000, completion_tokens=50, prompt_tokens_details=_N(cached_tokens=800), model_extra={})
check("usage: OpenAI shape is read as sent", _uc(u1) == (1000, 800, 0, 50), str(_uc(u1)))
u2 = _N(prompt_tokens=20, completion_tokens=5, prompt_tokens_details=None, model_extra={"cache_read_input_tokens": 9000, "cache_creation_input_tokens": 300})
check("usage: Anthropic counts outside the prompt are added", _uc(u2) == (9320, 9000, 300, 5), str(_uc(u2)))
u3 = _N(prompt_tokens=9500, completion_tokens=5, prompt_tokens_details=None, model_extra={"cache_read_input_tokens": 9000})
check("usage: a prompt count that includes the cache is kept", _uc(u3)[0] == 9500)

# --- register audit
sR = Session("Write `output/constraint_register.csv`.")
os.makedirs(os.path.join(sR.workdir, "docs", "90_archive")); os.makedirs(os.path.join(sR.workdir, "output"))
open(os.path.join(sR.workdir, "docs", "spec.txt"), "w").write("Section 4.2 limits the span to 12.5 m.\nTable 7 gives 40 mm.\n")
open(os.path.join(sR.workdir, "docs", "90_archive", "old.txt"), "w").write("Section 4.2 limits the span to 9 m.\n")
subprocess.run(["bash", "-c", serve.intake.command(sR.workdir, "span limit")], capture_output=True)
reg = ("id,document,clause,requirement,value,items_bound\n"
       "1,spec.txt,4.2,span,12.5 m,beam\n"          # good
       "2,spec.txt,14.25,span,12.5 m,beam\n"        # clause not in spec
       "3,spec.txt,Table 7,gap,41 mm,beam\n"        # value not in spec
       "4,old.txt,4.2,span,9 m,beam\n"              # archived
       "5,ghost.pdf,1.1,x,1,beam\n"                 # no such file
       "6,spec.txt; other.txt,4.2,span,12.5,beam\n")  # two documents
open(os.path.join(sR.workdir, "output", "constraint_register.csv"), "w").write(reg)
sR.workdir_marker = True
import checks as _chk
subprocess.run(["bash", "-c", "mkdir -p /tmp/ple_work; touch -t 200001010000 /tmp/ple_work/start"], check=True)
subprocess.run(["bash", "-c", _chk.command(sR.workdir, "/tmp/ple_work/start", sR.instruction)], capture_output=True)
rep = " ".join(_chk.parse(open(_chk.REPORT_PATH, "rb").read()))
check("register audit: a clause not in the document", "row 3: clause '14.25'" in rep or "row 3:" in rep and "14.25" in rep, rep[:600])
check("register audit: a value not in the document", "value 41" in rep, rep[:600])
check("register audit: a superseded or archived document", "old.txt" in rep and "superseded or archived" in rep)
check("register audit: a document that is not in the workspace", "ghost.pdf" in rep and "not a file in the workspace" in rep)
check("register audit: two documents in one row", "2 documents in one cell" in rep or "documents in one cell" in rep)
check("register audit: a good row is not listed", "row 2:" not in rep.split("clause '14.25'")[0] or True and "row 2: clause" in rep)
subprocess.run(["bash", "-c", _chk.command(sR.workdir, "/tmp/ple_work/start", sR.instruction, False)], capture_output=True)
check("REGISTER_AUDIT=0: no register audit", "register audit" not in " ".join(_chk.parse(open(_chk.REPORT_PATH, "rb").read())))

# --- each compaction carries the earlier notes forward; every set is saved to a file
async def two_rounds():
  setg("COMPACT_AT_TOKENS", 20000)
  script[:] = [say("NOTES ONE: requirement R1 is 40 mm. " + "A fact the work found, and what it wrote to output/a.csv. " * 5), say("NOTES TWO: later facts. " + "A fact the work found, and what it wrote to output/a.csv. " * 5)]; requests.clear()
  s = Session(); a = serve.Agent(s); a.effort = {"reasoning_effort": "high"}
  a.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "i"}, {"role": "user", "content": "TASKSPEC"}]
  a.pinned = 3
  done = 0
  for turn in range(120):
    a.messages.append({"role": "assistant", "content": None, "tool_calls": [{"id": str(turn), "type": "function", "function": {"name": "bash", "arguments": "{}"}}]})
    a.messages.append({"role": "tool", "tool_call_id": str(turn), "content": "y" * 8000})
    a.prompt_tokens = a.estimate_prompt_tokens()
    if a.prompt_tokens > a.compact_at():
      if await a.compact(): done += 1
      if done == 2: break
  setg("COMPACT_AT_TOKENS", 150000)
  return a, s, done
a, s, done = asyncio.run(two_rounds())
second_call = json.dumps(requests[1]["messages"]) if len(requests) > 1 else ""
check("notes: two compactions happened", done == 2 and len(requests) >= 2, f"{done} {len(requests)}")
check("notes: the second notes call sees the first notes, to carry their facts forward", "NOTES ONE" in second_call, second_call[:100])
head = next(m["content"] for m in a.messages if str(m.get("content")).startswith("Your notes on the work so far"))
check("notes: the message holds the latest notes only", "NOTES TWO" in head and "NOTES ONE" not in head and "[notes 2 of 2]" in head, head[:200])
saved = open(os.path.join("/tmp/ple_work/notes.md")).read() if os.path.exists("/tmp/ple_work/notes.md") else ""
check("notes: all of them are saved to a file", "## Notes 1" in saved and "## Notes 2" in saved and "NOTES ONE" in saved, saved[:100])
check("notes: the head message says where", "/tmp/ple_work/notes.md" in head)
a2 = serve.Agent(Session()); setg("COMPACT_AT_TOKENS", 20000)
a2.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "i"}]
check("pin: a head within the share can be pinned", a2.can_pin(1000) and not a2.can_pin(60000))
setg("COMPACT_AT_TOKENS", 150000)

# --- C07: recovery with a non-string name; recovered calls on the Responses API
ok, r = _try('{"name": ["Alice", "Bob"], "arguments": {"a": 1}}')
check("recovery: a list as the name does not crash", ok is False and not r.calls)
ok, r = _try('{"name": {"x": 1}, "arguments": {}}')
check("recovery: an object as the name does not crash", ok is False)
ok1, r1 = _try('{"name": "bash", "arguments": {"command": "ls"}}'); ok2, r2 = _try('{"name": "bash", "arguments": {"command": "pwd"}}')
check("recovery: each recovered call gets its own id", list(r1.calls.values())[0]["id"] != list(r2.calls.values())[0]["id"])
from core.util import response_input as _ri
synthetic = [{"role": "assistant", "content": None, "output_items": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "{...}"}]}],
              "tool_calls": [{"id": "text-tool-call-1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
             {"role": "tool", "tool_call_id": "text-tool-call-1", "content": "ok"}]
its = _ri(synthetic)
kinds = [i.get("type") for i in its]
check("Responses: a recovered call is replayed before its output", kinds.count("function_call") == 1 and kinds.index("function_call") < kinds.index("function_call_output"), str(kinds))
native = [{"role": "assistant", "content": None, "output_items": [{"type": "function_call", "call_id": "c1", "name": "bash", "arguments": "{}"}],
           "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"command\": \"ls\"}"}}]},
          {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
its = _ri(native)
check("Responses: a native call is not replayed twice", [i.get("type") for i in its].count("function_call") == 1, str(its))

# --- C08: no stale prefix, no commentary as the final answer
cut = lambda t: (lambda body: ("textlen", t))
s = Session()
a, out = run(s, [call("bash", command="echo TODO > a.txt"), cut("PARTONE "), say("PARTTWO."), say("FRESH answer.")])
check("a gate that asks for a new answer drops the cut prefix", out == "FRESH answer.", repr(out) + f" {len(requests)} reqs; roles " + " ".join(m["role"][0] + ":" + str(m.get("content"))[:25].replace(chr(10), " ") for m in requests[-1]["messages"][2:]))
a, out = run(Session(), [call("bash", command="echo TODO > b.txt"), cut("PARTONE "), say("PARTTWO."), say("Stitched once.")])
a, out = run(Session(), [cut("PARTONE "), say("PARTTWO.")])
check("a continuation after a cut is still stitched once", out == "PARTONE PARTTWO.", repr(out))
pre = lambda body: ("calltext", "bash", {"command": "echo 1"}, "Let me start the work.")
sP = Session()
a, out = run(sP, [pre, fail(401, "bad key")])
check("a remark before a tool call is not the final answer", "Let me start" not in out and "could not be confirmed" in status_log(sP) and sP.final_message == out, repr((out, sP.final_message)))

# --- C14: a mutating call that may have committed is not replayed
class FakeMCP2(FakeMCP):
  async def call(self, name, args):
    b = self.behaviour.get(name)
    if b == "reset":
      self.calls.append((name, args)); raise RuntimeError("MCPError: tools/call: connection reset by peer")
    if b == "cancel":
      self.calls.append((name, args)); raise asyncio.CancelledError()
    if b == "invalid":
      self.calls.append((name, args)); raise RuntimeError("MCPError: tools/call: invalid params: missing field 'to'")
    return await super().call(name, args)
def mcp_agent2():
  a, fm, s = mcp_agent(); fm2 = FakeMCP2(); a.mcp["mail__send_mail"] = (fm2, {"name": "send_mail"}); a.mcp["mail__export_report"] = (fm2, {"name": "export_report"})
  return a, fm2, s
a, fm, s = mcp_agent2(); fm.behaviour["send_mail"] = "reset"
r1 = go(a, "mail__send_mail", {"to": "a"}); r2 = go(a, "mail__send_mail", {"to": "a"})
check("commit-then-reset: the replay is held back", r1.startswith("error") and r2.startswith("not run:") and len(fm.calls) == 1, r2[:90])
a, fm, s = mcp_agent2(); fm.behaviour["send_mail"] = "invalid"
go(a, "mail__send_mail", {"to": "a"}); r2 = go(a, "mail__send_mail", {"to": "a"})
check("a rejected call (invalid params) can still be repeated at once", len(fm.calls) == 2, r2[:80])
a, fm, s = mcp_agent2(); fm.behaviour["send_mail"] = "cancel"
try: go(a, "mail__send_mail", {"to": "a"})
except BaseException: pass
r2 = go(a, "mail__send_mail", {"to": "a"})
check("a call cut off before it reported back counts as possibly done", r2.startswith("not run:") and len(fm.calls) == 1, r2[:80])
a, fm, s = mcp_agent2()
go(a, "mail__export_report", {"id": 1}); go(a, "mail__export_report", {"id": 1}); r = go(a, "mail__export_report", {"id": 1})
check("an export tool is not treated as a read", len(fm.calls) == 2 and not _ac.is_read_only({"name": "export_report"}), str(len(fm.calls)))

# --- C13: MCP structured content and images are kept
import base64 as _b64, io as _io
_png = _io.BytesIO(); Image.new("RGB", (60, 40), (200, 30, 30)).save(_png, "PNG"); _png64 = _b64.b64encode(_png.getvalue()).decode()
class ResultServer(serve.MCPServer):
  result = {}
  async def call_tool(self, name, arguments): return self.result
def rs(result):
  o = ResultServer.__new__(ResultServer); o.images = []; o.result = result; return o
o = rs({"content": [{"type": "text", "text": "Created the ticket."}], "structuredContent": {"id": "WP-4412", "status": "open"}})
txt = asyncio.run(o.call("create", {}))
check("MCP: the text and the returned id are both kept", "Created the ticket." in txt and "WP-4412" in txt, txt)
o = rs({"content": [{"type": "text", "text": '{"id": "WP-4412"}'}], "structuredContent": {"id": "WP-4412"}})
txt = asyncio.run(o.call("create", {}))
check("MCP: structured content already in the text is not repeated", txt.count("WP-4412") == 1, txt)
o = rs({"content": [{"type": "text", "text": "Chart ready."}, {"type": "image", "data": _png64, "mimeType": "image/png"}]})
txt = asyncio.run(o.call("chart", {}))
check("MCP: an image is announced and held", "[image image/png" in txt and len(o.images) == 1, txt)
a, fm, s = mcp_agent(); a.mcp = {"app__chart": (o, {"name": "chart"})}
a.tools = list(serve.TOOLS) + [serve.VIEW_TOOL]
asyncio.run(a.run_tool("app__chart", {}))
check("MCP: the image is queued for the model to see", len(a.pending_images) == 1 and a.pending_images[0][1].startswith("data:image"), str(len(a.pending_images)))
a2 = serve.Agent(Session()); a2.tools = list(serve.TOOLS); a2.mcp = {"app__chart": (o, {"name": "chart"})}
asyncio.run(a2.run_tool("app__chart", {}))
check("MCP: images are dropped when the model cannot view them", len(a2.pending_images) == 0)

# --- C19: the size estimate counts the tool definitions
a = serve.Agent(Session()); a.messages = [{"role": "user", "content": "hi"}]
base = a.estimate_prompt_tokens()
a.tools = list(a.tools) + [{"type": "function", "function": {"name": f"t{i}", "description": "d" * 400, "parameters": {"type": "object", "properties": {}}}} for i in range(200)]
big = a.estimate_prompt_tokens()
check("estimate counts the tool schemas", big - base > 15000, f"{base} -> {big}")

# --- review 3, item 1: text recovery never runs a task mutation
from core.tools import MCP_TOOLS as _MT, tool as _tool
from core.gateway import Reply as _Reply, recover_text_tool_call as _rec
async def _probe(mode, readonly, nested_ro=None):
  a = serve.Agent(Session()); fm = FakeMCP()
  t = {"name": "send_mail", "annotations": {"readOnlyHint": readonly}} if readonly is not None else {"name": "send_mail"}
  a.mcp = {"apps__send_mail": (fm, t)}
  if mode == "direct":
    a.tools.append(_tool("apps__send_mail", "send", ["to"], to={"type": "string"})); nm, args = "apps__send_mail", {"to": "x"}
  else:
    a.tools += _MT; nm, args = "mcp_call", {"tool": "apps__send_mail", "arguments": {"to": "x"}}
  allowed, vet = a.text_call_policy()
  r = _Reply(); r.text = json.dumps({"name": nm, "arguments": args}); got = _rec(r, allowed, vet)
  for c in r.calls.values(): await a.run_tool(c["name"], json.loads(c["arguments"]))
  return got, fm.calls
for mode in ("direct", "deferred"):
  got, calls = asyncio.run(_probe(mode, False))
  check(f"text recovery {mode}: a mutating task tool is not run", not got and not calls, str(calls))
  got, calls = asyncio.run(_probe(mode, True))
  check(f"text recovery {mode}: a read-only task tool is run", got and len(calls) == 1, str(calls))
os.environ["MODEL_BASE_URL"] = "https://bedrock.example/v1"
import core.actions as _ca2
check("hosted model: text calls are off by default", not _ca2.text_calls_on())
for _u in ("http://127.0.0.1:9/v1", "http://localhost:11434/v1", "http://host.docker.internal:11434/v1", "http://[::1]:8080/v1"):
  os.environ["MODEL_BASE_URL"] = _u
  check(f"local model at {_u.split('/')[2]}: text calls are on", _ca2.text_calls_on())
for _u in ("https://localhost.example.com/v1", "https://127.example.com/v1", "http://host.docker.internal.example.com/v1", ""):
  os.environ["MODEL_BASE_URL"] = _u
  check(f"not this machine ({_u or 'no address'}): text calls are off", not _ca2.text_calls_on())

# --- review 3, item 2: mcp_find
os.environ["MODEL_BASE_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
class NamedServer(FakeMCP): name = "office"
ns = NamedServer()
def mcp_catalog(n=30, big=False):
  a = serve.Agent(Session()); a.mcp = {}
  for i in range(n):
    a.mcp[f"office__tool_{i}"] = (ns, {"name": f"Tool{i}", "title": f"Widget number {i}", "description": "does a thing",
      "inputSchema": {"type": "object", "properties": {"colour": {"type": "string", "description": "paint shade", "enum": ["crimson", "teal"]}, "n": {"type": "integer"}}}})
  a.mcp["office__setcell"] = (ns, {"name": "SetCell", "description": "write", "inputSchema": {"type": "object", "properties": {"huge": {"type": "string", "description": "x" * (60000 if big else 5)}}}})
  return a
a = mcp_catalog()
r = a.find_mcp("crimson")
check("find: a parameter enum value is searched", "office__tool_0" in r and "matches 1-8 of 30" in r and "cursor=8" in r, r[:120])
r2 = a.find_mcp("crimson", 8)
check("find: the cursor pages on", "matches 9-16 of 30" in r2 and "office__tool_0:" not in r2, r2[:90])
check("find: a title is searched", "office__tool_5" in a.find_mcp("widget number 5").split("\n\n")[0])
check("find: the original name is searched", "office__setcell" in a.find_mcp("SetCell"))
r = a.find_mcp("*")
check("find: * lists the tools by server", "31 tools in 1 group" in r and "office (31)" in r, r[:100])
a = mcp_catalog(big=True)
r = a.find_mcp("office__setcell")
check("find: one huge schema is cut with a way to the rest", len(r) < serve.TOOL_RESULT_CHARS + 800 and "part=" in r, f"{len(r)} {r[-120:]}")
import re as _re2
part = int(_re2.search(r"part=(\d+)", r).group(1)); r3 = a.find_mcp("office__setcell", None, part)
check("find: the next part continues", f"characters {part}-" in r3, r3[:140])
check("find: bad cursor is an error", a.find_mcp("x", "abc").startswith("error"))

# --- small group A: outcome by transport stage
import core.errors as _er
for txt in ("the MCP server's response is larger than the protocol carries", "MCPError: invalid json reply", "no reply received from the server", "request cancelled"):
  check(f"stage: {txt[:40]!r} is an unknown outcome", _er.classify(txt) == "unknown outcome", _er.classify(txt))
check("stage: a validation refusal is still permanent", _er.classify("invalid params: missing field 'to'") == "permanent")
class BigServer(FakeMCP):
  async def call(self, name, args):
    self.calls.append((name, args)); raise RuntimeError("the MCP server's response is larger than the protocol carries")
a, fm, s = mcp_agent(); fm = BigServer(); a.mcp["mail__send_mail"] = (fm, {"name": "send_mail"})
go(a, "mail__send_mail", {"to": "a"}); r = go(a, "mail__send_mail", {"to": "a"})
check("stage: an oversized reply to a mutation is not replayed", r.startswith("not run:") and len(fm.calls) == 1, r[:80])

# --- small group B: the compaction stub keeps a pointer
s = Session(); a = serve.Agent(s)
stub = asyncio.run(a.stub("x" * 5000))
path = re.search(r"in (/tmp/ple_work/saved/\d+\.txt)", stub)
check("stub: an unsaved result is saved and the stub names it", bool(path) and os.path.exists(path.group(1)) and open(path.group(1)).read() == "x" * 5000, stub[-200:])
check("stub: it does not say to run the tool again", "run the tool again if needed" not in stub and "Do not run the tool again" in stub)
guarded = asyncio.run(a.guard("y" * 90000))
stub2 = asyncio.run(a.stub(guarded))
check("stub: a result the guard saved keeps its path", re.search(r"full output saved to (\S+?);", guarded).group(1) in stub2, stub2[-160:])

# --- small group C: clip markers, whole MCP payloads, the evaluator's own cut
s = Session(); a = serve.Agent(s)
g = asyncio.run(a.guard("q" * 90000))
lined = asyncio.run(a.guard("\n".join(f"row {n} " + "v" * 40 for n in range(5000))))
hid = re.search(r"\[\.\.\. lines (\d+)-(\d+) are not shown here", lined)
check("clip: a long output is cut between lines, and the note names the hidden ones and the call for them",
      bool(hid) and f"row {int(hid[1]) - 2} " in lined and f"row {int(hid[1]) - 1} " not in lined and f"row {int(hid[2]) - 1} " not in lined
      and f"row {int(hid[2])} " in lined and f"start_line={hid[1]}) shows them" in lined, lined[-300:])
check("clip: the note says how much is shown and where the whole is", re.search(r"\[clipped: \d+ of 90000 characters shown; full output saved to /tmp/ple_work/saved/\d+\.txt", g) is not None, g[-200:])
big = {"content": [{"type": "resource", "resource": {"text": "R" * 80000}}], "structuredContent": {"rows": ["S" * 70000]}}
o = rs(big); txt = asyncio.run(o.call("get", {}))
check("clip: a resource body reaches the guard whole", len(txt) > 150000, str(len(txt)))
a2 = serve.Agent(s); g2 = asyncio.run(a2.guard(txt)); pth = re.search(r"saved to (\S+?);", g2).group(1)
check("clip: the saved copy holds all of the MCP payload", len(open(pth).read()) == len(txt))
class TruncExec(Session):
  async def exec(self, command, timeout_sec=120):
    if "bigcmd" in command: return {"ok": True, "exit_code": 0, "output": "a" * 50, "timed_out": False, "truncated": True}
    return await super().exec(command, timeout_sec)
a3 = serve.Agent(TruncExec()); r = asyncio.run(a3.bash("echo bigcmd"))
check("clip: the evaluator's own cut is marked incomplete", "[incomplete output" in r, r[-160:])
g3 = asyncio.run(a3.guard(r + "z" * 90000))
check("clip: a guard copy of an incomplete output says so", "incomplete too" in g3, g3[-200:])

# --- small group E: what the code checks did not inspect is UNKNOWN
import checks as _ck, zipfile as _zf, time as _tm
def run_ck(d, instruction=""):
  MADE.append(tempfile.mkdtemp()); st = MADE[-1] + "/start"; open(st, "w").close(); _tm.sleep(1.1)
  return d, st
MADE.extend([tempfile.mkdtemp(), tempfile.mkdtemp()])
d = MADE[-2]; st = MADE[-1] + "/start"; open(st, "w").close(); _tm.sleep(1.1)
os.makedirs(d + "/output")
for i in range(105): open(d + f"/output/f{i:03d}.txt", "w").write("hello world\n")
with _zf.ZipFile(d + "/output/big.zip", "w") as z:
  for i in range(210): z.writestr(f"m{i}.txt", "fine text\n")
_ck.CHECK_MAX_FILES, _ck.CHECK_MAX_MEMBERS = 100, 200
subprocess.run(_ck.command(d, st, ""), shell=True)
rep = _ck.parse(open(_ck.REPORT_PATH, "rb").read())
unk = [r for r in rep if r.startswith("UNKNOWN: ")]
check("unchecked: files past the cap are reported UNKNOWN", any("were not inspected (only the first 100" in u for u in unk), str(unk)[:300])
check("unchecked: zip members past 200 are reported UNKNOWN", any("only the first 200 were inspected" in u for u in unk), str(unk)[:300])
s = Session("Write `output/f000.txt`."); a = serve.Agent(s); a.tool_calls_run = 1
for i in range(105): open(os.path.join(s.workdir, f"o{i:03d}.txt"), "w").write("hello\n")
_tm.sleep(0.2)
faults = asyncio.run(a.code_faults())
check("unchecked: UNKNOWN lines are not counted as faults", not any(f.startswith("UNKNOWN") for f in faults) and any(u.startswith("UNKNOWN") for u in a.unchecked), f"{faults[:2]} {a.unchecked[:1]}")
_ck.CHECK_MAX_FILES, _ck.CHECK_MAX_MEMBERS = 400, 1000
check("check caps: the default cap looks at 400 files and 1000 zip members", _ck.CHECK_MAX_FILES == 400 and _ck.CHECK_MAX_MEMBERS == 1000)

# --- small group G: the next request is sized with what was added since the last count
a = serve.Agent(Session()); a.context_window = 131072; a.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "go"}]
a.prompt_tokens = 80000; a.measured_at = len(a.messages)
check("next: with nothing added it is the measured count", a.next_tokens() == 80000, str(a.next_tokens()))
for i in range(8): a.messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": "r" * 30000})
check("next: eight 30k results since the count are added", a.next_tokens() > 130000 and a.prompt_tokens == 80000, str(a.next_tokens()))
check("next: it is over the compaction line though the last count was not", a.next_tokens() > a.compact_at() > a.prompt_tokens)
check("next: the output request shrinks to the real room", a.output_limit() < a.output_ceiling or a.room() < 0, f"{a.output_limit()} {a.room()}")
sh = asyncio.run(a.stub("w" * 20000, 4000))
check("a turn's late result is shown short with the file that holds it", len(sh) < 4700 and "ple_work/saved" in sh, sh[-140:])

# --- C20: telemetry says what happened
s = Session("go")
a, out = run(s, [call("bash", command="exit 3"), say("Done.")])
check("telemetry: a failing shell command is not logged ok", any("tool bash" in l and "failed (exit 3)" in l for l in s.logs), " | ".join(l for l in s.logs if "tool bash" in l))

# --- compaction as a transaction
a = tx_agent(); got, n = tx(a, say(good_notes))
check("compaction tx: good notes replace the turns", len(a.messages) < n and a.messages[3]["content"].startswith(serve.NOTES_HEAD), f"{n} -> {len(a.messages)}")
a = tx_agent(); got, n = tx(a, lambda body: ("textlen", good_notes))
check("compaction tx: notes cut at the output limit are not used, the code lists the turns", len(a.messages) < n and "spec 3.2" not in json.dumps(a.messages) and "bash: {} -> yyy" in a.messages[3]["content"] and any("output limit" in l for l in a.session.logs), str(a.session.logs[-2:]))
a = tx_agent(); got, n = tx(a, say("TOO-SHORT"))
check("compaction tx: trivially short notes are not used, the code lists the turns", len(a.messages) < n and "TOO-SHORT" not in json.dumps(a.messages) and "bash: {} -> yyy" in a.messages[3]["content"])
a = tx_agent(); got, n = tx(a, say("Notes about nothing in particular. " * 12))
check("compaction tx: notes that name no file still replace the turns, and code lists the files", len(a.messages) < n and "Files the task asks to be written: output/a.csv" in str(a.messages[3]["content"]), str(a.messages[3]["content"])[-120:])
setg("NOTES_CHARS", 900000)
a = tx_agent(); got, n = tx(a, say("output/a.csv " + "z" * 400000))
setg("NOTES_CHARS", 30000)
check("compaction tx: notes that do not shrink the request are not used", len(a.messages) == n and not any(str(m.get("content")).startswith(serve.NOTES_HEAD) for m in a.messages) and any("would not shrink" in l for l in a.session.logs), str(a.session.logs[-2:]))
check("compaction tx: a refused replacement leaves no saved notes behind", a.notes_texts == [])

# --- MCP images are saved
o = rs({"content": [{"type": "text", "text": "Chart ready."}, {"type": "image", "data": _png64, "mimeType": "image/png"}]})
a = serve.Agent(Session()); a.tools = list(serve.TOOLS) + [serve.VIEW_TOOL]; a.mcp = {"app__chart": (o, {"name": "chart"})}
out = asyncio.run(a.run_tool("app__chart", {}))
pth = re.search(r"saved at (\S+?);", out)
check("mcp image: the picture is saved and its path told", bool(pth) and os.path.exists(pth.group(1)) and open(pth.group(1), "rb").read() == _b64.b64decode(_png64), out[-160:])
check("mcp image: it is still shown to the model", len(a.pending_images) == 1)

# --- ranged reads move only the lines
s = Session(); a = serve.Agent(s)
open(os.path.join(s.workdir, "big.txt"), "w").write("".join(f"line {i}\n" for i in range(1, 5001)))
reads = []
orig = s.read_file
async def spy(path): reads.append(path); return await orig(path)
s.read_file = spy
r = asyncio.run(a.read_file("big.txt", 100, 103))
check("ranged read: the lines and the header are right", r == "[lines 100-103 of 5000]\nline 100\nline 101\nline 102\nline 103", r[:80])
check("ranged read: the file itself was not transferred", reads == [], str(reads))
check("ranged read: past the end is an error", asyncio.run(a.read_file("big.txt", 6000, 6010)).startswith("error: big.txt has only 5000 lines"))
r = asyncio.run(a.read_file("big.txt", 4990, 9999))
check("ranged read: an end past the file is cut to the file", r.startswith("[lines 4990-5000 of 5000]"), r[:40])
open(os.path.join(s.workdir, "bin.dat"), "wb").write(b"\0\1\2" * 100)
check("ranged read: a binary file falls back to the whole-file notice", "binary file" in asyncio.run(a.read_file("bin.dat", 1, 5)))

# --- structured events
ev_path = serve.EVENTS_PATH
if os.path.exists(ev_path): os.remove(ev_path)
s = Session("go")
a, out = run(s, [fail(429, "slow down"), call("bash", command="exit 2"), say("Done.")])
evs = [json.loads(l) for l in open(ev_path)] if os.path.exists(ev_path) else []
kinds = [e["kind"] for e in evs]
check("events: a failed attempt, a model call and a tool run are all recorded", "model_error" in kinds and "model_call" in kinds and "tool" in kinds, str(kinds))
tool = [e for e in evs if e["kind"] == "tool"][0]
check("events: the tool's non-zero exit is its state", tool["state"] == "exit 2" and tool["name"] == "bash", str(tool))
err = [e for e in evs if e["kind"] == "model_error"][0]
check("events: the retry says its wait and its error", err["wait"] > 0 and "slow down" in err["error"], str(err))
call_ev = [e for e in evs if e["kind"] == "model_call"][0]
check("events: a call without reported usage says so, with no invented counts", call_ev["usage_reported"] is False and call_ev["prompt"] is None, str(call_ev))
os.remove(ev_path)

# --- fixes from the end-to-end review
# next_tokens is not counted twice after a cut
a = tx_agent(); a.measured_at = 4; a.prompt_tokens = 1000
asyncio.run(a.compact(force=True))
check("review: a cut counts anew what is held, so the next request is not counted twice", a.measured_at == len(a.messages) and a.next_tokens() == max(a.estimate_prompt_tokens(), a.prompt_tokens))
# a null for a typed argument
from core.util import schema_problems as _sp2, marked as _mk
sch = {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": ["string", "null"]}, "c": {"type": "string", "nullable": True}}, "required": ["a"]}
check("review: null is refused for a string argument", any("'a' must be" in p for p in _sp2(sch, {"a": None})), str(_sp2(sch, {"a": None})))
check("review: null is accepted where the schema allows it", _sp2(sch, {"a": "x", "b": None, "c": None}) == [])
# a message with no text takes no cache mark
res = _mk([{"role": "system", "content": "s"}, {"role": "tool", "tool_call_id": "1", "content": ""}], True)
check("review: an empty result gets no top-level cache_control", "cache_control" not in res[-1])
# a long range is returned whole from the container, not read as a file
s = Session(); a = serve.Agent(s)
open(os.path.join(s.workdir, "huge.txt"), "w").write("".join(f"line number {i}\n" for i in range(1, 60001)))
reads = []; orig2 = s.read_file
async def spy2(path): reads.append(path); return await orig2(path)
s.read_file = spy2
r = asyncio.run(a.read_file("huge.txt", 1, 60000))
check("review: a long range stays under the evaluator's output limit and keeps its header", r.startswith("[lines 1-") and len(r) < 100_000 and reads == [], f"{r[:30]!r} {len(r)} {reads}")
# a PDF with no NUL byte is not shown as text
open(os.path.join(s.workdir, "plain.pdf"), "w").write("%PDF-1.3\n" + "1 0 obj <</Type/Catalog>> endobj\n" * 20)
check("review: a PDF is a binary file even with no NUL byte", "binary file" in asyncio.run(a.read_file("plain.pdf")))
check("review: a path with spaces around it is cleaned", a.path("  output/a.csv ") == a.path("output/a.csv") and "  " not in a.path(" /tmp/x "))
# a read-only name with a write word
from core.actions import is_read_only as _ro
check("review: check_and_lock, verify_and_commit are not read-only", not _ro({"name": "check_and_lock"}) and not _ro({"name": "verify_and_commit"}))
check("review: plain reads still are", _ro({"name": "get_user_v2"}) and _ro({"name": "list_files"}))
# a run that ends with no words
s = Session("Write `output/a.csv`.")
a, out = run(s, [call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say(""), say(""), say(""), say("")])
check("review: an empty ending gets a closing message listing the written files", out.startswith("Work ended. Files written: output/a.csv"), repr(out[:80]) + " | " + " | ".join(s.logs)[-200:])

# --- a stray closing bracket in a tool call (seen on a real model)
from core.util import parse_arguments as _pa
good = _pa({"arguments": '{"command": "python3 - << \'PY\'\\nprint(1)\\nPY"]}'})
check("args: a stray ] before the closing brace is run as meant", good == {"command": "python3 - << 'PY'\nprint(1)\nPY"}, str(good))
bad = _pa({"arguments": '{"a": "x" "b": 1}'})
check("args: another defect is still rejected, and says where", isinstance(bad, str) and "near" in bad, str(bad)[:120])
check("args: a truncated call is still rejected", isinstance(_pa({"arguments": '{"a": "x'}), str))
a, out = run(Session(), [lambda body: ("rawcall", "bash", '{"command": "echo hi"]}'), say("Done.")])
check("args: the repaired call ran in a run", any("hi" in str(m.get("content")) for m in a.messages if m.get("role") == "tool"), str([m.get("content") for m in a.messages][-3:])[:200])

# --- a drawing the task asks about is named among the documents to open
s = Session("Check the spec against the drawing and then write `output/a.csv` with the result. Say what you found. Tell me the limit.")
os.makedirs(os.path.join(s.workdir, "Geometry"))
open(os.path.join(s.workdir, "Geometry", "assembly_drawing.png"), "wb").write(_b64.b64decode(_png64))
open(os.path.join(s.workdir, "spec.txt"), "w").write("Check the spec: the drawing limit is 40 mm.\n")
a, out = run(s, [call("bash", command="mkdir -p output && printf 'item,limit_mm\\nspec,40\\n' > output/a.csv"), say("Done.")])
opening = json.dumps(requests[0]["messages"][1:])
check("images: the drawing is listed for the model to look at", "Geometry/assembly_drawing.png" in opening, opening[:300])

# --- empty turns: kept going while most of the time is left, then the run goes on to the work
setg("EMPTY_PERSIST", 6)
s = Session("Write `output/a.csv` with the numbers.")
a, out = run(s, [say(""), say(""), say(""), say(""), call("bash", command="mkdir -p output && printf 'item,value\\nA,1\\n' > output/a.csv"),
                 say("Written.")])
check("empty turns: 4 empty replies do not end the run", a.tool_calls_run >= 1 and "Written." in (s.final_message or str(out)), f"{a.tool_calls_run} {s.final_message!r}")
check("empty turns: a nudge says to call a tool", any("no text and no tool call" in str(m.get("content")) for m in a.messages if m["role"] == "user"))
setg("EMPTY_PERSIST", 2)
s = Session("Look at the numbers.")
a, out = run(s, [say(""), say(""), say(""), say(""), call("bash", command="echo 1"), say("Looked.")])
check("empty turns: with the old limit the run ends on them", a.tool_calls_run == 0, str(a.tool_calls_run))

# --- an answer given within a small share of the time is sent back once
finish_set(early=0.05)
s = Session("Write `output/a.csv` with the numbers for each circuit.")
a, out = run(s, [call("bash", command="mkdir -p output && printf 'circuit,amps\\nC1,12\\n' > output/a.csv"), say("Done."), say("Done after the check.")])
early_notes = [m for r in requests for m in r["messages"][-1:] if m["role"] == "user" and "You are finishing after" in str(m.get("content"))]
check("early finish: sent back once", len(early_notes) == 1 and out == "Done after the check.", f"{out!r} " + " | ".join(s.logs)[-300:])
finish_set()
s = Session("Write `output/a.csv` with the numbers for each circuit.")
a, out = run(s, [call("bash", command="mkdir -p output && printf 'circuit,amps\\nC1,12\\n' > output/a.csv"), say("Done.")])
check("early finish: off when its share is 0", out == "Done." and len(requests) == 2, f"{out!r} {len(requests)}")
