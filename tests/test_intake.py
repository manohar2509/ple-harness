import json, os, subprocess, sys, tempfile, zipfile
import hashlib
HARNESS = os.environ.get("HARNESS", os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); sys.path.insert(0, HARNESS)
import intake
res = []
def check(n, ok, d=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + n + (f" [{d}]" if d else ""))
d = tempfile.mkdtemp()
def docx(path, parts):
    with zipfile.ZipFile(path, "w") as z:
        for n, t in parts.items(): z.writestr(n, f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>")
docx(d + "/memo.docx", {"word/document.xml": "Body text", "word/header1.xml": "HEADER Project Alpha", "word/footer1.xml": "FOOTER Rev C", "word/footnotes.xml": "FOOTNOTE see clause 9", "word/comments.xml": "COMMENT agency wants 208 trees"})
with zipfile.ZipFile(d + "/book.xlsx", "w") as z:
    z.writestr("xl/workbook.xml", '<workbook><sheets><sheet name="Loads &amp; Cases" sheetId="1" r:id="rId1"/><sheet name="Bad" sheetId="2" r:id="rId2"/></sheets></workbook>')
    z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="x" Target="/xl/worksheets/sheet2.xml"/></Relationships>')
    z.writestr("xl/sharedStrings.xml", "<sst><si><t>Dead load</t></si></sst>")
    z.writestr("xl/worksheets/sheet1.xml", '<worksheet><sheetData><row><c r="A1" t="s"><v>0</v></c><c r="B1"><v>42</v></c></row></sheetData></worksheet>')
    z.writestr("xl/worksheets/sheet2.xml", '<worksheet><sheetData><row><c r="A1" t="s"><v>99</v></c><c r="B1"><v>7</v></c></row></sheetData></worksheet>')
open(d + "/model.ifc", "w").write("ISO-10303-21;\nDATA;\n#1=IFCPROJECT('g',$,'Hall One',$,$,$,$,$,$);\n#2=IFCWALL('g',$,'W1');\n#3=IFCWALL('g',$,'W2');\n#4=IFCDOOR('g',$,'D1');\nENDSEC;\n")
open(d + "/plan.dxf", "w").write("0\nSECTION\n2\nTABLES\n0\nLAYER\n2\nA-WALL\n0\nLAYER\n2\nE-POWER\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n0\nLINE\n8\nA-WALL\n0\nTEXT\n8\nE-POWER\n1\nPANEL LP-1 480V\n0\nENDSEC\n0\nEOF\n")
def scan(rich, py=sys.executable):
    cmd = intake.command(d, "Review the memo and the plan", rich)
    subprocess.run(cmd.replace("python3", py, 1), shell=True, check=True)
    return json.load(open(intake.INDEX_PATH))
def text(rel): return open(f"{intake.TEXT_DIR}/{rel}.txt").read()
idx = scan(True)
t = text("memo.docx")
check("docx header, footer, footnotes and comments are read", all(w in t for w in ("HEADER Project Alpha", "FOOTER Rev C", "FOOTNOTE", "COMMENT agency wants 208 trees")), t[:80])
t = text("book.xlsx")
check("sheet gets its real name", "[Loads & Cases]" in t and "Dead load | 42" in t, t[:80])
check("one bad shared-string index does not drop the workbook", "[Bad]" in t and "? | 7" in t, t)
t = text("model.ifc"); check("IFC summary", "IFCWALL 2" in t and "Hall One" in t, t[:80])
t = text("plan.dxf"); check("DXF summary", "A-WALL" in t and "PANEL LP-1 480V" in t and "LINE 1" in t, t[:100])
old = scan(False); t = text("memo.docx")
check("INTAKE_RICH=0 reads the body only", "HEADER" not in t and "[sheet1]" in text("book.xlsx"))
# Optional PDF libraries may print during import; the captured index is a JSON
# protocol and must never contain those notices.
noisy_dir = tempfile.mkdtemp()
open(noisy_dir + "/pymupdf.py", "w").write("""print('warning: noisy PDF import')
class Page:
    def get_text(self): return 'Governing design criterion with enough text to be indexed correctly.'
    def annots(self): return []
class Doc:
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def __iter__(self): return iter([Page()])
def open(*args, **kwargs): return Doc()
""")
open(noisy_dir + "/criterion.pdf", "wb").write(b"%PDF synthetic library fixture")
noisy = subprocess.run(intake.command(noisy_dir, "Governing design criterion", True), shell=True,
                       text=True, capture_output=True, cwd=noisy_dir, check=True)
raw_index = open(intake.INDEX_PATH).read()
check("PDF library notices stay out of the machine JSON index", raw_index.lstrip().startswith('{')
      and json.loads(raw_index)["docs"][0]["path"] == "criterion.pdf" and "noisy PDF import" in noisy.stderr)
print(f"{sum(res)}/{len(res)}")

# scanned PDF (needs PyMuPDF: run with the venv python)
try:
    import pymupdf
    from PIL import Image
    import io
    d2 = tempfile.mkdtemp(); d = d2
    doc = pymupdf.open(); pg = doc.new_page(); pg.insert_text((72, 72), "Real text page with enough words to count as text " * 3); doc.save(d2 + "/text.pdf")
    img = Image.new("RGB", (300, 300), "white"); buf = io.BytesIO(); img.save(buf, "PNG")
    doc = pymupdf.open(); pg = doc.new_page(); pg.insert_image(pymupdf.Rect(0, 0, 300, 300), stream=buf.getvalue()); doc.save(d2 + "/scan.pdf")
    idx = scan(True, sys.executable)
    check("scanned PDF is listed", idx["scanned"] == ["scan.pdf"], str(idx["scanned"]))
    n = intake.Intake(json.dumps(idx)).note()
    check("the note says to look at the scan", "scan.pdf (a scan" in n and "view_image" in n)
    print(f"{sum(res)}/{len(res)}")
except ImportError:
    print("no PyMuPDF here: scanned PDF test skipped")

# --- two documents alike for the first 400k characters are not copies; the copies have a quota
d3 = tempfile.mkdtemp(); body = "Allowable stress for the girder is stated here.\n" * 12000
open(d3 + "/rev_a.txt", "w").write(body + "limit 12 MPa\n"); open(d3 + "/rev_b.txt", "w").write(body + "limit 9 MPa\n")
def scan3(safe, quota=400_000_000):
    old = (intake.DEDUP_SAFE, intake.COPY_QUOTA); intake.DEDUP_SAFE, intake.COPY_QUOTA = safe, quota
    try: subprocess.run(intake.command(d3, "Check the girder limit", True), shell=True, check=True)
    finally: intake.DEDUP_SAFE, intake.COPY_QUOTA = old
    return json.load(open(intake.INDEX_PATH))
idx = scan3(True)
check("documents differing after 400k characters are both kept", len(idx["docs"]) == 2, str([d["path"] for d in idx["docs"]]))
idx = scan3(False)
check("DEDUP_SAFE=0: they merge as copies", len(idx["docs"]) == 1)
idx = scan3(True, 100_000)
sizes = [os.path.getsize(f"{intake.TEXT_DIR}/{d['path']}.txt") for d in idx["docs"]]
check("the copies stop at the quota", sum(sizes) < 100_000 + 25_000 + 400, str(sizes))
print(f"{sum(res)}/{len(res)}")

# --- images a task asks about are documents to open
import intake as _in
out = json.dumps({"docs": [{"path": "a.txt", "copies": [], "chars": 10, "cut": False, "score": 3.0, "hits": ["x"], "passage": "p", "title": "t"}],
                  "other": ["Geometry/section.png", "output/mine.png", "data.bin"], "scanned": []})
it = _in.Intake(out); it.add_images("Check it against the dimensioned assembly drawing.")
check("an image the task asks about is a key document to open", "Geometry/section.png" in [d["path"] for d in it.unread()] and "output/mine.png" not in [d["path"] for d in it.docs], str([d["path"] for d in it.unread()]))
it.root = "/w"; it.saw('{"path": "Geometry/section.png"}', "view_image", "image shown", True)
check("viewing it counts as opened", "Geometry/section.png" not in [d["path"] for d in it.unread()])
it = _in.Intake(out); it.add_images("Write the memo.")
check("a task that speaks of no picture adds none", [d["path"] for d in it.unread()] == ["a.txt"])

# A source can diverge beyond the extraction limit; it must not merge with its
# earlier revision, and source-cache identity must cover the complete bytes.
d4 = tempfile.mkdtemp()
prefix = b"shared contents\n" * 340000
for name, tail in (("rev_a.txt", b"limit=9"), ("rev_b.txt", b"limit=12")):
    open(os.path.join(d4, name), "wb").write(prefix + tail)
subprocess.run(intake.command(d4, "Check the limit", True), shell=True, check=True)
idx = json.load(open(intake.INDEX_PATH))
check("revisions past the extraction limit keep distinct source identities", len(idx["docs"]) == 2)
for doc in idx["docs"]:
    expected = hashlib.sha256(open(os.path.join(d4, doc["path"]), "rb").read()).hexdigest()
    observed = open(f"{intake.TEXT_DIR}/{doc['path']}.txt.sha256").read()
    check("source cache digest covers every source byte", observed == expected == doc["source_sha256"])

# Terms after the ranking-preview limit must still find their source.
d5 = tempfile.mkdtemp()
open(d5 + "/spec.txt", "w").write("general text\n" * 40000 + "Governing Zirconium limit is 42 MPa.\n")
subprocess.run(intake.command(d5, "Check Zirconium", True), shell=True, check=True)
idx = json.load(open(intake.INDEX_PATH))
check("ranking includes governing terms after the preview boundary", bool(idx["docs"][0]["hits"]) and "42 MPa" in idx["docs"][0]["passage"])
print(f"{sum(res)}/{len(res)}")
raise SystemExit(0 if all(res) else 1)
