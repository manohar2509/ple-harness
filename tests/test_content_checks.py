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
LATER = ("Write `output/submission.zip` containing `study.xlsx` and the report at the zip root. Use the sheet names and header row"
         " of `templates/study_TEMPLATE.xlsx` (header in row 1).")
spec = checks.archive_specs(LATER)
check("zip list: a name from a later sentence is marked, as it may be an input", spec and spec[0]["later"] == ["templates/study_TEMPLATE.xlsx"], str(spec))
MILESTONE = "Write a first COMPLETE version of `output/submission.zip` within your first ~100 steps, then iterate on it."
check("a milestone sentence is not a zip list", checks.archive_specs(MILESTONE) == [])
check("no zip, no list", checks.archive_specs("Write `output/report.md` with the results.") == [])
check("zip limit is separate from inspection and member count", checks.archive_specs(LV)[0].get("max_bytes") == 25_000_000
      and checks.archive_specs(LV)[0].get("max_files") == 200)
check("zip with an explicit size limit needs no fixed member list", checks.archive_specs(
    "Write `output/submission.zip` (at most 1 MB and 2 files) containing the results.")[0].get("max_files") == 2)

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

def workbook(sheets):
    """Small real OOXML fixture, independent of optional openpyxl."""
    import html
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(sheets, 1))
                   + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(
            f'<Relationship Id="rId{i}" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1)) + "</Relationships>")
        for i, rows in enumerate(sheets.values(), 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", "<worksheet><sheetData>" + "".join(
                '<row>' + "".join(f'<c t="inlineStr"><is><t>{html.escape(str(value))}</t></is></c>' for value in row) + '</row>'
                for row in rows) + "</sheetData></worksheet>")
    return out.getvalue()

def pdf_with(text):
    stream = zlib.compress(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
    body = (b"%PDF-1.4\n1 0 obj <</Type /Catalog /Pages 2 0 R>> endobj\n2 0 obj <</Type /Pages /Kids [3 0 R] /Count 1>> endobj\n"
            b"3 0 obj <</Type /Page /Parent 2 0 R /MediaBox [0 0 100000 800] /Resources <</Font <</F1 <</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>>>>> /Contents 4 0 R>> endobj\n4 0 obj <</Length " + str(len(stream)).encode()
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

# A repair of a package may fail after truncating the final output. It can even
# leave a valid inner workbook ZIP at the end of gigabytes of recursive data.
d, task, start = workspace()
dest = os.path.join(task, "output", "submission.zip")
with open(dest, "wb") as sparse:
    sparse.seek(8 << 30)
    with zipfile.ZipFile(sparse, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<workbook/>")
r = run(d, start, DIV, task)
check("8 GiB recursive output is a hard export fault, with bounded ZIP inspection", any(
    "artifact export limit" in x and not x.startswith("UNKNOWN:") for x in r), str(r)[:400])
check("an inner workbook central directory is not accepted as a submission ZIP", any("renamed to .zip" in x for x in r))
check("oversized zip still gets its cheap required member checks", any("missing from it: specs/, design_basis.xlsx" in x for x in r))

d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {"submission.zip": b"previous output", "basis.md": "actual basis"})
r = run(d, start, "Write `output/submission.zip` containing `basis.md`.", task)
check("accidental recursive member is a fault", any("own output name" in x for x in r), str(r)[:250])

d, task, start = workspace()
path = os.path.join(task, "output", "submission.zip")
write_zip(path, {"basis.md": b"basis with corrupt payload"})
raw = open(path, "rb").read().replace(b"basis with corrupt payload", b"basis with invalid payload")
open(path, "wb").write(raw)
r = run(d, start, "Write `output/submission.zip` containing `basis.md`.", task)
check("a ZIP member with a bad CRC is a fault", any("cannot be read" in x and "CRC" in x for x in r), str(r)[:250])

d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {"a.txt": "a", "b.txt": "b", "c.txt": "c"})
r = run(d, start, "Write `output/submission.zip` (at most 1 MB and 2 files) containing the results.", task)
check("an explicit task archive member limit is enforced", any("at most 2 files" in x for x in r), str(r)[:250])

d, task, start = workspace()
old_file_limit, old_task_limit = checks.ARTIFACT_MAX_FILE_BYTES, checks.ARTIFACT_MAX_TASK_BYTES
try:
    checks.ARTIFACT_MAX_FILE_BYTES, checks.ARTIFACT_MAX_TASK_BYTES = 100, 120
    open(os.path.join(task, "output", "a.txt"), "w").write("a" * 80)
    open(os.path.join(task, "output", "b.txt"), "w").write("b" * 80)
    r = run(d, start, "Write `output/a.txt` and `output/b.txt`.", task)
finally:
    checks.ARTIFACT_MAX_FILE_BYTES, checks.ARTIFACT_MAX_TASK_BYTES = old_file_limit, old_task_limit
check("total export size is a hard fault even when each file fits", any("task export limit" in x for x in r), str(r)[:250])

SCHEMA = """Write `output/submission.zip` containing `design_basis.xlsx`.

`design_basis.xlsx`: the workbook, with these sheets (header in row 1, one record per row):

| sheet | columns |
|---|---|
| `Feeders` | `feeder`, `length_ft`, `sets` (one row per feeder) |
| `Findings` | `finding_id`, `defect` |
"""
books = checks.workbook_specs(SCHEMA)
check("sheet table: explicit headers, explanatory prose, and conditional Findings", books == {
    "design_basis.xlsx": {"Feeders": {"columns": ["feeder", "length_ft", "sets"], "data": True},
                          "Findings": {"columns": ["finding_id", "defect"], "data": False}}}, str(books))
d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {"design_basis.xlsx": workbook({"Feeders": [["feeder", "length_ft"]]})})
r = run(d, start, SCHEMA, task)
check("required sheet headers and header-only required tables are faults", any("missing required columns: sets" in x for x in r)
      and any("no data rows" in x for x in r) and any("required sheet Findings is missing" in x for x in r), str(r)[:400])
write_zip(os.path.join(task, "output", "submission.zip"), {"design_basis.xlsx": workbook({
    "Feeders": [["feeder", "length_ft", "sets"], ["F-1", 125, 2]], "Findings": [["finding_id", "defect"]]})})
r = run(d, start, SCHEMA, task)
check("a populated required sheet and an empty conditional findings log pass", r == [], str(r)[:400])
check("Sheet heading with fenced header is parsed", checks.workbook_specs("`book.xlsx`\nSheet `front`:\n\n```\nparameter, value, unit\n```\none row per parameter")
      == {"book.xlsx": {"front": {"columns": ["parameter", "value", "unit"], "data": True}}})
check("sheet bullet with a multiline code header is parsed", checks.workbook_specs("`book.xlsx`\n* `Runs`: one row per run — `id, length,\n  result`.\n")
      == {"book.xlsx": {"Runs": {"columns": ["id", "length", "result"], "data": True}}})
FORMAT_ONLY = """`audit.xlsx`: header in row 1, one record per row.

| sheet | columns |
|---|---|
| `Observations` | `id`, `description` |
"""
check("table layout language does not impose a minimum data row count", checks.workbook_specs(FORMAT_ONLY)
      == {"audit.xlsx": {"Observations": {"columns": ["id", "description"], "data": False}}})
check("entity row requirement in a schema-table description requires data", checks.workbook_specs(
    FORMAT_ONLY.replace('`id`, `description`', '`id`, `description`: one row per feeder'))
      == {"audit.xlsx": {"Observations": {"columns": ["id", "description"], "data": True}}})
check("conditional entity log may be empty regardless of sheet name", checks.workbook_specs(
    FORMAT_ONLY.replace('`id`, `description`', '`id`, `description`: one row per discrepancy you find, if any'))
      == {"audit.xlsx": {"Observations": {"columns": ["id", "description"], "data": False}}})

d, task, start = workspace()
# Reproduce an optional library that prints on import. The machine report must
# remain valid JSON, and the actual PDF fault must survive the diagnostic.
module = os.path.join(d, "pymupdf.py")
open(module, "w").write("print('warning: noisy optional PDF library')\ndef open(*args, **kwargs):\n    raise ImportError('use text fallback')\n")
os.utime(module, (time.time() - 100, time.time() - 100))
open(os.path.join(task, "output", "short.pdf"), "wb").write(pdf_with("Only a title"))
r = run(d, start, "Write `output/short.pdf`.", task)
check("library stdout cannot corrupt the machine report or hide PDF faults", any("nearly empty" in x for x in r)
      and not any("NO OUTPUT" in x for x in r), str(r)[:250])
check("old warning-prefixed captured reports retain their faults", checks.parse(
    b'warning: The `fitz` API is deprecated.\n["output/report.pdf: nearly empty"]\n') == ["output/report.pdf: nearly empty"])
for payload in (b'garbled\n[]', b'[]\n["hidden fault"]', b'warning: noisy\n["truncated"'):
    try:
        checks.parse(payload)
        rejected = False
    except ValueError:
        rejected = True
    check("arbitrary or ambiguous machine output remains an error " + repr(payload), rejected)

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
if not os.path.isdir(RUN):
    print("SKIPPED 9: no saved run here, the replays did not run")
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

# --- a .docx whose paragraphs use another XML prefix (ns0:), and a bare UNRESOLVED cell
def docx_bytes(prefix):
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<{prefix}:p><{prefix}:r><{prefix}:t>PART {i} text of the section</{prefix}:t></{prefix}:r></{prefix}:p>" for i in range(1, 40))
    doc = f'<?xml version="1.0"?><{prefix}:document xmlns:{prefix}="{ns}"><{prefix}:body>{body}</{prefix}:body></{prefix}:document>'
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>"); z.writestr("_rels/.rels", "<Relationships/>"); z.writestr("word/document.xml", doc)
    return b.getvalue()
for prefix in ("ns0", "w"):
    d, task, start = workspace()
    os.makedirs(os.path.join(task, "output"), exist_ok=True)
    open(os.path.join(task, "output", "sec.docx"), "wb").write(docx_bytes(prefix))
    r = run(d, start, "Write output/sec.docx.", task)
    check(f"a docx using the equivalent {prefix}: namespace prefix passes",
          not any("non-standard XML prefix" in x for x in r), str(r)[:300])
d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {"basis.md": "Quantity: UNRESOLVED\nNothing else is open here, the load is 12 psf from survey.\n"})
r = run(d, start, INSTR, task)
check("a bare UNRESOLVED value is a fault", any("UNRESOLVED marker" in x for x in r), str(r)[:300])

# --- cross-file consistency, Total rows and round lump sums
LEDGER = [["line", "quantity", "unit", "material_usd", "labor_usd", "amount_usd"],
          ["Conductor", "25847", "ft", "85000", "18000", "103000"], ["Terminations", "148", "each", "8000", "4500", "12500"],
          ["Raceway", "1850", "ft", "12000", "15000", "27000"], ["Tray", "524", "ft", "8500", "6200", "14700"],
          ["Total", "", "", "", "", "160000"]]
d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {
    "calc_book.xlsx": workbook({"front_sheet": [["parameter", "value"], ["total_usd", "157200"]], "cost_ledger": LEDGER}),
    "design_basis.md": '```json\n{"cost": {"total_usd": 147708}}\n```\nThe package is designed.\n' * 3})
r = run(d, start, "Write `output/submission.zip`.", task)
check("a Total row that is not the sum of its rows is a fault", any("rows above it add up to 157200" in x for x in r), str(r)[:400])
check("the same key with different values in two files is a fault",
      any("disagree on total" in x and not x.startswith("CHECK") for x in r), str(r)[:400])
check("round lump-sum costs are a note", any(x.startswith("CHECK") and "round lump sums" in x for x in r), str(r)[:400])
d, task, start = workspace()
good = [["line", "quantity", "unit_usd", "amount_usd"], ["Conductor", "2584", "4.37", "11292.08"], ["Lugs", "148", "23.15", "3426.2"],
        ["Conduit", "1850", "7.91", "14633.5"], ["Tray", "524", "31.07", "16280.68"], ["Total", "", "", "45632.46"]]
write_zip(os.path.join(task, "output", "submission.zip"), {
    "calc_book.xlsx": workbook({"front_sheet": [["parameter", "value"], ["total_usd", "45632.46"]], "cost_ledger": good}),
    "design_basis.md": '```json\n{"cost": {"total_usd": 45632.46, "vd_limit_pct": 3}}\n```\nThe package is designed.\n' * 3})
r = run(d, start, "Write `output/submission.zip`.", task)
check("a consistent computed package raises nothing new",
      not any(k in x for x in r for k in ("disagree on", "add up to", "round lump")), str(r)[:400])

d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {
    "quantities.xlsx": workbook({"lengths": [["run", "length_ft"], ["A", "120"], ["B", "80"], ["Total", "200"]]}),
    "costs.xlsx": workbook({"ledger": [["line", "amount_usd"], ["A", "1234.56"], ["B", "789.01"], ["Total", "2023.57"]]})})
r = run(d, start, "Write `output/submission.zip`.", task)
check("a length total and a cost total in different files are not compared",
      not any("disagree on total" in x for x in r), str(r)[:400])
d, task, start = workspace()
write_zip(os.path.join(task, "output", "submission.zip"), {
    "pf.xlsx": workbook({"loads": [["load", "kw", "power_factor"], ["A", "10", "0.9"], ["B", "20", "0.8"], ["Total", "30", "0.83"]]})})
r = run(d, start, "Write `output/submission.zip`.", task)
check("a Total row that averages a non-money column is not a fault",
      not any("add up to" in x and not x.startswith("CHECK") for x in r), str(r)[:400])

# --- the register audit: superseded only by path, the rest notes, and the task's own limits
# --- what one table lists on a line that another table gives
LINES = [["item", "seg", "route"], ["F1", "1", "0,0; 10,40"], ["F1", "2", "10,40; 1510,40"], ["F2", "1", "0,0; 30,0; 60,0"]]
def with_points(*points, lines=LINES, head=("item", "id", "x_ft", "y_ft")):
    d, task, start = workspace()
    write_zip(os.path.join(task, "output", "submission.zip"), {"study.xlsx": workbook({"Segments": lines, "Structures": [list(head)] + [list(p) for p in points]})})
    return [x for x in run(d, start, "Write `output/submission.zip`.", task) if "lie on the line" in x or "comparison of lines" in x]

r = with_points(("F1", "P1", "10", "40"), ("F1", "P2", "400", "40.02"), ("F1", "P3", "800", "39.98"), ("F1", "P4", "1510", "40"), ("F2", "S1", "30", "0"))
check("line: supports between the two ends of a line are named, with the length that stays unbroken",
      len(r) == 1 and r[0].startswith("CHECK: ") and "2 point(s) of F1 (P2, P3)" in r[0] and "sheet Segments" in r[0] and "takes its 1500" in r[0], str(r)[:500])
r = with_points(("F1", "P2", "400", "40"), lines=[["item", "route"], ["F1", "0,0; 10,40; 400,40; 1510,40"]])
check("line: a point that the line itself has is fine", not r, str(r)[:300])
r = with_points(("F1", "B1", "400", "90"), ("F3", "B2", "400", "40"))
check("line: a point off the line, or of an item without a line, is fine", not r, str(r)[:300])
r = with_points(("F1", "P2", "400", "40"), head=("item", "id", "width", "depth"))
check("line: columns that are no positions are passed over", not r, str(r)[:300])
r = with_points(("F1", "P2", "400", "40"), lines=[["item", "sizes"], ["F1", "10, 40"], ["F1", "1,500"], ["F1", "12.5; 13.5"], ["F1", "a,b; c,d"]])
check("line: a size, a number or a list is no line", not r, str(r)[:300])
r = with_points(("F1", "P2", "400", "40", "0"), lines=[["item", "route"], ["F1", "(0, 40, 0), (1500, 40, 0)"]], head=("item", "id", "X (m)", "Y (m)", "Z (m)"))
check("line: points in brackets, with heights", len(r) == 1 and "1 point(s) of F1 (P2)" in r[0], str(r)[:300])

def run_audit(d, start, instruction, task_root):
    cmd = checks.command(d, start, instruction, True, task_root, True)
    cmd = cmd.replace(checks.START_MANIFEST, "/nonexistent/start_manifest.json").replace("> " + checks.REPORT_PATH, "")
    out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, cwd=d)
    return json.loads(out.stdout.strip().splitlines()[-1]) if out.stdout.strip() else ["NO OUTPUT: " + out.stderr[-500:]]

def register_workspace(rows, docs):
    d, task, start = workspace()
    copies = []
    for rel_path, text in docs.items():
        os.makedirs(os.path.dirname(os.path.join(task, rel_path)), exist_ok=True)
        open(os.path.join(task, rel_path), "w").write(text)
        copy = os.path.join(checks_text_root(), rel_path + ".txt")
        os.makedirs(os.path.dirname(copy), exist_ok=True)
        open(copy, "w").write(text)
        copies.append(copy)
    MADE.extend(copies)
    head = "req_id,document,clause,requirement,value,unit\n"
    open(os.path.join(task, "output", "constraint_register.csv"), "w").write(head + "".join(rows))
    return d, task, start

def checks_text_root():
    return "/tmp/ple_work/text"

G001 = ("G-001 CODE OF RECORD AND GENERAL NOTES\nSUPERSEDED SHEETS AND STANDARDS ARE RETAINED FOR REFERENCE ONLY.\n"
        "1. CODES OF RECORD: NFPA 70 2023.\n2. VOLTAGE DROP: 3 PERCENT FEEDERS.\n")
docs = {"project/drawings/G-001_general_notes.txt": G001,
        "project/owner/EDS-26_rev2_SUPERSEDED.txt": "EDS-26 Rev 2. 5.3.2 Earth ambient 25 C.\n",
        "project/owner/EDS-26_rev4.txt": "EDS-26 Rev 4. 5.3.2 Earth ambient is the annual mean plus 3 K.\n"}
rows = ["R1,G-001_general_notes.txt,1,codes of record,2023,\n",
        "R2,G-001_general_notes.txt,2,voltage drop,3,%\n",
        "R3,EDS-26_rev2_SUPERSEDED.txt,5.3.2,earth ambient,25,C\n",
        "R4,EDS-26_rev4.txt,5.3.2,earth ambient,27.4,C\n",
        "R5,EDS-26_rev4.txt,9.9.9,earth ambient,3,K\n",
        "R6,EDS-26_rev4.txt (Rev 2 superseded),5.3.2,earth ambient,3,K\n"]
d, task, start = register_workspace(rows, docs)
r = run_audit(d, start, "Write `output/constraint_register.csv`.", task)
faults = [x for x in r if not x.startswith("CHECK: ")]
notes_ = [x for x in r if x.startswith("CHECK: ")]
check("register: a current document that mentions superseded sheets is not called superseded",
      not any("G-001" in x and "superseded" in x.split("G-001")[1][:80] for x in faults), str(r)[:600])
check("register: a file whose name marks it superseded is a fault",
      any("row 4 cites 'EDS-26_rev2_SUPERSEDED.txt'" in x for x in faults), str(faults)[:400])
check("register: a derived value is a note that keeps the row",
      any("value 27.4" in x and "Keep these rows" in x for x in notes_) and not any("27.4" in x for x in faults), str(r)[:600])
check("register: that note never asks for words in the place of a figure",
      any("leaves its figure to a drawing" in x and "Never put words in the place of a figure" in x for x in notes_), str(notes_)[:900])
check("register: a clause not found is a note, not a fault",
      any("clause '9.9.9'" in x for x in notes_) and not any("9.9.9" in x for x in faults))
check("register: a document cell that says 'superseded' is a note",
      any("row 7: the document cell says 'superseded'" in x for x in notes_), str(notes_)[:500])
check("register: no finding asks to delete a row except for a superseded file",
      not any(checks.re.search(r"\b(delete|remove)\b", x) for x in r) and all("drop" not in x for x in notes_), str(r)[:300])
check("register: a short register gets no arbitrary row-count note",
      not any("the register has only" in x for x in notes_))

many = ["R%d,EDS-26_rev4.txt,5.3.2,earth ambient,3,K\n" % i for i in range(1, 41)]
many[0] = "R1,EDS-26_rev4.txt,5.3.2; 5.3.3; 5.4; 5.5,earth ambient,3,K\n"
many[1] = "R2,EDS-26_rev4.txt,5.3.2,1 2 3 4 5 6 7 8 9 10,3,K\n"
d, task, start = register_workspace(many, docs)
LIMITS = ("Write `output/constraint_register.csv`. One document per row, at most three clauses and at most eight"
          " numbers in a row. At most 30 rows are judged.")
r = run_audit(d, start, LIMITS, task)
faults = [x for x in r if not x.startswith("CHECK: ")]
check("register: the task's own row cap is a fault", any("has 40 rows, but the task reads only 30" in x for x in faults), str(r)[:500])
check("register: more clauses in a row than the task credits is a fault",
      any("row 2 cites 4 clauses, more than the 3" in x for x in faults), str(faults)[:500])
check("register: more numbers in a row than the task credits is a note",
      any(x.startswith("CHECK: ") and "row 3: about 11 numbers" in x for x in r), str(r)[:700])
check("register: no short-register note for 40 rows", not any("has only" in x for x in r))
r = run_audit(d, start, "Write `output/constraint_register.csv`.", task)
check("register: without published limits, 40 rows and a 4-clause row are notes only",
      not any("register:" in x and not x.startswith("CHECK: ") for x in r) and any("4 clauses in one cell" in x for x in r), str(r)[:500])

# --- numbers are compared as values, file names are found inside brackets, and a summary proves nothing
docs = {"project/owner/OBD_basis_of_design.txt": "OBD Rev 3. 4.2 Replacement value is $310,000 and the premium is $2.850 per sf. Provide 1-1/2 in cover and three bars.\n",
        "project/survey/SUE-24-0117_Survey.txt": "SUE-24-0117. Quality level B utilities. The duct bank shall cross below the water main.\n",
        "project/model/hall.ifc": "ISO-10303-21;\n", "project/data/loads.csv": "item,kw\nCRAH-1,42\n",
        "project/specs/UFC_3-501-01_2024.txt": "2-1 The voltage shall not exceed 5 percent. The minimum size must be 250 kcmil. The limit is required.\n",
        "project/specs/UFC_3-501-01_2016_SUPERSEDED.txt": "2-1 The voltage shall not exceed 3 percent. The minimum must be 4/0. The limit is required.\n",
        **{f"project/borings/B-{i:02d}.csv": f"depth,n\n{i},2{i}\n" for i in range(1, 7)}}
rows = ['R1,OBD_basis_of_design.txt,4.2,replacement value,310000; 2.85,usd\n',
        'R2,Owner Basis of Design Rev 3 (OBD_basis_of_design.txt),4.2,cover,1.5,in\n',
        'R3,OBD_basis_of_design.txt,4.2,bars,3,ea\n',
        'R4,Hall model (hall.ifc),Pset_WallCommon.FireRating,rating,120,min\n',
        'R5,Load list (loads.csv),"sheet 1, row 7",load,42,kw\n',
        'R6,Lost standard Rev 2 (ghost.pdf),1.1,x,1,\n',
        'R7,OBD_basis_of_design.txt,4.2,survey governs,SUE-24-0117 over C-101,\n',
        'R8,OBD_basis_of_design.txt,4.2,wrong value,"$415,000",usd\n']
d, task, start = register_workspace(rows, docs)
model = os.path.join(checks_text_root(), "project/model/hall.ifc.txt")
open(model, "w").write("IFC model summary\nEntity counts: IFCWALL 12\n")
r = run_audit(d, start, "Write `output/constraint_register.csv`.", task)
audit = next((x for x in r if "register audit" in x), "")
check("register: a value without its comma and dollar sign is the document's value", "row 2" not in audit, audit[:500])
check("register: a title with the file name in brackets names the file, a fraction is its value", "row 3" not in audit, audit[:500])
check("register: a number the document writes as a word is found", "row 4" not in audit, audit[:500])
check("register: a model held only as a summary is not searched for clauses or values", "row 5" not in audit, audit[:500])
check("register: a data file has no clause numbers to look for", "row 6" not in audit, audit[:500])
check("register: a missing file inside brackets is named alone", "row 7: 'ghost.pdf' is not a file" in audit, audit[:500])
check("register: the digits of a designation are not a value", "row 8" not in audit, audit[:500])
check("register: a value the document does not hold is still noted", "row 9: value 415000" in audit, audit[:500])
check("register: the note says it can be wrong and how to write a value", "leave it as it is" in audit and "310000, not $310,000" in audit)
more = next((x for x in r if "No row cites" in x), "")
check("register: current input files no row cites are listed, standards with their requirement words first",
      "project/specs/UFC_3-501-01_2024.txt (" in more and "project/survey/SUE-24-0117_Survey.txt" in more, more[:900])
check("register: cited and superseded files are not listed", "OBD_basis" not in more and "SUPERSEDED" not in more and "loads.csv" not in more, more[:900])
check("register: a numbered series is one entry", "project/borings/B-01.csv to B-06.csv (6 files)" in more and "B-03" not in more, more[:900])
rows = ['R%d,"OBD, Basis of Design Rev 3",4.2,cover,1.5,in\n' % i for i in range(41)] + ['R99,UFC 3-501-01,2-1,voltage,5,percent\n']
d, task, start = register_workspace(rows, docs)
r = run_audit(d, start, "Write `output/constraint_register.csv`.", task)
more = next((x for x in r if "No row cites" in x), "")
check("register: a document cited by its title alone counts as cited", "UFC_3-501-01_2024" not in more and "SUE-24-0117" in more, str(r)[:900])

rules = checks.register_rules("Only the first 150 rows are read. A row that cites more than three clauses, or carries more than 8 numbers, is not credited.")
check("register rules: rows, clauses and numbers read from the task's words", rules == {"rows": 150, "clauses": 3, "numbers": 8}, str(rules))
check("register rules: 'no cap on the number of rows' gives none",
      checks.register_rules("extra correct rows are neutral and there is no cap on the number of rows") == {})
check("register rules: the first 400 register rows are scanned",
      checks.register_rules("only the first 400 register rows are scanned") == {"rows": 400})

for words in ("every number in a row must be a value the cited clause states, so one wrong number makes the row\ncount against the register even when another is right",
              "a clause that does not appear in the document it cites, or a number that contradicts that clause, is a **wrong row**;",
              "**One row states one requirement**: a row is credited with at most one of them, and a list of values is not a register row"):
    check("register rules: a row is judged whole: " + words[:40], checks.register_rules(words).get("whole") == 1)
for words in ("one row per requirement, with the value it sets", "It is what the grader parses: every number in it is yours", "The value column is a record for the reviewer.",
              "one row per item: a figure is given for each", "Rows citing a superseded document count against you: a single such row fails the family"):
    check("register rules: no word on whole rows: " + words[:40], "whole" not in checks.register_rules(words))
JOINED = ['R1,EDS-26_rev4.txt,5.3.2,zoning,"max 14 zones; 6 ft module",-\n', 'R2,EDS-26_rev4.txt,5.3.3,lead time,"2, 3, 4 weeks",-\n', 'R3,EDS-26_rev4.txt,5.4,ambient,20,C\n'] + [
    "R%d,EDS-26_rev4.txt,5.3.2,earth ambient,3,K\n" % i for i in range(4, 46)]
WHOLE = " One wrong number makes the row count against the register."
for told, wanted in (("", False), (WHOLE, True), (WHOLE, False)):  # said by the task; and once only at the finish
    d, task, start = register_workspace(JOINED, docs)
    if wanted and os.path.exists("/tmp/ple_work/joined_rows.told"):
        os.remove("/tmp/ple_work/joined_rows.told")
    r = [x for x in run_audit(d, start, "Write `output/constraint_register.csv`." + told, task) if "side by side" in x]
    check(f"register: joined figures are named {'once ' * wanted}{'where the task judges a row whole' if told else 'not at all otherwise'} ({wanted})",
          bool(r) == wanted and (not wanted or "1 row(s)" in r[0] and "row 2 (5.3.2: max 14 zones; 6 ft module)" in r[0] and "weeks" not in r[0]), str(r)[:500])
if os.path.exists("/tmp/ple_work/joined_rows.told"):
    os.remove("/tmp/ple_work/joined_rows.told")

both = os.path.join(tempfile.mkdtemp(), "w")
os.makedirs(both + "/output")
with open(both + "/output/constraint_register.csv", "w") as f:
    f.write("document,clause,requirement,value\nCriteria,\"2-4.4, Table E-1\",Roof live load,20 psf\nCriteria,\"4.1, 4.2\",Foot traffic,200 sq ft\nCriteria,Table 3-1,Factor,1.1\n")
for told, wanted in ((" " + WHOLE, True), ("", False)):
    r = [x for x in run_audit(both, start, "Write `output/constraint_register.csv`." + told, task) if "credited to neither" in x]
    check(f"register: a table cited beside a clause is named {'where the task judges a row whole' if told else 'not at all otherwise'}",
          bool(r) == wanted and (not wanted or "1 row(s)" in r[0] and "row 2 ('2-4.4, Table E-1')" in r[0] and "4.1, 4.2" not in r[0]), str(r)[:500])

print(f"\n{sum(res)}/{len(res)} passed")
raise SystemExit(0 if all(res) else 1)
