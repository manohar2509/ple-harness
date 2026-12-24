"""How each kind of engineering file is told as text: tables, drawings, models, workbooks, letters, mail, archives.

Every file here is made by the test itself, from the format's own definition, and is read without any library,
as in a container that has nothing but Python.
"""
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import clauses
import intake
import readers

passed = failed = 0


def check(name, ok, detail=""):
  global passed, failed
  passed, failed = passed + bool(ok), failed + (not ok)
  print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{str(detail)[:900]}]"))


R = {"__name__": "readers_in_container"}
exec(readers.source(), R)  # packed, as it is sent to the container
check("source: the packed code defines what the code defines", all(k in R for k in ("text_of", "text_within", "kind_of", "inside")))
check("source: it stays well below the longest command argument", len(readers.source()) < 60_000, len(readers.source()))

folder = tempfile.mkdtemp()


def put(name, parts):
  """A file from its bytes or its text, or an archive from its parts."""
  path = os.path.join(folder, name)
  if isinstance(parts, dict):
    with zipfile.ZipFile(path, "w") as z:
      for part, data in parts.items():
        z.writestr(part, data)
  else:
    with open(path, "wb") as f:
      f.write(parts if isinstance(parts, bytes) else parts.encode())
  return path


read = lambda name, parts: R["text_of"](put(name, parts)) or ""

# --- tables on a PDF page, from the places of its words -------------------------------------------


def words(x, y, text, size=10):
  """The words of a text set at x, y: letters half as wide as high, one letter between words."""
  out = []
  for w in text.split(" "):
    out.append((x, y, x + 0.5 * size * len(w), y + size, w))
    x += 0.5 * size * (len(w) + 0.6)
  return out


def page(cells, rules=(), sheet=False):
  lines = [words(*c) for c in cells]
  texts = [c[2] for c in cells]
  return R["with_tables"](texts, lines, lambda: list(rules), sheet)


rows = [("Panel", "Width (ft)", "Load (plf)"), ("W01", "12", "310"), ("W02", "14", ""), ("W03", "12", "295")]
cells = [(50 + 120 * i, 100 + 16 * n, t) for n, row in enumerate(rows) for i, t in enumerate(row) if t]
got = page(cells) or ""
check("pdf: a table without lines is told row by row", "Panel | Width (ft) | Load (plf)\nW01 | 12 | 310\nW02 | 14\nW03 | 12 | 295" in got, got)

tall = [(50, 100, "Case"), (150, 100, "Requirement"), (400, 100, "Limit"),
        (50, 124, "7.2"), (150, 118, "Deflection under service load, for"), (150, 130, "each scenario"), (400, 124, "L/360"),
        (50, 154, "7.3"), (150, 148, "Reveal between panels, measured on"), (150, 160, "the finished wall"), (400, 154, "20 mm")]
lines = [(45, 460, y) for y in (96, 114, 144, 174)]
got = page(tall, lines) or ""
check("pdf: the lines of a wrapped cell stay in its row", "7.2 | Deflection under service load, for each scenario | L/360" in got
      and "7.3 | Reveal between panels, measured on the finished wall | 20 mm" in got, got)

head = [(50, 30 + 12 * n, "The values below replace those of the first issue and are used for each of the load cases of clause 7") for n in range(5)]
got = page(head + tall, [(45, 460, 20)] + lines) or ""
check("pdf: text between the line under a page's head and a table stays text", "\n".join(t for _, _, t in head) in got
      and "7.2 | Deflection under service load, for each scenario | L/360" in got, got)


class Drawn:
  """A page as the PDF library shows its drawings."""
  rotation = 0

  def __init__(self, tone):
    self.tone = tone

  def read_contents(self):
    return b""

  def get_cdrawings(self):
    return [{"type": "f", "fill": self.tone, "items": [("re", (72, 100 + 30 * n, 300, 120 + 30 * n), 1)]} for n in range(4)]


check("pdf: white boxes behind the lines of a text are no lines of a table", R["pdf_rules"](Drawn((1.0, 1.0, 1.0))) == [] and len(R["pdf_rules"](Drawn((0.8, 0.8, 0.8)))) == 8,
      R["pdf_rules"](Drawn((0.8, 0.8, 0.8))))
prose = [(50, 100 + 14 * n, "The designer shall verify the diaphragm for each of the load cases that are listed in clause 7 of this document") for n in range(6)]
check("pdf: running text is left as it is", page(prose) is None, page(prose))
two = [(50 + 260 * i, 100 + 14 * n, "each panel carries its own load to the base of the wall") for n in range(12) for i in range(2)]
check("pdf: two columns of running text are no table", not page(two) or " | " not in page(two), page(two))
motors = [("TAG", "SERVICE", "HP", "ROOM"), ("P-1", "FEED PUMP", "50", "104"), ("K-2", "COMPRESSOR", "75", "106"), ("F-3", "FAN", "5", "ROOF")]
sheet = ([(100 + 150 * i, 200 + 20 * n, t) for n, row in enumerate(motors) for i, t in enumerate(row)] + [(1000, 300, "P-1"), (1008, 312, "50 HP"), (1400, 300, "K-2")]
         + [(100, 900 + 12 * n, t) for n, t in enumerate(("NOTES", "1. SUPPORT THE PIPES AT EACH CHANGE OF DIRECTION AND AT", "EVERY VALVE."))])
got = page(sheet, sheet=(2000, 1500)) or ""
check("pdf: a label on a drawing sheet has its place on it", "\nP-1  (at 0.508, 0.207)\n50 HP\n" in got and "\nK-2  (at 0.704, 0.203)" in got, got)
check("pdf: a schedule on a drawing sheet is told by rows", "TAG | SERVICE | HP | ROOM\nP-1 | FEED PUMP | 50 | 104\nK-2 | COMPRESSOR | 75 | 106" in got, got)
check("pdf: the notes on a drawing sheet stay together", re.search(r"NOTES  \(at [\d.]+, [\d.]+\)\n1\. SUPPORT THE PIPES AT EACH CHANGE OF DIRECTION AND AT\nEVERY VALVE\.$", got), got)
check("pdf: a sheet that is only a picture says nothing", R["with_tables"]([], [], lambda: [], (2000, 1500)) is None)
form = [(50, 100, "Action"), (200, 100, "Seal"), (50, 120, "[ X ] NO EXCEPTION TAKEN"), (200, 120, "E-63421"), (50, 134, "[")]
form_words = [words(*c) for c in form[:4]] + [[(50, 134, 53, 144, "["), (62, 134, 65, 144, "]"), (68, 134, 120, 144, "REJECTED")]]
got = R["cells_of"](form_words[-1])
check("pdf: an empty check box stays with its label", len(got) == 1 and got[0][4] == "[ ] REJECTED", got)
got = R["tidy"]("S-A\n" * 9 + "Speci\ufb01cation e\ufb03ciency\n\n\n\nA\u2010101")
check("pdf: a label drawn many times is told once, joined letters are plain ones",
      got.startswith("S-A\n[the same label 8 more times]\nSpecification efficiency") and got.endswith("A-101"), got)

# --- drawings --------------------------------------------------------------------------------------


def dxf(*entities, units="4"):
  """A drawing from its entities, each a list of code, value, code, value."""
  pairs = ["0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", units, "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
  for e in entities:
    pairs += e
  return "\n".join(pairs + ["0", "ENDSEC", "0", "EOF"])


def text(x, y, said, layer="NOTES", high="2.5"):
  return ["0", "TEXT", "8", layer, "10", str(x), "20", str(y), "40", high, "1", said]


plan = dxf(
    text(5, 90, "1. PANEL WELDS SHALL BE E70XX, MINIMUM 3/16 IN."),
    ["0", "TEXT", "8", "GRID", "10", "1", "20", "2", "11", "50", "21", "60", "40", "3", "72", "1", "73", "2", "1", "B-4"],
    ["0", "MTEXT", "8", "NOTES", "10", "5", "20", "80", "40", "2.5", "1", "{\\fArial|b0;SEE \\H2.5;S-501\\PFOR DETAILS}"],
    ["0", "INSERT", "8", "M-EQPM", "66", "1", "2", "VAV", "10", "12", "20", "14", "50", "90",
     "0", "ATTRIB", "8", "M-EQPM", "10", "12", "20", "14", "2", "TAG", "1", "VAV-3", "0", "SEQEND"],
    ["0", "LWPOLYLINE", "8", "S-WALL", "90", "4", "70", "1", "10", "0", "20", "0", "10", "6000", "20", "0", "10", "6000", "20", "200", "10", "0", "20", "200"],
    ["0", "LINE", "8", "S-BEAM", "10", "0", "20", "0", "11", "3000", "21", "4000"],
    ["0", "DIMENSION", "8", "DIMS", "10", "0", "20", "-500", "13", "0", "23", "0", "14", "6000", "24", "0", "42", "6000", "1", "<> TYP"],
    text(5, 5, "SHEET S-101")[:4] + ["67", "1"] + text(5, 5, "SHEET S-101")[4:])
got = read("plan.dxf", plan)
check("dxf: units come first", got.startswith("DXF drawing, units mm"), got)
check("dxf: a note opens its line, its place follows", "\n1. PANEL WELDS SHALL BE E70XX, MINIMUM 3/16 IN.  (at 5, 90)" in got, got)
check("dxf: a centred text stands where it is drawn", "B-4  (at 50, 60)" in got, got)
check("dxf: the codes of a formatted text are not shown", "SEE S-501 / FOR DETAILS  (at 5, 80)" in got, got)
check("dxf: a symbol has its attributes and its turn", "VAV on M-EQPM, 1: 12, 14, turned 90 deg [TAG VAV-3]" in got, got)
check("dxf: a closed outline has its size and area", "rectangle 6000 x 200, from 0, 0 to 6000, 200, area 1200000" in got, got)
check("dxf: a dimension has its value and its ends", "dimension 6000 TYP  (at 0, -500, from 0, 0 to 6000, 0)" in got, got)
check("dxf: what is on the paper sheet is told apart", "SHEET S-101  (at 5, 5, on the paper sheet)" in got, got)
layer = lambda name, *more: ["0", "LAYER", "2", name, *more]
shown = dxf(["0", "MULTILEADER", "8", "NOTES", "300", "CONTEXT_DATA{", "10", "25", "20", "22", "304", "WELD ALL\\PAROUND", "302", "LEADER{", "10", "24", "20", "22",
             "304", "LEADER_LINE{", "10", "2", "20", "3", "305", "}", "303", "}", "301", "}"],
            ["0", "MTEXT", "5", "A1", "8", "NOTES", "10", "70", "20", "13", "40", "2", "1", "NEW VALVE"], ["0", "LEADER", "8", "NOTES", "340", "A1", "10", "25", "20", "5", "10", "68", "20", "12"],
            ["0", "DIMENSION", "8", "NOTES", "10", "0", "20", "90", "70", "32", "1", "1500 MIN", "13", "0", "23", "80", "14", "900", "24", "85", "50", "0"],
            ["0", "DIMENSION", "8", "NOTES", "10", "0", "20", "90", "70", "33", "1", "<>", "13", "0", "23", "0", "14", "30", "24", "40"],
            ["0", "HATCH", "8", "PAVING", "2", "ANSI31", "10", "0", "20", "0", "10", "5", "20", "6", "10", "15", "20", "6", "10", "15", "20", "26"],
            text(1, 1, "OLD PUMP", "DEMO")).replace("ENDSEC\n0\nSECTION\n2\nENTITIES", "\n".join(
                ["ENDSEC", "0", "SECTION", "2", "TABLES", *layer("NOTES", "70", "0", "62", "7"), *layer("DEMO", "70", "1", "62", "7"), *layer("HOLD", "70", "0", "62", "-3"), "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]))
got = read("states.dxf", shown)
check("dxf: a callout has its text and where its arrow points", "WELD ALL / AROUND  (at 25, 22, its arrow to 2, 3)" in got and "NEW VALVE  (at 70, 13, its arrow to 25, 5)" in got, got)
check("dxf: a dimension without a stored length has the one between its points", "dimension 1500 MIN, drawn length 900" in got and "dimension 50  (at" in got, got)
check("dxf: a layer that is not shown says so", "[layer DEMO (frozen: not shown)]\nOLD PUMP" in got and "HOLD (switched off: not shown)" in got and "[layer NOTES]" in got, got)
check("dxf: a filled area has its place", "area filled with ANSI31, within 5, 6 to 15, 26" in got, got)
table = [("LINE", "FROM", "TO", "KIND"), ("CH-S", "0", "240", "CHORD"), ("CH-N", "0", "", "CHORD"), ("DR-1", "0", "120", "DRAG STRUT")]
got = read("schedule.dxf", dxf(*[text(300 + 20 * i, 200 - 5 * n, t) for n, row in enumerate(table) for i, t in enumerate(row) if t],
                               *[text(40 * i, 100 * n, f"RTU-{4 * n + i}", "EQUIP") for n in range(3) for i in range(4)]))
check("dxf: the rows of a schedule are lines of a table", "LINE | FROM | TO | KIND  (at 300, 200)\nCH-S | 0 | 240 | CHORD" in got
      and "CH-N | 0 |  | CHORD" in got and "DR-1 | 0 | 120 | DRAG STRUT" in got, got)
check("dxf: labels that line up on a plan keep a place each", "RTU-6  (at 80, 100)" in got and "RTU-6 |" not in got, got)

# --- models ----------------------------------------------------------------------------------------
head = "ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n"
model = head + """#1=IFCSIUNIT(*,.LENGTHUNIT.,.MILLI.,.METRE.);
#2=IFCCARTESIANPOINT((0.,0.,0.));
#3=IFCAXIS2PLACEMENT3D(#2,$,$);
#4=IFCLOCALPLACEMENT($,#3);
#5=IFCBUILDINGSTOREY('s',$,'Level 2',$,$,#7,$,$,.ELEMENT.,4200.);
#6=IFCCARTESIANPOINT((0.,0.,4200.));
#7=IFCLOCALPLACEMENT(#4,#8);
#8=IFCAXIS2PLACEMENT3D(#6,$,$);
#9=IFCCARTESIANPOINT((3000.,1500.,-300.));
#10=IFCAXIS2PLACEMENT3D(#9,$,$);
#11=IFCLOCALPLACEMENT(#7,#10);
#12=IFCBEAM('b',$,'B1; note /* no comment */',$,$,#11,$,$,$);
#13=IFCRELCONTAINEDINSPATIALSTRUCTURE('r',$,$,$,(#12),#5);
ENDSEC;
END-ISO-10303-21;
"""
got = read("m.ifc", model)
check("ifc: an element has its storey and its place in the model", re.search(r"IFCBEAM \| B1;[^|]*\| Level 2 \| 3000, 1500, 3900", got), got)
faces = "".join(f"#{n}=IFCCARTESIANPOINT(({n}.,0.,\n0.));\r\n" for n in range(100, 60_000))
start = time.time()
got = read("large.ifc", model.replace("ENDSEC;\nEND-ISO", faces + "ENDSEC;\nEND-ISO"))
check("ifc: a large model whose entities run over line ends is read in seconds", "IFCBEAM | B1" in got and time.time() - start < 15, f"{time.time() - start:.1f} s")
mesh = b"\0" * 80 + struct.pack("<I", 2) + b"".join(struct.pack("<12fH", 0, 0, 1, *p, 0) for p in ((0, 0, 0, 40, 0, 0, 0, 25, 0), (40, 0, 0, 40, 25, 0, 0, 25, 3)))
got = read("part.stl", mesh)
check("stl: a mesh has its size", "2 triangles" in got and "40" in got and "25" in got, got)

shape = lambda n, x, y, z: "".join(f"#{n + i}=CARTESIAN_POINT('',({p}));\n#{n + i + 4}=VERTEX_POINT('',#{n + i});\n" for i, p in enumerate((f"0.,0.,0.", f"{x},0.,0.", f"{x},{y},0.", f"{x},{y},{z}")))
solid = """ISO-10303-21;
DATA;
#1=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));
#2=PRODUCT('SKID','SKID','pump skid',());
#3=PRODUCT_DEFINITION_FORMATION('','',#2);
#4=PRODUCT_DEFINITION('design','',#3,#90);
#5=PRODUCT('P-1','P-1','feed pump',());
#6=PRODUCT_DEFINITION_FORMATION('','',#5);
#7=PRODUCT_DEFINITION('design','',#6,#90);
#8=PRODUCT_DEFINITION_SHAPE('','',#7);
#9=SHAPE_REPRESENTATION('P-1',(#10,#11),#90);
#10=AXIS2_PLACEMENT_3D('',#30,$,$);
#11=MANIFOLD_SOLID_BREP('casing',#12);
#12=CLOSED_SHELL('',(#44,#45,#46,#47,#13));
#13=EDGE_CURVE('',#44,#44,#14,.T.);
#14=CIRCLE('',#15,60.);
#15=AXIS2_PLACEMENT_3D('',#30,#31,#32);
#16=SHAPE_DEFINITION_REPRESENTATION(#8,#9);
#17=NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','P-1','',#4,#7,$);
#18=PRODUCT_DEFINITION_SHAPE('','',#17);
#19=ITEM_DEFINED_TRANSFORMATION('','',#10,#20);
#20=AXIS2_PLACEMENT_3D('',#33,#31,#32);
#21=(REPRESENTATION_RELATIONSHIP('','',#9,#9) REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#19) SHAPE_REPRESENTATION_RELATIONSHIP());
#22=CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#21,#18);
#30=CARTESIAN_POINT('',(0.,0.,0.));
#31=DIRECTION('',(0.,0.,1.));
#32=DIRECTION('',(1.,0.,0.));
#33=CARTESIAN_POINT('',(700.,1600.,150.));
""" + shape(40, "300.", "200.", "90.") + "ENDSEC;\nEND-ISO-10303-21;\n"
got = read("skid.step", solid)
check("step: a part has the box of its solids, a round one its full width", "P-1 | feed pump | casing from -60, -60, 0 to 300, 200, 90" in got, got)
check("step: an assembly tells where it puts a part", "P-1 in SKID: its origin at 700, 1600, 150" in got, got)

# --- workbooks -------------------------------------------------------------------------------------
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def book(sheet, more=""):
  return {
      "xl/workbook.xml": f'<workbook xmlns="{S}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                         f'<sheet name="Loads" sheetId="1" r:id="rId1"/>{more}</sheets></workbook>',
      "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                    '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x/worksheet"/>'
                                    '<Relationship Id="rId2" Target="worksheets/sheet2.xml" Type="x/worksheet"/></Relationships>',
      "xl/styles.xml": f'<styleSheet xmlns="{S}"><numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd"/></numFmts><cellXfs>'
                       '<xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="9"/><xf numFmtId="10"/></cellXfs></styleSheet>',
      "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{S}">{sheet}</worksheet>',
      "xl/worksheets/sheet2.xml": f'<worksheet xmlns="{S}"><sheetData><row r="1"><c r="A1"><v>5</v></c></row></sheetData></worksheet>'}


say = lambda at, t: f'<c r="{at}" t="inlineStr"><is><t>{t}</t></is></c>'
got = read("loads.xlsx", book(
    '<cols><col min="4" max="4" hidden="1"/></cols><sheetData>'
    f'<row r="1">{say("A1", "Issued")}<c r="B1" s="1"><v>46266</v></c><c r="C1" s="2"><v>46266</v></c></row>'
    f'<row r="2">{say("A2", "Share")}<c r="B2" s="3"><v>0.15</v></c><c r="C2" s="4"><v>0.1234</v></c></row>'
    f'<row r="3">{say("A3", "Total")}<c r="B3"><f>B4+B5</f><v>30</v></c><c r="C3"><f>SUM(B4:B5)</f></c></row>'
    '<row r="4" hidden="1"><c r="B4"><v>10</v></c></row><row r="5"><c r="B5"><v>20.500000000000004</v></c><c r="D5"><v>7</v></c></row></sheetData>',
    '<sheet name="Old" sheetId="2" state="hidden" r:id="rId2"/>'))
check("workbook: a date is a date and a share a percentage", "Issued | 2026-09-01 | 2026-09-01" in got and "Share | 15% | 12.34%" in got, got)
check("workbook: a formula has its value in the row and its text below", "Total | 30 | =SUM(B4:B5)" in got and "B3 =B4+B5" in got, got)
check("workbook: hidden rows, columns and sheets are told", "[hidden: rows 4; columns D]" in got and "[this sheet is hidden in the workbook]" in got, got)
painted = book(f'<sheetData><row r="1">{say("A1", "B7")}<c r="B1" s="1"><v>4</v></c></row><row r="2">{say("A2", "B8").replace("<c ", '<c s="1" ')}<c r="B2" s="1"><v>5</v></c>'
               f'<c r="C2" s="2"><v>9</v></c></row><row r="4"><c r="A4" s="1"/>{say("B4", "On hold")}</row></sheetData>')
painted["xl/styles.xml"] = (f'<styleSheet xmlns="{S}"><fonts><font/><font><strike/></font></fonts><fills><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="solid">'
                            '<fgColor rgb="FFF4B183"/></patternFill></fill></fills><cellXfs><xf fontId="0" fillId="0"/><xf fontId="0" fillId="1"/><xf fontId="1" fillId="0"/></cellXfs></styleSheet>')
got_painted = read("hold.xlsx", painted)
check("workbook: cells that a colour or a line through them sets apart are told", "[cells filled orange F4B183: B1:B2, A2, A4; struck out: C2]" in got_painted
      or "[cells filled orange F4B183: B1, A2:B2, A4; struck out: C2]" in got_painted, got_painted)
check("workbook: a number has no digits that only a computer sees", "20.5" in got and "20.500000000000004" not in got, got)

# --- letters and reports ---------------------------------------------------------------------------
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
p = lambda t, how="": f'<w:p><w:pPr>{how}</w:pPr><w:r><w:t xml:space="preserve">{t}</w:t></w:r></w:p>'
at = lambda level: f'<w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="1"/></w:numPr>'
cell = lambda *t: "<w:tc>" + "".join(p(x) for x in t) + "</w:tc>"
level = lambda n, kind, said: f'<w:lvl w:ilvl="{n}"><w:start w:val="1"/><w:numFmt w:val="{kind}"/><w:lvlText w:val="{said}"/></w:lvl>'
got = read("criteria.docx", {
    "word/document.xml": f'<w:document xmlns:w="{W}"><w:body>' + p("Scope", at(0)) + p("Loads", at(0)) + p("Snow", at(1)) + p("drift", at(2)) + p("sliding", at(2)) + p("Wind", at(1))
                         + "<w:tbl><w:tr>" + cell("Item") + cell("Load (kPa)") + "</w:tr><w:tr>" + cell("Roof", "deck") + cell("1.44") + "</w:tr></w:tbl></w:body></w:document>",
    "word/numbering.xml": f'<w:numbering xmlns:w="{W}"><w:abstractNum w:abstractNumId="0">' + level(0, "decimal", "%1.") + level(1, "decimal", "%1.%2") + level(2, "lowerLetter", "(%3)")
                          + '</w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>'})
check("word: the numbers that Word makes are in the text", "2. Loads\n2.1 Snow\n(a) drift\n(b) sliding\n2.2 Wind" in got, got)
check("word: a table is told by rows, a cell of two paragraphs is one cell", "Item | Load (kPa)\nRoof deck | 1.44" in got, got)

# --- mail and archives -----------------------------------------------------------------------------
mail = ("From: A <a@x.org>\r\nTo: B <b@x.org>\r\nCc: Site Lead <c@x.org>\r\nDate: Mon, 3 Aug 2026 09:00:00 +0000\r\nSubject: RFI 12\r\nMIME-Version: 1.0\r\n"
        "Content-Type: multipart/mixed; boundary=X\r\n\r\n--X\r\nContent-Type: text/html\r\n\r\n<p>Use <b>450</b> kPa.</p>\r\n"
        "--X\r\nContent-Type: text/csv\r\nContent-Disposition: attachment; filename=\"loads.csv\"\r\n\r\nbay,kN\n3,12\n\r\n--X--\r\n")
got = read("rfi.eml", mail)
check("mail: who else got it is told, and the words of a page are read", "Cc: Site Lead <c@x.org>" in got and "Use 450 kPa." in got, got)
check("mail: an attachment is read with it", "[attachment: loads.csv" in got and "3,12" in got, got)
got = read("submittal.zip", {"calc/loads.csv": "bay,kN\n3,12\n", "photo.png": b"\x89PNG....", "criteria.docx": open(os.path.join(folder, "criteria.docx"), "rb").read()})
check("archive: its files are listed and the readable ones read", "Archive of 3 files" in got and "photo.png" in got and "3,12" in got and "2.1 Snow" in got, got)

# --- plain text ------------------------------------------------------------------------------------
check("text: lines end alike, whatever wrote them", read("a.txt", b"a\r\nb\rc\n") == "a\nb\nc\n")
check("text: other codings are read", read("b.txt", "Z = 5 k\u03a9\n".encode("utf-16")).strip() == "Z = 5 k\u03a9" and read("c.txt", "25\xb0C caf\xe9\n".encode("cp1252")).strip() == "25\xb0C caf\xe9")
digits = "STATION TABLE\n" + ("0123456789" * 7 + "\n") * 40
check("text: a table of digits without spaces is kept", read("fixed.txt", digits) == digits)
coded = read("notes.txt", "The seal:\n" + ("aGVsbG8gd29ybGQgaGVsbG8gd29ybGQgaGVsbG8gd29ybGQgaGVsbG8gd29ybGQgaGVs\n") * 40 + "End.\n")
check("text: a picture written as letters is told by its size", "characters of encoded data]" in coded and "End." in coded and len(coded) < 200, coded)
check("kind: a file that holds no text is named", "AutoCAD" in R["kind_of"](put("a.dwg", b"AC1027" + b"\0" * 40)) or "DWG" in R["kind_of"](put("a.dwg", b"AC1027" + b"\0" * 40)), R["kind_of"](put("a.dwg", b"AC1027" + b"\0" * 40)))

# --- one file may not hold up the others -----------------------------------------------------------
slow = dict(R)
exec("def text_of(path, *a):\n    t = time.time()\n    while time.time() - t < 30: pass", slow)
exec(readers.READERS[readers.READERS.index("def text_within("):], slow)
start, said = time.time(), ""
try:
  slow["text_within"](put("slow.txt", "x"), 2)
except TimeoutError as exc:
  said = str(exc)
check("time: a file that takes too long is given up, with the reason", "more than 2 seconds" in said and time.time() - start < 6, f"{said} {time.time() - start:.1f}")
check("time: the clock is off afterwards", R["text_within"](put("quick.txt", "x"), 5) == "x")

# --- notes that speak of a format, or look like another one, stay whole ------------------------------
tail = "".join(f"## Part {i}\n\nThe rule of part {i} holds for every building, with its own limit.\n\n" for i in range(80)) + "The last line."
for name, start in (("contract.md", "# Contract\n\nThe model is an ISO-10303-21 file with `FILE_SCHEMA(('IFC4'))` in its head.\n\n"),
                    ("sample.txt", "A sample:\n\nISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n#1=IFCPROJECT('x',$,'P',$,$,$,$,$,$);\nENDSEC;\n\n"),
                    ("template.md", "<PROJECT NAME> basis of design\n\nReplace <PROJECT NAME> by the name in the contract.\n\n"),
                    ("table.csv", "<pending>,value\n<none>,3\n"),
                    ("plot.md", "%PDF and DXF exports: 0\nSECTION\n2\nENTITIES are the first lines of a DXF.\n\n"),
                    ("memo.txt", "From: R. Shah\nTo: Site team\nSubject: Anchors\n\n")):
  got = read(name, start + tail)
  lost = [w for w in re.findall(r"[A-Za-z0-9]+", start + tail) if w not in got]
  check(f"notes: {name} keeps every word", not lost and got.count("holds for every building") == 80 and got.rstrip().endswith("The last line."), f"{lost[:8]} {len(got)}")
check("ifc: a model under another name is still read as one", "IFCBEAM | B1" in read("model.txt", model), read("model.txt", model)[:300])

# --- from the scan to the list of requirements -------------------------------------------------------
root = tempfile.mkdtemp()
for name in ("plan.dxf", "criteria.docx", "loads.xlsx", "rfi.eml"):
  with open(os.path.join(root, name), "wb") as f:
    f.write(open(os.path.join(folder, name), "rb").read())
for plain in (False, True):
  subprocess.run(intake.command(root, "Check the welds of the panels.", plain=plain), shell=True, check=True)
  index = json.load(open(intake.INDEX_PATH))
  check(f"scan ({'plain' if plain else 'full'}): every file has its text copy", len(index["docs"]) == 4 and not index["other"], index)
subprocess.run([sys.executable, "-", intake.TEXT_DIR, clauses.JSON_PATH, clauses.LIST_PATH, clauses.MORE_PATH, "[]", "Check the welds."],
               input=clauses.SCRIPT, text=True, check=True, capture_output=True)
listed = [c for c in json.load(open(clauses.JSON_PATH)) if c["doc"] == "plan.dxf"]
check("requirements: a note on a drawing is one, without its place", any("E70XX, MINIMUM 3/16 IN." in c["text"] and "(at" not in c["text"] for c in listed), listed)

print(f"{passed}/{passed + failed}")
raise SystemExit(1 if failed else 0)
