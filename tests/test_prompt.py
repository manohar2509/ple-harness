"""The system prompt, the task folder pattern and the intake's reference documents. No model, no network."""
import json, os, re, sys

HARNESS = os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HARNESS)
os.environ.setdefault("MODEL_API_KEY", "x")
import config, intake
from stages import intake as stage_intake

res = []
def check(name, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))

# --- the worker's prompt: short, and about the work the graders score
fields = dict(workdir="/filesystem/task", folder_note=config.FOLDER_NOTE, image_tool=", view_image", mcp=config.MCP_DIRECT,
              vision=config.VISION_HINT, solids="", objective="", minutes=240, register=config.REGISTER_HINT,
              limits=config.LIMITS_HINT.replace("{{", "{").replace("}}", "}"))
keys = set(re.findall(r"(?<!{){(\w+)}(?!})", config.SYSTEM))
check("prompt: exactly the fields the harness fills", keys == set(fields), str(sorted(keys)))
system = config.SYSTEM.format(**fields)
check("prompt: no field left unfilled", not re.search(r"(?<!{){\w+}(?!})", system))
check("prompt: formats with the task folder", "each command starts in /filesystem/task, the task folder" in system, system[:200])
check("prompt: the tools it names", "bash" in system and "view_image" in system and "todo" in system)
check("prompt: read the task and its files first, and the whole section around a hit", "Read the task and every file it points to" in system
      and "/tmp/ple_work/text/<path>.txt" in system and "own documents whole" in system
      and "read the whole section around each hit" in system)
check("prompt: the governing revision", "work from the governing one" in system)
check("prompt: a checklist of deliverables and requirements", "Keep a checklist with the todo tool" in system
      and "each requirement of the task and its governing documents" in system)
check("prompt: compute with code, never invent, no placeholders", "Compute every number with code" in system
      and "Never invent a value" in system and "leave a placeholder, TODO or blank in a deliverable" in system)
check("prompt: write deliverables early, where and as the task asks", "Write each deliverable early" in system
      and "member names and folders" in system)
check("prompt: a template is copied and filled, not rewritten", "edit a copy of it at the deliverable's path" in system
      and "fill every blank" in system)
check("prompt: register rows cite document and clause", "its governing document" in system and "the clause as that document numbers it" in system)
check("prompt: the task's own register limits are respected", "Stay within any limit the task sets" in system and "60 to 200" not in system)
check("prompt: absence is searched before it is claimed", "Before you conclude that something is absent, search for it" in system)
check("prompt: an unknown outcome is checked before a repeat", "error[unknown outcome]" in system)
check("prompt: vision and MCP notes appear when given", config.VISION_HINT.strip() in system and "acts on the task's application" in system)
check("prompt: the final reply is complete and graded", "That reply is graded with your files" in system
      and "not as a list of your last changes" in system)
check("prompt: register values stand in plain digits, beside the document's title and file", "plain digits (310000, not $310,000)" in system
      and "then the file name in brackets" in system)
check("prompt: the limits checker opens the delivered files and leaves nothing out quietly", config.LIMITS_PATH in system
      and "opens the delivered files themselves" in system and '{"item", "words"}' in system and "stricter reading" in system)
check("prompt: live formulas are kept and recalculated with LibreOffice", "unless the task asks for live formulas" in system
      and "recalculate the workbook with LibreOffice" in system)
check("prompt: time is shown", "about 240 minutes" in system)
with_solids = config.SYSTEM.format(**{**fields, "solids": config.SOLIDS_HINT})
check("prompt: a 3D model free of clashes gets the contact test and a real gap", "/tmp/ple_work/contacts.py" in with_solids
      and "leave a real gap of 1 to 3 mm" in with_solids and "contacts.py" not in system and len(config.SOLIDS_HINT) < 900)
hint = config.OBJECTIVE_HINT.format(quote="Lowest cost wins.")
check("prompt: a scored quantity asks for several designs and for its total", "several clearly different designs" in hint
      and '{"objective": "what the task counts", "value": 1234.5, "unit": "m", "better": "lower"}' in hint and "Lowest cost wins." in hint
      and "objective" not in system and len(hint) < 850, str(len(hint)))
check("prompt: delivered drawings are looked at", "Look at each drawing, figure and PDF you deliver" in system)
# the caps were raised on 31 Dec 2026 for one rule: a row for a changed arrangement, and a range from one source
# the note on the task's applications is only in the prompt of a task that has them
check("prompt: short", len(system) - len(config.MCP_APPS) < 7300, str(len(system)))
check("prompt: the applications note is short and in the prompt", len(config.MCP_APPS) < 260 and config.MCP_APPS in system
      and config.MCP_APPS in config.MCP_CATALOG, str(len(config.MCP_APPS)))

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
check("intake: the note says to search reference documents", "[reference: search it] criteria/UFC_3-501-01.pdf" in new.note())

# the documents the task names come first among the key documents
named = intake.Intake(json.dumps(index), 2, config.RANK_NORM_CHARS, (config.REFERENCE_CHARS, config.REFERENCE_FOLDERS),
                      ["memo.pdf"])
check("intake: a document the task names leads the key list", [d["path"] for d in named.key][0] == "project/memo.pdf",
      str([d["path"] for d in named.key]))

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

check("prompt: cut-off dates, stored values, read-back, rules both ways, one row a requirement",
      all(x in system for x in (
          "Keep to the date and the scope", "#REF!", "#NAME?", "read back what it left", "Test coverage both ways",
          "nothing is where none may be", "as the document states it, never a result you computed",
          "a limit met but not registered usually counts as missed", '"cannot be verified" settles nothing')), system)
check("config: timeout split, efforts, limits margin, file arg cap",
      config.client.timeout.connect == 30.0 and config.client.timeout.read == 1200.0
      and config.client.timeout.write == 60.0 and config.client.timeout.pool == 30.0
      and config.LIMITS_MIN_SEC == 900 and config.LIMITS_RUN_SEC == 420
      and config.FINISH_MARGIN_SEC == 300 and config.FILE_ARGUMENT_BYTES == 6_000_000
      and not hasattr(config, "AUDIT_EFFORT")
      and config.NOTES_EFFORT == (config.SIDE_EFFORT and "medium"))
check("config: SUMMARY_PROMPT preserves receipts, paths, cutoffs and exclusions",
      all(x in config.SUMMARY_PROMPT for x in (
          "/tmp/ple_work/limits.py", "/tmp/ple_work/saved/",
          "MCP mutation receipts", '`"as of"` cutoff dates', "out-of-scope exclusions",
      )))
check("config: the independent check starts with limits, the task's rules and exceptions",
      all(x in " ".join(config.RECHECK_PROMPT.split()) for x in (
          "first the limits on what is built", "openings, gaps and edges where nothing may stand", "each exception that the worker allowed",
          "across a limit or a whole number")) and "10 % of the scored" in " ".join(config.RECHECK_NOTE.split()))
check("config: REVIEW_NOTE and REVIEW_GAPS request complete replacement answer",
      "Then reply with your complete final answer: it replaces the earlier one." in config.REVIEW_NOTE
      and "Then reply with your complete final answer: it replaces the earlier one." in config.REVIEW_GAPS)
check("config: KEPT_PROMPT and KEPT_NOTE exclude cutoff/scope/fabricated removals",
      all(x in config.KEPT_PROMPT for x in ("out of scope", "separate review", '"as of" cutoff date', "fabricated without basis"))
      and all(x in config.KEPT_NOTE for x in ("out of scope", "separate review", '"as of" cutoff date', "fabricated without basis")))

# --- FILE_NAME extensions and EMPTY_BINARY_WRITE false positive guard
from core.util import named_outputs
for ext in ("fcstd", "dwg", "step", "stp", "stl", "obj", "ply", "svg", "xlsm", "docm", "pptm"):
    got = named_outputs(f"Write `output/model.{ext}`.")
    check(f"FILE_NAME tracks .{ext}", got == [f"output/model.{ext}"], str(got))
check("EMPTY_BINARY_WRITE ignores .pdf.txt false positive",
      bool(config.EMPTY_BINARY_WRITE.search('echo "hi" > /tmp/foo.pdf'))
      and not bool(config.EMPTY_BINARY_WRITE.search('echo "hi" > /tmp/foo.pdf.txt')))

# --- PDF_RENDER clamps DPI <= 600 and -W/-H >= 1 without crashing on missing pdfinfo
import shutil as _sh
pdf_tmp = tempfile.mkdtemp(prefix="ple_pdf_")
atexit.register(_sh.rmtree, pdf_tmp, True)
fake_bin = os.path.join(pdf_tmp, "bin")
os.makedirs(fake_bin)
args_log = os.path.join(pdf_tmp, "args.txt")
open(os.path.join(fake_bin, "pdfinfo"), "w").write(
    "#!/bin/sh\nif [ \"$1\" = \"-f\" ]; then echo 'Page    1 size: 612 x 792 pts'; else echo 'Pages: 1'; fi\n"
)
open(os.path.join(fake_bin, "pdftoppm"), "w").write(
    f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {args_log}\n"
)
os.chmod(os.path.join(fake_bin, "pdfinfo"), 0o755)
os.chmod(os.path.join(fake_bin, "pdftoppm"), 0o755)
# Block pymupdf/fitz so the poppler fallback runs, and give a tiny region crop
block_py = os.path.join(pdf_tmp, "sitecustomize.py")
open(os.path.join(pdf_tmp, "pymupdf.py"), "w").write("raise ImportError('forced fallback')\n")
open(os.path.join(pdf_tmp, "fitz.py"), "w").write("raise ImportError('forced fallback')\n")
env_pdf = {**os.environ, "PATH": fake_bin + ":" + os.environ.get("PATH", ""), "PYTHONPATH": pdf_tmp}
proc = subprocess.run([sys.executable, "-c", config.PDF_RENDER, "x.pdf", "1", os.path.join(pdf_tmp, "out.png"), "2000", "0.1", "0.1", "0.1", "0.1"],
                      capture_output=True, text=True, env=env_pdf)
ppm_args = open(args_log).read().splitlines() if os.path.exists(args_log) else []
r_val = float(ppm_args[ppm_args.index("-r") + 1]) if "-r" in ppm_args else -1
w_val = int(ppm_args[ppm_args.index("-W") + 1]) if "-W" in ppm_args else -1
h_val = int(ppm_args[ppm_args.index("-H") + 1]) if "-H" in ppm_args else -1
check("PDF_RENDER clamps tiny crop DPI<=600 and W/H>=1", proc.returncode == 0 and r_val <= 600.0 and w_val >= 1 and h_val >= 1,
      f"rc={proc.returncode} r={r_val} W={w_val} H={h_val} err={proc.stderr}")
os.unlink(os.path.join(fake_bin, "pdfinfo"))
proc2 = subprocess.run([sys.executable, "-c", config.PDF_RENDER, "x.pdf", "1", os.path.join(pdf_tmp, "out.png"), "2000", "0", "0", "1", "1"],
                       capture_output=True, text=True, env=env_pdf)
check("PDF_RENDER handles missing pdfinfo safely", proc2.returncode == 0 and "WHOLE" in proc2.stdout, f"rc={proc2.returncode} out={proc2.stdout} err={proc2.stderr}")

print(f"\n{sum(res)}/{len(res)} passed")
raise SystemExit(0 if all(res) else 1)
