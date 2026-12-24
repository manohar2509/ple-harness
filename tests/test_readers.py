"""The text copies of the project's documents and of delivered files: model property sets, tracked changes,
empty rows, prefixed tags, and which file names mean superseded. No model, no network."""
import json, os, re, subprocess, sys, tempfile, time, zipfile

HARNESS = os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HARNESS)
for name, value in (("MODEL_NAME", "stub"), ("MODEL_API_KEY", "x"), ("MODEL_BASE_URL", "http://127.0.0.1:1/v1")):
    os.environ.setdefault(name, value)
import checks, intake, readers
from stages import quality

res = []
def check(name, ok, detail=""):
    res.append(bool(ok)); print(("PASS " if ok else "FAIL ") + name + (f" [{detail}]" if detail else ""))

MODEL = """ISO-10303-21;
DATA;
#1=IFCPROJECT('0aaaaaaaaaaaaaaaaaaaaa',$,'Hall One',$,$,$,$,$,$);
#2=IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.);
#10=IFCBEAM('0aaaaaaaaaaaaaaaaaaaab',#1,'B1, north',$,$,$,$,$,$);
#11=IFCBEAM('0aaaaaaaaaaaaaaaaaaaac',#1,'B2',$,$,$,$,$,$);
#12=IFCDOOR('0aaaaaaaaaaaaaaaaaaaad',#1,'D\\X2\\00E9\\X0\\1',$,$,$,$,$,$);
#20=IFCPROPERTYSINGLEVALUE('FireRating',$,IFCLABEL('2 h'),$);
#21=IFCPROPERTYSINGLEVALUE('Clearance',$,IFCLENGTHMEASURE(1200.),$);
#22=IFCPROPERTYSINGLEVALUE('LoadBearing',$,IFCBOOLEAN(.T.),$);
#30=IFCPROPERTYSET('0aaaaaaaaaaaaaaaaaaaae',#1,'Pset_Beam',$,(#20,#21,#22));
#40=IFCRELDEFINESBYPROPERTIES('0aaaaaaaaaaaaaaaaaaaaf',#1,$,$,(#10,#11),#30);
#50=IFCQUANTITYLENGTH('Length',$,$,6400.,$);
#51=IFCELEMENTQUANTITY('0aaaaaaaaaaaaaaaaaaaag',#1,'Qto',$,$,(#50));
#52=IFCRELDEFINESBYPROPERTIES('0aaaaaaaaaaaaaaaaaaaah',#1,$,$,(#12),#51);
ENDSEC;
"""
RUN = {"__name__": "reader"}
exec(readers.READERS, RUN)
text = RUN["ifc_text"](MODEL)
check("model: elements by name, a comma in a name kept", "IFCBEAM 2: B1, north, B2" in text and "IFCDOOR 1: Dé1" in text, text)
check("model: a set is told once, with its values and its elements",
      "Pset_Beam | IFCBEAM B1, north, IFCBEAM B2 | FireRating = 2 h; Clearance = 1200; LoadBearing = T" in text, text)
check("model: quantities and units", "Qto | IFCDOOR Dé1 | Length = 6400" in text and "MILLI" in text, text)
check("model: a cut is stated", "[cut here: " in RUN["ifc_text"](MODEL, 200))

d = tempfile.mkdtemp()
with zipfile.ZipFile(d + "/spec.docx", "w") as z:
    z.writestr("word/document.xml", "<w:document><w:body>"
               "<w:p><w:r><w:t>Cover shall be </w:t></w:r><w:del w:id='1'><w:r><w:delText xml:space='preserve'>40 mm</w:delText></w:r></w:del>"
               "<w:ins w:id='2'><w:r><w:t>75 mm</w:t></w:r></w:ins><w:r><w:t> in soil.</w:t></w:r></w:p>"
               "<w:moveFromRangeStart w:id='3'/><w:p><w:moveFrom w:id='4'><w:r><w:t>Moved clause text.</w:t></w:r></w:moveFrom></w:p>"
               "<w:p><w:moveTo w:id='5'><w:r><w:t>Moved clause text.</w:t></w:r></w:moveTo></w:p></w:body></w:document>")
def book(path, sheet, tag=""):
    with zipfile.ZipFile(path, "w") as z:
        t = tag and tag + ":"
        z.writestr("xl/workbook.xml", f'<{t}workbook><{t}sheets><{t}sheet name="Loads" sheetId="1" r:id="rId1"/></{t}sheets></{t}workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", sheet)
book(d + "/gaps.xlsx", '<worksheet><sheetData><row r="1"/><row r="2"><c r="A2"><v>11</v></c></row><row r="3"/>'
     '<row r="4"><c r="A4"><v>44</v></c><c r="B4"><v>45</v></c></row></sheetData></worksheet>')
book(d + "/prefixed.xlsx", '<x:worksheet><x:sheetData><x:row r="1"><x:c r="A1"><x:v>7</x:v></x:c><x:c r="B1" t="inlineStr"><x:is><x:t>kV</x:t></x:is></x:c>'
     '</x:row></x:sheetData></x:worksheet>', "x")
open(d + "/hall.ifc", "w", encoding="utf-8").write(MODEL)
os.makedirs(d + "/Old_Mill_Bridge"); os.makedirs(d + "/90_archive")
open(d + "/Old_Mill_Bridge/loads.txt", "w").write("Live load 5 kPa.\n")
open(d + "/90_archive/loads.txt", "w").write("Live load 4 kPa.\n")
subprocess.run(intake.command(d, "Check the cover and the loads").replace("python3", sys.executable, 1), shell=True, check=True)
read = lambda rel: open(f"{intake.TEXT_DIR}/{rel}.txt", encoding="utf-8").read()
t = read("spec.docx")
body, _, gone = t.partition("[text deleted by tracked changes, no longer in force]")
check("word: what a tracked change took out is not in the text", "Cover shall be 75 mm in soil." in " ".join(body.split()) and "40 mm" not in body, t)
check("word: it is listed apart as no longer in force", "40 mm" in gone, t)
check("word: moved text is there once", body.count("Moved clause text.") == 1, t)
t = read("gaps.xlsx")
check("sheet: an empty row does not swallow the next one", "11" in t and re.search(r"(?m)^\s*44 \| 45", t), t)
t = read("prefixed.xlsx")
check("sheet: prefixed tags are read", "[Loads]" in t and "7 | kV" in t, t)
t = read("hall.ifc")
check("intake: a model's property sets reach its text copy", "Clearance = 1200" in t and "FireRating = 2 h" in t, t[:300])

# a workbook whose relationships climb out of xl/, with ten sheets; and a document with a scanned page in it
with zipfile.ZipFile(d + "/many.xlsx", "w") as z:
    ns = range(1, 12)
    z.writestr("xl/workbook.xml", "<workbook><sheets>" + "".join(f'<sheet name="S{n}" sheetId="{n}" r:id="rId{n}"/>' for n in ns) + "</sheets></workbook>")
    z.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(
        f'<Relationship Id="rId{n}" Type="x" Target="../xl/worksheets/sheet{n}.xml"/>' for n in ns) + "</Relationships>")
    for n in ns:
        z.writestr(f"xl/worksheets/sheet{n}.xml", f'<worksheet><sheetData><row r="1"><c r="A1"><v>{n}00</v></c></row></sheetData></worksheet>')
stub = tempfile.mkdtemp()
open(stub + "/pymupdf.py", "w").write("""
class Page:
    def __init__(self, words, images): self.words, self.images = words, images
    def get_text(self): return self.words
    def get_images(self): return self.images
    def annots(self): return []
class Doc(list):
    def __enter__(self): return self
    def __exit__(self, *a): return False
def open(path=None, **_):
    if "mixed" in path:
        return Doc([Page("Words of the first page. " * 20, []), Page("Fig. 3", [1]), Page("", []), Page("", [1])])
    return Doc([Page("", [1]), Page("", [1])])
""")
for name in ("mixed.pdf", "scan.pdf"):
    open(f"{d}/{name}", "wb").write(b"%PDF-1.4 " + name.encode())
subprocess.run(intake.command(d, "Check the cover and the loads").replace("python3", sys.executable, 1), shell=True, check=True,
               env={**os.environ, "PYTHONPATH": stub})
index = open(intake.INDEX_PATH, encoding="utf-8").read()
check("sheets: in the workbook's order, with their names", [m for m in re.findall(r"\[(S\d+)\]", read("many.xlsx"))] == [f"S{n}" for n in ns], read("many.xlsx"))
check("pdf: pages that are pictures are named", json.loads(index)["partly"] == {"mixed.pdf": [2, 4]}, index[-600:])
check("pdf: a scan is still a scan", json.loads(index)["scanned"] == ["scan.pdf"], index[-600:])
note = intake.Intake(index).note()
check("pdf: the model is told which pages to look at", "- mixed.pdf: page 2, 4 hold a picture with little or no text" in note, note[-900:])

old = lambda p: bool(intake.OLD_PATH.search(p))
for p in ("90_archive/loads.txt", "spec_SUPERSEDED.pdf", "spec_old.docx", "Archive/a.pdf", "02 superseded/a.pdf", "plan old version.pdf",
          "archived_specs.pdf", "a_withdrawn.pdf"):
    check(f"old: {p}", old(p))
for p in ("Old_Mill_Bridge/loads.txt", "system_archive/readme.md", "threshold.csv", "Goldfield_spec.pdf", "Oldham_Road_plan.pdf", "household_loads.xlsx"):
    check(f"in force: {p}", not old(p))

# --- what the reviewer sees of a delivered model
v = tempfile.mkdtemp(); start = os.path.join(v, "start")
open(start, "w").close(); os.utime(start, (time.time() - 60,) * 2)
os.makedirs(v + "/output")
open(v + "/output/model.ifc", "w", encoding="utf-8").write(MODEL)
open(v + "/output/empty.ifc", "w").write("ISO-10303-21;\n")
seen = subprocess.run([sys.executable, "-c", quality.DELIVERED_TEXT, v, start, v + "/scratch", "20000"], capture_output=True, text=True).stdout
check("reviewer: a delivered model is shown as text", "Pset_Beam | IFCBEAM B1, north" in seen and "LoadBearing = T" in seen, seen)
check("reviewer: a model with nothing in it is named", "=== output/empty.ifc\nIFC file with no element in it" in seen, seen)

# --- a zip's copy is compared with the file of the same path, not of a path that ends alike
z = tempfile.mkdtemp(); mark = os.path.join(z, "start")
open(mark, "w").close(); os.utime(mark, (time.time() - 60,) * 2)
for folder, words in (("data", "First table, with its values."), ("extra_data", "Second table, with other values.")):
    os.makedirs(f"{z}/{folder}"); open(f"{z}/{folder}/report.md", "w").write(words + "\n")
def faults(inside):
    with zipfile.ZipFile(z + "/submission.zip", "w") as f:
        f.writestr("data/report.md", inside)
    os.makedirs(os.path.dirname(checks.REPORT_PATH), exist_ok=True)
    subprocess.run(checks.command(z, mark, "").replace("python3", sys.executable, 1), shell=True, check=True, capture_output=True)
    return json.load(open(checks.REPORT_PATH))
check("zip: its copy matches the file of that path", not [x for x in faults("First table, with its values.\n") if "report.md" in x], str(faults("First table, with its values.\n")))
check("zip: a stale copy is found though another path ends alike", any("differs from the current file" in x for x in faults("An older table.\n")), str(faults("An older table.\n")))

# --- totals that disagree between a table and a report; a formula whose stored result is an error
with open(z + "/costs.csv", "w") as f:
    f.write("item,cost_usd\nCable,100000\nDuct,47708\nTotal,147708\n")
open(z + "/basis.md", "w").write("The design basis states total_usd: 187695 for the selected option, and the reasons for it.\n")
with zipfile.ZipFile(z + "/calc.xlsx", "w") as f:
    f.writestr("xl/workbook.xml", '<workbook><sheets><sheet name="A" sheetId="1" r:id="rId1"/></sheets></workbook>')
    f.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>')
    f.writestr("xl/worksheets/sheet1.xml", '<worksheet><sheetData><row r="1"><c r="A1" t="str"><f>B9</f><v>#REF!</v></c></row></sheetData></worksheet>')
found = faults("First table, with its values.\n")
check("totals: a table and a report that disagree are named", any("disagree on total" in x and "147708" in x and "187695" in x for x in found), str(found))
check("sheet: a formula whose stored result is an error is found", any("spreadsheet error values: #REF!" in x for x in found), str(found))

# --- an addendum is a document of its own
names = {"re": re, "os": os}
exec(checks.SCRIPT[checks.SCRIPT.index("APART = "):checks.SCRIPT.index("def uncited_documents")], names)
for title, stem, same in (("designcriteria", "designcriteria", True), ("designcriteriareve", "designcriteria", True),
                          ("designcriteria", "designcriteriaaddendum2", False), ("designcriteriaaddendum1", "designcriteriaaddendum2", False),
                          ("designcriteriaaddendum2", "designcriteriaaddendum2", True), ("costbook", "geotechnicalreport", False)):
    check(f"title: {title} for {stem}", names["stands_for"](title, stem) is same)

print(f"{sum(res)}/{len(res)} passed")
raise SystemExit(not all(res))
