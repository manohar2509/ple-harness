"""Checks deliverables in code before the work is accepted.

A script in the task container opens every file the task created or changed and
reports faults that need no judgement: unreadable or empty files, leftover
placeholders, spreadsheet error values and out-of-date copies inside a zip.
"""

import json
import os
import posixpath
import re
import shlex

from intake import OLD_NAME
from snippets import MOVED_IN

# what one run of the code checks looks at: files, the size of a file, the members of a
# zip; the rest is reported UNKNOWN
CHECK_MAX_FILES = 400
CHECK_MAX_MB = 200
CHECK_MAX_MEMBERS = 1000
# Public PLE artifact capture/export limits, independent of inspection bounds.
# A file may be readable in the live container yet be dropped from the submitted
# artifacts altogether when it exceeds these limits (ple/kit/artifacts.py).
ARTIFACT_MAX_FILE_BYTES = 95 << 20
ARTIFACT_MAX_TASK_BYTES = 256 << 20

REPORT_PATH = "/tmp/ple_work/checks.json"
BASIS_PATH = "/tmp/ple_work/requirements.tsv"
NO_FILES = "no file was created or changed in the workspace"
START_MANIFEST = "/tmp/ple_work/start_manifest.json"
# the clauses listed at the start (clauses.py) that the delivered register has no row for
OPEN_LIST = "/tmp/ple_work/clauses_open.tsv"
# the figures that the clauses of the register print and that none of its values on them holds
FIGURE_LIST = "/tmp/ple_work/figures_open.tsv"
# in the fault on what a rewrite of the register took out: it earns the finish check one more round
LOST = "that the register held at the last check are in none of its rows for their clause now"

# Run once at the start: the size and sha256 of every workspace file as the task
# shipped it, so that a file that is copied or moved into place with its old time,
# or left as the starter stub, is still told apart from one that was written.
# argv: the workspace, the output path
MANIFEST_SCRIPT = r'''
import hashlib, json, os, sys
root, out = sys.argv[1:3]
files, total, complete = {}, 0, True
for folder, dirs, names in os.walk(root):
    dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}]
    for n in names:
        p = os.path.join(folder, n)
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        size = os.path.getsize(p)
        if size > 20_000_000 or len(files) >= 5000 or total + size > 400_000_000:
            complete = False
            continue
        total += size
        with open(p, "rb") as f:
            files[os.path.relpath(p, root)] = [size, hashlib.sha256(f.read()).hexdigest()]
os.makedirs(os.path.dirname(out), exist_ok=True)
with open(out, "w") as f:
    json.dump({"complete": complete, "base": os.path.abspath(root), "files": files}, f)
'''


def manifest_command(workdir: str) -> str:
  """Returns the shell command that records the workspace at the start."""
  return (
      f"python3 - {shlex.quote(workdir)} {START_MANIFEST} <<'PLE_MANIFEST'\n"
      f"{MANIFEST_SCRIPT}\nPLE_MANIFEST"
  )

# Reads a workbook's sheets with every cell under its own column. Part of each
# script that opens a delivered workbook (it needs html, os and re).
XLSX_ROWS = r'''
def uncalculated(attrs, body):
    """Whether a cell holds a formula and no value for it (a stored empty text is a value)."""
    return ("<f" in body and not re.search(r"<v(?:\s[^>]*)?>\s*[^<\s][^<]*</v>", body)
            and not (re.search(r'\bt="str"', attrs) and re.search(r"<v(?:\s[^>]*)?/>|<v(?:\s[^>]*)?></v>", body)))

def xlsx_rows(z):
    """The rows of each worksheet, cells placed by their column letters; a formula with no stored value as "=...".
    """
    names = z.namelist()
    # some programs write every tag with a prefix: <x:row>, <x:c>, <ns0:v>
    tags = lambda name: re.sub(r"(</?)[\w.-]+:(?=(?:row|c|v|f|is|t|r|si|sheet|Relationship|Relationships|workbook)\b)", r"\1", z.read(name).decode("utf-8", "replace"))
    shared = []
    if "xl/sharedStrings.xml" in names:
        xml = tags("xl/sharedStrings.xml")
        shared = [html.unescape(re.sub(r"<[^>]+>", "", si)) for si in re.findall(r"<si(?:\s[^>]*)?>(.*?)</si>", xml, re.S)]
    # the sheets' own names, through the workbook and its relationships
    titles = {}
    try:
        targets = {}
        for attrs in re.findall(r"<Relationship\b([^>]*)>", tags("xl/_rels/workbook.xml.rels")):
            rid, target = re.search(r'\bId="([^"]+)"', attrs), re.search(r'\bTarget="([^"]+)"', attrs)
            if rid and target:
                t = target.group(1).replace("\\", "/").lstrip("/")
                while t.startswith("../"):
                    t = t[3:]
                while t.startswith("xl/xl/"):
                    t = t[3:]
                targets[rid.group(1)] = t if t.startswith("xl/") else "xl/" + t
        for attrs in re.findall(r"<sheet\b([^>]*)/?>", tags("xl/workbook.xml")):
            name, rid = re.search(r'\bname="([^"]*)"', attrs), re.search(r'\br:id="([^"]+)"', attrs)
            if name and rid and rid.group(1) in targets:
                titles[targets[rid.group(1)]] = html.unescape(name.group(1))
    except (KeyError, ValueError):
        pass
    sheets = {}
    for n in sorted(x for x in names if re.match(r"xl/worksheets/[^/]+\.xml$", x)):
        rows = []
        # a row with no cells may be written as <row r="3"/>
        for row in re.findall(r"<row\b(?:[^>/]|/(?!>))*(?:/>|>(.*?)</row>)", tags(n), re.S):
            cells, col = {}, -1
            for attrs, body in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                ref = re.search(r'\br="([A-Z]+)\d+"', attrs)
                if ref:
                    col = 0
                    for ch in ref.group(1):
                        col = col * 26 + ord(ch) - 64
                    col -= 1
                else:
                    col += 1  # a cell with no address stands next to the one before it
                if not body:
                    continue  # a blank cell with a style
                v = re.search(r"<v(?:\s[^>]*)?>(.*?)</v>", body, re.S)
                if 't="s"' in attrs and v:
                    try:
                        cells[col] = shared[int(v.group(1))]
                    except (ValueError, IndexError):
                        cells[col] = ""
                elif uncalculated(attrs, body):
                    made = re.search(r"<f\b[^>]*>([^<]*)</f>", body)
                    cells[col] = "=" + (html.unescape(made.group(1)).strip() if made and made.group(1).strip() else "(formula)")
                else:
                    cells[col] = html.unescape(v.group(1) if v else re.sub(r"<[^>]+>", "", body))
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)] if cells else [])
        sheets[titles.get(n) or os.path.basename(n)[:-4]] = rows
    return sheets
'''

# The numbers a text states, as values (it needs re).
NUMBERS = r'''
NUMBER = re.compile(r"(?<![A-Za-z0-9.])-\d+(?:\.\d+)*(?:[eE][+-]?\d+(?![\w.]))?|\d+(?:\.\d+)*(?:[eE][+-]?\d+(?![\w.]))?|\.\d+")  # 5.3.2 is one token: a clause, not a value
SCI_NUM = re.compile(r"(?<![A-Za-z0-9.])([-\u2212]?\d+(?:\.\d+)?)(?:[eE]([+\u2212-]?\d{1,3})|\s+[eE]([+\u2212-]\d{1,3})|\s*[x\u00d7*]\s*10\^?\s*([+\u2212-]?\d{1,3}))(?![\d.])")
FRAC_NUM = re.compile(r"(?<![\d/.])(?:(\d{1,3})[ -])?(\d{1,3})/(\d{1,3})(?![\d/])")
COMMON_DENOM = {2, 3, 4, 5, 6, 8, 10, 12, 16, 32, 64}
WORD_VALUES = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}

def plain(text):
    """The text without thousands commas: 310,000 reads 310000, while 1,2,3 stays a list."""
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)

def norm_val(x):
    try:
        v = float(f"{float(x):.12g}")
        return 0.0 if v == 0.0 else v
    except (ValueError, OverflowError):
        return None

def as_value(token):
    try:
        return norm_val(str(token).replace("\u2212", "-"))
    except ValueError:
        return None

def _is_fraction(whole, top, bottom):
    if bottom <= 0:
        return False
    if whole is not None:
        return top < bottom
    return (bottom in COMMON_DENOM and top <= 16) or (top <= 10 and top < bottom and bottom <= 1000)

def _blank_spans(text, spans):
    if not spans:
        return text
    buf, pos = [], 0
    for a, b in sorted(spans):
        if a < pos:
            continue
        buf.append(text[pos:a])
        buf.append(" ")
        pos = b
    buf.append(text[pos:])
    return "".join(buf)

def values_in(text):
    """The numbers a text states, as values: 2.850 is 2.85, -10 C is -10, 1-1/2 is 1.5, and "three" is 3."""
    text, found, spans = plain(text), set(), []
    for m in SCI_NUM.finditer(text):
        power = m.group(2) or m.group(3) or m.group(4)
        base = float(m.group(1).replace("\u2212", "-"))
        exp = int(power.replace("\u2212", "-"))
        val = norm_val(base * (10.0 ** exp)) if -300 <= exp <= 300 else None
        if val is not None:
            found.add(val)
            spans.append((m.start(), m.end()))
    text = _blank_spans(text, spans)
    # Blank out date strings (e.g. 1/2/2026 or 2026/01/02) before parsing fractions so 1/2 != 0.5.
    frac_text = re.sub(r"\b\d{1,4}/\d{1,2}/\d{1,4}\b", " ", text)
    for m in FRAC_NUM.finditer(frac_text):
        whole = int(m.group(1)) if m.group(1) else None
        top, bottom = int(m.group(2)), int(m.group(3))
        if _is_fraction(whole, top, bottom):
            val = norm_val((whole or 0) + top / bottom)
            if val is not None:
                found.add(val)
    found |= {norm_val(float(v) / 100) for v in re.findall(r"(?<![\d.])([-\u2212]?\d+(?:\.\d+)?)\s?(?:%|percent\b|per cent\b)", text.replace("\u2212", "-"))} - {None}
    found |= {as_value(t) for t in NUMBER.findall(text.replace("\u2212", "-"))} - {None}
    found |= {abs(x) for x in found}  # magnitude match across unsigned wording (e.g. suction 16 vs -16)
    return found | {float(WORD_VALUES[w]) for w in set(re.findall(r"[a-z]+", text.lower())) if w in WORD_VALUES}
'''

# Shared unit-conversion table and helper (pure Python, safe to exec in container scripts).
UNITS_CONV = r'''
_UNIT_BASE = {
    "mm": ("len", 0.001), "cm": ("len", 0.01), "m": ("len", 1.0), "km": ("len", 1000.0),
    "in": ("len", 0.0254), "ft": ("len", 0.3048), "yd": ("len", 0.9144), "mi": ("len", 1609.344),
    "mm2": ("area", 1e-6), "cm2": ("area", 1e-4), "m2": ("area", 1.0), "in2": ("area", 0.00064516), "ft2": ("area", 0.09290304),
    "ml": ("vol", 1e-6), "l": ("vol", 0.001), "m3": ("vol", 1.0), "gal": ("vol", 0.003785411784), "ft3": ("vol", 0.028316846592),
    "mg": ("mass", 1e-6), "g": ("mass", 0.001), "kg": ("mass", 1.0), "t": ("mass", 1000.0),
    "oz": ("mass", 0.028349523125), "lb": ("mass", 0.45359237), "lbs": ("mass", 0.45359237),
    "ton": ("mass", 907.18474), "tons": ("mass", 907.18474),
    "n": ("force", 1.0), "kn": ("force", 1000.0), "kip": ("force", 4448.2216152605), "kips": ("force", 4448.2216152605),
    "lbf": ("force", 4.4482216152605),
    "pa": ("press", 1.0), "kpa": ("press", 1000.0), "mpa": ("press", 1e6), "bar": ("press", 1e5),
    "psi": ("press", 6894.757293168), "ksi": ("press", 6.894757293168e6), "psf": ("press", 47.88025898),
    "plf": ("linload", 14.5939029372), "klf": ("linload", 14593.9029372), "n/m": ("linload", 1.0), "kn/m": ("linload", 1000.0),
    "pcf": ("dens", 16.01846337), "kg/m3": ("dens", 1.0),
    "m/s": ("speed", 1.0), "ft/s": ("speed", 0.3048), "fps": ("speed", 0.3048), "mph": ("speed", 0.44704),
    "w": ("power", 1.0), "kw": ("power", 1000.0), "mw": ("power", 1e6), "hp": ("power", 745.69987158227),
    "va": ("apppower", 1.0), "kva": ("apppower", 1000.0), "mva": ("apppower", 1e6),
    "v": ("volt", 1.0), "kv": ("volt", 1000.0), "mv": ("volt", 0.001),
    "a": ("curr", 1.0), "ma": ("curr", 0.001), "ka": ("curr", 1000.0),
    "deg": ("angle", 1.0), "rad": ("angle", 57.29577951308232),
    "j": ("energy", 1.0), "kj": ("energy", 1000.0), "mj": ("energy", 1e6), "wh": ("energy", 3600.0),
    "kwh": ("energy", 3.6e6), "btu": ("energy", 1055.05585262),
    "gpm": ("flow", 6.30901964e-5), "l/s": ("flow", 0.001), "l/min": ("flow", 1.0 / 60000.0),
    "m3/h": ("flow", 1.0 / 3600.0), "m3/s": ("flow", 1.0), "cfm": ("flow", 0.0004719474432),
    "s": ("time", 1.0), "sec": ("time", 1.0), "min": ("time", 60.0), "h": ("time", 3600.0),
    "hr": ("time", 3600.0), "day": ("time", 86400.0), "days": ("time", 86400.0),
    "mg/l": ("conc", 1.0), "ppm": ("conc", 1.0), "ug/l": ("conc", 0.001), "ppb": ("conc", 0.001), "g/l": ("conc", 1000.0),
}
_TEMP_UNITS = {"c", "\u00b0c", "degc", "f", "\u00b0f", "degf", "k"}
_DELTA_TEMP = re.compile(r"\b(?:rise|drop|delta|\u0394|change|diff(?:erence)?|increase|decrease|gradient|range)\b", re.I)
# the units that only their letters' case tells apart
_CASED = {"mW": ("power", 0.001), "MW": ("power", 1e6), "mV": ("volt", 0.001), "MV": ("volt", 1e6), "mA": ("curr", 0.001),
          "MA": ("curr", 1e6), "mPa": ("press", 0.001), "MPa": ("press", 1e6)}
_UNIT_BASE.update(_CASED)
_UNIT_BASE.update({"mm3": ("vol", 1e-9), "cm3": ("vol", 1e-6)})
def _norm_unit(unit):
    u = str(unit or "").strip().replace("\u00b2", "2").replace("\u00b3", "3")
    if u in _CASED:
        return u
    u = u.lower()
    return re.sub(r"^deg\s+([cfk])$", r"deg\1", u)
def _to_kelvin(val, u, delta=False):
    if u in ("c", "\u00b0c", "degc"):
        return val if delta else val + 273.15
    if u in ("f", "\u00b0f", "degf"):
        return val * 5.0 / 9.0 if delta else (val - 32.0) * 5.0 / 9.0 + 273.15
    return val
def _from_kelvin(k, u, delta=False):
    if u in ("c", "\u00b0c", "degc"):
        return k if delta else k - 273.15
    if u in ("f", "\u00b0f", "degf"):
        return k * 9.0 / 5.0 if delta else (k - 273.15) * 9.0 / 5.0 + 32.0
    return k
def _to_base(val, unit, temp_delta=False):
    u = _norm_unit(unit)
    if u in _UNIT_BASE:
        dim, mult = _UNIT_BASE[u]
        return dim, val * mult
    if u in _TEMP_UNITS:
        return "temp", _to_kelvin(val, u, delta=temp_delta)
    return None
def _unit_pair(v_val, v_unit, b_val, b_unit, temp_delta=False):
    vu, bu = _norm_unit(v_unit), _norm_unit(b_unit)
    if vu == bu:
        return v_val, b_val
    if vu in _TEMP_UNITS and bu in _TEMP_UNITS:
        return _from_kelvin(_to_kelvin(v_val, vu, delta=temp_delta), bu, delta=temp_delta), b_val
    vb, bb = _to_base(v_val, vu, temp_delta=temp_delta), _to_base(b_val, bu, temp_delta=temp_delta)
    if not vb or not bb or vb[0] != bb[0]:
        return None
    return vb[1], bb[1]
'''

# Whether a register's document cell means a file, by its title, its number and its revision (it needs os and re).
DOC_NAMES = r'''
# a file beside the one a title names: Design_Criteria_Addendum_2 is not the Design Criteria
APART = re.compile(r"(?:addend(?:um|a)|amendment|supplement|bulletin|errat(?:um|a)|correction|clarification|appendix|annex|volume)\d*")
REV_TAG = re.compile(r"\brev(?:ision)?\.?\s*([a-z0-9]+)\b")

# the number that a document goes by: SDC-02, UFC 3-301-01, M-PID-101, the section 26 05 73 of a specification
DOC_NUMBER = re.compile(r"(?<![a-z0-9])(?:([a-z]{1,6}(?:-[a-z]{1,6})?)[- ]{0,2})?(\d{2}(?: \d{2}){2}|\d+(?:[-.]\d+)*[a-z]?)(?![a-z0-9])")
CODE_PART = re.compile(r"(\d{1,2}) ?c\.?f\.?r\.? ?(?:parts? ?)?(\d+)")  # 29 CFR 1926.652 is in 29CFR1926_SubpartP
def stands_for(cell, name):
    """Whether a document cell that names no file can stand for the file of this name: by its title or by its number."""
    cell, name = (x.lower().replace("_", " ") for x in (cell, os.path.splitext(name)[0]))
    title, stem = (re.sub(r"[^a-z0-9]+", "", x) for x in (cell, name))
    if len(title) < 4 or not set(APART.findall(stem)) <= set(APART.findall(title)):
        return False
    revs = [set(REV_TAG.findall(re.sub(r"[^a-z0-9.]+", " ", x))) for x in (cell, name)]
    if all(revs) and not revs[0] & revs[1]:
        return False  # another revision of it
    if set(CODE_PART.findall(cell)) & set(CODE_PART.findall(name)):
        return True
    own = DOC_NUMBER.match(name)
    if own and len(own[0]) >= 4:
        series, digits = own.groups("")
        spec = " " in digits  # a section of a specification goes by its digits alone
        for letters, others in DOC_NUMBER.findall(cell):
            if others == digits and (letters == series or spec and not (letters and series)):
                return True
        part_of = lambda a, b: a == b or b.startswith(a) and b[len(a)] in "-."  # 3-301 and 3-301-01, not 70 and 70E
        if any(letters == series and not part_of(others, digits) and not part_of(digits, others)
               for letters, others in DOC_NUMBER.findall(cell)):
            return False  # another one of the same series
    return len(title) >= 6 and (len(os.path.commonprefix([title, stem])) >= 8 or title in stem or len(stem) >= 8 and stem in title)
'''

# The clause numbers a cell or a source line names (it needs re).
CLAUSES = r'''
CLAUSE_ID = re.compile(r"(?:[a-z]{1,2}-?)?\d{1,4}(?:[.-](?:\d{1,4}|[a-z](?![a-z0-9])))*[a-z]?(?:\([a-z0-9]{1,4}\))*(?:\.[a-z](?![a-z0-9]))?"
                       r"|(?:\([a-z0-9]{1,4}\))+", re.I)

# what stands before a number: Table 1 and Note 1 are two places of one document
MARKED = re.compile(r"\b(tab|note|fig|app|det|item)[a-z]*\.?\s*#?\s*$")

def clause_words(text):
    """{clause number of a cell: the kinds of place it is marked as, "" for none}."""
    joined = re.sub(r"(?<=[\d)])\s+(?=\([a-z0-9]{1,4}\))", "", str(text).lower())
    joined = re.sub(r"\b(?:rev(?:ision)?|change|edition|addendum|amendment)\.?\s*(?:no\.?\s*)?\d+(?![\d.]*\.\d)", " ", joined)  # which issue, not which clause
    found = {}
    for m in re.finditer(r"\b(?:app(?:endix)?|annex)\.?\s+([a-z])[,:\s-]+(\d+(?:[.-]\d+)*)", joined):
        found.setdefault(m.group(1) + "." + m.group(2).replace("-", "."), set()).add("app")
    for m in CLAUSE_ID.finditer(joined):
        mark = MARKED.search(joined[:m.start()])
        found.setdefault(re.sub(r"\((\w+)\)", r".\1", m.group(0).replace("-", ".")), set()).add(mark.group(1) if mark else "")
    return found

def _clause_match(a, b):
    if a == b:
        return True
    if "." in b and a.startswith(b + "."):  # a whole number alone names no clause: it may be a revision or an item
        return True
    if b.startswith(".") and len(b) >= 2 and a.endswith(b):
        return True
    ma = re.match(r"^[a-z]{1,2}\.(\d.*)$", a)
    mb = re.match(r"^[a-z]{1,2}\.(\d.*)$", b)
    if ma and not mb and "." in b and ma.group(1) == b or mb and not ma and "." in a and mb.group(1) == a:
        return True
    return False

def _marks_ok(ma, mb):
    if ma is None or mb is None:
        return True
    return bool(ma & mb) or "" in (ma | mb)

def same_clause(mine, theirs):
    """Whether two sets/dicts of clause numbers share a place: one number, one under the other (3.2 and 3.2.1),
    Appendix B, 1.1 and B-1.1, S-3.2 and 3.2, or a paragraph with and without its section ((a) and 1926.451(a)).
    Honors MARKED prefixes when dicts are passed (Table 1 != Note 1)."""
    md = mine if isinstance(mine, dict) else {k: None for k in mine}
    td = theirs if isinstance(theirs, dict) else {k: None for k in theirs}
    for a, ma in md.items():
        for b, mb in td.items():
            if (_clause_match(a, b) or _clause_match(b, a)) and _marks_ok(ma, mb):
                return True
    return False

# clause 1.3 of one document is not clause 1.3 of another, where a line cites a document by a short name: "IEDS 1.3"
NO_NAME = set("and app appendix article chapter clause csv docx dxf fig figure for from item note notes page par para paragraph part"
              " pdf per rev revision sec section see sheet tab table the txt with xlsx".split())
def doc_names(text):
    """(words, numbers) that a source goes by: {"ieds"} of "IEDS 1.3", {"ufc"} and {"3-550-01"} of "UFC 3-550-01 3-11.6"."""
    low = str(text or "").lower().replace("_", " ")
    numbers = re.findall(r"\b(?:\d+(?:-\d+){2,}|\d+-\d{3,}|\d\d \d\d \d\d|[a-z]{1,6}-\d+[a-z]*-\d+)\b", low)
    return set(re.findall(r"[a-z]{3,}", low)) - NO_NAME, set(numbers)
def all_names(docs):
    """The names of several documents together."""
    held = [doc_names(d) for d in docs]
    return [set().union(*(h[i] for h in held)) for i in (0, 1)]
def cites(source, doc, clauses, every):
    """Whether a source such as "IEDS 4.11; UFC 3-550-01 3-11.6" cites one of these clauses of this document.

    A part of it that names one of the documents `every` (all_names), and not this one, does not."""
    own = doc_names(doc)
    return any(same_clause(clauses, clause_words(part)) and not any(
        said & known and not said & mine for said, mine, known in zip(doc_names(part), own, every)) for part in re.split(r"\s*;\s*", str(source or "")))
'''

# Two kinds of rule bind without a figure and without a "shall": how something is placed, runs or meets what stands
# beside it ("enter perpendicular to the wall", "one deck type per zone"), and a bound that is another quantity
# ("force <= allowable", "not less than the setting"). For the rows of a register (it needs re).
WORDED = r'''
ARRANGES = re.compile(
    r"\b(?:perpendicular|parallel (?:to|with)|right angles?|square to|in line with|aligned|cent(?:re|er)ed|uninterrupted"
    r"|full[- ](?:length|height|width|depth)|continuous (?:over|across|beneath|under|through|along|from|between|around|past|to)"
    r"|(?:enter|leave|exit|start|begin|end|terminate|connect|discharge|drain|slope|open|face)(?:e?s)? (?:[\w-]+ ){0,4}?"
    r"(?:at|through|from|into|to|toward|within|outside|inside|against)"
    r"|(?:one|a single|the same|a separate|a common) (?:[\w-]+ ){1,4}(?:per|for each|for all|in each|throughout|over)"
    r"|each (?:[\w-]+ ){1,5}(?:carries|has|gets|receives|uses|takes|is served)"
    r"|all (?:[\w-]+ ){1,3}(?:framed|braced|supported|sealed|grounded|bonded|connected|served)"
    r"|avoid(?:s|ed|ing)?|away from|clear of|outside of|upstream|downstream)\b", re.I)
COMPARES = re.compile(
    r"(?:[<>]=?|[\u2264\u2265])\s*[a-z]|\b(?:not (?:to |be |to be )?(?:exceed\w*|less|more|greater|fewer|smaller|larger|lower|higher)"
    r"|no (?:less|more|greater|fewer)|at (?:least|most)|(?:checked|verified|tested) (?:against|for|to be)|resists?"
    r"|within (?:the |its |their )?(?:allowables?|limits?|capacit\w+|ratings?|tolerances?))\b", re.I)
def worded_rule(text):
    """Whether a row of a register states a rule in words alone."""
    return bool(ARRANGES.search(text) or COMPARES.search(text))
'''

# argv: the workspace, the marker file whose time the task started at, the start
# manifest, then the files the instruction names (an empty one is a fault even if never touched)
# Stores the values of simple formulas where no spreadsheet program is installed. argv: the workbook.
XLSX_VALUES = r'''
import ast, operator, re, sys, zipfile

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
FUNCS = {"SUM": sum, "MIN": min, "MAX": max, "AVERAGE": lambda v: sum(v) / len(v), "ROUND": lambda v: round(v[0], int(v[1])),
         "ABS": lambda v: abs(v[0])}
CELL = re.compile(r'<c r="([A-Z]+\d+)"([^>]*?)(?:/>|>(.*?)</c>)', re.S)


def column(letters):
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def letters(n):
    return "" if not n else letters((n - 1) // 26) + chr(65 + (n - 1) % 26)


def span(a, b):
    (c1, r1), (c2, r2) = (re.match(r"([A-Z]+)(\d+)", x).groups() for x in (a, b))
    return [letters(c) + str(r) for r in range(int(r1), int(r2) + 1) for c in range(column(c1), column(c2) + 1)]


def fill(xml):
    cells = {m[1]: (m[2], m[3] or "") for m in CELL.finditer(xml)}
    seen, failed = {}, set()

    def value(name, depth=0):
        if name in seen:
            return seen[name]
        attrs, body = cells.get(name, ("", ""))
        formula = re.search(r"<f>([^<]*)</f>", body)
        if formula:
            if depth > 60:
                raise ValueError("circular")
            out = work(formula[1], depth + 1)
        elif "<f" in body or re.search(r't="(?:s|str|inlineStr)"', attrs):
            raise ValueError("not a number")
        else:
            stored = re.search(r"<v>([^<]*)</v>", body)
            out = float(stored[1]) if stored else 0.0
        seen[name] = out
        return out

    def work(formula, depth):
        text = formula.replace("$", "").replace("^", "**")
        text = re.sub(r"\b([A-Z]+\d+):([A-Z]+\d+)\b", lambda m: "[" + ",".join(span(m[1], m[2])) + "]", text)

        def walk(node):
            if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
                return node.value
            if isinstance(node, ast.Name) and re.fullmatch(r"[A-Z]+\d+", node.id):
                return value(node.id, depth)
            if isinstance(node, (ast.BinOp, ast.UnaryOp)) and type(node.op) in OPS:
                return OPS[type(node.op)](*(walk(x) for x in ((node.left, node.right) if isinstance(node, ast.BinOp) else (node.operand,))))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS:
                args = []
                for a in node.args:
                    args += [walk(x) for x in a.elts] if isinstance(a, ast.List) else [walk(a)]
                return FUNCS[node.func.id](args)
            raise ValueError("unsupported")

        return walk(ast.parse(text, mode="eval").body)

    def stored(m):
        name, attrs, body = m[1], m[2], m[3] or ""
        formula = re.search(r"<f>[^<]*</f>", body)
        if not formula:
            if "<f" in body:
                failed.add(name)
            return m[0]
        try:
            out = value(name)
        except Exception:
            failed.add(name)
            return m[0]
        out = int(out) if out == int(out) else out
        return f'<c r="{name}"{re.sub(chr(32) + "t=" + chr(34) + "[a-zA-Z]+" + chr(34), "", attrs)}>{formula[0]}<v>{out}</v></c>'

    return CELL.sub(stored, xml), failed


path = sys.argv[1]
with zipfile.ZipFile(path) as z:
    parts = {n: z.read(n) for n in z.namelist()}
left = []
for n in list(parts):
    if re.match(r"xl/worksheets/[^/]+\.xml$", n):
        xml, failed = fill(parts[n].decode("utf-8"))
        parts[n] = xml.encode("utf-8")
        left += sorted(failed)
parts.pop("xl/calcChain.xml", None)
book = parts.get("xl/workbook.xml")
if book and b"fullCalcOnLoad" not in book:  # a workbook has one calcPr, at its place in the order of the parts
    if re.search(rb"<calcPr\b", book):
        book = re.sub(rb"<calcPr\b", b'<calcPr fullCalcOnLoad="1"', book, count=1)
    else:
        later = re.search(rb"<(?:oleSize|customWorkbookViews|pivotCaches|smartTagPr|smartTagTypes|webPublishing"
                          rb"|fileRecoveryPr|webPublishObjects|extLst)\b|</workbook>", book)
        if later:
            book = book[:later.start()] + b'<calcPr fullCalcOnLoad="1"/>' + book[later.start():]
    parts["xl/workbook.xml"] = book
with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
    for n, data in parts.items():
        if n == "[Content_Types].xml":
            data = re.sub(rb'<Override[^>]*calcChain[^>]*/>', b"", data)
        if n == "xl/_rels/workbook.xml.rels":
            data = re.sub(rb'<Relationship[^>]*calcChain[^>]*/>', b"", data)
        z.writestr(n, data)
print("stored; cells left without a value: " + (", ".join(left[:20]) or "none"))
'''

SCRIPT = r'''
import csv, hashlib, html, io, json, math, os, re, sys, zipfile
# Reserve stdout for the machine report. Optional libraries sometimes print
# import-time notices (PyMuPDF's old fitz alias did so in real runs).
REPORT_STDOUT, sys.stdout = sys.stdout, sys.stderr


def values_tool():
    path = "/tmp/ple_work/xlsx_values.py"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(XLSX_VALUES)
    except OSError:
        pass
    return path

REGISTER_AUDIT = os.environ.get("REGISTER_AUDIT", "1") != "0"
# the register limits the task publishes: rows read, clauses and numbers in one row
REG_RULES = json.loads(os.environ.get("CHECK_REGISTER") or "{}")
# what one run looks at; the rest is reported UNKNOWN (set by command())
MAX_FILES = int(os.environ.get("CHECK_MAX_FILES", "100"))
MAX_BYTES = int(os.environ.get("CHECK_MAX_MB", "50")) * 1_000_000
MAX_MEMBERS = int(os.environ.get("CHECK_MAX_MEMBERS", "200"))
EXPORT_FILE_BYTES = int(os.environ.get("ARTIFACT_MAX_FILE_BYTES", str(95 << 20)))
EXPORT_TASK_BYTES = int(os.environ.get("ARTIFACT_MAX_TASK_BYTES", str(256 << 20)))
root, mark, manifest_path, named = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
since = os.path.getmtime(mark)
# the content checks (zip members, more placeholder forms, repeated rows, near-empty reports)
CONTENT = os.environ.get("CHECK_CONTENT") == "1"
# what each zip the task asks for is to hold, by its absolute path
SPEC = {os.path.normpath(os.path.join(root, s["zip"])): s for s in json.loads(os.environ.get("CHECK_SPEC") or "[]")}
WORKBOOKS = json.loads(os.environ.get("CHECK_WORKBOOKS") or "{}")
# the task folder: paths in the report are shown relative to it, as the task writes them
TASK_ROOT = os.environ.get("CHECK_TASK_ROOT") or root
notes = []  # "CHECK: ..." lines: worth a look, not faults
FORMULAS = os.environ.get("CHECK_FORMULAS", "")  # "wanted" or "accepted" (formula_rule)
# the items the task asks one row each for ("one row per circuit"), and the output tables
ENTITIES = json.loads(os.environ.get("CHECK_ENTITIES") or "[]") if CONTENT else []
TABLES = []

def rel(path):
    r = os.path.relpath(path, TASK_ROOT)
    return path if r == ".." or r.startswith("../") else r
try:
    start = json.load(open(manifest_path))
except (OSError, ValueError):
    start = None
start_files = start["files"] if start else {}

def listed_name(path):
    # the name the start listing gives this path: it lists from the working folder, which may lie above the task folder
    return os.path.relpath(path, (start or {}).get("base") or root)

def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

''' + MOVED_IN + r'''
def moved_in(path):
    return came_after_the_start(path, (start or {}).get("base") or root, start)

PLACEHOLDER = re.compile(
    r"\bTODO\b|\bTBD\b|\bTBA\b|\bto be (?:determined|advised|completed)\b|\bFIXME\b|lorem ipsum|\bX{3,}\b(?!-?\d)|\[(?:insert|add|your|name|date|tbd)\b[^\]\n]{0,40}\]"
    r"|<(?:insert|your|name|date|value|placeholder)[^<>\n]{0,40}>", re.I)
# a template's fill-in blank, "[_____]", still in place: a document with one is not ready to issue
BLANK = re.compile(r"\[[ \t]*_{3,}[ \t]*\]")
# the word in capitals (not a DXF class name such as AcDbPlaceHolder), and words that say the data is not real
PLACEHOLDER_CAPS = re.compile(r"(?<![A-Za-z])PLACEHOLDER(?![A-Za-z])")
PLACEHOLDER_MORE = re.compile(
    r"\[\s*placeholder[^\]\n]{0,40}\]"
    r"|\b(?:placeholder|dummy|fake|made[- ]up|fictitious)\s+(?:data|values?|rows?|numbers?|entries|content|text|figures?)\b"
    r"|\b(?:narrative|section|summary|value|table|column|chart|text|entry|content|data|draft|field|row|item)\s+placeholder\b"
    r"|<fill[ -]?in>|\[(?:to be filled|insert [^\]\n]{1,40})\]|\bto be filled(?: in)?\b|\bfill in (?:later|here)\b|\bexample only\b",
    re.I,
)
# a parenthesis standing where a value belongs: "(computed)", "(value from ...)", "(from survey)", "(see ...)"
DEFER = (r"\((?:value|values|computed|calculated|calc\.?|derived|list|tbc|tbd|unknown"
         r"|(?:value |values )?from\b[^()\n]{0,60}|see\b[^()\n]{0,50}|to be [a-z]+(?: [a-z]+)?"
         r"|insert\b[^()\n]{0,40}|fill\b[^()\n]{0,40}|enter\b[^()\n]{0,40}|placeholder\b[^()\n]{0,30})\)")
# where a value stands: a whole table cell, a whole line (a cell of a sheet or a paragraph), or after ":" or "="
SLOT = re.compile(r"(?:^|\|)[ \t]*(" + DEFER + r")[ \t]*(?=\||$)|^[ \t]*(?:[-*+][ \t]+)?(" + DEFER + r")[ \t]*$"
                  r"|[:=][ \t]*(" + DEFER + r")[ \t]*$", re.I | re.M)
WHOLE = re.compile(r"^[ \t]*(TBC|to be confirmed|nan|-?inf|\?{2,})[ \t]*$", re.I | re.M)
CELL_DEFER = re.compile(DEFER + r"|TBC|to be confirmed|nan|-?inf|\?{2,}", re.I)
UNRESOLVED = re.compile(r"\bUNRESOLVED(?:\([^)\n]{0,80}\)?)?(?![A-Za-z])")
UNRESOLVED_PROSE = re.compile(r"\b(?:remains?|is|are|was|were|still|marked|flagged|reported|conflict\w*|discrepanc\w*|issue\w*|item\w*)\s+$", re.I)
TBD_PROSE = re.compile(r"^\s+(?:by|pending|upon|per)\s+(?:the\s+)?(?:owner|client|gc|general\s+contractor|contractor|architect|ahj|utility|city|county|agency|others|vendor|manufacturer|supplier|rfi|geotech|surveyor|engineer\s+of\s+record)\b", re.I)
LEGIT_REF = re.compile(
    r"^\((?:see|from)\s+(?:(?:section|sec\.?|clause|article|table|tab\.?|fig(?:ure)?\.?|appendix|app\.?|annex|"
    r"drawing|dwg\.?|sheet|sht\.?|note|item|part|chapter|page|pg\.?|boring\s+log|log|record|report|"
    r"spec(?:ification)?|exhibit|attachment|enclosure|detail|det\.?)\b[^()]*\d[^()]*|[A-Z]{1,4}-\d[\w.-]*)\)$", re.I)
CELL = re.compile(r"<(?:[\w.-]+:)?c\b([^>]*?)(?<!/)>(.*?)</(?:[\w.-]+:)?c>", re.S)
TEXT = {".txt", ".md", ".csv", ".json", ".html", ".yaml", ".yml"}
OFFICE = {".docx": "word/document.xml", ".docm": "word/document.xml", ".xlsx": "xl/workbook.xml",
          ".xlsm": "xl/workbook.xml", ".pptx": "ppt/presentation.xml", ".pptm": "ppt/presentation.xml"}
problems = []

def report(path, what):
    problems.append(f"{rel(path)}: {what}")

def note(path, what):
    notes.append(f"CHECK: {rel(path)}: {what}")

def check_text(name, path, text):
    found = set()
    for m in PLACEHOLDER.finditer(text):
        tok = m.group(0)
        if re.match(r"^(?:TBD|TBA|to be (?:determined|advised|completed))$", tok, re.I) and TBD_PROSE.match(text[m.end():m.end() + 60]):
            continue
        if (re.match(r"^(?:TBD|TBA|to be (?:determined|advised|completed))$", tok, re.I)
                and os.path.splitext(path)[1].lower() in (".txt", ".md", ".docx", ".docm", ".html", ".pdf")
                and not re.search(r"(?:[|:=][ \t*]*|(?:^|\n)[ \t*-]*)$", text[max(0, m.start() - 8):m.start()])):
            note(path, f"{name}says '{tok}' in a sentence: state the value if a source gives it, else keep it as an open point")
            continue
        found.add(tok)
    if CONTENT:
        found |= {m.group(0) for m in PLACEHOLDER_CAPS.finditer(text)} | {m.group(0) for m in PLACEHOLDER_MORE.finditer(text)}
    found = sorted(found)
    if found:
        report(path, f"{name}leftover placeholder text: {', '.join(found[:5])}")
    blanks = BLANK.findall(text)
    if blanks:
        report(path, f"{name}{len(blanks)} unfilled template blank(s) such as {blanks[0]} (placeholder fields):"
               " fill each with the project value, or remove the option it belongs to")
    if CONTENT:
        slots = sorted({s for s in ({next(g for g in m.groups() if g) for m in SLOT.finditer(text)}
                       | {m.group(1) for m in WHOLE.finditer(text)}) if not LEGIT_REF.match(s.strip())})
        if slots:
            report(path, f"{name}placeholder values where a value belongs: {', '.join(slots[:6])}")
        marks = []
        for m in UNRESOLVED.finditer(text):
            tok = m.group(0)
            if "(" not in tok and UNRESOLVED_PROSE.search(text[max(0, m.start() - 32):m.start()]):
                continue
            marks.append(tok)
        if marks:
            report(path, f"{name}{len(marks)} UNRESOLVED marker(s) still in place (placeholder values to replace"
                   f" with derived values or stated assumptions): {', '.join(sorted(set(marks))[:5])}")
        if len(re.findall(r"(?m)^\[page \d+\]\s*$", text)) >= 2:
            report(path, f"{name}contains verbatim '[page N]' PDF extraction markers instead of authored content")

def repeated_rows(path, label, rows, where=""):
    """A table whose rows repeat one another: each item's values were probably not computed."""
    rows = [[str(c).strip() for c in r] for r in rows if any(str(c).strip() for c in r)]
    if len(rows) < 6:
        return
    head, data = rows[0], rows[1:]
    width = max(len(r) for r in data)
    cols = [[r[i] if i < len(r) else "" for r in data] for i in range(width)]
    filled = [i for i, c in enumerate(cols) if any(c)]
    ids = [i for i in filled if len(set(cols[i])) == len(data)]
    rest = [i for i in filled if i not in ids]
    if ids and len(rest) >= 2 and all(len(set(cols[i])) == 1 for i in rest):
        names = ", ".join(head[i] if i < len(head) and head[i] else f"column {i + 1}" for i in ids[:2])
        note(path, f"{label}{where}all {len(data)} data rows hold the same values in every column except {names};"
             " confirm that each row's values were worked out for its own item")
        return
    repeats = len(data) - len({tuple(r) for r in data})
    if repeats >= 3 and repeats * 3 >= len(data):
        note(path, f"{label}{where}{repeats} of {len(data)} data rows repeat another row exactly")

''' + XLSX_ROWS + r'''
def pdf_text(data):
    """The text of a PDF and its page count, or (None, 0) when it cannot be read here."""
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        with fitz.open(stream=data, filetype="pdf") as doc:
            return "".join(p.get_text() for p in doc), len(doc)
    except ImportError:
        pass
    except Exception:
        return None, 0
    import subprocess, tempfile, zlib
    pages = len(re.findall(rb"/Type\s*/Page(?![s\w])", data)) or 1
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf") as t:
            t.write(data); t.flush()
            out = subprocess.run(["pdftotext", t.name, "-"], capture_output=True, timeout=60)
            if out.returncode == 0:
                return out.stdout.decode("utf-8", "replace"), pages
    except Exception:
        pass
    # the strings that the content streams' text operators show
    shown, any_stream = [], False
    import base64
    for m in re.finditer(rb"stream\r?\n(.*?)\s*endstream", data, re.S):
        chunk, head = m.group(1), data[max(0, m.start() - 300):m.start()]
        try:
            if b"/ASCII85Decode" in head:
                chunk = chunk.strip()
                chunk = chunk[2:] if chunk.startswith(b"<~") else chunk
                chunk = base64.a85decode(chunk[:-2] if chunk.endswith(b"~>") else chunk)
            if b"/FlateDecode" in head:
                chunk = zlib.decompress(chunk)
        except Exception:
            continue
        any_stream = True
        for op in re.findall(rb"(\[.*?\]|\((?:[^()\\]|\\.)*\)|<[0-9A-Fa-f\s]+>)\s*(?:Tj|TJ|'|\")", chunk, re.S):
            for literal in re.findall(rb"\((?:[^()\\]|\\.)*\)", op):
                shown.append(literal[1:-1].decode("latin-1", "replace"))
            for hexa in re.findall(rb"<([0-9A-Fa-f\s]+)>", op):
                shown.append("\u25a1" * max(1, len(re.sub(rb"\s", b"", hexa)) // 4))
    return ("".join(shown) if any_stream else None), pages

DRAWING_PDF = re.compile(r"(?:^|[_ -])(?:plan|drawing|dwg|sheet|cover|map|plot|fig|diagram|layout|elevation|section|detail|schematic|one[-_ ]?line)(?:[_ .-]|$)", re.I)

def short_report(path, label, text, pages, kind):
    """A report or calculation document with almost no text in it."""
    chars = len(re.sub(r"\s+", "", text or ""))
    base = os.path.basename(label.split(" inside it")[0] if label else path)
    is_drawing = kind == "PDF" and pages <= 2 and bool(DRAWING_PDF.search(base))
    if text is not None and chars < 300:
        msg = (f"{label}the {kind} is nearly empty: only about {chars} characters of text"
               + (f" on {pages} page(s)" if pages else "")
               + ("; verify that graphics/title block rendered as intended" if is_drawing else "; write its full content"))
        (note if is_drawing else report)(path, msg)
    elif text is not None and chars < 1500:
        note(path, f"{label}the {kind} holds only about {chars} characters of text"
             + (f" on {pages} page(s)" if pages else "")
             + "; if it is a report or a calculation package, it needs its full content")

def check_ifc(path, text, label):
    head = text[:2000]
    if not text.lstrip().startswith("ISO-10303-21;"):
        report(path, label + "not an IFC (STEP) file: it does not start with ISO-10303-21;")
        return
    if "FILE_SCHEMA" not in head or "ENDSEC;" not in text:
        report(path, label + "the IFC header is incomplete (FILE_SCHEMA or ENDSEC missing)")
    if "END-ISO-10303-21;" not in text[-500:]:
        report(path, label + "the IFC file is cut off: it does not end with END-ISO-10303-21;")
    up = text.upper()
    ifc43 = bool(re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'IFC4X3", up))
    missing = [n for n in ("IFCPROJECT", "IFCSITE") if n + "(" not in up]
    if ifc43:
        if not any(n + "(" in up for n in ("IFCBUILDING", "IFCFACILITY", "IFCBRIDGE", "IFCROAD", "IFCRAILWAY", "IFCMARINEFACILITY")):
            note(path, label + "no IFCBUILDING/IFCFACILITY spatial container entity (may be omitted in component models)")
    elif "IFCBUILDING(" not in up:
        note(path, label + "no IFCBUILDING entity (may be omitted in non-building spatial models)")
    if missing:
        report(path, label + "no " + ", ".join(missing) + " entity")
    if "IFCSIUNIT(" not in up and "IFCCONVERSIONBASEDUNIT(" not in up:
        report(path, label + "no units are declared (IFCUNITASSIGNMENT / IFCSIUNIT)")
    if len(re.findall(r"^#\d+\s*=", text, re.M)) < 10:
        report(path, label + "the IFC file has almost no entities")
    if "FILE_SCHEMA" in head and not re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'IFC\w+'", up):
        note(path, label + "IFC FILE_SCHEMA version could not be identified")
    if "IFCPROPERTYSET(" not in up and "PSET_" not in up:
        note(path, label + "no IFC property sets (Pset_*) were found in the model")
    try:
        import ifcopenshell, tempfile
        with tempfile.NamedTemporaryFile(suffix=".ifc") as t:
            t.write(text.encode("utf-8", "replace")); t.flush()
            ifcopenshell.open(t.name)
    except ImportError:
        pass
    except Exception as exc:
        report(path, label + f"ifcopenshell cannot open it: {str(exc)[:120]}")

def check_dxf(path, data, label):
    if data.startswith(b"AutoCAD Binary DXF"):
        return
    text = data.decode("utf-8", "replace")
    lines = [l.strip() for l in text.splitlines()]
    while lines and lines[-1] == "":
        lines.pop()
    pairs = list(zip(lines[0::2], lines[1::2]))
    if not any(c == "0" and v == "SECTION" for c, v in pairs) or not pairs or pairs[-1] != ("0", "EOF"):
        report(path, label + "not a complete DXF file (no SECTION, or it does not end with EOF)")
        return
    insunits = [pairs[i + 1][1] for i, (c, v) in enumerate(pairs) if c == "9" and v == "$INSUNITS" and i + 1 < len(pairs)]
    if not insunits:
        note(path, label + "no $INSUNITS in the DXF header; confirm drawing units are defined clearly")
    elif insunits[0] in ("0", ""):
        note(path, label + "$INSUNITS is 0 (unitless); confirm drawing units are defined clearly")
    section, entities = None, 0
    for i, (c, v) in enumerate(pairs):
        if c == "0" and v == "SECTION" and i + 1 < len(pairs):
            section = pairs[i + 1][1]
        elif c == "0" and v == "ENDSEC":
            section = None
        elif c == "0" and section == "ENTITIES":
            entities += 1
    if not entities:
        report(path, label + "the DXF modelspace is empty (no entities)")
    if CONTENT:
        texts, kind, section = [], "", None
        for c, v in pairs:
            if c == "0":
                kind = v
                if v == "ENDSEC":
                    section = None
            elif c == "2" and kind == "SECTION":
                section = v
            elif c == "1" and section == "ENTITIES" and kind in ("TEXT", "MTEXT", "ATTRIB"):
                words = re.sub(r"\\P|\{|\}|\\[A-Za-z][^;]*;", " ", v).split()
                if len(words) >= 3:
                    texts.append(words)
        groups = {}
        for words in texts:
            groups.setdefault(" ".join(words[1:]), []).append(words[0])
        rest, firsts = max(groups.items(), key=lambda kv: len(kv[1]), default=("", []))
        if len(firsts) >= 5 and len(firsts) * 2 >= len(texts) and len(set(firsts)) == len(firsts):
            note(path, label + f"{len(firsts)} text rows on the drawing differ only in their first word"
                 f" ({', '.join(firsts[:3])}, ...: '{rest[:60]}'); confirm that each item's values were worked out for it")
    try:
        import ezdxf, tempfile
        with tempfile.NamedTemporaryFile(suffix=".dxf") as t:
            t.write(data); t.flush()
            doc = ezdxf.readfile(t.name)
            errors = doc.audit().errors
            if errors:
                report(path, label + f"ezdxf audit found {len(errors)} error(s): {str(errors[0].message)[:100]}")
    except ImportError:
        pass
    except Exception as exc:
        report(path, label + f"ezdxf cannot read it: {str(exc)[:120]}")

def check_py(path, data, label):
    import ast
    try:
        tree = ast.parse(data.decode("utf-8", "replace"))
        compile(tree, path, "exec")
    except (SyntaxError, ValueError) as exc:
        report(path, label + f"does not compile: {exc}")
        return
    def inert(body):
        for s in body:
            if isinstance(s, ast.Pass):
                continue
            if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
                continue
            if isinstance(s, ast.Raise) and "NotImplementedError" in ast.dump(s):
                continue
            return False
        return True
    def is_abstract_stub(node):
        for dec in node.decorator_list:
            if (isinstance(dec, ast.Name) and dec.id == "abstractmethod") or (isinstance(dec, ast.Attribute) and dec.attr == "abstractmethod"):
                return True
        return False
    proto_methods = set()
    for cls in ast.walk(tree):
        if isinstance(cls, ast.ClassDef):
            bases = {getattr(b, "attr", None) or getattr(b, "id", None) or getattr(getattr(b, "value", None), "attr", None)
                     or getattr(getattr(b, "value", None), "id", "") for b in cls.bases}
            if any(b.endswith(("Protocol", "ABC", "ABCMeta")) for b in bases):
                for s in cls.body:
                    if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        proto_methods.add(id(s))
    real = [s for s in tree.body if not isinstance(s, (ast.Import, ast.ImportFrom))
            and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    if not real:
        report(path, label + "has no code, only imports or comments (a stub)")
        return
    stubs = [n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
             and inert(n.body) and not is_abstract_stub(n) and id(n) not in proto_methods]
    if stubs:
        note(path, label + f"function(s) with no body (pass, ... or NotImplementedError): {', '.join(stubs[:5])}")

def check_csv(path, text, label):
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error as exc:
        report(path, label + f"unreadable CSV: {exc}")
        return
    rows = [r for r in rows if r]
    if not rows:
        report(path, label + "the CSV is empty")
        return
    if len(rows) == 1 and not any(re.search(r"\d", cell) for cell in rows[0]):
        report(path, label + "the CSV has a header row and no data rows")
        return
    widths = {len(r) for r in rows}
    if len(widths) > 1:
        bad = next(i + 1 for i, r in enumerate(rows) if len(r) != len(rows[0]))
        report(path, label + f"CSV rows have different numbers of columns (first at line {bad})")
    if CONTENT:
        cells = sorted({c.strip() for r in rows[1:] for c in r if CELL_DEFER.fullmatch(c.strip()) and not LEGIT_REF.match(c.strip())})
        if cells:
            report(path, label + f"placeholder values where a value belongs: {', '.join(cells[:6])}")
        repeated_rows(path, label, rows)

def check_workbook_schema(path, name, sheets, label):
    """Only requirements stated explicitly in the task's workbook schema."""
    schema = WORKBOOKS.get(os.path.basename(name or path).lower())
    if not schema:
        return
    norm = lambda value: re.sub(r"[\s_-]+", "", str(value).strip().lower())
    actual = {norm(sheet): (sheet, rows) for sheet, rows in sheets.items()}
    for sheet, rule in schema.items():
        if norm(sheet) not in actual:
            report(path, label + f"required sheet {sheet} is missing (the task names it)")
            continue
        title, rows = actual[norm(sheet)]
        want_norm = [norm(col) for col in rule["columns"]]
        hdr_idx, best_hits = 0, -1
        for i, r in enumerate(rows[:5]):
            hset = {norm(c) for c in r if str(c).strip()}
            hits = sum(1 for w in want_norm if w in hset)
            if hits > best_hits:
                best_hits, hdr_idx = hits, i
        header = rows[hdr_idx] if rows else []
        missing = [col for col in rule["columns"] if norm(col) not in {norm(c) for c in header}]
        if missing:
            report(path, label + f"sheet {title}: row {hdr_idx + 1} is missing required columns: " + ", ".join(missing[:12]))
        if rule.get("data") and not any(any(str(c).strip() for c in row) for row in rows[hdr_idx + 1:]):
            report(path, label + f"sheet {title} has a header row and no data rows; the task requires records")

def check_zip_layout(path, z, members):
    names = [i.filename for i in members]
    if len(set(names)) != len(names):
        report(path, "the zip has duplicate member names")
    unsafe = [n for n in names if n.startswith(("/", "\\")) or re.match(r"^[a-z]:", n, re.I)
              or ".." in n.replace("\\", "/").split("/")]
    if unsafe:
        report(path, f"the zip has unsafe member paths: {', '.join(unsafe[:3])}")
    junk = [n for n in names if n.startswith("__MACOSX/") or os.path.basename(n) in {".DS_Store", "Thumbs.db"}]
    if junk:
        report(path, f"the zip contains stray system files: {', '.join(junk[:3])}")
    links = [i.filename for i in members if (i.external_attr >> 16) & 0o170000 == 0o120000]
    if links:
        report(path, f"the zip contains symbolic links: {', '.join(links[:3])}")
    recursive = [n for n in names if os.path.basename(n) == os.path.basename(path)]
    if recursive:
        report(path, "the zip contains a copy of its own output name: " + ", ".join(recursive[:3])
               + "; build from an explicit member list that excludes the destination and temporary archive")
    office = next((kind for kind, member in OFFICE.items() if member in names), "")
    if "[Content_Types].xml" in names and office:
        report(path, f"this is a {office} package renamed to .zip, not a deliverable archive;"
               " put the workbook/document itself inside the submission zip")

# the place in a member's name that each item fills: pier_N.csv, pier_X.csv, sheet_#.pdf, <tag>.json
PER_ITEM = re.compile(r"(?<=[_-])(?:ID|NUM|NAME|TAG|SITE|PLANT|UNIT|YYYY|MM|DD|[A-Z]|N+|n|#+|i|x|\w*ID)(?=[._/-]|$)|<[^<>]*>|\{[^{}]*\}|\[[^\]]*\]|[*?]+")

def item_match(member, names):
    """Whether one of `names` fills the places of a per-item member."""
    shape = ".+".join(re.escape(part.lower()) for part in PER_ITEM.split(member))
    return any(re.fullmatch("(?:.*/)?" + shape, n) for n in names)

def is_pattern_member(member):
    return (any(ch in member for ch in "*?<>[]{}")
            or bool(PER_ITEM.search(member)))

def check_zip_spec(path, entries, spec):
    """The members the task lists for this zip: missing, at a different place inside it, or extra."""
    files = [n for n in entries if not n.endswith("/")]
    if spec.get("max_files") is not None and len(files) > spec["max_files"]:
        report(path, f"the task permits at most {spec['max_files']} files in this zip; it holds {len(files)}")
    if spec.get("max_bytes") is not None and os.path.getsize(path) > spec["max_bytes"]:
        report(path, f"the task permits at most {spec['max_bytes']:,} bytes for this zip;"
               f" it is {os.path.getsize(path):,} bytes")
    low = {n.lower(): n for n in files}
    missing, nested = [], []
    for member in spec["members"]:
        m = member.lower()
        if m.endswith("/"):
            if any(n.lower().startswith(m) for n in files):
                continue
            inner = [n for n in files if "/" + m in "/" + n.lower()]
        else:
            if m in low or (spec.get("per_item") and is_pattern_member(member) and item_match(member, low)):
                continue
            inner = [n for n in files if n.lower().endswith("/" + m)]
        (nested if inner else missing).append((member, inner[0] if inner else ""))
    listed = ", ".join(spec["members"][:8])
    missing = [m for m in missing if not (m[0] in spec.get("later", ()) and listed_name(os.path.join(TASK_ROOT, m[0])) in start_files)]
    if missing:
        what = (f"the task lists {len(spec['members'])} files for this zip ({listed}); missing from it: "
                + ", ".join(m for m, _ in missing))
        if spec.get("sure"):
            report(path, what)
        else:
            note(path, what + " (the task's wording leaves room: check whether each is required)")
    if nested:
        what = ("; ".join(f"{m} is at {n} inside the zip" for m, n in nested[:5])
                + ", so it is missing at the zip root" + (" where the task wants it" if spec.get("root") else "")
                + ": build the zip from inside the folder that holds the files (zip -j, or arcname=the file name)")
        if spec.get("root") or spec.get("sure"):
            report(path, what)
        else:
            note(path, what)
    if spec.get("root") and spec.get("per_item") and files and all("/" in n for n in files):
        tops = {n.split("/", 1)[0] for n in files}
        if len(tops) == 1:
            report(path, f"every file is inside folder {tops.pop()}/ in the zip, so they are missing at the zip root where the task wants them")
    if spec.get("exact") and spec.get("count") and not spec.get("per_item"):
        listed_low = {m.lower() for m in spec["members"]}
        folders = [m.lower() for m in spec["members"] if m.endswith("/")]
        extra = [n for n in files if n.lower() not in listed_low and not any(n.lower().startswith(f) for f in folders)
                 and not any(n.lower().endswith("/" + x) for x in listed_low)]
        if extra:
            report(path, f"the task says this zip holds exactly {spec['count']} files; it also holds: {', '.join(extra[:6])}")

def check_zip_nesting(path, entries):
    """With no list from the task: every file in one folder named like the output folder or the zip."""
    files = [n for n in entries if not n.endswith("/")]
    tops = {n.split("/", 1)[0] for n in files if "/" in n}
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    if files and all("/" in n for n in files) and len(tops) == 1 and next(iter(tops)).lower() in {"output", "outputs", stem}:
        note(path, f"every file in the zip is inside folder {next(iter(tops))}/; if the task wants them at the"
             " zip root, build it from inside that folder")

def check_safely(path, data, name=""):
    try:
        check(path, data, name)
    except Exception as exc:
        report(path, (os.path.basename(name) + " inside it: " if name else "") + f"could not be inspected: {str(exc)[:100]}")

TEXT_COPIES = "/tmp/ple_work/text"
# A superseded, cancelled or archived file is known by its own path (OLD_NAME in intake.py). The words
# inside a document are no guide: a current transmittal lists what it supersedes, a revision record says
# "superseded by Rev 2", and a study says the value it replaces is superseded.
OLD_PATH = re.compile(''' + repr(OLD_NAME) + r''', re.I)
# a register's document cell that says more than which document governs (note: "supersedes Rev 2" is current)
OLD_WORDS = re.compile(r"\b(?:supersed(?:ed|ing)|cancell?ed|withdrawn|obsolete|archived?)\b", re.I)
_by_name, _texts = None, {}

def workspace_files():
    global _by_name
    if _by_name is None:
        _by_name = {}
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}]
            for f in files:
                _by_name.setdefault(f.lower(), []).append(os.path.join(folder, f))
    return _by_name

def doc_text(path):
    if path not in _texts:
        copy = os.path.join(TEXT_COPIES, os.path.relpath(path, TASK_ROOT) + ".txt")
        try:
            _texts[path] = open(copy, encoding="utf-8", errors="replace").read()
        except OSError:
            _texts[path] = None
    return _texts[path]

def whole_number(n, text):
    return bool(re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\.?\d)", text))

''' + NUMBERS + r'''
_searchable = {}

SUMMARY_HEAD = re.compile(r"^(?:(?:IFC model|DXF drawing) summary\n|DXF drawing, units |IFC model with )")
CUT_TAIL = re.compile(r"\[TRUNCATED|\[cut here:", re.I)

def searchable(path):
    """(text, values) of a document, or None when a clause or value missing from its text copy
    proves nothing: a model's or drawing's summary, a scan, or a copy that was cut."""
    if path not in _searchable:
        text = doc_text(path) or ""
        pages = len(re.findall(r"\[page \d+\]", text))
        partial = (not text.strip() or bool(SUMMARY_HEAD.match(text))
                   or bool(CUT_TAIL.search(text[-400:]))
                   or pages and len(re.sub(r"\[page \d+\]|\s", "", text)) < 40 * pages)
        low = "" if partial else re.sub(r"\s+", " ", text.lower())
        _searchable[path] = (low, values_in(low)) if low else None
    return _searchable[path]

FILE_NAME = re.compile(r"[\w][\w .-]*\.(?:pdf|docx?|xlsx?|pptx?|txt|md|csv|json|xml|eml|ifc|dxf)\b", re.I)
DATA_FILE = (".csv", ".tsv", ".xlsx", ".xlsm", ".json", ".yaml", ".yml")  # no numbered clauses to look for

def cited_files(cell):
    """The file names in a document cell: the workspace's own wherever they stand in it (alone,
    in a path, in brackets after a title), then any other text that looks like a file name."""
    low, spans = cell.lower(), []
    for base in sorted((b for b in workspace_files() if b in low), key=len, reverse=True):
        for m in re.finditer(r"(?<![\w.-])" + re.escape(base) + r"(?!\w)", low):
            if not any(a < m.end() and m.start() < b for a, b, _ in spans):
                spans.append((m.start(), m.end(), base))
    rest = low
    for a, b, _ in spans:
        rest = rest[:a] + "|" * (b - a) + rest[b:]
    known = list(dict.fromkeys(base for _, _, base in sorted(spans)))
    return known, [cell[m.start():m.end()].strip() for m in FILE_NAME.finditer(rest)]

# words that state a requirement: a guide to which uncited documents to open first
REQUIRES = re.compile(r"\b(?:shall|must|minimum|maximum|at least|at most|not (?:less|more|exceed)|required|allowable|limit)\b", re.I)

''' + DOC_NAMES + r'''
def uncited_documents(cells):
    """The current input documents that no document cell cites: [(requirement words, path)], most first."""
    cited, titles = set(), set()
    for cell in dict.fromkeys(cells):
        known, _ = cited_files(cell)
        cited.update(known)
        if not known:
            titles.add(cell)  # cited by its title or its number alone
    found = []
    for folder, _, files in os.walk(TEXT_COPIES):
        for f in files:
            if not f.endswith(".txt"):
                continue
            path = os.path.relpath(os.path.join(folder, f), TEXT_COPIES)[:-4]
            base = os.path.basename(path)
            if (base.lower() in cited or OLD_PATH.search(path) or re.match(r"(?:task|readme|instructions?)\b", base, re.I)
                    or path.split("/")[0].lower() in {"output", "outputs", "submission", "templates", "template"}
                    or not os.path.isfile(os.path.join(TASK_ROOT, path))):
                continue
            if any(stands_for(t, base) for t in titles):
                continue
            with open(os.path.join(folder, f), encoding="utf-8", errors="replace") as fh:
                found.append((len(REQUIRES.findall(fh.read())), path))
    return sorted(found, key=lambda x: (-x[0], x[1]))

CLAUSE_LIST = "/tmp/ple_work/clauses.json"  # the requirement clauses the harness listed at the start (clauses.py)
OPEN_LIST = ''' + repr(OPEN_LIST) + r'''
OPEN_SHOWN = 100, 40  # how many of these the note itself names: until the register has grown from the list, and after
SETS_VALUE = re.compile(r"\b(?:shall|must|minimum|maximum|at least|at most|not (?:less|more|exceed)|limit)\b[^.]{0,120}\d"
                        r"|\d[^.]{0,80}\b(?:minimum|maximum|or (?:less|more))\b|[<>=\u2264\u2265]\s*\d", re.I)
''' + CLAUSES + r'''
def clause_ids(text):
    """The clause numbers of a cell, without their words: 'Section 3-2.1(a), Table 5-2' is {'3.2.1.a', '5.2'}."""
    return set(clause_words(text))

_cited = {}

def cited_paths(cell):
    """The current input documents a document cell names, by file, title or number: paths under the task folder."""
    if cell not in _cited:
        known, _ = cited_files(cell)
        _cited[cell] = ({os.path.relpath(p, TASK_ROOT) for k in known for p in workspace_files()[k]} if known
                        else {doc for doc in {r["doc"] for r in clause_list()} if stands_for(cell, os.path.basename(doc))})
    return _cited[cell]

_clause_list = None

def clause_list():
    global _clause_list
    if _clause_list is None:
        try:
            with open(CLAUSE_LIST, encoding="utf-8") as f:
                _clause_list = [r for r in json.load(f) if isinstance(r, dict) and r.get("doc") and r.get("clause")]
        except (OSError, ValueError):
            _clause_list = []
    return _clause_list

def open_clauses(cells):
    """The listed clauses of the documents a register cites that none of its rows cites; cells: (document, clause)."""
    cited, names = {}, {}
    for document, clause in cells:
        for doc in cited_paths(document):
            names[doc] = names.get(doc, "") + " " + str(clause).lower()
            held = cited.setdefault(doc, {})
            for number, marks in clause_words(clause).items():
                held.setdefault(number, set()).update(marks)
    left = []
    for r in clause_list():
        if r["doc"] not in cited or stands_for(r["clause"], os.path.basename(r["doc"])):
            continue  # a data sheet without numbered clauses is listed under its own number
        wanted = clause_words(r["clause"])
        if not wanted and str(r["clause"]).lower() not in names[r["doc"]]:  # a property set of a model goes by its name
            left.append(r)
        for number, marks in wanted.items():
            # a row on 3.2.1 stands for 3.2 too, but not the other way round; one on Note 1 does not stand for Table 1
            if not any((i == number or i.startswith(number + ".") or i[0] == "." and number.endswith(i))
                       and (marks & held or "" in marks | held) for i, held in cited[r["doc"]].items()):
                left.append(r)
                break
    return left

FIGURE_LIST = ''' + repr(FIGURE_LIST) + r'''
FIGURES_SHOWN = 12000, 5000  # characters in which a note names them itself: at the first look, at the finish
MANY_FIGURES = 12  # a clause with more open ones is mostly a table, of which the work uses a few lines
# digits that are no figure of a requirement: the place of a rule, the number of a standard, a date, a name with a number
NO_FIGURE = re.compile(
    r"\b(?:sections?|sec\.?|clauses?|tables?|figures?|fig\.?|notes?|paragraphs?|articles?|chapters?|items?|sheets?|pages?|parts?|rev(?:ision)?\.?"
    r"|appendix|eq(?:uation|\.)|details?)\s*[A-Z]?(?:\d\d \d\d \d\d\b|\d+(?:[.-]\d+)*)(?:\([a-z0-9]+\))*(?:\s*(?:,|and|to|or)\s*\d+(?:[.-]\d+)+)*"
    r"|\b(?:ASCE|ANSI|AISC|AISI|ASTM|NFPA|IEEE|ACI|UF[CS]|I[BMP]C|SDI|SJI|AWS|ISO|IEC|EN|BS|OSHA|CFR|FM|UL|ASHRAE|SMACNA|NEC|NEMA|AASHTO|AWWA)"
    r"(?:/[A-Z]+)*[ -]?(?-i:[A-Z])?(?:\d\d \d\d \d\d(?:\.\d+)?|\d[\w.-]*)(?: \d+(?:[.-]\d+)+)*"
    r"|\b(?:\d{1,2} )?(?:january|february|march|april|may|june|july|august|september|october|november|december)\b,?(?: \d{1,2}\b,?)?(?: \d{4}\b)?(?: \d{1,3}(?=\s*(?:$|[^\w\s])))?"
    r"|\b\d\d \d\d \d\d(?:\.\d+)?\b|\b\d+-\d+-\d+\b|\b\d{1,2}-\d{1,2}(?:\.\d+)+\b|\b\d{2,4}-0\d+\b|(?<![$\d.,])\b(?:19[89]|20[0-4])\d\b(?![.,]?\d)(?!\s*(?:[%\"'\u00b0]|(?:ft|in|mm|m|ps[fi]|[pk]lf|lbs?|kips?|k?N|[kM]?Pa|k?VA|k?W|A|gpm|cfm|usd)\b))"
    r"|\b\d{1,2} ?C\.?F\.?R\.?(?: ?parts?)?(?: ?\d[\d.]*(?:\([a-z0-9]+\))*)?"
    r"|\b[A-Za-z]+\w*-\w*\d[\w-]*|\b[A-Za-z]{1,3}\d+[A-Za-z]?\b|\b\d+[A-Za-z]{1,3}\d+\w*|\b(?:NAVD|NGVD|NAD|WGS) ?\d+|\b8[- ]1/2[\" in]{0,3} ?x ?11\b", re.I)
REFERS = re.compile(r"\b(?:of|in|per|by|under|see|as|and|from|with|to|or|criteria|specifications?|standard|manual|code|basis|report)\s+(?:\d+(?:\.\d+)+(?:\s*,|\s+(?:and|to|or))\s*)*$", re.I)  # "the check of 5.8" is a place where 5.8 is a clause
# a small whole number is a figure only with what it counts beside it; alone it numbers a line
COUNTED = re.compile(r"\s*-?\s*(?:[%\"'\u00b0]|(?:percent|ft|feet|foot|in|inch(?:es)?|[mck]?m|ps[fi]|ksi|pcf|[pk]lf|kips?|k|k?N|[kMG]?Pa|lbs?|pounds?|tons?|gal(?:lons)?"
                     r"|gpm|cfm|hp|k?VA|[kM]?W|k?V|A|amps?|Hz|h|hours?|hrs?|min(?:utes)?|days?|weeks?|months?|years?|times|gages?|AWG|deg(?:rees)?)\b)")

def open_figures(cells):
    """The figures that the clauses of a register print and no value on their document holds; cells: (document, clause, value).

    A row with the result of a clause alone, "12.5 units", leaves the coefficient beside it unregistered, and a capacity that
    does not govern goes missing the same way. Only the project's own clauses are read. Gives
    (row of the clause list, figures, the words around them): first the clauses with a figure that no row at all holds and
    those whose rows hold none, tables last.
    """
    held, on_doc, anywhere, places = {}, {}, set(), set()
    for document, clause, value in cells:
        values = values_in(value)
        anywhere |= values
        for doc in cited_paths(document):
            held.setdefault(doc, []).append((clause_words(clause), " ".join(str(clause).lower().split()), values))
            on_doc.setdefault(doc, set()).update(values)
    found = []
    for r in clause_list():
        places.add(str(r["clause"]).strip())
    for r in clause_list():
        own, name = clause_words(r["clause"]), " ".join(str(r["clause"]).lower().split())
        on_it = [values for words, said, values in held.get(r["doc"], []) if said == name or own and words and same_clause(words, own)]
        if not on_it or r.get("why") != "project":
            continue  # a clause without a row is named by open_clauses; a standard prints figures for every case
        has = on_doc[r["doc"]]  # a table is printed in the clause it stands under and has a number of its own
        has = has | {norm_val(x * k) for x in has for k in (100, 0.01)}
        text = " ".join(plain(str(r.get("text") or "")).split())
        bare = NO_FIGURE.sub(lambda m: " " * len(m[0]), text)
        figures, spans, new = [], [], False
        for m in re.finditer(r"(?<![\w./])(?:\d+(?:\.\d+)?|\.\d+)(?![\d.]*\d|/\d|x\d)", bare):
            x = as_value(m[0])
            if x in (None, 0.0, 1.0) or x in has:
                continue
            if not COUNTED.match(bare, m.end()) and (
                    x < 10 and "." not in m[0] or m[0] in places and REFERS.search(bare[:m.start()])
                    or "." not in m[0] and re.search(r"[.:]\s+$", bare[:m.start()]) and re.match(r"\s+[A-Z][a-z]", bare[m.end():])):
                continue  # a number of a list, a clause that is referred to, the heading of the next section
            sign = "-" if re.search(r"(?:^|[\s|(=,;x])[-\u2212]\s?$", bare[:m.start()]) and not re.search(r"\d\s?[-\u2212]\s?$", bare[:m.start()]) else ""
            if sign + m[0] not in figures:
                figures.append(sign + m[0])
                new = new or x not in anywhere
                if spans and m.start() - 60 <= spans[-1][1]:
                    spans[-1][1] = m.end() + 20
                else:
                    spans.append([max(0, m.start() - 60), m.end() + 20])
        if figures:
            words = " ... ".join(text[text.rfind(" ", 0, a + 1) + 1:(text + " ").find(" ", b)] for a, b in spans)
            found.append((len(figures) > MANY_FIGURES, -new - (not any(on_it)), -float(r.get("near") or 0), len(found), r, figures, words))
    return [(r, figures, words) for *_, r, figures, words in sorted(found, key=lambda f: f[:4])]

QUANTITY = (r"(?:currents?|times?|depths?|pressures?|elevations?|loads?|strengths?|rates?|spacings?|clearances?|distances?|capacit(?:y|ies)"
            r"|temperatures?|widths?|heights?|thickness(?:es)?|sizes?|lengths?|areas?|volumes?|slopes?|ratings?|settings?|speeds?|factors?"
            r"|coefficients?|flows?|quantit(?:y|ies)|dimensions?|values?|stiffness(?:es)?|weights?|forces?|periods?|dates?)")
PLACE = (r"(?:schedules?|(?<!this )tables?|drawings?|surveys?|(?<!this )reports?|data ?sheets?|catalog(?:ue)?s?|(?<!this )study|(?:the|equipment|framing|site|floor|roof) plans?"
         r"|(?:federated|building|structure|information|as-built) model)")
# a clause that leaves its quantity to another place: "the fault current of its bus, as stated in the settings schedule"
ELSEWHERE = re.compile(rf"\b{QUANTITY}\b[^.;]{{0,80}}\b(?:in|of|from|per|by|on|given|listed|shown|published|stated|tabulated|taken)\b[^.;]{{0,50}}\b{PLACE}\b"
                       rf"|\b{PLACE}\b[^.;]{{0,40}}\b(?:gives?|sets?|lists?|shows?|states?|governs?|publish(?:es)?|fix(?:es)?)\b[^.;]{{0,60}}\b{QUANTITY}\b", re.I)

def words_for_figures(cells):
    """The clauses that leave a quantity to another place and whose rows all put words in its place; cells: (document, clause, value)."""
    said = {}
    for document, clause, value in cells:
        for doc in cited_paths(document):
            said.setdefault(doc, []).append((clause_words(clause), value))
    found = []
    for r in clause_list():
        own = set(clause_words(r["clause"]))
        on_it = [value for words, value in said.get(r["doc"], []) if own & set(words)]
        if not on_it or r.get("why") != "project" or any(values_in(v) or re.search(r"\b(?:zero|none|nil)\b", v, re.I) for v in on_it):
            continue
        m = ELSEWHERE.search(" ".join(str(r.get("text") or "").split()))
        if m:
            found.append(f"{os.path.basename(r['doc'])} {r['clause']} ('{on_it[0][:60]}', where the clause says: {m[0][:160]})")
    return found

def open_formulas(left, cells):
    """Of open_figures, the equations with a decimal coefficient that no value of the whole register holds."""
    anywhere = set().union(set(), *(values_in(value) for _, _, value in cells))
    found = []
    for r, figures, _ in left:
        text = " ".join(plain(str(r.get("text") or "")).split())
        for f in figures:
            if "." not in f or as_value(f.lstrip("-")) in anywhere:
                continue
            m = re.search(r"(?<![\w.])[A-Za-z][\w,']{0,11} ?= ?(?:[^.;=]|\.(?=\d)){0,60}?(?<![\d.])" + re.escape(f.lstrip("-")) + r"(?![\d.]*\d)"
                          r"(?:[^.;]|\.(?=\d)){0,90}", text)
            if m and "|" not in m[0] and re.search(r"[*^(]| x | \u00d7 ", m[0].split("=", 1)[1]):
                found.append(f"{os.path.basename(r['doc'])} {r['clause']}: {m[0].strip()}")
                break
    return found

def two_cited(rows):
    """The rows whose clause cell names a table or figure beside another place; rows: (number, clause)."""
    found = []
    for n, clause in rows:
        parts = [p.strip() for p in re.split(r"[;,]| and | & ", clause) if re.search(r"\d", p)]
        tables = [p for p in parts if re.match(r"(?i)(?:table|fig(?:ure|\.)?)\b", p)]
        if tables and len(tables) < len(parts):
            found.append(f"row {n} ('{clause[:60]}')")
    return found

def name_figures(path, label, cells, early, full):
    """The notes on open_figures and words_for_figures: at the first look at the worker's list, and once more at the finish, when
    the design is settled."""
    left, before = open_figures(cells), os.path.exists(FIGURE_LIST)
    told = FIGURE_LIST + ".told"
    try:
        with open(FIGURE_LIST, "w", encoding="utf-8") as f:
            f.write("document\tclause\tfigures\twords\n" + "".join(
                f"{r['doc']}\t{r['clause']}\t{', '.join(figures)}\t{words[:900]}\n" for r, figures, words in left))
        if not early and os.path.exists(told):
            return
        if not early:
            open(told, "w").close()
    except OSError:
        return
    wordy = words_for_figures(cells)
    if wordy:
        note(path, label + "these rows put words where their clause takes a figure from another document or table. Write the figure that"
             " applies here in the value cell (26 kN from the schedule, not \"as scheduled\"); a row whose clause sets a method alone stays as it is: "
             + "; ".join(wordy[:12]))
    if not left:
        return
    formulas = open_formulas(left, cells)
    if formulas:  # one short note of its own: in the long list below a coefficient is passed over
        note(path, label + "these clauses set a formula, and no row holds its coefficient. A requirements register needs the formula"
             " too: give each a row of its own (same document and clause) with the formula in the value cell as the clause prints it"
             + (", or, if the register is full, make room by joining rows that only give data" if full else "") + ": "
             + "; ".join(formulas[:6]))
    named, room = [], FIGURES_SHOWN[not early]
    for r, figures, words in left:
        line = f"{os.path.basename(r['doc'])} {r['clause']}: " + (
            f"{len(figures)} figures of a table" if len(figures) > MANY_FIGURES else ", ".join(figures) + f" ({words[:240]})")
        room -= len(line)
        if room < 0:
            break
        named.append(line)
    many = REG_RULES.get("numbers")
    note(path, label + ("the design is settled now, and these figures" if before and not early else "these figures")
         + " stand in clauses that the rows cite, but in no value on their document. Register each one that the work uses or rests"
         " on, as the clause prints it: a coefficient, a factor, a strength, a thickness, a capacity, an elevation, a date or a"
         " price, also where only its result stands in a row, or where another one governs. "
         + (f"The register is near its limit of {REG_RULES['rows']} rows: put it beside the figure in the value cell of its clause's row"
            + (", but never beside a limit, for the task judges a row whole" if REG_RULES.get("whole") else "")
            + (f" (at most {many} numbers in a row)" if many else "") + ", and merge or drop no row for it" if full else
            "Give each a row of its own" + (f" (at most {many} numbers in a row)" if many else "")
            + " and leave the rows that are there as they are")
         + ". Leave out what a clause says of other cases or of an earlier issue, and the lines of a table that the work does not use. "
         + (f"The first {len(named)} of {len(left)} clauses ({FIGURE_LIST} holds them all): " if len(named) < len(left) else
            f"{len(left)} clause(s), also in {FIGURE_LIST}: ") + "; ".join(named))

BOUND = re.compile(r"\b(?:min(?:imum)?|max(?:imum)?|at least|at most|not (?:exceed|less|more|to exceed)|no (?:less|more|greater)|less than"
                   r"|greater than|exceeds?|within|limit(?:s|ed)?|allowable|permitted)\b|[<>\u2264\u2265]", re.I)
JOINED_TOLD = "/tmp/ple_work/joined_rows.told"

def joined_rows(rows):
    """The rows whose value puts figures of several kinds side by side ("max 14 zones; 6 ft module"), those with a limit
    first; rows: (number, clause, requirement, value). A list of one kind ("2, 3, 4 weeks") is one statement."""
    found = []
    for n, clause, what, value in rows:
        own = [p for p in re.split(r";|,\s+(?=[^,;]*[A-Za-z])", value) if re.search(r"\d", p)]
        if len(own) > 1 and all(re.search(r"[A-Za-z]{2}|[=<>\u2264\u2265%]", p) for p in own):
            found.append((not BOUND.search(f"{what} {value}"), n, clause, value))
    return sorted(found, key=lambda f: f[:2])

def name_joined(path, label, rows, early, cap):
    """The note on joined_rows, only where the task judges a row whole: at the first look at the worker's list, and once at the finish."""
    found, full = joined_rows(rows), bool(cap) and len(rows) > 0.9 * cap
    if full:  # each row more takes the place of another: only for the limits
        found = [f for f in found if not f[0]]
    if not found or not early and os.path.exists(JOINED_TOLD):
        return
    if not early:
        try:
            open(JOINED_TOLD, "w").close()
        except OSError:
            return
    many = REG_RULES.get("numbers")
    note(path, label + f"{len(found)} row(s) put several {'limits' if full else 'figures'} side by side, and the task judges a row whole:"
         " one figure that it does not take costs the others in the row too. "
         + ("Give each limit in them a row with its own figure alone (same document and clause). The task reads"
            f" {cap} rows and {len(rows)} are there: make the room by joining rows that only give data, such as lines of one table or the"
            " sizes of one item" + (f" (at most {many} numbers in a row)" if many else "") + ", and drop no row for it: " if full else
            "For each limit in them add a row with its own figure alone (same document and clause), and leave the rows that are there as they are: ")
         + "; ".join(f"row {n} ({clause[:40]}: {' '.join(value.split())[:110]})" for _, n, clause, value in found[:12])
         + (f"; and {len(found) - 12} more" if len(found) > 12 else ""))

def over(number):
    """The places above a clause number, nearest first: 3.7.9.1 stands under 3.7.9, 3.7 and 3."""
    while "." in number:
        number = number.rsplit(".", 1)[0]
        yield number

def closest(open_rows, cells, count):
    """The open clauses to name first; cells: (document, clause) of the register's rows.

    Where the clauses beside one have rows, or a row cites the chapter it stands in, the work has been there, and it bears on it
    too. One that the project's papers cite by its very number counts as much. Then count the task's words in it, a value that it
    sets, and how much of its document the register cites."""
    still_open, listed, held, cited = {id(r) for r in open_rows}, {}, {}, {}
    for document, clause in cells:
        for doc in cited_paths(document):
            cited.setdefault(doc, set()).update(clause_words(clause))
    place = {}
    for r in clause_list():
        number = next(iter(clause_words(r["clause"])), "")
        place[id(r)] = number, (r["doc"], next(over(number), ""))
        for key in (place[id(r)][1], r["doc"]):
            listed[key] = listed.get(key, 0) + 1
            held[key] = held.get(key, 0) + (id(r) not in still_open)
    def worth(r):
        number, family = place[id(r)]
        beside = held[family] / max(1, listed[family] - 1) if family[1] else 0
        under = max([1 / n for n, above in enumerate(over(number), 1) if above in cited.get(r["doc"], ())] or [0])
        return (2 * max(beside, under) + min(float(r.get("near") or 0), 2) + 0.5 * bool(SETS_VALUE.search(str(r.get("text"))))
                + 0.5 * (r.get("why") in ("cited", "project")) + 2 * bool(r.get("named")) + held[r["doc"]] / listed[r["doc"]])
    return sorted(open_rows, key=lambda r: -worth(r))[:count]

def in_short(rows, width=70):
    """Clauses for a note, by document, each with its number and its first words."""
    by_doc = {}
    for r in rows:
        words = re.sub(r"\\\d+\\|/\d+/", " ", plain(str(r.get("text") or "")))  # \1\ and /1/ mark what a change of a UFC touched
        words = " ".join(words.replace(";", ",").replace(": ", ", ").split())
        by_doc.setdefault(os.path.basename(r["doc"]), []).append(
            f"{r['clause']} {words if len(words) <= width else words[:words.rfind(' ', 0, width)]}".strip())
    return "; ".join(f"{doc}: " + "; ".join(names) for doc, names in by_doc.items())

def headings_cited(cells):
    """The rows that cite a whole chapter, "Chapter 4 (area cost factors)", though the document numbers the clause that says it;
    cells: (document, clause, words of the row). Gives (document, clause cell, that clause)."""
    numbered, found = {}, []
    for r in clause_list():
        number = next(iter(clause_words(r["clause"])), "")
        if number:
            numbered.setdefault(r["doc"], []).append((number, r))
    said = lambda text: set(re.findall(r"[a-z]{4,}", plain(str(text)).lower()))
    for document, clause, words in cells:
        mine = clause_words(clause)
        for doc in sorted(cited_paths(document)):
            if not mine or any("." in n for n in mine) or any(number in mine for number, _ in numbered.get(doc, ())):
                continue
            under = [(len(said(r.get("text")) & said(f"{clause} {words}")), r) for number, r in numbered.get(doc, ()) if mine.keys() & set(over(number))]
            best = max(under, key=lambda u: u[0], default=(0, None))
            if best[0] >= 3 and (doc, clause, best[1]) not in found:
                found.append((doc, clause, best[1]))
    return found

def number_of(name):
    """The number by which a file's name calls its document, "std 3 301 01", "spec b 36": its first words up to their number; ""."""
    words = re.sub(r"[^a-z0-9]+", " ", os.path.splitext(name)[0].lower()).split()
    first = next((i for i, w in enumerate(words) if w.isdigit() and any(x.isalpha() for x in words[:i])), None)
    if first is None:
        return ""
    while first + 1 < len(words) and words[first + 1].isdigit():
        first += 1
    return " ".join(words[:first + 1])

def names_two(cells):
    """The document cells that name their own file and, in the title before it, the number of another one: [(cell, that number, its file)]."""
    found = []
    others = {number_of(b): os.path.basename(paths[0]) for b, paths in workspace_files().items() if number_of(b)
              and not all(re.match(r"(?:outputs?|submission|templates?)/", os.path.relpath(p, TASK_ROOT), re.I) for p in paths)}
    flat = lambda text: " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "
    for cell in dict.fromkeys(cells):
        known, _ = cited_files(cell)
        if len(known) == 1:
            found += [(cell, number, base) for number, base in others.items()
                      if f" {number} " in flat(cell) and f" {number} " not in flat(os.path.splitext(known[0])[0])][:1]
    return found

def heading(doc):
    """What a document prints first, as a guide to its title and revision; "" for a model, a drawing or data."""
    text = (doc_text(os.path.join(TASK_ROOT, doc)) or "")[:6000]
    if SUMMARY_HEAD.match(text) or doc.lower().endswith(DATA_FILE):
        return ""
    if "</" in text:
        text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"\[page \d+\]", "\n", text)
    stamp = re.compile(r"^(?:DRAFT|SUPERSEDED|CONFIDENTIAL|PRELIMINARY|FOR INFORMATION(?: ONLY)?|INTERNAL USE(?: ONLY)?|NOT FOR CONSTRUCTION|DO NOT DISTRIBUTE)\b.*$", re.I)
    lines = [l.strip(" #*=-|") for l in text.splitlines() if l.strip(" #*=-|")]
    while lines and stamp.match(lines[0]) and len(lines[0]) < 80:
        lines.pop(0)
    return re.sub(r"\s+", " ", " ".join(lines))[:110]

def audit_register(path, text, label):
    """A delivered CSV register: each row's document must be a real, current file that holds its clause and value."""
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error:
        return
    audit_register_rows(path, rows, label)

NON_REG_SHEET = re.compile(r"^(?:cover|summary|overview|contents|toc|readme|changelog|change[ _-]?log|revision[ _-]?history|index|notes|instructions?)$", re.I)

def is_register_table(rows):
    for r in rows[:5]:
        h = [str(x).strip().lower() for x in r if str(x).strip()]
        if len(h) < 3 or any(re.match(r"(?:qty|quantity|count)\b", x) for x in h):
            continue  # a takeoff counts things; its rows are not requirements
        has_doc = any(re.search(r"\b(?:document|source|doc|code|standard)\b", x) and not re.search(r"\b(?:doc_?id|source_?id|value_?source)\b", x) for x in h)
        has_ref = any(re.search(r"\b(?:clause|section|ref|reference|article|para)\b", x) for x in h)
        has_req = any(re.search(r"\b(?:requirement|limit|value|criterion|criteria|rule|description)\b", x) for x in h)
        if has_doc and has_ref and has_req:
            return True
    return False

# "$310,000" in a cell: a program can read it as 310 and 0, which contradicts the clause
COMMA_NUMBER = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d,])")
DESIG_RE = re.compile(r"\b(?:[A-Za-z]{1,6}-[A-Za-z0-9]{1,4}(?:-[A-Za-z0-9]{1,3})?|[A-Z]{1,4}\d{1,4}[A-Za-z]?)\b")
EARLY_PLACEHOLDER = re.compile(r"^(?:TBD|TBA|TODO|XXX+|N/A\s*\?|placeholder|\?{2,}|<[^<>]+>|\((?:from drawing|from table|tbd|tba|value|computed|pending)\))$", re.I)

def row_numbers(*cells):
    """The numbers a row states, without designations (D-201, TAG-1A, A36, M20), spec sections or years."""
    found = []
    for cell in cells:
        text = DESIG_RE.sub(" ", str(cell or ""))
        text = re.sub(r"\b\d{2}[\s.-]\d{2}[\s.-]\d{2}\b|\b(?:19|20)\d{2}\b", " ", text)
        found += re.findall(r"-?\d+(?:\.\d+)?", plain(text))
    return found

SEEN_ROWS = "/tmp/ple_work/register_rows.json"  # the register's rows as the last finish check saw them

def doc_family(doc):
    stem = os.path.splitext(os.path.basename(doc))[0].lower()
    stem = re.sub(r"(?:^|[_ -])(?:rev(?:ision)?\.?\s*\w+|v\d+|20\d{2}|19\d{2}|supersed\w*|cancell?ed|obsolete|archived?|draft|final|old|new|current)(?=$|[_ -])", "", stem)
    return re.sub(r"[^a-z0-9]+", "", stem)

def _req_tokens(text):
    return {w for w in re.findall(r"[a-z]{4,}", str(text or "").lower()) if w not in {"shall", "must", "with", "that", "from", "this", "have", "were", "been"}}

def figures(text):
    """The figures of a value cell: {as written: the sets of values that stand for it}. 40 % is 0.4 too, 1.5e-3 is one
    figure, "170,395" one number or two, C6/A36/M20 a name."""
    found = {t: [[as_value(plain(t))], [as_value(p) for p in t.split(",")]] for t in COMMA_NUMBER.findall(text)}
    text = re.sub(r"\b\d{1,4}/\d{1,2}/\d{1,4}\b", " ", text)
    text = DESIG_RE.sub(" ", re.sub(r"\b[A-Za-z]{1,6}-?\d{1,4}[A-Za-z]?(?:-\d{1,4}[A-Za-z]?)*\b", " ", COMMA_NUMBER.sub(" ", text)))
    spans = []
    for m in SCI_NUM.finditer(text):
        power = m.group(2) or m.group(3) or m.group(4)
        base = float(m.group(1).replace("\u2212", "-"))
        exp = int(power.replace("\u2212", "-"))
        val = norm_val(base * (10.0 ** exp)) if -300 <= exp <= 300 else None
        if val is not None:
            found[m.group(0)] = [[val]]
            spans.append((m.start(), m.end()))
    text = _blank_spans(text, spans)
    spans = []
    for m in FRAC_NUM.finditer(text):
        whole = int(m.group(1)) if m.group(1) else None
        top, bottom = int(m.group(2)), int(m.group(3))
        if _is_fraction(whole, top, bottom):
            val = norm_val((whole or 0) + top / bottom)
            if val is not None:
                found[m.group(0)] = [[val]]
                spans.append((m.start(), m.end()))
    text = _blank_spans(text, spans)
    for m in re.finditer(r"(" + NUMBER.pattern + r")(\s?(?:%|per ?cent\b))?", text.replace("\u2212", "-")):
        val = as_value(m.group(1))
        if val is not None:
            found[m.group(1)] = [[val]] + ([[norm_val(val / 100)]] if m.group(2) else [])
    return found

def rows_lost(path, label, rows):
    """A fault for what a rewrite took out of the register: rows, and figures of values, that no row of their clause holds now.

    Returns whether the register has grown since a check that saw it: then the list of open clauses has been read.
    """
    try:
        with open(SEEN_ROWS, encoding="utf-8") as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = {}
    key, lost, count = f"{rel(path)}: {label}", {}, 0
    is_basis = bool(BASIS)
    prev_rows = seen.get(key)
    if not prev_rows and not is_basis and seen.get("__basis__") and (
            "register" in os.path.basename(path).lower() or "register" in label.lower()):
        prev_rows = seen["__basis__"]
    now = [(cited_paths(d), clause_words(c), values_in(f"{r} {v}"), _req_tokens(r)) for d, c, r, v in rows]
    stands = {tuple(row) for row in rows}
    for d, c, r, v in prev_rows or []:
        if (d, c, r, v) in stands:
            continue
        docs, cw = cited_paths(d), clause_words(c)
        if not docs or not cw:
            continue
        if any(OLD_PATH.search(doc) for doc in docs):
            fams = {doc_family(doc) for doc in docs}
            if any(any(doc_family(p) in fams for p in paths) for paths, _, _, _ in now):
                continue
        same = [held for paths, there, held, _ in now if paths & docs and same_clause(cw, there)]
        if not same:
            # Handle corrected clause label inside same doc family when requirement text + values match
            fams = {doc_family(doc) for doc in docs}
            rtoks = _req_tokens(r)
            if rtoks:
                same = [held for paths, _, held, ntoks in now
                        if any(doc_family(p) in fams for p in paths) and len(rtoks & ntoks) >= max(2, 0.6 * len(rtoks))]
        stand = set().union(*same) if same else set()
        near = lambda y: any(abs(y - x) <= (0.005 * abs(x) if x else 1e-9) for x in stand)  # 7.95 stands for 7.9494
        gone = [t for t, ways in figures(v).items() if not any(all(y is not None and near(y) for y in way) for way in ways)]
        if not same or gone:
            count += 1
            lost.setdefault(os.path.basename(min(docs)), []).append(f"{c} ({', '.join(gone) if same else 'the row: ' + (r.strip() or v.strip() or 'no words')[:70]})")
    grown = bool(seen.get("grown " + key) or 0 < len(prev_rows or []) < 0.9 * len(rows))
    seen[key], seen["grown " + key] = rows, grown
    if is_basis:
        seen["__basis__"] = rows
    with open(SEEN_ROWS, "w", encoding="utf-8") as f:
        json.dump(seen, f)
    if lost:
        report(path, label + f"{count} rows or figures ''' + LOST + r''': "
               + "; ".join(f"{doc} {', '.join(items[:12])}" + (" and more" if len(items) > 12 else "") for doc, items in lost.items())[:4000]
               + ". Put back each one that was right (a column of your own, where it may stand now, is not read as the value): the figure in the value column"
               " (or in its own row if the task caps numbers per row). Leave out only what you dropped because it was wrong")
    return grown

def _find_reg_header(rows):
    def match_col(head, *names, exclude=()):
        for n in names:
            for i, h in enumerate(head):
                if h == n and not any(re.search(ex, h) for ex in exclude):
                    return i
        for n in names:
            for i, h in enumerate(head):
                if any(re.search(ex, h) for ex in exclude):
                    continue
                if re.search(r"(?:^|[_\s-])" + re.escape(n) + r"(?:$|[_\s-])", h):
                    return i
        return None
    for idx, r in enumerate(rows[:5]):
        head = [str(h).strip().lower() for h in r]
        d = match_col(head, "document", "source", "doc", exclude=(r"^doc(?:ument)?_?id\b", r"^source_?id\b", r"value_?source"))
        if d is not None:
            c = match_col(head, "clause", "section", "ref", "reference")
            v = match_col(head, "value", "governing_value", "limit_value", "required_value", "limit", exclude=(r"^(?:req|row|clause)_?id\b", r"value_?type"))
            q = match_col(head, "requirement", "description", "rule", "criteria")
            if idx == 0 or (c is not None and (v is not None or q is not None)):
                return idx, d, c, v, q
    return None, None, None, None, None

def audit_register_rows(path, rows, label, early=0):
    """Validates parsed rows of a register (CSV or worksheet) against workspace source documents.

    A fault is only what certainly costs credit: a row citing a file whose own path marks it
    superseded, cancelled or archived, or a limit the task itself publishes (rows read,
    clauses in a row). The rest are notes worded to correct a row, never to drop it: these
    text checks are approximate, and a register loses more by a dropped row than by an
    imperfect one. `early`: which look at the worker's own list before the design this is:
    only the high-confidence faults are told then, and at the first look the clauses that have no row yet.
    """
    if len(rows) < 2:
        return
    hdr_idx, d, c, v, q = _find_reg_header(rows)
    if d is None:
        return
    body = [(n, row) for n, row in enumerate(rows[hdr_idx + 1:], hdr_idx + 2) if any(str(x).strip() for x in row)]
    cell_of = lambda row, i: str(row[i]).strip() if i is not None and i < len(row) else ""
    faults, found = [], []
    per = {"old": 0, "mention": 0, "missing": 0, "ambiguous": 0, "clause": 0, "value": 0, "many": 0,
           "wide": 0, "numbers": 0, "no value": 0}
    commas, commas_check = [], []
    listed_docs = {r["doc"] for r in clause_list()}
    for n, row in body:
        cell = cell_of(row, d)
        clause = re.sub(r"\s+", " ", cell_of(row, c).lower())
        val_txt = cell_of(row, v)
        if early and v is not None and val_txt and EARLY_PLACEHOLDER.match(val_txt):
            faults.append(f"row {n} has placeholder text '{val_txt[:40]}' in value")
        parts = [x for x in re.split(r"[;,/|]| and ", clause) if x.strip()]
        if REG_RULES.get("clauses") and len(parts) > REG_RULES["clauses"]:
            faults.append(f"row {n} cites {len(parts)} clauses, more than the {REG_RULES['clauses']} the task credits in one row")
        elif len(parts) >= 4:
            per["wide"] += 1
            found.append(f"row {n}: {len(parts)} clauses in one cell ('{clause[:60]}')")
        if REG_RULES.get("numbers"):
            count = len(row_numbers(val_txt, cell_of(row, q)))
            if count > REG_RULES["numbers"]:
                per["numbers"] += 1
                found.append(f"row {n}: about {count} numbers, more than the {REG_RULES['numbers']} the task credits in one row")
        thousands_ctx = val_txt + " | " + cell_of(row, q)
        thousands = COMMA_NUMBER.findall(thousands_ctx)
        known, others = cited_files(cell)
        hits = []
        if known:
            hits = list(workspace_files()[known[0]])
            if len(hits) > 1:  # several files of one name: the cell's own path tells which
                path_given = [p for p in hits if os.path.relpath(p, TASK_ROOT).lower() in cell.lower()]
                hits = sorted(path_given, key=len, reverse=True)[:1] or hits
            if len(hits) > 1:  # prefer the unique non-superseded copy
                current = [p for p in hits if not OLD_PATH.search(rel(p))]
                if len(current) == 1:
                    hits = current
        source = searchable(hits[0]) if len(hits) == 1 and thousands else None
        for t in thousands[:1]:
            in_parens = bool(re.search(r"\(\s*" + re.escape(t) + r"\s*\)", thousands_ctx))
            if source is None:
                commas_check.append(f"row {n} '{t}'")
            elif as_value(plain(t)) in source[1]:
                commas.append(f"row {n} '{t}'")
            elif all(as_value(p) in source[1] for p in t.split(",")):
                continue  # "(108,156)" is a coordinate/page pair
            elif in_parens:
                commas_check.append(f"row {n} '{t}'")
            else:
                commas.append(f"row {n} '{t}'")
        if len(known) + len(others) > 1:
            per["many"] += 1
            found.append(f"row {n}: {len(known) + len(others)} documents in one cell")
        mention = OLD_WORDS.search(cell)
        if not known:
            if others:
                per["missing"] += 1
                msg = f"row {n}: '{others[0][:50]}' is not a file in the workspace"
                (faults if early else found).append(msg)
            elif mention:
                per["mention"] += 1
                found.append(f"row {n}: the document cell says '{mention.group(0)}'")
            continue
        if len(hits) > 1:
            per["ambiguous"] += 1
            found.append(f"row {n}: '{known[0][:50]}' names {len(hits)} files; write its path")
            continue
        doc = hits[0]
        rel_doc = rel(doc)
        if OLD_PATH.search(rel_doc):
            per["old"] += 1
            faults.append(f"row {n} cites '{os.path.basename(doc)}', which its path marks superseded, cancelled or archived")
            continue
        if mention:
            per["mention"] += 1
            found.append(f"row {n}: the document cell says '{mention.group(0)}'")
        if v is not None and doc.lower().endswith((".ifc", ".csv")) and not re.search(r"\d", val_txt):
            per["no value"] += 1
            found.append(f"row {n}: no value, though it cites {os.path.basename(doc)}: write the one that the work took"
                         " from it, as the file holds it")
        held = searchable(doc)
        if not held:
            continue
        low, stated = held
        if clause and not doc.lower().endswith(DATA_FILE):
            nums = re.findall(r"\d+(?:[.-]\d+)+|\d+", clause)
            if clause not in low and not (nums and all(whole_number(x, low) for x in nums)):
                per["clause"] += 1
                msg = f"row {n}: clause '{clause[:40]}' was not found in {os.path.basename(doc)} as written"
                if early and rel_doc in listed_docs and re.search(r"\d+[.-]\d+", clause):
                    doc_cw = [clause_words(r["clause"]) for r in clause_list() if r["doc"] == rel_doc]
                    if not any(same_clause(clause_words(clause), dcw) for dcw in doc_cw):
                        faults.append(msg)
                        continue
                found.append(msg)
                continue
        # without designations (REF-24-0117, A-325, A36, M20): their digits are names, not values
        stated_here = DESIG_RE.sub(" ", re.sub(r"\b[A-Za-z]+\w*(?:-\w*\d\w*)+", " ", plain(val_txt)))
        miss = [t for t in NUMBER.findall(stated_here) if as_value(t) is not None and as_value(t) not in stated]
        if miss:
            per["value"] += 1
            found.append(f"row {n}: value {', '.join(miss[:3])} was not found in {os.path.basename(doc)}")
    cap = REG_RULES.get("rows")
    if cap and len(body) > cap:
        faults.insert(0, f"the register has {len(body)} rows, but the task reads only {cap}: rows past them are"
                         f" not credited and can count against it, so keep it within {cap} rows, the requirements"
                         " that govern the design first")
    if commas:
        note(path, label + f"register: {len(commas)} row(s) write a number with a thousands comma ({', '.join(commas[:12])}"
             + (" and more" if len(commas) > 12 else "") + "): write 310000, not 310,000, in every cell, also in the"
             " text of the requirement, because a program can read the second as 310 and 0")
    if commas_check:
        note(path, label + f"{len(commas_check)} row(s) contain comma-grouped digits ({', '.join(commas_check[:8])})"
             " whose source could not be verified as searchable text; confirm whether each is a coordinate/page pair"
             " or a thousands number (if thousands, write plain digits such as 310000)")
    if faults:
        report(path, label + "register: " + "; ".join(faults[:8]) + ("; ..." if len(faults) > 8 else "")
               + (". For a row citing a superseded or archived file, cite the current document that holds the"
                  " requirement instead (drop the row only if no current document does)" if per["old"] else "")
               + (". Split a row the task's limits exclude into one row per clause"
                  if any("more than the" in f for f in faults) else ""))
    if found and not early:
        counts = ", ".join(f"{k} {m}" for k, m in per.items() if m and k != "old")
        note(path, label + f"register audit of {len(body)} rows ({counts}): " + "; ".join(found[:8])
             + ("; ..." if len(found) > 8 else "")
             + ". Keep these rows, and their figures. These are matches of text and can be wrong, so open the document: where the"
             " row is right (the clause leaves its figure to a drawing, a table or a schedule, or states it in another unit"
             " or form) leave it as it is, and where it is wrong correct it. A row holds one requirement: its one governing"
             " document named as the task asks (or its printed title and revision, then the file name in brackets), the"
             " clause as that document numbers it, and in plain digits (310000, not $310,000) the figure that the clause"
             " sets or, where it leaves it to a drawing, a survey, a table or a formula, the one that applies here. Never put"
             " words in the place of a figure; a rule that sets none is named by its method or option. What your design"
             " reaches goes in another column")
    list_read = False
    if os.environ.get("CHECK_KEPT") and c is not None:
        list_read = rows_lost(path, label, [[cell_of(row, i) for i in (d, c, q, v)] for _, row in body])
    cells = [cell_of(row, d) for _, row in body]
    bare = [x for x in cells if re.fullmatch(r"[\w .()/&+-]+\.(?:pdf|docx?|xls[xm]?|pptx?|md|txt|csv|xml|html?|ifc|dxf|dwg)", x, re.I)]
    if len(bare) >= 3 and not REG_RULES.get("file_names"):
        prints = [(n, heading(p)) for n in dict.fromkeys(bare) for p in sorted(cited_paths(n))[:1]]
        note(path, label + f"{len(bare)} rows name their document by its file name alone. Write the number, title and revision"
             " that the document prints of itself (not of what it replaces), then the file name in brackets, so that a"
             " reader who knows the document by its title finds the row"
             + "".join(f"; {n} opens with '{h}'" for n, h in [x for x in prints if x[1]][:10]))
    if early < 2 and REG_RULES.get("whole") and c is not None:
        both = two_cited([(n, cell_of(row, c)) for n, row in body])
        if both:
            note(path, label + f"{len(both)} row(s) cite a table or figure together with another clause, and a row that cites two places can be"
                 " credited to neither: cite in the row the one place that its value is read from, and give the other a row of its own"
                 " only if it sets something the work uses: " + "; ".join(both[:12]))
    if early < 2 and REG_RULES.get("documents"):
        for cell, number, base in names_two(cells)[:6]:
            note(path, label + f"{cells.count(cell)} row(s) name a second document in the document cell: in '{cell[:110]}', '{number}'"
                 f" is how {base} is called. A row that names two documents can be credited to neither: leave those words out of"
                 " this cell, and keep the rest of the title and the file name")
    still = open_clauses([(cell_of(row, d), cell_of(row, c)) for _, row in body]) if c is not None else []
    if early:  # the first list: the project's own clauses and those that it cites
        still = [r for r in still if r.get("why") in ("project", "cited")]
    if still and early < 2:
        ranked = closest(still, [(cell_of(row, d), cell_of(row, c)) for _, row in body], len(still))
        try:
            with open(OPEN_LIST, "w", encoding="utf-8") as f:
                f.write("document\tclause\ttext\n" + "".join(
                    f"{r['doc']}\t{r['clause']}\t{str(r.get('text', ''))[:300]}\n" for r in ranked))
        except OSError:
            pass
        is_full = bool(cap) and len(body) > 0.95 * cap
        near = in_short(ranked[:OPEN_SHOWN[bool(list_read or is_full)]])
        if is_full:  # asked for more rows, a worker merges the ones there are, and a row with two rules is judged as one
            note(path, label + f"the register holds {len(body)} of the {cap} rows that the task reads, and {len(still)} clauses have no row"
                 f" ({OPEN_LIST} has their text). Keep the rows as they are, one requirement to a row: never merge two limits into one. Only where"
                 " your design had to meet a figure of one of these clauses, give it the place of a row that repeats another or sets nothing: " + near)
        elif list_read:
            note(path, label + "after your additions these clauses without a row stand closest to your work. Give a row to each that"
                 " your work applied, met or checked: " + near)
        else:
            per_doc = {}
            for r in still:
                per_doc[os.path.basename(r["doc"])] = per_doc.get(os.path.basename(r["doc"]), 0) + 1
            note(path, label + f"{len(still)} clauses " + "of the first list " * bool(early)
                 + "that set a requirement have no row, though the register cites their documents ("
                 + ", ".join(f"{n} in {k}" for k, n in sorted(per_doc.items(), key=lambda x: -x[1])[:14])
                 + f"). {OPEN_LIST} holds them all with their text, the closest to your work first. Go through "
                 + ("them" if len(still) <= OPEN_SHOWN[0] else f"the first {OPEN_SHOWN[0]}, named here,")
                 + " one by one, and give a row to every clause that your work applied, met, checked or was decided by"
                 + ((" (only clauses your work applied or met: a wrong row lowers precision)" if REG_RULES.get("precision")
                     else " (correct extra rows cost nothing)") if not cap else f" (the task reads {cap} rows and {max(0, cap - len(body))}"
                    " are left: those that govern the design first)")
                 + "; leave out only what has no bearing on it. " + near)
    if c is not None and early < 2:
        loose = headings_cited([(cell_of(row, d), cell_of(row, c), f"{cell_of(row, q)} {cell_of(row, v)}") for _, row in body])
        if loose:
            note(path, label + "these rows cite a whole chapter, and the document numbers the clause in it that says this."
                 " Write that number beside it in the clause cell: " + "; ".join(
                     f"{os.path.basename(doc)} '{clause[:60]}' ({in_short([r]).split(': ', 1)[1]})" for doc, clause, r in loose[:12]))
    if c is not None and v is not None and early < 2:
        name_figures(path, label, [(cell_of(row, d), cell_of(row, c), cell_of(row, v)) for _, row in body], early,
                     bool(cap) and len(body) > 0.8 * cap)
        if REG_RULES.get("whole"):
            name_joined(path, label, [(n, cell_of(row, c), cell_of(row, q), cell_of(row, v)) for n, row in body], early, cap)
    left = uncited_documents(cells) if c is not None else []
    if early < 2 and left:
        ruled = [f"{p} ({k})" for k, p in left if k >= 3 and not p.lower().endswith(DATA_FILE)][:24]
        series = {}  # B-01.csv to B-12.csv are one entry
        for k, p in left:
            if k < 3 or p.lower().endswith(DATA_FILE):
                series.setdefault(re.sub(r"\d+", "#", p), []).append(p)
        data = [x for group in series.values()
                for x in (group if len(group) < 4 else [f"{group[0]} to {os.path.basename(group[-1])} ({len(group)} files)"])][:30]
        note(path, label + "No row cites these current input files"
             + (" (with how often each says shall, minimum, limit and the like): " + "; ".join(ruled) if ruled else "")
             + (("; and these data files, surveys and models: " if ruled else ": ") + "; ".join(data) if data else "")
             + (". Where your work rests on one of them, give its requirement the place of a row that repeats another"
                " or sets nothing: the register is full, and two rows merged into one are judged as one" if cap and len(body) > 0.95 * cap else
                ". Open each one that bears on the work, and add a row for each requirement, rating, factor or"
                " method in it that your work used or had to meet; leave out the ones that do not apply"))

# Cross-file consistency: a value a key names in one deliverable (total_usd: 147708)
# must agree with the same key elsewhere (a ledger's Total row, a front sheet).
KEYED = re.compile(
    r'(?<![\w.])"?([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+|[Tt]otal)"?\s*[:=|]\s*\$?\s*'
    r'(-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d{1,3})?)'
    r'(?:\s*(mm2|cm2|m2|in2|ft2|mm3|cm3|m3|ft3|m/s|ft/s|L/min|L/s|m3/h|mg/L|mm|cm|m|km|in|ft|yd|mi|gal|kg|mg|g|oz|tons?|t|lbs?|lbf|kips?|kN|N|MPa|kPa|Pa|bar|psi|ksi|psf|plf|klf|kW|MW|W|hp|kVA|MVA|VA|kJ|MJ|J|kWh|Wh|BTU|gpm|cfm|mph|sec|min|hr?|days?|ppm|USD|EUR|GBP))?'
    r'(?![\d.]*[A-Za-z/%-])'
)
TOTAL_ALIASES = {"total", "total_usd", "total_cost", "total_cost_usd", "grand_total", "grand_total_usd"}
''' + UNITS_CONV + r'''
KEYVALS = {}

def keyed_number(text):
    try:
        return float(str(text).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None

def remember(path, label, pairs):
    """Records the (key, value, unit) pairs a file states, a key stated with several values left out."""
    where = rel(path) + (" " + label.split(" inside it")[0] if label else "")
    seen = {}
    for item in pairs:
        key, value, unit = (item[0], item[1], item[2].lower() if len(item) > 2 and item[2] else "")
        if value is None:
            continue
        seen.setdefault(key.lower(), set()).add((norm_val(value), unit))
    for key, values in seen.items():
        if len(values) == 1:
            val, unit = values.pop()
            KEYVALS.setdefault(key, []).append((where, val, unit))

def text_pairs(text):
    return [(m.group(1), keyed_number(m.group(2)), m.group(3) or "") for m in KEYED.finditer(text)]

MONEY = re.compile(r"usd|cost|amount|price|\$|eur|gbp", re.I)

def sheet_pairs(sheets):
    pairs = []
    for rows in sheets.values():
        head = [str(c).strip() for c in rows[0]] if rows else []
        for row in rows:
            cells = [str(c).strip() for c in row]
            if len(cells) < 2 or not cells[0]:
                continue
            nums = [keyed_number(c) for c in cells[1:]]
            nums = [n for n in nums if n is not None]
            if not nums:
                continue
            if cells[0].lower() in ("total", "grand total"):
                # a cost total only: the Total row of a length or quantity table is another quantity
                last = max(i for i, c in enumerate(cells) if i and keyed_number(c) is not None)
                if last < len(head) and MONEY.search(head[last]):
                    pairs.append(("total", nums[-1], ""))
            elif re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+", cells[0]):
                pairs.append((cells[0], nums[0], ""))
    return pairs

def differs(a, b):
    return abs(a - b) > max(0.01, 0.005 * max(abs(a), abs(b)))

NON_SUM_COL = re.compile(
    r"\b(?:unit|rate|avg|average|mean|pct|percent|ratio|factor|index|pf|power[ _-]?factor|efficiency|margin|density|slope|grade|voltage|temp|temperature|price[ _-]per|cost[ _-]per|unit[ _-]price|unit[ _-]cost|unit[ _-]usd)\b|%|/\s*[a-z]", re.I)

def totals_check(path, label, where, rows):
    """A Total row should match the sum of the rows above it; round lump sums look estimated."""
    rows = [[str(c).strip() for c in r] for r in rows if any(str(c).strip() for c in r)]
    at = [i for i, r in enumerate(rows) if r and r[0].lower() in ("total", "grand total")]
    if len(rows) < 3 or not at:
        return
    prev = 0
    for end in at:
        start = prev
        if end - start < 2:
            prev = end + 1
            continue
        head = rows[start]
        body = rows[start + 1:end]
        prev = end + 1
        if any(r and re.search(r"sub-?total", r[0], re.I) for r in body):
            continue
        money = []
        for col in range(1, len(rows[end])):
            name = head[col] if col < len(head) else f"column {col + 1}"
            if NON_SUM_COL.search(str(name)):
                continue
            total = keyed_number(rows[end][col])
            cells = [keyed_number(r[col]) if col < len(r) else None for r in body]
            if total is None or not body or any(c is None for c in cells):
                continue
            is_money = bool(re.search(r"usd|cost|amount|price|\$|eur|gbp|labou?r|material", str(name), re.I))
            if differs(sum(cells), total):
                note(
                    path, f"{label}{where}the Total row gives {name} = {total:g}, but the rows above it add up to"
                    f" {sum(cells):g}; confirm whether rounding or adjustments explain it, or compute the total from the rows")
            if is_money:
                money += [abs(c) for c in cells if c]
        big = [m for m in money if m >= 1000]
        if len(big) >= 4 and sum(m % 100 == 0 for m in big) >= 0.7 * len(big):
            note(path, f"{label}{where}most cost amounts are round lump sums ({', '.join(f'{m:g}' for m in big[:4])}):"
                 " compute each line as quantity x unit price from the project's price documents and your own"
                 " schedule, so the ledger reproduces the selections")

_NON_ITEM_SUFFIX = re.compile(
    r"^(?:final|draft|rev\w*|v\d+|r\d+|old|new|copy|backup|tmp|temp|check|summary|report|total|totals|overview|basis|calc|calcs)$",
    re.I)

def _file_scope(where):
    part = where.split(" inside it")[0].strip()
    m_zip = re.match(r"^(.+?\.zip)\s+(.+)$", part, re.I)
    if m_zip:
        container, member = m_zip.group(1), m_zip.group(2)
        scope_dir = container + "!" + os.path.dirname(member)
        base = os.path.basename(member)
    else:
        scope_dir = os.path.dirname(part)
        base = os.path.basename(part)
    stem, ext = os.path.splitext(base)
    return scope_dir, stem, ext.lower()

def _is_item_token(tok):
    if _NON_ITEM_SUFFIX.match(tok):
        return False
    # Treat short codes (A, B, 1, 02), alphanumeric IDs (U1, C04), or ALL-CAPS short tags (CUP, ANNEX, LAB) as per-item ids;
    # keep lowercase prose words (materials, labor, estimate, ledger, prelim, issued, base, alt) comparable.
    return bool(len(tok) <= 2 or re.fullmatch(r"[A-Za-z]{0,3}\d+[A-Za-z]?", tok) or (tok.isupper() and len(tok) <= 8))

def _are_sibling_files(w1, w2):
    d1, s1, e1 = _file_scope(w1)
    d2, s2, e2 = _file_scope(w2)
    if not e1 or e1 != e2 or d1 != d2 or s1.lower() == s2.lower():
        return False
    p1, p2 = re.split(r"[_-]+", s1), re.split(r"[_-]+", s2)
    if len(p1) < 2 or len(p1) != len(p2) or [x.lower() for x in p1[:-1]] != [x.lower() for x in p2[:-1]]:
        return False
    return _is_item_token(p1[-1]) and _is_item_token(p2[-1])

def consistency():
    """Names keys that carry different values across non-sibling deliverables."""
    groups = {}
    for key, found in KEYVALS.items():
        groups.setdefault("total" if key in TOTAL_ALIASES else key, []).extend((key, w, v, u) for w, v, u in found)
    for key, found in sorted(groups.items()):
        places = {}
        for k, where, value, unit in found:
            places.setdefault(where, (k, value, unit))
        if len(places) < 2:
            continue
        place_items = list(places.items())
        n = len(place_items)
        parent = list(range(n))
        def _find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        def _pair_differs(idx1, idx2):
            (_, (_, v1, u1)), (_, (_, v2, u2)) = place_items[idx1], place_items[idx2]
            if u1 and u2 and u1 != u2:
                pair = _unit_pair(v1, u1, v2, u2)
                # converted to one unit, only the share tells: 3 mm and 0.5 in are under any fixed floor in metres
                return True if pair is None else abs(pair[0] - pair[1]) > 0.01 * max(abs(pair[0]), abs(pair[1]))
            return differs(v1, v2)
        for i in range(n):
            for j in range(i + 1, n):
                if _are_sibling_files(place_items[i][0], place_items[j][0]):
                    ri, rj = _find(i), _find(j)
                    if ri != rj:
                        parent[ri] = rj
        clusters = {}
        for i in range(n):
            clusters.setdefault(_find(i), []).append(i)
        # Drop multi-file sibling clusters whose members legitimately hold distinct per-item values.
        active = []
        for idxs in clusters.values():
            if len(idxs) >= 2 and any(_pair_differs(a, b) for a in idxs for b in idxs if a < b):
                continue
            active.append(idxs[0])
        if len(active) < 2:
            continue
        disagree = any(_pair_differs(active[i], active[j]) for i in range(len(active)) for j in range(i + 1, len(active)))
        if not disagree:
            continue
        kept_places = [place_items[i] for i in active]
        items = [val for _, val in kept_places]
        unit_diff = len({u for _, _, u in items}) > 1
        shown = "; ".join(f"{k} = {v:g}{(' ' + u) if u else ''} in {w}" for w, (k, v, u) in kept_places[:5])
        keys = {k for k, _, _ in items}
        exact = len(keys) == 1 and "_" in next(iter(keys)) and not unit_diff
        what = (f"the deliverables disagree on {key}: {shown}. Compute every file from the same data"
                " (one script), so declared totals equal the values recomputed from the selections")
        if exact:
            problems.append(what)
        else:
            notes.append("CHECK: " + what)

SHEET_ERROR = re.compile(r"#(?:REF!|N/A|NAME\?|VALUE!|DIV/0!|NUM!|NULL!|SPILL!|CALC!|FIELD!|CONNECT!)")
_SOFFICE_USED = [0]

def _soffice_recalc_check(path, label, data, orig_sheets_xml):
    """Recalculate workbook with headless LibreOffice if available, flagging formula errors & stale cached values."""
    import shutil, subprocess, tempfile
    if _SOFFICE_USED[0] >= 3 or len(data) > 15_000_000:
        return
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return
    _SOFFICE_USED[0] += 1
    try:
        with tempfile.TemporaryDirectory(prefix="ple_lo_") as td:
            src = os.path.join(td, "in.xlsx")
            with open(src, "wb") as f:
                f.write(data)
            out_dir = os.path.join(td, "out")
            os.makedirs(out_dir, exist_ok=True)
            res = subprocess.run(
                [soffice, "--headless", f"-env:UserInstallation=file://{td}/profile", "--convert-to", "xlsx", "--outdir", out_dir, src],
                env={**os.environ, "HOME": td}, capture_output=True, timeout=60)
            recalc = os.path.join(out_dir, "in.xlsx")
            if res.returncode != 0 or not os.path.isfile(recalc):
                return
            with zipfile.ZipFile(recalc) as rz:
                errs, stale = set(), []
                for n in sorted(x for x in rz.namelist() if re.match(r"xl/worksheets/[^/]+\.xml$", x)):
                    rxml = rz.read(n).decode("utf-8", "replace")
                    rmap = {}
                    for attrs, inner in CELL.findall(rxml):
                        ref_m = re.search(r'\br="([A-Z]+\d+)"', attrs)
                        shown = re.findall(r"<(?:[\w.-]+:)?v(?:\s[^>]*)?>([^<]*)</(?:[\w.-]+:)?v>", inner)
                        val_s = "".join(shown).strip()
                        if re.search(r'\bt="e"', attrs) or (re.search(r'\bt="str"', attrs) and SHEET_ERROR.fullmatch(val_s)):
                            errs.add(val_s or "error")
                        if ref_m and val_s:
                            rmap[ref_m.group(1)] = val_s
                    oxml = orig_sheets_xml.get(n, "")
                    if oxml:
                        for attrs, inner in CELL.findall(oxml):
                            if "<f" not in inner:
                                continue
                            ref_m = re.search(r'\br="([A-Z]+\d+)"', attrs)
                            shown = re.findall(r"<(?:[\w.-]+:)?v(?:\s[^>]*)?>([^<]*)</(?:[\w.-]+:)?v>", inner)
                            if ref_m and shown and ref_m.group(1) in rmap:
                                ov, rv = as_value(shown[0].strip()), as_value(rmap[ref_m.group(1)])
                                if ov is not None and rv is not None and abs(ov - rv) > max(1e-4, 0.01 * max(abs(ov), abs(rv))):
                                    stale.append(f"{os.path.basename(n)[:-4]}!{ref_m.group(1)} ({ov:g} cached vs {rv:g} recalc)")
                if errs:
                    real_errs = sorted(e for e in errs if e != "#NAME?")
                    if real_errs:
                        report(path, label + f"LibreOffice recalculation produced formula error(s): {', '.join(real_errs[:6])}")
                    if "#NAME?" in errs:
                        note(path, label + "LibreOffice recalculation produced #NAME? (may reflect newer spreadsheet functions unsupported by LibreOffice; verify formula names in Excel)")
                if stale:
                    note(path, label + f"{len(stale)} stale cached formula value(s): {', '.join(stale[:5])}")
    except Exception:
        return

def _template_match(name, path):
    base = os.path.basename(name or path).lower()
    stem, ext = os.path.splitext(base)
    for tdir in ("templates", "template"):
        full = os.path.join(TASK_ROOT, tdir)
        if not os.path.isdir(full):
            continue
        cands = [os.path.join(full, f) for f in os.listdir(full) if os.path.isfile(os.path.join(full, f)) and f.lower().endswith(ext)]
        exact = [p for p in cands if os.path.basename(p).lower() == base]
        if exact:
            return exact[0]
        by_stem = [p for p in cands if stem and (stem in os.path.splitext(os.path.basename(p))[0].lower() or os.path.splitext(os.path.basename(p))[0].lower() in stem)]
        if len(by_stem) == 1:
            return by_stem[0]
    return None

def _check_template(path, name, ext, data, label, sheets=None):
    tpl = _template_match(name, path)
    if not tpl or os.path.abspath(tpl) == os.path.abspath(path):
        return
    norm = lambda s: re.sub(r"[\s_-]+", "", str(s).strip().lower())
    try:
        with zipfile.ZipFile(tpl) as tz:
            if ext in (".xlsx", ".xlsm") and sheets is not None:
                tsheets = xlsx_rows(tz)
                have = {norm(k): k for k in sheets}
                miss_s = [k for k in tsheets if norm(k) not in have]
                if miss_s:
                    note(path, f"{label}template {rel(tpl)} has sheet(s) not present in deliverable: {', '.join(miss_s[:8])}")
            elif ext in (".docx", ".docm"):
                def headings(zobj):
                    xml = zobj.read("word/document.xml").decode("utf-8", "replace")
                    out = []
                    for p in re.findall(r"<(?:[\w.-]+:)?p\b[^>]*>(.*?)</(?:[\w.-]+:)?p>", xml, re.S):
                        if re.search(r'pStyle[^>]+val="Heading', p, re.I):
                            t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", p))).strip()
                            if len(t) >= 3:
                                out.append(t)
                    return out
                th = headings(tz)
                with zipfile.ZipFile(io.BytesIO(data)) as dz:
                    dh = {norm(x) for x in headings(dz)}
                miss_h = [x for x in th if norm(x) not in dh]
                if th and miss_h:
                    note(path, f"{label}template {rel(tpl)} has heading(s) missing in deliverable: {', '.join(miss_h[:6])}")
    except Exception:
        return

NAME_ONLY = {".odt": ".docx", ".ods": ".xlsx", ".odp": ".pptx", ".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx",
             ".rtf": ".docx", ".pages": ".docx", ".numbers": ".xlsx", ".key": ".pptx"}
# what an editor of a guide specification is meant to resolve: note boxes, options in brackets, instructions
GUIDE = re.compile(r"(?m)^[ \t]*\*{3,}[^\n]*\n(?:[^\n]*\n){0,3}?[^\n]*\bNOTE:|(?!\[\d+\]\[\d+\])\[[^\]\n]{1,40}\][ \t]*\[[^\]\n]{1,40}\]"
                   r"|\[(?:select|insert|specify|retain|delete)\b[^\]\n]{0,80}\]"
                   r"|^[ \t]*(?:Retain|Delete|Include)\b[^\n]{0,80}\b(?:if|where)\b", re.I)

def guide_leftovers(path, text, label):
    # a specification by its headings, or because the task folder holds a guide specification to edit; the same for
    # text, DOCX and PDF: the reader sees no difference between them
    guided = any(re.search(r"(?i)guide[ _-]?spec|ufgs|masterspec", str(n)) for n in start_files)
    if guided or re.search(r"(?m)^\W*(?:SECTION \d\d ?\d\d ?\d\d|PART [123]\b)", text):
        left = [" ".join(m.group(0).split())[:60] for m in GUIDE.finditer(text)]
        if left:
            report(path, label + f"{len(left)} leftover(s) of a guide specification, to resolve or remove: {'; '.join(left[:4])}")

def check(path, data, name=""):
    ext = os.path.splitext(name or path)[1].lower()
    label = f"{os.path.basename(name)} inside it: " if name else ""
    if ext in NAME_ONLY and ext not in os.environ.get("CHECK_EXTS", "").split():
        report(path, label + f"a {ext} file is listed only by its name and size: deliver {NAME_ONLY[ext]} instead")
    if ext in (".csv", ".txt", ".md", ".json") and (data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\0" in data[:4000]):
        report(path, label + "the text is not UTF-8 (it holds NUL bytes, as UTF-16 does): write UTF-8")
        return
    if not data.strip():
        report(path, label + "the file is empty")
    elif ext in OFFICE:
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            z.getinfo(OFFICE[ext])
        except (zipfile.BadZipFile, KeyError):
            report(path, label + f"not a real {ext} file")
            return
        contents = z.infolist()
        if len(contents) > MAX_MEMBERS or any(i.file_size > MAX_BYTES for i in contents) or sum(i.file_size for i in contents) > MAX_BYTES * 2:
            unknown.append(f"UNKNOWN: {rel(path)}: {label}{ext} package exceeds bounded member inspection limits")
            return
        bad_crc = z.testzip()
        if bad_crc:
            report(path, label + f"{ext} package has a bad CRC in {bad_crc}")
            return
        xml = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                      if re.match(r"(word/(document|header\d*|footer\d*|footnotes|endnotes|comments)|xl/(sharedStrings|worksheets/[^/]+|comments\d*)|ppt/(slides|notesSlides)/[^/]+)\.xml$", n))
        if ext in (".xlsx", ".xlsm"):
            errors, no_value, has_formula, orig_xml = set(), 0, False, {}
            for n in z.namelist():
                if re.match(r"xl/worksheets/[^/]+\.xml$", n):
                    sxml = z.read(n).decode("utf-8", "replace")
                    orig_xml[n] = sxml
                    for attrs, inner in CELL.findall(sxml):
                        if "<f" in inner:
                            has_formula = True
                        shown = re.findall(r"<(?:[\w.-]+:)?v(?:\s[^>]*)?>([^<]*)</(?:[\w.-]+:)?v>", inner)
                        if re.search(r'\bt="e"', attrs) or re.search(r'\bt="str"', attrs) and SHEET_ERROR.fullmatch("".join(shown).strip()):
                            errors.update(shown)
                        elif uncalculated(attrs, inner):
                            no_value += 1
            if errors:
                report(path, label + f"spreadsheet error values: {', '.join(sorted(errors)[:5])}")
            if no_value and FORMULAS == "wanted":
                note(path, label + f"{no_value} formula cell(s) have no stored value. The task asks for formulas, so"
                     " keep them; let soffice recalculate and save the file where it is installed, else run"
                     f" python3 {values_tool()} FILE.xlsx, so that each formula also holds its value")
            elif no_value and FORMULAS != "accepted":
                report(path, label + f"{no_value} formula cell(s) have no stored value, so a program that reads"
                       " the file without calculating sees them empty; write the computed values unless the"
                       " task needs live formulas")
            if CONTENT and has_formula and ext == ".xlsx":
                _soffice_recalc_check(path, label, data, orig_xml)
            if CONTENT:
                sheets = xlsx_rows(z)
                remember(path, label, sheet_pairs(sheets))
                for sheet, rows in sheets.items():
                    totals_check(path, label, f"sheet {sheet}: ", rows)
                check_workbook_schema(path, name, sheets, label)
                _check_template(path, name, ext, data, label, sheets)
                is_reg_book = "register" in os.path.basename(name or path).lower()
                for sheet, rows in sheets.items():
                    repeated_rows(path, label, rows, f"sheet {sheet}: ")
                    if CONTENT:
                        TABLES.append((path, label, f"sheet {sheet}: ", rows[:5000]))
                    if REGISTER_AUDIT and not NON_REG_SHEET.match(sheet.strip()) and (
                        is_reg_book or "register" in sheet.lower() or is_register_table(rows)):
                        audit_register_rows(path, rows, f"{label}sheet {sheet}: ")
        if ext in (".xlsx", ".xlsm") and "xl/workbook.xml" in z.namelist() and re.search(
                r'<(?:\w+:)?sheet\b[^>]*\bstate="(?:hidden|veryHidden)"', z.read("xl/workbook.xml").decode("utf-8", "replace")):
            note(path, label + "the workbook holds hidden sheets: whoever opens it does not see what is on them")
        if ext in (".xlsx", ".xlsm") and any(n.startswith("xl/externalLinks/") for n in z.namelist()):
            note(path, label + "the workbook takes values from another file, which whoever opens it does not have")
        if CONTENT and ext in (".docx", ".docm"):
            raw = z.read("word/document.xml").decode("utf-8", "replace")
            # Namespace prefixes are aliases, not document validity criteria.
            # Inspect paragraph text regardless of the chosen prefix; never
            # reject an otherwise valid document merely because it uses ns0:.
            body = re.sub(r"<[^>]+>", "", re.sub(r"</(?:\w+:)?p>", "\n", raw))
            short_report(path, label, html.unescape(body), 0, "document")
            guide_leftovers(path, html.unescape(body), label)
            remember(path, label, text_pairs(html.unescape(body)))
            _check_template(path, name, ext, data, label)
        check_text(label, path, html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</(?:(?:[\w.-]+:)?p|si|c)>", "\n", xml))))
    elif ext == ".ifc":
        check_ifc(path, data.decode("utf-8", "replace"), label)
    elif ext == ".dxf":
        check_dxf(path, data, label)
    elif ext == ".py":
        check_py(path, data, label)
    elif ext == ".pdf":
        if not data.startswith(b"%PDF") or b"%%EOF" not in data[-2048:]:
            report(path, label + "not a complete PDF file")
        elif CONTENT:
            text, pages = pdf_text(data)
            short_report(path, label, text, pages, "PDF")
            if text:
                check_text(label, path, text)
                guide_leftovers(path, text, label)
                remember(path, label, text_pairs(text))
    elif ext in TEXT:
        text = data.decode("utf-8", "replace")
        if ext == ".json":
            try:
                json.loads(text)
            except ValueError as exc:
                report(path, label + f"invalid JSON: {exc}")
        check_text(label, path, text)
        if ext in (".md", ".txt"):
            guide_leftovers(path, text, label)
        if CONTENT and ext != ".csv":
            remember(path, label, text_pairs(text))
        if ext == ".csv":
            check_csv(path, text, label)
            rows = list(csv.reader(io.StringIO(text)))[:5000]
            if CONTENT:
                totals_check(path, label, "", rows)
                remember(path, label, sheet_pairs({"": rows}))
            if CONTENT:
                TABLES.append((path, label, "", rows))
            if REGISTER_AUDIT and ("register" in os.path.basename(name or path).lower() or is_register_table(rows)):
                audit_register_rows(path, rows, label)

BASIS = os.environ.get("CHECK_BASIS")
if BASIS:  # only the list of requirements that the worker writes before it designs, audited as its register
    with open(BASIS, encoding="utf-8", errors="replace") as f:
        lines = [row for row in csv.reader(f, delimiter="\t") if any(c.strip() for c in row)]
    if not lines:
        print(json.dumps([f"{BASIS}: requirements.tsv is empty"]), file=REPORT_STDOUT)
        sys.exit(1)
    heads = [h.strip().lower() for h in lines[0]]
    doc_idx = next((i for i, h in enumerate(heads) if re.match(r"^(?:document|source|doc)(?:_name|_file|\b)", h)
                    and not re.match(r"^doc(?:ument)?_?id\b", h)), 0)
    canon_docs = set()
    for row in lines[1:]:
        cell = row[doc_idx].strip() if doc_idx < len(row) else ""
        if not cell:
            continue
        paths = cited_paths(cell)
        canon_docs.add(min(paths) if paths else re.sub(r"[^a-z0-9]+", "", cell.lower()))
    note(BASIS, f"{len(lines) - 1} lines from {len(canon_docs)} documents")
    has_doc = any(re.match(r"^(?:document|source|doc)\b", h) and not re.match(r"^doc(?:ument)?_?id\b", h) for h in heads)
    has_clause = any(re.match(r"^(?:clause|section|ref|reference)\b", h) for h in heads)
    if len(lines) < 2 or not has_doc or not has_clause:
        note(BASIS, "the first line is to name the columns, separated by tabs: document, clause, requirement, value, applies_to,"
                    " with one requirement on each line below it")
    audit_register_rows(BASIS, lines, "", early=int(os.environ.get("CHECK_BASIS_LOOK") or 1))
    extra_p = [f"UNKNOWN: {len(problems) - 40} additional faults were omitted from the bounded report"] if len(problems) > 40 else []
    more_n = [f"CHECK: ... and {len(notes) - 12} more note(s)"] if len(notes) > 12 else []
    print(json.dumps(notes[:1] + problems[:40] + extra_p + notes[1:12] + more_n), file=REPORT_STDOUT)
    sys.exit(0)

changed = []
for folder, dirs, files in os.walk(root):
    dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}]
    for f in files:
        path = os.path.join(folder, f)
        if os.path.islink(path):
            if os.lstat(path).st_mtime > since:
                report(path, "is a link, not a regular file")
        elif os.path.getmtime(path) > since or moved_in(path):
            changed.append(path)

untouched = []
for wanted in named:
    path = os.path.join(root, wanted)
    if os.path.isfile(path) and not os.path.islink(path) and path not in changed:
        untouched.append(path)
        was = start_files.get(listed_name(path))
        if os.path.getsize(path) == 0:
            report(path, "the file is empty; the task names it as a deliverable")
        elif was and os.path.getsize(path) == was[0] and was[1] == digest(path):
            report(path, "is identical to the starter file the task shipped with; the task names it as a"
                   " deliverable, so write the real content (or leave it if it truly needs no change)")

by_name = {}
for path in changed:
    by_name.setdefault(os.path.basename(path), []).append(path)
named_first = lambda p: (0 if any(p.endswith("/" + n) or os.path.basename(p) == os.path.basename(n) for n in named) else 1, p)
ordered = sorted(changed + [p for p in untouched if os.path.getsize(p)], key=named_first)
unknown = []
# Capture excludes oversized changed files even if the grader's live-container
# hook can still see them. Report this as a fault before any bounded read.
exportable = list(dict.fromkeys(ordered))
for path in exportable:
    size = os.path.getsize(path)
    if size > EXPORT_FILE_BYTES:
        report(path, f"{size:,} bytes exceeds the artifact export limit of {EXPORT_FILE_BYTES:,} bytes;"
               " it will be omitted from submitted files. Rebuild the package without self-inclusion or unnecessary data")
total_export = sum(os.path.getsize(path) for path in exportable if os.path.getsize(path) <= EXPORT_FILE_BYTES)
if total_export > EXPORT_TASK_BYTES:
    problems.append(f"changed artifacts total {total_export:,} bytes, above the task export limit of"
                    f" {EXPORT_TASK_BYTES:,} bytes; remove scratch files from the workspace and retain only deliverables")
if len(ordered) > MAX_FILES:
    unknown.append("UNKNOWN: %d files were not inspected (only the first %d are): %s" % (len(ordered) - MAX_FILES, MAX_FILES, ", ".join(rel(p) for p in ordered[MAX_FILES:MAX_FILES + 4])))
for path in ordered[:MAX_FILES]:
    if not path.lower().endswith(".zip"):
        if os.path.getsize(path) > MAX_BYTES:
            unknown.append("UNKNOWN: %s is over %d MB and was not inspected" % (rel(path), MAX_BYTES // 1_000_000))
            continue
        with open(path, "rb") as f:
            data = f.read()
        check_safely(path, data)
        continue
    try:
        # Seek to the central directory instead of reading a multi-gigabyte
        # partial/self-including zip into memory. Member reads stay bounded.
        z = zipfile.ZipFile(path)
        everyone = [i for i in z.infolist() if not i.is_dir()]
        members = everyone[:MAX_MEMBERS]
        if len(everyone) > MAX_MEMBERS:
            unknown.append("UNKNOWN: %s has %d files and only the first %d were inspected" % (rel(path), len(everyone), MAX_MEMBERS))
        inflated = 0
        for info in members:
            # A small compressed archive can otherwise make the bounded checker
            # allocate gigabytes before it can return UNKNOWN.
            if info.file_size > MAX_BYTES or inflated + info.file_size > MAX_BYTES * 2:
                unknown.append("UNKNOWN: %s member %s was not inspected (uncompressed size limit)" % (rel(path), info.filename))
                continue
            inflated += info.file_size
            try:
                inside = z.read(info)
            except Exception as exc:
                report(path, f"{info.filename} inside it cannot be read: {str(exc)[:80]}")
                continue
            base = os.path.basename(info.filename)
            loose = by_name.get(base, [])
            exact = [p for p in loose if ("/" + os.path.relpath(p, root)).endswith("/" + info.filename)]
            same_dir = [p for p in loose if os.path.dirname(p) == os.path.dirname(path)]
            if exact:
                loose = exact
            elif "/" in info.filename:
                loose = [p for p in same_dir if info.filename.startswith(("output/", "outputs/", "submission/"))]
            elif same_dir:
                loose = same_dir
            if len(loose) > 1:
                unknown.append("UNKNOWN: %s member %s has multiple same-named loose files; freshness comparison is ambiguous" % (rel(path), info.filename))
                loose = []
            if loose and all(os.path.getsize(p) != len(inside) or digest(p) != hashlib.sha256(inside).hexdigest() for p in loose):
                report(path, f"its copy of {base} differs from the current file; rebuild the zip")
                check_safely(path, inside, info.filename)
            elif not loose:
                check_safely(path, inside, info.filename)
            if info.filename.lower().endswith(".zip"):
                inner_preview = ""
                try:
                    with zipfile.ZipFile(io.BytesIO(inside)) as nz:
                        inames = [x for x in nz.namelist() if not x.endswith("/")]
                        inner_preview = f" ({len(inames)} file(s): {', '.join(inames[:8])}{', ...' if len(inames) > 8 else ''})"
                except Exception:
                    pass
                unknown.append("UNKNOWN: %s nested archive %s was not recursively inspected%s" % (rel(path), info.filename, inner_preview))
        # Layout is cheap to inspect for every entry, even when content is capped.
        check_zip_layout(path, z, everyone)
        if CONTENT:
            spec = SPEC.get(os.path.normpath(path))
            if spec:
                check_zip_spec(path, [i.filename for i in everyone], spec)
            else:
                check_zip_nesting(path, [i.filename for i in everyone])
        if not members:
            report(path, "the zip is empty")
        z.close()
    except Exception as exc:
        report(path, f"not a readable zip: {exc}")

ID_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+#-]{0,23}$")

def words(header):
    out = set()
    for w in re.findall(r"[a-z]+", str(header).lower()):
        out.add(w[:-3] + "y" if w.endswith("ies") else w[:-1] if w.endswith("s") and not w.endswith("ss") else w)
    return out

def id_columns(rows, noun):
    """{header: its values} of the columns named for `noun` whose values look like IDs."""
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    for h in range(min(3, len(rows))):
        found = {}
        for i, name in enumerate(rows[h]):
            if noun in words(name):
                vals = [str(r[i]).strip() for r in rows[h + 1:] if i < len(r) and str(r[i]).strip()]
                ids = [v for v in vals if ID_VALUE.match(v)]
                if vals and len(ids) >= 0.8 * len(vals):
                    found[str(name).strip()] = {v.upper() for v in ids}
        if found:
            return found
    return {}

def coverage():
    """Each output table's ID column against the source table that lists the same items.

    A note, never a fault: the source may list items the task leaves out of scope.
    """
    sources, seen, walked = [], 0, 0
    fresh = set(changed)
    for folder, dirs, files in os.walk(TASK_ROOT):
        walked += len(files)
        if walked > 20000 or seen >= 60:
            break
        dirs[:] = sorted(d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}
                         and not (folder == TASK_ROOT and d in {"output", "outputs", "submission"}))
        for f in sorted(files):
            p = os.path.join(folder, f)
            if (not f.lower().endswith((".csv", ".xlsx")) or p in fresh or os.path.islink(p)
                    or os.path.getsize(p) > 5_000_000 or seen >= 60):
                continue
            seen += 1
            try:
                if f.lower().endswith(".csv"):
                    with open(p, encoding="utf-8", errors="replace") as fh:
                        sources.append((p, "", list(csv.reader(fh))[:5000]))
                else:
                    sources += [(p, sheet, rows[:5000]) for sheet, rows in xlsx_rows(zipfile.ZipFile(p)).items()]
            except Exception:
                continue
    for noun in ENTITIES:
        listed = [(p, sheet, h, vals) for p, sheet, rows in sources
                  for h, vals in id_columns(rows, noun).items() if len(vals) >= 3]
        if not listed:
            continue
        for path, label, where, rows in TABLES:
            for header, have in id_columns(rows, noun).items():
                best = max(listed, key=lambda s: (len(have & s[3]) / len(s[3]), len(have & s[3])))
                hit = have & best[3]
                place = rel(best[0]) + (f" sheet {best[1]}" if best[1] else "") + f" ({best[2]})"
                if hit and hit != best[3]:
                    left = sorted(best[3] - have)
                    note(path, f"{label}{where}column {header} has {len(hit)} of the {len(best[3])} {noun} IDs listed in"
                         f" {place}; not in it: {', '.join(left[:10])}{', ...' if len(left) > 10 else ''}."
                         f" The task asks for one row per {noun}: add the others, or confirm they are out of scope")
                elif not hit and len(have) >= 3:
                    same = [s for s in listed if words(s[2]) == words(header)]
                    if same:
                        src = max(same, key=lambda s: len(s[3]))
                        place = rel(src[0]) + (f" sheet {src[1]}" if src[1] else "") + f" ({src[2]})"
                        note(path, f"{label}{where}none of the {len(have)} IDs in column {header} appear in {place},"
                             f" which lists {', '.join(sorted(src[3])[:6])}{', ...' if len(src[3]) > 6 else ''};"
                             " use the project's own IDs unless the task defines others")

if ENTITIES and TABLES:
    try:
        coverage()
    except Exception as exc:
        unknown.append(f"UNKNOWN: the item coverage check failed: {str(exc)[:80]}")

# --- a line that one table gives by its points, and what another table lists along it
PAIR = r"\(?\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)(?:\s*[, ]\s*-?\d+(?:\.\d+)?)?\s*\)?"
LINE_CELL = re.compile(rf"\s*\[?\s*{PAIR}(?:\s*(?:;|\||->|\u2192|,(?=\s*\())\s*{PAIR})+\s*;?\s*\]?\s*")
AXIS = re.compile(r"(?i)(?:start|pos\w*|coord\w*|loc\w*)?[\s_]*([xy])(?:[\s_(\[]*(?:ft|feet|in|mm|cm|m|coord\w*)[\s)\]]*)?")
def points_on_lines():
    """Names what lies on a line of its item where the line itself has no point: a reader of the line alone takes that stretch for one piece."""
    lines = {}
    for path, label, where, rows in TABLES:
        for row in rows[1:]:
            name = next((c for c in map(str.strip, map(str, row)) if c), "").lower()
            for cell in (" ".join(str(c).split()) for c in row):  # a long run of blanks would hold the pattern up
                if 7 <= len(cell) <= 5000 and LINE_CELL.fullmatch(cell):
                    points = [(float(a), float(b)) for a, b in re.findall(PAIR, cell)]
                    lines.setdefault(name, []).append((where.rstrip(": ") or os.path.basename(label.split(" inside it")[0]) or rel(path), points))
    told = set()
    for path, label, where, rows in TABLES if lines else []:
        at = {}
        for i, h in enumerate(rows[0] if rows else []):
            m = AXIS.fullmatch(str(h).strip())
            if m:
                at.setdefault(m[1].lower(), i)
        if set(at) != {"x", "y"}:
            continue
        beside = {}
        for row in rows[1:]:
            cells = [str(c).strip() for c in row]
            item = next((c for c in cells if c.lower() in lines), None)
            try:
                x, y = float(cells[at["x"]]), float(cells[at["y"]])
            except (ValueError, IndexError):
                continue
            if item is None:
                continue
            gaps, near = [], False
            for place, points in lines[item.lower()]:
                close = 1e-3 * sum(math.dist(a, b) for a, b in zip(points, points[1:]))
                near = near or min(math.dist((x, y), p) for p in points) <= close
                for a, b in zip(points, points[1:]):
                    size = math.dist(a, b)
                    along = ((x - a[0]) * (b[0] - a[0]) + (y - a[1]) * (b[1] - a[1])) / size ** 2 if size else 0
                    if 0 < along < 1 and math.dist((x, y), (a[0] + along * (b[0] - a[0]), a[1] + along * (b[1] - a[1]))) <= close:
                        gaps.append((size, place))
            if gaps and not near:
                own = next((c for c in cells if c and c != item), f"{x:g}, {y:g}")
                beside.setdefault(item, []).append((own, *max(gaps)))
        for item, found in beside.items():
            names = ", ".join(n for n, _, _ in found[:6]) + (", ..." if len(found) > 6 else "")
            if (item, names) in told:
                continue  # the same table once more, beside its zip
            told.add((item, names))
            size, place = max((s, p) for _, s, p in found)
            note(path, f"{label}{where}{len(found)} point(s) of {item} ({names}) lie on the line that {place} gives for it, and are no points of that line."
                 f" A reader who goes by the line alone takes its {size:g} for one piece. Give the line a point at each of them that divides it"
                 " (a support, pole, joint or structure)")

if CONTENT and TABLES:
    try:
        points_on_lines()
    except Exception as exc:
        unknown.append(f"UNKNOWN: the comparison of lines with the points on them failed: {str(exc)[:80]}")

if CONTENT and KEYVALS:
    try:
        consistency()
    except Exception as exc:
        unknown.append(f"UNKNOWN: the cross-file consistency check failed: {str(exc)[:80]}")

if CONTENT:
    named_set = {os.path.basename(n).lower() for n in named}
    stray = []
    for p in changed:
        relp = os.path.relpath(p, TASK_ROOT)
        if "/" in relp or relp.startswith(".."):
            continue
        bn = os.path.basename(p).lower()
        if bn not in named_set and (bn.endswith((".tmp", ".bak")) or re.match(r"^(?:test_|tmp_).*\.py$", bn)):
            stray.append(relp)
    if stray:
        note(TASK_ROOT, f"stray scratch file(s) in workspace root outside output/: {', '.join(sorted(stray)[:8])}")

if not changed:
    problems.append("no file was created or changed in the workspace")
if len(problems) > 40:
    unknown.insert(0, "UNKNOWN: %d additional faults were omitted from the bounded report" % (len(problems) - 40))
more_notes = [f"CHECK: ... and {len(notes) - 12} more note(s)"] if len(notes) > 12 else []
print(json.dumps(problems[:40] + unknown[:10] + notes[:12] + more_notes), file=REPORT_STDOUT)
'''


NAMED = re.compile(r"(?<![\w/.-])((?:output|outputs|submission)/[\w./-]*\w\.\w{1,5})(?![\w/-])")
# "one row per circuit and stage", "one record for each foundation": the items a table is to list
ENTITY = re.compile(r"\bone\s+(?:\w+\s+)?(?:row|line|record|entry)\s+(?:per|for\s+each|for\s+every)\s+\**([A-Za-z][A-Za-z -]{1,40})", re.I)
ENTITY_END = re.compile(r"(?<!\s)\s+(?:and|or|per|in|on|of|for|from|with|at|to|that|which|whose|where|across)\b|(?<!\s)\s+[-\u2014\u2013]|[,;:.()*`\u2014\u2013]")

# words that end the item's name ("one row per requirement you applied"), and words too general to name items
ENTITY_CUT = {"you", "we", "they", "it", "that", "which", "who", "whose", "where", "when", "as", "is", "are", "be",
              "the", "a", "an", "used", "applied", "listed", "given", "shown", "found", "named", "required"}
ENTITY_GENERIC = {"row", "line", "record", "entry", "type", "kind", "value", "set", "step", "case", "time", "unit",
                  "each", "every", "one", "page", "sheet", "file", "column", "field"}


def entity_nouns(instruction: str) -> list[str]:
  """The items the task asks one row each for: "one row per circuit and stage" gives circuit."""
  nouns = []
  for m in ENTITY.finditer(instruction or ""):
    phrase = ENTITY_END.split(m.group(1), 1)[0]
    found = []
    for word in re.findall(r"[A-Za-z]+", phrase):
      if word.lower() in ENTITY_CUT:
        break
      found.append(word.lower())
    if not found:
      continue
    noun = found[-1]
    noun = noun[:-3] + "y" if noun.endswith("ies") else noun[:-1] if noun.endswith("s") and not noun.endswith("ss") else noun
    if len(noun) >= 3 and noun not in ENTITY_GENERIC and noun not in nouns:
      nouns.append(noun)
  return nouns[:12]


def named_files(instruction: str) -> list[str]:
  """Returns the files under an output folder that the instruction names."""
  return sorted(set(NAMED.findall(instruction)))[:30]


def workbook_specs(instruction: str) -> dict[str, dict]:
  """Explicit workbook sheet/header contracts in the instruction, not inferred engineering rules.

  Recognises a ``sheet | columns`` table, ``Sheet `name`:`` plus a fenced
  comma-separated header, and sheet bullets with a comma-separated code span.
  Ambiguous prose or a name with no stated header is left for the worker.
  """
  books = list(re.finditer(r"`([^`\n]+\.xlsx)`", instruction, re.I))
  out: dict[str, dict] = {}

  _INPUT_XLSX = re.compile(r"\b(?:read|open|from|using|input|template|blank|reference|source|provided|given|supplied|existing|see)\b[^.;\n]{0,60}$", re.I)
  _OUTPUT_XLSX = re.compile(r"\b(?:write|create|build|deliver|produce|output|save|generate|submit)\b[^.;\n]{0,60}$", re.I)

  def book_before(pos: int) -> str:
    prior = []
    for m in books:
      if m.start() >= pos:
        continue
      raw = m.group(1)
      low = raw.lower()
      before = instruction[max(0, m.start() - 80):m.start()]
      is_input_path = bool(re.search(r"(?:^|/)(?:input|inputs|data|ref|reference|references|template|templates|source|sources)/", low))
      is_input_verb = bool(_INPUT_XLSX.search(before)) and not bool(_OUTPUT_XLSX.search(before[-40:]))
      if is_input_path or (is_input_verb and not low.startswith(("output/", "outputs/", "submission/"))):
        continue
      prior.append(m)
    return posixpath.basename(prior[-1].group(1)).lower() if prior else ""

  def columns(text: str) -> list[str]:
    quoted = re.findall(r"`([^`\n]+)`", text)
    if len(quoted) >= 2 and all(re.fullmatch(r"[\w ()/%$.-]+", v) for v in quoted):
      return quoted
    values = [v.strip().strip("`*").strip() for v in re.split(r",|\s+·\s+", text)]
    return values if len(values) >= 2 and all(re.fullmatch(r"[\w ()/%$.-]+", v) for v in values) else []

  def add(pos: int, sheet: str, header: str, prose: str):
    book, cols = book_before(pos), columns(header)
    if not book or not cols:
      return
    # A layout rule ('one record per row') supplies no minimum row count.
    # Conditional logs may also be legitimately empty, regardless of the
    # sheet's name. Require data only for an explicit unconditional entity rule.
    data = False
    row_rule = re.compile(r"\bone\s+(?:row|record|line)\s+(?:per|for each)\s+(?:(?:the|each|every)\s+)?([A-Za-z]+)", re.I)
    for rule in row_rule.finditer(prose):
      entity = rule.group(1).lower().rstrip("s")
      tail = re.split(r"[.;\n]", prose[rule.end():], maxsplit=1)[0]
      conditional = re.search(r"\bif\b|\b(?:where|when|as) applicable\b|\byou (?:find|identify|observe)\b|\b(?:found|identified|observed)\b", tail, re.I)
      if entity not in {"row", "record", "line", "entry", "cell", "header"} and not conditional:
        data = True
        break
    out.setdefault(book, {})[sheet.strip().strip("`*")] = {"columns": cols, "data": data}

  table = re.compile(r"^\s*\|\s*sheet\s*\|\s*columns\s*\|[^\n]*\n[^\n]*\n(?P<rows>(?:[ \t]*\|[^\n]+\n?)+)", re.I | re.M)
  for match in table.finditer(instruction):
    intro = instruction[max(0, match.start() - 450):match.start()]
    for line in match.group("rows").splitlines():
      cells = [c.strip() for c in line.strip().strip("|").split("|")]
      if len(cells) == 2:
        add(match.start(), cells[0], cells[1], intro + "\n" + cells[1])
  sheet = re.compile(r"\bSheet\s+`([^`\n]+)`\s*:\s*\n\s*```[^\n]*\n([^`]+)```", re.I)
  for match in sheet.finditer(instruction):
    tail = instruction[match.end():match.end() + 220]
    add(match.start(), match.group(1), match.group(2), tail)
  bullet = re.compile(r"^[ \t]*[-*+]\s+(?:\*\*)?`([^`\n]+)`(?:\*\*)?\s*:\s*([^\n]*(?:\n(?!\s*(?:[-*+]\s|\*\*\d|#{1,6}\s))[^\n]*)*)", re.M)
  for match in bullet.finditer(instruction):
    for span in re.findall(r"`([^`]+)`", match.group(2)):
      if columns(span):
        add(match.start(), match.group(1), span, match.group(2))
        break
  bold_bullet = re.compile(r"^[ \t]*[-*+]\s+\*\*([^*\n`]+)\*\*\s*:\s*([^\n]*(?:\n(?!\s*(?:[-*+]\s|\*\*\d|#{1,6}\s))[^\n]*)*)", re.M)
  for match in bold_bullet.finditer(instruction):
    if re.search(r"\bcolumns?\b", match.group(2), re.I):
      for span in re.findall(r"`([^`]+)`", match.group(2)):
        if columns(span):
          add(match.start(), match.group(1), span, match.group(2))
          break
  # A single named sheet followed by 'columns `a, b`'.
  single = re.compile(r"\bsheet\s+`([^`\n]+)`\s*,\s*columns\s+`([^`]+)`", re.I)
  for match in single.finditer(instruction):
    add(match.start(), match.group(1), match.group(2), instruction[match.end():match.end() + 160])
  return out


# --- what a zip the task asks for is to hold, read from the instruction's own words
ZIP_NAME = re.compile(r"(?<![\w./-])((?:/[\w.-]+)*/?(?:[\w.-]+/)*[\w.-]+\.zip)(?![\w/-])", re.I)
# the sentence that says what the zip holds
ZIP_HOLDS = re.compile(
    r"\bcontain(?:s|ing)?\b|\bholding\b|\bcompris(?:es|ing)\b|\bconsist(?:s|ing)? of\b"
    r"|\bwith (?:these|the following|exactly)\b|\bincludes? (?:these|the following|exactly)\b", re.I)
ZIP_THEM = re.compile(r"\bzip (?:them|these|those|the (?:files|deliverables))\b", re.I)
NUMBER_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
    " seventeen eighteen nineteen twenty".split())}
COUNT = re.compile(
    r"\b(?:(exactly)\s+)?(?:(?:these|the|its|all)\s+)?(\d{1,2}|" + "|".join(NUMBER_WORDS)
    + r")\s+(?:(?!(?:reference|input|source|provided|supplied|existing|attached|downloaded|sample|example|original|previous|earlier|prior|other|additional|extra|separate|remaining|background|supporting|template)\b)\w+\s+)?(?:files|documents|deliverables|members)\b",
    re.I,
)
AT_ROOT = re.compile(r"\bat (?:its|the) (?:archive |zip )?root\b|\btop[- ]level\b|\barchive root\b|\bzip root\b"
                     r"|\bno enclosing folder\b|\bwithout (?:an? )?(?:enclosing |parent )?(?:folder|directory)\b", re.I)
PER_ITEM = re.compile(r"\bfor\s+(?:\*\*)?(?:each|every)\b|\bone (?:per|for each)\b", re.I)
# a numbered, bulleted, heading or table line whose first code span names a file
ITEM = re.compile(
    r"^[ \t]*(?P<mark>#{1,6}[ \t]+|[-*+][ \t]+|\|[ \t]*)?(?:\*\*[ \t]*)?(?:(?P<num>\d{1,2})[.)][ \t]*)?"
    r"(?:\*\*[ \t]*)?`(?P<name>[^`\n]+)`", re.M)
FILE_LIKE = re.compile(r"^[\w][\w .+()/-]*(?:\.[A-Za-z0-9]{1,5}|/)$")


def _member(name: str) -> str:
  name = name.strip().strip("*").strip()
  if not FILE_LIKE.match(name) or re.match(r"(?:\./)?(?:output|outputs|submission)/", name) or name.lower().endswith(".zip"):
    return ""
  return name.removeprefix("./")


def archive_specs(instruction: str) -> list[dict]:
  """What each zip the task asks for is to hold, as the instruction lists it.

  For each zip named in a sentence that says what it holds ("`output/submission.zip`
  containing exactly these five files", "Write these five files, then zip them to
  ..."), the file names in code spans that open the numbered items, bullets,
  headings or table rows of the list that sentence introduces (or that it sits
  in), or, without such a list, the names in the sentence itself.

  Returns:
    Dicts with zip (the path as written), members (file names; a name ending in
    / is a folder), count (the number the task states, or None), exact (it says
    exactly), root (the files go at the archive root), per_item (the names are
    patterns, one per item: only the layout is checked) and sure (the list and
    the task's wording agree, so a missing member is a fault, not a question).
  """
  items = []
  for m in ITEM.finditer(instruction):
    name = _member(m.group("name"))
    line = instruction[instruction.rfind("\n", 0, m.start("name")) + 1:].split("\n", 1)[0]
    if re.search(r"(?i)\boptional(?:ly)?\b|\bif present\b|\bif you (?:wish|want)\b", line):
      continue
    if name and (m.group("mark") or m.group("num")):
      items.append({"pos": m.start(), "end": m.end(), "num": int(m.group("num")) if m.group("num") else None,
                    "name": name})
  runs, run = [], []
  for item in items:
    if item["num"] is None:
      continue
    if item["num"] == 1:
      if run:
        runs.append(run)
      run = [item]
    elif run and item["num"] == run[-1]["num"] + 1:
      run.append(item)
    elif run:
      runs.append(run)
      run = []
  if run:
    runs.append(run)
  # Contiguous unnumbered blocks (markdown tables or bullet lists), so deliverable tables BEFORE "zip ..." pair cleanly
  blocks, blk = [], []
  for item in items:
    if item["num"] is not None:
      if blk:
        blocks.append(blk)
        blk = []
      continue
    if blk and not re.search(r"\n[ \t]*\n", instruction[blk[-1]["end"]:item["pos"]]):
      blk.append(item)
    else:
      if blk:
        blocks.append(blk)
      blk = [item]
  if blk:
    blocks.append(blk)
  specs: dict[str, dict] = {}
  for m in ZIP_NAME.finditer(instruction):
    zip_path = m.group(1)
    if zip_path in specs:
      continue
    para_start = max(instruction.rfind("\n\n", 0, m.start()), 0)
    para_end = instruction.find("\n\n", m.end())
    para_end = len(instruction) if para_end < 0 else para_end
    # without the zip name's own code span and bold marks
    after = re.sub(r"^[`*]+", "", instruction[m.end():min(para_end, m.end() + 400)])
    before = re.sub(r"[`*]+$", "", instruction[max(para_start, m.start() - 300):m.start()])
    if not (ZIP_HOLDS.search(after[:160]) or ZIP_THEM.search(before)):
      continue
    window = before + " " + after
    max_bytes = max_files = None
    for sm in re.finditer(r"(\d+(?:\.\d+)?)\s*(KiB|MiB|GiB|KB|MB|GB)(?:\s+uncompressed)?\b", after[:400], re.I):
      span_pre = after[max(0, sm.start() - 25):sm.end() + 20]
      if re.search(r"\b(?:at most|up to|max(?:imum)?|no more than|uncompressed|under|limit(?:ed)?)\b|<=", span_pre, re.I):
        unit = sm.group(2).lower()
        scale = (1024 if "i" in unit else 1000) ** ({"k": 1, "m": 2, "g": 3}[unit[0]])
        max_bytes = int(float(sm.group(1)) * scale)
        break
    files_lim = re.search(r"(?:\b(?:at most|up to|max(?:imum)?(?: of)?|no more than|limit(?:ed)? to)\b\s*(?:\d+(?:\.\d+)?\s*(?:KiB|MiB|GiB|KB|MB|GB)\s*(?:and|,)\s*)?|<=?\s*)(\d{1,5})\s+files\b", after[:400], re.I)
    if files_lim:
      max_files = int(files_lim.group(1))
    counts = [(NUMBER_WORDS.get(c.group(2).lower()) if not c.group(2).isdigit() else int(c.group(2)), bool(c.group(1)))
              for c in COUNT.finditer(after)]
    counts = [c for c in counts if c[0] and c[0] <= 40]
    if not counts and ZIP_THEM.search(before):
      counts = [(NUMBER_WORDS.get(c.group(2).lower()) if not c.group(2).isdigit() else int(c.group(2)), bool(c.group(1)))
                for c in COUNT.finditer(before) if re.match(r"(?:exactly\s+)?these\b", c.group(0), re.I)]
      counts = [c for c in counts if c[0] and c[0] <= 40]
    count = max((c[0] for c in counts), default=None)
    exact = any(e for _, e in counts) or bool(re.search(r"\bexactly\b", after[:200], re.I))
    anchor = m.end()
    # the numbered list the sentence introduces, or one it sits inside
    near = [r for r in runs if (r[0]["pos"] > anchor and r[0]["pos"] - anchor < 6000)
            or (r[0]["pos"] < anchor < r[-1]["pos"] + 1)]
    if count:
      near.sort(key=lambda r: (len(r) != count, abs(r[0]["pos"] - anchor)))
    else:
      near.sort(key=lambda r: abs(r[0]["pos"] - anchor))
    members, first_gap, later = [], None, []
    if near:
      members = [i["name"] for i in near[0]]
      first_gap = near[0][0]["pos"] - anchor
    else:
      # an unnumbered list right after the sentence, up to the first blank line between items
      after_blks = [b for b in blocks if b[0]["pos"] > anchor and b[0]["pos"] - anchor < 800]
      if after_blks:
        members = [i["name"] for i in after_blks[0]]
        first_gap = after_blks[0][0]["pos"] - anchor
      else:
        # fallback: numbered list or deliverable table BEFORE a later "zip" instruction
        before_cands = [r for r in runs + blocks if r[-1]["end"] <= m.start() and m.start() - r[-1]["end"] < 6000 and len(r) >= 2]
        if count:
          before_cands.sort(key=lambda r: (len(r) != count, m.start() - r[-1]["end"]))
        else:
          before_cands.sort(key=lambda r: m.start() - r[-1]["end"])
        if before_cands and (ZIP_THEM.search(before) or re.search(r"\b(?:above|deliverables?|following|these)\b", before, re.I)):
          members = [i["name"] for i in before_cands[0]]
          first_gap = m.start() - before_cands[0][-1]["end"]
    if not members:
      sentence = re.split(r"(?<=[.!?])\s|\n\n", after, maxsplit=1)[0]
      members = [n for n in (_member(x) for x in re.findall(r"`([^`\n]+)`", sentence)) if n]
      if len(members) <= 1 and para_end > m.end():
        more_m = [n for n in (_member(x) for x in re.findall(r"`([^`\n]+)`", after)) if n]
        if len(more_m) > len(members):  # the check drops those of them that the task folder held at the start
          members, later = more_m, [n for n in more_m if n not in members]
      first_gap = 0 if members else None
    members = list(dict.fromkeys(members))
    has_limit = max_bytes is not None or max_files is not None
    if not members and not AT_ROOT.search(window) and not has_limit:
      continue
    sure = bool(members) and ((count is not None and count == len(members))
                              or (count is None and first_gap is not None and first_gap < 800))
    specs[zip_path] = {"zip": zip_path, "members": members, "count": count, "exact": exact and sure,
                       "root": bool(AT_ROOT.search(window)), "per_item": bool(PER_ITEM.search(after[:200])),
                       "sure": sure}
    if later:
      specs[zip_path]["later"] = later
    if has_limit:
      specs[zip_path].update(max_bytes=max_bytes, max_files=max_files)
  return list(specs.values())


WORD_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
               "nine": 9, "ten": 10, "twelve": 12}


# "one wrong number makes the row count against the register", "a number that contradicts that clause, is a wrong row",
# "one row states one requirement"
WHOLE_ROW = re.compile(
    r"\b(?:one|any|an?|every|each) (?:single |wrong |contradict\w+ )?(?:number|figure|value)\b[^.;]{0,140}?"
    r"\b(?:makes?|is|counts?|spoils?|must be)\b[^.;]{0,90}?\brow\b(?! (?:per|for each))"
    r"|\b(?:one|a|each|every) row (?:states?|holds?|carries) (?:exactly |only )?one requirement\b"
    r"|\brow is credited with at most one\b"
    r"|\brow (?:with|that has|that holds) (?:any|one|a single|an?) (?:incorrect|wrong|contradict\w+) (?:value|number|figure|entry)\b[^.;]{0,60}?\bfails?\b", re.I)


PRECISION = re.compile(r"(?i)\bvoid(?:ed|s)?\b.{0,60}\bbelow\b|\bprecision\b.{0,40}\b(?:below|under|less than)\b"
                       r"|\b(?:fewer|less) than \d+ ?(?:%|percent)\b.{0,60}\brows?\b.{0,30}\bcorrect\b")


def register_rules(instruction: str) -> dict[str, int]:
  """What the task publishes about its register: the rows it reads, the clauses and numbers one row may carry, whether a
  row may name only one document, whether one wrong number costs the whole row, and whether the document cell is to hold
  a file name."""
  text = re.sub(r"\s+", " ", instruction or "")
  rules = {}
  if WHOLE_ROW.search(re.sub(r"[*`]", "", text)):
    rules["whole"] = 1
  if re.search(r"\b(?:document|source)(?:\s+column)?`?[^.;|]{0,60}\b(?:file ?names?|basenames?)\b(?! in brackets)", text, re.I):
    rules["file_names"] = 1
  if not re.search(r"\bno\s+(?:cap|limit)\s+on\s+(?:the\s+)?(?:number\s+of\s+)?(?:rows?|entries)\b", text, re.I):
    rows = re.search(
        r"\b(?:first|at most|only)\s+(\d{2,4})\s+(?:register\s+)?(?:rows?|entries|records)\s+(?:are|is|will be)\s+"
        r"(?:read|scanned|judged|scored|graded|counted|checked)\b"
        r"|\b(?:limited|capped)\s+to\s+(?:the\s+first\s+)?(\d{2,4})\s+(?:register\s+)?(?:rows?|entries|records)\b"
        r"|\b(?:at most|max(?:imum)?(?: of)?|up to)\s+(\d{2,4})\s+(?:register\s+)?(?:rows?|entries|records)\b",
        text, re.I)
    if rows:
      rules["rows"] = int(rows.group(1) or rows.group(2) or rows.group(3))
  sentences = re.split(r"(?<=[.;!?])\s+", text)
  if any(re.search(r"(?i)\b(?:register|matrix|rows?)\b", s) and PRECISION.search(s) for s in sentences):
    rules["precision"] = 1  # wrong rows cost the whole register: more of them are not asked for
  for sent in sentences:
    if not re.search(r"\b(?:row|rows|register|matrix|entry|entries|record)\b", sent, re.I):
      continue
    if re.search(r"\b(?:more than|at most|only) (?:one|a single) (?:\w+ )?document\b"
                 r"|\b(?:one|a single) (?:\w+ )?document (?:per|in (?:a|one|each|every)) (?:row|entry|line)\b", sent, re.I):
      rules["documents"] = 1
    for key, noun in (("clauses", "clauses"), ("numbers", "numbers")):
      if key in rules:
        continue
      for found in re.finditer(r"\b(?:at most|more than|no more than|up to)\s+(\w+)\s+" + noun + r"\b", sent, re.I):
        tail = sent[found.end():found.end() + 30]
        if re.match(r"\s+in\s+(?:the\s+)?(?:appendix|summary|memo|report|paragraph|section)\b", tail, re.I):
          continue
        word = found.group(1).lower()
        count = int(word) if word.isdigit() else WORD_COUNTS.get(word, 0)
        if count:
          rules[key] = count
          break
  return rules


_FORMULAS_WANTED = re.compile(r"\blive formulas?\b|\bmust (?:all |also )?(?:be|remain|stay)(?: \w+){0,2} formulas?\b", re.I)
# in a sentence about a spreadsheet only: "with the formula used" also asks for a line of a calculation
_FORMULAS_USED = re.compile(r"\b(?:must|shall|should|as|with|using|use|keep|enter|include|contains?|holds?)(?: \w+){0,3} formulas?\b", re.I)
_SPREADSHEET = re.compile(r"\b(?:cells?|columns?|sheets?|worksheets?|workbooks?|spreadsheets?|xlsx|excel)\b", re.I)
_FORMULAS_REFUSED = re.compile(r"\b(?:not|no|never|without|avoid|rather than|instead of)(?: \w+){0,2} formulas?\b", re.I)
# "no formula may return #REF!" is about errors, not about formulas as such
_FORMULAS_FAULTY = re.compile(
    r"\bformulas?\b[^.;]{0,40}(?:#(?:REF|N/A|NAME|VALUE|DIV|NUM)|\berrors?\b|\bbroken\b|\bhard.?coded\b|\buncalculated\b|\bexternal\b)", re.I)
# "do not paste values instead of formulas" and "never overwrite the formulas" ask for them
_FORMULAS_KEPT = re.compile(
    r"\b(?:not|no|never|avoid|cannot|without)\b[^.;,]{0,80}\b(?:rather than|instead of|in place of)(?: \w+){0,2} formulas?\b"
    r"|\b(?:not|never|without|avoid)(?: \w+)? (?:chang|overwrit|delet|remov|break|alter|replac|modif|edit|hard.?cod|flatten"
    r"|convert|touch|disturb|los)\w*(?: \w+){0,3} formulas?\b", re.I)
_UNCALCULATED_OK = re.compile(
    r"\bwithout (?:any )?(?:cached|stored|saved|calculated|computed) values? (?:is|are) (?:also )?(?:acceptable|accepted|allowed|fine|permitted)\b"
    r"|\b(?:evaluates|recalculates|calculates) the (?:formulas?|workbook|spreadsheet)\b", re.I)


def formula_rule(instruction: str, extra_text: str = "") -> str:
  """How the task wants calculated cells: "accepted" (formulas without stored values are fine), "wanted"
  (formulas are asked for), or "" (a program may read the stored values, so each cell needs one)."""
  combined = (instruction or "") + ("\n\n" + extra_text if extra_text else "")
  text = re.sub(r"[ \t*`]+", " ", combined.replace("_", "x"))  # a `total_usd` column is one word
  sentences = re.split(r"(?<=[.;!?])\s+|\n\s*\n", text)
  sentences = [" ".join(s.split()) for s in sentences if s.strip()]
  kept = [bool(_FORMULAS_KEPT.search(s)) for s in sentences]
  if any(_UNCALCULATED_OK.search(s) for s in sentences):
    return "accepted"
  refused = [bool(_FORMULAS_REFUSED.search(s) and not k and not _FORMULAS_FAULTY.search(s)) for s, k in zip(sentences, kept)]
  explicit_no_sheet = any(r and bool(_SPREADSHEET.search(s)) for r, s in zip(refused, sentences))
  live = any(k or (not r and bool(_FORMULAS_WANTED.search(s))) for s, k, r in zip(sentences, kept, refused))
  if live:
    return "wanted"
  if explicit_no_sheet:
    return ""
  wanted = any(not r and bool(_FORMULAS_USED.search(_FORMULAS_REFUSED.sub(" ", s)) and _SPREADSHEET.search(s))
               for s, r in zip(sentences, refused))
  return "wanted" if wanted else ""


def command(
    workdir: str, mark: str, instruction: str = "", audit: bool = True,
    task_root: str = "", content: bool = True, kept: bool = False, basis: str = "", look: int = 1,
    extra_text: str = "",
    asked_rules: dict[str, int] | None = None,
) -> str:
  """Returns the shell command that runs the checks in the task container.

  Args:
    workdir: The folder whose changed files are checked (the evaluator's).
    mark: The file whose time the task started at.
    instruction: The task text, for the files it names and the zips it lists.
    audit: Audit a delivered register against its sources.
    task_root: The task folder, when it is not `workdir`: the task's relative
      names resolve against it, and the report shows paths relative to it.
    content: Run the content checks (zip members, placeholder forms, repeated
      rows, near-empty reports, the items a table is to list one row each for).
    kept: Compare the register with what it held at the last run that had this set.
    basis: Audit only this file, the worker's own list of the requirements (tab-separated).
    look: The how many-th look at that file this is.
    extra_text: Additional task text (e.g. task.md) for formula_rule inspection.
  """
  def resolved(name: str) -> str:
    return name if name.startswith("/") or not task_root else posixpath.join(task_root, name)

  args = " ".join(
      shlex.quote(a)
      for a in [workdir, mark, START_MANIFEST, *(resolved(n) for n in named_files(instruction))]
  )
  env = f"CHECK_EXTS={shlex.quote(named_extensions(instruction + chr(32) + extra_text))} " + ("" if audit else "REGISTER_AUDIT=0 ") + ("CHECK_KEPT=1 " if kept else "") + (
      f"CHECK_BASIS={shlex.quote(basis)} CHECK_BASIS_LOOK={look} " if basis else "") + (
      f"CHECK_MAX_FILES={CHECK_MAX_FILES} CHECK_MAX_MB={CHECK_MAX_MB} CHECK_MAX_MEMBERS={CHECK_MAX_MEMBERS} "
      f"ARTIFACT_MAX_FILE_BYTES={ARTIFACT_MAX_FILE_BYTES} ARTIFACT_MAX_TASK_BYTES={ARTIFACT_MAX_TASK_BYTES} "
  )
  if task_root:
    env += f"CHECK_TASK_ROOT={shlex.quote(task_root)} "
  frule = formula_rule(instruction, extra_text)
  if frule:
    env += f"CHECK_FORMULAS={frule} "
  rules = {**(asked_rules or {}), **register_rules(instruction)} if audit else {}
  if rules:
    env += f"CHECK_REGISTER={shlex.quote(json.dumps(rules))} "
  if content:
    specs = [{**spec, "zip": resolved(spec["zip"])} for spec in archive_specs(instruction)]
    nouns = entity_nouns(instruction)
    books = workbook_specs(instruction)
    env += ("CHECK_CONTENT=1 " + (f"CHECK_SPEC={shlex.quote(json.dumps(specs))} " if specs else "")
            + (f"CHECK_WORKBOOKS={shlex.quote(json.dumps(books))} " if books else "")
            + (f"CHECK_ENTITIES={shlex.quote(json.dumps(nouns))} " if nouns else ""))
  return f"{env}python3 - {args} > {REPORT_PATH} <<'PLE_CHECKS'\n{SCRIPT}\nPLE_CHECKS"


def parse(data: bytes) -> list[str]:
  """Returns the problems in the report the script wrote."""
  text = data.decode("utf-8", "replace").strip()
  try:
    report = json.loads(text)
  except json.JSONDecodeError:
    # Read old captured reports whose optional PDF library printed a notice
    # ahead of valid JSON. Never discard arbitrary text or an earlier report.
    lines = text.splitlines()
    while lines and re.match(r"^(?:warning|deprecationwarning|userwarning):\s", lines[0], re.I):
      lines.pop(0)
    report = json.loads("\n".join(lines))
  if not isinstance(report, list) or not all(isinstance(p, str) for p in report):
    raise ValueError("invalid code check report: expected a list of messages")
  return report


SCRIPT = f"XLSX_VALUES = {XLSX_VALUES!r}\n" + SCRIPT


def named_extensions(instruction: str) -> str:
  """The file endings that the task itself names, separated by spaces."""
  return " ".join(sorted({e.lower() for e in re.findall(r"\w(\.[A-Za-z]{2,7})\b", instruction or "")}))
