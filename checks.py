"""Checks deliverables in code before the work is accepted.

A script in the task container opens every file the task created or changed and
reports faults that need no judgement: unreadable or empty files, leftover
placeholders, spreadsheet error values and out-of-date copies inside a zip.
"""

import json
import os
import re
import shlex

# what one run of the code checks looks at: files, the size of a file, the members of a
# zip; the rest is reported UNKNOWN
CHECK_MAX_FILES = int(os.environ.get("CHECK_MAX_FILES", "400"))
CHECK_MAX_MB = int(os.environ.get("CHECK_MAX_MB", "200"))
CHECK_MAX_MEMBERS = int(os.environ.get("CHECK_MAX_MEMBERS", "1000"))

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
import csv, hashlib, io, json, os, re, sys, zipfile

REGISTER_AUDIT = os.environ.get("REGISTER_AUDIT", "1") != "0"
# what one run looks at; the rest is reported UNKNOWN (set by command())
MAX_FILES = int(os.environ.get("CHECK_MAX_FILES", "100"))
MAX_BYTES = int(os.environ.get("CHECK_MAX_MB", "50")) * 1_000_000
MAX_MEMBERS = int(os.environ.get("CHECK_MAX_MEMBERS", "200"))
root, mark, manifest_path, named = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
since = os.path.getmtime(mark)
try:
    start = json.load(open(manifest_path))
except (OSError, ValueError):
    start = None
start_files = start["files"] if start else {}

def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()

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
CELL = re.compile(r"<c\b([^>]*?)(?<!/)>(.*?)</c>", re.S)
TEXT = {".txt", ".md", ".csv", ".json", ".html", ".yaml", ".yml"}
OFFICE = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
problems = []
absence_claims = []
ABSENCE = re.compile(r"\bno\s+(?:(?:supporting|matching|available|traceable|test|run|simulation|calculation|source|execution|approval|validation|inspection|audit|documented)[ -]){0,3}(?:records?|identifiers?|evidence|documentation|documents?|files?|reports?|logs?)\b|\b(?:record|identifier|evidence|document|file|report)\b[^.!?\n]{0,45}\b(?:not found|could not be (?:found|located)|does not exist)\b", re.I)

def report(path, what):
    problems.append(f"{os.path.relpath(path, root)}: {what}")

def check_text(name, path, text):
    found = sorted({m.group(0) for m in PLACEHOLDER.finditer(text)})
    if found:
        report(path, f"{name}leftover placeholder text: {', '.join(found[:5])}")
    if ABSENCE.search(text):
        absence_claims.append(os.path.relpath(path, root))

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
        copy = os.path.join(TEXT_COPIES, os.path.relpath(path, root) + ".txt")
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
        exact = [p for p in hits if os.path.relpath(p, root).lower() == names[0].lstrip("./").lower()
                 or os.path.abspath(p).lower() == names[0].lower()]
        if len(exact) == 1:
            doc = exact[0]
        elif len(hits) == 1:
            doc = hits[0]
        else:
            found.append(f"row {n}: source '{names[0][:50]}' is ambiguous ({len(hits)} files share its name); use its exact path")
            continue
        text_ = doc_text(doc)
        if OLD_PATH.search(os.path.relpath(doc, root)) or (text_ and OLD_HEAD.search(text_[:1500])):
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
for rel in named:
    path = os.path.join(root, rel)
    if os.path.isfile(path) and not os.path.islink(path) and path not in changed:
        untouched.append(path)
        was = start_files.get(os.path.relpath(path, root))
        if os.path.getsize(path) == 0:
            report(path, "the file is empty; the task names it as a deliverable")
        elif was and was[1] == digest(path):
            report(path, "is identical to the starter file the task shipped with; the task names it as a"
                   " deliverable, so write the real content (or leave it if it truly needs no change)")

by_name = {}
for path in changed:
    by_name.setdefault(os.path.basename(path), []).append(path)
named_first = lambda p: (0 if any(p.endswith("/" + n) or os.path.basename(p) == os.path.basename(n) for n in named) else 1, p)
ordered = sorted(changed + [p for p in untouched if os.path.getsize(p)], key=named_first)
unknown = []
if len(ordered) > MAX_FILES:
    unknown.append("UNKNOWN: %d files were not inspected (only the first %d are): %s" % (len(ordered) - MAX_FILES, MAX_FILES, ", ".join(os.path.relpath(p, root) for p in ordered[MAX_FILES:MAX_FILES + 4])))
for path in ordered[:MAX_FILES]:
    if os.path.getsize(path) > MAX_BYTES:
        unknown.append("UNKNOWN: %s is over %d MB and was not inspected" % (os.path.relpath(path, root), MAX_BYTES // 1_000_000))
        continue
    with open(path, "rb") as f:
        data = f.read()
    if not path.lower().endswith(".zip"):
        check_safely(path, data)
        continue
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        everyone = [i for i in z.infolist() if not i.is_dir()]
        members = everyone[:MAX_MEMBERS]
        if len(everyone) > MAX_MEMBERS:
            unknown.append("UNKNOWN: %s has %d files and only the first %d were inspected" % (os.path.relpath(path, root), len(everyone), MAX_MEMBERS))
        inflated = 0
        for info in members:
            # A small compressed archive can otherwise make the bounded checker
            # allocate gigabytes before it can return UNKNOWN.
            if info.file_size > MAX_BYTES or inflated + info.file_size > MAX_BYTES * 2:
                unknown.append("UNKNOWN: %s member %s was not inspected (uncompressed size limit)" % (os.path.relpath(path, root), info.filename))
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
                unknown.append("UNKNOWN: %s member %s has multiple same-named loose files; freshness comparison is ambiguous" % (os.path.relpath(path, root), info.filename))
                loose = []
            if loose and all(open(p, "rb").read() != inside for p in loose):
                report(path, f"its copy of {base} differs from the current file; rebuild the zip")
            elif not loose:
                check_safely(path, inside, info.filename)
            if info.filename.lower().endswith(".zip"):
                unknown.append("UNKNOWN: %s nested archive %s was not recursively inspected" % (os.path.relpath(path, root), info.filename))
        # Layout is cheap to inspect for every entry, even when content is capped.
        check_zip_layout(path, z, everyone)
        if not members:
            report(path, "the zip is empty")
    except Exception as exc:
        report(path, f"not a readable zip: {exc}")

if not changed:
    problems.append("no file was created or changed in the workspace")
if len(problems) > 40:
    unknown.insert(0, "UNKNOWN: %d additional faults were omitted from the bounded report" % (len(problems) - 40))
metadata = ["ABSENCE_REVIEW: negative source-evidence claims occur in " + ", ".join(sorted(set(absence_claims))[:10])] if absence_claims else []
print(json.dumps(problems[:40] + unknown[:10] + metadata))
'''


NAMED = re.compile(r"(?<![\w/.-])((?:output|outputs|submission)/[\w./-]*\w\.\w{1,5})(?![\w/-])")


def named_files(instruction: str) -> list[str]:
  """Returns the files under an output folder that the instruction names."""
  return sorted(set(NAMED.findall(instruction)))[:30]


def command(
    workdir: str, mark: str, instruction: str = "", audit: bool = True
) -> str:
  """Returns the shell command that runs the checks in the task container."""
  args = " ".join(
      shlex.quote(a)
      for a in [workdir, mark, START_MANIFEST, *named_files(instruction)]
  )
  env = ("" if audit else "REGISTER_AUDIT=0 ") + (
      f"CHECK_MAX_FILES={CHECK_MAX_FILES} CHECK_MAX_MB={CHECK_MAX_MB} CHECK_MAX_MEMBERS={CHECK_MAX_MEMBERS} "
  )
  return f"{env}python3 - {args} > {REPORT_PATH} <<'PLE_CHECKS'\n{SCRIPT}\nPLE_CHECKS"


def parse(data: bytes) -> list[str]:
  """Returns the problems in the report the script wrote."""
  report = json.loads(data.decode("utf-8", "replace"))
  if not isinstance(report, list) or not all(isinstance(p, str) for p in report):
    raise ValueError("invalid code check report: expected a list of messages")
  return report
