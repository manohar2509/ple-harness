"""The second look: one reviewer call when the finish check is clean and time is left. No model."""
import asyncio, os, sys, tempfile, time
os.environ["LIMITS_CHECK"] = "0"  # the limits check has its own suite
HARNESS = os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HARNESS)
import stages.quality as quality
from stages.intake import Intake as IntakeStage

res = []
def check(name, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))

class Reply:
    def __init__(self, text): self.text = text

class Session:
    def __init__(self, instruction, root, left):
        self.instruction, self.root, self.logs, self.left = instruction, root, [], left
        self.workdir, self.final_message = root, ""
    async def log(self, text): self.logs.append(text)
    def time_left(self): return self.left
    async def read_file(self, path): return open(path, "rb").read()
    async def exec(self, command, timeout):
        p = await asyncio.create_subprocess_shell(command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, _ = await p.communicate()
        return {"output": out.decode(), "exit_code": p.returncode}

class Scan:
    def __init__(self, docs): self.docs, self.opened = docs, set()

def doc(path, score=5, named=False, rank=5, title="", copies=()):
    return {"path": path, "score": score, "named": named, "rank": rank, "title": title, "copies": list(copies)}

class Agent(quality.Quality, IntakeStage):
    def __init__(self, instruction, root, replies, left=20000, total=21600):
        self.session = Session(instruction, root, left)
        self.replies, self.sent = list(replies), []
        self._root = root
        self.tool_calls_run, self.reviewed, self.time_total = 3, False, total
        self.touched, self.intake, self.asks, self.actions = set(), None, [], {}
        self.review_sent, self.notes_sent = False, set()
    def root(self): return self._root
    def compact_at(self): return 22000
    async def complete(self, tool_choice, messages=None, effort=None, reserve=None):
        self.sent.append(messages)
        return Reply(self.replies.pop(0))

d = tempfile.mkdtemp(prefix="ple_review_")
os.makedirs(os.path.join(d, "output"))
mark = quality.START_MARK
os.makedirs(os.path.dirname(mark), exist_ok=True)
open(mark, "w").close(); os.utime(mark, (time.time() - 10, time.time() - 10))
open(os.path.join(d, "output", "memo.md"), "w").write("Permission may issue on the requested date.\n")

DOUBTS = ("CONCERN: the conclusion needs the site to be energised first. CHECK: the one-line drawing and the supply of the RTU.\n"
          "2. CONCERN: the telemetry date comes from a checklist line. CHECK: the standard's section on live telemetry.\n"
          "not a doubt line")
a = Agent("Write a memo that decides whether the site may operate.", d, [DOUBTS])
a.intake = Scan([doc("Equipment/Schedule.xlsx", title="Equipment schedule"), doc("Contracts/Agreement.docx", named=True),
                 doc("Other/Noise.pdf", score=0), doc("output/memo.md")])
note = asyncio.run(a.second_look("Permission may issue."))
check("a doubt line becomes a note for the worker", "energised" in note and "live telemetry" in note, note[:300])
check("lines that are not doubts are dropped", "not a doubt line" not in note)
check("the note says the doubts are questions", "questions, not findings" in note)
check("documents no tool named are listed, the named one first",
      note.index("Contracts/Agreement.docx") < note.index("Equipment/Schedule.xlsx"), note[-300:])
check("a document with no task terms is not listed", "Noise.pdf" not in note)
check("the output folder is not listed", "output/memo.md:" not in note and "- output/memo.md" not in note)
check("a narrow window: the reviewer is told that it has not read the documents", "You have NOT read the project documents" in a.sent[-1][0]["content"]
      and "none of the project documents, went" in note and "{" not in a.sent[-1][0]["content"], note[:160])
check("the reviewer sees the delivered file", "Permission may issue on the requested date." in a.sent[-1][1]["content"])
check("the reviewer sees the task and the final answer", "decides whether the site may operate" in a.sent[-1][1]["content"] and "Permission may issue." in a.sent[-1][1]["content"])
check("the reviewer call carries no other messages", [m["role"] for m in a.sent[-1]] == ["system", "user"])
check("it runs once", asyncio.run(a.second_look("again")) == "" and len(a.sent) == 1)

b = Agent("Write the memo.", d, ["NONE"])
check("NONE gives no note", asyncio.run(b.second_look("x")) == "" and b.reviewed)
c = Agent("Write the memo.", d, ["<tool_call>read_file<arg_key>path</arg_key><arg_value>a</arg_value></tool_call>"])
check("a tool call written as text gives no note", asyncio.run(c.second_look("x")) == "")

late = Agent("Write the memo.", d, ["CONCERN: something is wrong here. CHECK: the schedule."], left=600)
check("little time left: no second look", asyncio.run(late.second_look("x")) == "" and late.sent == [] and not late.reviewed)
short = Agent("Write the memo.", d, ["CONCERN: something is wrong here. CHECK: the schedule."], left=2000, total=21600)
check("under 45 minutes of a long budget left: no second look", asyncio.run(short.second_look("x")) == "" and short.sent == [])
brief = Agent("Write the memo.", d, ["CONCERN: something is wrong here. CHECK: the schedule."], left=1000, total=3600)
check("under 30% of a short budget left: no second look", asyncio.run(brief.second_look("x")) == "" and brief.sent == [])
nowork = Agent("Write the memo.", d, ["CONCERN: something is wrong here. CHECK: the schedule."])
nowork.tool_calls_run = 0
check("no tool run yet: no second look", asyncio.run(nowork.second_look("x")) == "" and nowork.sent == [])
unlimited = Agent("Write the memo.", d, ["CONCERN: something is wrong here. CHECK: the schedule."], left=None, total=None)
check("a task with no time limit gets the second look", "something is wrong" in asyncio.run(unlimited.second_look("x")))

empty = tempfile.mkdtemp(prefix="ple_review_empty_")
nothing = Agent("Write the memo.", empty, ["CONCERN: something is wrong here. CHECK: the schedule."])
check("no delivered file and no action: nothing to review", asyncio.run(nothing.second_look("x")) == "" and nothing.sent == [])
acted = Agent("Write the memo.", empty, ["CONCERN: the ticket may be filed in the wrong project. CHECK: the project list."])
acted.actions = {"k": {"tool": "apps__create_work_package", "status": "ok", "result": "created #41"}}
check("an action alone is enough to review", "wrong project" in asyncio.run(acted.second_look("x")) and "created #41" in acted.sent[-1][1]["content"])

# a wide window: the reviewer reads the project's documents, the drawings and the requirements left open
import checks, intake
from unittest.mock import patch
os.makedirs(os.path.join(intake.TEXT_DIR, "Specs"), exist_ok=True)
for name, text in (("Specs/Grounding.docx", "2.1 The bond is 25 mm2 copper."), ("Specs/Long.pdf", "x" * 90_000), ("Codes/NFPA.pdf", "a long standard"),
                   ("Specs/Grounding_SUPERSEDED.docx", "2.1 The bond is 16 mm2.")):
    os.makedirs(os.path.dirname(os.path.join(intake.TEXT_DIR, name)), exist_ok=True)
    open(os.path.join(intake.TEXT_DIR, name + ".txt"), "w").write(text)
open(checks.OPEN_LIST, "w").write("Specs/Grounding.docx\t2.4\tTest every bond at 1 ohm or less.\n")
def picture(label, data="AAAA"): return [{"type": "text", "text": label}, {"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}}]
def wide(replies, **more):
    w = Agent("Draw the grounding plan.", d, replies)
    w.intake = Scan([doc("Specs/Long.pdf", rank=9), doc("Specs/Grounding.docx", rank=5), {**doc("Codes/NFPA.pdf", rank=20), "reference": True},
                     doc("Specs/Grounding_SUPERSEDED.docx", rank=8)])
    w.messages = [{"role": "user", "content": "x"}, {"role": "user", "content": [
        {"type": "text", "text": "Images from view_image:"}, *picture("G-101.png, region [0, 0, 0.5, 0.5] (800x600)", "DET1"),
        *picture("G-101.png (1600x1100)", "WHOLE")]}, {"role": "user", "content": [{"type": "text", "text": "Images from view_image:"},
        *picture("G-102.pdf, page 1 (900x900)", "PAGE"), {"type": "text", "text": "G-000.png (10x10)"}, {"type": "text", "text": "[image removed]"}]}]
    return w
with patch.multiple(quality, REVIEW_DOCS_CHARS=60_000, REVIEW_DOC_CHARS=40_000, REVIEW_IMAGES=3):
    w = wide([DOUBTS])
    note = asyncio.run(w.second_look("Bond 16 mm2."))
    system, parts = w.sent[-1][0]["content"], w.sent[-1][1]["content"]
    text = "".join(p.get("text", "") for p in parts)
    check("wide: the project's documents are read, a long one in part", "The bond is 25 mm2 copper." in text and "[cut here to fit: 50,000 more" in text)
    check("wide: long standards and old issues are only named", "- Codes/NFPA.pdf" in text and "a long standard" not in text
          and "- Specs/Grounding_SUPERSEDED.docx" in text and "16 mm2.\n" not in text.split("FINAL ANSWER")[0])
    check("wide: the drawings come with their names, whole sheets first", [p["image_url"]["url"][-5:] for p in parts if p["type"] == "image_url"] == ["WHOLE", ",PAGE", ",DET1"]
          and parts[1]["text"].startswith("G-101.png (1600"), str([p.get("text", "")[:30] for p in parts]))
    check("wide: the requirements the register leaves open are shown", "Test every bond at 1 ohm or less." in text)
    check("wide: the reviewer is told what it holds", "the text of the project's own documents" in system and "the drawings the worker looked at" in system
          and "You have NOT read" not in system and "{" not in system)
    check("wide: it is asked about the task's own scoring", "the task's own scoring" in system)
    check("wide: the worker is told what the reviewer read", "who read the task, the project's shorter documents, your files and your answer went" in note, note[:200])
    f = wide(["", DOUBTS])
    note = asyncio.run(f.second_look("Bond 16 mm2."))
    check("wide: a request that fails is sent once more, smaller and without pictures", "energised" in note and len(f.sent) == 2
          and isinstance(f.sent[1][1]["content"], str) and len(f.sent[1][1]["content"]) < 40_000 and "drawings the worker" not in f.sent[1][0]["content"])
    n = wide(["", ""])
    check("wide: two failures end the look", asyncio.run(n.second_look("x")) == "" and n.reviewed and any("gave no answer" in x for x in n.session.logs), str(n.session.logs))
    x = wide([DOUBTS]); x.messages = [{"role": "user", "content": "x"}]
    asyncio.run(x.second_look("x"))
    check("wide: without pictures the request is plain text", isinstance(x.sent[0][1]["content"], str))
    v = wide([DOUBTS]); v.intake = Scan([])  # a project whose documents are drawings only
    note = asyncio.run(v.second_look("x"))
    check("wide: with drawings and no other document, both are told so", "Check the work against these drawings" in v.sent[0][0]["content"]
          and "You have NOT read" not in v.sent[0][0]["content"] and "the task, the drawings you looked at, your files and your answer went" in note, note[:200])
    with patch.object(quality, "REVIEW_IMAGE_CHARS", 60):
        y = wide([DOUBTS]); asyncio.run(y.second_look("x"))
        check("wide: the pictures keep to their size in all", sum(p["type"] == "image_url" for p in y.sent[0][1]["content"]) == 2)
bold = Agent("Write the memo.", d, ["1. **CONCERN:** the bond size differs from the specification. **CHECK:** Specs/Grounding.docx 2.1, 25 mm2."])
check("a doubt in bold still counts", "bond size differs" in asyncio.run(bold.second_look("x")))

# what the work leaves unsaid comes as a list of its own
g = Agent("Write the memo.", d, ["CONCERN: the design basis: 40 psf is an old value. CHECK: the criteria, 3.2.\n**MISSING:** The two readings agree only with each other. **BASIS:** log 7, table 2.\n"
                                 "- MISSING: No calibration record is on file. BASIS: the test procedure, 4.1."])
note = asyncio.run(g.second_look("x"))
check("a gap goes to the worker as something to state, a doubt as a question", note.index("questions, not findings") < note.index("the design basis: 40 psf") < note.index("unsaid, or only implied")
      < note.index("- The two readings agree") < note.index("- No calibration record") and any("1 doubt(s) and 2 gap(s)" in x for x in g.session.logs), note[:900])
only = Agent("Write the memo.", d, ["MISSING: No calibration record is on file. BASIS: the test procedure, 4.1."])
note = asyncio.run(only.second_look("x"))
check("gaps alone are sent too, without the words on doubts", "- No calibration record" in note and "questions, not findings" not in note, note[:300])

# after the rework: an answer that was taken back is named with the request it answered
k = Agent("Write the memo.", d, ["Here they are:\n2: \"expect the wall to fail sooner\"\n9: \"no such request\""])
k.asks, k.before_review = ["State the result.", "Say what it means for the next phase."], ("the memo as it was", "Expect the wall to fail sooner.")
note = asyncio.run(k.answers_kept("The direction is unknown."))
sent = k.sent[-1][1]["content"]
check("answers kept: the requests, the version before and the one after are compared", sent.index("2. Say what it means for the next phase.") < sent.index("the memo as it was")
      < sent.index("Permission may issue on the requested date.") < sent.index("The direction is unknown."), sent[:600])
check("answers kept: the note names the request in words and drops out-of-range index",
      '- on "Say what it means for the next phase.": "expect the wall to fail sooner"' in note and "no such request" not in note and "Here they are" not in note, note)
check("answers kept: it is asked once", asyncio.run(k.answers_kept("The direction is unknown.")) == "" and len(k.sent) == 1)
late = Agent("Write the memo.", d, [], left=300); late.before_review = ("a", "b")
check("answers kept: not when the time is short", asyncio.run(late.answers_kept("c")) == "" and late.sent == [])

# which documents count as opened
t = Agent("t", d, [])
t.intake = Scan([doc("Equipment/Schedule.xlsx", copies=["Copies/Schedule.xlsx"]), doc("Contracts/Agreement.docx")])
t.note_touched({"path": "/tmp/ple_work/text/Contracts/Agreement.docx.txt"})
check("a read of a text copy marks the document opened", t.touched == {"Contracts/Agreement.docx"}, str(t.touched))
t.note_touched({"command": "grep -rni station /tmp/ple_work/text/"})
check("a search over the whole folder opens nothing", t.touched == {"Contracts/Agreement.docx"})
t.note_touched({"command": "sed -n 1,40p /tmp/ple_work/text/Copies/Schedule.xlsx.txt"})
check("a read of an identical copy marks the document opened", "Equipment/Schedule.xlsx" in t.touched)
check("opened documents are not listed as unopened", t.unopened_documents() == [])
t = Agent("t", d, [])
t.intake = Scan([doc("Standards/DPS-07_Rev2_Protection.pdf"), doc("Standards/TCS-02_Telemetry.pdf"), doc("Standards/OG-17.pdf")])
t.note_touched({"command": "cat Standards/DPS-07*.txt; ls Standards/*.pdf; grep -l relay *"})
check("a pattern that holds a part of the name opens what it fits, one that fits all opens nothing", t.touched == {"Standards/DPS-07_Rev2_Protection.pdf"}, str(t.touched))
t.intake = Scan([{**doc("a/one.pdf"), "title": "Telemetry standard for sites", "snippet": "The RTU has a battery for 8 hours."}, {**doc("a/two.pdf"), "title": "Telemetry standard, old", "snippet": "No battery is needed."},
                 {**doc("a/three.pdf"), "title": "Notes", "snippet": "The RTU has a battery for 8 hours."}])
t.note_shown("x" * 200 + "\nTelemetry standard  for sites\n...\nThe RTU has a\nbattery for 8 hours.\nTelemetry standard, old")
check("a script that printed a document opens it: its title and its best line were shown", t.touched == {"Standards/DPS-07_Rev2_Protection.pdf", "a/one.pdf"}, str(t.touched))
import config as _c
check("the review keeps an answer that the record supports", "do not ask for an answer to be withdrawn" in _c.REVIEW_PROMPT and "A doubt takes no answer away" in _c.REVIEW_NOTE)

check("a method that the task's own text gives is settled for the reviewer, the worker and the checker",
      "is modelled, calculated, counted or checked is settled" in _c.REVIEW_PROMPT and "keeps the value of that method" in _c.REVIEW_NOTE
      and "Where the task, or else its documents, give the method" in _c.SYSTEM)

check("a figure that the project's documents print stands against a standard that is not among them, for the checker and for the worker",
      any("breaks no limit and makes no fault" in v for v in vars(_c).values() if isinstance(v, str))
      and "rests on a standard or a table that is not among them, keep the documents' figure" in _c.RECHECK_NOTE)

# what the reviewer is shown: every sheet, each file once, every cut stated
import subprocess, zipfile
v = tempfile.mkdtemp(prefix="ple_view_"); os.makedirs(os.path.join(v, "output"))
start = os.path.join(v, "start"); open(start, "w").close(); os.utime(start, (time.time() - 60,) * 2)
def sheet(rows): return "<worksheet><sheetData>" + "".join("<row>" + "".join(f"<c><v>{c}</v></c>" for c in r) + "</row>" for r in rows) + "</sheetData></worksheet>"
names = ["Items", "Takeoff", "Markups"]
with zipfile.ZipFile(os.path.join(v, "output", "study.xlsx"), "w") as z:
    z.writestr("xl/workbook.xml", "<workbook><sheets>" + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="r{i}"/>' for i, n in enumerate(names, 1)) + "</sheets></workbook>")
    z.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(f'<Relationship Id="r{i}" Target="worksheets/sheet{i}.xml"/>' for i in (1, 2, 3)) + "</Relationships>")
    z.writestr("xl/worksheets/sheet1.xml", sheet([["C01", 640], ["C02", 560]]))
    z.writestr("xl/worksheets/sheet2.xml", sheet([[f"line{i}", i, i * 7] for i in range(3000)]))
    z.writestr("xl/worksheets/sheet3.xml", sheet([["bond_rate_pct", 2.5]]))
open(os.path.join(v, "output", "report.md"), "w").write("# Study\nThe recommended conveyance is a ductbank.\n")
open(os.path.join(v, "output", "model.ifc"), "w").write("ISO-10303-21;\n")
with zipfile.ZipFile(os.path.join(v, "output", "a.zip"), "w") as z:
    z.write(os.path.join(v, "output", "report.md"), "report.md"); z.writestr("notes.md", "Only in the zip.")
seen = subprocess.run([sys.executable, "-c", quality.DELIVERED_TEXT, v, start, os.path.join(v, "scratch"), "8000"], capture_output=True, text=True).stdout
check("view: a long sheet does not push out the ones after it", "bond_rate_pct | 2.5" in seen and "C02 | 560" in seen and len(seen) <= 8000, str(len(seen)))
check("view: a cut is stated", "[cut here to fit: " in seen and "line0 | 0 | 0" in seen and "line2999" not in seen)
check("view: a copy in a zip is named, not repeated", seen.count("recommended conveyance") == 1 and "(the same content as output/report.md)" in seen, seen[-400:])
check("view: what is only in the zip is shown", "Only in the zip." in seen)
check("view: a model with nothing in it says so", "=== output/model.ifc\nIFC file with no element in it" in seen, seen[-500:])
open(os.path.join(v, "output", "photo.png"), "wb").write(b"\x89PNG\r\n\x1a\n" + bytes(40))
seen = subprocess.run([sys.executable, "-c", quality.DELIVERED_TEXT, v, start, os.path.join(v, "scratch"), "8000"], capture_output=True, text=True).stdout
check("view: a file with no text is named", "=== output/photo.png\n(48 bytes; its content is not text" in seen, seen[-500:])
whole = subprocess.run([sys.executable, "-c", quality.DELIVERED_TEXT, v, start, os.path.join(v, "scratch"), "200000"], capture_output=True, text=True).stdout
check("view: with room nothing is cut", "line2999" in whole and "[cut here" not in whole)

# the evaluator keeps 100 KB of a command's output, a head and a tail, and stderr comes back with it
class Evaluator:
    instruction, workdir = "", v
    async def exec(self, command, timeout_sec=120):
        r = subprocess.run(["bash", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out, cut = r.stdout, len(r.stdout) > 100_000
        if cut: out = out[:66_666] + b"\n... [output cut] ...\n" + out[-33_000:]
        return {"output": out.decode("utf-8", "replace"), "exit_code": r.returncode, "timed_out": False, "truncated": cut}
    async def read_file(self, path): return open(path, "rb").read()
    def time_left(self): return 9000
    async def log(self, m): pass
with open(os.path.join(v, "output", "long.csv"), "w") as f: f.writelines(f"row {i} \u2264 40 %\n" for i in range(5500))
a = Agent("", v, []); a.session = Evaluator()
marks = quality.START_MARK, quality.DELIVERED_PATH
quality.START_MARK, quality.DELIVERED_PATH = start, os.path.join(v, "delivered.txt")
view = asyncio.run(a.delivered_text(170_000))
check("view: a long one arrives whole, not with its middle cut", len(view.encode()) > 100_000 and "[output cut]" not in view and "[cut here" not in view and all(f"row {i} " in view for i in range(5500)) and "bond_rate_pct | 2.5" in view, str(len(view)))
quality.DELIVERED_TEXT, kept = "import sys; sys.stderr.write('MuPDF error: syntax'); print('=== output/a.pdf')", quality.DELIVERED_TEXT
check("view: a library's warning stays out of it", asyncio.run(a.delivered_text(5000)).strip() == "=== output/a.pdf")
quality.DELIVERED_TEXT = kept
quality.START_MARK, quality.DELIVERED_PATH = marks

# the hook in the finish check
class Gate(Agent):
    async def missing_outputs(self): return []
    def output_lines(self, missing): return []
    async def code_faults(self, **_k): self.check_notes = []; return []
    async def claimed_missing(self, text, known=()): return []
    def open_todo(self): return []
g = Gate("Write a memo.", d, ["CONCERN: the supply of the RTU is not shown. CHECK: the one-line drawing.", "NONE"])
g.finish_rounds, g.checked_at, g.last_check = 1, -1, []
note = asyncio.run(g.finish_note("All done."))
check("a clean finish check hands over the reviewer's doubts", "supply of the RTU" in note, note[:200])
check("the finish note count is not used up by the second look", g.finish_rounds == 1)
again = asyncio.run(g.finish_note("All done, rechecked."))
check("after the second look the answer stands, once it is compared with the one before", again == "" and [m[0]["content"][:12] for m in g.sent] == ["You are a se", "Two versions"], str([m[0]["content"][:30] for m in g.sent]))
# a model that finishes early answers the early-finish prompt without a tool: the second look still runs
early = Gate("Write a memo.", d, ["CONCERN: the date comes from the requester's own message. CHECK: the contract clause."])
early.finish_rounds, early.checked_at, early.last_check = 1, early.tool_calls_run, []
note = asyncio.run(early.finish_note("Rechecked; the answer stands."))
check("an early finish answered without a tool still gets the second look", "requester's own message" in note, note[:160])
kept = Gate("Write a memo.", d, ["CONCERN: the date is not shown. CHECK: the contract clause."])
kept.finish_rounds, kept.checked_at, kept.last_check = 1, kept.tool_calls_run, ["a placeholder is left in the memo"]
kept.replies.append("NONE")
note = asyncio.run(kept.finish_note("The task allows it."))
check("a file fault that the model leaves in place does not hold up the reviewer", "the date is not shown" in note, note[:160])
check("and the reviewer is asked once", asyncio.run(kept.finish_note("Done.")) == "" and asyncio.run(kept.finish_note("Done now.")) == ""
      and sum("senior engineer" in m[0]["content"] for m in kept.sent) == 1 and len(kept.sent) == 2, str(len(kept.sent)))
spent = Gate("Write a memo.", d, ["CONCERN: should never be asked. CHECK: nothing.", "NONE"])
spent.finish_rounds, spent.checked_at, spent.last_check = 2, -1, []
note = asyncio.run(spent.finish_note("Done."))
check("with the check rounds used up and nothing found, the second look still runs once", "should never be asked" in note and asyncio.run(spent.finish_note("Done.")) == "")
faulty = Gate("Write a memo.", d, ["CONCERN: should never be asked. CHECK: nothing."])
faulty.finish_rounds, faulty.checked_at, faulty.last_check, faulty.start_rounds = 0, -1, [], 0
async def one_fault(self, **_k): self.check_notes = []; return ["a placeholder is left in the memo"]
faulty.code_faults = one_fault.__get__(faulty)
note = asyncio.run(faulty.finish_note("done"))
check("faults found by the checks go first, with no second look", "placeholder" in note and faulty.sent == [] and not faulty.reviewed)

print(f"\n{sum(res)}/{len(res)} passed")
raise SystemExit(0 if all(res) else 1)
