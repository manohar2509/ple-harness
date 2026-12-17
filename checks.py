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

# what one run of the code checks looks at: files, the size of a file, the members of a
# zip; the rest is reported UNKNOWN
CHECK_MAX_FILES = int(os.environ.get("CHECK_MAX_FILES", "400"))
CHECK_MAX_MB = int(os.environ.get("CHECK_MAX_MB", "200"))
CHECK_MAX_MEMBERS = int(os.environ.get("CHECK_MAX_MEMBERS", "1000"))
# Public PLE artifact capture/export limits, independent of inspection bounds.
# A file may be readable in the live container yet be dropped from the submitted
# artifacts altogether when it exceeds these limits (ple/kit/artifacts.py).
ARTIFACT_MAX_FILE_BYTES = int(os.environ.get("ARTIFACT_MAX_FILE_BYTES", str(95 << 20)))
ARTIFACT_MAX_TASK_BYTES = int(os.environ.get("ARTIFACT_MAX_TASK_BYTES", str(256 << 20)))

REPORT_PATH = "/tmp/ple_work/checks.json"
NO_FILES = "no file was created or changed in the workspace"
START_MANIFEST = "/tmp/ple_work/start_manifest.json"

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
    json.dump({"complete": complete, "files": files}, f)
'''


def manifest_command(workdir: str) -> str:
  """Returns the shell command that records the workspace at the start."""
  return (
      f"python3 - {shlex.quote(workdir)} {START_MANIFEST} <<'PLE_MANIFEST'\n"
      f"{MANIFEST_SCRIPT}\nPLE_MANIFEST"
  )

# argv: the workspace, the marker file whose time the task started at, the start
# manifest, then the files the instruction names (an empty one is a fault even if never touched)
SCRIPT = r'''
import csv, hashlib, html, io, json, os, re, sys, zipfile
# Reserve stdout for the machine report. Optional libraries sometimes print
# import-time notices (PyMuPDF's old fitz alias did so in real runs).
REPORT_STDOUT, sys.stdout = sys.stdout, sys.stderr

REGISTER_AUDIT = os.environ.get("REGISTER_AUDIT", "1") != "0"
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
# the items the task asks one row each for ("one row per circuit"), and the output tables to compare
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

def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def moved_in(path):
    # an old time but not the file the task shipped with: copied or moved here
    if not start or os.path.getsize(path) > 20_000_000:
        return False
    was = start_files.get(os.path.relpath(path, root))
    if was is None:
        return start["complete"]
    return was[0] != os.path.getsize(path) or was[1] != digest(path)
PLACEHOLDER = re.compile(
    r"\bTODO\b|\bTBD\b|\bTBA\b|\bto be (?:determined|advised|completed)\b|\bFIXME\b|lorem ipsum|\bX{3,}\b|\[(?:insert|add|your|name|date|tbd)\b[^\]\n]{0,40}\]"
    r"|<(?:insert|your|name|date|value|placeholder)[^<>\n]{0,40}>", re.I)
# the word in capitals (not a DXF class name such as AcDbPlaceHolder), and words that say the data is not real
PLACEHOLDER_CAPS = re.compile(r"(?<![A-Za-z])PLACEHOLDER(?![A-Za-z])")
PLACEHOLDER_MORE = re.compile(
    r"\[\s*placeholder[^\]\n]{0,40}\]|\b(?:placeholder|dummy|fake|made[- ]up|fictitious)\s+(?:data|values?|rows?|numbers?|entries|content|text|figures?)\b"
    r"|<fill[ -]?in>|\bto be filled(?: in)?\b|\bfill in (?:later|here)\b|\bexample only\b", re.I)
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
CELL = re.compile(r"<c\b([^>]*?)(?<!/)>(.*?)</c>", re.S)
TEXT = {".txt", ".md", ".csv", ".json", ".html", ".yaml", ".yml"}
OFFICE = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
problems = []
absence_claims = []
ABSENCE = re.compile(r"\bno\s+(?:(?:supporting|matching|available|traceable|test|run|simulation|calculation|source|execution|approval|validation|inspection|audit|documented)[ -]){0,3}(?:records?|identifiers?|evidence|documentation|documents?|files?|reports?|logs?)\b|\b(?:record|identifier|evidence|document|file|report)\b[^.!?\n]{0,45}\b(?:not found|could not be (?:found|located)|does not exist)\b", re.I)

def report(path, what):
    problems.append(f"{rel(path)}: {what}")

def note(path, what):
    notes.append(f"CHECK: {rel(path)}: {what}")

def check_text(name, path, text):
    found = {m.group(0) for m in PLACEHOLDER.finditer(text)}
    if CONTENT:
        found |= {m.group(0) for m in PLACEHOLDER_CAPS.finditer(text)} | {m.group(0) for m in PLACEHOLDER_MORE.finditer(text)}
    found = sorted(found)
    if found:
        report(path, f"{name}leftover placeholder text: {', '.join(found[:5])}")
    if CONTENT:
        slots = sorted({next(g for g in m.groups() if g) for m in SLOT.finditer(text)}
                       | {m.group(1) for m in WHOLE.finditer(text)})
        if slots:
            report(path, f"{name}placeholder values where a value belongs: {', '.join(slots[:6])}")
        marks = UNRESOLVED.findall(text)
        if marks:
            report(path, f"{name}{len(marks)} UNRESOLVED marker(s) still in place (placeholder values to replace"
                   f" with derived values or stated assumptions): {', '.join(sorted(set(marks))[:5])}")
    if ABSENCE.search(text):
        absence_claims.append(rel(path))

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

def xlsx_rows(z):
    """The rows of each worksheet, cells placed by their column letters."""
    names = z.namelist()
    shared = []
    if "xl/sharedStrings.xml" in names:
        xml = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
        shared = [html.unescape(re.sub(r"<[^>]+>", "", si)) for si in re.findall(r"<si>(.*?)</si>", xml, re.S)]
    # the sheets' own names, through the workbook and its relationships
    titles = {}
    try:
        targets = {}
        for attrs in re.findall(r"<Relationship\b([^>]*)>", z.read("xl/_rels/workbook.xml.rels").decode("utf-8", "replace")):
            rid, target = re.search(r'\bId="([^"]+)"', attrs), re.search(r'\bTarget="([^"]+)"', attrs)
            if rid and target:
                targets[rid.group(1)] = re.sub(r"^/?(?:xl/)?", "xl/", target.group(1))
        for attrs in re.findall(r"<sheet\b([^>]*)/?>", z.read("xl/workbook.xml").decode("utf-8", "replace")):
            name, rid = re.search(r'\bname="([^"]*)"', attrs), re.search(r'\br:id="([^"]+)"', attrs)
            if name and rid and rid.group(1) in targets:
                titles[targets[rid.group(1)]] = html.unescape(name.group(1))
    except (KeyError, ValueError):
        pass
    sheets = {}
    for n in sorted(x for x in names if re.match(r"xl/worksheets/[^/]+\.xml$", x)):
        rows = []
        for row in re.findall(r"<row\b[^>]*>(.*?)</row>", z.read(n).decode("utf-8", "replace"), re.S):
            cells = {}
            for attrs, body in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                ref = re.search(r'\br="([A-Z]+)\d+"', attrs)
                col = 0
                for ch in (ref.group(1) if ref else ""):
                    col = col * 26 + ord(ch) - 64
                col = col - 1 if ref else len(cells)
                v = re.search(r"<v>(.*?)</v>", body or "", re.S)
                if 't="s"' in attrs and v:
                    try:
                        cells[col] = shared[int(v.group(1))]
                    except (ValueError, IndexError):
                        cells[col] = ""
                else:
                    cells[col] = html.unescape(v.group(1) if v else re.sub(r"<[^>]+>", "", body or ""))
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)] if cells else [])
        sheets[titles.get(n) or os.path.basename(n)[:-4]] = rows
    return sheets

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
                shown.append("x" * (len(re.sub(rb"\s", b"", hexa)) // 4))
    return ("".join(shown) if any_stream else None), pages

def short_report(path, label, text, pages, kind):
    """A report or calculation document with almost no text in it."""
    chars = len(re.sub(r"\s+", "", text or ""))
    if text is not None and chars < 300:
        report(path, f"{label}the {kind} is nearly empty: only about {chars} characters of text"
               + (f" on {pages} page(s)" if pages else "") + "; write its full content")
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
    missing = [n for n in ("IFCPROJECT", "IFCSITE", "IFCBUILDING") if n + "(" not in up]
    if missing:
        report(path, label + "no " + ", ".join(missing) + " entity")
    if "IFCSIUNIT(" not in up and "IFCCONVERSIONBASEDUNIT(" not in up:
        report(path, label + "no units are declared (IFCUNITASSIGNMENT / IFCSIUNIT)")
    if len(re.findall(r"^#\d+\s*=", text, re.M)) < 10:
        report(path, label + "the IFC file has almost no entities")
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
    pairs = list(zip(lines[0::2], lines[1::2]))
    if not any(c == "0" and v == "SECTION" for c, v in pairs) or not pairs or pairs[-1] != ("0", "EOF"):
        report(path, label + "not a complete DXF file (no SECTION, or it does not end with EOF)")
        return
    if not any(c == "9" and v == "$INSUNITS" for c, v in pairs):
        report(path, label + "no $INSUNITS in the DXF header, so its drawing units are undefined")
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
    real = [s for s in tree.body if not isinstance(s, (ast.Import, ast.ImportFrom))
            and not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    if not real:
        report(path, label + "has no code, only imports or comments (a stub)")
        return
    stubs = [n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and inert(n.body)]
    if stubs:
        report(path, label + f"function(s) with no body (pass, ... or NotImplementedError): {', '.join(stubs[:5])}")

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
        cells = sorted({c.strip() for r in rows[1:] for c in r if CELL_DEFER.fullmatch(c.strip())})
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
        header = rows[0] if rows else []
        missing = [col for col in rule["columns"] if norm(col) not in {norm(c) for c in header}]
        if missing:
            report(path, label + f"sheet {title}: row 1 is missing required columns: " + ", ".join(missing[:12]))
        if rule.get("data") and not any(any(str(c).strip() for c in row) for row in rows[1:]):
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
            if spec.get("per_item") or m in low:
                continue
            inner = [n for n in files if n.lower().endswith("/" + m)]
        (nested if inner else missing).append((member, inner[0] if inner else ""))
    listed = ", ".join(spec["members"][:8])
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
OLD_PATH = re.compile(r"supersed|archiv|obsolete|withdrawn|cancell?ed|outdated|deprecated|(?<![a-z])old(?![a-z])", re.I)
OLD_HEAD = re.compile(r"\b(?:superseded|cancell?ed|withdrawn|obsolete|void)\b", re.I)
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

def audit_register(path, text, label):
    """A delivered register: each row's document must be a real, current file that holds its clause and value."""
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error:
        return
    if len(rows) < 2:
        return
    head = [h.strip().lower() for h in rows[0]]
    def col(*names):
        for n in names:
            for i, h in enumerate(head):
                if h == n or h.startswith(n):
                    return i
        return None
    d, c, v = col("document", "source", "doc"), col("clause", "section"), col("value")
    if d is None:
        return
    found, per = [], {"old": 0, "missing": 0, "clause": 0, "value": 0, "many": 0, "wide": 0}
    for n, row in enumerate(rows[1:], 2):
        cell = row[d].strip() if d < len(row) else ""
        names = re.findall(r"[\w][\w .()/-]*\.(?:pdf|docx?|xlsx?|pptx?|txt|md|csv|json|eml|ifc|dxf)\b", cell, re.I)
        names = [x.strip() for x in names]
        if len(names) > 1:
            per["many"] += 1
            found.append(f"row {n}: {len(names)} documents in one cell")
        if not names:
            continue
        hits = workspace_files().get(os.path.basename(names[0]).lower())
        if not hits:
            per["missing"] += 1
            found.append(f"row {n}: '{names[0][:50]}' is not a file in the workspace")
            continue
        exact = [p for p in hits if os.path.relpath(p, TASK_ROOT).lower() == names[0].lstrip("./").lower()
                 or os.path.abspath(p).lower() == names[0].lower()]
        if len(exact) == 1:
            doc = exact[0]
        elif len(hits) == 1:
            doc = hits[0]
        else:
            found.append(f"row {n}: source '{names[0][:50]}' is ambiguous ({len(hits)} files share its name); use its exact path")
            continue
        text_ = doc_text(doc)
        if OLD_PATH.search(rel(doc)) or (text_ and OLD_HEAD.search(text_[:1500])):
            per["old"] += 1
            found.append(f"row {n}: cites '{os.path.basename(doc)}', which looks superseded or archived")
            continue
        if not text_:
            continue
        low = re.sub(r"\s+", " ", text_.lower())
        clause = re.sub(r"\s+", " ", (row[c] if c is not None and c < len(row) else "").strip().lower())
        if clause:
            nums = re.findall(r"\d+(?:[.-]\d+)+|\d+", clause)
            if len(re.findall(r"[;,]", clause)) >= 3:
                per["wide"] += 1
            if clause not in low and not (nums and all(whole_number(x, low) for x in nums)):
                per["clause"] += 1
                found.append(f"row {n}: clause '{clause[:40]}' is not in {os.path.basename(doc)}")
                continue
        val = row[v] if v is not None and v < len(row) else ""
        miss = [x for x in re.findall(r"\d+(?:\.\d+)?", val.replace(",", "")) if not whole_number(x, low)]
        if miss:
            per["value"] += 1
            found.append(f"row {n}: value {', '.join(miss[:3])} is not in {os.path.basename(doc)}")
    if found:
        counts = ", ".join(f"{k} {n}" for k, n in per.items() if n)
        report(path, label + f"register audit of {len(rows) - 1} rows ({counts}): " + "; ".join(found[:8])
               + ("; ..." if len(found) > 8 else ""))

def check(path, data, name=""):
    ext = os.path.splitext(name or path)[1].lower()
    label = f"{os.path.basename(name)} inside it: " if name else ""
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
                      if re.match(r"(word/(document|header\d*|footer\d*)|xl/(sharedStrings|worksheets/[^/]+)|ppt/slides/[^/]+)\.xml$", n))
        if ext == ".xlsx":
            errors, no_value = set(), 0
            for n in z.namelist():
                if re.match(r"xl/worksheets/[^/]+\.xml$", n):
                    for attrs, inner in CELL.findall(z.read(n).decode("utf-8", "replace")):
                        if re.search(r'\bt="e"', attrs):
                            errors.update(re.findall(r"<v>([^<]*)</v>", inner))
                        elif "<f" in inner and not re.search(r"<v>[^<]+</v>", inner):
                            no_value += 1
            if errors:
                report(path, label + f"spreadsheet error values: {', '.join(sorted(errors)[:5])}")
            if no_value:
                report(path, label + f"{no_value} formula cell(s) have no stored value, so a program that reads"
                       " the file without calculating sees them empty; write the computed values unless the"
                       " task needs live formulas")
            if CONTENT:
                sheets = xlsx_rows(z)
                check_workbook_schema(path, name, sheets, label)
                for sheet, rows in sheets.items():
                    repeated_rows(path, label, rows, f"sheet {sheet}: ")
                    if ENTITIES:
                        TABLES.append((path, label, f"sheet {sheet}: ", rows[:5000]))
        if CONTENT and ext == ".docx":
            raw = z.read("word/document.xml").decode("utf-8", "replace")
            # Readers that look for the usual w: prefix see no paragraphs when a writer used another prefix (ns0:)
            if not re.search(r"<w:p[\s>/]", raw) and re.search(r"<[A-Za-z0-9]+:p[\s>/]", raw):
                report(path, label + "paragraphs use a non-standard XML prefix (e.g. ns0:) instead of w:; many readers"
                       " see an empty document. Write the main namespace with the w: prefix"
                       " (ET.register_namespace('w', 'http://schemas.openxmlformats.org/wordprocessingml/2006/main')"
                       " before writing)")
            body = re.sub(r"<[^>]+>", "", re.sub(r"</(?:\w+:)?p>", "\n", raw))
            short_report(path, label, html.unescape(body), 0, "document")
        check_text(label, path, re.sub(r"<[^>]+>", "", re.sub(r"</(w:p|a:p|si|c)>", "\n", xml)))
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
    elif ext in TEXT:
        text = data.decode("utf-8", "replace")
        if ext == ".json":
            try:
                json.loads(text)
            except ValueError as exc:
                report(path, label + f"invalid JSON: {exc}")
        check_text(label, path, text)
        if ext == ".csv":
            check_csv(path, text, label)
            if ENTITIES:
                TABLES.append((path, label, "", list(csv.reader(io.StringIO(text)))[:5000]))
            if REGISTER_AUDIT and "register" in os.path.basename(name or path).lower():
                audit_register(path, text, label)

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
        was = start_files.get(os.path.relpath(path, root))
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
            exact = [p for p in loose if os.path.relpath(p, root).endswith(info.filename)]
            if exact:
                loose = exact
            if len(loose) > 1:
                unknown.append("UNKNOWN: %s member %s has multiple same-named loose files; freshness comparison is ambiguous" % (rel(path), info.filename))
                loose = []
            if loose and all(os.path.getsize(p) != len(inside) or digest(p) != hashlib.sha256(inside).hexdigest() for p in loose):
                report(path, f"its copy of {base} differs from the current file; rebuild the zip")
            elif not loose:
                check_safely(path, inside, info.filename)
            if info.filename.lower().endswith(".zip"):
                unknown.append("UNKNOWN: %s nested archive %s was not recursively inspected" % (rel(path), info.filename))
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

if not changed:
    problems.append("no file was created or changed in the workspace")
if len(problems) > 40:
    unknown.insert(0, "UNKNOWN: %d additional faults were omitted from the bounded report" % (len(problems) - 40))
metadata = ["ABSENCE_REVIEW: negative source-evidence claims occur in " + ", ".join(sorted(set(absence_claims))[:10])] if absence_claims else []
print(json.dumps(problems[:40] + unknown[:10] + notes[:12] + metadata), file=REPORT_STDOUT)
'''


NAMED = re.compile(r"(?<![\w/.-])((?:output|outputs|submission)/[\w./-]*\w\.\w{1,5})(?![\w/-])")
# "one row per circuit and stage", "one record for each foundation": the items a table is to list
ENTITY = re.compile(r"\bone\s+(?:\w+\s+)?(?:row|line|record|entry)\s+(?:per|for\s+each|for\s+every)\s+\**([A-Za-z][A-Za-z -]{1,40})", re.I)
ENTITY_END = re.compile(r"\s+(?:and|or|per|in|on|of|for|from|with|at|to|that|which|whose|where|across)\b|\s+[-\u2014\u2013]|[,;:.()*`\u2014\u2013]")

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

  def book_before(pos: int) -> str:
    prior = [m for m in books if m.start() < pos]
    return posixpath.basename(prior[-1].group(1)).lower() if prior else ""

  def columns(text: str) -> list[str]:
    quoted = re.findall(r"`([^`\n]+)`", text)
    if len(quoted) >= 2 and all(re.fullmatch(r"[\w -]+", v) for v in quoted):
      return quoted
    values = [v.strip().strip("`*").strip() for v in re.split(r",|\s+·\s+", text)]
    return values if len(values) >= 2 and all(re.fullmatch(r"[\w -]+", v) for v in values) else []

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
  bullet = re.compile(r"^[ \t]*[-*+]\s+`([^`\n]+)`\s*:\s*([^\n]*(?:\n(?!\s*(?:[-*+]\s|\*\*\d|#{1,6}\s))[^\n]*)*)", re.M)
  for match in bullet.finditer(instruction):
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
COUNT = re.compile(r"\b(?:(exactly)\s+)?(?:(?:these|the|its|all)\s+)?(\d{1,2}|" + "|".join(NUMBER_WORDS)
                   + r")\s+(?:\w+\s+)?(?:files|documents|deliverables|members)\b", re.I)
AT_ROOT = re.compile(r"\bat (?:its|the) (?:archive |zip )?root\b|\btop[- ]level\b|\barchive root\b|\bzip root\b"
                     r"|\bno enclosing folder\b|\bwithout (?:an? )?(?:enclosing |parent )?(?:folder|directory)\b", re.I)
PER_ITEM = re.compile(r"\bfor\s+(?:\*\*)?(?:each|every)\b|\bone (?:per|for each)\b", re.I)
# a numbered, bulleted, heading or table line whose first code span names a file
ITEM = re.compile(
    r"^[ \t]*(?P<mark>#{1,6}[ \t]+|[-*+][ \t]+|\|[ \t]*)?(?:\*\*)?[ \t]*(?:(?P<num>\d{1,2})[.)][ \t]*)?"
    r"(?:\*\*)?[ \t]*`(?P<name>[^`\n]+)`", re.M)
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
    limits = re.search(r"\(\s*(?:at most|up to|maximum(?: of)?)\s+(\d+(?:\.\d+)?)\s*(KiB|MiB|GiB|KB|MB|GB)\s*(?:and|,)?\s*(?:(\d+)\s+files)?\s*\)", after[:300], re.I)
    max_bytes = max_files = None
    if limits:
      unit = limits.group(2).lower()
      scale = (1024 if "i" in unit else 1000) ** ({"k": 1, "m": 2, "g": 3}[unit[0]])
      max_bytes = int(float(limits.group(1)) * scale)
      max_files = int(limits.group(3)) if limits.group(3) else None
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
    members, first_gap = [], None
    if near:
      members = [i["name"] for i in near[0]]
      first_gap = near[0][0]["pos"] - anchor
    else:
      # an unnumbered list right after the sentence, up to the first blank line between items
      following = [i for i in items if i["num"] is None and i["pos"] > anchor]
      if following and following[0]["pos"] - anchor < 800:
        block = [following[0]]
        for item in following[1:]:
          if re.search(r"\n[ \t]*\n", instruction[block[-1]["end"]:item["pos"]]):
            break
          block.append(item)
        members = [i["name"] for i in block]
        first_gap = following[0]["pos"] - anchor
    if not members:
      sentence = re.split(r"(?<=[.!?])\s|\n\n", after, maxsplit=1)[0]
      members = [n for n in (_member(x) for x in re.findall(r"`([^`\n]+)`", sentence)) if n]
      first_gap = 0 if members else None
    members = list(dict.fromkeys(members))
    if not members and not AT_ROOT.search(window) and not limits:
      continue
    sure = bool(members) and ((count is not None and count == len(members))
                              or (count is None and first_gap is not None and first_gap < 800))
    specs[zip_path] = {"zip": zip_path, "members": members, "count": count, "exact": exact and sure,
                       "root": bool(AT_ROOT.search(window)), "per_item": bool(PER_ITEM.search(after[:200])),
                       "sure": sure}
    if max_bytes is not None:
      specs[zip_path].update(max_bytes=max_bytes, max_files=max_files)
  return list(specs.values())


def command(
    workdir: str, mark: str, instruction: str = "", audit: bool = True,
    task_root: str = "", content: bool = False,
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
  """
  def resolved(name: str) -> str:
    return name if name.startswith("/") or not task_root else posixpath.join(task_root, name)

  args = " ".join(
      shlex.quote(a)
      for a in [workdir, mark, START_MANIFEST, *(resolved(n) for n in named_files(instruction))]
  )
  env = ("" if audit else "REGISTER_AUDIT=0 ") + (
      f"CHECK_MAX_FILES={CHECK_MAX_FILES} CHECK_MAX_MB={CHECK_MAX_MB} CHECK_MAX_MEMBERS={CHECK_MAX_MEMBERS} "
      f"ARTIFACT_MAX_FILE_BYTES={ARTIFACT_MAX_FILE_BYTES} ARTIFACT_MAX_TASK_BYTES={ARTIFACT_MAX_TASK_BYTES} "
  )
  if task_root:
    env += f"CHECK_TASK_ROOT={shlex.quote(task_root)} "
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
