"""Reads every document in the workspace before the model starts.

A script in the task container writes a text copy of each document under
TEXT_DIR and ranks the documents by how many of the task's own terms they
mention. Nothing here depends on a particular task: the terms come from the
instruction, and the files from the workspace.
"""

import json
import math
import os
import posixpath
import re
import shlex
from typing import Any

TEXT_DIR = "/tmp/ple_work/text"
# the index goes through a file: printed output is cut off for large workspaces
INDEX_PATH = "/tmp/ple_work/intake.json"

# Runs in the task container with its own python3: argv is the workspace, the
# output folder and the terms as JSON. It needs only the standard library; PDF
# text also needs PyMuPDF or pdftotext.
SCRIPT = r'''
import email, hashlib, html, json, math, os, re, subprocess, sys, zipfile
from email import policy
# Keep library notices out of the JSON index redirected by command().
INDEX_STDOUT, sys.stdout = sys.stdout, sys.stderr

root, out, terms = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
RICH = len(sys.argv) > 4 and sys.argv[4] == "1"
SAFE = len(sys.argv) > 5 and sys.argv[5] == "1"  # whole-text identity, and a quota on the copies
QUOTA = int(sys.argv[6]) if len(sys.argv) > 6 else 10**12
written = 0
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv"}
PLAIN = {".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".log", ".ics"}
LIMIT = 400_000
COPY_LIMIT = 5_000_000  # the text copy on disk; LIMIT only bounds what is ranked

def unxml(data):
    data = re.sub(r"</(w:p|a:p|row|w:tr)>", "\n", data)
    data = re.sub(r"</(w:tc|c)>", " | ", data)
    return html.unescape(re.sub(r"<[^>]+>", "", data))

def notes(page):
    """Returns the text of a page's comments and markups, which get_text skips."""
    if not RICH:
        return ""
    try:
        found = []
        for a in page.annots() or []:
            info = a.info or {}
            text = " ".join((info.get("content") or "").split())
            if text:
                found.append(f"[annotation by {info.get('title') or 'unknown'}] {text}")
        return ("\n" + "\n".join(found[:40])) if found else ""
    except Exception:
        return ""

def pdf(path):
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        with fitz.open(path) as doc:
            return "\n".join(f"[page {i + 1}]\n{p.get_text()}{notes(p)}" for i, p in enumerate(doc))
    except ImportError:
        return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True,
                              text=True, timeout=60, check=True).stdout

def sheet_names(z):
    """Maps each worksheet part to the name the workbook gives it."""
    try:
        book = z.read("xl/workbook.xml").decode("utf-8", "replace")
        rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8", "replace")
        target = {}
        for tag in re.findall(r"<Relationship\b[^>]*>", rels):
            rid, to = re.search(r'Id="([^"]+)"', tag), re.search(r'Target="([^"]+)"', tag)
            if rid and to:
                target[rid.group(1)] = "xl/" + to.group(1).lstrip("/").removeprefix("xl/")
        names = {}
        for tag in re.findall(r"<sheet\b[^>]*>", book):
            name, rid = re.search(r'name="([^"]*)"', tag), re.search(r'r:id="([^"]+)"', tag)
            if name and rid and rid.group(1) in target:
                names[target[rid.group(1)]] = html.unescape(name.group(1))
        return names
    except Exception:
        return {}

def office(path, ext):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if ext == ".docx":
            body = unxml(z.read("word/document.xml").decode("utf-8", "replace"))
            if RICH:
                for kind, pattern in (("header", r"word/header\d*\.xml"), ("footer", r"word/footer\d*\.xml"),
                                      ("footnotes", r"word/footnotes\.xml"), ("endnotes", r"word/endnotes\.xml"),
                                      ("comments", r"word/comments\.xml")):
                    for n in sorted(n for n in names if re.fullmatch(pattern, n)):
                        extra = unxml(z.read(n).decode("utf-8", "replace")).strip()
                        if extra:
                            body += f"\n[{kind}]\n{extra}"
            return body
        if ext == ".pptx":
            slides = sorted(n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n))
            return "\n".join(unxml(z.read(n).decode("utf-8", "replace")) for n in slides)
        shared = []
        if "xl/sharedStrings.xml" in names:
            xml = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
            shared = [unxml(s) for s in re.findall(r"<si>(.*?)</si>", xml, re.S)]
        called = sheet_names(z) if RICH else {}
        lines = []
        for n in sorted(n for n in names if re.match(r"xl/worksheets/[^/]+\.xml$", n)):
            try:
                xml = z.read(n).decode("utf-8", "replace")
                lines.append(f"[{called.get(n) or os.path.basename(n)[:-4]}]")
                for row in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S):
                    cells = []
                    for attrs, body in re.findall(r"<c ([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                        value = re.search(r"<v>(.*?)</v>", body or "", re.S)
                        try:
                            if 't="s"' in attrs and value:
                                cells.append(shared[int(value.group(1))].strip())
                            elif value:
                                cells.append(html.unescape(value.group(1)))
                            elif body:
                                cells.append(unxml(body).strip())
                        except (IndexError, ValueError):
                            cells.append("?")
                    lines.append(" | ".join(cells))
            except Exception:
                lines.append("[this sheet could not be read]")
        return "\n".join(lines)

def ifc_summary(path):
    """What an IFC file holds: entity counts, names and descriptions, no library needed."""
    counts, names = {}, []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.match(r"#\d+\s*=\s*(IFC[A-Z0-9]+)\s*\((.*)", line)
            if not m:
                continue
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
            if len(names) < 60 and m.group(1) in ("IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCSPACE"):
                names.append(m.group(1) + " " + " ".join(m.group(2).split())[:120])
    top = ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:25])
    return "IFC model summary\nEntity counts: " + top + "\n" + "\n".join(names)

def dxf_summary(path):
    """What an ASCII DXF drawing holds: layers, entity counts and the text on it."""
    with open(path, encoding="utf-8", errors="replace") as f:
        raw = f.read(40_000_000).splitlines()
    pairs = [(raw[i].strip(), raw[i + 1].strip()) for i in range(0, len(raw) - 1, 2)]
    layers, counts, texts, section, kind = [], {}, [], "", ""
    for code, val in pairs:
        if code == "0":
            kind = val
            if val == "ENDSEC":
                section = ""
            if section == "ENTITIES" and val not in ("SECTION", "ENDSEC"):
                counts[val] = counts.get(val, 0) + 1
        elif code == "2" and kind == "SECTION":
            section = val
        elif code == "2" and kind == "LAYER" and val not in layers:
            layers.append(val)
        elif code in ("1", "3") and section == "ENTITIES" and kind in ("TEXT", "MTEXT", "ATTRIB") and len(texts) < 200:
            texts.append(val[:160])
    top = ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:20])
    return ("DXF drawing summary\nLayers: " + ", ".join(layers[:60]) + "\nEntities: " + top
            + "\nText on the drawing:\n" + "\n".join(texts))

def text_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return pdf(path)
    if ext in (".docx", ".xlsx", ".xlsm", ".pptx"):
        return office(path, ext)
    if RICH and ext == ".ifc":
        return ifc_summary(path)
    if RICH and ext == ".dxf":
        return dxf_summary(path)
    if ext == ".eml":
        with open(path, "rb") as f:
            msg = email.message_from_binary_file(f, policy=policy.default)
        body = msg.get_body(preferencelist=("plain", "html"))
        head = "".join(f"{k}: {msg[k]}\n" for k in ("From", "To", "Date", "Subject") if msg[k])
        return head + (body.get_content() if body else "")
    if ext in PLAIN:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(COPY_LIMIT + 1 if RICH else LIMIT + 1)
    return None

def mentions(term, low):
    t = term.lower()
    if RICH and (len(t) <= 3 or (len(t) <= 5 and re.search(r"\d", t))) and " " not in t:
        # a short identifier is a word of its own: A1 is not in A1010
        return re.search(r"(?<![\w.])" + re.escape(t) + r"(?![\w])", low) is not None
    return t in low

OLD_PATH = re.compile(r"supersed|archiv|obsolete|withdrawn|cancell?ed|outdated|deprecated|(?<![a-z])old(?![a-z])", re.I)
docs, other, scanned, seen = [], [], [], {}
for folder, dirs, files in os.walk(root):
    dirs[:] = sorted(d for d in dirs if d not in SKIP)
    for name in sorted(files):
        path = os.path.join(folder, name)
        rel = os.path.relpath(path, root)
        if os.path.islink(path) or len(docs) + len(other) >= (2000 if RICH else 600):
            continue
        try:
            text = text_of(path)
        except Exception:
            text = None
        if RICH and path.lower().endswith(".pdf") and text is not None:
            pages = len(re.findall(r"\[page \d+\]", text)) or text.count("\f") or 1
            if len(re.sub(r"\[page \d+\]|\s", "", text)) < 40 * pages:
                scanned.append(rel)
        if text is None or not text.strip():
            other.append(rel)
            continue
        cut = RICH and len(text) > COPY_LIMIT
        full = text[:COPY_LIMIT] if RICH else text[:LIMIT]
        if cut:
            full += f"\n[TRUNCATED at {COPY_LIMIT} characters: the original is longer]\n"
        whole = text
        text = text[:LIMIT]
        # two documents alike in their first LIMIT characters are not copies if they differ later
        # Extraction can stop before the original ends. Identity must include
        # the entire source, not only its extracted prefix.
        source_hash = hashlib.sha256()
        with open(path, "rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                source_hash.update(block)
        digest = source_hash.hexdigest() if SAFE else hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()
        if digest in seen:
            seen[digest]["copies"].append(rel)
            continue
        if SAFE and written + len(full) > QUOTA:
            room = max(QUOTA - written, 0)
            marker = "\n[TRUNCATED: extraction quota reached; inspect the original]\n"
            full = full[:max(0, room - len(marker))] + marker[:room]
            cut = True
        written += len(full)
        copy = os.path.join(out, rel + ".txt")
        os.makedirs(os.path.dirname(copy), exist_ok=True)
        with open(copy, "w", encoding="utf-8") as f:
            f.write(full)
        with open(copy + ".sha256", "w", encoding="ascii") as f:
            f.write(source_hash.hexdigest())
        with open(copy + ".text.sha256", "w", encoding="ascii") as f:
            f.write(hashlib.sha256(full.encode("utf-8")).hexdigest())
        lines = [" ".join(l.split()) for l in text.splitlines()]
        lines = [l for l in lines if len(l) > 3 and not l.startswith("[")]
        # Rank over the extracted content, including requirements after the
        # preview boundary; keep only matching passages in the small index.
        low = whole.lower()
        if len(whole) > LIMIT:
            extra = [" ".join(line.split())[:1000] for line in whole[LIMIT:].splitlines()
                     if any(mentions(t, line.lower()) for t in terms)][:200]
            lines += extra
        docs.append({"path": rel, "copies": [], "chars": len(text), "cut": bool(cut), "title": (lines or [""])[0][:90],
                     "source_sha256": source_hash.hexdigest(),
                     "text_sha256": hashlib.sha256(full.encode("utf-8")).hexdigest(),
                     "hits": [t for t in terms if mentions(t, low)],
                     "lines": lines})
        seen[digest] = docs[-1]

count = {t: sum(t in d["hits"] for d in docs) for t in terms}
for d in docs:
    weight = {t: math.log(1 + len(docs) / count[t]) for t in d["hits"]}
    d["score"] = round(sum(weight.values()), 2)
    if RICH and OLD_PATH.search(d["path"]):
        d["score"] = round(d["score"] / 3, 2)  # an archived or superseded file ranks below the governing ones
    best = max(d["lines"], default="", key=lambda l: sum(
        w for t, w in weight.items() if t.lower() in l.lower()))
    d["snippet"] = best[:160] if weight else ""
    # the best-matching lines, each with the two that follow, in document order
    value = [sum(w for t, w in weight.items() if t.lower() in l.lower()) for l in d["lines"]]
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
    del d["lines"]
print(json.dumps({"docs": docs, "other": other[:100], "scanned": scanned[:50]}), file=INDEX_STDOUT)
'''

_STOP = set(
    "a an and any are as at be been before but by can could do does each file files first"
    " folder for from go has have how if in into is it its me my need needs no not of on"
    " one or our out output please should so tell than that the their them then there"
    " these they this to up us was we what when whether which who will with would you your"
    " answer back check current also make made work worked against dated happen create"
    " created review reviewed final message workspace directory part save put".split()
)


def terms_of(instruction: str, limit: int = 24) -> list[str]:
  """Returns the identifiers, dates, names and word pairs the task mentions."""
  body = re.split(r"^#+\s*Where to put your answer", instruction, flags=re.M)[0]
  if TERMS_NO_HEADINGS:
    # a markdown heading names a section, not a term the documents would use
    body = re.sub(r"^#+[^\n]*$", "", body, flags=re.M)
  found = re.findall(r"\b[A-Z]{1,6}-?\d[\w.-]*\b", body)
  found += re.findall(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b", body)
  found += re.findall(r"(?<![.?!]\s)(?<!^)\b[A-Z][a-z]{3,}\b", body, re.M)
  words = re.findall(r"[a-z][a-z-]+", body.lower())
  pairs = [
      f"{a} {b}" for a, b in zip(words, words[1:])
      if a not in _STOP and b not in _STOP
  ]
  singles = [w for w in words if len(w) > 5 and w not in _STOP]
  out, seen = [], set()
  for term in found + pairs + singles:
    term = term.rstrip(".-")
    if term and term.lower() not in seen and term.lower() not in _STOP:
      seen.add(term.lower())
      out.append(term)
  return out[:limit]


def command(workdir: str, instruction: str, rich: bool = True) -> str:
  """Returns the shell command that runs the scan in the task container."""
  args = " ".join(
      shlex.quote(a)
      for a in (workdir, TEXT_DIR, json.dumps(terms_of(instruction)), "1" if rich else "0", "1" if DEDUP_SAFE else "0", str(COPY_QUOTA))
  )
  return (
      f"mkdir -p {TEXT_DIR} && python3 - {args} > {INDEX_PATH}"
      f" <<'PLE_INTAKE'\n{SCRIPT}\nPLE_INTAKE"
  )


# a command that shows what a file holds, and one that only lists or measures files
READ_COMMAND = re.compile(
    r"\b(cat|head|tail|sed|awk|grep|rg|less|more|nl|cut|strings|xxd|od|pdftotext|pandoc|unzip|python3?|csvlook|jq)\b"
)
LIST_ONLY = re.compile(r"^\W*(ls|find|tree|stat|du|file|wc|md5sum|sha\d*sum)\b")


TERMS_NO_HEADINGS = os.environ.get("TERMS_NO_HEADINGS", "1") != "0"
READ_CLIPPED = os.environ.get("READ_CLIPPED", "1") != "0"
DEDUP_SAFE = os.environ.get("DEDUP_SAFE", "1") != "0"
COPY_QUOTA = int(os.environ.get("COPY_QUOTA", "400000000"))  # characters of text copies, all documents
RECEIPTS = os.environ.get("READ_RECEIPTS", "1") != "0"
IMAGE_EXT = re.compile(r"\.(?:png|jpe?g|gif|bmp|tiff?|webp)$", re.I)
IMAGE_ASKS = re.compile(
    r"\b(?:drawings?|figures?|photos?|photographs?|pictures?|images?|sheets?|plans?|diagrams?|schematics?|screenshots?|"
    r"elevations?|sections?|renders?|charts?|plots?|scans?|dimensioned)\b", re.I)
CUT_NOTE = " [text extraction is incomplete; inspect the remaining original source]"


class Intake:
  """What the scan found, and which of those documents the model has opened."""

  def add_images(self, instruction: str, limit: int = 6) -> None:
    """Makes the image files a task asks about count as documents to open.

    A task that speaks of a drawing, a figure, a photo or a sheet is about the
    pictures in the workspace, which have no text for the scan to rank. Each one is
    added to the key documents, so the model is sent back until it has looked.
    """
    if not IMAGE_ASKS.search(instruction):
      return
    images = [p for p in self.other if IMAGE_EXT.search(p) and not p.startswith(("output/", "submission/"))][:limit]
    for p in images:
      self.docs.append({
          "path": p, "copies": [], "chars": 0, "cut": False, "score": 50.0, "hits": ["image"],
          "passage": "(an image with no text: open it with view_image)", "title": "image",
      })
      self.key.append(self.docs[-1])
    self.other = [p for p in self.other if p not in images]

  def __init__(self, output: str, key_docs: int = 8, rank_chars: int = 0,
               reference: tuple[int, Any] | None = None, named: Any = ()):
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
    """
    data = json.loads(output.strip().splitlines()[-1])
    self.docs = data["docs"]
    self.other = data["other"]
    self.scanned = data.get("scanned", [])
    wanted = {str(n).lower().lstrip("./") for n in named if n}
    bases = {posixpath.basename(n) for n in wanted}
    for d in self.docs:
      low = d["path"].lower()
      d["named"] = bool(wanted) and (low in wanted or posixpath.basename(low) in bases
                                     or any(low.endswith("/" + n) for n in wanted if "/" in n))
      chars = max(int(d.get("chars") or 0), 1)
      d["rank"] = d["score"] * (min(1.0, math.sqrt(rank_chars / chars)) if rank_chars else 1.0)
      d["reference"] = bool(reference) and (chars > reference[0] or bool(reference[1].search(d["path"])))
    ranked = sorted(self.docs, key=lambda d: (not d["named"], -d["rank"]))
    relevant = lambda d: d["score"] > 0 or d["named"]
    if reference:
      project = [d for d in ranked if relevant(d) and not d["reference"]][:key_docs]
      references = [d for d in ranked if relevant(d) and d["reference"]][:max(2, key_docs // 3)]
      self.key = project + references
    else:
      self.key = [d for d in ranked if relevant(d)][:key_docs]
    self.opened: set[str] = set()
    self.covered: dict[str, list[tuple[int, int]]] = {}  # merged line intervals, bounded by reads
    self.inspected: set[str] = set()  # excerpts/searches, not whole-source coverage
    self.root = ""  # the workspace, set by the agent

  def note(self, limit: int = 18000) -> str:
    """Returns the message that tells the model what is in the workspace."""
    # a key document already shown whole (the preflight's task.md) is named, not quoted again
    hits = "\n".join(
        ("- [reference: search it] " if d.get("reference") else "- ")
        + f"{d['path']} (mentions {', '.join(d['hits'][:6])}){CUT_NOTE * bool(d.get('cut'))}. Matching lines:\n"
        f"{d['passage']}"
        for d in self.key if d["path"] not in self.opened
    )
    shown = [d["path"] for d in self.key if d["path"] in self.opened]
    reference = any(d.get("reference") for d in self.key)
    seen = {d["path"] for d in self.key}
    copies = sum(len(d["copies"]) for d in self.docs)
    rest = [f"- {p} (shown in full above)" for p in shown] + [
        f"- ({copies} further files are identical copies of these)"
    ] * bool(copies) + [
        f"- {d['path']}: {d['title']}{CUT_NOTE * bool(d.get('cut'))}" for d in self.docs if d["path"] not in seen
    ] + [
        f"- {p} (no text: look at it if it matters)"
        for p in self.other
        if p not in self.scanned
    ] + [
        f"- {p} (a scan: little or no text, so the figures are in the images;"
        " look at the pages with view_image)"
        for p in self.scanned
    ]
    note = (
        f"A scan of the workspace read {len(self.docs)} documents. A text copy of"
        f" each is at {TEXT_DIR}/<path>.txt; search them all with grep -rni before"
        " concluding that something is absent.\n\nDocuments that mention the"
        + (" task's terms most. Read each project document that bears on the question,"
           " in full, before you decide anything; search the reference documents (standards,"
           " codes, long regulations) for the clauses you need rather than reading them"
           " whole. The same label can mean different things in different documents"
           if reference else
           " task's terms most. Read each one that bears on the question, in full,"
           " before you decide anything; the same label can mean different things in"
           " different documents")
        + f":\n{hits or '- (none)'}\n\nOther files:\n"
        + "\n".join(rest)
    )
    return note if len(note) <= limit else note[:limit] + "\n[list truncated]"

  def saw(self, arguments: str, name: str = "", result: str = "", strict: bool = False) -> None:
    """Marks the documents a tool call names.

    Args:
      arguments: The call's arguments as the model sent them.
      name: The tool's name.
      result: What the tool returned.
      strict: Count a document only if the call read it and succeeded: a failed
        call, a listing or a write does not.
    """
    if strict:
      if name in ("read_file", "view_image"):
        ok = not result.startswith("error")
      elif name == "bash":
        ok = result.startswith("exit code 0") and bool(READ_COMMAND.search(arguments)) and not LIST_ONLY.search(arguments)
      else:
        ok = False
      if not ok:
        return
    if not RECEIPTS:
      for doc in self.docs:
        if posixpath.basename(doc["path"]) in arguments:
          self.opened.add(doc["path"])
      return
    if strict and name == "read_file" and re.search(r"is a binary file|is an image \(", result[:200]):
      return  # a notice that the file is binary shows nothing of it
    span = re.match(r"\[lines (\d+)-(\d+) of (\d+)\]", result) if name == "read_file" else None
    clipped = re.search(r"\[clipped: (\d+) of (\d+) characters shown", result) if READ_CLIPPED else None
    shown = int(clipped.group(1)) / max(int(clipped.group(2)), 1) if clipped else 1.0
    for doc in self.matches(arguments):
      self.inspected.add(doc["path"])
      if strict and name == "bash":
        try:
          command = json.loads(arguments).get("command", "")
        except (ValueError, TypeError, AttributeError):
          command = ""
        # A match, script or preview can be useful evidence, but it does not
        # establish source coverage. Count only simple whole-text reads here;
        # read_file's ranged receipts track partial coverage precisely.
        if (not re.match(r"^\s*(?:cat|pdftotext|pandoc)\s", command)
            or re.search(r"[|;&<>]|\$\(|`", command)
            or clipped or "[incomplete output" in result):
          continue
      if span:
        # a slice counts once the slices read cover half the file; a slice the
        # output guard clipped counts only for the share of it that was shown
        first, last, total = (int(g) for g in span.groups())
        # A range header describes requested lines, not necessarily exposed
        # lines. Head/tail clipping gives no trustworthy contiguous coverage.
        if clipped or "[incomplete output" in result:
          continue
        body = result[span.end():].lstrip("\n")
        actual = min(last - first + 1, len(body.splitlines()))
        if not actual:
          continue
        intervals = self.covered.setdefault(doc["path"], [])
        intervals.append((first, first + actual - 1))
        merged = []
        for lo, hi in sorted(intervals):
          if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
          else:
            merged.append((lo, hi))
        self.covered[doc["path"]] = merged
        if total > 80 and sum(hi - lo + 1 for lo, hi in merged) * 2 < total:
          continue
      elif shown < 0.5:
        continue  # most of what the call read was clipped away
      self.opened.add(doc["path"])

  def matches(self, arguments: str) -> list[dict]:
    """Returns the documents whose own path a call names, not just a same name."""
    by_path = {path: d for d in self.docs for path in [d["path"]] + d.get("copies", [])}
    by_name: dict[str, list[dict]] = {}
    for path, d in by_path.items():
      group = by_name.setdefault(posixpath.basename(path), [])
      if d not in group:
        group.append(d)
    found = {}
    tokens = []
    try:
      args = json.loads(arguments)
      if isinstance(args, dict):
        tokens += [v for k, v in args.items() if k in {"path", "file_path", "filename"} and isinstance(v, str)]
        if isinstance(args.get("command"), str):
          tokens += shlex.split(args["command"])
    except (ValueError, TypeError):
      pass
    tokens += re.findall(r"[\w./~@+-]+\.[A-Za-z0-9]{1,5}(?![\w])", arguments)
    for token in tokens:
      rel = None
      if self.root and token.startswith(self.root + "/"):
        rel = token[len(self.root) + 1:]
      elif token.startswith(TEXT_DIR + "/"):
        rel = token[len(TEXT_DIR) + 1:]
        rel = rel[:-4] if rel.endswith(".txt") and rel[:-4] in by_path else rel
      elif not token.startswith("/"):
        rel = posixpath.normpath(token.removeprefix("./"))
      if rel in by_path:
        found[rel] = by_path[rel]
      elif "/" not in token.strip("/") and len(by_name.get(posixpath.basename(token), [])) == 1:
        # a bare name that only one document has
        doc = by_name[posixpath.basename(token)][0]
        found[doc["path"]] = doc
    return list(found.values())

  def text_path(self, doc: dict) -> str:
    return f"{TEXT_DIR}/{doc['path']}.txt"

  def unread(self) -> list[dict]:
    """The key documents not yet read; reference documents are searched, not read, so they are left out."""
    return [d for d in self.key if d["path"] not in self.opened and not d.get("reference")]
