"""The system prompt, the reviewer's prompt, the task folder pattern and the intake's reference
documents (review D3, D5, D8). No model, no network."""
import json, os, re, sys

HARNESS = os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HARNESS)
os.environ.setdefault("MODEL_API_KEY", "x")
import config, intake
from stages import intake as stage_intake

res = []
def check(name, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))

# --- the worker's prompt: read and compute before writing; gaps are marked, never invented
fields = dict(workdir="/filesystem/task", folder_note=config.FOLDER_NOTE, mcp="", vision="", ledger="", sheets="")
keys = set(re.findall(r"(?<!{){(\w+)}(?!})", config.SYSTEM))
system = config.SYSTEM.format(**{k: fields.get(k, "") for k in keys})
check("prompt: formats with the task folder", "each command starts in /filesystem/task, the task folder" in system, system[:200])
check("prompt: plan, read, search, compute", all(w in system for w in ("Plan before you write", "read the project documents",
      "search the reference documents", "Compute every number with code")))
check("prompt: never invent; mark a gap with UNRESOLVED", "Never invent a value, a row or a result" in system
      and "UNRESOLVED(<what is missing>)" in system)
check("prompt: no write-before-reading lines", "limit initial discovery" not in system and "Do not reread the task instructions" not in system)
check("prompt: scripts go to the scratch folder", config.SCRATCH_DIR in system)
check("prompt: the markers are replaced before the end", "Replace every UNRESOLVED marker" in system)
check("prompt: a zip holds the listed files where the task says", "a zip holds the files the task lists" in system)
check("draft note: derived values and markers, never invented ones", "UNRESOLVED(<what is missing>)" in config.DRAFT_NOTE
      and "never an invented" in config.DRAFT_NOTE)

# --- the reviewer's prompt names the task folder and asks for evidence
keys = set(re.findall(r"(?<!{){(\w+)}(?!})", config.REVIEW_SYSTEM))
review = config.REVIEW_SYSTEM.format(**{k: fields.get(k, "") for k in keys})
check("review prompt: formats with the task folder", "/filesystem/task, the task folder" in review)
check("review prompt: looks for invented values", "invented rather than derived" in review and "UNRESOLVED" in review)
check("review prompt: asks for the command and its output as evidence", "the command you ran and the output that shows it" in review)

# --- the task folder, as the instructions write it
for text, want in [
    ("You are working in `/filesystem/final_batch4__x__blind`. Read `task.md` there first.", "/filesystem/final_batch4__x__blind"),
    ("You're working in the folder `/data/job7`.", "/data/job7"),
    ("Your working directory is `/srv/task`.", "/srv/task"),
    ("The task folder is `/filesystem/p1/`.", "/filesystem/p1/"),
]:
    got = [m.group(1) for p in stage_intake.TASK_FOLDER for m in [p.search(text)] if m]
    check(f"task folder pattern: {text[:40]}", got[:1] == [want], str(got))
check("task folder pattern: a path in passing is not the folder",
      not any(p.search("Write the report to `/filesystem/out/report.md`.") for p in stage_intake.TASK_FOLDER))

# --- the intake: long standards are reference material, searched rather than read whole
index = {"docs": [
    {"path": "criteria/UFC_3-501-01.pdf", "chars": 900000, "score": 60.0, "hits": ["voltage drop"], "passage": "x", "title": "t", "copies": [], "cut": True},
    {"path": "project/schedules/loads.xlsx", "chars": 8000, "score": 20.0, "hits": ["circuit"], "passage": "x", "title": "t", "copies": [], "cut": False},
    {"path": "project/memo.pdf", "chars": 3000, "score": 9.0, "hits": ["ambient"], "passage": "x", "title": "t", "copies": [], "cut": False},
    {"path": "library/handbook.pdf", "chars": 20000, "score": 30.0, "hits": ["ampacity"], "passage": "x", "title": "t", "copies": [], "cut": False},
], "other": [], "scanned": []}
old = intake.Intake(json.dumps(index), 8)
check("intake: by default every document is alike", not any(d.get("reference") for d in old.docs)
      and [d["path"] for d in old.key][0] == "criteria/UFC_3-501-01.pdf")
new = intake.Intake(json.dumps(index), 2, config.RANK_NORM_CHARS, (config.REFERENCE_CHARS, config.REFERENCE_FOLDERS))
kinds = {d["path"]: d["reference"] for d in new.docs}
check("intake: a long standard and a library folder are reference material", kinds["criteria/UFC_3-501-01.pdf"]
      and kinds["library/handbook.pdf"] and not kinds["project/schedules/loads.xlsx"], str(kinds))
check("intake: the project documents lead the key list", [d["path"] for d in new.key][:2] == ["project/schedules/loads.xlsx", "project/memo.pdf"],
      str([d["path"] for d in new.key]))
check("intake: reference documents are not counted unread", all(not d["reference"] for d in new.unread()), str([d["path"] for d in new.unread()]))
check("intake: the note says to search reference documents", "[reference: search it] criteria/UFC_3-501-01.pdf" in new.note())

# the documents the task names come first among the key documents
named = intake.Intake(json.dumps(index), 2, config.RANK_NORM_CHARS, (config.REFERENCE_CHARS, config.REFERENCE_FOLDERS),
                      ["memo.pdf"])
check("intake: a document the task names leads the key list", [d["path"] for d in named.key][0] == "project/memo.pdf",
      str([d["path"] for d in named.key]))

# --- the audit's unread list: the project documents with their matching lines, never the standard
class _A(stage_intake.Intake):
  pass
agent = _A()
agent.intake = new
listing = agent.audit_unread()
check("audit unread: project documents with their matching lines", "project/schedules/loads.xlsx" in listing
      and "project/memo.pdf" in listing and "matching lines" in listing, listing[:300])
check("audit unread: the standard is not demanded", "UFC_3-501-01" not in listing)
new.opened |= {"project/schedules/loads.xlsx", "project/memo.pdf"}
check("audit unread: nothing once they are read", agent.audit_unread() == "")

# --- the inventory: every file by folder, output/ left out, bounded with counts per folder
import atexit, shutil, subprocess, tempfile
d = tempfile.mkdtemp(prefix="ple_test_")
atexit.register(shutil.rmtree, d, True)
for rel in ["task.md", "project/specs/a.pdf", "project/specs/b.pdf", "project/drawings/E-1.dxf", "library/std.pdf", "output/old.zip"]:
    os.makedirs(os.path.dirname(os.path.join(d, rel)) or d, exist_ok=True)
    open(os.path.join(d, rel), "w").write("x")
def inventory(limit):
    cmd = f"python3 - {d} {limit} <<'PLE_INVENTORY'\n{stage_intake.INVENTORY_SCRIPT}\nPLE_INVENTORY"
    return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True).stdout
inv = inventory(14000)
check("inventory: every file, grouped by folder", all(x in inv for x in ("project/specs/ (2)", "a.pdf", "E-1.dxf", "library/", "task.md")), inv)
check("inventory: output/ is left out", "old.zip" not in inv)
for i in range(40):
    open(os.path.join(d, "project", "specs", f"section_{i:02d}_long_name.pdf"), "w").write("x")
small = inventory(700)
check("inventory: over its bound, a count for every folder", len(small) < 900 and "project/specs/: 42 files" in small
      and "project/drawings/: 1 file" in small and "library/: 1 file" in small, small)

# --- the task folder of the 29 dev tasks, where present: the 12 that name one, and none of the others
import glob
FOLDER_TASKS = {"cooling-water-flush-plan", "data-hall-device-takeoff", "division-26-specifications", "eor-review-corrections",
                "foundation-strategy", "frame-extension-method", "heat-rejection-life-cycle-cost", "lv-cable-sizing",
                "mv-conveyance-study", "roof-deck-design", "seismic-diaphragm-shear", "wind-diaphragm-shear"}  # test-only expectation
dev = glob.glob(os.path.join(HARNESS, "..", "ple", "runs", "base29-gptoss", "tasks", "*", "instruction.md"))
if dev:
    named_folder = {os.path.basename(os.path.dirname(f)) for f in dev
                    if any(p.search(open(f).read()) for p in stage_intake.TASK_FOLDER)}
    check("task folder: exactly the 12 dev tasks that name one", named_folder == FOLDER_TASKS,
          str(sorted(named_folder ^ FOLDER_TASKS)))

print(f"\n{sum(res)}/{len(res)} passed")
raise SystemExit(0 if all(res) else 1)
