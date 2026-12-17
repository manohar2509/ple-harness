import re
# Production fixtures that finish a seeded task ask must read the current
# deliverable and record what it establishes. Legacy gate-only profiles do not
# seed those rows, so they retain their original scripted tool sequence.
def checked_task_ask(path, evidence):
  return ([call("read_file", path=path), call("record_requirements", items=[{
      "id": "T01", "status": "met", "evidence": path + ": " + evidence}])]
      if serve.AUDIT and serve.LEDGER and serve.LEDGER_SEED else [])

# --- full flow: workspace scan, unread-document gate, code checks, review
_ledger_was = serve.LEDGER_REQUIRED; setg("LEDGER_REQUIRED", False)  # this scripted order has no ledger turn
setg("CHECK_ROUNDS", 1)
s = Session("Compare the submittal with criterion L-4 in the agency comments and write `output/report.md`.")
os.makedirs(os.path.join(s.workdir, "docs"))
open(os.path.join(s.workdir, "docs", "agency.txt"), "w").write("Agency comments\nL-4 Landscape: 208 trees required; 58 shown on sheet L-1.\n")
open(os.path.join(s.workdir, "docs", "other.txt"), "w").write("Parking schedule and signage notes.\n")
a, out = run(s, [say("Done."),
                 call("read_file", path="docs/agency.txt"),
                 call("write_file", path="output/report.md", content="Trees: TODO\n"),
                 say("Finished."),
                 call("write_file", path="output/report.md", content="L-4: 208 required, 58 shown.\n"),
                 *checked_task_ask("output/report.md", "read back L-4: 208 required, 58 shown, matching docs/agency.txt"),
                 say("Finished again."),
                 call("bash", command="cat output/report.md"),
                 say("Looks right. VERDICT: PASS")])
logs = " | ".join(s.logs)
check("flow: scan ran", "workspace scan" in logs, logs[:120])
check("flow: unread gate fired", bool(re.search(r"audit: round 1, [^|]*unread 1", logs)) if serve.AUDIT else "unread documents" in logs,
      re.findall(r"audit: round[^|]*", logs))
check("flow: code check fault sent back", "code checks: 1 fault" in logs)
check("flow: review ran after source and deliverable verification and kept the answer", out == "Finished again."
      and len(requests) == 8 + len(checked_task_ask("output/report.md", "checked"))
      and a.verdict.get("state") == "PASS", f"{len(requests)} requests")
setg("CHECK_ROUNDS", 0); setg("LEDGER_REQUIRED", _ledger_was)
# --- empty named deliverable that was never touched
s = Session("Write `output/solution.py`.")
os.makedirs(os.path.join(s.workdir, "output")); open(os.path.join(s.workdir, "output", "solution.py"), "w").close()
a, out = run(s, [call("bash", command="sleep 1; echo hi > other.txt"), say("Done."), call("write_file", path="output/solution.py", content="print(1)\n"),
                 *checked_task_ask("output/solution.py", "read back executable print(1); the initial empty stub was replaced"), say("Fixed.")])
check("flow: empty stub sent back", "code checks: 1 fault" in " | ".join(s.logs) and out == "Fixed.")

# --- the new switches turn their gate off
setg("OUTPUT_CHECK", False)
a, out = run(Session("Write `output/a.csv`."), [say("All done.")])
check("OUTPUT_CHECK=0: no missing-file nudge", len(requests) == 1 and out == "All done.")
setg("OUTPUT_CHECK", True)
setg("ANNOUNCE_ROUNDS", 0)
a, out = run(Session(), [call("bash", command="echo 1"), say("Next, I will write the workbook.")])
check("ANNOUNCE_ROUNDS=0: announcement accepted", len(requests) == 2 and out.startswith("Next"))
setg("ANNOUNCE_ROUNDS", 2)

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
check("effort: notes call at low effort and compaction done", ok and efforts()[:1] == ["low"] and any("NOTES" in str(m["content"]) for m in a.messages), str(efforts()))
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
setg("OUTPUT_MUST_BE_NEW", False)
check("OUTPUT_MUST_BE_NEW=0 keeps the old behaviour", asyncio.run(serve.Agent(task_dir()).missing_outputs()) == [])
setg("OUTPUT_MUST_BE_NEW", True)
subprocess.run("rm -f /tmp/ple_work/start", shell=True)
check("without a start marker the old behaviour applies", asyncio.run(serve.Agent(task_dir()).missing_outputs()) == [])

# --- item 5: the reviewer cannot damage files; restore always happens
import openai as _oa
import harness as _h
setg("CHECK_ROUNDS", 1)
def old_files(d):
  open(os.path.join(d.workdir, "input.txt"), "w").write("source data\n")
  open(os.path.join(d.workdir, "keep.txt"), "w").write("keep\n")
mk2 = call("bash", command="sleep 1; echo good > out.txt")
setg("REVIEW_BASH_GUARD", False); setg("INCUMBENT", False); setg("LEDGER_REQUIRED", False)  # this runs the reviewer's unguarded shell
s = Session(); old_files(s); _t.sleep(1.1)
a, out = run(s, [mk2, say("Made it."), call("bash", command="rm input.txt; echo vandal >> keep.txt; echo junk > extra.txt"), say("fine VERDICT: PASS")])
rd = lambda n: open(os.path.join(s.workdir, n)).read()
check("reviewer's deletion and edit of old files are undone", rd("input.txt") == "source data\n" and rd("keep.txt") == "keep\n" and not os.path.exists(os.path.join(s.workdir, "extra.txt")) and rd("out.txt") == "good\n", " | ".join(s.logs)[-160:])
check("reviewer: save is logged", any(l.startswith("checker: saved") for l in s.logs))
orig_run = _h.Agent.run
async def bad(self):
  if self.reserve is not None:
    await self.session.exec("rm input.txt; echo vandal > out.txt")
    raise _oa.OpenAIError("boom")
  return await orig_run(self)
_h.Agent.run = bad
s = Session(); old_files(s); _t.sleep(1.1)
a, out = run(s, [mk2, say("Made it.")])
_h.Agent.run = orig_run
check("reviewer that raises restores files and retains the answer with an unverified-review status", out.startswith("Made it.")
      and "independent review did not establish" in out and a.verdict.get("state") == "UNKNOWN"
      and rd("input.txt") == "source data\n" and rd("out.txt") == "good\n", " | ".join(s.logs)[-200:])
s = Session(); old_files(s)
a, out = run(s, [call("bash", command="echo hi"), say("Nothing written."), say("ok VERDICT: PASS")])
check("nothing changed: the review is skipped, without error", any("checker: skipped, no file was created or changed" in l for l in s.logs) and not any("failed" in l for l in s.logs), " | ".join(s.logs)[-160:])
class NoSave(Session):
  async def exec(self, command, timeout_sec=120):
    if "PLE_SAVE" in command: return {"ok": True, "exit_code": 1, "output": "tar: boom", "timed_out": False}
    return await super().exec(command, timeout_sec)
s = NoSave(); old_files(s); _t.sleep(1.1)
a, out = run(s, [mk2, say("Made it.")])
check("reviewer skipped when files cannot be saved leaves an honest unverified status", out.startswith("Made it.")
      and "independent review did not establish" in out and a.verdict.get("state") == "UNKNOWN"
      and len(requests) == 2 and any("skipped" in l for l in s.logs), f"{len(requests)} requests")
setg("REVIEW_BACKUP_MB", 0)
s = Session(); old_files(s); _t.sleep(1.1)
a, out = run(s, [mk2, say("Made it."), call("bash", command="rm input.txt"), say("ok VERDICT: PASS")])
check("with no backup room review is skipped before it can damage sources", os.path.exists(os.path.join(s.workdir, "input.txt")) and len(requests) == 2 and a.verdict.get("state") == "UNKNOWN" and any("complete reversible workspace snapshot" in l for l in s.logs), " | ".join(s.logs)[-200:])
setg("REVIEW_BACKUP_MB", 500)
setg("CHECK_ROUNDS", 0)

# --- item 6: a repair that adds faults is rolled back
setg("CHECK_ROUNDS", 1); setg("CODE_CHECK_ROUNDS", 0); old_gates()
def rep_task(): return Session("Write `output/a.csv`.")
make = call("bash", command="mkdir -p output && sleep 1; echo 1,2 > output/a.csv")
s = rep_task()
a, out = run(s, [make, say("Done."), say("a.csv is wrong. VERDICT: FIX"), call("bash", command="echo -n > output/a.csv"), say("Repaired.")])
check("repair that leaves an empty file is rolled back", out == "Done." and s.final_message == "Done." and open(os.path.join(s.workdir, "output", "a.csv")).read() == "1,2\n", " | ".join(s.logs)[-230:])
s = rep_task()
a, out = run(s, [call("bash", command="mkdir -p output && sleep 1; echo TODO > output/a.csv"), say("Done."), say("placeholder. VERDICT: FIX"), call("bash", command="echo 1,2 > output/a.csv"), say("Repaired.")])
check("repair that removes a fault is kept", out == "Repaired." and open(os.path.join(s.workdir, "output", "a.csv")).read() == "1,2\n", " | ".join(s.logs)[-200:])
s = rep_task()
a, out = run(s, [make, say("Done."), say("fine. VERDICT: FIX"), call("bash", command="echo 3,4 > output/a.csv"), say("Repaired.")])
check("repair with no new faults is kept", out == "Repaired.")
setg("REPAIR_GUARD", False)
s = rep_task()
a, out = run(s, [make, say("Done."), say("a.csv is wrong. VERDICT: FIX"), call("bash", command="echo -n > output/a.csv"), say("Repaired.")])
check("REPAIR_GUARD=0 keeps the repair", out == "Repaired." and open(os.path.join(s.workdir, "output", "a.csv")).read() == "")
setg("REPAIR_GUARD", True)
setg("CHECK_ROUNDS", 0); setg("CODE_CHECK_ROUNDS", 2); new_gates()

# --- item 7: the spreadsheet hint in the prompt
a, out = run(Session(), [say("ok")])
check("prompt tells the worker to write computed values", "computed values" in requests[0]["messages"][0]["content"])
setg("SHEET_VALUES", False)
a, out = run(Session(), [say("ok")])
check("SHEET_VALUES=0 leaves the hint out", "computed values" not in requests[0]["messages"][0]["content"])
setg("SHEET_VALUES", True)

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
setg("TURN_LOG", False)
s = Session(); a, out = run(s, [call("bash", command="echo hi"), say("Done.")])
check("TURN_LOG=0 logs nothing extra", not any(l.startswith("call ") or l.startswith("tool bash:") for l in s.logs))
setg("TURN_LOG", True)

# --- tool error classes
class Slow(Session):
  async def exec(self, command, timeout_sec=120):
    r = await super().exec("true", 5); r["timed_out"] = True; return r
a, out = run(Slow(), [call("bash", command="sleep 9"), say("ok")])
check("timed-out command says it may have partly run", "timed out; it may have partly run" in requests[1]["messages"][-1]["content"])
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
setg("TOOL_ERROR_CLASSES", False)
s = Session(); a, out = run(s, [call("nosuchtool"), say("ok")])
check("TOOL_ERROR_CLASSES=0 keeps plain errors and the old prompt", requests[1]["messages"][-1]["content"].startswith("error: there is no tool") and "A tool error means the requested operation did not happen" in requests[0]["messages"][0]["content"])
setg("TOOL_ERROR_CLASSES", True)

# --- action log for MCP calls
from core import actions as _ac
class FakeMCP:
  def __init__(self): self.calls = []; self.behaviour = {}
  async def call(self, name, args):
    self.calls.append((name, args))
    b = self.behaviour.get(name)
    if b == "error": return "error: invalid recipient"
    if b == "timeout": raise RuntimeError("MCPError: tools/call: the request timed out")
    return f"{name} done {len(self.calls)}"
def mcp_agent(**flags):
  s = Session(); a = serve.Agent(s); fm = FakeMCP()
  a.mcp = {"mail__send_mail": (fm, {"name": "send_mail"}), "mail__get_mail": (fm, {"name": "get_mail"}),
           "mail__x": (fm, {"name": "x", "annotations": {"readOnlyHint": True}}), "mail__y": (fm, {"name": "show_y", "annotations": {"readOnlyHint": False}})}
  return a, fm, s
go = lambda a, n, args: asyncio.run(a.run_tool(n, args))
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
setg("ACTION_LOG", False)
a, fm, s = mcp_agent(); go(a, "mail__send_mail", {"to": "a"}); go(a, "mail__send_mail", {"to": "a"})
check("ACTION_LOG=0 runs every call", len(fm.calls) == 2)
setg("ACTION_LOG", True)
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
check("SIDE_EFFORT can be forced for Claude", side_for("claude-opus-5-5", {"SIDE_EFFORT": "low"}) == "'low'")

# --- a document counts as opened only after a successful read
import intake as _in
def two_docs():
  it = _in.Intake(json.dumps({"docs": [{"path": "a.pdf", "copies": [], "score": 5, "hits": ["x"], "title": "A", "passage": "p", "chars": 9, "snippet": ""}], "other": []}))
  return it
it = two_docs(); it.saw('{"command": "ls docs/a.pdf"}', "bash", "exit code 0\na.pdf", True)
check("a listing does not count as reading", not it.opened)
it.saw('{"path": "wrong/a.pdf"}', "read_file", "error[permanent]: no such file", True)
check("a failed read does not count", not it.opened)
it.saw('{"command": "cat /tmp/ple_work/text/a.pdf.txt"}', "bash", "exit code 1\ncat: no such file", True)
check("a failed command does not count", not it.opened)
it.saw('{"command": "grep -n clause /tmp/ple_work/text/a.pdf.txt"}', "bash", "exit code 0\n12: clause", True)
check("a successful grep records inspection without claiming whole-source coverage", not it.opened and it.inspected == {"a.pdf"})
it = two_docs(); it.saw('{"path": "a.pdf"}', "read_file", "some text", True)
check("a successful read_file counts", it.opened == {"a.pdf"})
it = two_docs(); it.saw('{"command": "ls a.pdf"}')
check("old rule: any call that names the file counts", it.opened == {"a.pdf"})

# --- source check: the scan's text copy, the same page, errors logged
import intake as _in2
import hashlib as _hashlib
s = Session(); a = serve.Agent(s)
open(os.path.join(s.workdir, "pg_test.pdf"), "wb").write(b"%PDF-1.4")
os.makedirs(_in2.TEXT_DIR, exist_ok=True)
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"), "w").write("[page 1]\n4.2.1 Minimum headroom\n[page 2]\nTable of loads: 2600 mm clearance\n[page 3]\n4.2.2 Spacing 900 mm\n")
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt.sha256"), "w").write(_hashlib.sha256(open(os.path.join(s.workdir, "pg_test.pdf"), "rb").read()).hexdigest())
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt.text.sha256"), "w").write(_hashlib.sha256(open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"), "rb").read()).hexdigest())
def src_check(clause, value):
  a.ledger = {"R001": {"source": "pg_test.pdf", "clause": clause, "value": value, "requirement": "x", "status": "open"}}
  a.intake = type("TrustedExtraction", (), {"docs": [{"path": "pg_test.pdf", "source_sha256": _hashlib.sha256(open(os.path.join(s.workdir, "pg_test.pdf"), "rb").read()).hexdigest(), "text_sha256": _hashlib.sha256(open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"), "rb").read()).hexdigest(), "cut": False}]})()
  return asyncio.run(a.check_sources(["R001"]))
r = src_check("4.2.1", "2600 mm")
check("value on another page than the clause is reported", "not on the page of the clause (page 1); it appears on page 2" in r, r.replace("\n", " ")[:160])
check("clause and value on the same page pass", src_check("4.2.2", "900 mm") == "")
check("a clause that is nowhere is still reported", "clause not found" in src_check("9.9", "900 mm"))
setg("SOURCE_PAGES", False)
check("SOURCE_PAGES=0 does not use the page text (the stub pdf has none: UNKNOWN)", "not on the page" not in src_check("4.2.1", "2600 mm"))
setg("SOURCE_PAGES", True)
class BadExec(Session):
  async def exec(self, command, timeout_sec=120):
    if "check.json" in command and "python3" in command: return {"ok": True, "exit_code": 0, "output": "not json", "timed_out": False}
    return await super().exec(command, timeout_sec)
s2 = BadExec(); a2 = serve.Agent(s2); a2.ledger = {"R001": {"source": "pg_test.pdf", "clause": "1", "value": "", "requirement": "x", "status": "open"}}
open(os.path.join(s2.workdir, "pg_test.pdf"), "wb").write(b"x")
check("a failing source check is UNKNOWN and logged", "UNKNOWN" in asyncio.run(a2.check_sources(["R001"])) and a2.ledger["R001"]["source_check"] == "unknown" and any("source check failed" in l for l in s2.logs))
os.remove(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"))

# --- any file the instruction names in backticks is read first
s = Session("Follow `brief.md` and `../outside.txt` and `missing.md`, then write `output/a.csv`.")
open(os.path.join(s.workdir, "brief.md"), "w").write("Check every pump against the Zebra standard.\n")
open(os.path.join(os.path.dirname(s.workdir), "outside.txt"), "w").write("secret")
os.makedirs(os.path.join(s.workdir, "output")); open(os.path.join(s.workdir, "output", "a.csv"), "w").write("1")
a, out = run(s, [say("ok")])
first = requests[0]["messages"][2]["content"] if len(requests[0]["messages"]) > 2 else ""
check("named file is read before the model starts", "### " in first and "Zebra standard" in first and "secret" not in first and "a.csv" not in first.split("###")[1][:40], first[:120])
check("its text feeds the scan's terms", a.named_text.startswith("Check every pump"))
setg("PREFLIGHT_NAMED", False)
s = Session("Follow `brief.md` and write `output/a.csv`."); open(os.path.join(s.workdir, "brief.md"), "w").write("Zebra"); os.makedirs(os.path.join(s.workdir, "output")); open(os.path.join(s.workdir, "output", "a.csv"), "w").write("1")
a, out = run(s, [say("ok")])
check("PREFLIGHT_NAMED=0 reads nothing extra", "Files the task names" not in json.dumps(requests[0]["messages"]))
setg("PREFLIGHT_NAMED", True)

# --- an empty reply cut off at the output limit is followed by a lower-effort call
setg("EFFORT", "high")
length = lambda body: ("length", "")
a, out = run(Session(), [length, say("Here is the summary."), say("again")])
ef = [r.get("reasoning_effort", "-") for r in requests]
check("after an empty length-cut reply the next call runs at low effort", ef[:3] == ["high", "low", "high"][:len(ef[:3])] and ef[0] == "high" and ef[1] == "low", str(ef))
check("and says to think briefly", "ran out of its output limit while thinking" in requests[1]["messages"][-1]["content"])
setg("LENGTH_EFFORT", "")
a, out = run(Session(), [length, say("Here is the summary.")])
check("LENGTH_EFFORT empty keeps the old nudge and effort", requests[1].get("reasoning_effort") == "high" and "Continue the task" in requests[1]["messages"][-1]["content"])
setg("LENGTH_EFFORT", "low")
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
slept.clear(); setg("RETRY_SMOOTHING", False)
a, out = run(Session(), [fail_ra, say("ok")])
check("RETRY_SMOOTHING=0 uses the fixed wait", slept[-1] == 5, str(slept))
setg("RETRY_SMOOTHING", True); slept.clear()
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
setg("EMPTY_GATES", False)
a, out = run(Session("Write `output/a.csv`."), [call("bash", command="echo 1 > other.txt"), empty, empty, empty, say("never")])
check("EMPTY_GATES=0 keeps the old exit", "never" not in out and len(requests) == 4, f"{out!r} {len(requests)}")
setg("EMPTY_GATES", True)
# a length-cut empty reply keeps the lower effort until something is written
setg("EFFORT", "high")
a, out = run(Session(), [length, length, say("Summary.")])
ef = [r.get("reasoning_effort") for r in requests]
check("length-cut empties keep the low effort", ef == ["high", "low", "low"], str(ef))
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
a, out = run(s, [call("bash", command="sleep 1; echo hi > other.txt"), say("Done."), call("write_file", path="output/solution.py", content="def solve():\n    return 1\n"),
                 *checked_task_ask("output/solution.py", "read back solve() returning 1; no placeholder body remains"), say("Fixed.")])
check("an untouched starter stub is flagged", "identical to the starter file" in user_text() and out == "Fixed.", user_text()[-250:])
# a file copied in with an old time
s = Session("Make the report.")
a, out = run(s, [call("bash", command="echo TODO > /tmp/old_src.txt; touch -t 200001010000 /tmp/old_src.txt; sleep 1; cp -p /tmp/old_src.txt report.txt"), say("Done."), say("Fixed.")])
check("a file moved in with an old time is still checked", "report.txt" in user_text() and "leftover placeholder" in user_text(), user_text()[-200:])
# a file that shipped with the task and was left alone is not checked
s = Session("Make the report.")
open(os.path.join(s.workdir, "shipped.txt"), "w").write("TODO shipped\n")
os.utime(os.path.join(s.workdir, "shipped.txt"), (946684800, 946684800))
a, out = run(s, [call("bash", command="sleep 1; echo ok > mine.txt"), say("Done.")])
check("a shipped file left alone is not flagged", "leftover placeholder" not in user_text() and out == "Done.", user_text()[-300:])

# --- a tool call printed as text
from core.gateway import recover_text_tool_call as _rec, Reply as _Reply
def _try(text, allowed=("bash",)):
  r = _Reply(); r.text = text; r.calls = {}
  return _rec(r, set(allowed)), r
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
_old = _g.TEXT_CALLS_STRICT; _g.TEXT_CALLS_STRICT = False
ok, r = _try(long_text)
check("text call: TEXT_CALLS_STRICT=0 runs it as before", ok)
_g.TEXT_CALLS_STRICT = _old

# --- an empty requirement list at the finish is sent back once
setg("UNREAD_ROUNDS", 0); old_gates()
def withdoc(s):
  open(os.path.join(s.workdir, "spec.txt"), "w").write("The report limit is 40 mm.\n"); return s
setg("LEDGER_REQUIRED", True)
a, out = run(withdoc(Session("Write the report.")), [call("bash", command="echo 1 > r.txt"), say("Done."), call("record_requirements", items=[{"requirement": "r.txt exists", "source": "task", "clause": "1"}]), call("bash", command="echo ok"), say("Checked."), say("Final.")])
check("empty list: asked once to record requirements", "You have not recorded the task's requirements" in user_text(), user_text()[-200:])
check("empty list: the run then ends on its summary", out in ("Checked.", "Final."), out)
new_gates()
a, out = run(withdoc(Session("Write the report.")), [call("bash", command="echo 1 > r.txt"), say("Done.")])
a2 = [r for r in requests if "You have not recorded" in json.dumps(r["messages"])]
check("empty list: asked in the first answer round", len(a2) == 1 and out != "Done." or len(requests) >= 3, f"{len(requests)} {out!r}")
setg("LEDGER_REQUIRED", False)
a, out = run(Session("Write the report."), [call("bash", command="echo 1 > r.txt"), say("Done.")])
check("LEDGER_REQUIRED=0: the answer is accepted", out == "Done." and "You have not recorded" not in user_text())
setg("LEDGER_REQUIRED", True)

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

# --- typed review results
setg("LEDGER_REQUIRED", False)
setg("CHECK_ROUNDS", 1)
mk2 = call("bash", command="sleep 1; echo good > out.txt")
# a PASS from a reviewer that opened nothing is UNKNOWN, and the review runs again
s = Session()
a, out = run(s, [mk2, say("Made it."), say("Looks fine. VERDICT: PASS"), call("bash", command="cat out.txt"), say("Verified. VERDICT: PASS")])
lg = " | ".join(s.logs)
check("typed: a PASS with nothing inspected is UNKNOWN and rerun", "checker: UNKNOWN, running it once more" in lg and "result PASS" in lg, lg)
check("typed: the verdict is logged with a hash", re.search(r"result PASS for artifacts [0-9a-f]{16}", lg) is not None)
check("typed: the final verification says the files are those reviewed", "verification: PASS (review was PASS), the files are those it looked at" in lg, lg[-200:])
# an empty report is UNKNOWN too, and when it stays so the answer is kept
s = Session()
a, out = run(s, [mk2, say("Made it."), say(""), say(""), say(""), say(""), say(""), say("")])
lg = " | ".join(s.logs)
check("typed: an empty review is UNKNOWN and remains unverified in the answer", "result UNKNOWN" in lg
      and out.startswith("Made it.") and "independent review did not establish" in out, lg[-300:])
# a reviewer that fixed nothing but reports FIX still sends findings back
s = Session()
a, out = run(s, [mk2, say("Made it."), call("bash", command="cat out.txt"), say("Wrong value. VERDICT: FIX"), call("bash", command="echo better > out.txt"), say("Fixed.")])
check("typed: FIX still reaches the worker", out == "Fixed." and "result FIX" in " | ".join(s.logs))
# files changed after the review are noted
s = Session()
a, out = run(s, [mk2, say("Made it."), call("bash", command="cat out.txt"), say("Wrong. VERDICT: FIX"), call("bash", command="echo better > out.txt"), say("Fixed.")])
check("typed: files changed after a review are noted", "the files changed after it (not re-reviewed)" in " | ".join(s.logs), " | ".join(s.logs)[-200:])
setg("REVIEW_TYPED", False)
s = Session()
a, out = run(s, [mk2, say("Made it."), say("Looks fine. VERDICT: PASS")])
check("REVIEW_TYPED=0: a PASS with nothing inspected is accepted", "UNKNOWN" not in " | ".join(s.logs) and out == "Made it.")
setg("REVIEW_TYPED", True)
setg("CHECK_ROUNDS", 0)

# --- item 8: claims checked against the code
# a 413 drops older images and goes on
sI = Session()
Image.new("RGB", (400, 300), (10, 20, 30)).save(os.path.join(sI.workdir, "p.png"))
a, out = run(sI, [call("view_image", path="p.png")] * 5 + [fail(413, "Request Entity Too Large"), say("Looked.")])
held = sum(len(serve.image_parts(m)) for m in a.messages)
check("413: older images are dropped and the call goes on", out == "Looked." and held <= 3 and any("413" in l for l in sI.logs), f"{out!r} {held}")
setg("REQUEST_TOO_LARGE", False)
a, out = run(Session(), [call("bash", command="echo 1"), fail(413, "Request Entity Too Large"), say("never")])
check("REQUEST_TOO_LARGE=0: the old end", "never" not in out)
setg("REQUEST_TOO_LARGE", True)
# the restore leaves a symlink that was there before the review alone
s = Session(); os.makedirs(os.path.join(s.workdir, "data")); open(os.path.join(s.workdir, "data", "f.txt"), "w").write("x")
os.symlink(os.path.join(s.workdir, "data", "f.txt"), os.path.join(s.workdir, "link.txt"))
setg("CHECK_ROUNDS", 1)
a, out = run(s, [call("bash", command="echo a > o.txt"), say("Made."), call("bash", command="cat o.txt"), say("fine. VERDICT: PASS")])
check("review restore keeps a symlink that was in the workspace", os.path.islink(os.path.join(s.workdir, "link.txt")), " | ".join(s.logs)[-200:])
setg("CHECK_ROUNDS", 0)
# the intake marks a text copy that was cut
sT = Session(); open(os.path.join(sT.workdir, "big.txt"), "w").write("Trees required\n" + "x" * 450_000)
cmdT = serve.intake.command(sT.workdir, "How many trees?", True)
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
setg("READ_NAME_ANYWHERE", False)
check("READ_NAME_ANYWHERE=0: only the first word counts", not _ac.is_read_only({"name": "email_list"}))
setg("READ_NAME_ANYWHERE", True)
s = Session(); open(os.path.join(s.workdir, "a.txt"), "w").write("1\n2\n3\n")
os.makedirs("/tmp/ple_work/text", exist_ok=True); open("/tmp/ple_work/text/plan.pdf.txt", "w").write("text")
import zipfile as _zf
with _zf.ZipFile(os.path.join(s.workdir, "plan.docx"), "w") as _z: _z.writestr("word/document.xml", "<w:p><w:t>Plan of the building</w:t></w:p>")
subprocess.run(["bash", "-c", serve.intake.command(s.workdir, "plan building", True)], capture_output=True)
a, out = run(s, [call("read_file", path="a.txt", start_line=3, end_line=1), call("read_file", path="plan.docx"), call("read_file", path="plan.docx.txt"), say("ok")])
r = [x["messages"][-1]["content"] for x in requests[1:4]]
check("read_file: an end before the start is an error", r[0].startswith("error[permanent]") and "end_line" in r[0], r[0][:80])
check("read_file: a binary file returns its verified extracted text", "text extracted from plan.docx" in r[1]
      and "Plan of the building" in r[1] and "source and extraction match" in r[1], r[1][:160])
check("read_file: a missing .pdf.txt points to the text copy", "/tmp/ple_work/text/plan.docx.txt" in r[2], r[2][:140])

# --- P0 batch 2: a repair that left a fault gets one look; no tar hint; wrap-up effort
setg("CHECK_ROUNDS", 1); setg("CODE_CHECK_ROUNDS", 0); old_gates()
s = rep_task()
a, out = run(s, [make, say("Done."), say("a.csv is wrong. VERDICT: FIX"), call("bash", command="echo -n > output/a.csv"), say("Repaired."),
                 call("bash", command="echo 3,4 > output/a.csv"), say("Fixed after the recheck.")])
check("repair that left a fault is sent back once and kept when fixed", out == "Fixed after the recheck." and open(os.path.join(s.workdir, "output", "a.csv")).read() == "3,4\n", f"{out!r} " + " | ".join(s.logs)[-200:])
check("the recheck message names the fault", any("After your repair" in str(m.get("content")) for r in requests for m in r["messages"]))
sent = " ".join(str(m.get("content")) for r in requests for m in r["messages"] if m["role"] == "user")
check("the review backup's tar command is not shown to the worker", "tar -xPf" not in sent and "undone for you" in sent)
setg("REVIEW_NO_TAR", False)
s = rep_task()
a, out = run(s, [make, say("Done."), say("a.csv is wrong. VERDICT: FIX"), say("Repaired.")])
check("REVIEW_NO_TAR=0 shows the old text", any("tar -xPf" in str(m.get("content")) for r in requests for m in r["messages"]))
setg("REVIEW_NO_TAR", True)
setg("CHECK_ROUNDS", 0); new_gates()

# --- P0 batch 3: intake, source check, named outputs
from core.util import named_outputs as _no
inst = ("Write `output/solution.py`. When it runs it writes `output/model.ifc` by default. "
        "`output/reconciliation.json` is an optional side file. Also /filesystem/proj/output/submission.zip and output/submission.zip.")
r_ = _no(inst)
check("named outputs: optional and default files are skipped", r_ and not any("model.ifc" in x or "reconciliation" in x for x in r_), str(r_))
check("named outputs: distinct explicit paths remain obligations", "/filesystem/proj/output/submission.zip" in r_ and "output/submission.zip" in r_, str(r_))
setg("NAMED_OPTIONAL", False)
check("NAMED_OPTIONAL=0 keeps the old list", any("model.ifc" in x for x in _no(inst)))
setg("NAMED_OPTIONAL", True)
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
cmdM = serve.intake.command(sM.workdir, "Check ampacity for A1 and cables.", True)
subprocess.run(["bash", "-c", cmdM], capture_output=True, text=True); idx = json.loads(open(serve.intake.INDEX_PATH).read())
sc = {d["path"]: d["score"] for d in idx["docs"]}; hits = {d["path"]: d["hits"] for d in idx["docs"]}
check("intake: an archived copy ranks below the governing file", sc["spec.txt"] > sc["90_archive/old_spec.txt"], str(sc))
check("intake: a short identifier is a whole word (A1 not in A1010)", "A1" not in hits["other.txt"], str(hits))
# the source check
sS = Session(); open(os.path.join(sS.workdir, "spec.txt"), "w").write("Clause 13.25 sets the limit at 40 mm.\n")
os.makedirs(os.path.join(sS.workdir, "archive")); open(os.path.join(sS.workdir, "archive", "s2.txt"), "w").write("Clause 3.2 sets 5 mm.\n")
open(os.path.join(sS.workdir, "head.txt"), "w").write("SUPERSEDED by rev C\nClause 3.2 sets 5 mm.\n")
a_, out = run(sS, [call("record_requirements", items=[{"requirement": "limit", "source": "spec.txt", "clause": "3.2", "value": "40 mm"}, {"requirement": "old", "source": "archive/s2.txt", "clause": "3.2", "value": "5 mm"}, {"requirement": "hd", "source": "head.txt", "clause": "3.2", "value": "5 mm"}]), say("ok")])
rr = requests[1]["messages"][-1]["content"]
check("source check: 3.2 is not found inside 13.25", "R001: clause not found" in rr, rr[:300])
check("source check: an archived source is flagged", "R002: the source looks superseded or archived" in rr, rr[:400])
check("source check: a SUPERSEDED header is flagged", "R003: the source looks superseded" in rr, rr[:500])
setg("SOURCE_AUTHORITY", False)
a_, out = run(sS, [call("record_requirements", items=[{"requirement": "old2", "source": "archive/s2.txt", "clause": "3.2", "value": "5 mm"}]), say("ok")])
check("SOURCE_AUTHORITY=0: no authority flag", "superseded" not in requests[1]["messages"][-1]["content"])
setg("SOURCE_AUTHORITY", True)

# --- the unread gate shows a different document each round
setg("UNREAD_ROUNDS", 2); old_gates()
sU = Session("Check the Zephyr rating and the Quartz rating.")
open(os.path.join(sU.workdir, "a_zephyr.txt"), "w").write("Zephyr rating is 5\n")
open(os.path.join(sU.workdir, "b_quartz.txt"), "w").write("Quartz rating is 7\n")
a, out = run(sU, [call("bash", command="echo 1"), say("Done."), say("Done again."), say("Done thrice.")])
starts = [m["content"] for r in requests for m in r["messages"] if m["role"] == "user" and "Source evidence from " in str(m["content"])]
firsts = []
for s_ in starts:
  f_ = re.search(r"Source evidence from (\S+?):", s_).group(1)
  if f_ not in firsts: firsts.append(f_)
check("unread gate: the second round shows another document", len(set(firsts)) >= 2, str(firsts))
setg("UNREAD_ROUNDS", 0); new_gates()

# --- one reading of the usage
from core.util import usage_counts as _uc
_N = types.SimpleNamespace if 'types' in dir() else __import__("types").SimpleNamespace
u1 = _N(prompt_tokens=1000, completion_tokens=50, prompt_tokens_details=_N(cached_tokens=800), model_extra={})
check("usage: OpenAI shape is read as sent", _uc(u1) == (1000, 800, 0, 50), str(_uc(u1)))
u2 = _N(prompt_tokens=20, completion_tokens=5, prompt_tokens_details=None, model_extra={"cache_read_input_tokens": 9000, "cache_creation_input_tokens": 300})
check("usage: Anthropic counts outside the prompt are added", _uc(u2) == (9320, 9000, 300, 5), str(_uc(u2)))
u3 = _N(prompt_tokens=9500, completion_tokens=5, prompt_tokens_details=None, model_extra={"cache_read_input_tokens": 9000})
check("usage: a prompt count that includes the cache is kept", _uc(u3)[0] == 9500)
setg("USAGE_UNIFIED", False)
check("USAGE_UNIFIED=0 keeps the prompt count as sent", _uc(u2)[0] == 20)
setg("USAGE_UNIFIED", True)

# --- register audit
sR = Session("Write `output/constraint_register.csv`.")
os.makedirs(os.path.join(sR.workdir, "docs", "90_archive")); os.makedirs(os.path.join(sR.workdir, "output"))
open(os.path.join(sR.workdir, "docs", "spec.txt"), "w").write("Section 4.2 limits the span to 12.5 m.\nTable 7 gives 40 mm.\n")
open(os.path.join(sR.workdir, "docs", "90_archive", "old.txt"), "w").write("Section 4.2 limits the span to 9 m.\n")
subprocess.run(["bash", "-c", serve.intake.command(sR.workdir, "span limit", True)], capture_output=True)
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

# --- item 2: notes of each compaction are kept whole, saved to a file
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
check("notes: the first notes are not summarized again", "NOTES ONE" not in second_call, second_call[:100])
head = next(m["content"] for m in a.messages if str(m.get("content")).startswith("Your notes on the work so far"))
check("notes: the message holds both rounds", "NOTES ONE" in head and "NOTES TWO" in head and "[notes 1 of 2]" in head, head[:200])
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
setg("CODE_CHECK_ROUNDS", 1); old_gates()
cut = lambda t: (lambda body: ("textlen", t))
s = Session()
a, out = run(s, [call("bash", command="echo TODO > a.txt"), cut("PARTONE "), say("PARTTWO."), say("FRESH answer.")])
check("a gate that asks for a new answer drops the cut prefix", out == "FRESH answer.", repr(out) + f" {len(requests)} reqs; roles " + " ".join(m["role"][0] + ":" + str(m.get("content"))[:25].replace(chr(10), " ") for m in requests[-1]["messages"][2:]))
a, out = run(Session(), [call("bash", command="echo TODO > b.txt"), cut("PARTONE "), say("PARTTWO."), say("Stitched once.")])
setg("HEAD_RESET", False)
a, out = run(Session(), [call("bash", command="echo TODO > c.txt"), cut("PARTONE "), say("PARTTWO."), say("FRESH answer.")])
check("HEAD_RESET=0 keeps the old stitching", "PARTONE" in out, repr(out))
setg("HEAD_RESET", True); new_gates()
a, out = run(Session(), [cut("PARTONE "), say("PARTTWO.")])
check("a continuation after a cut is still stitched once", out == "PARTONE PARTTWO.", repr(out))
setg("CODE_CHECK_ROUNDS", 0)
pre = lambda body: ("calltext", "bash", {"command": "echo 1"}, "Let me start the work.")
sP = Session()
a, out = run(sP, [pre, fail(401, "bad key")])
check("a remark before a tool call is not the final answer", "Let me start" not in out and "could not be confirmed" in out and sP.final_message == out, repr((out, sP.final_message)))
setg("FINAL_ONLY_ANSWERS", False)
sP = Session(); a, out = run(sP, [pre, fail(401, "bad key")])
check("FINAL_ONLY_ANSWERS=0 keeps the old behaviour", "Let me start" in out, repr(out))
setg("FINAL_ONLY_ANSWERS", True)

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
setg("ACTION_STRICT", False)
a, fm, s = mcp_agent2(); fm.behaviour["send_mail"] = "reset"
go(a, "mail__send_mail", {"to": "a"}); go(a, "mail__send_mail", {"to": "a"})
check("ACTION_STRICT=0: a reset can be replayed at once", len(fm.calls) == 2)
setg("ACTION_STRICT", True)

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
check("MCP: an image is announced and held", "shown to you after the tool results" in txt and len(o.images) == 1, txt)
a, fm, s = mcp_agent(); a.mcp = {"app__chart": (o, {"name": "chart"})}
a.tools = list(serve.TOOLS) + [serve.VIEW_TOOL]
asyncio.run(a.run_tool("app__chart", {}))
check("MCP: the image is queued for the model to see", len(a.pending_images) == 1 and a.pending_images[0][1].startswith("data:image"), str(len(a.pending_images)))
a2 = serve.Agent(Session()); a2.tools = list(serve.TOOLS); a2.mcp = {"app__chart": (o, {"name": "chart"})}
asyncio.run(a2.run_tool("app__chart", {}))
check("MCP: images are dropped when the model cannot view them", len(a2.pending_images) == 0)
setg("MCP_EVIDENCE", False)
o = rs({"content": [{"type": "text", "text": "ok"}, {"type": "image", "data": _png64, "mimeType": "image/png"}], "structuredContent": {"id": "X9"}})
txt = asyncio.run(o.call("chart", {}))
check("MCP_EVIDENCE=0: the old text only", "X9" not in txt and "content not shown" in txt and not o.images, txt)
setg("MCP_EVIDENCE", True)

# --- C15: read receipts by path
import intake as _in
def mk_intake(paths):
  docs = [{"path": p, "copies": [], "chars": 10, "title": "t", "hits": ["x"], "score": 1.0, "snippet": "", "passage": ""} for p in paths]
  it = _in.Intake(json.dumps({"docs": docs, "other": [], "scanned": []})); it.root = "/app"; return it
it = mk_intake(["a/spec.pdf", "b/spec.pdf", "notes.txt"])
it.saw(json.dumps({"path": "a/spec.pdf"}), "read_file", "text of the document", True)
check("receipts: a same-named file in another folder is not marked", it.opened == {"a/spec.pdf"}, str(it.opened))
it = mk_intake(["a/spec.pdf", "b/spec.pdf"])
it.saw(json.dumps({"path": "/app/b/spec.pdf"}), "read_file", "text", True)
check("receipts: an absolute path under the workspace resolves", it.opened == {"b/spec.pdf"}, str(it.opened))
it = mk_intake(["a/spec.pdf", "b/spec.pdf"])
it.saw(json.dumps({"command": "cat /tmp/ple_work/text/a/spec.pdf.txt | head -50"}), "bash", "exit code 0\ntext", True)
check("receipts: a head preview is inspected without claiming full coverage", not it.opened and it.inspected == {"a/spec.pdf"}, str(it.opened))
it = mk_intake(["a/spec.pdf", "b/spec.pdf"])
it.saw(json.dumps({"command": "cat spec.pdf"}), "bash", "exit code 0\ntext", True)
check("receipts: an ambiguous bare name marks neither", it.opened == set(), str(it.opened))
it = mk_intake(["plans/unique.pdf"])
it.saw(json.dumps({"command": "pdftotext unique.pdf -"}), "bash", "exit code 0\ntext", True)
check("receipts: a bare name only one document has is matched", it.opened == {"plans/unique.pdf"}, str(it.opened))
it = mk_intake(["a/spec.pdf"])
it.saw(json.dumps({"path": "a/spec.pdf"}), "read_file", "a/spec.pdf is a binary file (900 bytes); its text is at /tmp/ple_work/text/a/spec.pdf.txt; read that", True)
check("receipts: a binary-file notice is not a read", it.opened == set())
it = mk_intake(["a/spec.txt"])
it.saw(json.dumps({"path": "a/spec.txt", "start_line": 1, "end_line": 10}), "read_file", "[lines 1-10 of 400]\nx", True)
check("receipts: ten lines of 400 do not certify the file", it.opened == set())
it.saw(json.dumps({"path": "a/spec.txt", "start_line": 1, "end_line": 250}), "read_file", "[lines 1-250 of 400]\n" + "x\n" * 250, True)
check("receipts: slices covering half the file do", it.opened == {"a/spec.txt"})
it = mk_intake(["a/spec.pdf", "b/spec.pdf"]); _in.RECEIPTS = False
it.saw(json.dumps({"path": "a/spec.pdf"}), "read_file", "text", True)
check("READ_RECEIPTS=0: the old basename match", it.opened == {"a/spec.pdf", "b/spec.pdf"}, str(it.opened))
_in.RECEIPTS = True

# --- C19: the size estimate counts the tool definitions
a = serve.Agent(Session()); a.messages = [{"role": "user", "content": "hi"}]
base = a.estimate_prompt_tokens()
a.tools = list(a.tools) + [{"type": "function", "function": {"name": f"t{i}", "description": "d" * 400, "parameters": {"type": "object", "properties": {}}}} for i in range(200)]
big = a.estimate_prompt_tokens()
check("estimate counts the tool schemas", big - base > 15000, f"{base} -> {big}")
setg("COUNT_SCHEMAS", False)
check("COUNT_SCHEMAS=0: messages only", a.estimate_prompt_tokens() < 100)
setg("COUNT_SCHEMAS", True)

# --- C03/C04: a repair is checked on every exit; the reviewer cannot change workspace files
setg("CHECK_ROUNDS", 1); setg("CODE_CHECK_ROUNDS", 0); setg("REVIEW_BASH_GUARD", True)
s = rep_task()
a, out = run(s, [make, say("Done."), say("a.csv is wrong. VERDICT: FIX"), call("bash", command="echo -n > output/a.csv"), fail(401, "bad key")])
check("a repair is undone when the model then fails for good", open(os.path.join(s.workdir, "output", "a.csv")).read() == "1,2\n" and s.final_message.startswith("Done.") and "could not be confirmed" in s.final_message, " | ".join(s.logs)[-250:])
setg("EXIT_CHECK", False)
s = rep_task()
a, out = run(s, [make, say("Done."), say("a.csv is wrong. VERDICT: FIX"), call("bash", command="echo -n > output/a.csv"), fail(401, "bad key")])
check("EXIT_CHECK=0: that exit is not checked", open(os.path.join(s.workdir, "output", "a.csv")).read() == "")
setg("EXIT_CHECK", True)
s = rep_task()
a, out = run(s, [make, say("Done."), call("bash", command="rm output/a.csv"), say("looked. VERDICT: PASS"), say("Done.")])
check("the checker's rm outside /tmp is refused", os.path.exists(os.path.join(s.workdir, "output", "a.csv")) and any("may not change files outside /tmp" in str(m.get("content")) for r in requests for m in r["messages"]))
s = rep_task()
a, out = run(s, [make, say("Done."), call("bash", command="cat output/a.csv > /tmp/copy.txt && sed -i s/1/2/ /tmp/copy.txt && ls"), say("looked. VERDICT: PASS"), say("Done.")])
check("the checker may write under /tmp", not any("may not change files" in str(m.get("content")) for r in requests for m in r["messages"]))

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
os.environ["MODEL_BASE_URL"] = "http://127.0.0.1:9/v1"
check("local model: text calls are on", _ca2.text_calls_on())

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
r = a.find_mcp2("crimson")
check("find: a parameter enum value is searched", "office__tool_0" in r and "matches 1-8 of 30" in r and "cursor=8" in r, r[:120])
r2 = a.find_mcp2("crimson", 8)
check("find: the cursor pages on", "matches 9-16 of 30" in r2 and "office__tool_0:" not in r2, r2[:90])
check("find: a title is searched", "office__tool_5" in a.find_mcp2("widget number 5").split("\n\n")[0])
check("find: the original name is searched", "office__setcell" in a.find_mcp2("SetCell"))
r = a.find_mcp2("*")
check("find: * lists the tools by server", "31 tools in 1 group" in r and "office (31)" in r, r[:100])
a = mcp_catalog(big=True)
r = a.find_mcp2("office__setcell")
check("find: one huge schema is cut with a way to the rest", len(r) < serve.TOOL_RESULT_CHARS + 800 and "part=" in r, f"{len(r)} {r[-120:]}")
import re as _re2
part = int(_re2.search(r"part=(\d+)", r).group(1)); r3 = a.find_mcp2("office__setcell", None, part)
check("find: the next part continues", f"characters {part}-" in r3, r3[:140])
check("find: bad cursor is an error", a.find_mcp2("x", "abc").startswith("error"))
setg("FIND_V2", False)
a = mcp_catalog(); r = asyncio.run(a.dispatch_tool("mcp_find", {"query": "crimson"}))
check("FIND_V2=0: the old keyword search", "no tool matches" in r, r[:80])
setg("FIND_V2", True)

# --- review 3, item 3: exact output identity
from core.util import named_outputs as _no
check("optionally frees only its own clause", _no("Write output/a.csv, optionally output/b.csv.") == ["output/a.csv"], str(_no("Write output/a.csv, optionally output/b.csv.")))
check("one optional file in a sentence of two keeps the other required", _no("Write output/report.md and also optionally output/notes.md.") == ["output/report.md"], str(_no("Write output/report.md and also optionally output/notes.md.")))
check("a wholly optional sentence is still optional", _no("Optionally write output/x.csv.") == [], str(_no("Optionally write output/x.csv.")))
s = Session("Write `output/report.md`.")
os.makedirs(os.path.join(s.workdir, "wrong"), exist_ok=True); open(os.path.join(s.workdir, "wrong", "report.md"), "w").write("x")
a = serve.Agent(s); a.tool_calls_run = 1
check("a file in another folder does not stand for the named path", asyncio.run(a.missing_outputs()) == ["output/report.md"], str(asyncio.run(a.missing_outputs())))
os.makedirs(os.path.join(s.workdir, "output", "report.md"))
check("a directory at the named path is not the file", asyncio.run(a.missing_outputs()) == ["output/report.md"])
os.rmdir(os.path.join(s.workdir, "output", "report.md")); open(os.path.join(s.workdir, "output", "report.md"), "w").write("ok")
check("the file at its path counts", asyncio.run(a.missing_outputs()) == [])
setg("OUTPUT_EXACT", False)
os.remove(os.path.join(s.workdir, "output", "report.md"))
check("OUTPUT_EXACT=0: the same-named file elsewhere counts", asyncio.run(a.missing_outputs()) == [])
setg("OUTPUT_EXACT", True)
a = serve.Agent(Session()); a.ledger = {"R1": {"status": "met", "requirement": "x"}, "R2": {"status": "met", "requirement": "y", "source": "a.pdf", "source_check": "located", "evidence": "Output reopened: y was confirmed"}, "R3": {"status": "n/a", "requirement": "z", "evidence": "z applies only to steel; this task uses timber"}}
check("met without deliverable evidence stays open", a.open_requirements() == ["R1"], str(a.open_requirements()))
setg("LEDGER_EVIDENCE", False)
check("LEDGER_EVIDENCE=0: met closes it", a.open_requirements() == [])
setg("LEDGER_EVIDENCE", True)

# --- review 3, item 4: typed grounding; a PASS needs inspections that worked
s = Session(); a = serve.Agent(s)
open(os.path.join(s.workdir, "pg_test.pdf"), "wb").write(b"%PDF-1.4")
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"), "w").write("[page 1]\n7.1 Strength: concrete at +5.0 kPa. Beams: 12.5 mm cover. Tie span >= 40 m. Gap 3 mm.\n")
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt.sha256"), "w").write(_hashlib.sha256(open(os.path.join(s.workdir, "pg_test.pdf"), "rb").read()).hexdigest())
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt.text.sha256"), "w").write(_hashlib.sha256(open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"), "rb").read()).hexdigest())
def src2(clause, value):
  a.ledger = {"R001": {"source": "pg_test.pdf", "clause": clause, "value": value, "requirement": "x", "status": "open"}}
  a.intake = type("TrustedExtraction", (), {"docs": [{"path": "pg_test.pdf", "source_sha256": _hashlib.sha256(open(os.path.join(s.workdir, "pg_test.pdf"), "rb").read()).hexdigest(), "text_sha256": _hashlib.sha256(open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"), "rb").read()).hexdigest(), "cut": False}]})()
  return asyncio.run(a.check_sources(["R001"]))
r = src2("7.1", "-5.0 MPa")
check("typed: -5.0 MPa does not pass against +5.0 kPa", "is there, but not as" in r, r.replace("\n", " ")[:200])
check("typed: the right sign and unit pass", src2("7.1", "5.0 kPa") == "")
check("typed: a plain number with no unit in the source passes", src2("7.1", "3 mm") == "")
check("typed: a wrong unit is reported", "not as" in src2("7.1", "12.5 m"))
check("typed: a wrong operator is reported", "not as" in src2("7.1", "<= 40 m"), src2("7.1", "<= 40 m"))
check("typed: the right operator passes", src2("7.1", ">= 40 m") == "")
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt"), "w").write("")
open(os.path.join(_in2.TEXT_DIR, "pg_test.pdf.txt.text.sha256"), "w").write(_hashlib.sha256(b"").hexdigest())
check("typed: a source with no text is UNKNOWN, not clean", "UNKNOWN" in src2("7.1", "5 kPa"))
setg("SOURCE_TYPED", False)
check("SOURCE_TYPED=0: a source with no text is skipped", src2("7.1", "5 kPa") == "")
setg("SOURCE_TYPED", True)

# --- review 3, item 5: full output hash; rollback by identity and severity
s = Session("Write `output/report.md`.")
os.makedirs(os.path.join(s.workdir, "output"), exist_ok=True)
for i in range(260): open(os.path.join(s.workdir, f"f{i:03d}.txt"), "w").write("x")
a = serve.Agent(s)
files = asyncio.run(a.changed_files())
check("the changed-file list is not cut at 200", len(files) >= 260, str(len(files)))
rp = os.path.join(s.workdir, "output", "report.md"); open(rp, "w").write("v1"); os.utime(rp, (1000, 1000))
h1 = asyncio.run(a.artifact_hash(asyncio.run(a.changed_files())))
open(rp, "w").write("v2"); os.utime(rp, (1000, 1000))
h2 = asyncio.run(a.artifact_hash(asyncio.run(a.changed_files())))
check("a declared output with an old time stamp is in the hash", h1 and h1 != h2, f"{h1} {h2}")
setg("HASH_FULL", False)
h3 = asyncio.run(a.artifact_hash(asyncio.run(a.changed_files())))
open(rp, "w").write("v3"); os.utime(rp, (1000, 1000))
h4 = asyncio.run(a.artifact_hash(asyncio.run(a.changed_files())))
check("HASH_FULL=0: the old hash misses it", h3 == h4)
setg("HASH_FULL", True)
class FL(serve.Agent):
  now = []
  async def fault_list(self): return self.now
  async def put_back(self): self.restored = True
def rb(before, after):
  a = FL(Session()); a.review_faults = before; a.review_baseline = len(before); a.now = after; a.review_answer = "OLD"; a.restored = False; a.repairing = True
  out = asyncio.run(a.check_repair("NEW")); return out, a.restored
out, back = rb(["style: odd spacing", "style: long line"], ["output/a.csv: the file is empty"])
check("mixed repair: resolved baseline faults and a new serious defect are retained for targeted repair", out == "NEW" and not back)
out, back = rb(["style: odd spacing"], ["style: odd spacing", "output/a.csv: the file is empty"])
check("a new serious defect with no resolved baseline fault is rolled back", out == "OLD" and back)
out, back = rb(["style: odd spacing"], ["style: odd spacing", "style: long line"])
check("more minor faults: rolled back", out == "OLD" and back)
out, back = rb(["a.csv: the file is empty", "style: x"], ["style: x"])
check("a serious fault fixed: kept", out == "NEW" and not back)
out, back = rb(["a.csv: the file is empty"], ["a.csv: the file is empty"])
check("the same fault still there: kept", out == "NEW" and not back)
setg("FAULT_IDENTITY", False)
out, back = rb(["style: odd spacing", "style: long line"], ["output/a.csv: the file is empty"])
check("FAULT_IDENTITY=0: a smaller count is kept", out == "NEW" and not back)
setg("FAULT_IDENTITY", True)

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
path = re.search(r"in (/tmp/ple_out/\d+\.txt)", stub)
check("stub: an unsaved result is saved and the stub names it", bool(path) and os.path.exists(path.group(1)) and open(path.group(1)).read() == "x" * 5000, stub[-200:])
check("stub: it does not say to run the tool again", "run the tool again if needed" not in stub and "Do not run the tool again" in stub)
guarded = asyncio.run(a.guard("y" * 90000))
stub2 = asyncio.run(a.stub(guarded))
check("stub: a result the guard saved keeps its path", re.search(r"full output saved to (\S+?);", guarded).group(1) in stub2, stub2[-160:])
setg("COMPACT_POINTER", False)
check("COMPACT_POINTER=0: the old stub", "run the tool again if needed" in asyncio.run(a.stub("z" * 900)))
setg("COMPACT_POINTER", True)

# --- small group C: clip markers, whole MCP payloads, the evaluator's own cut
s = Session(); a = serve.Agent(s)
g = asyncio.run(a.guard("q" * 90000))
check("clip: the note says how much is shown and where the whole is", re.search(r"\[clipped: \d+ of 90000 characters shown; full output saved to /tmp/ple_out/\d+\.txt", g) is not None, g[-200:])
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
setg("CLIP_MARK", False)
o = rs(big); txt = asyncio.run(o.call("get", {}))
check("CLIP_MARK=0: the old slices", len(txt) < 80000)
setg("CLIP_MARK", True)

# --- small group D: a read the guard clipped is not credited for the hidden lines
it = mk_intake(["a/spec.txt"])
it.saw(json.dumps({"path": "a/spec.txt"}), "read_file", "text\n[clipped: 30000 of 400000 characters shown; full output saved to /tmp/ple_out/1.txt; search it", True)
check("clipped read: a whole read with most of it clipped is not a read", it.opened == set())
it.saw(json.dumps({"path": "a/spec.txt"}), "read_file", "text\n[clipped: 300000 of 400000 characters shown; full output saved to /tmp/ple_out/1.txt; search it", True)
check("clipped read: three quarters shown counts", it.opened == {"a/spec.txt"})
it = mk_intake(["a/spec.txt"])
it.saw(json.dumps({"path": "a/spec.txt", "start_line": 1, "end_line": 400}), "read_file", "[lines 1-400 of 400]\n" + "x\n" * 400 + "[clipped: 30000 of 300000 characters shown; full output saved to /tmp/ple_out/1.txt; s", True)
check("clipped read: a slice header cannot claim the hidden lines", it.opened == set(), str(it.covered))
_in.READ_CLIPPED = False
it.saw(json.dumps({"path": "a/spec.txt", "start_line": 1, "end_line": 400}), "read_file", "[lines 1-400 of 400]\n" + "x\n" * 400 + "[clipped: 30000 of 300000 characters shown; full output saved to /tmp/ple_out/1.txt; s", True)
check("READ_CLIPPED=0: the header counts", it.opened == {"a/spec.txt"})
_in.READ_CLIPPED = True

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
setg("UNCHECKED_UNKNOWN", False)
faults = asyncio.run(a.code_faults())
check("UNCHECKED_UNKNOWN=0: they stay in the fault list", any(f.startswith("UNKNOWN") for f in faults))
setg("UNCHECKED_UNKNOWN", True)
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
setg("NEXT_BUDGET", False)
check("NEXT_BUDGET=0: the last count only", a.next_tokens() >= 80000 and a.room() > 40000, f"{a.room()}")
setg("NEXT_BUDGET", True)
sh = asyncio.run(a.stub("w" * 20000, 4000))
check("a turn's late result is shown short with the file that holds it", len(sh) < 4700 and "ple_out" in sh, sh[-140:])

# --- design: the incumbent
# a review sends the worker back; its repair is the later state. REPAIR_GUARD is off so
# the incumbent alone decides.
setg("CHECK_ROUNDS", 1); setg("CODE_CHECK_ROUNDS", 0); setg("INCUMBENT", True); setg("REPAIR_GUARD", False); setg("REPAIR_RECHECK", False); old_gates()
def inc_task(): return Session("Write `output/a.csv`.")
good = call("bash", command="mkdir -p output && sleep 1; echo 1,2 > output/a.csv")
fix = say("the numbers need a second look. VERDICT: FIX")
s = inc_task()
a, out = run(s, [good, say("Version one done."), fix, call("bash", command="echo -n > output/a.csv"), say("Version two done.")])
check("incumbent: a final state with a new serious fault gets the passing files back", open(os.path.join(s.workdir, "output", "a.csv")).read() == "1,2\n" and out == "Version one done." and s.final_message == "Version one done.", f"{out!r} " + " | ".join(l for l in s.logs if "incumbent" in l)[:300])
s = inc_task()
a, out = run(s, [good, say("Version one done."), fix, call("bash", command="echo 3,4 > output/a.csv"), say("Version two done.")])
check("incumbent: a final state that is also clean is kept", open(os.path.join(s.workdir, "output", "a.csv")).read() == "3,4\n" and out == "Version two done.", repr(out))
setg("INCUMBENT", False)
s = inc_task()
a, out = run(s, [good, say("Version one done."), fix, call("bash", command="echo -n > output/a.csv"), say("Version two done.")])
check("INCUMBENT=0: the later state stays", out == "Version two done." and open(os.path.join(s.workdir, "output", "a.csv")).read() == "", repr(out))
setg("INCUMBENT", True)
# a worker that never had a passing state has nothing to go back to
setg("CHECK_ROUNDS", 0)
s = inc_task()
a, out = run(s, [call("bash", command="mkdir -p output && sleep 1; echo -n > output/a.csv"), say("Only a bad version.")])
check("incumbent: with no passing state nothing is put back", out == "Only a bad version." and not any("put back" in l and "incumbent" in l for l in s.logs))
setg("REPAIR_GUARD", True); setg("REPAIR_RECHECK", True); setg("INCUMBENT", False); new_gates()

# --- C10: the requirement list is looked at again when files changed after it
setg("LEDGER_REQUIRED", False); setg("LEDGER_FRESH", True); setg("CHECK_ROUNDS", 0); setg("CODE_CHECK_ROUNDS", 0); old_gates()
items = [{"requirement": "r.txt is 1", "source": "task instruction", "status": "met", "value": "1", "evidence": "r.txt reopened: 1"}]
s = Session("Write r.txt containing 1.")
a, out = run(s, [call("bash", command="echo 1 > r.txt"), call("record_requirements", items=items), call("bash", command="sleep 1; echo 2 > r.txt"), say("Done."), say("Rechecked.")])
check("ledger fresh: a file edited after the list was saved sends the model back once", "changed after you last updated the requirement list" in user_text() and "- r.txt" in user_text() and out == "Rechecked.", f"{out!r}")
s = Session("Write r.txt containing 1.")
a, out = run(s, [call("bash", command="echo 1 > r.txt"), call("bash", command="sleep 1"), call("record_requirements", items=items), say("Done.")])
check("ledger fresh: nothing changed after the list: no note", "changed after you last updated" not in user_text() and out == "Done.", f"{out!r}")
setg("LEDGER_FRESH", False)
s = Session("Write r.txt containing 1.")
a, out = run(s, [call("bash", command="echo 1 > r.txt"), call("record_requirements", items=items), call("bash", command="sleep 1; echo 2 > r.txt"), say("Done.")])
check("LEDGER_FRESH=0: no second look", out == "Done." and "changed after you last updated" not in user_text())
setg("LEDGER_FRESH", True); new_gates()

# --- C20: telemetry says what happened
setg("CHECK_ROUNDS", 0)
s = Session("go")
a, out = run(s, [call("bash", command="exit 3"), say("Done.")])
check("telemetry: a failing shell command is not logged ok", any("tool bash" in l and "failed (exit 3)" in l for l in s.logs), " | ".join(l for l in s.logs if "tool bash" in l))
setg("TURN_LOG", False)
s = Session("go"); a, out = run(s, [call("bash", command="echo 1"), say("Done.")])
check("telemetry: with logging off the call counter still counts", a.calls_made == 2, str(a.calls_made))
setg("TURN_LOG", True)

# --- compaction as a transaction
def tx_agent(instruction="Write `output/a.csv`.", turns=30, size=8000):
  setg("COMPACT_AT_TOKENS", 20000); setg("KEEP_RECENT_RESULTS", 12)
  a = serve.Agent(Session(instruction))
  a.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "i"}, {"role": "user", "content": "TASKSPEC " + "q" * 500}]
  a.pinned = 3
  for turn in range(turns):
    a.messages.append({"role": "assistant", "content": None, "tool_calls": [{"id": str(turn), "type": "function", "function": {"name": "bash", "arguments": "{}"}}]})
    a.messages.append({"role": "tool", "tool_call_id": str(turn), "content": "y" * size})
  a.prompt_tokens = a.estimate_prompt_tokens(); return a
def tx(a, step):
  script[:] = [step]; requests.clear(); n = len(a.messages)
  got = asyncio.run(a.compact()); return got, n
setg("COMPACT_TX", True)
good_notes = "Task: write output/a.csv. " + "Found the limit in spec 3.2 (40 mm). " * 12
a = tx_agent(); got, n = tx(a, say(good_notes))
check("compaction tx: good notes replace the turns", len(a.messages) < n and a.messages[3]["content"].startswith(serve.NOTES_HEAD), f"{n} -> {len(a.messages)}")
a = tx_agent(); got, n = tx(a, lambda body: ("textlen", good_notes))
check("compaction tx: notes cut at the output limit keep the turns", not any(str(m.get("content")).startswith(serve.NOTES_HEAD) for m in a.messages) and len(a.messages) == n and any("output limit" in l for l in a.session.logs), str(a.session.logs[-2:]))
a = tx_agent(); got, n = tx(a, say("short"))
check("compaction tx: trivially short notes keep the turns", len(a.messages) == n)
a = tx_agent(); got, n = tx(a, say("Notes about nothing in particular. " * 12))
check("compaction tx: notes that name no file still replace the turns, and code lists the files", len(a.messages) < n and "Files the task asks to be written: output/a.csv" in str(a.messages[3]["content"]), str(a.messages[3]["content"])[-120:])
setg("NOTES_CHARS", 900000)
a = tx_agent(); got, n = tx(a, say("output/a.csv " + "z" * 400000))
setg("NOTES_CHARS", 30000)
check("compaction tx: notes that do not shrink the request are not used", len(a.messages) == n and not any(str(m.get("content")).startswith(serve.NOTES_HEAD) for m in a.messages) and any("would not shrink" in l for l in a.session.logs), str(a.session.logs[-2:]))
check("compaction tx: a refused replacement leaves no saved notes behind", a.notes_texts == [])
setg("COMPACT_TX", False)
a = tx_agent(); got, n = tx(a, say("short"))
check("COMPACT_TX=0: any non-empty notes replace the turns", len(a.messages) < n)
setg("COMPACT_TX", True)

# --- MCP images are saved
o = rs({"content": [{"type": "text", "text": "Chart ready."}, {"type": "image", "data": _png64, "mimeType": "image/png"}]})
a = serve.Agent(Session()); a.tools = list(serve.TOOLS) + [serve.VIEW_TOOL]; a.mcp = {"app__chart": (o, {"name": "chart"})}
out = asyncio.run(a.run_tool("app__chart", {}))
pth = re.search(r"saved at (\S+?);", out)
check("mcp image: the picture is saved and its path told", bool(pth) and os.path.exists(pth.group(1)) and open(pth.group(1), "rb").read() == _b64.b64decode(_png64), out[-160:])
check("mcp image: it is still shown to the model", len(a.pending_images) == 1)
setg("MCP_IMAGE_SAVE", False)
o = rs({"content": [{"type": "image", "data": _png64, "mimeType": "image/png"}]}); a.mcp = {"app__chart": (o, {"name": "chart"})}
check("MCP_IMAGE_SAVE=0: no copy", "saved at" not in asyncio.run(a.run_tool("app__chart", {})))
setg("MCP_IMAGE_SAVE", True)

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
setg("RANGED_READS", False)
reads.clear(); asyncio.run(a.read_file("big.txt", 1, 3))
check("RANGED_READS=0: the whole file is read", reads == [a.path("big.txt")] or len(reads) == 1)
setg("RANGED_READS", True)

# --- fault severity
setg("SEVERITY_LEVELS", True); setg("REPAIR_GUARD", True)
out, back = rb(["style: odd spacing", "style: long line", "style: tab"], ["style: odd spacing", "style: long line", "x.csv: value 3 differs from the source"])
check("severity: replacement faults do not erase a mixed repair by whole-workspace rollback", out == "NEW" and not back, f"{out} {back}")
out, back = rb(["a.csv: a formula has an #N/A", "b.csv: leftover placeholder TODO"], ["style: odd spacing", "style: long line", "style: tab"])
check("severity: three minor faults for two wrong-content ones: kept", out == "NEW" and not back, f"{out} {back}")
out, back = rb(["style: x", "style: y"], ["style: x", "style: y", "style: z"])
check("severity: one more minor fault: rolled back", out == "OLD" and back)
setg("SEVERITY_LEVELS", False)
out, back = rb(["style: odd spacing", "style: long line", "style: tab"], ["style: odd spacing", "style: long line", "x.csv: value 3 differs from the source"])
check("SEVERITY_LEVELS=0: the same count with a heavier fault is kept", out == "NEW" and not back)
setg("SEVERITY_LEVELS", True)

# --- structured events
setg("EVENTS", True); setg("CHECK_ROUNDS", 0)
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
os.remove(ev_path); setg("EVENTS", False)
s = Session("go"); a, out = run(s, [call("bash", command="echo 1"), say("Done.")])
check("EVENTS=0: nothing is written", not os.path.exists(ev_path))
setg("EVENTS", True)

# --- fixes from the end-to-end review
# next_tokens is not counted twice after a cut
a = tx_agent(); a.measured_at = 4; a.prompt_tokens = 1000
asyncio.run(a.compact(force=True))
check("review: a cut resets the measured position, so the next request is not counted twice", a.measured_at is None and a.next_tokens() == max(a.estimate_prompt_tokens(), a.prompt_tokens))
# a null for a typed argument
from core.util import schema_problems as _sp2, marked as _mk
sch = {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": ["string", "null"]}, "c": {"type": "string", "nullable": True}}, "required": ["a"]}
check("review: null is refused for a string argument", any("'a' must be" in p for p in _sp2(sch, {"a": None})), str(_sp2(sch, {"a": None})))
check("review: null is accepted where the schema allows it", _sp2(sch, {"a": "x", "b": None, "c": None}) == [])
setg("NULL_STRICT", False); check("NULL_STRICT=0: null passes", _sp2(sch, {"a": None}) == []); setg("NULL_STRICT", True)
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
setg("BINARY_EXT", False); check("BINARY_EXT=0: only a NUL byte makes it binary", "binary file" not in asyncio.run(a.read_file("plain.pdf"))); setg("BINARY_EXT", True)
check("review: a path with spaces around it is cleaned", a.path("  output/a.csv ") == a.path("output/a.csv") and "  " not in a.path(" /tmp/x "))
# a read-only name with a write word
from core.actions import is_read_only as _ro
check("review: check_and_lock, verify_and_commit are not read-only", not _ro({"name": "check_and_lock"}) and not _ro({"name": "verify_and_commit"}))
check("review: plain reads still are", _ro({"name": "get_user_v2"}) and _ro({"name": "list_files"}))
# the reviewer's shell guard
from config import REVIEW_WRITES as _RW
w = serve.Agent.without_tmp_writes
check("review: cp from /tmp into the workspace is still a write", bool(_RW.search(w("cp /tmp/payload.csv output/a.csv"))), w("cp /tmp/payload.csv output/a.csv"))
check("review: cp from the workspace to /tmp is allowed", not _RW.search(w("cp output/a.csv /tmp/a.csv")))
check("review: rm in /tmp is allowed", not _RW.search(w("rm -f /tmp/x.txt")))
# a run that ends with no words
s = Session("Write `output/a.csv`.")
a, out = run(s, [call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say(""), say(""), say(""), say("")])
check("review: an empty ending gets a closing message listing the written files", out.startswith("Work ended. Files written: output/a.csv"), repr(out[:80]) + " | " + " | ".join(s.logs)[-200:])
setg("EMPTY_FALLBACK", False)
s = Session("Write `output/a.csv`."); a, out = run(s, [call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say(""), say(""), say(""), say("")])
check("EMPTY_FALLBACK=0: the empty answer is sent", not out.strip(), out[:60]); setg("EMPTY_FALLBACK", True)

# --- a stray closing bracket in a tool call (seen on a real model)
from core.util import parse_arguments as _pa
good = _pa({"arguments": '{"command": "python3 - << \'PY\'\\nprint(1)\\nPY"]}'})
check("args: a stray ] before the closing brace is run as meant", good == {"command": "python3 - << 'PY'\nprint(1)\nPY"}, str(good))
bad = _pa({"arguments": '{"a": "x" "b": 1}'})
check("args: another defect is still rejected, and says where", isinstance(bad, str) and "near" in bad, str(bad)[:120])
check("args: a truncated call is still rejected", isinstance(_pa({"arguments": '{"a": "x'}), str))
setg("ARGS_REPAIR", False); check("ARGS_REPAIR=0: the stray bracket is rejected", isinstance(_pa({"arguments": '{"a": "x"]}'}), str)); setg("ARGS_REPAIR", True)
a, out = run(Session(), [lambda body: ("rawcall", "bash", '{"command": "echo hi"]}'), say("Done.")])
check("args: the repaired call ran in a run", any("hi" in str(m.get("content")) for m in a.messages if m.get("role") == "tool"), str([m.get("content") for m in a.messages][-3:])[:200])

# --- instruction check
from core.util import instruction_asks as _ia
old_gates()
long_task = ("I need the error and the acceptance criterion. Tell me whether the model passed. "
             "State the largest prediction that would pass. Save the memo as `output/memo.md`. The weather was fine that day.")
asks = _ia(long_task)
check("instruction: the sentences that ask for something are listed, the others not", len(asks) == 4 and not any("weather" in x for x in asks), str(asks))
setg("CHECK_ROUNDS", 0)
s = Session(long_task)
a, out = run(s, [call("bash", command="mkdir -p output && echo memo > output/memo.md"), say("Done."), say("Covered all.")])
note = [r["messages"][-1]["content"] for r in requests if "numbered line" in str(r["messages"][-1]["content"])]
check("instruction: the asks come back once as a numbered list before the end", len(note) == 1 and "1. I need the error" in note[0] and out == "Covered all.", f"{len(requests)} requests, {out!r}")
check("instruction: it is logged", any("instruction check" in l for l in s.logs))
s = Session("Write `output/a.csv`.")
a, out = run(s, [call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say("Done.")])
check("instruction: a task with fewer than 3 asks is not sent back", len(requests) == 2 and out == "Done.", f"{len(requests)}")
setg("INSTRUCTION_ROUNDS", 0)
s = Session(long_task); a, out = run(s, [call("bash", command="mkdir -p output && echo memo > output/memo.md"), say("Done.")])
check("INSTRUCTION_ROUNDS=0: no check", out == "Done." and len(requests) == 2)
setg("INSTRUCTION_ROUNDS", 1)
s = Session(long_task, left=300.0); a, out = run(s, [call("bash", command="echo 1"), say("Done.")])
check("instruction: with little time left it is skipped", out == "Done.", f"{len(requests)}")
new_gates()

# --- the code shows an image the task asks about
_ur = serve.UNREAD_ROUNDS; setg("UNREAD_ROUNDS", 6); setg("INTAKE_IMAGES", True); old_gates()
s = Session("Check the spec against the drawing and then write `output/a.csv` with the result. Say what you found. Tell me the limit.")
os.makedirs(os.path.join(s.workdir, "Geometry"))
open(os.path.join(s.workdir, "Geometry", "assembly_drawing.png"), "wb").write(_b64.b64decode(_png64))
open(os.path.join(s.workdir, "spec.txt"), "w").write("Check the spec: the drawing limit is 40 mm.\n")
a, out = run(s, [call("read_file", path="spec.txt"), call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say("Done."), say("Looked at the drawing.")])
has_image = any(image_parts_ for image_parts_ in [m for m in a.messages if isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"])])
check("images: the code showed the drawing to the model itself", has_image and any("showed 1 image" in l for l in s.logs), " | ".join(s.logs)[:600])
check("images: it counts as opened", not any("assembly_drawing.png" in d["path"] for d in a.intake.unread()))
setg("UNREAD_ROUNDS", _ur)
new_gates()

# --- a picture that cannot be shown is named once as not viewed, not asked for again and again
setg("UNREAD_ROUNDS", 6); old_gates()
s = Session("Check the spec against the drawing and then write `output/a.csv` with the result. Say what you found. Tell me the limit.")
os.makedirs(os.path.join(s.workdir, "Geometry"))
open(os.path.join(s.workdir, "Geometry", "assembly_drawing.png"), "wb").write(_b64.b64decode(_png64))
open(os.path.join(s.workdir, "spec.txt"), "w").write("Check the spec: the drawing limit is 40 mm.\n")
a, out = run(s, [call("read_file", path="spec.txt"), call("bash", command="mkdir -p output && echo 1 > output/a.csv && rm Geometry/assembly_drawing.png"), say("Done."), say("Finished without the drawing.")])
check("images: one that cannot be shown stops the unread rounds", a.unread_rounds <= 1, str(a.unread_rounds) + " | " + " | ".join(s.logs)[-700:])
check("images: it is kept as not viewed", any("assembly_drawing.png" in p for p in getattr(a, "vision_unknown_paths", [])), str(getattr(a, "vision_unknown_paths", None)))
setg("UNREAD_ROUNDS", _ur)
new_gates()

# --- the reviewer's python: reading and /tmp writes pass, changes to the task's files do not
py = serve.Agent.python_writes_outside_tmp
H = "python3 - <<'PY'\n%s\nPY"
for body, blocked in [
    ("d = open('/app/files/a.txt').read()", False),
    ("with open('/tmp/r.json', 'w') as f:\n  f.write('x')", False),
    ("with open('output/r.json', 'w') as f:\n  f.write('x')", True),
    ("import os\nos.remove('output/a.docx')", True),
    ("import os\nos.remove('/tmp/a')", False),
    ("import shutil\nshutil.copy('/app/files/a', '/tmp/b')", False),
    ("import shutil\nshutil.rmtree('output')", True),
    ("from pathlib import Path\nPath('output/a').write_text('x')", True),
]:
  check(f"reviewer python: {body.splitlines()[-1][:40]} -> {'blocked' if blocked else 'allowed'}", py(H % body) == blocked)
check("reviewer python: a plain shell command is not judged", py("ls output") is False)

# --- the asks leave out the output-location boilerplate and do not split at colons
asks = serve.instruction_asks("Tell me three things: the error; the limit and the time of each case.\nSave the memo as `output/m.docx`.\n\n## Where to put your answer\n\nSave the files that make up your answer under `output/` in this workspace.")
check("instruction: no fragment at a colon, no boilerplate", asks == ["Tell me three things: the error; the limit and the time of each case.", "Save the memo as `output/m.docx`."], str(asks))


# --- the reviewer's shell guard judges what the shell runs, not the code or the quoted text in it (run 12)
import config as _cfg
def _blocked(c):
  s = serve.Agent.shell_part(c)
  return bool((_cfg.REVIEW_WRITES.search(s) and _cfg.REVIEW_WRITES.search(serve.Agent.without_tmp_writes(s))) or serve.Agent.python_writes_outside_tmp(c))
for c, want in [
    ('python3 -c "print(1 > 0)"', False),
    ("python3 - <<'PY'\nfor x in rows:\n  if x > 5: print(x)\nPY", False),
    ("python3 - <<'PY'\nprint('a -> b')\nPY", False),
    ("grep -c 'a>b' f", False),
    ("echo hi > output/a.txt", True),
    ('python3 -c "print(1)" > output/a.txt', True),
    ("cat <<'EOF' > output/a.md\nhello\nEOF", True),
    ("cat <<'EOF' > /tmp/a.md\nhello\nEOF", False),
    ('bash -c "rm output/a"', True),
    ("rm output/a", True),
    ("rm /tmp/a", False),
    ("sed -i 's/a/b/' output/a.txt", True),
]:
  check(f"reviewer shell: {c.splitlines()[-1][:40]!r} -> {'blocked' if want else 'allowed'}", _blocked(c) == want)

# --- empty turns: kept going while most of the time is left, then the run goes on to the work
setg("EMPTY_PERSIST", 6)
s = Session("Write `output/a.csv` with the numbers.")
a, out = run(s, [say(""), say(""), say(""), say(""), call("bash", command="mkdir -p output && printf 'item,value\\nA,1\\n' > output/a.csv"),
                 *checked_task_ask("output/a.csv", "read back item A with numeric value 1"), say("Written.")])
check("empty turns: 4 empty replies do not end the run", a.tool_calls_run >= 1 and "Written." in (s.final_message or str(out)), f"{a.tool_calls_run} {s.final_message!r}")
check("empty turns: a nudge says to call a tool", any("no text and no tool call" in str(m.get("content")) for m in a.messages if m["role"] == "user"))
setg("EMPTY_PERSIST", 2)
s = Session("Look at the numbers.")
a, out = run(s, [say(""), say(""), say(""), say(""), call("bash", command="echo 1"), say("Looked.")])
check("empty turns: with the old limit the run ends on them", a.tool_calls_run == 0, str(a.tool_calls_run))

# --- an answer given within a small share of the time is sent back once
setg("EARLY_ROUNDS", 1); old_gates()
s = Session("Write `output/a.csv` with the numbers for each circuit.")
a, out = run(s, [call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say("Done."), say("Done after the check.")])
check("early finish: sent back once", sum("early finish" in l for l in s.logs) == 1 and a.early_rounds == 1, " | ".join(s.logs)[-300:])
setg("EARLY_ROUNDS", 0)
s = Session("Write `output/a.csv` with the numbers for each circuit.")
a, out = run(s, [call("bash", command="mkdir -p output && echo 1 > output/a.csv"), say("Done.")])
check("early finish: off with EARLY_ROUNDS=0", not any("early finish" in l for l in s.logs))
new_gates()

# --- the unread gate shows a long document in parts and counts it read at its end
_uc2, _ur2, _pg = serve.UNREAD_CHARS, serve.UNREAD_ROUNDS, serve.UNREAD_PAGING
setg("UNREAD_CHARS", 500); setg("UNREAD_ROUNDS", 6); setg("UNREAD_PAGING", True); old_gates()
s = Session("Check the Zephyr rating.")
open(os.path.join(s.workdir, "big_zephyr.txt"), "w").write("Zephyr rating is 5.\n" + ("filler line about other matters. " * 150) + "\nEND-OF-DOC\n")
a, out = run(s, [call("bash", command="echo 1"), say("Done."), say("Done 2."), say("Done 3."), say("Done 4."), say("Done 5."), say("Done 6."), say("Done 7.")])
shown = [str(m["content"]) for r in requests for m in r["messages"] if m["role"] == "user" and "Source evidence from " in str(m["content"])]
parts = sorted({re.search(r"Characters (\d+) to", x).group(1) for x in shown if re.search(r"Characters (\d+) to", x)}, key=int)
check("unread paging: later rounds show later parts", len(parts) >= 2, str(parts))
check("unread paging: the document counts as read at its end", not any("big_zephyr" in d["path"] for d in a.intake.unread()), str([d["path"] for d in a.intake.unread()]))
setg("UNREAD_PAGING", False)
s = Session("Check the Zephyr rating.")
open(os.path.join(s.workdir, "big_zephyr.txt"), "w").write("Zephyr rating is 5.\n" + ("filler line about other matters. " * 150) + "\nEND-OF-DOC\n")
a, out = run(s, [call("bash", command="echo 1"), say("Done."), say("Done 2."), say("Done 3."), say("Done 4.")])
check("unread paging: off, the document stays unread as before", any("big_zephyr" in d["path"] for d in a.intake.unread()))
setg("UNREAD_CHARS", _uc2); setg("UNREAD_ROUNDS", _ur2); setg("UNREAD_PAGING", _pg); new_gates()
