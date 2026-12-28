# The finish check, the start note, the checklist and the closing answer, through the real loop.
# Run by run_scenarios.py, which defines Session, run, say, call, check, finish_set, requests and script.
from core.util import parse_arguments as _parse
from stages.quality import START_NOTE as _START

def user_notes():
  """The user messages the harness added, in the order the model saw them (the last request holds them all)."""
  return [m["content"] for m in requests[-1]["messages"][2:] if m["role"] == "user" and isinstance(m.get("content"), str)]

# --- the prompt and the tools of a real run
a, out = run(Session("Write `output/a.csv`."), [call("bash", command="mkdir -p output && printf 'x,y\\n1,2\\n' > output/a.csv"), say("Done.")])
prompt = requests[0]["messages"][0]["content"]
check("run: the system prompt is the short one, with the checklist and the graded reply", "Keep a checklist with the todo tool" in prompt
      and "That reply is graded with your files" in prompt and len(prompt) < 7450, str(len(prompt)))
check("run: the model is offered the todo tool", "todo" in [t["function"]["name"] for t in requests[0]["tools"]])
check("run: the time left follows the tool results", "minutes left]" in requests[1]["messages"][-1]["content"])

# --- an answer before any tool is sent back, twice at most
finish_set(start=2)
a, out = run(Session("Write `output/a.csv`."), [say("The answer is 4."), say("Still 4."), call("bash", command="mkdir -p output && printf 'x,y\\n1,2\\n' > output/a.csv"), say("Done.")])
check("start: an answer with no tool run is sent back", user_notes().count(_START) == 2 and out == "Done.", f"{out!r} {len(requests)}")
a, out = run(Session("Explain the limit."), [say("A."), say("B."), say("C.")])
check("start: after two notes the answer stands", out == "C." and len(requests) == 3, f"{out!r} {len(requests)}")
finish_set()

# --- the checklist is the model's own: open items are sent back at the finish
s = Session("Write `output/a.csv` with the beam check.")
items = [{"text": "Write output/a.csv", "status": "done"}, {"text": "Check deflection against L/360", "status": "pending"}]
a, out = run(s, [call("todo", items=items), call("bash", command="mkdir -p output && printf 'beam,ratio\\nB1,0.8\\n' > output/a.csv"),
                 say("Done."), call("todo", items=[dict(i, status="done") for i in items]), say("Deflection checked; all items done.")])
notes = [n for n in user_notes() if n.startswith("Before you finish")]
check("todo: an open checklist item is sent back", len(notes) == 1 and "Check deflection against L/360" in notes[0], str(notes)[:300])
check("todo: once the items are done the answer stands", out == "Deflection checked; all items done." and a.open_todo() == [], repr(out))
check("todo: the tool result counts the items", "Checklist saved: 1 done, 0 in progress, 1 pending." in requests[1]["messages"][-1]["content"])
a, out = run(Session(), [call("todo", items="write the file"), say("ok")])
check("todo: a malformed list is an error the model sees", requests[1]["messages"][-1]["content"].startswith("error"))

# --- the checklist stays in view when older turns are replaced by notes
a = tx_agent()
a.update_todo([{"text": "Cite NEC 310.16 for each feeder", "status": "pending"}, {"text": "Write output/a.csv", "status": "done"}])
got, n = tx(a, say(good_notes))
asked = str(requests[0]["messages"][-1]["content"]) if requests else ""
check("todo: the notes call sees the checklist", "Your checklist (todo)" in asked and "Cite NEC 310.16" in asked, asked[:200])
head_note = next((str(m["content"]) for m in a.messages if str(m.get("content")).startswith(serve.NOTES_HEAD)), "")
check("todo: the notes that replace the turns carry it", "[ ] Cite NEC 310.16 for each feeder" in head_note and "[x] Write output/a.csv" in head_note, head_note[-300:])

# --- a template's blanks are faults at the finish
s = Session("Fill in `output/datasheet.md` from the template.")
blank = "mkdir -p output && printf 'Rated current: [_____] A\\nEnclosure: NEMA 3R\\nVoltage: 480 V\\n' > output/datasheet.md"
filled = "printf 'Rated current: 200 A\\nEnclosure: NEMA 3R\\nVoltage: 480 V\\n' > output/datasheet.md"
a, out = run(s, [call("bash", command=blank), say("Done."), call("bash", command=filled), say("Filled every blank.")])
notes = [n for n in user_notes() if n.startswith("Before you finish")]
check("template: a [_____] blank is sent back", notes and "datasheet.md" in notes[0] and "blank" in notes[0].lower(), str(notes)[:300])
check("template: filled, the answer stands", out == "Filled every blank." and len(notes) == 1, f"{out!r} {len(notes)}")

# --- a file the answer names must exist
s = Session("Write the report and the notes.")
a, out = run(s, [call("bash", command="mkdir -p output && printf 'Notes on the load case.\\n' > output/notes.md"),
                 say("Delivered output/report.md and output/notes.md."),
                 call("bash", command="printf 'Report: demand 18 kN, capacity 25 kN.\\n' > output/report.md"),
                 say("Delivered output/report.md and output/notes.md.")])
notes = [n for n in user_notes() if n.startswith("Before you finish")]
check("claims: a named file that does not exist is sent back", notes and "output/report.md" in notes[0] and "output/notes.md" not in notes[0], str(notes)[:300])
check("claims: once it exists the answer stands", out == "Delivered output/report.md and output/notes.md." and len(notes) == 1, repr(out))

# --- the graded message is the model's answer, nothing of the harness
s = Session("Write `output/a.csv` and `output/b.csv`.")
a, out = run(s, [call("bash", command="mkdir -p output && printf 'x,y\\n1,2\\n' > output/a.csv"), say("a.csv written."),
                 call("bash", command="true"), say("b.csv could not be made: the input is missing."), say("Same answer.")])
check("final: what is still open goes to the run log, not the answer", "Same answer." not in out or "b.csv" in out, repr(out))
check("final: no harness wording in the graded message", not any(w in out for w in ("final status", "automatic checks", "does not exist at", "Completion could not")), repr(out))
check("final: the run log has the open item", "output/b.csv does not exist" in status_log(s), status_log(s)[:200])

# --- with little time left the answer is not sent back
s = Session("Write `output/a.csv`.", left=250.0)
a, out = run(s, [call("bash", command="echo 1"), say("Out of time; a.csv not written.")])
check("time: under five minutes left, the finish check does not hold the answer", out == "Out of time; a.csv not written." and len(requests) == 2, f"{len(requests)}")

# --- time almost up: one tool-free call for the closing answer
s = Session("Write `output/a.csv`.")
def late(body):
  s.left = 100.0  # past the finish margin from here on
  return ("call", "bash", {"command": "mkdir -p output && printf 'x,y\\n1,2\\n' > output/a.csv"})
a, out = run(s, [late, say("Summary: a.csv holds the results.")])
last = requests[-1]
check("time: the closing call keeps tools auto with no-tool instruction and says why",
      last.get("tool_choice") == "auto" and "Do not call any tools." in str(last["messages"][-1]["content"])
      and "Time is almost up" in str(last["messages"][-1]["content"]), str(last.get("tool_choice")))
check("time: its reply is the final answer", out == "Summary: a.csv holds the results.", repr(out))

# --- read-only calls in one turn run together, and their results keep their order
s = Session(); a = serve.Agent(s)
for name, text in (("a.txt", "alpha\n"), ("b.txt", "beta\n")):
  open(os.path.join(s.workdir, name), "w").write(text)
rep = serve.Reply(); rep.finish = "tool_calls"
rep.calls = {0: {"id": "c1", "name": "read_file", "arguments": json.dumps({"path": "a.txt"})},
             1: {"id": "c2", "name": "read_file", "arguments": json.dumps({"path": "b.txt"})},
             2: {"id": "c3", "name": "bash", "arguments": json.dumps({"command": "echo gamma"})},
             3: {"id": "c4", "name": "read_file", "arguments": "{not json"}}
args_ = [_parse(c) for c in rep.calls.values()]
check("parallel: reads may run together, a shell command may not", a.parallel_ok(rep.calls[0], args_[0]) and not a.parallel_ok(rep.calls[2], args_[2])
      and not a.parallel_ok(rep.calls[3], args_[3]))
asyncio.run(a.run_calls(rep, args_))
res = [m for m in a.messages if m["role"] == "tool"]
check("parallel: every call has its result, in order", [m["tool_call_id"] for m in res] == ["c1", "c2", "c3", "c4"]
      and "alpha" in res[0]["content"] and "beta" in res[1]["content"] and "gamma" in res[2]["content"], str([m["content"][:30] for m in res]))
check("parallel: bad JSON gets its parse error, not a run", "c4" == res[3]["tool_call_id"] and "error" in res[3]["content"].lower(), res[3]["content"][:120])
check("parallel: the time left follows the last result", "minutes left]" in res[-1]["content"])

# --- the second look: one reviewer call once the finish check is clean, then the worker settles the doubts
setg("REVIEW_PASS", True)
writes = "mkdir -p output && printf 'beam,ratio\\nB1,0.8\\n' > output/a.csv"
doubt = "CONCERN: the ratio assumes the beam is fully braced. CHECK: the design basis, the unbraced length of B1."
s = Session("Write `output/a.csv` with the beam check.")
a, out = run(s, [call("bash", command=writes), say("Done."), say(doubt),
                 call("bash", command="printf 'beam,ratio\\nB1,0.93\\n' > output/a.csv"), say("Settled the bracing doubt; B1 corrected."), say("NONE")])
sent = lambda start: [m["content"] for r in requests for m in r["messages"][-1:] if m["role"] == "user" and str(m["content"]).startswith(start)]
notes = sent("Before you finish: a reviewer")
reviewer = requests[2]
check("review: the reviewer call has no tools and only a system and a user message",
      reviewer.get("tool_choice") == "none" or not reviewer.get("tools"), str({k: reviewer.get(k) for k in ("tool_choice",)}))
check("review: the reviewer sees the delivered file and the task",
      [m["role"] for m in reviewer["messages"]] == ["system", "user"] and "B1,0.8" in reviewer["messages"][1]["content"]
      and "beam check" in reviewer["messages"][1]["content"], reviewer["messages"][1]["content"][:200])
check("review: its doubt goes to the worker as one note", len(notes) == 1 and "fully braced" in notes[0] and "questions, not findings" in notes[0], str(notes)[:300])
check("review: the answer after the note is the final answer, with no second review",
      out == "Settled the bracing doubt; B1 corrected." and len(requests) == 6, f"{out!r} {len(requests)} requests")
both = requests[5]["messages"][1]["content"]
check("answers kept: one call without tools compares the work before and after the review",
      not requests[5].get("tools") and "===== BEFORE =====" in both and both.index("B1,0.8") < both.index("===== AFTER =====") < both.index("B1,0.93"), both[-600:])
a, out = run(Session("Write `output/a.csv` with the beam check."), [
    call("bash", command=writes), say("B1 is adequate."), say(doubt), call("bash", command="true"), say("The bracing of B1 cannot be verified."),
    say('Here is the list:\n1: "B1 is adequate"'), call("bash", command="true"), say("B1 is adequate, provided its flange is braced.")])
back = sent("Before you finish: your work was compared")
check("answers kept: an answer that the rework took back goes to the worker once, and only once",
      len(back) == 1 and '- "B1 is adequate"' in back[0] and "Here is the list" not in back[0] and out == "B1 is adequate, provided its flange is braced."
      and len(requests) == 8, f"{back} {out!r} {len(requests)}")
a, out = run(Session("Write `output/a.csv` with the beam check."), [call("bash", command=writes), say("Done."), say(doubt), say("Done.")])
check("answers kept: no call where the review changed nothing", out == "Done." and len(requests) == 4, f"{out!r} {len(requests)}")
check("review: the log says what it raised", any(l.startswith("second look: 1 doubt(s)") for l in s.logs), str(s.logs[-6:]))
a, out = run(Session("Write `output/a.csv` with the beam check."), [call("bash", command=writes), say("Done."), say("NONE")])
check("review: NONE ends the run with the answer unchanged", out == "Done." and len(requests) == 3, f"{out!r} {len(requests)}")
setg("EARLY_SHARE", 0.05)
a, out = run(Session("Write `output/a.csv` with the beam check."), [call("bash", command=writes), say("Done."), say(doubt), call("bash", command="true"), say("Settled the doubt; the file stands as it is."), say("NONE")])
check("review: it takes the place of the note on an early finish", len(requests) == 6 and not sent("You are finishing after"), f"{len(requests)} requests")
setg("EARLY_SHARE", 0)
a, out = run(Session("Write `output/a.csv` with the beam check.", left=700.0), [call("bash", command=writes), say("Done.")])
check("review: with little time left it does not run", out == "Done." and len(requests) == 2, f"{out!r} {len(requests)}")
setg("REVIEW_PASS", False)

# --- the limits check: the worker's own checker, run by the harness on the delivered file
setg("LIMITS_CHECK", True)
CHECKER = """cat > /tmp/ple_work/limits.py <<'EOF'
import csv, json
rows = list(csv.DictReader(open('output/a.csv')))
over = [f"{r['beam']}: {r['ratio']}" for r in rows if float(r['ratio']) > 1.0]
print(json.dumps({'limit': 'No beam may exceed a ratio of 1.0', 'source': 'task', 'tested': len(rows),
                  'worst': max(r['ratio'] for r in rows), 'fails': %s, 'left_out': %s}))
EOF"""
deliver = "mkdir -p output && printf 'beam,ratio\\nB1,0.8\\nB2,1.2\\n' > output/a.csv"
s = Session("Write `output/a.csv` with the beam check. No beam may exceed a ratio of 1.0.")
a, out = run(s, [
    call("bash", command="rm -f /tmp/ple_work/limits.py; " + deliver), say("Done."),
    call("bash", command=CHECKER % ("[]", "[{'item': x, 'words': ''} for x in over]")), say("Done; B2 is a known exception."),
    call("bash", command=CHECKER % ("over", "[]")), say("Done, with B2 now listed as failing."),
    call("bash", command="printf 'beam,ratio\\nB1,0.8\\nB2,0.9\\n' > output/a.csv"), say("B2 is now a deeper section; every beam is below 1.0.")])
notes = [n for n in user_notes() if n.startswith("Before you finish")]
check("limits: a run with no checker is asked for one", len(notes) == 3 and "/tmp/ple_work/limits.py, does not exist" in notes[0], str(notes)[:300])
check("limits: an exception without the source's words goes back", "LEFT OUT" in notes[1] and "B2: 1.2" in notes[1], notes[1][:400])
check("limits: a broken limit goes back with the item", "BROKEN" in notes[2] and "B2: 1.2" in notes[2], notes[2][:400])
check("limits: once every limit holds the answer stands", out == "B2 is now a deeper section; every beam is below 1.0." and len(requests) == 8,
      f"{out!r} {len(requests)} requests")
check("limits: the log follows each run of the checker", sum(l.startswith("limits check: 1 limit(s)") for l in s.logs) == 3
      and any("0 broken, 0 left out" in l for l in s.logs), str([l for l in s.logs if "limits" in l]))
s = Session("Write the memo `output/memo.md`.")
a, out = run(s, [call("bash", command="mkdir -p output && printf 'The beam is adequate at a ratio of 0.8 under the design load of 12 kN/m.\\n' > output/memo.md"), say("Done.")])
check("limits: a memo needs no checker", out == "Done." and len(requests) == 2, f"{out!r} {len(requests)} requests")
s = Session("Write `output/a.csv` with the beam check. No beam may exceed a ratio of 1.0.")
a, out = run(s, [call("bash", command="rm -f /tmp/ple_work/limits.py; " + deliver + "; " + CHECKER % ("over", "[]"))]
             + [x for i in range(4) for x in (say(f"Done {i}."), call("bash", command="true"))] + [say("B2 cannot be met: no deeper section is listed.")])
notes = [n for n in user_notes() if n.startswith("Before you finish")]
check("limits: a limit that stays broken goes back once, then in short, then the answer stands", len(notes) == 1 and out == "Done 2.", f"{len(notes)} {out!r}")
check("limits: what stays open is in the run log", any("BROKEN" in l for l in s.logs), str(s.logs[-4:]))

# --- the independent check: a second agent with its own talk, on the same container and endpoint
setg("RECHECK", True)
s = Session("Write `output/a.csv` with the beam check. No beam may exceed a ratio of 1.0.")
a, out = run(s, [
    call("bash", command="rm -f /tmp/ple_work/limits.py; mkdir -p output && printf 'beam,ratio\\nB1,0.8\\nB2,0.9\\n' > output/a.csv; " + CHECKER % ("over", "[]")),
    say("Both beams pass."),
    call("bash", command="cat output/a.csv"), say("WRONG: beam B2, delivered 0.9, mine 1.1, limit 1.0. WHY: \"with the self weight\".\nAGREES: beam B1."),
    call("bash", command="printf 'beam,ratio\\nB1,0.8\\nB2,0.7\\n' > output/a.csv"), say("B2 is deeper now, with its self weight in the load."),
])
talks = [[m["role"] for m in r["messages"]] for r in requests]
check("independent check: its talk starts afresh", talks[2] == ["system", "user"] and talks[3] == ["system", "user", "assistant", "tool"], str(talks))
check("independent check: it has the task, the file's name and three tools", "checking engineer" in requests[2]["messages"][0]["content"]
      and "a.csv" in requests[2]["messages"][1]["content"] and "Both beams pass" not in json.dumps(requests[2]["messages"])
      and [t["function"]["name"] for t in requests[2]["tools"]] == ["bash", "read_file", "view_image"], str(requests[2])[:600])
check("independent check: its own calls run", "B2,0.9" in requests[3]["messages"][-1]["content"], requests[3]["messages"][-1]["content"][:200])
check("independent check: its point goes to the worker, whose talk goes on", "- WRONG: beam B2, delivered 0.9, mine 1.1" in requests[4]["messages"][-1]["content"]
      and requests[4]["messages"][:len(requests[1]["messages"])] == requests[1]["messages"] and "AGREES" not in requests[4]["messages"][-1]["content"],
      requests[4]["messages"][-1]["content"][:400])
check("independent check: it runs once", len(requests) == 6 and out.startswith("B2 is deeper now"), f"{len(requests)} {out!r}")
check("independent check: the log names it", any(re.match(r"call 3 checker:", l) for l in s.logs) and any("independent check: 1 point(s)" in l for l in s.logs)
      and any(re.match(r"call 5 worker:", l) for l in s.logs), str([l[:80] for l in s.logs if l.startswith(("call", "indep"))]))
setg("RECHECK", False)
os.path.exists("/tmp/ple_work/limits.py") and os.remove("/tmp/ple_work/limits.py")
setg("LIMITS_CHECK", False)
