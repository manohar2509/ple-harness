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
def scan(py=sys.executable):
    cmd = intake.command(d, "Review the memo and the plan")
    subprocess.run(cmd.replace("python3", py, 1), shell=True, check=True)
    return json.load(open(intake.INDEX_PATH))
def text(rel): return open(f"{intake.TEXT_DIR}/{rel}.txt").read()
idx = scan()
t = text("memo.docx")
check("docx header, footer, footnotes and comments are read", all(w in t for w in ("HEADER Project Alpha", "FOOTER Rev C", "FOOTNOTE", "COMMENT agency wants 208 trees")), t[:80])
t = text("book.xlsx")
check("sheet gets its real name", "[Loads & Cases]" in t and "Dead load | 42" in t, t[:80])
check("one bad shared-string index does not drop the workbook", "[Bad]" in t and "? | 7" in t, t)
t = text("model.ifc"); check("IFC summary", "IFCWALL 2" in t and "Hall One" in t, t[:80])
t = text("plan.dxf"); check("DXF summary", "A-WALL" in t and "PANEL LP-1 480V" in t and "LINE 1" in t, t[:100])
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
noisy = subprocess.run(intake.command(noisy_dir, "Governing design criterion"), shell=True,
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
    idx = scan()
    check("scanned PDF is listed", idx["scanned"] == ["scan.pdf"], str(idx["scanned"]))
    n = intake.Intake(json.dumps(idx)).note()
    check("the note says to look at the scan", "scan.pdf (a scan" in n and "view_image" in n)
    print(f"{sum(res)}/{len(res)}")
except ImportError:
    print("SKIPPED 1: no PyMuPDF here, the scanned PDF test did not run")

# --- two documents alike for the first 400k characters are not copies; the copies have a quota
d3 = tempfile.mkdtemp(); body = "Allowable stress for the girder is stated here.\n" * 12000
open(d3 + "/rev_a.txt", "w").write(body + "limit 12 MPa\n"); open(d3 + "/rev_b.txt", "w").write(body + "limit 9 MPa\n")
def scan3(quota=400_000_000):
    old = intake.COPY_QUOTA; intake.COPY_QUOTA = quota
    try: subprocess.run(intake.command(d3, "Check the girder limit"), shell=True, check=True)
    finally: intake.COPY_QUOTA = old
    return json.load(open(intake.INDEX_PATH))
idx = scan3()
check("documents differing after 400k characters are both kept", len(idx["docs"]) == 2, str([d["path"] for d in idx["docs"]]))
idx = scan3(100_000)
sizes = [os.path.getsize(f"{intake.TEXT_DIR}/{d['path']}.txt") for d in idx["docs"]]
check("the copies stop at the quota", sum(sizes) < 100_000 + 25_000 + 400, str(sizes))
print(f"{sum(res)}/{len(res)}")

# --- images a task asks about are documents to open
import intake as _in
out = json.dumps({"docs": [{"path": "a.txt", "copies": [], "chars": 10, "cut": False, "score": 3.0, "hits": ["x"], "passage": "p", "title": "t"}],
                  "other": ["Geometry/section.png", "output/mine.png", "data.bin"], "scanned": []})
it = _in.Intake(out); it.add_images("Check it against the dimensioned assembly drawing.")
key = lambda it: [d["path"] for d in it.key]
check("an image the task asks about is a key document to open", "Geometry/section.png" in key(it) and "output/mine.png" not in [d["path"] for d in it.docs], str(key(it)))
check("the note names it as a document to look at", "Geometry/section.png" in it.note())
it = _in.Intake(out); it.add_images("Write the memo.")
check("a task that speaks of no picture adds none", key(it) == ["a.txt"])

# A source can diverge beyond the extraction limit; it must not merge with its
# earlier revision, and source-cache identity must cover the complete bytes.
d4 = tempfile.mkdtemp()
prefix = b"shared contents\n" * 340000
for name, tail in (("rev_a.txt", b"limit=9"), ("rev_b.txt", b"limit=12")):
    open(os.path.join(d4, name), "wb").write(prefix + tail)
subprocess.run(intake.command(d4, "Check the limit"), shell=True, check=True)
idx = json.load(open(intake.INDEX_PATH))
check("revisions past the extraction limit keep distinct source identities", len(idx["docs"]) == 2)
for doc in idx["docs"]:
    expected = hashlib.sha256(open(os.path.join(d4, doc["path"]), "rb").read()).hexdigest()
    check("source cache digest covers every source byte", expected == doc["source_sha256"])
check("the folder of text copies holds nothing but text copies: a search for a short label must not meet a hash",
      all(name.endswith(".txt") for *_, names in os.walk(intake.TEXT_DIR) for name in names))

# Terms after the ranking-preview limit must still find their source.
d5 = tempfile.mkdtemp()
open(d5 + "/spec.txt", "w").write("general text\n" * 40000 + "Governing Zirconium limit is 42 MPa.\n")
subprocess.run(intake.command(d5, "Check Zirconium"), shell=True, check=True)
idx = json.load(open(intake.INDEX_PATH))
check("ranking includes governing terms after the preview boundary", bool(idx["docs"][0]["hits"]) and "42 MPa" in idx["docs"][0]["passage"])

# A drawing is named by its title block, a report by its first line of words that is no date and no page number.
d6 = tempfile.mkdtemp()
head = "ORCHARD WATER DISTRICT\nPRODUCTION DATA\n"
for name, body in (("c1.txt", head + "SHEET TITLE\nSITE UTILITY PLAN\nSCALE 1:200\n"), ("c2.txt", head + "TITLE | PUMP HOUSE SECTIONS\nSCALE 1:50\n"),
                   ("c3.txt", head + "Drawing title:\nVALVE SCHEDULE\n"), ("report.txt", "14 January 2026\nPage 2 of 9\nPump acceptance test\nThe pump ran for two hours.\n"),
                   ("letter.txt", "March 2026\nReply on the valve order\n")):
    open(os.path.join(d6, name), "w").write(body)
idx = json.loads(subprocess.run(intake.command(d6, "Check the pump"), shell=True, check=True, capture_output=True, text=True).stdout or open(intake.INDEX_PATH).read())
titles = {x["path"]: x["title"] for x in idx["docs"]}
check("a drawing takes its name from its title block", [titles[n] for n in ("c1.txt", "c2.txt", "c3.txt")] == ["SITE UTILITY PLAN", "PUMP HOUSE SECTIONS", "VALVE SCHEDULE"], str(titles))
check("a date or a page number is no title", (titles["report.txt"], titles["letter.txt"]) == ("Pump acceptance test", "Reply on the valve order"), str(titles))

# The note says what the container has to work with, so that no call is spent on what is not there.
kinds_of = list(idx["tools"])
check("the scan lists Python's libraries and the commands", kinds_of[0] == "python " + ".".join(map(str, sys.version_info[:2])) and kinds_of[1] == "commands"
      and all(n.lstrip("-") in intake.LIBRARIES.split() for n in idx["tools"][kinds_of[0]]), str(idx["tools"]))
said = intake.Intake(json.dumps({**idx, "tools": {"python 3.11": ["numpy", "-scipy"], "commands": ["soffice"]}})).note()
check("the note tells what is there and what is not", "This container's python 3.11: numpy; not there: scipy.\nIts commands: soffice." in said, said[-400:])

# A disk that is nearly full: the text copies take half of what is free at most, and a document without a copy says so.
small = tempfile.mkdtemp()
open(small + "/sitecustomize.py", "w").write("import os\nreal = os.statvfs\nclass Few:\n    f_bavail, f_frsize = 4, 1024\nos.statvfs = lambda p: Few if 'ple_work' in str(p) else real(p)\n")
d7 = tempfile.mkdtemp()
open(d7 + "/a_short.txt", "w").write("Bearing B-1 carries 40 kN.\n"); open(d7 + "/b_long.txt", "w").write("Bearing B-2 carries 90 kN.\n" * 900)
unnamed = "c" * 249 + ".txt"; open(os.path.join(d7, unnamed), "w").write("Bearing B-3 carries 70 kN.\n")
subprocess.run(intake.command(d7, "Check the bearing"), shell=True, check=True, capture_output=True, env={**os.environ, "PYTHONPATH": small})
idx = json.load(open(intake.INDEX_PATH))
check("a full disk: the copies keep to half of what is free, and a cut one is marked", {x["path"]: x["cut"] for x in idx["docs"]} == {"a_short.txt": False, "b_long.txt": True}
      and sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(intake.TEXT_DIR) for f in fs if f[1:2] == "_") <= 2048, str([(x["path"], x["cut"]) for x in idx["docs"]]))
check("a document whose copy cannot be written is listed with the reason", unnamed in idx["other"] and "no text copy (File name too long)" in idx["kinds"].get(unnamed, ""), str(idx["kinds"]))

# The harness's own folder moves to a place with room when /tmp has none.
import config
def set_up(first_fails):
    base = tempfile.mkdtemp(); os.makedirs(base + "/tmp"); os.makedirs(base + "/shm")
    script = config.SETUP.replace("/tmp/ple_work", base + "/tmp/ple_work").replace("/dev/shm", base + "/shm")
    out = subprocess.run(["bash", "-c", ("n=0; head() { n=$((n+1)); [ $n -gt 1 ] && command head \"$@\"; }; " if first_fails else "") + script], capture_output=True, text=True)
    return base, out
base, out = set_up(False)
check("set-up: the work folder stands in /tmp", out.stdout == "" and not os.path.islink(base + "/tmp/ple_work") and os.path.exists(base + "/tmp/ple_work/start")
      and os.listdir(base + "/tmp/ple_work/scratch") == [] and not os.path.exists(base + "/tmp/ple_work/room"), out)
base, out = set_up(True)
check("set-up: without room there it is a link to a place that has it", "work folder: " + base + "/shm/ple_work" in out.stdout and os.path.realpath(base + "/tmp/ple_work") == os.path.realpath(base + "/shm/ple_work")
      and os.path.exists(base + "/shm/ple_work/start") and os.path.isdir(base + "/shm/ple_work/scratch"), out)
print(f"{sum(res)}/{len(res)}")
raise SystemExit(0 if all(res) else 1)
