"""Reads every document in the workspace before the model starts.

A script in the task container writes a text copy of each document under
TEXT_DIR and ranks the documents by how many of the task's own terms they
mention. Nothing here depends on a particular task: the terms come from the
instruction, and the files from the workspace.
"""

import datetime
import json
import math
import os
import posixpath
import re
import shlex
from typing import Any

import readers

TEXT_DIR = "/tmp/ple_work/text"
SCAN_SECONDS = 240  # after this the scan reads no further file; the command itself may run for 300
# A superseded, cancelled or archived file is known by its own path: ..._SUPERSEDED.pdf, 90_archive/,
# spec_old.docx. A name that opens with the word (Old_Mill_Bridge) is a place, and system_archive/ a kind of data.
OLD_NAME = (r"(?<!of_)(?<!of )(?<!of-)(?<!not_)(?<!not )(?<!not-)(?<!non_)(?<!non )(?<!non-)(?<!replaces_)(?<!replaces )(?<!replaces-)(?<!replace_)(?<!un)"
            r"super[sc]ed(?:ed|ing)"
            r"|(?:^|/)[\d._ -]*(?<!of_)(?<!of )(?<!of-)(?<!not_)(?<!not )(?<!not-)super[sc]ed(?:ed|ing)(?=/)"
            r"|obsolete|withdrawn|cancell?ed|outdated|deprecated"
            r"|(?:^|/)[\d._ -]*(?:previous|prior[ _-]issues?|void|replaced|older)(?=/)"
            r"|archived(?![a-z])|(?:^|/)[\d._ -]*archives?(?:[ ._-]*\d+)?(?=/)"
            r"|(?<![a-z])old(?=\W?(?:\.[a-z0-9]{1,5})?(?:/|$)|[ _-]+(?:versions?|revs?|revisions?|issues?|files?|cop(?:y|ies)"
            r"|drafts?|drawings?|docs?|documents?)(?![a-z]))")
OLD_PATH = re.compile(OLD_NAME, re.I)
# engineering and document tools that a task container may have: the scan says which of them are there
LIBRARIES = ("numpy scipy pandas sympy shapely networkx matplotlib PIL openpyxl xlrd docx pptx reportlab pymupdf pypdf pdfplumber"
             " ezdxf ifcopenshell trimesh cadquery CoolProp")
COMMANDS = "soffice pdftotext pdftoppm tesseract convert unzip git gcc node gmsh freecadcmd"
# the index goes through a file: printed output is cut off for large workspaces
INDEX_PATH = "/tmp/ple_work/intake.json"
INDEX_PART = "/tmp/ple_work/intake.part"  # a line per file as it is read: what is left when the scan is cut off

# Runs in the task container with its own python3 and what is in readers.py. argv: the workspace, the
# folder for the text copies, the terms (JSON), the most characters of copies, the seconds after which no
# further file is read, the instruction, and "plain" for a pass without tables and without a PDF library.
SCRIPT = readers.source() + r'''
# Keep library notices out of the JSON index redirected by command().
INDEX_STDOUT, sys.stdout = sys.stdout, sys.stderr

root, out, terms, quota, stop, scope_instruction = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), int(sys.argv[4]), time.time() + int(sys.argv[5]), sys.argv[6]
import importlib.util
had = {n for n in ("pymupdf", "fitz") if importlib.util.find_spec(n)}  # asked before the plain pass hides them
if sys.argv[7] == "plain":
    SLOW_AFTER, sys.modules["pymupdf"], sys.modules["fitz"] = 0, None, None
named_hint = set(n.lower().lstrip("./") for n in (json.loads(sys.argv[8]) if len(sys.argv) > 8 else []))
named_bases = {os.path.basename(n) for n in named_hint}
try:  # a file that needs more than this raises MemoryError and is listed as not read, instead of ending the scan
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (2 << 30, resource.getrlimit(resource.RLIMIT_AS)[1]))
except (ImportError, ValueError, OSError):
    pass
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv"}
LIMIT = 400_000  # the characters of a document that are ranked
COPY_LIMIT = 5_000_000  # those of its text copy on disk
MOST = 2000  # files

def mentions(term, low):
    t = term.lower()
    if (len(t) <= 3 or (len(t) <= 5 and re.search(r"\d", t))) and " " not in t:
        # a short identifier is a word of its own: A1 is not in A1010
        return re.search(r"(?<![\w.])" + re.escape(t) + r"(?![\w])", low) is not None
    return t in low

def rev_rank(path):
    """Higher tuple means a newer revision marker in the file name."""
    name = os.path.basename(path)
    m = re.findall(r"(?i)(?:^|[\s._-])(?:rev|revision|issue|v|r)[\s._-]*(\d+)\b", name)
    if m:
        return (2, int(m[-1]))
    m2 = re.findall(r"(?i)(?:^|[\s._-])(?:rev|revision|issue)[\s._-]*([a-z])(?=$|[\s._-])", name)
    if m2:
        return (1, ord(m2[-1].upper()) - 64)
    return (0, 0)

def doc_date_of(rel, text):
    """Extracts a clear ISO date (YYYY-MM-DD) from an email Date header, filename, or opening header."""
    m = re.search(r"(?<!\d)(20\d{2}|19\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?!\d)", rel)
    if m:
        try:
            return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            pass
    head = "\n".join((text or "").splitlines()[:20])
    m = re.search(r"(?im)^(?:Date|Dated|Issued|Sent)\s*:\s*(.+)$", head)
    if m:
        raw_d = m.group(1).strip()
        try:
            import email.utils
            dt = email.utils.parsedate_to_datetime(raw_d)
            if dt:
                return dt.date().isoformat()
        except Exception:
            pass
        m2 = re.search(r"(?<!\d)(20\d{2}|19\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?!\d)", raw_d)
        if m2:
            return f"{m2.group(1)}-{m2.group(2)}-{m2.group(3)}"
        months = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                  "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
        m3 = re.search(r"(?i)\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(20\d{2}|19\d{2})\b", raw_d)
        if m3 and m3.group(1)[:3].lower() in months:
            try:
                return datetime.date(int(m3.group(3)), months[m3.group(1)[:3].lower()], int(m3.group(2))).isoformat()
            except ValueError:
                pass
        m4 = re.search(r"(?i)\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(20\d{2}|19\d{2})\b", raw_d)
        if m4 and m4.group(2)[:3].lower() in months:
            try:
                return datetime.date(int(m4.group(3)), months[m4.group(2)[:3].lower()], int(m4.group(1))).isoformat()
            except ValueError:
                pass
        m5 = re.search(r"(?<!\d)(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])/(20\d{2}|19\d{2})(?!\d)", raw_d)
        if m5:
            try:
                return datetime.date(int(m5.group(3)), int(m5.group(1)), int(m5.group(2))).isoformat()
            except ValueError:
                pass
    return ""

OLD_PATH, LIBRARIES, COMMANDS = re.compile(''' + repr(OLD_NAME) + ", re.I), " + repr(LIBRARIES) + ", " + repr(COMMANDS) + r'''
found, omitted, omitted_dirs = [], 0, set()
for folder, dirs, files in os.walk(root):
    dirs[:] = sorted(d for d in dirs if d not in SKIP)
    for name in sorted(files):
        path = os.path.join(folder, name)
        if os.path.islink(path) or not os.path.isfile(path) or re.fullmatch(r"(?i)(?:sha\d+|md5|check)sums?(?:\.txt)?", name):
            continue
        found.append((os.path.getsize(path), path))
if len(found) > MOST:  # one from each top folder in turn, so that no folder is left out whole
    by_folder = {}
    documents = re.compile(r"(?i)\.(?:pdf|docx?|xlsx?|xlsm|md|txt|csv|eml|msg)$")
    for entry in sorted(found, key=lambda e: not documents.search(e[1])):
        by_folder.setdefault(os.path.dirname(entry[1]), []).append(entry)
    queues, found = list(by_folder.values()), []
    n = 0
    while len(found) < MOST:
        found += [q[n] for q in queues if n < len(q)][:MOST - len(found)]
        n += 1
    taken = {e[1] for e in found}
    for q in queues:
        for _, path in q:
            if path not in taken:
                omitted += 1
                omitted_dirs.add(os.path.relpath(os.path.dirname(path), root))
docs, other, kinds, scanned, partly, seen, written = [], [], {}, [], {}, {}, 0
disk = os.statvfs(out)
quota = min(quota, disk.f_bavail * disk.f_frsize // 2)  # leave room for the work itself
def primary_key(item):
    size, path = item
    rel = os.path.relpath(path, root)
    low = rel.lower()
    is_named = bool(named_hint) and (low in named_hint or os.path.basename(low) in named_bases
                                     or any(low.endswith("/" + n) for n in named_hint if "/" in n))
    return (size, not is_named, bool(OLD_PATH.search(rel)), -rev_rank(rel)[0], -rev_rank(rel)[1], rel)
part_path = os.path.join(os.path.dirname(out), "intake.part")
stopper = ""
if sys.argv[7] == "plain":  # the name written last with no "done" after it is what brought the first pass down
    try:
        with open(part_path, encoding="utf-8") as f:
            for entry in map(json.loads, f):
                stopper = entry if isinstance(entry, str) else ""
    except (OSError, ValueError):
        pass
try:
    part = open(part_path, "a" if sys.argv[7] == "plain" else "w", encoding="utf-8")
except OSError:
    part = None
# the small files first: if time or room runs out, it is on the long standards;
# among equal-size duplicates, prefer named, non-OLD_PATH, higher-revision copy
for size, path in sorted(found, key=primary_key):
    rel = os.path.relpath(path, root)
    if rel == stopper:
        other.append(rel)
        kinds[rel] = "not read: it stopped the reader; open it with bash if it matters"
        continue
    if part:
        print(json.dumps(rel), file=part, flush=True)
    remaining = stop - time.time()
    if remaining < 5:
        other.append(rel)
        kinds[rel] = "not read: the scan ran out of time; read_file reads it"
        continue
    # Extraction can stop before the original ends. Identity must include
    # the entire source, not only its extracted prefix.
    source_hash = hashlib.sha256()
    try:
        with open(path, "rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                source_hash.update(block)
        digest = source_hash.hexdigest()
        if digest in seen:
            seen[digest]["copies"].append(rel)
            continue
        # text_within allows half as much again, so two thirds of what is left ends in time
        text = text_within(path, max(1, min(60, int(remaining * 2 / 3))))
        if part:
            print(json.dumps({"done": rel}), file=part, flush=True)
    except Exception as exc:
        text = None
        kinds[rel] = f"not read ({str(exc)[:80] or type(exc).__name__}): open it with bash if it matters"
    pages = len(re.findall(r"(?m)^\[page \d+\]$", text or ""))
    if path.lower().endswith(".pdf") and pages:
        if len(re.sub(r"\[page \d+\]|\s", "", text.replace(NO_TEXT, ""))) < 40 * pages:
            scanned.append(rel)
        elif NO_TEXT in text:
            partly[rel] = [int(n) for n, body in re.findall(r"\[page (\d+)\]\n(.*?)(?=\n\[page \d+\]\n|\Z)", text, re.S) if NO_TEXT in body]
    if text is None or not text.strip():
        other.append(rel)
        if kind_of(path):
            kinds[rel] = kind_of(path)
        continue
    kinds.pop(rel, None)
    cut = len(text) > COPY_LIMIT
    full = text[:COPY_LIMIT]
    if cut:
        full += f"\n[TRUNCATED at {COPY_LIMIT} characters: the original is longer]\n"
    whole = text
    text = text[:LIMIT]
    full_bytes = len(full.encode("utf-8", "replace"))
    if written + full_bytes > quota:
        room = max(quota - written, 0)
        marker = "\n[TRUNCATED: extraction quota reached; inspect the original]\n"
        full = full.encode("utf-8", "replace")[:max(0, room - len(marker))].decode("utf-8", "ignore") + marker[:room]
        full_bytes = len(full.encode("utf-8", "replace"))
        cut = True
    written += full_bytes
    copy = os.path.join(out, rel + ".txt")
    try:
        os.makedirs(os.path.dirname(copy), exist_ok=True)
        with open(copy, "w", encoding="utf-8", errors="replace") as f:
            f.write(full)
    except OSError as exc:  # no room, or a name too long for the disk: it is listed all the same
        other.append(rel)
        kinds[rel] = f"no text copy ({exc.strerror or type(exc).__name__}); read_file reads it"
        continue
    with open(copy, "rb") as f:
        text_digest = hashlib.sha256(f.read()).hexdigest()
    lines = [re.sub(r" \(at -?\d[^()]*\)$", "", " ".join(l.split())) for l in text.splitlines()]
    lines = [l for l in lines if len(l) > 3 and (
        not l.startswith("[")
        or l.startswith(("[annotation", "[comments", "[hidden", "[boxes on the form", "[form fields", "[speaker's notes", "[text deleted"))
    )]
    # Rank over the extracted content, including requirements after the
    # preview boundary; keep only matching passages in the small index.
    low = whole.lower()
    if len(whole) > LIMIT:
        extra = [" ".join(line.split())[:1000] for line in whole[LIMIT:].splitlines()
                 if any(mentions(t, line.lower()) for t in terms)][:200]
        lines += extra
    docs.append({"path": rel, "copies": [], "chars": len(text), "cut": bool(cut), "title": "", "pages": pages,
                 "doc_date": doc_date_of(rel, text),
                 "source_sha256": digest, "text_sha256": text_digest,
                 "hits": [t for t in terms if mentions(t, low)],
                 "lines": lines})
    seen[digest] = docs[-1]

for held in (docs, other, scanned):
    held.sort(key=lambda d: (d["path"] if isinstance(d, dict) else d).split("/"))
count = {t: sum(t in d["hits"] for d in docs) for t in terms}
# a term that half the documents hold ranks nothing
common = {t for t in terms if len(docs) >= 6 and count[t] * 2 >= len(docs)}
# a document's title: its first line with words that does not stand at the head of others too, as a letterhead does
heads = {}
for d in docs:
    for l in dict.fromkeys(d["lines"][:12]):
        if not l.startswith("["):
            heads[l] = heads.get(l, 0) + 1
for d in docs:
    title_lines = [l for l in d["lines"][:12] if not l.startswith("[")]
    # the title block of a drawing names its sheet
    said = [m[1] or b for a, b in zip(title_lines, title_lines[1:]) if (m := re.fullmatch(r"(?i)(?:sheet |drawing |dwg\.? )?title:?(?: \| (.+))?", a))][:1]
    said += [l for l in title_lines if len(re.findall(r"[A-Za-z]", l)) > 3
             and not re.search(r"(?i)\bpage \d+|^\W*(?:\d{1,2} )?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\W+(?:\d{1,2}\W+)?\d{4}\W*$", l)]
    d["title"] = next((l for l in said if heads.get(l, 0) < 3), (said or [""])[0])[:90]
    weight = {t: 0.0 if t in common else math.log(1 + len(docs) / count[t]) for t in d["hits"]}
    d["score"] = round(sum(weight.values()), 2)
    if OLD_PATH.search(d["path"]):
        d["score"] = round(d["score"] / 3, 2)  # an archived or superseded file ranks below the governing ones
    best = max(d["lines"], default="", key=lambda l: sum(
        w for t, w in weight.items() if mentions(t, l.lower())))
    d["snippet"] = best[:160] if weight else ""
    # a first page that names a project: this project's own document, however its title reads
    d["project"] = bool(re.search(r"(?im)^\W{0,3}(?:project(?: (?:no\.?|number|name|title|ref(?:erence)?))?|job (?:no\.?|number))\s*[:#|]\s*\S",
                                  "\n".join(d["lines"][:30])))
    # the best-matching lines, each with the two that follow, in document order
    value = [sum(w for t, w in weight.items() if mentions(t, l.lower())) for l in d["lines"]]
    # a line that begins with an identifier the task names defines that item
    ids = [t.lower() for t in weight if re.search(r"\d", t)]
    for i, l in enumerate(d["lines"]):
        if any(re.match(re.escape(t) + r"(?![\w.-])", l.lower()) for t in ids):
            value[i] += 100
    keep, size = set(), 0
    for i in sorted(range(len(value)), key=lambda i: -value[i]):
        if not value[i] or size > 900:
            break
        for j in range(i, min(i + 3, len(value))):
            if j not in keep:
                keep.add(j)
                size += len(d["lines"][j][:300])
    d["passage"] = "\n".join("  " + d["lines"][j][:300] for j in sorted(keep))
    if d.get("chars", 0) > 60000:  # a long document: where its sections are
        sections = [l.strip()[:90] for l in d["lines"] if re.match(r"\s*(?:#{1,4} |\d{1,2}(?:\.\d{1,3}){0,2}\.? +[A-Z]|(?:PART|SECTION|CHAPTER|APPENDIX|ARTICLE) )", l)]
        sections = [h for h in dict.fromkeys(sections) if len(h) < 90]
        d["outline"] = sections[::max(len(sections) // 20, 1)][:20]
    if d["path"].lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(os.path.join(root, d["path"])) as z:
                d["members"] = [n for n in z.namelist() if not n.endswith("/")][:30]
        except Exception:
            pass
    del d["lines"]
# the revision or date in a file's name, taken out, shows which files are issues of one document
ISSUE = r"(?i)(?:^|(?<=[ _.-]))(?:rev(?:ision)?[ _.-]?[a-z0-9]{1,2}|r\d{1,2}|v\d{1,2})(?=[ _.-]|$)"
families = {}
for d in docs:
    stem, ext = os.path.splitext(os.path.basename(d["path"]))
    if re.search(ISSUE, stem):
        # the same name in two projects is two documents; a folder that only says old or new is no project
        place = "/".join(p for p in os.path.dirname(d["path"]).split("/")
                         if p and not re.match(r"(?i)[\d._ -]*(?:archived?|superseded|previous|prior[ _-]issues?|old(?:er)?|void|replaced|current|latest|issued?|rev(?:ision)?[ _.-]?\w{0,3}|r\d+|v\d+)$", p)).lower()
        families.setdefault((place, re.sub(r"[ _.-]+", " ", re.sub(ISSUE, "", stem)).strip().lower(), ext.lower()), []).append(d)
for issues in families.values():
    newest = max(issues, key=lambda d: rev_rank(d["path"]))
    for d in issues:
        if d is not newest and rev_rank(newest["path"]) > rev_rank(d["path"]):
            d["older_of"], d["score"] = newest["path"], round(d["score"] / 3, 2)
# what the container has to work with: Python's own libraries and the commands, "-" before what is not there
import importlib.util
tools = {"python " + ".".join(map(str, sys.version_info[:2])): [n if n in had or importlib.util.find_spec(n) else "-" + n for n in LIBRARIES.split()],
         "commands": [n if shutil.which(n) else "-" + n for n in COMMANDS.split()]}
print(json.dumps({"docs": docs, "other": other, "tools": tools, "kinds": kinds, "scanned": scanned, "partly": partly,
                  "omitted": omitted, "omitted_dirs": sorted(omitted_dirs)[:20], "scope_instruction": scope_instruction}), file=INDEX_STDOUT)
'''

_STOP = set(
    "a an and any are as at be been before but by can could do does each file files first"
    " folder for from go has have how if in into is it its me my need needs no not of on"
    " one or our out output please should so tell than that the their them then there"
    " these they this to up us was we what when whether which who will with would you your"
    " answer back check current also make made work worked against dated happen create"
    " created review reviewed final message workspace directory part save put"
    " word date page pages phase phases batch blind filesystem package summary version"
    " draft write written working complete deliverable deliverables submission"
    " instruction brief information relevant spread across within use using state"
    " give note notes show explain include confirm identify decide provide"
    " designer engineers company".split()
)


_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _parse_date(text: str) -> str:
  """Parses a calendar date string (YYYY-MM-DD, MM/DD/YYYY, Month D, YYYY, D Month YYYY) into ISO YYYY-MM-DD."""
  t = text.strip().rstrip(".,;:)")
  if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", t):
    try:
      return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
      return ""
  if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", t):
    y = int(m.group(3))
    if y < 100:
      y += 2000 if y < 70 else 1900
    try:
      return datetime.date(y, int(m.group(1)), int(m.group(2))).isoformat()
    except ValueError:
      return ""
  if m := re.fullmatch(r"([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})", t):
    mon = _MONTHS.get(m.group(1)[:3].lower())
    if mon:
      try:
        return datetime.date(int(m.group(3)), mon, int(m.group(2))).isoformat()
      except ValueError:
        return ""
  if m := re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})", t):
    mon = _MONTHS.get(m.group(2)[:3].lower())
    if mon:
      try:
        return datetime.date(int(m.group(3)), mon, int(m.group(1))).isoformat()
      except ValueError:
        return ""
  return ""


_CUTOFF_DATE_PAT = (
    r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}"
    r"|(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?,?\s+\d{4}"
)
_CUTOFF_RE = re.compile(
    r"\b(?:records\s+as\s+they\s+stand\s+(?:at|on|as\s+of)|as\s+they\s+stand\s+(?:at|on)|"
    r"as\s+of|through|cut[- ]?off(?:\s+date)?(?:\s+(?:is|of|:))?)\s+(?:the\s+)?(" + _CUTOFF_DATE_PAT + r")\b",
    re.I,
)


def cutoff_date(instruction: str) -> str:
  """Returns ISO YYYY-MM-DD when the instruction states an explicit as-of / through cutoff date."""
  m = _CUTOFF_RE.search(instruction or "")
  return _parse_date(m.group(1)) if m else ""


def _rev_rank(path: str) -> tuple[int, int]:
  name = posixpath.basename(path)
  m = re.findall(r"(?i)(?:^|[\s._-])(?:rev|revision|issue|v)[\s._-]*(\d+)\b", name)
  if m:
    return (2, int(m[-1]))
  m2 = re.findall(r"(?i)(?:^|[\s._-])(?:rev|revision|issue)[\s._-]*([a-z])(?=$|[\s._-])", name)
  if m2:
    return (1, ord(m2[-1].upper()) - 64)
  return (0, 0)


def terms_of(instruction: str, limit: int = 32, cutoff: str = "") -> list[str]:
  """Returns the identifiers, dates, names and word pairs the task mentions."""
  body = re.split(r"^#+\s*Where to put your answer", instruction, flags=re.M)[0]
  # where the work happens is said the same way for every task, and names nothing in its documents
  body = re.sub(r"(?im)^\s*you are (?:working|operating) in\b.*?(?:\.(?=\s|$)|$)", "", body)
  # a markdown heading names a section, not a term the documents would use
  body = re.sub(r"^#+[^\n]*$", "", body, flags=re.M)
  cutoff = cutoff or cutoff_date(instruction)
  codes = re.findall(r"\b[A-Z]{1,6}-?\d[\w.-]*\b", body)
  dates = re.findall(r"\b(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b", body)
  dates += re.findall(r"\b(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])/(?:19|20)?\d{2}\b", body)
  if cutoff:
    dates = [d for d in dates if not (_parse_date(d) and _parse_date(d) > cutoff)]
  propers = re.findall(r"(?<![.?!]\s)(?<!^)\b[A-Z][a-z]{3,}\b", body, re.M)
  found = codes + dates + propers
  words = re.findall(r"[a-z][a-z-]+", body.lower())
  pairs = [
      f"{a} {b}" for a, b in zip(words, words[1:])
      if a not in _STOP and b not in _STOP
  ]
  singles = [w for w in words if len(w) > 5 and w not in _STOP]

  def unique(items):
    res = []
    for item in items:
      item = item.rstrip(".-")
      if item and item.lower() not in _STOP:
        res.append(item)
    return res

  out, seen = [], set()
  def take(items, cap):
    added = 0
    for term in unique(items):
      if len(out) >= limit or added >= cap:
        break
      if term.lower() not in seen:
        seen.add(term.lower())
        out.append(term)
        added += 1

  # Reserve quota so alphanumeric codes cannot crowd out domain pairs/singles.
  take(found, max(limit // 2, limit - 10))
  take(pairs, max(limit // 3, 4))
  take(singles, limit)
  take(found + pairs, limit)
  return out[:limit]


def command(workdir: str, instruction: str, plain: bool = False, cutoff: str = "", named: Any = ()) -> str:
  """Returns the shell command that runs the scan in the task container."""
  args = " ".join(
      shlex.quote(a)
      for a in (workdir, TEXT_DIR, json.dumps(terms_of(instruction, cutoff=cutoff)), str(COPY_QUOTA),
                str(SCAN_SECONDS), instruction, "plain" if plain else "full", json.dumps(list(named)))
  )
  return (
      f"mkdir -p {TEXT_DIR} && python3 - {args} > {INDEX_PATH}"
      f" <<'PLE_INTAKE'\n{SCRIPT}\nPLE_INTAKE"
  )


# What a text copy holds that a plain extraction loses, for the kinds of file that are there.
HOLDS = (
    (r"\.pdf$", "PDF: a table row by row, with | between its columns; a page that is a picture or has a scrambled equation says so"),
    (r"\.xls[xm]?$", "workbook: the values as its sheets show them, then the formulas, what is hidden, the comments"),
    (r"\.docx?$", "Word: tables by rows, clause numbers, comments, what tracked changes took out"),
    (r"\.dxf$", "CAD drawing: units, then the texts, symbols and shapes of each layer with their coordinates"),
    (r"\.ifc$", "building model: storey, position, section and material of each element, then the property sets"),
    (r"\.(?:eml|msg|zip)$", "mail or archive: what is attached or packed in it is read too"),
)

# a command that shows what a file holds, and one that only lists or measures files
COPY_QUOTA = 400_000_000  # characters of text copies, all documents
IMAGE_EXT = re.compile(r"\.(?:png|jpe?g|gif|bmp|tiff?|webp|svg)$", re.I)
IMAGE_ASKS = re.compile(
    r"\b(?:drawings?|figures?|photos?|photographs?|pictures?|images?|sheets?|plans?|diagrams?|schematics?|screenshots?|"
    r"elevations?|sections?|renders?|charts?|plots?|scans?|dimensioned)\b", re.I)
_GENERIC_SCOPE = frozenset(
    "site bridge north south east west central upper lower phase hospital building project tower plant road line"
    " main unit area zone block hall wing park mill dam port base yard design civil structural power water"
    " data test eval spec plan calc core new old general report memo letter contract scope admin".split()
)
CUT_NOTE = " [text extraction is incomplete; inspect the remaining original source]"


def project_branch(path: str) -> tuple[str, str] | None:
  """The project sibling group and folder, only beneath a Projects segment."""
  parts = posixpath.normpath(path).split("/")
  for i, part in enumerate(parts[:-2]):
    if part.casefold() == "projects":
      return "/".join(parts[:i + 1]), parts[i + 1]
  return None


def project_scopes(paths: list[str], instruction: str) -> tuple[dict[str, set[str]], list[str]]:
  """Uses explicit folder/ID or unique whole folder words as ranking hints.

  An ambiguous word never chooses a project. Files outside these sibling
  groups, including shared firm procedures, are unaffected.
  """
  groups: dict[str, set[str]] = {}
  for path in paths:
    branch = project_branch(path)
    if branch:
      groups.setdefault(branch[0], set()).add(branch[1])
  text = instruction.casefold()
  mentioned = lambda token: bool(re.search(r"(?<![\w-])" + re.escape(token.casefold()) + r"(?![\w-])", text))
  scopes, hints = {}, []
  for parent, siblings in groups.items():
    if len(siblings) < 2:
      continue
    words: dict[str, set[str]] = {}
    for folder in siblings:
      for word in re.split(r"[^A-Za-z0-9]+", folder):
        if word.isalpha() and len(word) >= 4 and word.casefold() not in _STOP and word.casefold() not in _GENERIC_SCOPE:
          words.setdefault(word.casefold(), set()).add(folder)
    selected = set()
    for folder in sorted(siblings):
      ids = [part for part in re.split(r"[_\s]+", folder)
             if len(part) >= 4 and re.search(r"\d", part) and not re.fullmatch(r"(?:19|20)\d{2}", part)]
      matches = ([folder] if mentioned(folder) else []) + [part for part in ids if mentioned(part)]
      matches += [word for word, owners in words.items() if owners == {folder} and mentioned(word)]
      if matches:
        selected.add(folder)
        hints.append(f"{parent}/{folder} (instruction mentions {matches[0]!r})")
    if selected:
      scopes[parent] = selected
  return scopes, hints


# a title or file name that starts with the body and number of a published standard
STANDARD_ID = re.compile(
    r"^\W{0,3}(?:ASCE(?:/SEI)?|ACI|AISC|ASTM|ASHRAE|ASME|AWS|AWWA|IEEE|NFPA|NEC|IBC|IECC|IEC|ISO|EN|BS|API|ANSI|TIA|UL|FM|UFC|UFGS|"
    r"AASHTO|SMACNA|CSA|DIN|JIS|AS/NZS|AS|NZS|GB|IS|NBC|OSHA|SDI|SJI|AISI|[Ee]urocode|EUROCODE|[0-9]{1,2}[ _]?CFR)"
    r"(?![A-Za-z])[ _.-]{0,3}(?:(?:Std|Standard|STANDARD|Code|CODE)[ _.]*)?[A-Z]?[0-9]")
def is_standard(d: dict[str, Any], libraries: Any) -> bool:
  """Whether a document is a published standard or lies in a library of them."""
  names = (str(d.get("title") or ""), posixpath.basename(d["path"]))
  if any(STANDARD_ID.match(name) for name in names) or libraries.search(d["path"]):
    return True
  # a folder of codes or references holds standards, but for the project's own criteria filed there
  return bool(re.search(r"(?:^|/)(?:codes?|references?)/", d["path"], re.I)) and not any(
      re.search(r"(?i)project|criteria|brief|requirement|basis", name) for name in names)


class Intake:
  """What the scan found, and which of those documents the model has opened."""

  def named_path(self, path: str) -> bool:
    low = path.lower()
    return bool(self._named_paths) and (low in self._named_paths or posixpath.basename(low) in self._named_bases
                                      or any(low.endswith("/" + n) for n in self._named_paths if "/" in n))

  def project_allowed(self, path: str) -> bool:
    branch = project_branch(path)
    return not branch or branch[0] not in self.project_scopes or branch[1] in self.project_scopes[branch[0]]

  def add_images(self, instruction: str, limit: int = 12) -> None:
    """Makes the image files a task asks about count as documents to open.

    A task that speaks of a drawing, a figure, a photo or a sheet is about the
    pictures in the workspace, which have no text for the scan to rank. Each one is
    added to the key documents, so the model is sent back until it has looked.
    Boilerplate/asset images (`tools/`, `.venv/`, `logo`, `banner`, `icon`, `favicon`, `captures/`)
    are excluded unless explicitly named in the task instruction.
    """
    if not IMAGE_ASKS.search(instruction):
      return
    non_evidence_img = re.compile(
        r"(?:^|/)(?:tools|mcp_servers|captures|node_modules|\.venv|venv)/"
        r"|(?:^|[/._-])(?:logo|banner|icon|favicon|avatar|badge|screenshot)[._/-]",
        re.I,
    )
    images = [p for p in self.other if IMAGE_EXT.search(p) and not p.startswith(("output/", "submission/"))
              and (self.named_path(p) or (self.project_allowed(p) and not non_evidence_img.search(p)))]
    images = sorted(images, key=lambda p: not self.named_path(p))[:limit]  # the ones the task names come first
    for p in images:
      self.docs.append({
          "path": p, "copies": [], "chars": 0, "cut": False, "score": 50.0, "hits": ["image"],
          "passage": "(an image with no text: open it with view_image)", "title": "image",
      })
      self.key.append(self.docs[-1])
    self.other = [p for p in self.other if p not in images]

  def __init__(self, output: str, key_docs: int = 8, rank_chars: int = 0,
               reference: tuple[int, Any] | None = None, named: Any = (),
               plain: bool = False, cutoff: str = ""):
    """Reads the scan's index.

    Args:
      output: The scan's JSON index.
      key_docs: How many ranked documents to track as key documents.
      rank_chars: With a length, documents longer than it rank by their terms
        per length (the score times sqrt(rank_chars / chars)); 0 ranks by the
        raw score.
      reference: (characters, folder pattern): a document longer than that, or
        in a folder the pattern matches, is reference material, searched rather
        than read whole. Key documents are then the best project documents, plus
        a few reference ones to search; None treats every document alike.
      named: File names or paths the task's text names: those documents come
        first among the key documents, whatever their score.
      plain: True when the workspace scan fell back to plain mode.
      cutoff: Optional explicit as-of cutoff date (ISO YYYY-MM-DD).
    """
    data = json.loads(output.strip().splitlines()[-1])
    self.docs = data["docs"]
    self.other = data["other"]
    self.scanned = data.get("scanned", [])
    self.partly = data.get("partly") or {}  # the pages of a document that are pictures
    self.kinds = data.get("kinds") or {}  # what a file without text is
    self.omitted = int(data.get("omitted") or 0)
    self.omitted_dirs = data.get("omitted_dirs") or []
    self.tools = data.get("tools") or {}  # what the container has to work with, "-" before what it has not
    self.plain = bool(plain or data.get("plain"))
    self.cutoff_date = cutoff or cutoff_date(data.get("scope_instruction", ""))
    self.project_scopes, self.project_hints = project_scopes(
        [p for d in self.docs for p in [d["path"]] + d.get("copies", [])] + self.other,
        data.get("scope_instruction", ""))
    wanted = {str(n).lower().lstrip("./") for n in named if n}
    bases = {posixpath.basename(n) for n in wanted}
    self._named_paths, self._named_bases = wanted, bases
    for d in self.docs:
      all_paths = [d["path"]] + list(d.get("copies") or [])
      if len(all_paths) > 1:
        best = min(all_paths, key=lambda p: (not self.named_path(p), bool(OLD_PATH.search(p)), -_rev_rank(p)[0], -_rev_rank(p)[1], p))
        if best != d["path"]:
          old_primary = d["path"]
          d["path"] = best
          d["copies"] = [old_primary if p == best else p for p in d["copies"]]
      d["named"] = any(self.named_path(p) for p in [d["path"]] + list(d.get("copies") or []))
      chars = max(int(d.get("chars") or 0), 1)
      d["rank"] = d["score"] * (min(1.0, math.sqrt(rank_chars / chars)) if rank_chars else 1.0)
      d["reference"] = bool(reference) and not d["named"] and not d.get("project") and is_standard(d, reference[1])
      d["long"] = bool(reference) and not d["reference"] and chars > reference[0]
    ranked = sorted(self.docs, key=lambda d: (not d["named"], -d["rank"]))
    def relevant(d):
      if d["named"]:
        return True
      if d["reference"]:
        return d["score"] > 0
      allowed = any(self.project_allowed(p) for p in [d["path"]] + d.get("copies", []))
      return d["score"] > 0 and allowed
    if reference:
      project = [d for d in ranked if relevant(d) and not d["reference"]][:key_docs]
      references = [d for d in ranked if relevant(d) and d["reference"]][:max(2, key_docs // 3)]
      self.key = project + references
    else:
      self.key = [d for d in ranked if relevant(d)][:key_docs]
    # the documents shown whole before the first call (the note names them, not quotes them)
    self.opened: set[str] = set()
    self.root = ""  # the workspace, set by the agent

  def _doc_tags(self, d: dict[str, Any]) -> str:
    tags = []
    if OLD_PATH.search(d["path"]):
      tags.append(" [Rev/draft?]")
    if self.cutoff_date and d.get("doc_date") and d["doc_date"] > self.cutoff_date:
      tags.append(f" [POST-CUTOFF: {d['doc_date']}]")
    if d.get("cut"):
      tags.append(CUT_NOTE)
    copies = d.get("copies") or []
    if copies:
      shown = ", ".join(copies[:3]) + (f", +{len(copies) - 3} more" if len(copies) > 3 else "")
      tags.append(f" [same bytes at: {shown}]")
    return "".join(tags)

  def note(self, limit: int = 18_000) -> str:
    """Returns the message that tells the model what is in the workspace."""
    pages = lambda d: f" ({d['pages']} pages)" if (d.get("pages") or 0) > 1 else ""
    plain_banner = (
        "\n\nWARNING: the workspace scan fell back to plain mode after a reader failure."
        " Rich PDF extraction (PyMuPDF, tables, exponents, forms), LibreOffice conversions,"
        " and deep/slow extraction were disabled; inspect original PDFs, Office files, and archives directly."
        if getattr(self, "plain", False) else ""
    )
    held = [] if getattr(self, "plain", False) else [
        says for kind, says in HOLDS if any(re.search(kind, d["path"], re.I) for d in self.docs)
    ]
    scan_alerts = [
        f"- {p} (a scan: little or no text, so the figures are in the images;"
        " look at the pages with view_image)"
        for p in self.scanned
    ] + [
        f"- {p}: page {', '.join(map(str, pg[:20]))}{' and more' if len(pg) > 20 else ''} hold{'s' * (len(pg) == 1)}"
        " a picture with little or no text; look at it with view_image"
        for p, pg in self.partly.items()
    ]
    # a key document already shown whole (the preflight's task.md) is named, not quoted again
    hits = "\n".join(
        ("- [reference: search it] " if d.get("reference") else "- [long: read by section] " if d.get("long") else "- ")
        + f"{d['path']}{pages(d)} (mentions {', '.join(d['hits'][:6])}){self._doc_tags(d)}{'; an older issue of ' + d['older_of'] if d.get('older_of') else ''}. Matching lines:\n"
        f"{d['passage']}"
        + (f"\n  Sections: {' / '.join(d['outline'])}" if d.get("long") and d.get("outline") else "")
        + ("\n  Holds: " + ", ".join(f"{d['path']}!{m}" for m in d["members"]) if d.get("members") else "")
        for d in self.key if d["path"] not in self.opened
    )
    shown = [d["path"] for d in self.key if d["path"] in self.opened]
    reference = any(d.get("reference") for d in self.key)
    seen = {d["path"] for d in self.key}
    copies = sum(len(d["copies"]) for d in self.docs)
    rest = [f"- {p} (shown in full above)" for p in shown] + [
        f"- ({copies} further files are identical copies of these)"
    ] * bool(copies) + [
        f"- {d['path']}{pages(d)}: {d['title']}{self._doc_tags(d)}" for d in self.docs if d["path"] not in seen
    ] + [
        f"- {p} ({self.kinds.get(p) or 'no text: look at it if it matters'})"
        for p in self.other
        if p not in self.scanned
    ]
    omitted_msg = ""
    if getattr(self, "omitted", 0):
      dirs = getattr(self, "omitted_dirs", [])
      omitted_msg = (f" ({self.omitted} further workspace files omitted after scan cap"
                     + (f"; affected folders include: {', '.join(dirs[:8])}" if dirs else "") + ")")
    note = (
        f"A scan of the workspace read {len(self.docs)} documents"
        + omitted_msg
        + f". A text copy of"
        f" each is at {TEXT_DIR}/<path>.txt; search them all with grep -rni before"
        " concluding that something is absent."
        + (f"\nAs-of cutoff date detected: {self.cutoff_date}; documents dated after it are marked [POST-CUTOFF]." if self.cutoff_date else "")
        + plain_banner
        + ("\nWhat a copy holds, by kind of file:\n" + "\n".join(f"- {says}." for says in held) if held else "")
        + ("\n\nScanned / image-only pages to inspect with view_image:\n" + "\n".join(scan_alerts) if scan_alerts else "")
        + "\n\nDocuments that mention the"
        + (" task's terms most. Read each project document that bears on the question,"
           " in full, before you decide anything; search the reference documents (standards,"
           " codes, long regulations) for the clauses you need rather than reading them"
           " whole. The same label can mean different things in different documents"
           if reference else
           " task's terms most. Read each one that bears on the question, in full,"
           " before you decide anything; the same label can mean different things in"
           " different documents")
        + f":\n{hits or '- (none)'}"
        + ("\n\nProject-folder ranking hint: " + "; ".join(self.project_hints[:6])
           + ". Other sibling project files remain indexed and searchable, but are not compulsory key reads"
           " unless named by the task. This hint does not establish that they are irrelevant."
           if self.project_hints else "")
        + "".join(f"\n\nThis container's {kind}: " + (" ".join(n for n in names if n[0] != "-") or "none of the usual ones")
                  + ("; not there: " + " ".join(n[1:] for n in names if n[0] == "-") if any(n[0] == "-" for n in names) else "") + "."
                  for kind, names in self.tools.items()).replace("\n\nThis container's commands", "\nIts commands")
        + "\n\nOther files:\n"
        + "\n".join(rest)
    )
    return note if len(note) <= limit else note[:limit] + "\n[list truncated]"

