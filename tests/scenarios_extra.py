import re
# --- empty named deliverable that was never touched
s = Session("Write `output/solution.py`.")
os.makedirs(os.path.join(s.workdir, "output")); open(os.path.join(s.workdir, "output", "solution.py"), "w").close()
a, out = run(s, [call("bash", command="sleep 0.2; echo hi > other.txt"), say("Done."), call("write_file", path="output/solution.py", content="print(1)\n"),
                 say("Fixed.")])
check("flow: empty stub sent back", "code checks: 1 fault" in " | ".join(s.logs) and out == "Fixed.")

# --- item 2: lower effort for the summary and the notes; notes go through the retry path
def efforts(): return [r.get("reasoning_effort", "-") for r in requests]
setg("SIDE_EFFORT", "low")
a = serve.Agent(Session()); a.effort = {"reasoning_effort": "high"}
script[:] = []; requests.clear()
asyncio.run(a.finish("Time is up."))
check("effort: closing summary runs at low effort", efforts() == ["low"], str(efforts()))
a = serve.Agent(Session()); a.effort = {}
script[:] = []; requests.clear()
asyncio.run(a.finish("Time is up."))
check("effort: none added where the worker sends none", efforts() == ["-"], str(efforts()))
setg("SIDE_EFFORT", "")
a = serve.Agent(Session()); a.effort = {"reasoning_effort": "high"}
script[:] = []; requests.clear()
asyncio.run(a.finish("Time is up."))
check("effort: SIDE_EFFORT empty keeps the worker's effort", efforts() == ["high"], str(efforts()))
setg("SIDE_EFFORT", "low")
async def notes_run(steps):
  setg("COMPACT_AT_TOKENS", 20000)
  script[:] = steps; requests.clear()
  a = serve.Agent(Session()); a.effort = {"reasoning_effort": "high"}
  a.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "i"}, {"role": "user", "content": "TASKSPEC"}]
  a.pinned = 3
  ok = False
  for turn in range(40):
    a.messages.append({"role": "assistant", "content": None, "tool_calls": [{"id": str(turn), "type": "function", "function": {"name": "bash", "arguments": "{}"}}]})
    a.messages.append({"role": "tool", "tool_call_id": str(turn), "content": "y" * 8000})
    a.prompt_tokens = a.estimate_prompt_tokens(); keep = a.prompt_tokens
    if a.prompt_tokens > a.compact_at():
      ok = await a.compact()
      if requests: break
  setg("COMPACT_AT_TOKENS", 150000)
  return a, ok, keep
a, ok, keep = asyncio.run(notes_run([say("NOTES: the work so far. " + "What was read, what was written to output/a.csv, and what is left to do. " * 4)]))
check("effort: notes call at medium effort and compaction done", ok and efforts()[:1] == ["medium"] and any("NOTES" in str(m["content"]) for m in a.messages), str(efforts()))
a, ok, keep = asyncio.run(notes_run([fail(429, "slow down"), say("NOTES: after a retry. " + "What was read, what was written to output/a.csv, and what is left to do. " * 4)]))
check("notes: a 429 is retried instead of losing the summary", ok and len(requests) >= 2 and any("after a retry" in str(m["content"]) for m in a.messages), f"{len(requests)} requests")
a, ok, keep = asyncio.run(notes_run([fail(400, "request exceeds the available context size (40000 tokens), try increasing it")]))
check("notes: a full context does not recurse into compaction", len(requests) == 1 or all("NOTES" not in str(r) for r in requests[1:]), f"{len(requests)} requests, ok={ok}")

# --- item 3: cache mark on the last text part; marks off on a cache error; 422 remedied
setg("CACHE_MARK", True)
msgs = [{"role": "system", "content": "s"},
        {"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "image_url", "image_url": {"url": "data:x"}}]}]
mk = serve.marked(msgs)
check("cache mark skips the image part", "cache_control" in mk[-1]["content"][0] and "cache_control" not in mk[-1]["content"][1], str(mk[-1]["content"])[:120])
mk = serve.marked([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:x"}}]}])
check("cache mark: a message with no text part is left unmarked", "cache_control" not in json.dumps(mk[-1]["content"]))
check("cache mark can be forced off", serve.marked(msgs, False) is msgs)
a, out = run(Session(), [fail(400, "messages.0.content.0.cache_control: Extra inputs are not permitted"), say("Fine.")])
check("cache error turns the marks off and the call is repeated", out == "Fine." and a.cache_off and "cache_control" in json.dumps(requests[0]) and "cache_control" not in json.dumps(requests[1]), f"{len(requests)} requests")
a, out = run(Session(), [fail(422, "max_completion_tokens: unsupported parameter, use max_tokens"), say("Fine.")])
check("a 422 is remedied like a 400", out == "Fine." and a.token_limit == "max_tokens", f"{len(requests)} requests")
setg("CACHE_MARK", False)

# --- item 4: a same-named template does not hide a missing deliverable
import time as _t
def task_dir():
  d = Session("Write `output/a.csv` and save it as report.docx.")
  os.makedirs(os.path.join(d.workdir, "output")); open(os.path.join(d.workdir, "output", "a.csv"), "w").write("1")
  os.makedirs(os.path.join(d.workdir, "tmpl")); open(os.path.join(d.workdir, "tmpl", "report.docx"), "w").write("template")
  return d
s = task_dir()
_t.sleep(1.1)
subprocess.run("mkdir -p /tmp/ple_work && touch /tmp/ple_work/start", shell=True)
ag = serve.Agent(s)
miss = asyncio.run(ag.missing_outputs())
check("template with the same name does not hide a missing file", miss == ["report.docx"], str(miss))
_t.sleep(1.1); open(os.path.join(s.workdir, "output", "report.docx"), "w").write("new")
check("a file written during the task counts", asyncio.run(ag.missing_outputs()) == [])
subprocess.run("rm -f /tmp/ple_work/start", shell=True)
check("without a start marker the old behaviour applies", asyncio.run(serve.Agent(task_dir()).missing_outputs()) == [])

# --- per-call and per-tool log lines
import types as _ty
s = Session()
a, out = run(s, [call("bash", command="echo hi"), say("Done.")])
lg = [l for l in s.logs if l.startswith("call ") or l.startswith("tool ")]
check("each model call and tool call is logged", len([l for l in lg if l.startswith("call ")]) == 2 and any(l.startswith("tool bash:") for l in lg), str(lg)[:200])
rep = serve.Reply(); rep.finish = "stop"
rep.usage = _ty.SimpleNamespace(prompt_tokens=1000, completion_tokens=50, prompt_tokens_details=_ty.SimpleNamespace(cached_tokens=900))
a = serve.Agent(Session()); a.effort = {"reasoning_effort": "high"}; a.sending_effort = a.effort
asyncio.run(a.log_call(rep, 2.04, False))
check("log line has prompt, cached share, out, effort, time", "prompt 1000, cached 900 (90%), out 50, effort high, finish stop, 2.0s" in a.session.logs[-1], a.session.logs[-1])

# --- tool error classes
class Slow(Session):
  async def exec(self, command, timeout_sec=120):
    r = await super().exec("true", 5); r["timed_out"] = True; return r
a, out = run(Slow(), [call("bash", command="sleep 9"), say("ok")])
check("timed-out command says it may have partly run", "timed out; it may have partly run" in requests[1]["messages"][-1]["content"])
class Full(Session):  # a disk without room: no folder can be made for the text copies
  async def exec(self, command, timeout_sec=120):
    if "PLE_INTAKE" in command:
      await super().exec("rm -rf /tmp/ple_work/intake.json /tmp/ple_work/text", 5)
      return {"ok": True, "exit_code": 1, "output": "mkdir: cannot create directory: No space left on device", "timed_out": False}
    return await super().exec(command, timeout_sec)
s = Full(); a, out = run(s, [say("ok")])
said = [m["content"] for m in requests[0]["messages"] if m["role"] == "user"]
check("a scan that fails is told to the model, with the reason", any("could not be scanned (" in t and "No space left on device" in t and "with your own tools" in t for t in said), str(said)[-400:])
from core import errors as _er
check("class: bad input is permanent", _er.tag("error: old_text was not found in a.txt").startswith("error[permanent]: old_text"))
check("class: HTTP 502 is transient", _er.tag("error: MCPError: tools/call: HTTP 502: 'bad gateway'").startswith("error[transient]:"))
check("class: a timeout is an unknown outcome", "error[unknown outcome]:" in _er.tag("error: http: the request timed out") and "look at its effect" in _er.tag("error: http: the request timed out"))
check("class: HTTP 504 is an unknown outcome", _er.tag("error: MCPError: HTTP 504: gateway timeout").startswith("error[unknown outcome]"))
check("class: JSON-RPC error is permanent", _er.tag("error: MCPError: tools/call: {'code': -32602, 'message': 'Invalid params'}").startswith("error[permanent]"))
check("class: normal output is untouched", _er.tag("exit code 0\nhello") == "exit code 0\nhello")
s = Session(); a, out = run(s, [call("edit_file", path="nofile.txt", old_text="a", new_text="b"), call("nosuchtool"), say("ok")])
seen = [r["messages"][-1]["content"] for r in requests[1:3]]
check("run: tool failures arrive classified", seen[0].startswith("error[") and seen[1].startswith("error[permanent]: there is no tool"), str(seen)[:200])
check("run: system prompt explains the classes", "error[unknown outcome]" in requests[0]["messages"][0]["content"])

# --- action log for MCP calls
check("read-only by name and by annotation", _ac.is_read_only({"name": "getMail"}) and _ac.is_read_only({"name": "list_items"}) and not _ac.is_read_only({"name": "send_mail"}) and _ac.is_read_only({"name": "x", "annotations": {"readOnlyHint": True}}) and not _ac.is_read_only({"name": "show_y", "annotations": {"readOnlyHint": False}}))
a, fm, s = mcp_agent(); a.calls_made = 3
r1 = go(a, "mail__send_mail", {"to": "a"}); a.calls_made = 5
r2 = go(a, "mail__send_mail", {"to": "a"})
check("repeat of a call that went through is held back once", r1 == "send_mail done 1" and r2.startswith("already done at turn 3") and "send_mail done 1" in r2 and len(fm.calls) == 1, r2[:90])
r3 = go(a, "mail__send_mail", {"to": "a"})
check("the next identical call runs on purpose", r3 == "send_mail done 2" and len(fm.calls) == 2)
check("a different call runs", go(a, "mail__send_mail", {"to": "b"}) == "send_mail done 3")
r = [go(a, "mail__get_mail", {"id": 1}) for _ in range(3)]
check("reads always run", len(fm.calls) == 6 and len(set(r)) == 3)
a, fm, s = mcp_agent(); fm.behaviour["send_mail"] = "error"
go(a, "mail__send_mail", {"to": "a"}); r = go(a, "mail__send_mail", {"to": "a"})
check("a refused call can be repeated at once", len(fm.calls) == 2 and r.startswith("error[permanent]"))
a, fm, s = mcp_agent(); fm.behaviour["send_mail"] = "timeout"
r1 = go(a, "mail__send_mail", {"to": "a"})
r2 = go(a, "mail__send_mail", {"to": "a"})
check("after a timeout the repeat is held back with a warning", r1.startswith("error[unknown outcome]") and r2.startswith("not run:") and len(fm.calls) == 1, r2[:80])
log = open("/tmp/ple_work/actions.jsonl").read().splitlines()
last = json.loads(log[-1])
check("actions are written to the log file", last["tool"] == "mail__send_mail" and last["status"] == "unknown" and "to" in last["args"], str(last)[:120])
subprocess.run("rm -f /tmp/ple_work/actions.jsonl", shell=True)

# --- item 4: old images are kept (the prefix stays the same) until many are held
sI = Session()
img2 = Image.new("RGB", (400, 300), (10, 20, 30)); img2.save(os.path.join(sI.workdir, "p.png"))
def prefix_ok(reqs):
  return all(reqs[i]["messages"] == reqs[i + 1]["messages"][:len(reqs[i]["messages"])] for i in range(len(reqs) - 1))
a, out = run(sI, [call("view_image", path="p.png")] * 12 + [say("Looked.")])
held = sum(len(serve.image_parts(m)) for m in a.messages)
check("12 views: all images kept and every request extends the one before", held == 12 and prefix_ok(requests), f"{held} held")
a, out = run(sI, [call("view_image", path="p.png")] * 30 + [say("Looked.")])
held = sum(len(serve.image_parts(m)) for m in a.messages)
check("30 views: old images are dropped past IMAGE_HOLD", held <= 24, f"{held} held")
setg("IMAGE_HOLD", 8)
a, out = run(sI, [call("view_image", path="p.png")] * 12 + [say("Looked.")])
check("IMAGE_HOLD=8 brings back the early rewrite", not prefix_ok(requests))
setg("IMAGE_HOLD", 24)

# --- item 5: Claude keeps its own effort for the side calls until measured
def side_for(model, extra=None):
  env = {**os.environ, "MODEL_NAME": model, **(extra or {})}
  return subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import config; print(repr(config.SIDE_EFFORT))" % HARNESS], capture_output=True, text=True, env=env).stdout.strip()
check("SIDE_EFFORT: low for other models, unchanged effort for Claude", side_for("openai.gpt-oss-120b") == "'low'" and side_for("claude-opus-5-5") == "''", f"{side_for('openai.gpt-oss-120b')} {side_for('claude-opus-5-5')}")

# --- any file the instruction names in backticks is read first
s = Session("Follow `brief.md` and `../outside.txt` and `missing.md`, then write `output/a.csv`.")
open(os.path.join(s.workdir, "brief.md"), "w").write("Check every pump against the Zebra standard.\n")
open(os.path.join(os.path.dirname(s.workdir), "outside.txt"), "w").write("secret")
os.makedirs(os.path.join(s.workdir, "output")); open(os.path.join(s.workdir, "output", "a.csv"), "w").write("1")
a, out = run(s, [say("ok")])
first = requests[0]["messages"][2]["content"] if len(requests[0]["messages"]) > 2 else ""
check("named file is read before the model starts", "### " in first and "Zebra standard" in first and "secret" not in first and "a.csv" not in first.split("###")[1][:40], first[:120])
check("its text feeds the scan's terms", a.named_text.startswith("Check every pump"))

# --- an empty reply cut off at the output limit is asked for again in a smaller step, then at a lower effort
setg("EFFORT", "high")
length = lambda body: ("length", "")
a, out = run(Session(), [length, say("Here is the summary."), say("again")])
ef = [r.get("reasoning_effort", "-") for r in requests]
check("after an empty length-cut reply with two tries left the effort steps down", ef[:2] == ["high", "medium"], str(ef))
check("and asks for one small step", "ran out of its output limit" in requests[1]["messages"][-1]["content"]
      and "one small step" in requests[1]["messages"][-1]["content"])
setg("EMPTY_PERSIST", 6)
a, out = run(Session(), [length, length, length, say("Here is the summary."), say("again")])
setg("EMPTY_PERSIST", 2)
ef = [r.get("reasoning_effort", "-") for r in requests]
check("a second one gets medium effort, a third low, and a reply that writes something the worker's own again",
      ef[:4] == ["high", "high", "medium", "low"] and all(e == "high" for e in ef[4:]), str(ef))
setg("EFFORT", "")

# --- retry waits: Retry-After and jitter
from core import gateway as _gw
import types as _t2
check("Retry-After seconds are read", _gw.retry_after(_t2.SimpleNamespace(response=_t2.SimpleNamespace(headers={"retry-after": "7"}))) == 7.0)
check("no header gives none", _gw.retry_after(_t2.SimpleNamespace(response=None)) is None and _gw.retry_after(ValueError()) is None)
check("a date is read", 0 <= (_gw.retry_after(_t2.SimpleNamespace(response=_t2.SimpleNamespace(headers={"retry-after": "Wed, 21 Oct 2099 07:28:00 GMT"}))) or -1))
slept = []
orig_sleep = asyncio.sleep
async def fake_sleep(s): slept.append(s)
asyncio.sleep = fake_sleep
setg("RETRY_WAITS", (5, 15))
fail_ra = lambda body: ("http", 429, "slow down", 40)
a, out = run(Session(), [fail_ra, say("ok")])
check("a 429 with Retry-After waits what the server asks (+-20%)", 31 <= slept[-1] <= 49, str(slept))
slept.clear()
a, out = run(Session(), [fail(503), say("ok")])
check("a plain 503 waits the list's first wait, spread", 4 <= slept[-1] <= 6, str(slept))
asyncio.sleep = orig_sleep
setg("RETRY_WAITS", (0.01, 0.01))

# --- read_file takes a range of lines
s = Session(); open(os.path.join(s.workdir, "long.txt"), "w").write("\n".join(f"line {i}" for i in range(1, 101)) + "\n")
a, out = run(s, [call("read_file", path="long.txt", start_line=10, end_line=12), call("read_file", path="long.txt", start_line=200), call("read_file", path="long.txt", start_line=99), say("ok")])
r = [x["messages"][-1]["content"] for x in requests[1:4]]
check("read_file returns the lines asked for", r[0].startswith("[lines 10-12 of 100]\nline 10\nline 11\nline 12"), r[0][:60])
check("a start past the end is an error", r[1].startswith("error[permanent]: ") and "only 100 lines" in r[1])
check("open end reads to the last line", r[2].startswith("[lines 99-100 of 100]"))
check("the tool schema offers the range", "start_line" in json.dumps([t for t in requests[0]["tools"] if t["function"]["name"] == "read_file"]))

# --- two empty turns do not skip the finish checks
empty = lambda body: ("text", "")
s = Session("Write `output/a.csv`.")
a, out = run(s, [call("bash", command="echo 1 > other.txt"), empty, empty, empty, call("write_file", path="output/a.csv", content="1,2\n"), say("Done now.")])
sent = " ".join(str(m.get("content")) for r in requests for m in r["messages"] if m["role"] == "user")
check("empty turns: missing file is raised before the exit", "output/a.csv" in sent
      and bool(re.search(r"does not exist|do not exist", sent)) and out == "Done now.", f"{out!r} {len(requests)}")
# a lower effort holds until something is written
setg("EFFORT", "high")
setg("EMPTY_PERSIST", 6)
a, out = run(Session(), [length, length, empty, say("Summary.")])
setg("EMPTY_PERSIST", 2)
ef = [r.get("reasoning_effort") for r in requests]
check("an empty reply after a length cut keeps the lower effort", ef == ["high", "high", "medium", "medium"], str(ef))
setg("EFFORT", "")

# --- code_faults on application-tool tasks, NO_FILES with named files, start manifest
def user_text():
  return " ".join(str(m.get("content")) for r in requests for m in r["messages"] if m["role"] == "user")
from stages.quality import Quality as _Q
class _Fake(_Q):
  tool_calls_run = 1
  def root(self): return self.session.workdir
for _inst, _name in (("Add a wall with the tools.", "none named"),):
  s = Session(_inst); s.mcp_servers = ["x"]
  _f = _Fake(); _f.session = s
  open(os.path.join(s.workdir, "a.txt"), "w").write("TODO\n")
  r = asyncio.run(_f.code_faults())
  check("MCP task: the code checks run", any("leftover placeholder" in x for x in r), str(r))
  os.remove(os.path.join(s.workdir, "a.txt"))
  r = asyncio.run(_f.code_faults())
  check("MCP task: writing no file is no fault", r == [], str(r))
Session.mcp_servers = []
a, out = run(Session("Write the model to `submission/model.ifc`."), [call("bash", command="echo 1"), say("Done."), say("Still done.")])
check("a named submission file keeps the no-file fault", "no file was created" in user_text(), user_text()[-200:])
# an untouched starter stub
s = Session("Write `output/solution.py`.")
os.makedirs(os.path.join(s.workdir, "output")); open(os.path.join(s.workdir, "output", "solution.py"), "w").write("def solve():\n    pass\n")
a, out = run(s, [call("bash", command="sleep 0.2; echo hi > other.txt"), say("Done."), call("write_file", path="output/solution.py", content="def solve():\n    return 1\n"),
                 say("Fixed.")])
check("an untouched starter stub is flagged", "identical to the starter file" in user_text() and out == "Fixed.", user_text()[-250:])
# a file copied in with an old time
s = Session("Make the report.")
a, out = run(s, [call("bash", command="echo TODO > /tmp/old_src.txt; touch -t 200001010000 /tmp/old_src.txt; sleep 0.2; cp -p /tmp/old_src.txt report.txt"), say("Done."), say("Fixed.")])
check("a file moved in with an old time is still checked", "report.txt" in user_text() and "leftover placeholder" in user_text(), user_text()[-200:])
# a file that shipped with the task and was left alone is not checked
s = Session("Make the report.")
open(os.path.join(s.workdir, "shipped.txt"), "w").write("TODO shipped\n")
os.utime(os.path.join(s.workdir, "shipped.txt"), (946684800, 946684800))
a, out = run(s, [call("bash", command="sleep 0.2; echo ok > mine.txt"), say("Done.")])
check("a shipped file left alone is not flagged", "leftover placeholder" not in user_text() and out == "Done.", user_text()[-300:])

# --- a tool call printed as text
ok, r = _try('{"name": "bash", "arguments": {"command": "ls"}}')
check("text call: a reply that is only the JSON runs", ok and list(r.calls.values())[0]["name"] == "bash")
ok, r = _try('```json\n{"name": "bash", "arguments": {"command": "ls"}}\n```')
check("text call: a code-fenced JSON runs", ok)
ok, r = _try('I will list the files first.\n{"name": "bash", "arguments": {"command": "ls"}}')
check("text call: a short lead-in is allowed", ok)
long_text = "To delete the files you would send a call like this, which is only an example of the format and not something to run now. " * 3 + '{"name": "bash", "arguments": {"command": "rm -rf output"}}'
ok, r = _try(long_text)
check("text call: JSON inside a long explanation is not run", not ok and not r.calls)
import core.gateway as _g

# --- file-type checks, per file
s = Session("Make the files.")
cmd = ("printf 'ISO-10303-21;\\nHEADER;\\nENDSEC;\\n' > m.ifc; printf '0\\nSECTION\\n2\\nENTITIES\\n0\\nENDSEC\\n0\\nEOF\\n' > d.dxf;"
       " printf 'def f():\\n    pass\\n' > s.py; printf 'a,b\\n' > t.csv; echo TODO > n.txt;"
       " python3 -c \"import zipfile; z=zipfile.ZipFile('c.docx','w'); z.writestr('word/document.xml','x'); z.close()\"; head -c 30 /dev/urandom > /dev/null;"
       " python3 -c \"d=bytearray(open('c.docx','rb').read()); d[40:50]=b'\\xff'*10; open('c.docx','wb').write(bytes(d))\"")
a, out = run(s, [call("bash", command=cmd), say("Done."), say("Fixed.")])
t = user_text()
check("file types: IFC problems found", "m.ifc:" in t and "IFC" in t)
check("file types: DXF empty modelspace found", "modelspace is empty" in t)
check("file types: stub function found", "s.py:" in t and "function(s) with no body" in t)
check("file types: header-only CSV found", "no data rows" in t)
check("file types: one corrupt Office file does not hide the others", "c.docx:" in t and "leftover placeholder text: TODO" in t, t[-300:])

# --- a 413 drops older images; the intake keeps a long text whole
# a 413 drops older images and goes on
sI = Session()
Image.new("RGB", (400, 300), (10, 20, 30)).save(os.path.join(sI.workdir, "p.png"))
a, out = run(sI, [call("view_image", path="p.png")] * 5 + [fail(413, "Request Entity Too Large"), say("Looked.")])
held = sum(len(serve.image_parts(m)) for m in a.messages)
check("413: older images are dropped and the call goes on", out == "Looked." and held <= 3 and any("413" in l for l in sI.logs), f"{out!r} {held}")
# the intake marks a text copy that was cut
sT = Session(); open(os.path.join(sT.workdir, "big.txt"), "w").write("Trees required\n" + "elm, oak " * 50_100)
cmdT = serve.intake.command(sT.workdir, "How many trees?")
subprocess.run(["bash", "-c", cmdT], capture_output=True, text=True); outT = open(serve.intake.INDEX_PATH).read()
ok_ = serve.intake.Intake(outT)
check("intake: the text copy holds the whole file", len(open(os.path.join(serve.intake.TEXT_DIR, "big.txt.txt")).read()) > 450_000 and "stops at" not in ok_.note())

# --- P0 batch: retry floor, tool names, read_file edges
slept = []
asyncio.sleep = fake_sleep
setg("RETRY_WAITS", (5, 15))
for _ in range(3):
  slept.clear(); a, out = run(Session(), [fail_ra, say("ok")])
  check("Retry-After is never undercut by the jitter", slept[-1] >= 40, str(slept))
asyncio.sleep = orig_sleep
setg("RETRY_WAITS", (0.01, 0.01))
for n in ("email_list", "openproject_get_work_package", "nextcloud_read_file", "doc_inspect", "sheet_get"):
  check(f"read-only by a later word: {n}", _ac.is_read_only({"name": n}))
for n in ("email_send", "openproject_update_work_package", "get_or_create_user", "sheet_set_cell", "email_reply"):
  check(f"not read-only: {n}", not _ac.is_read_only({"name": n}))
s = Session(); open(os.path.join(s.workdir, "a.txt"), "w").write("1\n2\n3\n")
os.makedirs("/tmp/ple_work/text", exist_ok=True); open("/tmp/ple_work/text/plan.pdf.txt", "w").write("text")
import zipfile as _zf
with _zf.ZipFile(os.path.join(s.workdir, "plan.docx"), "w") as _z: _z.writestr("word/document.xml", "<w:p><w:t>Plan of the building</w:t></w:p>")
subprocess.run(["bash", "-c", serve.intake.command(s.workdir, "plan building")], capture_output=True)
a, out = run(s, [call("read_file", path="a.txt", start_line=3, end_line=1), call("read_file", path="plan.docx"), call("read_file", path="plan.docx.txt"), say("ok")])
r = [x["messages"][-1]["content"] for x in requests[1:4]]
check("read_file: an end before the start is an error", r[0].startswith("error[permanent]") and "end_line" in r[0], r[0][:80])
check("read_file: a binary file returns its verified extracted text", "text extracted from plan.docx" in r[1]
      and "Plan of the building" in r[1] and "source and extraction match" in r[1], r[1][:160])
check("read_file: a missing .pdf.txt points to the text copy", "/tmp/ple_work/text/plan.docx.txt" in r[2], r[2][:140])

# --- P0 batch 3: intake and named outputs
from core.util import named_outputs as _no
inst = ("Write `output/solution.py`. When it runs it writes `output/model.ifc` by default. "
        "`output/reconciliation.json` is an optional side file. Also /filesystem/proj/output/submission.zip and output/submission.zip.")
r_ = _no(inst)
check("named outputs: optional and default files are skipped", r_ and not any("model.ifc" in x or "reconciliation" in x for x in r_), str(r_))
check("named outputs: distinct explicit paths remain obligations", "/filesystem/proj/output/submission.zip" in r_ and "output/submission.zip" in r_, str(r_))
from config import EMPTY_BINARY_WRITE as _E
check("empty binary: touch at a command start is caught", bool(_E.search("touch out.xlsx") and _E.search("cd x; echo '' > out.pdf") and _E.search("cat <<EOF > out.docx\nx\nEOF")))
check("empty binary: python mentioning touch and .pdf is not", not bool(_E.search("python3 -c \"print('touch me'); open('a.pdf','wb')\"")))
# the intake terms and ranking
from intake import terms_of as _t
tt = _t("# Situation\nCompute the ampacity of the conveyance cables.\n## Goal\nReport results.")
check("terms: markdown headings are not terms", "Situation" not in tt and "Goal" not in tt, str(tt))
sM = Session(); os.makedirs(os.path.join(sM.workdir, "90_archive"))
open(os.path.join(sM.workdir, "spec.txt"), "w").write("ampacity of cables A1010 table\n" * 3)
open(os.path.join(sM.workdir, "90_archive", "old_spec.txt"), "w").write("ampacity of cables A1010 table old\n" * 3)
open(os.path.join(sM.workdir, "other.txt"), "w").write("section A1010 only\n")
cmdM = serve.intake.command(sM.workdir, "Check ampacity for A1 and cables.")
subprocess.run(["bash", "-c", cmdM], capture_output=True, text=True); idx = json.loads(open(serve.intake.INDEX_PATH).read())
sc = {d["path"]: d["score"] for d in idx["docs"]}; hits = {d["path"]: d["hits"] for d in idx["docs"]}
check("intake: an archived copy ranks below the governing file", sc["spec.txt"] > sc["90_archive/old_spec.txt"], str(sc))
check("intake: a short identifier is a whole word (A1 not in A1010)", "A1" not in hits["other.txt"], str(hits))
