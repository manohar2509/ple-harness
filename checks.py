"""Checks deliverables in code before the work is accepted.

A script in the task container opens every file the task created or changed and
reports faults that need no judgement: unreadable or empty files, leftover
placeholders, spreadsheet error values and out-of-date copies inside a zip.
"""

import json
import re
import shlex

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
    r"\bTODO\b|\bTBD\b|\bFIXME\b|lorem ipsum|\bX{3,}\b|\[(?:insert|add|your|name|date|tbd)\b[^\]\n]{0,40}\]"
    r"|<(?:insert|your|name|date|value|placeholder)[^<>\n]{0,40}>", re.I)
CELL = re.compile(r"<c\b([^>]*?)(?<!/)>(.*?)</c>", re.S)
TEXT = {".txt", ".md", ".csv", ".json", ".html", ".yaml", ".yml"}
OFFICE = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml"}
problems = []

def report(path, what):
    problems.append(f"{os.path.relpath(path, root)}: {what}")

def check_text(name, path, text):
    found = sorted({m.group(0) for m in PLACEHOLDER.finditer(text)})
    if found:
        report(path, f"{name}leftover placeholder text: {', '.join(found[:5])}")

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
for path in sorted(changed + [p for p in untouched if os.path.getsize(p)], key=named_first)[:100]:
    if os.path.getsize(path) > 50_000_000:
        continue
    with open(path, "rb") as f:
        data = f.read()
    if not path.lower().endswith(".zip"):
        check(path, data)
        continue
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        members = [i for i in z.infolist() if not i.is_dir()][:200]
        for info in members:
            inside = z.read(info)
            base = os.path.basename(info.filename)
            loose = by_name.get(base, [])
            if loose and all(open(p, "rb").read() != inside for p in loose):
                report(path, f"its copy of {base} differs from the current file; rebuild the zip")
            elif not loose:
                check(path, inside, info.filename)
        if not members:
            report(path, "the zip is empty")
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        report(path, f"not a readable zip: {exc}")

if not changed:
    problems.append("no file was created or changed in the workspace")
print(json.dumps(problems[:40]))
'''


NAMED = re.compile(r"(?<![\w/.-])((?:output|outputs|submission)/[\w./-]*\w\.\w{1,5})(?![\w/-])")


def named_files(instruction: str) -> list[str]:
  """Returns the files under an output folder that the instruction names."""
  return sorted(set(NAMED.findall(instruction)))[:30]


def command(workdir: str, mark: str, instruction: str = "") -> str:
  """Returns the shell command that runs the checks in the task container."""
  args = " ".join(
      shlex.quote(a)
      for a in [workdir, mark, START_MANIFEST, *named_files(instruction)]
  )
  return f"python3 - {args} > {REPORT_PATH} <<'PLE_CHECKS'\n{SCRIPT}\nPLE_CHECKS"


def parse(data: bytes) -> list[str]:
  """Returns the problems in the report the script wrote."""
  return [str(p) for p in json.loads(data.decode("utf-8", "replace"))]
