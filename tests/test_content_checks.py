"""The content checks: what a zip the task lists is to hold, placeholder forms, repeated rows,
near-empty reports, paths shown relative to the task folder. No model, no network."""
import glob, io, json, os, subprocess, sys, tempfile, time, zipfile, zlib

HARNESS = os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HARNESS)
import checks

res = []
def check(name, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))

# --- the zip's list, read from the instruction's own words
WIND = """Write **`output/submission.zip`** containing exactly these five files (blank templates for the two
workbooks are in `templates/`):

**1. `lateral_schedule.xlsx`** — nine worksheets.

* `DeckZones`: one row per deck zone.

**2. `diaphragm_plan.dxf`** — the plan view drawings.

**3. `constraint_register.xlsx`** — sheet `Register`.

**4. `calculations.pdf`** — the calculation package.

**5. `design_basis.md`** — the design basis narrative.
"""
spec = checks.archive_specs(WIND)
check("zip list: bold numbered items, a count and 'exactly'", len(spec) == 1 and spec[0]["members"] == [
    "lateral_schedule.xlsx", "diaphragm_plan.dxf", "constraint_register.xlsx", "calculations.pdf", "design_basis.md"]
    and spec[0]["count"] == 5 and spec[0]["exact"] and spec[0]["sure"], str(spec))

LV = """### 1. `wire_schedule.csv`

* `size` and `egc_size` are trade sizes.

### 2. `calc_book.xlsx`

text

Write `output/submission.zip` (at most 25 MB and 200 files) containing the two files above and
the register below, three files at the top level.

### 3. `constraint_register.xlsx` — the code-compliance matrix
"""
spec = checks.archive_specs(LV)
check("zip list: items before and after the sentence, a size limit is not a count", spec and spec[0]["members"] == [
    "wire_schedule.csv", "calc_book.xlsx", "constraint_register.xlsx"] and spec[0]["count"] == 3 and spec[0]["root"], str(spec))

SEISMIC = """Write these five files, then zip them (no enclosing folder) to `output/submission.zip`:

| file | what it is |
|---|---|
| `design_record.json` | the design |
| `diaphragm_plan.dxf` | the plans |
| `seismic_calculations.xlsx` | the calculations |
| `constraint_register.xlsx` | the register |
| `design_basis.md` | the narrative |
"""
spec = checks.archive_specs(SEISMIC)
check("zip list: a table after 'zip them', the count before it", spec and len(spec[0]["members"]) == 5
      and spec[0]["count"] == 5 and spec[0]["root"] and spec[0]["sure"], str(spec))

DIV = """`output/submission.zip` containing:

1. `specs/`: one `.docx` per section.
2. `design_basis.xlsx`: the workbook.
"""
spec = checks.archive_specs(DIV)
check("zip list: a folder member", spec and spec[0]["members"] == ["specs/", "design_basis.xlsx"], str(spec))
PER = "Produce `output/submission.zip` containing, for **each** of the three plants P:\n\n1. `CT_P.dxf` — x\n2. `CALC_P.xlsx` — y\n"
spec = checks.archive_specs(PER)
check("zip list: names that are patterns, one per item, are marked so", spec and spec[0]["per_item"], str(spec))
INLINE = "Write `output/submission.zip` containing `study.xlsx` and the report at the zip root. Use the sheet names."
spec = checks.archive_specs(INLINE)
check("zip list: a name in the sentence itself", spec and spec[0]["members"] == ["study.xlsx"] and spec[0]["root"], str(spec))
MILESTONE = "Write a first COMPLETE version of `output/submission.zip` within your first ~100 steps, then iterate on it."
check("a milestone sentence is not a zip list", checks.archive_specs(MILESTONE) == [])
check("no zip, no list", checks.archive_specs("Write `output/report.md` with the results.") == [])

# the 29 dev instructions, where present: every package task parses
tasks = glob.glob(os.path.join(HARNESS, "..", "ple", "runs", "base29-gptoss", "tasks", "*", "instruction.md"))
if tasks:
    parsed = {os.path.basename(os.path.dirname(f)): checks.archive_specs(open(f).read()) for f in tasks}
    with_zip = {k: v for k, v in parsed.items() if v}
    check("dev tasks: each zip list read has members or a layout rule", all(v[0]["members"] or v[0]["root"] for v in with_zip.values()),
          f"{len(with_zip)} of {len(parsed)} tasks list a zip")
    wind = parsed.get("wind-diaphragm-shear")
    if wind:
        check("dev tasks: wind's five files", wind[0]["count"] == 5 and len(wind[0]["members"]) == 5)

# --- the checks themselves, in a workspace with a task folder inside it
import atexit, shutil
MADE = []  # the folders these tests make, removed when they end
atexit.register(lambda: [shutil.rmtree(p, ignore_errors=True) for p in MADE])

def workspace():
    d = tempfile.mkdtemp(prefix="ple_test_")
    task = os.path.join(d, "task")
    os.makedirs(os.path.join(task, "output"))
    MADE.extend([d, tempfile.mkdtemp(prefix="ple_test_")])
    start = os.path.join(MADE[-1], "start")
    open(start, "w").close()
    os.utime(start, (time.time() - 10, time.time() - 10))
    return d, task, start

def run(d, start, instruction, task_root="", content=True):
    cmd = checks.command(d, start, instruction, False, task_root, content)
    cmd = cmd.replace(checks.START_MANIFEST, "/nonexistent/start_manifest.json").replace("> " + checks.REPORT_PATH, "")
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, cwd=d)
    return json.loads(out.stdout.strip().splitlines()[-1]) if out.stdout.strip() else ["NO OUTPUT: " + out.stderr[-500:]]

def write_zip(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)

def pdf_with(text):
    stream = zlib.compress(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
    body = (b"%PDF-1.4\n1 0 obj <</Type /Catalog /Pages 2 0 R>> endobj\n2 0 obj <</Type /Pages /Kids [3 0 R] /Count 1>> endobj\n"
            b"3 0 obj <</Type /Page /Parent 2 0 R /Contents 4 0 R>> endobj\n4 0 obj <</Length " + str(len(stream)).encode()
            + b" /Filter /FlateDecode>>\nstream\n" + stream + b"\nendstream\nendobj\ntrailer <</Root 1 0 R>>\n%%EOF\n")
    return body

INSTR = ("You are working in `/x`.\n\nWrite `output/submission.zip` containing exactly these three files at the archive root:\n\n"
         "1. `schedule.csv` — one row per circuit.\n2. `calcs.pdf` — the calculation package.\n3. `basis.md` — the design basis.\n")
d, task, start = workspace()
rows = "circuit,size,length_ft,vd_pct\n" + "".join(f"C{i},4/0,100,2\n" for i in range(1, 9))
write_zip(os.path.join(task, "output", "submission.zip"), {"output/schedule.csv": rows, "basis.md": "| Kzt | (computed) | TS-1 |\n"})
r = run(d, start, INSTR, task)
check("zip: a member the task lists is reported missing", any("missing from it: calcs.pdf" in x for x in r), str(r)[:400])
check("zip: a member inside a folder is reported, the root is wanted", any("schedule.csv is at output/schedule.csv" in x for x in r))
check("paths are shown relative to the task folder", any(x.startswith("output/submission.zip:") for x in r))
check("placeholder value in a table cell", any("basis.md" in x and "(computed)" in x for x in r))
check("rows that repeat one another are a note, not a fault", any(x.startswith("CHECK: ") and "all 8 data rows" in x for x in r))
check("a note is worded without fault words", not any(x.startswith("CHECK: ") and checks.re.search(r"missing|empty|invalid|error|placeholder", x) for x in r if "rows" in x))

d, task, start = workspace()
good_rows = "circuit,size,length_ft,vd_pct\n" + "".join(f"C{i},{s},{l},{v}\n" for i, (s, l, v) in enumerate(
    [("4/0", 120, 1.9), ("2", 85, 1.2), ("1/0", 140, 2.4), ("6", 40, 0.8), ("250", 210, 2.8), ("4", 66, 1.1)], 1))
long_text = " ".join(f"Line {i}: the demand of circuit C{i % 6 + 1} is computed from the panel schedule and NEC 220." for i in range(60))
write_zip(os.path.join(task, "output", "submission.zip"), {"schedule.csv": good_rows, "calcs.pdf": pdf_with(long_text),
                                                          "basis.md": "Kzt = 1.0 from TS-1, Section 3.\nThe load (from survey) is 12 psf.\n"})
r = run(d, start, INSTR, task)
check("a clean package passes the content checks", r == [], str(r)[:400])

d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {"schedule.csv": good_rows, "calcs.pdf": pdf_with("Calcs"),
                                                          "basis.md": "Kzt: UNRESOLVED(Kzt from the topographic study)\n", "extra.txt": "x"})
r = run(d, start, INSTR, task)
check("a nearly empty PDF is a fault", any("calcs.pdf" in x and "nearly empty" in x for x in r), str(r)[:300])
check("an UNRESOLVED marker is a fault", any("UNRESOLVED marker" in x for x in r))
check("an extra file in an 'exactly' zip is reported", any("also holds: extra.txt" in x for x in r))

d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {"schedule.csv": good_rows, "calcs.pdf": pdf_with(long_text), "basis.md": "ok " * 20})
r = run(d, start, INSTR, task, content=False)
check("CONTENT_CHECKS off: no member check", not any("missing from it" in x for x in r), str(r)[:200])

d, task, start = workspace()
open(os.path.join(task, "output", "results.csv"), "w").write("item,value\nA,TBC\nB,nan\nC,(from survey)\nD,4\n")
open(os.path.join(task, "output", "notes.md"), "w").write("PLACEHOLDER\nThe AcDbPlaceHolder class is fine.\nsample_point_tag is a column.\n")
r = run(d, start, "You are working in `/x`. Write `output/results.csv` and `output/notes.md`.", task)
check("placeholder cells in a CSV", any("results.csv" in x and "TBC" in x and "nan" in x and "(from survey)" in x for x in r), str(r)[:300])
check("PLACEHOLDER in capitals, but not a DXF class name", any("notes.md" in x and "PLACEHOLDER" in x for x in r)
      and not any("AcDbPlaceHolder" in x for x in r))

d, task, start = workspace()
dxf = ["0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "2", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
for i in range(1, 9):
    dxf += ["0", "TEXT", "8", "0", "10", "0", "20", str(i), "1", f"C{i} 4/0 CU 100ft 80A"]
dxf += ["0", "ENDSEC", "0", "EOF"]
open(os.path.join(task, "output", "plan.dxf"), "w").write("\n".join(dxf) + "\n")
r = run(d, start, "You are working in `/x`. Write `output/plan.dxf`.", task)
check("drawing text rows that differ only in their first word are a note", any(x.startswith("CHECK: ") and "first word" in x for x in r), str(r)[:300])

# --- the items a table is to list one row each for
check("item names from 'one row per'", checks.entity_nouns(
    "1. `plan.csv` — one row per circuit and stage.\n2. `reg.csv`: one row per requirement you applied.\n"
    "* `Piers`: one row per **pier** — x\nsheets (one record per row)") == ["circuit", "requirement", "pier"],
    str(checks.entity_nouns("one row per circuit and stage. one row per requirement you applied. one row per **pier** — x")))
COVER = "You are working in `/x`.\n\nWrite `output/plan.csv`, one row per circuit and stage."
d, task, start = workspace()
os.makedirs(os.path.join(task, "schedules"))
open(os.path.join(task, "schedules", "tie_ins.csv"), "w").write(
    "Tag,Circuit Designation,Circuit Description\n" + "".join(f"TI-{i},C{i},loop {i} supply\n" for i in range(1, 7)))
os.utime(os.path.join(task, "schedules", "tie_ins.csv"), (time.time() - 100, time.time() - 100))
open(os.path.join(task, "output", "plan.csv"), "w").write(
    "circuit_id,stage,flow_gpm\nC1,FLUSH,120\nC1,RINSE,95\nC2,FLUSH,80\n")
r = run(d, start, COVER, task)
check("a table that covers 2 of the 6 listed circuits is a note", any(x.startswith("CHECK: ") and "2 of the 6 circuit IDs" in x
      and "C3, C4, C5, C6" in x and "schedules/tie_ins.csv" in x for x in r), str(r)[:400])
open(os.path.join(task, "output", "plan.csv"), "w").write(
    "circuit_id,stage,flow_gpm\n" + "".join(f"C{i},FLUSH,{100 + i}\n" for i in range(1, 7)))
r = run(d, start, COVER, task)
check("a table that covers every listed circuit is clean", r == [], str(r)[:300])
open(os.path.join(task, "schedules", "loads.csv"), "w").write("circuit,load_a\n" + "".join(f"B-0{i},{10 + i}\n" for i in range(1, 7)))
os.utime(os.path.join(task, "schedules", "loads.csv"), (time.time() - 100, time.time() - 100))
open(os.path.join(task, "output", "plan.csv"), "w").write("circuit,size\n" + "".join(f"X{i},{i}\n" for i in range(1, 7)))
r = run(d, start, COVER, task)
check("invented IDs, where the source column has the same name, are a note", any(
    "none of the 6 IDs in column circuit appear in schedules/loads.csv" in x for x in r), str(r)[:400])

# --- replay on the saved run-14 deliverables, where present (no model, no cost)
RUN = os.path.join(HARNESS, "..", "ple", "runs", "real14-gptoss", "attempt1", "jobs", "dev")
TASKS = os.path.join(HARNESS, "..", "ple", "runs", "base29-gptoss", "tasks")
def replay(task_name):
    job = (glob.glob(os.path.join(RUN, task_name + "__*")) or [None])[0]
    if not job or not os.path.isdir(os.path.join(job, "deliverables", "files")):
        return None
    zips = glob.glob(os.path.join(job, "deliverables", "files", "**", "output", "submission.zip"), recursive=True)
    if not zips:
        return None
    d, task, start = workspace()
    with open(os.path.join(task, "output", "submission.zip"), "wb") as f:
        f.write(open(zips[0], "rb").read())
    return run(d, start, open(os.path.join(TASKS, task_name, "instruction.md")).read(), task)
lv = replay("lv-cable-sizing")
if lv is not None:
    check("replay lv: 4 of 5 members missing", any("missing from it: E-621_wire_schedule.dxf, calc_book.xlsx, design_basis.md, constraint_register.xlsx" in x for x in lv), str(lv)[:300])
    check("replay lv: the schedule is nested under output/", any("is at output/wire_schedule.csv" in x for x in lv))
    check("replay lv: its 32 rows repeat one another", any("all 32 data rows" in x for x in lv))
wind = replay("wind-diaphragm-shear")
if wind is not None:
    check("replay wind: placeholder values in the design basis", any("(value from topographic study)" in x for x in wind), str(wind)[:300])
    check("replay wind: the stub calculation PDF", any("calculations.pdf" in x and "nearly empty" in x for x in wind))
cooling = replay("cooling-water-flush-plan")
if cooling is not None:
    check("replay cooling: no false alarm on a complete-looking package", not any("missing from it" in x for x in cooling), str(cooling)[:300])

print(f"\n{sum(res)}/{len(res)} passed")
raise SystemExit(0 if all(res) else 1)
