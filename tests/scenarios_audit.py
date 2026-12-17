# The completion audit, the start nudge, the task folder, and the small robustness items
# (review D1-D13). Run by run_scenarios.py, in both profiles: these scenarios set the flags
# they test and put the profile's values back at the end.
_audit_flags = ("AUDIT", "START_ROUNDS", "TASK_ROOT", "CONTENT_CHECKS", "LEDGER_SEED", "FAULTS_CONTENT_ONLY",
                "OUTPUT_CHECK", "CHECK_ROUNDS", "INSTRUCTION_ROUNDS", "ARGS_LENIENT", "READ_GUARD")
_audit_was = {n: getattr(serve, n) for n in _audit_flags}
for _n in ("AUDIT", "TASK_ROOT", "CONTENT_CHECKS", "FAULTS_CONTENT_ONLY", "OUTPUT_CHECK", "ARGS_LENIENT"):
  setg(_n, True)
# These first fixtures isolate folder, output and content checks. Requirement
# verification is exercised below with seeding enabled and explicit evidence.
setg("LEDGER_SEED", False)
setg("CHECK_ROUNDS", 0)
REPORT = "# Report\n\n" + "The design load for beam B1 is 12.5 kN, from 2.5 kN/m over a 5 m span (load table T-2).\n" * 4
raw = lambda name, args: (lambda body: ("rawcall", name, args))
def user_msgs():
  return [str(m.get("content")) for r in requests for m in r["messages"] if m["role"] == "user"]
def audits():
  # each audit message once: a request carries every earlier message as well
  return list(dict.fromkeys(x for x in user_msgs() if x.startswith("Completion audit")))

# --- the task folder (D1): "You are working in `<folder>`" inside the working directory
s = Session()
task = os.path.join(s.workdir, "task")
os.makedirs(os.path.join(task, "output"))
open(os.path.join(task, "task.md"), "w").write("# Task\nCompute the design load for beam B1 and write output/report.md.\n")
s.instruction = f"You are working in `{task}`; read `task.md` there first.\n\nWrite `output/report.md` with the design load."
a, out = run(s, [call("bash", command="pwd"), call("write_file", path="output/report.md", content=REPORT),
                 say("Wrote output/report.md: the design load is 12.5 kN.")])
check("task folder: found and logged", any(l.startswith(f"task folder: {task}") for l in s.logs), " | ".join(s.logs)[:200])
check("task folder: bash starts in it", task in str(requests[1]["messages"][-1]["content"]), str(requests[1]["messages"][-1]["content"])[:120])
check("task folder: relative paths resolve in it", os.path.isfile(os.path.join(task, "output", "report.md"))
      and not os.path.exists(os.path.join(s.workdir, "output", "report.md")))
check("task folder: the system prompt names it", f"each command starts in {task}" in requests[0]["messages"][0]["content"])
check("task folder: the answer stands, with no false 'does not exist'", out == "Wrote output/report.md: the design load is 12.5 kN."
      and len(requests) == 3, f"{out!r} {len(requests)}")
check("task folder: the audit found nothing to fix", any("audit: nothing to fix" in l for l in s.logs))

# a file written to the working directory's output/ instead of the task folder's is found and named
s = Session()
task = os.path.join(s.workdir, "task")
os.makedirs(os.path.join(task, "output"))
open(os.path.join(task, "task.md"), "w").write("# Task\nWrite output/data.csv.\n")
s.instruction = f"You are working in `{task}`; read `task.md` there first.\n\nWrite `output/data.csv` with the values."
a, out = run(s, [call("write_file", path=f"{s.workdir}/output/data.csv", content="item,value\nA,1\nB,2\n"), say("Done."),
                 call("bash", command=f"mv {s.workdir}/output/data.csv output/data.csv"), say("Moved it.")])
first = (audits() or [""])[0]
check("audit: a misplaced output is named with where it was written", f"{task}/output/data.csv" in first
      and f"written at {s.workdir}/output/data.csv" in first, first[:400])
check("audit: once moved, the answer stands", out == "Moved it." and os.path.isfile(os.path.join(task, "output", "data.csv")), repr(out))

# --- the start nudge (D2): an answer before any tool ran is sent back, up to START_ROUNDS
setg("START_ROUNDS", 3)
s = Session("Write `output/a.md` with the answer.")
a, out = run(s, [say("The task is clear."), say("Understood."),
                 call("bash", command="mkdir -p output && printf '# A\\nThe answer is 42, from 6 x 7.\\n' > output/a.md"),
                 say("Wrote output/a.md.")])
nudges = [x for x in user_msgs() if x.startswith("No tool has run yet")]
check("start: an answer before any tool is sent back", len(set(nudges)) == 1 and len(requests) == 4 and out == "Wrote output/a.md.",
      f"{len(requests)} {out!r}")
check("start: logged with its count", any("start: an answer before any tool ran, sent back (2 of 3)" in l for l in s.logs))
s = Session("Write `output/a.md` with the answer.")
a, out = run(s, [say("No."), say("No."), say("No."), say("No."), say("No."), say("No.")])
check("start: the nudges end, then the audit, then the run ends with an honest status",
      sum(l.startswith("start:") for l in s.logs) == 3 and len(audits()) == 2 and "Open issues" in out and "output/a.md" in out,
      f"{len(requests)} {out!r}")
setg("START_ROUNDS", 0)

# --- read before write: a write while no project document has been read is sent back, at most twice
setg("READ_GUARD", True)
def guard_session():
  s = Session("Compare the submittal with criterion L-4 in the agency comments and write `output/report.md`.")
  os.makedirs(os.path.join(s.workdir, "docs"))
  open(os.path.join(s.workdir, "docs", "agency.txt"), "w").write("Agency comments\nL-4 Landscape: 208 trees required; 58 shown on sheet L-1.\n")
  return s
s = guard_session()
a, out = run(s, [call("bash", command="mkdir -p output && printf '# R\\nTrees: 150\\n' > output/report.md"),
                 call("bash", command="mkdir -p output && printf '# R\\nTrees: 150\\n' > output/report.md"),
                 call("bash", command="mkdir -p output && printf '# R\\nTrees: 150\\n' > output/report.md"), say("Done.")])
guard = [l for l in s.logs if l.startswith("read guard:")]
check("read guard: sent back twice, then let through", len(guard) == 2 and os.path.isfile(os.path.join(s.workdir, "output", "report.md")),
      f"{guard} {os.path.isfile(os.path.join(s.workdir, 'output', 'report.md'))}")
s = guard_session()
a, out = run(s, [call("read_file", path="docs/agency.txt"),
                 call("bash", command="mkdir -p output && printf '# R\\nTrees: 208 required, 58 shown\\n' > output/report.md"), say("Done.")])
check("read guard: after a document is read, a write goes through", not [l for l in s.logs if l.startswith("read guard:")]
      and os.path.isfile(os.path.join(s.workdir, "output", "report.md")))
s = guard_session()
a, out = run(s, [call("bash", command="ls docs; cat docs/agency.txt"), say("Read it.")])
check("read guard: a read-only command is not held", not [l for l in s.logs if l.startswith("read guard:")])
setg("READ_GUARD", False)

# --- the completion audit (D9)
s = Session("Write `output/report.md` with the result.")
a, out = run(s, [call("write_file", path="output/report.md", content=REPORT), say("Done.")])
check("audit: with no deficits the answer stands at once", out == "Done." and len(requests) == 2 and not audits(), f"{len(requests)}")
s = Session("Write `output/report.md` and `output/data.csv`.")
a, out = run(s, [call("write_file", path="output/report.md", content=REPORT), say("Done."),
                 call("write_file", path="output/data.csv", content="item,value\nA,1\nB,2\n"), say("Both written.")])
first = (audits() or [""])[0]
check("audit: a missing output is sent back, with what to do", first.startswith("Completion audit (round 1 of at most 3)")
      and "output/data.csv does not exist" in first and "with your tools now" in first, first[:300])
check("audit: once fixed, the answer stands", out == "Both written." and len(requests) == 4, f"{out!r} {len(requests)}")
check("audit: rounds are logged", any(l.startswith("audit: round 1, 1 missing output(s)") for l in s.logs), " | ".join(s.logs)[-300:])
s = Session("Write `output/report.md` and `output/data.csv`.")
a, out = run(s, [call("write_file", path="output/report.md", content=REPORT), say("Done."), say("Done."), say("Done.")])
check("audit: ignored twice, it stops", len(requests) == 4 and len(audits()) == 2 and any("audit: stopped" in l for l in s.logs), f"{len(requests)}")
check("audit: the final answer then says what is still open", out.startswith("Done.") and "Open issues the automatic checks still find" in out
      and "output/data.csv does not exist" in out, repr(out))
# a fault in a file: the placeholder forms and the UNRESOLVED marker are sent back, the fix is accepted
s = Session("Write `output/basis.md` with the design basis.")
a, out = run(s, [call("write_file", path="output/basis.md", content="| Kzt | (computed) |\n| Ke | UNRESOLVED(ground elevation) |\n"), say("Done."),
                 call("write_file", path="output/basis.md", content="| Kzt | 1.0 (flat site, survey S-1) |\n| Ke | 0.98 (elevation 600 ft) |\n"),
                 say("Basis complete.")])
first = (audits() or [""])[0]
check("audit: placeholder values and UNRESOLVED markers are faults to fix", "(computed)" in first and "UNRESOLVED marker" in first, first[:400])
check("audit: fixed, the answer stands", out == "Basis complete.", repr(out))
# notes (worth a look, not faults) are sent once
s = Session("Write `output/rows.csv`, one row per circuit.")
rows = "circuit,size,length_ft\n" + "".join(f"C{i},4/0,100\n" for i in range(1, 9))
a, out = run(s, [call("write_file", path="output/rows.csv", content=rows), say("Done."), call("bash", command="head -3 output/rows.csv"), say("Checked: they are right.")])
check("audit: a note is sent once and the answer then stands", len(audits()) == 1 and "Worth checking" in audits()[0]
      and out == "Checked: they are right.", f"{len(audits())} {out!r}")
# the head of a length-cut answer is dropped when the audit sends the model back
cut = lambda t: (lambda body: ("textlen", t))
a, out = run(Session(), [call("bash", command="echo TODO > a.txt"), cut("PARTONE "), say("PARTTWO."),
                         call("bash", command="echo 'value 4' > a.txt"), say("FRESH answer.")])
check("audit: a cut answer's head is dropped after the audit", out == "FRESH answer.", repr(out))

# --- the task's asks start the requirement list (D11) and come with the first audit round
setg("LEDGER_SEED", True)
setg("INSTRUCTION_ROUNDS", 1)
asks_task = ("Compute the peak flow for each pipe. Check each velocity against the 3 m/s limit. "
             "Write `output/flows.csv` with the flows. Report the governing pipe in `output/summary.md`.")
s = Session(asks_task)
a, out = run(s, [call("write_file", path="output/flows.csv", content="pipe,flow_ls,velocity_ms\nP1,12.0,1.9\nP2,8.5,2.4\n"), say("Done."),
                 call("write_file", path="output/summary.md", content="# Summary\n\nThe governing pipe is P2 at 2.4 m/s, under the 3 m/s limit.\n" * 2),
                 call("record_requirements", items=[{"id": f"T0{i}", "status": "met", "evidence": "output/flows.csv reopened"} for i in range(1, 4)]),
                 say("All three asks are met.")])
first = (audits() or [""])[0]
check("requirement list: started from the task's asks", [k for k in a.ledger if k.startswith("T")] == ["T01", "T02", "T03"]
      and any("requirement list: started with the task's 3 asks" in l for l in s.logs), str(list(a.ledger)))
check("audit: the first round lists the asks with their ids", "T01. Compute the peak flow for each pipe." in first
      and "record_requirements" in first, first[-500:])
check("audit: the run ends on the answer", out == "All three asks are met.", repr(out))
a.ledger["R099"] = {"status": "open", "kind": "hard", "requirement": "velocity under 3 m/s", "source": "task instruction"}
check("fault score: open rows of the list are not faults (FAULTS_CONTENT_ONLY)", not any("R099" in f for f in asyncio.run(a.fault_list())))
setg("FAULTS_CONTENT_ONLY", False)
check("FAULTS_CONTENT_ONLY=0: an open hard row counts, as before", any("R099" in f for f in asyncio.run(a.fault_list())))
setg("FAULTS_CONTENT_ONLY", True)
# Files that pass structural checks do not satisfy unchecked seeded task asks.
s = Session("Write `output/report.md` with the source-derived result.")
a, out = run(s, [call("write_file", path="output/report.md", content=REPORT), say("Done."), say("Done."), say("Done.")])
check("audit: open seeded task asks persist even when file checks are clean", "requirements lack verified evidence (T01)" in out
      and "audit stopped with unresolved work" in out and not any("audit: nothing to fix" in l for l in s.logs), repr(out))
setg("LEDGER_SEED", False)

# --- the final claims (D6): the summary is kept, the missing file is named
s = Session("Write `output/a.md` and `output/b.md`.")
summary = (f"Wrote {s.workdir}/output/a.md with the results.\nWrote output/b.md with the appendix.\n"
           "The load is 12 kN.\nThe span is 5 m.")
a, out = run(s, [call("write_file", path="output/a.md", content=REPORT), say(summary), say(summary), say(summary)])
check("claims: the summary's lines that hold stay", f"Wrote {s.workdir}/output/a.md with the results." in out
      and "The load is 12 kN." in out and "The span is 5 m." in out, repr(out))
check("claims: the missing file is named once, its claim removed", "Wrote output/b.md" not in out
      and "These output files do not exist: output/b.md." in out and out.count("output/b.md") == 1, repr(out))

# --- small robustness items (D12)
a, out = run(Session(), [call("ls", path="."), say("Listed.")])
msg = str(requests[1]["messages"][-1]["content"])
check("unknown tool: the error lists the tools", "there is no tool named ls" in msg and "bash" in msg and "through bash" in msg, msg[:200])
s = Session()
a, out = run(s, [raw("write_file", '{"path": "notes.md", "content": "line1\nline2\tend"}'), say("Wrote it.")])
got = open(os.path.join(s.workdir, "notes.md")).read() if os.path.exists(os.path.join(s.workdir, "notes.md")) else None
check("arguments with a raw newline inside a string are read (ARGS_LENIENT)", got == "line1\nline2\tend", repr(got))
setg("ARGS_LENIENT", False)
s = Session()
a, out = run(s, [raw("write_file", '{"path": "notes.md", "content": "line1\nline2"}'), say("Wrote it.")])
check("ARGS_LENIENT=0: rejected as before", not os.path.exists(os.path.join(s.workdir, "notes.md"))
      and any("invalid arguments" in l for l in s.logs), " | ".join(s.logs)[-200:])
setg("ARGS_LENIENT", True)

# --- the repair guard judges content (D10): a repair that adds a zip's missing member is kept,
# one that writes a placeholder value into it is undone. The audit is off so the review sees the files first.
old_gates(); setg("CHECK_ROUNDS", 1); setg("CODE_CHECK_ROUNDS", 0); setg("REPAIR_RECHECK", False)
ZIP_TASK = ("Write `output/submission.zip` containing exactly these two files at the archive root:\n\n"
            "1. `calc.csv` — the calculation.\n2. `basis.md` — the design basis.\n")
def zip_of(*members):
  body = ", ".join(f"('{m}', open('{m}').read())" for m in members)
  return call("bash", command=("mkdir -p output && cd output && sleep 1 && printf 'item,kN\\nB1,12.5\\nB2,9.0\\n' > calc.csv && "
                               "printf '# Basis\\nLoads from table T-2 of the loading memo.\\n' > basis.md && python3 -c \""
                               f"import zipfile; z = zipfile.ZipFile('submission.zip', 'w'); [z.writestr(n, t) for n, t in [{body}]]\""))
s = Session(ZIP_TASK)
a, out = run(s, [zip_of("calc.csv"), say("Packaged."), say("basis.md is missing from the zip. VERDICT: FIX"),
                 call("bash", command="cd output && python3 -c \"import zipfile; zipfile.ZipFile('submission.zip', 'a').write('basis.md')\""),
                 say("Added basis.md.")])
names = __import__("zipfile").ZipFile(os.path.join(s.workdir, "output", "submission.zip")).namelist()
check("repair guard: a repair that adds a missing member is kept", out == "Added basis.md." and sorted(names) == ["basis.md", "calc.csv"],
      f"{out!r} {names} " + " | ".join(l for l in s.logs if "fault" in l)[-300:])
s = Session(ZIP_TASK)
a, out = run(s, [zip_of("calc.csv", "basis.md"), say("Packaged."), say("check the basis. VERDICT: FIX"),
                 call("bash", command="cd output && printf '# Basis\\nKzt: (computed)\\n' > basis.md && rm submission.zip && python3 -c \""
                      "import zipfile; z = zipfile.ZipFile('submission.zip', 'w'); z.write('calc.csv'); z.write('basis.md')\""),
                 say("Rewrote the basis.")])
inside = __import__("zipfile").ZipFile(os.path.join(s.workdir, "output", "submission.zip")).read("basis.md").decode()
check("repair guard: a repair that writes a placeholder value is undone", out == "Packaged." and "(computed)" not in inside,
      f"{out!r} {inside!r} " + " | ".join(l for l in s.logs if "fault" in l or "undo" in l or "back" in l)[-300:])
setg("CHECK_ROUNDS", 0); setg("CODE_CHECK_ROUNDS", 2); setg("REPAIR_RECHECK", True); new_gates()

# --- the reviewer (D10): one effort level above the worker's; the checklist from the task and the checks
from stages.review import review_effort as _re
check("reviewer effort: one level up", (_re("low"), _re("medium"), _re("high"), _re("")) == ("medium", "high", "", ""))

for _n, _v in _audit_was.items():
  setg(_n, _v)
