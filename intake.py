"""Reads every document in the workspace before the model starts.

A script in the task container writes a text copy of each document under
TEXT_DIR and ranks the documents by how many of the task's own terms they
mention. Nothing here depends on a particular task: the terms come from the
instruction, and the files from the workspace.
"""

import json
import posixpath
import re
import shlex

TEXT_DIR = "/tmp/ple_work/text"
# the index goes through a file: printed output is cut off for large workspaces
INDEX_PATH = "/tmp/ple_work/intake.json"

# Runs in the task container with its own python3: argv is the workspace, the
# output folder and the terms as JSON. It needs only the standard library; PDF
# text also needs PyMuPDF or pdftotext.
SCRIPT = r'''
import email, hashlib, html, json, math, os, re, subprocess, sys, zipfile
from email import policy

root, out, terms = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv"}
PLAIN = {".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".log", ".ics"}
LIMIT = 400_000

def unxml(data):
    data = re.sub(r"</(w:p|a:p|row|w:tr)>", "\n", data)
    data = re.sub(r"</(w:tc|c)>", " | ", data)
    return html.unescape(re.sub(r"<[^>]+>", "", data))

def pdf(path):
    try:
        import fitz
        with fitz.open(path) as doc:
            return "\n".join(f"[page {i + 1}]\n{p.get_text()}" for i, p in enumerate(doc))
    except ImportError:
        return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True,
                              text=True, timeout=60, check=True).stdout

def office(path, ext):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if ext == ".docx":
            return unxml(z.read("word/document.xml").decode("utf-8", "replace"))
        if ext == ".pptx":
            slides = sorted(n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n))
            return "\n".join(unxml(z.read(n).decode("utf-8", "replace")) for n in slides)
        shared = []
        if "xl/sharedStrings.xml" in names:
            xml = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
            shared = [unxml(s) for s in re.findall(r"<si>(.*?)</si>", xml, re.S)]
        lines = []
        for n in sorted(n for n in names if re.match(r"xl/worksheets/[^/]+\.xml$", n)):
            xml = z.read(n).decode("utf-8", "replace")
            lines.append(f"[{os.path.basename(n)[:-4]}]")
            for row in re.findall(r"<row[^>]*>(.*?)</row>", xml, re.S):
                cells = []
                for attrs, body in re.findall(r"<c ([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                    value = re.search(r"<v>(.*?)</v>", body or "", re.S)
                    if 't="s"' in attrs and value:
                        cells.append(shared[int(value.group(1))].strip())
                    elif value:
                        cells.append(html.unescape(value.group(1)))
                    elif body:
                        cells.append(unxml(body).strip())
                lines.append(" | ".join(cells))
        return "\n".join(lines)

def text_of(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return pdf(path)
    if ext in (".docx", ".xlsx", ".xlsm", ".pptx"):
        return office(path, ext)
    if ext == ".eml":
        with open(path, "rb") as f:
            msg = email.message_from_binary_file(f, policy=policy.default)
        body = msg.get_body(preferencelist=("plain", "html"))
        head = "".join(f"{k}: {msg[k]}\n" for k in ("From", "To", "Date", "Subject") if msg[k])
        return head + (body.get_content() if body else "")
    if ext in PLAIN and os.path.getsize(path) < 5_000_000:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(LIMIT)
    return None

docs, other, seen = [], [], {}
for folder, dirs, files in os.walk(root):
    dirs[:] = sorted(d for d in dirs if d not in SKIP)
    for name in sorted(files):
        path = os.path.join(folder, name)
        rel = os.path.relpath(path, root)
        if os.path.islink(path) or len(docs) + len(other) >= 600:
            continue
        try:
            text = text_of(path)
        except Exception:
            text = None
        if text is None or not text.strip():
            other.append(rel)
            continue
        text = text[:LIMIT]
        digest = hashlib.sha1(text.encode()).hexdigest()
        if digest in seen:
            seen[digest]["copies"].append(rel)
            continue
        copy = os.path.join(out, rel + ".txt")
        os.makedirs(os.path.dirname(copy), exist_ok=True)
        with open(copy, "w", encoding="utf-8") as f:
            f.write(text)
        lines = [" ".join(l.split()) for l in text.splitlines()]
        lines = [l for l in lines if len(l) > 3 and not l.startswith("[")]
        low = text.lower()
        docs.append({"path": rel, "copies": [], "chars": len(text), "title": (lines or [""])[0][:90],
                     "hits": [t for t in terms if t.lower() in low],
                     "lines": lines})
        seen[digest] = docs[-1]

count = {t: sum(t in d["hits"] for d in docs) for t in terms}
for d in docs:
    weight = {t: math.log(1 + len(docs) / count[t]) for t in d["hits"]}
    d["score"] = round(sum(weight.values()), 2)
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
print(json.dumps({"docs": docs, "other": other[:100]}))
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


def command(workdir: str, instruction: str) -> str:
  """Returns the shell command that runs the scan in the task container."""
  args = " ".join(
      shlex.quote(a)
      for a in (workdir, TEXT_DIR, json.dumps(terms_of(instruction)))
  )
  return (
      f"mkdir -p {TEXT_DIR} && python3 - {args} > {INDEX_PATH}"
      f" <<'PLE_INTAKE'\n{SCRIPT}\nPLE_INTAKE"
  )


class Intake:
  """What the scan found, and which of those documents the model has opened."""

  def __init__(self, output: str, key_docs: int = 8):
    data = json.loads(output.strip().splitlines()[-1])
    self.docs = data["docs"]
    self.other = data["other"]
    ranked = sorted(self.docs, key=lambda d: -d["score"])
    self.key = [d for d in ranked if d["score"] > 0][:key_docs]
    self.opened: set[str] = set()

  def note(self, limit: int = 18000) -> str:
    """Returns the message that tells the model what is in the workspace."""
    hits = "\n".join(
        f"- {d['path']} (mentions {', '.join(d['hits'][:6])}). Matching lines:\n"
        f"{d['passage']}"
        for d in self.key
    )
    seen = {d["path"] for d in self.key}
    copies = sum(len(d["copies"]) for d in self.docs)
    rest = [
        f"- ({copies} further files are identical copies of these)"
    ] * bool(copies) + [
        f"- {d['path']}: {d['title']}" for d in self.docs if d["path"] not in seen
    ] + [f"- {p} (no text: look at it if it matters)" for p in self.other]
    note = (
        f"A scan of the workspace read {len(self.docs)} documents. A text copy of"
        f" each is at {TEXT_DIR}/<path>.txt; search them all with grep -rni before"
        " concluding that something is absent.\n\nDocuments that mention the"
        " task's terms most. Read each one that bears on the question, in full,"
        " before you decide anything; the same label can mean different things in"
        f" different documents:\n{hits or '- (none)'}\n\nOther files:\n"
        + "\n".join(rest)
    )
    return note if len(note) <= limit else note[:limit] + "\n[list truncated]"

  def saw(self, arguments: str) -> None:
    """Marks the documents a tool call names."""
    for doc in self.docs:
      if posixpath.basename(doc["path"]) in arguments:
        self.opened.add(doc["path"])

  def text_path(self, doc: dict) -> str:
    return f"{TEXT_DIR}/{doc['path']}.txt"

  def unread(self) -> list[dict]:
    return [d for d in self.key if d["path"] not in self.opened]
