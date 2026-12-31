# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The limits check: the worker's own checker, run by the harness on the delivered files.

The worker knows the limits; the harness makes sure that they are tested on the files that
are handed over, on all of them, and that nothing is excused without the source's words.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
from typing import Any

import checks
from intake import OLD_NAME
import solids
import taskbridge
from config import (LIMITS_AGREE, LIMITS_ASK, LIMITS_BACK, LIMITS_CHECK, LIMITS_FORM, LIMITS_MIN_SEC, LIMITS_MOST, LIMITS_OBJECTIVE,
                    LIMITS_PATH, LIMITS_PROSE, LIMITS_REPORT, LIMITS_ROUNDS, LIMITS_STILL, LIMITS_RUN_SEC, OBJECTIVE, START_MARK,
                    LIMIT_WORDS, SCORE_CUE)
from core.util import unwrap, task_brief
from snippets import MOVED_IN

# Runs in the task container. argv: the task folder, the start mark, the checker, the seconds it
# may take, where the report goes, the folder of text copies, the prose extensions (JSON), the task text.
LIMITS_SCRIPT = r'''
import ast, csv, hashlib, html, io, json, os, re, resource, shutil, signal, subprocess, sys, tempfile, tokenize, zipfile
OLD_NAME = ''' + repr(OLD_NAME) + '\n' + checks.XLSX_ROWS + checks.NUMBERS + checks.UNITS_CONV + checks.CLAUSES + checks.WORDED + r'''
root, mark, checker, seconds, report_path, text_dir, prose, instruction = sys.argv[1:9]
manifest_path = sys.argv[9] if len(sys.argv) > 9 else ""
basis_path = sys.argv[10] if len(sys.argv) > 10 else ""
OLD_PATH = re.compile(OLD_NAME, re.I)
PROSE = set(json.loads(prose))
since = os.path.getmtime(mark) if os.path.exists(mark) else 0
try:
    start = json.load(open(manifest_path)) if manifest_path else None
except (OSError, ValueError):
    start = None
start_files = start["files"] if isinstance(start, dict) and isinstance(start.get("files"), dict) else {}

def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()

''' + MOVED_IN + r'''
def moved_in(path):
    return came_after_the_start(path, (start or {}).get("base") or root, start)

report = {"state": "", "lines": 0, "fails": [], "left_out": [], "empty": [], "bad": [], "untested": [],
          "unquoted": [], "unread": [], "blind": False, "rewrote": [], "error": "", "files": [], "source": "", "output": "",
          "crashed": "", "ended": "", "beyond": [], "on_bound": [], "allowed": [], "merged": [], "doubt": [], "rules": [], "objective": None,
          "file_hashes": {}, "checker_hash": "", "limits_summary": {}, "task_rules": [], "register": [], "apart": []}

def finish(state, **more):
    report.update(state=state, **more)
    with open(report_path, "w") as f:
        json.dump(report, f)
    sys.exit(0)

def short(value, size=140):
    if isinstance(value, dict):
        value = ", ".join(f"{k} {v}" for k, v in value.items())
    text = " ".join(str("" if value is None else value).split())
    return text if len(text) <= size else text[:size - 3] + "..."

# --- the files the task wrote, and those that hold values a program can test
kind = lambda name: os.path.splitext(name)[1].lower()
files, members = [], {}
for folder, dirs, names in os.walk(root):
    dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}]
    for n in sorted(names):
        p = os.path.join(folder, n)
        if os.path.islink(p) or (os.path.getmtime(p) <= since and not moved_in(p)):
            continue
        files.append(p)
        if kind(n) == ".zip":
            try:
                with zipfile.ZipFile(p) as z:
                    members[p] = [i.filename for i in z.infolist() if not i.is_dir()][:500]
            except Exception:
                members[p] = []
inside = {os.path.basename(m) for held in members.values() for m in held}
# a script the task does not name is the worker's own tool, left beside the work (boundary match avoids test.py vs contest.py)
def own_tool(n):
    return kind(n) in {".py", ".sh", ".ipynb", ".js", ".log", ".tmp", ".pyc"} and not re.search(
        r"(?<![\w.-])" + re.escape(n) + r"(?![\w.-])", instruction)
loose_files = [p for p in files if p not in members and not own_tool(os.path.basename(p))]
loose_counts, zip_counts, mem_paths_by_bn = {}, {}, {}
for p in loose_files:
    bn = os.path.basename(p)
    loose_counts[bn] = loose_counts.get(bn, 0) + 1
for p in members:
    bn = os.path.basename(p)
    zip_counts[bn] = zip_counts.get(bn, 0) + 1
for held in members.values():
    for m in held:
        mem_paths_by_bn.setdefault(os.path.basename(m), set()).add(m)
colliding_bn = ({bn for bn, c in loose_counts.items() if c > 1}
                | {bn for bn, ps in mem_paths_by_bn.items() if len(ps) > 1})
colliding_zip = {bn for bn, c in zip_counts.items() if c > 1}
def file_id(p):
    bn = os.path.basename(p)
    return os.path.relpath(p, root) if bn in colliding_bn else bn
def zip_id(p):
    bn = os.path.basename(p)
    return os.path.relpath(p, root) if bn in colliding_zip else bn
def member_id(z, m):
    bn = os.path.basename(m)
    return f"{zip_id(z)}!{m}" if bn in colliding_bn else bn
loose_ids = [file_id(p) for p in loose_files]
member_ids = [member_id(z, m) for z, held in members.items() for m in held]
named = loose_ids + sorted(set(member_ids))
measured = sorted({n for n in named if kind(n) and kind(n) not in PROSE})
measured_set = set(measured)
report["files"] = measured[:12]
# where each of them is: keyed by full relative path to avoid basename collisions, emitted cleanly
where = {}
for z, held in members.items():
    rz = os.path.relpath(z, root)
    for m in held:
        where[f"{rz}!{m}"] = (member_id(z, m), f"{rz}, member {m}")
for p in loose_files:
    rp = os.path.relpath(p, root)
    where[rp] = (file_id(p), rp)
seen_paths = [desc for _, (ident, desc) in sorted(where.items()) if ident in measured_set]
report["paths"] = seen_paths[:40]
for p in files:
    try:
        if os.path.getsize(p) <= 2_000_000_000:
            report["file_hashes"][os.path.relpath(p, root)] = digest(p)
    except OSError:
        pass
if not measured:
    finish("prose")
if not os.path.isfile(checker):
    finish("missing")
with open(checker, encoding="utf-8", errors="replace") as f:
    source = f.read()
report["source"] = source[:16000]
try:
    report["checker_hash"] = digest(checker)
except OSError:
    pass

def _code_without_comments_or_docstrings(src):
    """Source stripped of comments and docstrings, plus executable string literals."""
    code_parts, lits = [], []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                continue
            if tok.type != tokenize.NL:
                code_parts.append(tok.string)
    except tokenize.TokenError:
        code_parts.append(src)
    try:
        tree = ast.parse(src)
        doc_ids = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
                first = node.body[0]
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                    doc_ids.add(id(first.value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                lits.append(node.value)
    except SyntaxError:
        pass
    return " ".join(code_parts), lits

clean_source, code_literals = _code_without_comments_or_docstrings(source)

# --- run the checker as the worker does, noting which delivered files it opens (whatever opens them: open(), pathlib,
# a library, a command it starts); a folder of the same name elsewhere does not count
WRAP = r"""
import json, os, runpy, sys
real_map, names, full_ids = json.loads(os.environ.pop('LIMITS_REALPATHS')), json.loads(os.environ.pop('LIMITS_NAMES')), json.loads(os.environ.pop('LIMITS_IDS'))
seen = set()
out = os.open(os.environ.pop('LIMITS_SEEN'), os.O_WRONLY | os.O_APPEND | os.O_CREAT)
def mark(name):
    if name not in seen:
        seen.add(name)
        os.write(out, (name + '\n').encode())
def hook(event, args):
    try:
        if event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)):
            path, mode, flags = os.fsdecode(args[0]), args[1], args[2] if len(args) > 2 else 0
            if isinstance(mode, str) and mode[:1] in 'wax' and '+' not in mode:
                return
            if not isinstance(mode, str) and isinstance(flags, int) and flags & 3 == os.O_WRONLY:
                return
            real = os.path.realpath(path)
            if real in real_map:
                mark(real_map[real])
            elif os.path.basename(path) in names:
                mark(os.path.basename(path))  # unique file, unpacked or copied to a scratch folder
            elif '.cpython' in path:
                for n in names:
                    if n.endswith('.py') and n[:-3] + '.cpython' in path:
                        mark(n)
        elif event in ('subprocess.Popen', 'os.system'):
            text = str(args[:2])
            for ident in full_ids:
                if ident in text:
                    mark(ident)
            for n in names:
                if n in text:
                    mark(n)
    except Exception:
        return
sys.addaudithook(hook)
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0])))
runpy.run_path(sys.argv[0], run_name='__main__')
"""
seen_path, out_path, err_path = (report_path + end for end in (".seen", ".out", ".err"))
for p in (seen_path, out_path, err_path):
    if os.path.exists(p):
        os.remove(p)
state = lambda p: (os.path.getmtime(p), os.path.getsize(p)) if os.path.exists(p) else None
before = {p: state(p) for p in files}
real_map = {}
for p in files:
    if p in members:
        real_map[os.path.realpath(p)] = zip_id(p)
    else:
        ident = file_id(p)
        if ident in measured_set:
            real_map[os.path.realpath(p)] = ident
everything_ids = sorted(measured_set | {zip_id(p) for p in members})
unique_names = sorted(n for n in everything_ids if "/" not in n and "!" not in n and n not in colliding_bn and n not in colliding_zip)
full_ids = sorted(n for n in everything_ids if "/" in n or "!" in n)
env = dict(os.environ, LIMITS_SEEN=seen_path, PYTHONDONTWRITEBYTECODE="1",
           LIMITS_REALPATHS=json.dumps(real_map), LIMITS_NAMES=json.dumps(unique_names), LIMITS_IDS=json.dumps(full_ids))
# the checker must not change what is graded: a copy of each delivered file is put back after it has run
keep = tempfile.mkdtemp(prefix="limits_keep_")
kept = {}
held_before = {}
for p in files:
    try:
        held_before[p] = digest(p)
    except OSError:
        pass
for n, p in enumerate(files):
    try:
        if os.path.isfile(p) and os.path.getsize(p) <= 100_000_000:
            shutil.copy2(p, os.path.join(keep, str(n)))
            kept[p] = os.path.join(keep, str(n))
    except OSError as exc:  # a full disk must not turn the whole check off
        print(f"no copy of {p}: {exc}", file=sys.stderr)

def bounded():
    for what, most in ((resource.RLIMIT_FSIZE, 200_000_000), (resource.RLIMIT_AS, 3 << 30)):
        try:
            resource.setrlimit(what, (most, most))
        except (ValueError, OSError):
            pass

with open(out_path, "wb") as out, open(err_path, "wb") as err:
    run = subprocess.Popen(["python3", "-c", WRAP, checker], cwd=root, env=env, stdin=subprocess.DEVNULL,
                           stdout=out, stderr=err, start_new_session=True, preexec_fn=bounded)
    try:
        code = run.wait(timeout=float(seconds))
    except subprocess.TimeoutExpired:
        code = None
    try:  # whatever it started goes with it, or could change a file after it was put back
        os.killpg(run.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    run.wait()
def read(p, size):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read(size)
    except OSError:
        return ""
printed, error = read(out_path, 3_000_000), read(err_path, 200_000)
report["output"] = printed[:8000]
def differs(p):  # by content: a rewrite can keep the size and the time of the file
    try:
        return held_before.get(p) != digest(p)
    except OSError:
        return True
changed = [p for p in files if state(p) != before[p] or p in held_before and differs(p)]
altered = []
for p in changed:
    try:
        if p in kept:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            shutil.copy2(kept[p], p)
        if held_before.get(p) != digest(p):
            altered.append(p)
    except OSError:
        altered.append(p)
report["rewrote"] = [os.path.relpath(p, root) for p in changed if p not in altered][:8]
report["altered"] = [os.path.relpath(p, root) for p in altered][:8]
shutil.rmtree(keep, ignore_errors=True)
os.remove(out_path)
if code is None:
    finish("error", error=f"it was still running after {seconds} seconds and was stopped; make it faster")
if code and "Traceback (most recent call last)" in error:
    finish("error", error="it stopped with an error: " + short(error.strip()[-400:], 400))

# --- its lines: one JSON object each, or one JSON list; an object spread over lines, or a printed dict, will do
rows, end = [], 0
try:
    whole = json.loads(printed)
    rows = whole if isinstance(whole, list) else [whole]
except ValueError:
    for m in re.finditer(r"^[ \t]*(\{.*)", printed, re.M):
        if m.start(1) < end:
            continue
        try:
            row, end = json.JSONDecoder().raw_decode(printed, m.start(1))
        except ValueError:
            try:
                row = ast.literal_eval(m.group(1).strip().rstrip(","))
            except Exception:
                report["bad"].append(short(m.group(1), 100))
                continue
        rows.append(row)
totals = []  # the quantity the task scores, as the checker works it out
for r in rows:
    number = re.search(r"-?\d[\d,]*(?:\.\d+)?(?:e[+-]?\d+)?", str(r.get("value")), re.I) if isinstance(r, dict) else None
    if number and str(r.get("objective") or "").strip():
        bstr = str(r.get("better") or "").lower()
        is_lower = bool(re.search(r"\b(?:no\s+more|not\s+(?:more|high\w*|larg\w*|great\w*)|lower|less|min\w*|small\w*|short\w*|cheap\w*|light\w*)\b", bstr))
        is_higher = bool(re.search(r"\b(?:high\w*|more|max\w*|larg\w*|great\w*)\b", bstr))
        totals.append({"name": short(r["objective"], 120), "value": float(number.group(0).replace(",", "")), "unit": short(r.get("unit"), 20),
                       "better": "higher" if (is_higher and not is_lower) else "lower"})
if totals:
    report["objective"] = next((t for t in reversed(totals) if "total" in t["name"].lower()), totals[-1])
rows = [r for r in rows if isinstance(r, dict) and str(r.get("limit") or "").strip()]
report["lines"] = len(rows)
if code < 0:
    report["crashed"] = f"it was ended by signal {-code}, a crash, after {len(rows)} line(s)"
if not rows:
    finish("error", error="it printed no JSON line with a limit" + (f" and {report['crashed']}" if code < 0 else "")
           + (f" (last output: {short(printed.strip()[-200:], 200)})" if printed.strip() else ""))

def entries(value):
    """The entries of a fails or left_out field, whatever form the checker gave them."""
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"", "none", "no", "-", "n/a", "0", "[]", "false", "nil", "zero", "clean", "ok", "pass", "passed"} or re.fullmatch(
                r"(?:no\s+fail(?:ure)?s?|none\s+found|0\s+fail(?:ure)?s?|all\s+pass(?:ed)?)\.?", low):
            return []
    if isinstance(value, (list, tuple, set)):
        return [x for x in value if x not in (None, "", False) and x != {} and x != []]
    return [value] if value not in (None, False, 0) and value != {} else []

def flat(text):
    return " ".join(re.findall(r"[a-z0-9]+(?:\.[0-9]+)*", str(text).lower()))

def share(words, text):
    """How much of a quotation stands in a text, by its runs of three words."""
    w = flat(words).split()
    if len(w) < 3:
        return float(bool(w) and " ".join(w) in text)
    runs = {" ".join(w[i:i + 3]) for i in range(len(w) - 2)}
    return sum(r in text for r in runs) / len(runs)

copies = []
for folder, _, names in os.walk(text_dir):
    for n in names:
        if n.endswith(".txt"):
            p = os.path.join(folder, n)
            if not OLD_PATH.search(os.path.relpath(p, text_dir)):
                copies.append(p)
copies.sort(key=os.path.getsize)
_texts, room = {}, [60_000_000]
def text_of(p):
    if p not in _texts:
        size = os.path.getsize(p)
        _texts[p] = flat(read(p, size)) if size <= room[0] else ""
        room[0] -= min(size, room[0])
    return _texts[p]
is_task = lambda p: re.match(r"(?:task|readme|instructions?)\b", os.path.basename(p), re.I)
task_text = flat(instruction) + " " + " ".join(text_of(p) for p in copies if is_task(p))
def sources(names):
    """The texts a source line points to: the task, or the current documents it names by file or stem."""
    low, plain_low = str(names).lower(), flat(names)
    found = [task_text] if re.search(r"\b(?:task|instructions?|brief)\b", low) else []
    for p in copies:
        base = os.path.basename(p)[:-4].lower()
        stem_flat = flat(os.path.splitext(base)[0])
        if base in low or (len(stem_flat) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(stem_flat) + r"(?![a-z0-9])", plain_low)):
            found.append(text_of(p))
    return found
def unsearchable(names):
    """Whether a source line names a file whose words the text copies do not hold: a scan, a picture, a model."""
    held = {os.path.basename(p)[:-4].lower(): p for p in copies}
    return any(not n.lower().endswith(".pdf") or n.lower() not in held or len(text_of(held[n.lower()])) < 200
               for n in re.findall(r"[\w.()-]+\.(?:pdf|png|jpe?g|tiff?|dwg|dxf|ifc|rvt)\b", str(names), re.I))
def quoted(words, least, where):
    return (any(share(words, t) >= least for t in where) or share(words, task_text) >= least
            or any(share(words, text_of(p)) >= least for p in copies))
def stems(words):
    return {t[:5 if len(t) > 6 else 4] for t in flat(words).split() if len(t) > 3 and t.isalpha()}
def restated(words, where):
    """Whether a limit in short words of its own is one of the source: its numbers and most of its words stand together there."""
    figures, kept = {t for t in flat(words).split() if t[0].isdigit()}, stems(words)
    if len(kept) < 2 and not (kept and figures):
        return False
    # around its longest figure; without one, around any of its words
    place = re.escape(max(figures, key=len)) + r"(?![a-z0-9.])" if figures else "(?:" + "|".join(sorted(kept)) + ")"
    for text in where:
        for m in re.finditer(r"(?<![a-z0-9.])" + place, text):
            near = text[max(0, m.start() - 300):m.end() + 300].split()
            if figures <= set(near) and sum(any(t.startswith(s) for t in near) for s in kept) >= 0.6 * len(kept):
                return True
    return False

# words with which a source allows something: a quotation without any of them states no exception
ALLOWS = re.compile(r"\b(?:may|might|can|could|allow\w*|permit\w*|permissible|except\w*|exempt\w*|exclu\w*|unless|waive\w*|need not|not required"
                    r"|(?:not|nor) (?:apply|applicable|include\w*|count\w*)|other than|toleran\w*|optional\w*|ignor\w*|neglect\w*"
                    r"|disregard\w*|omit\w*|instead|in lieu|alternativ\w*|without)\b", re.I)
# which side of its number a limit's words allow; "" when they are not clear
UPPER = re.compile(r"\bnot (?:to )?exceed|\b(?:not?|nor) (?:more|greater|larger|longer|higher|wider|over)\b|\bat most\b|\bmax(?:imum)?\b|\bup to\b|\u2264|<=", re.I)
LOWER = re.compile(r"\b(?:not?|nor) (?:less|fewer|smaller|lower|under|closer)\b|\bat least\b|\bmin(?:imum)?\b|\u2265|>=", re.I)
_VAL_NUM = r"-?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
_VAL_UNIT = r"(%|deg\s?[CFK]|\u00b0\s?[CFK]|[A-Za-z\u00b0\u00b2\u00b3/]{1,10}(?:[23\u00b2\u00b3](?:/[A-Za-z]+)?)?|[A-Za-z]+[23\u00b2\u00b3](?:/[A-Za-z]+)?)"
AGAINST = re.compile(rf"(?<![\w.])({_VAL_NUM})\s*{_VAL_UNIT}?\s*(?:against|vs\.?|versus|compared (?:to|with)|[<>]=?|\u2264|\u2265)"
                     rf"\s*(?:the |a |its |limit |bound |of |min(?:imum)? |max(?:imum)? )*(?:[<>]=?|\u2264|\u2265)?\s*({_VAL_NUM})\s*{_VAL_UNIT}?(?![\w.]*\d)", re.I)
_ONE_QTY = re.compile(rf"({_VAL_NUM})\s*{_VAL_UNIT}?", re.I)
def _raw_pair(worst):
    if isinstance(worst, dict):
        vm = _ONE_QTY.search(plain(str(worst.get("value", ""))).replace(",", ""))
        bm = _ONE_QTY.search(plain(str(worst.get("bound", ""))).replace(",", ""))
        if not vm or not bm:
            return None
        return (vm.group(1), vm.group(2) or "", bm.group(1), bm.group(2) or "")
    found = AGAINST.findall(plain(short(worst, 400)))
    return found[0] if len(found) == 1 else None
def worst_pair(worst, limit=""):
    """The value and the bound that a line prints for its worst item (converted to matching units if given), or None."""
    pair_raw = _raw_pair(worst)
    if not pair_raw:
        return None
    v, b = as_value(str(pair_raw[0]).replace(",", "")), as_value(str(pair_raw[2]).replace(",", ""))
    if v is None or b is None:
        return None
    vu, bu = (pair_raw[1] or "").strip(), (pair_raw[3] or "").strip()
    if vu and bu and _norm_unit(vu) != _norm_unit(bu):
        conv = _unit_pair(v, vu, b, bu, temp_delta=bool(_DELTA_TEMP.search(limit)))
        if conv is None:
            return None
        return list(conv)
    return [v, b]
def _worst_pair_raw_bound(worst):
    pair_raw = _raw_pair(worst)
    if not pair_raw:
        return None
    return as_value(str(pair_raw[2]).replace(",", "")), (pair_raw[3] or "").strip()
def side_of(limit):
    """1 where the limit's words set a greatest value, -1 a least one, 0 where they are not clear."""
    return bool(UPPER.search(limit)) - bool(LOWER.search(limit))
def beyond(limit, worst):
    """Whether the worst item, as the checker prints it, stands on the wrong side of the limit's own number."""
    side, pair = side_of(limit), worst_pair(worst, limit)
    rb = _worst_pair_raw_bound(worst)
    if not side or not pair or not rb:
        return False
    raw_bound, raw_bu = rb
    in_lim = values_in(limit)
    matched = raw_bound in in_lim or abs(raw_bound) in in_lim
    if not matched and raw_bu:
        is_delta = bool(_DELTA_TEMP.search(limit))
        for lv, lu in _ONE_QTY.findall(plain(limit).replace(",", "")):
            lv_f = as_value(lv)
            if lv_f is not None and lu:
                conv = _unit_pair(raw_bound, raw_bu, lv_f, lu, temp_delta=is_delta)
                if conv is not None and abs(conv[0] - conv[1]) <= 0.01 * abs(conv[1]):
                    matched = True
                    break
    if not matched:
        return False
    return (pair[0] - pair[1]) * side > 1e-6 * (abs(pair[1]) or 1.0)
LENGTH = re.compile(
    r"\d\s*-?\s*(?:[mc]?m|in(?:ch(?:es)?)?(?!\s+(?:[A-Z]|the\b|a\b|an\b|each\b|every\b|all\b|any\b|front\b|this\b|that\b|place\b|width\b|depth\b|height\b|total\b|zone\b|bay\b|row\b|area\b|room\b|phase\b|group\b|class\b|order\b|step\b|case\b))|ft|feet)\b", re.I)
RATIO_LIKE = re.compile(r"\b(?:ratio|utiliz\w*|d/c|demand[- ]capacity|fill|voltage\s+drop|vd)\b|%", re.I)
def on_its_bound(limit, worst):
    """Whether the worst item stands exactly on a length bound or ratio=1.0/fill%/VD% bound."""
    pair = worst_pair(worst)
    if not pair or pair[0] != pair[1] or pair[1] == 0:
        return False
    if pair[1] == 1:
        return bool(RATIO_LIKE.search(limit))
    return bool(LENGTH.search(limit) or RATIO_LIKE.search(limit))

QUOTED = re.compile(r"(?:^|(?<=[\s:(\[]))['\"\u2018\u201c](.{12,400}?)['\"\u2019\u201d](?=[\s.,;:)\]]|$)")
def exception(x):
    """An entry of left_out: what it leaves out, and the source's words that allow it, also where another field quotes them."""
    if not isinstance(x, dict):
        x = {"item": x}
    said = [q for v in x.values() if isinstance(v, str) for q in QUOTED.findall(" ".join(v.split()))]
    words = x.get("words") or max(said, key=len, default="")
    return short(x.get("item") or {k: v for k, v in x.items() if k != "words"}, 120), short(words, 300)

# a number with its unit; ASIDE is what sets no bound of its own: brackets, a condition, a size (a x b), the same value in another unit
UNIT = (r"(?:%|percent\b|\u00b0\s?[CF]?|(?:[kcm]?m[23\u00b2\u00b3]?|in(?:ch(?:es)?)?|ft|feet|lbs?|kips?|k?N|[kMG]?Pa|ps[fi]|ksi|plf|[kM]?VA?|[kM]?W"
        r"|[km]?A|Hz|gpm|cfm|mph|s(?:ec(?:onds?)?)?|min(?:utes?)?|h(?:ours?)?|days?|weeks?|months?|years?|dBA?)\b)")
FIGURE = r"(?<![\w.,/\u2013-])(\d+(?:\.\d+)?)\s*-?\s*(" + UNIT + ")"
ASIDE = re.compile(r"\([^()]*\)|\b(?:except|unless|where|when|if|for)\b(?:[^,.;]|\.(?=\d))*|\d[\d.]*\s*(?:" + UNIT + r")?(?:\s*[x\u00d7]\s*\d[\d.]*\s*(?:" + UNIT + r")?)+"
                   "|" + FIGURE + r"\s+(?=\d+(?:\.\d+)?\s*" + UNIT + ")", re.I)
YES_NO = {"0", "1", "0.0", "1.0", "true", "false", "yes", "no", "y", "n", "ok", "pass", "passed"}
def merged(limit, worst):
    """The bounds a line quotes beside the one it tests: "within 100 ft ... not more than 400 ft", tested against 400 alone.

    A line that prints only yes or no (1 against 1) measures none of its figures, whatever its words claim.
    """
    told = [str(v).lower() for k, v in worst.items() if k != "item"] if isinstance(worst, dict) else []
    yes_no = bool(told) and set(told) <= YES_NO
    text, shown = plain(limit) if yes_no else ASIDE.sub(" ", plain(limit)), set() if yes_no else values_in(short(worst, 400))
    figures = [(m[1], m[2], text[m.end():m.end() + 5]) for m in re.finditer(FIGURE, text, re.I)]
    left = [f"{n} {unit}" for n, unit, after in figures if as_value(n) not in shown and not re.match(r"\s*(?:per\b|/)", after)]
    return list(dict.fromkeys(left)) if len(figures) > 1 or yes_no else []

def as_shares(numbers, text):
    """The numbers, and where the text gives percentages the same ones as shares and back: 40 percent is 0.4."""
    return numbers | ({round(v * k, 6) for v in numbers for k in (100, 0.01)} if re.search(r"%|\bpercent", text) else set())

def places(source):
    """The clauses a source names, without the numbers of its documents or trailing year (2024)."""
    out = {}
    for part in re.split(r"[;,&]|\band\b", str(source or "")):
        cleaned = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)\s*$", "", part.strip())
        cleaned = re.sub(r"\b(?:19|20)\d{2}\s*$", "", cleaned).strip()
        items = list(clause_words(cleaned or part).items())
        if items:
            k, v = items[-1]
            out[k] = v
    return out

def _tested_count(val):
    if isinstance(val, bool):
        return float(val)
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val or "").replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:item|pair|element|check|case|row|run|line|member|solid|circuit|cable|duct|pipe|bar|bolt|footing|feeder|segment|test|tested|node|load)s?\b", s, re.I)
    if m:
        return float(m.group(1))
    m = re.search(r"(?<![A-Za-z])(\d+(?:\.\d+)?)(?![A-Za-z])", s)
    return float(m.group(1)) if m else 0.0

def _doc_key(text):
    m = re.search(r"([\w-]+)\.(?:pdf|docx?|xlsx?|xlsm|csv|md|txt|dxf|ifc)\b", str(text or ""), re.I)
    return re.sub(r"[^a-z0-9]+", "", m.group(1).lower()) if m else ""

none_apply = ""
line_tests = []  # of each line of the checker: the doc key, its source, the numbers it holds, the words of its limit
quoted_beside = []  # the lines that quote bounds beside the one they test: the line, its clauses, these bounds
single = []  # of each other line: its clauses and numbers
for r in rows:
    limit, src, why = short(r["limit"], 200), short(r.get("source"), 90), short(r.get("why"), 200)
    tag = limit + (f" [{src}]" if src else "")
    if flat(limit) in {"none", "no limit", "no limits", "n a", "not applicable"}:
        none_apply = why
        if not why:
            report["empty"].append("it says that no limit applies")
        continue
    held = f"{r['limit']} {short(r.get('worst'), 400)}"
    line_tests.append((_doc_key(src), r.get("source"), as_shares(values_in(held), held), stems(r["limit"])))
    beside = merged(str(r["limit"]), r.get("worst"))
    if beside:
        quoted_beside.append((short(tag, 110), places(r.get("source")), beside))
    else:
        single.append((places(r.get("source")), values_in(held)))
    fails, left = entries(r.get("fails")), entries(r.get("left_out"))
    tested = _tested_count(r.get("tested"))
    lkey = flat(limit)[:120]
    side_info = side_of(str(r["limit"]))
    report["limits_summary"][lkey] = {
        "limit": short(limit, 160), "source": src, "tested": tested,
        "bounds": sorted(x for x in values_in(str(r["limit"])) if x != 0),
        "side": side_info,
    }
    if fails:
        count = fails[0] if len(fails) == 1 and isinstance(fails[0], int) and not isinstance(fails[0], bool) else len(fails)
        report["fails"].append({"limit": tag, "count": count, "items": [short(x) for x in fails[:5]], "worst": short(r.get("worst"))})
    elif "fails" not in r:
        report["bad"].append(f"{short(tag, 120)} has no fails list")
    elif beyond(str(r["limit"]), r.get("worst")):
        report["beyond"].append(f"{short(tag, 140)}: worst {short(r.get('worst'))}")
    elif on_its_bound(str(r["limit"]), r.get("worst")):
        report["on_bound"].append(f"{short(tag, 110)}: {short(r.get('worst'), 60)}")
    for x in left:
        item, words = exception(x)
        where = sources(src)
        if len(flat(words).split()) < 3 and not tested:
            continue  # there is no such item in the work: what the line needs is its "why"
        if len(flat(words).split()) < 3:
            report["left_out"].append({"limit": short(tag, 140), "item": item, "sure": True, "why": "no words of the source are given that allow it"})
        elif not quoted(words, 0.7, where):
            # a scan, a picture or a message holds words that cannot be searched here: worth a look, not a fault
            sure = bool(where) and not unsearchable(src)
            report["left_out"].append({"limit": short(tag, 140), "item": item, "sure": sure,
                                       "why": f"the words given for it (\"{short(words, 90)}\") are not in the task or in the text of any document"
                                              + ("" if sure else " that can be searched here")})
        elif not ALLOWS.search(words):
            report["left_out"].append({"limit": short(tag, 140), "item": item, "sure": False,
                                       "why": f"the words given for it (\"{short(words, 90)}\") state no exception"})
        else:
            report["allowed"].append(f"{short(tag, 90)}: {item}")
    if not tested and not why and not any(isinstance(x, dict) and short(x.get("why")) for x in left):
        report["empty"].append(short(tag, 160))
    where = sources(src)
    if where and tested and not quoted(r["limit"], 0.5, where) and not restated(r["limit"], where):
        report["unquoted"].append(short(tag, 160))
# the rules that the task's own text sets and no line holds: a sentence that orders or forbids something, and is not
# about the papers to hand in. A line holds it when it has half of its words.
RULE = re.compile(r"\b(?:must|shall|may not|cannot|can not|never|prohibited|forbidden"
                  r"|not (?:be )?(?:permitted|allowed|acceptable|overlap\w*|cross\w*|exceed\w*|extend\w*|enter\w*)"
                  r"|(?:carr(?:y|ies)|takes?|gets?|receives?|needs?|has|have) no"
                  r"|no [a-z-]+(?: [a-z-]+){0,5} (?:may|is|are|shall|can|falls?|cross(?:es)?|lies?)"
                  r"|only (?:where|if|when|in|on|at)|at (?:least|most)|exactly (?:one|once)|counts? as"
                  r"|(?:is|are) (?:rejected|checked|measured|tested|counted)|fails?|overlap\w*|without (?:a )?(?:gap|overlap)|clear of)\b", re.I)
PAPER = re.compile(r"\b(?:files?|csv|pdf|zip|json|docx|xlsx|folders?|memo\w*|registers?|columns?|headers?|sheets?|reports?|answers?|rows?"
                   r"|narrative|workbook|deliverables?|document(?:s|ed|ation)?|submit\w*|submission|cite\w*|quote\w*|write|filename\w*"
                   r"|scor\w+|grad\w+|credit\w*|verifier|judged|script|application|contents|packages?|pars\w+|pip|internet|network access)\b|`", re.I)
brief = instruction + "".join("\n\n" + read(p, 200_000) for p in copies if is_task(p))
held_words = [(stems(f"{r['limit']} {short(r.get('worst'), 200)}"), values_in(str(r["limit"]))) for r in rows]
def holds(sentence, said):
    figures = values_in(sentence)
    return any(2 * len(said & words) >= len(said) or figures & numbers and len(said & words) >= 2 for words, numbers in held_words)
for sentence in dict.fromkeys(" ".join(x.replace("**", "").split()).strip(" -*") for x in re.split(r"(?<=[.;!?])\s+|\n\s*\n|\n\s*(?:[-*|#]|\d+[.)])", brief)):
    said = stems(sentence)
    if len(said) >= 4 and RULE.search(sentence) and not PAPER.search(sentence):
        report["task_rules"].append(short(sentence, 330))  # for the independent check, held or not
        if not holds(sentence, said):
            report["rules"].append(short(sentence, 330))
report["rules"], report["task_rules"] = report["rules"][:12], report["task_rules"][:24]
for tag, cited, bounds in quoted_beside:  # what another line of the same clause tests is settled
    held = set().union(*(numbers for other, numbers in single if same_clause(cited, other)))
    bounds = [b for b in bounds if as_value(b.split()[0]) not in held]
    if bounds:
        report["merged"].append(f"{tag}: {', '.join(bounds)}")
none_apply = none_apply if len(rows) == 1 else ""
if code > 0 and not report["fails"]:
    report["ended"] = (f"exit code {code}, with no failure listed"
                       + (f", and on stderr: {short(error.strip()[-300:], 300)}" if error.strip() else ""))

# --- the delivered files it never opened (compiled formats credited only from executable code/literals, not comments/docstrings)
COMPILED = {".ifc", ".ifczip", ".dwg", ".step", ".stp", ".stl", ".h5", ".hdf5", ".nc", ".db", ".sqlite", ".sqlite3", ".parquet", ".feather",
            ".gpkg", ".shp", ".geojson", ".xml", ".gltf", ".glb"}
events, everything = set(read(seen_path, 100_000).split("\n")), set(everything_ids)
lit_text = " ".join(code_literals).lower()
opened = {n for n in everything if n in events or (kind(n) in COMPILED and (n.lower() in lit_text or kind(n) in lit_text))}
known = opened | {n for n in everything if n in clean_source}
unpacks = re.search(r"\b(?:extract(?:all)?|namelist|infolist|unpack_archive|filelist)\b", clean_source)
for p, held in members.items():
    if zip_id(p) in opened:
        opened |= {member_id(p, m) for m in held
                   if unpacks or member_id(p, m) in clean_source
                   or (os.path.basename(m) not in colliding_bn and os.path.basename(m) in clean_source)}
report["unread"] = [n for n in measured if n not in opened and "register" not in n.lower() and not none_apply][:10]
report["blind"] = not known and not none_apply

# --- the limits of the run's own register (and requirements.tsv) that no line tests
LIMIT_WORDS = re.compile(r"\b(?:min(?:imum)?|max(?:imum)?|at least|at most|not (?:exceed|less|more|be less|to exceed)|no (?:less|more|greater)"
                         r"|less than|greater than|exceeds?|within|clearances?|cover(?! width)|limit(?:s|ed)?|allowable(?! stress design)"
                         r"|setback|safety factor|bend radius|prohibited)\b"
                         r"|[<>\u2264\u2265]", re.I)
def registers():
    loose = {os.path.basename(p) for p in files}
    found = [(p, lambda p=p: open(p, "rb").read()) for p in files if p not in members]
    for z, held in members.items():
        found += [(m, lambda z=z, m=m: zipfile.ZipFile(z).read(m)) for m in held if os.path.basename(m) not in loose]
    for name, data in found:
        reg = "register" in os.path.basename(name).lower()
        try:
            if kind(name) == ".csv" and reg:
                yield list(csv.reader(io.StringIO(data().decode("utf-8", "replace"))))
            elif kind(name) == ".xlsx":
                for sheet, table in xlsx_rows(zipfile.ZipFile(io.BytesIO(data()))).items():
                    if reg or "register" in sheet.lower():
                        yield table
        except Exception:
            continue
    if basis_path and os.path.isfile(basis_path):
        try:
            with open(basis_path, encoding="utf-8", errors="replace") as f:
                yield [row for row in csv.reader(f, delimiter="\t") if any(c.strip() for c in row)]
        except OSError:
            pass
def on_a_line(doc, every, clauses, numbers, words):
    """Whether a line tests this row of the register: matching doc (if both name one) and clause, or same number in same words."""
    doc_id = _doc_key(doc)
    for ldoc, source, figures, said in line_tests:
        if doc_id and ldoc and doc_id != ldoc:
            continue
        if cites(source, doc, clauses, every):
            return True
        if bool(numbers & figures) and (not clauses or 2 * len(words & said) >= len(words)):
            return True
    return False
# --- the parts of the delivery that a reader may go by alone, where no line of the checker compares them
def parts():
    """The delivered tables, drawings and models, a workbook by its sheets; not the registers, nor a copy beside its zip."""
    found = {}
    for z, held in [(None, loose_files)] + list(members.items()):
        for name in held:
            ident = file_id(name) if z is None else member_id(z, name)
            base = os.path.basename(name)
            if ident not in measured_set or "register" in base.lower():
                continue
            found.setdefault(ident, [ident])
            if kind(base) == ".xlsx" and len(found[ident]) == 1:
                try:
                    data = open(name, "rb").read() if z is None else zipfile.ZipFile(z).read(name)
                    sheets = [s for s, table in xlsx_rows(zipfile.ZipFile(io.BytesIO(data))).items() if len(table) > 1 and "register" not in s.lower()]
                    found[ident] = [f"{ident} {s}" for s in sheets] or [ident]
                except Exception:
                    pass
    return [part for held in found.values() for part in held]
AGREES = re.compile(r"\b(?:agrees?|agreement|consisten\w+|match(?:es)?|identical|coincides?|the same (?:in|as))\b", re.I)
if not none_apply and not any(AGREES.search(str(r["limit"])) for r in rows):
    held = parts()
    report["apart"] = [short(p, 60) for p in held[:12]] if len(held) > 1 else []

seen_reg_rows = set()
for table in registers():
    table = [[str(c).strip() for c in r] for r in table if any(str(c).strip() for c in r)]
    if len(table) < 2:
        continue
    head = [h.lower() for h in table[0]]
    at = lambda *names: next((i for i, h in enumerate(head) for n in names if h == n or re.search(r"(?:^|[_\s-])" + re.escape(n) + r"(?:$|[_\s-])", h)), None)
    value, what, doc, clause = at("value", "governing_value", "limit_value"), at("requirement", "description"), at("document", "source"), at("clause", "section", "ref")
    value = next((i for i, h in enumerate(head) if "value" in h), None) if value is None else value
    if value is None or doc is None:
        continue
    cell = lambda r, i: r[i] if i is not None and i < len(r) else ""
    every = all_names(cell(r, doc) for r in table[1:])
    for n, r in enumerate(table[1:], 2):
        dk = _doc_key(cell(r, doc))
        dedup = (dk, flat(cell(r, clause)), flat(cell(r, value)))
        if dedup in seen_reg_rows:
            continue
        seen_reg_rows.add(dedup)
        if len(report["register"]) < 400:
            report["register"].append([short(cell(r, i), 300) for i in (doc, clause, what, value)])
        numbers = values_in(re.sub(r"\b[A-Za-z]+\w*(?:-\w*\d\w*)+", " ", cell(r, value)))
        numbers = as_shares(numbers - {0.0, 1.0} or numbers, cell(r, value))  # a ratio of at most 1.0 is a limit too
        own = cell(r, what) + " " + cell(r, value)
        if (numbers and LIMIT_WORDS.search(own) or worded_rule(own)) and not on_a_line(
                cell(r, doc), every, clause_words(cell(r, clause)), numbers, stems(cell(r, what))):
            report["untested"].append(f"row {n}: {short(cell(r, what), 90)}: {short(cell(r, value), 60)} [{short(cell(r, doc), 60)} {short(cell(r, clause), 24)}]")
report["more_untested"] = max(0, len(report["untested"]) - 40)
report["untested"] = report["untested"][:40]
if none_apply:
    # the task's own sentences that set a number as a limit speak against it
    bounds = re.compile(r"\b(?:min(?:imum)?|max(?:imum)?|at least|at most|not (?:exceed|less|more|be less|to exceed)|no (?:less|more|greater)|clearances?)\b", re.I)
    report["doubt"] = [short(s, 170) for s in re.split(r"(?<=[.;!?])\s+|\n+", instruction)
                       if bounds.search(s) and re.search(r"\d", s) and len(s) < 600][:5]
if none_apply and not report["untested"]:
    finish("none", error=none_apply)
finish("ran")
'''


def scored_quantity(instruction: str, most: int = 3) -> list[str]:
  """The sentences with which a task says that it scores a quantity on top of its limits, such as a cost or a length."""
  found = []
  for sentence in re.split(r"(?<=[.;!?])[*_)\"]*\s+|\n+", unwrap(instruction)):
    m = OBJECTIVE.search(sentence)
    # "the smallest size that satisfies ..." and "the highest velocity shall not exceed ..." are limits, not scores
    if m and (not LIMIT_WORDS.search(sentence) or SCORE_CUE.search(sentence)):
      sentence = " ".join(sentence.split()).strip("*#-> ")
      if len(sentence) > 320:  # the part around the words that matter
        at = max(0, sentence.find(" ".join(m.group(0).split())) - 120)
        sentence = ("..." if at else "") + sentence[at:at + 310].strip() + "..."
      if sentence not in found:
        found.append(sentence)
  if not found:  # "of two that comply, the one with less cable is preferred"
    for sentence in re.split(r"(?<=[.;!?])\s+|\n+", unwrap(instruction)):
      if RANKED.search(sentence) and not LIMIT_WORDS.search(sentence):
        found.append(" ".join(sentence.split()).strip("*#-> ")[:320])
  return found[:most]


# one result set above another by having less or more of something
RANKED = re.compile(r"(?i)\b(?:less|fewer|lower|shorter|lighter|cheaper|smaller|more)\b[^.;\n]{0,60}\b(?:is|are) (?:preferred|better|favou?red)\b"
                    r"|\b(?:preferred|favou?red|wins?)\b[^.;\n]{0,40}\b(?:less|fewer|lower|shorter|lighter|cheaper|smaller)\b")


# a task that says so counts the joints of structural members too
STRICT_CONTACT = re.compile(r"\bany contact\b|\btouching counts\b|\b(?:must|may|shall) not touch\b", re.I)


class Limits:
  """Runs the worker's limits checker at the finish and says what is still open."""

  scored: list[str] = []  # the task's sentence that scores a quantity, where only the call at the start found it (list_asks)
  limit_rounds = 0  # notes on limits sent
  limits_at = -1  # tool_calls_run when the last one was sent
  limits_off = False  # the task delivers only prose
  limits_looked = False  # the points worth one look have been sent
  looks_sent: frozenset[str] = frozenset()  # what they named
  looks_left: list[str] | tuple[str, ...] = ()  # those that came up later: they go along with the next note
  limits_left: list[str] | tuple[str, ...] = ()  # what the last run of the checker left open
  limits_report: dict[str, Any] | None = None  # the last report
  limits_seen_at = -1  # tool_calls_run when it was made
  limits_sent = False  # a note on limits has gone back
  contact_pairs = 0  # pairs of solids in contact in the delivered models
  limits_count: int | None = None  # broken items and points open when the last note was sent
  contacts_report: dict[str, Any] | None = None  # the last test of the delivered 3D models (solids.py)
  limits_history: dict[str, Any] | None = None  # the limits the checker tested so far (weaker_tests)
  limits_named: frozenset[str] = frozenset()  # what a note has named as broken
  limits_asked_again = False  # the short second question about them has been sent

  def scored_words(self, most: int = 3) -> list[str]:
    """The task's own sentences that score a quantity on top of its limits."""
    return self.scored or scored_quantity(task_brief(self), most)

  async def place_contact_test(self) -> bool:
    """Puts the contact test in the container when the task wants a 3D model free of clashes; whether it did."""
    if not LIMITS_CHECK or not (solids.applies(task_brief(self)) or getattr(self, "clash_said", False)):
      return False
    try:
      await self.session.write_file(solids.TOOL_PATH, solids.SCRIPT)
    except taskbridge.TaskError as exc:
      await self.session.log(f"the contact test could not be written ({type(exc).__name__})")
      return False
    return True

  async def contacts_open(self) -> tuple[list[str], list[str], int]:
    """What the contact test finds in the delivered models: what must be settled, what is worth a look, and how many pairs."""
    if not await self.place_contact_test():  # written again: the worker may have changed its copy
      return [], [], 0
    models_now = ""  # what the models hold: the same ones are not tested twice
    try:
      made = await self.session.exec(f"find {shlex.quote(self.root())} -type f -newer {START_MARK} -exec cksum {{}} + 2>/dev/null | sort", 120)
      models_now = str(made.get("output", "")).strip() if made.get("exit_code", 0) == 0 else ""
    except taskbridge.TaskError:
      pass
    cached = models_now and models_now == getattr(self, "contacts_key", "") and self.contacts_report
    try:
      result = {"exit_code": 0} if cached else await self.session.exec(
          solids.report_command(self.root(), START_MARK, task_brief(self)), self.gate_timeout(600))
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError(str(result.get("output", ""))[-200:] or "it did not complete")
      report = self.contacts_report if cached else json.loads((await self.session.read_file(solids.REPORT_PATH)).decode("utf-8", "replace"))
      models = report["models"]
    except (taskbridge.TaskError, ValueError, KeyError, TypeError) as exc:
      await self.session.log(f"contact test could not run ({type(exc).__name__}): {str(exc)[:200]}")
      return [], ["The contact test did not finish, so nothing is known about clashes: test the solids yourself."], 0
    self.contacts_report, self.contacts_key = report, models_now
    must, look, total = [], [], 0
    self.contacts_gaps = gaps = []  # what the test never saw: said with a note that goes back anyway, no reason for a round of its own
    if report.get("state", "ran") != "ran":
      gaps.append(f"The contact test could not run here ({str(report['state'])[:120]}), so nothing is known about clashes:"
                  " test the solids yourself.")
    if report.get("skipped"):
      gaps.append("The contact test never read " + ", ".join(report["skipped"][:8])[:600] + ": test those solids yourself.")
    for m in models:
      # joints of one run and members that bear on each other are designed, unless the task counts every contact
      strict = STRICT_CONTACT.search(task_brief(self))
      hard = [p for p in m["pairs"] if p["kind"] in ("routed", "other") or strict and p["kind"] == "joint"]
      joints = [] if strict else [p for p in m["pairs"] if p["kind"] == "joint"]
      crossing = [p for p in m["pairs"] if p["kind"] == "crossing"]
      total += len(hard)
      shown = lambda pairs: "; ".join(
          f"{p['a']} x {p['b']}" + (f" (extents overlap {p['overlap']})" if p["overlap"] else "") for p in pairs[:8])
      again = f". List them all: python3 {solids.TOOL_PATH} {m['file']}"
      if m.get("untested"):
        look.append(f"The contact test could not read {m['file']} ({m['untested'][:160]})")
      elif m["error"]:
        must.append(f"BROKEN: {m['file']} does not build its model: {m['error'][:400]}")
      if hard:
        must.append(f"BROKEN: solids that touch or overlap in {m['file']}: {len(hard)} pair(s), by a clash test that counts"
                    f" any contact, such as {shown(hard)}. "
                    + "A stated tolerance does not excuse them, as a clash test on meshes may have none: "
                    + "Leave a real gap of 1 to 3 mm wherever two solids meet, unless the"
                    " task says that they must touch" + again)
      if joints:
        look.append(f"{len(joints)} connected or bearing pair(s) in {m['file']} touch, such as {shown(joints)}: right where"
                    " they are meant to join" + again)
      if crossing:
        look.append(f"{len(crossing)} run(s) in {m['file']} pass through a floor, wall or covering, such as {shown(crossing)}:"
                    " keep only those that the source allows" + again)
    await self.session.log("contact test: " + (
        ", ".join(f"{m['file']}: {m['solids']} solids, {len(m['pairs'])} pair(s) in contact" for m in models)
        or report.get("state", "") + ", no model delivered"))
    return must, look, total

  def limits_text(self, cap: int) -> str:
    """The worker's checker and what it printed, for the reviewer; "" when there is none."""
    report = self.limits_report or {}
    own = "".join(f"\n--- the harness's own contact test of {m['file']}: {m['solids']} solids, {len(m['pairs'])} pair(s) touch or overlap"
                  for m in (self.contacts_report or {}).get("models", []) if m["solids"])
    if not report.get("source"):
      return own.strip()
    return f"{report['source'][:cap * 2 // 3]}\n--- printed:\n{report.get('output', '')[:cap // 3]}{own}"

  def limits_apply(self) -> bool:
    """Whether the task may hand over something with limits a program can test, with time left to act on them."""
    if not LIMITS_CHECK or self.limits_off or self.tool_calls_run == 0:
      return False
    left = self.session.time_left()
    # with a contact test to run as well, a round needs its ten minutes on top
    if left is not None and left < LIMITS_MIN_SEC + (600 if solids.applies(task_brief(self)) or getattr(self, "clash_said", False) else 0):
      return False
    names = self.required_outputs()
    file_names = [n for n in names if not n.endswith("/")]
    if not names and getattr(self, "mcp", None) and not LIMIT_WORDS.search(task_brief(self)):
      return False  # work done in the applications, with no bound stated: there is nothing for a checker to test
    if file_names:
      return any(posixpath.splitext(n)[1].lower() not in LIMITS_PROSE for n in file_names)
    # Folder-only or unnamed deliverables: skip if prompt clearly asks only for a prose memo/letter/review
    instr = task_brief(self)
    if names and not file_names:
      prose_kind = bool(re.search(r"\b(?:memo|memorandum|letter|review|narrative|brief|opinion|report)\b", instr, re.I))
      structured = bool(re.search(r"\b(?:csv|xlsx|xlsm|dxf|ifc|zip|json|py|step|stp|stl|sizing|layout|route|routing|schedule|register|matrix|model|drawing|design|cad)\b", instr, re.I))
      if prose_kind and not structured:
        return False
    return True

  async def run_limits(self) -> dict[str, Any] | None:
    """The report on the worker's checker, run on the delivered files; None when it could not be made."""
    seconds = max(1, self.gate_timeout(LIMITS_RUN_SEC + 60) - 60)
    args = (self.root(), START_MARK, LIMITS_PATH, str(seconds), LIMITS_REPORT, "/tmp/ple_work/text",
            json.dumps(LIMITS_PROSE), task_brief(self)[:60000], checks.START_MANIFEST, checks.BASIS_PATH)
    try:
      result = await self.session.exec(
          f"rm -f {LIMITS_REPORT}; python3 - " + " ".join(shlex.quote(a) for a in args)
          + f" <<'PLE_LIMITS'\n{LIMITS_SCRIPT}\nPLE_LIMITS", self.gate_timeout(LIMITS_RUN_SEC + 60))
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError(str(result.get("output", ""))[-200:] or "it did not complete")
      report = json.loads((await self.session.read_file(LIMITS_REPORT)).decode("utf-8", "replace"))
      if not isinstance(report, dict):
        raise ValueError("no report")
      self.limits_seen_at = self.tool_calls_run
      return report
    except (taskbridge.TaskError, ValueError) as exc:
      await self.session.log(f"limits check could not run ({type(exc).__name__}): {str(exc)[:200]}")
      return None

  def limits_open(self, report: dict[str, Any]) -> tuple[list[str], list[str]]:
    """What the report leaves open: what must be settled, and what is worth one look."""
    must, look = [], []
    if report["state"] == "error":
      must.append("The checker gave no result: " + report["error"])
    elif report.get("crashed"):
      must.append("The checker did not finish: " + report["crashed"] + ". It may not have reached every limit: make it end"
                  " cleanly (run a library that crashes in a child process)")
    elif report.get("ended"):
      must.append("The checker stopped early: " + report["ended"] + ". Make it reach every limit, and end with exit code 0"
                  " when nothing fails")
    if report["blind"]:
      must.append("The checker opens none of the delivered files (" + ", ".join(report["files"])
                  + "): test the files themselves, not the variables that made them")
    for f in report["fails"][:12]:
      must.append(f"BROKEN: {f['limit']}: {f['count']} item(s), such as " + "; ".join(f["items"])
                  + (f". Worst: {f['worst']}" if f["worst"] else ""))
    for x in report["left_out"][:12]:
      line = f"LEFT OUT of \"{x['limit']}\": {x['item']}: {x['why']}"
      if x.get("sure", True):
        must.append(line + ". It counts as broken: change the design so that it needs no exception, or give the source's exact words"
                    " in left_out, as {\"item\": \"...\", \"words\": \"...\"}")
      else:
        look.append(line + ". Read the source again: unless it plainly allows this, it counts as broken")
    must += [f"TESTED NOTHING: {x}: count the items it tests, or give \"why\" it cannot apply" for x in report["empty"][:8]]
    look += [f"The worst item is beyond the limit, yet \"fails\" is empty: {x}" for x in report.get("beyond", [])[:6]]
    look += [f"Not a readable line: {x}" for x in report["bad"][:4]]
    if report.get("allowed"):
      look.append("These meet their limit only by an exception. Whoever judges the work may not grant it, or not accept the"
                  " calculation or condition that it rests on, and then the whole design fails the limit. Avoid each one that can"
                  " be avoided for up to about 10 % of what its item costs, weighs or measures, and then at every place of"
                  " the item: one that is left fails it all the same. Where one stays, show in the delivery that each of its"
                  " conditions is met:\n  - " + "\n  - ".join(report["allowed"][:10]))
    if report.get("on_bound"):
      look.append("These stand exactly on their bound. A product that is made in that size is fine. A position, a length or a distance"
                  " that you chose can fail by rounding in another tool, so leave a small margin there:\n  - "
                  + "\n  - ".join(report["on_bound"][:10]))
    if report.get("doubt"):
      look.append("You say that no measurable limit applies, but the task sets these. Test each one that this work can"
                  " break, or say why it cannot:\n  - " + "\n  - ".join(report["doubt"]))
    if report.get("rules"):
      look.append("The task's own text also says this, and no line of the checker holds it. Give each one that your design can break"
                  " a line of its own, tested both ways: that what must be there is there, and that nothing stands where nothing may"
                  " (an opening, a gap, a zone left out). Pass over those that ask nothing of the design:\n  - "
                  + "\n  - ".join(report["rules"]))
    if report.get("apart"):
      look.append("No line of the checker compares the parts of the delivery with each other, and a reader may go by any one of them"
                  " alone (" + ", ".join(report["apart"]) + "). Add a line for it: " + LIMITS_AGREE)
    if report["untested"]:
      more = report.get("more_untested", 0)
      look.append("Your own register sets these limits, and no line of the checker cites their clause. Test each one"
                  " that this work can break, on every item it applies to:\n  - " + "\n  - ".join(report["untested"])
                  + (f"\n  - and {more} more" if more else ""))
    if report.get("merged"):
      look.append("These lines quote bounds that their worst item is not measured against. Print one line for each bound,"
                  " with its own count, worst item and fails:\n  - " + "\n  - ".join(report["merged"][:12]))
    if report["unquoted"]:
      look.append("These limits are not in the words of the source they cite. Read that source again, quote it, and"
                  " test what it says:\n  - " + "\n  - ".join(report["unquoted"][:8]))
    if report["unread"] and not report["blind"]:
      look.append("The checker never opens " + ", ".join(report["unread"]) + ": the same limits must hold in every"
                  " delivered file that states them")
    if report["rewrote"]:
      must.append("BROKEN: your checker changed delivered files (" + ", ".join(report["rewrote"]) + "). The harness put"
                  " them back. A checker only reads: move any writing into the program that builds the files")
    if report.get("altered"):
      must.append("ALTERED: your checker changed delivered files that could not be put back (" + ", ".join(report["altered"])
                  + "). Build them again with the program that makes them, then check that they open. A checker only reads")
    return must, look

  def new_looks(self, look: list[str]) -> list[str]:
    """The points worth one look, with what no note has named yet; from now on it counts as named."""
    fresh = []
    for point in look:
      head, *items = point.split("\n  - ")
      named = {item: re.sub(r"^row \d+: ", "", item) for item in items or [head]}
      new = [item for item in named if named[item] not in self.looks_sent]
      self.looks_sent |= set(named.values())
      if new:
        fresh.append("\n  - ".join([head] + new) if items else head)
    return fresh

  def weaker_tests(self, report: dict[str, Any]) -> list[str]:
    """What the checker tested before and tests no longer, or against an easier bound: worth one look."""
    now, before = report.get("limits_summary") or {}, self.limits_history or {}
    _syn = {"maximum": "max", "minimum": "min", "feet": "ft", "foot": "ft", "inches": "in", "inch": "in",
            "meters": "m", "metres": "m", "meter": "m", "metre": "m", "pounds": "lb", "lbs": "lb"}
    def _toks(text: str) -> set[str]:
      return {_syn.get(t, t) for t in re.findall(r"[a-z]{2,}", (text or "").lower())
              if t not in {"the", "and", "for", "per", "not", "all", "are", "with", "that", "from", "must", "shall"}}
    added = [(k, v, _toks(v.get("limit") or "")) for k, v in now.items() if k not in before]
    used_added: set[str] = set()
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    gone: list[str] = []
    for key, old in before.items():
      if key in now:
        pairs.append((old, now[key]))
        continue
      if not old.get("tested"):
        continue
      old_tok = _toks(old.get("limit") or "")
      best = None
      if old_tok:
        for ak, av, atok in added:
          if ak in used_added or not atok:
            continue
          j = len(old_tok & atok) / len(old_tok | atok)
          if j >= 0.6 and (best is None or j > best[0]):
            best = (j, ak, av)
      if best is not None:
        used_added.add(best[1])
        pairs.append((old, best[2]))  # still check coverage/bound regressions on reworded match
      else:
        gone.append(old["limit"])
    weaker = [f"no line any more: {limit[:120]}" for limit in gone]
    for old, new in pairs:
      if new["tested"] < 0.5 * old["tested"]:
        weaker.append(f"{new['limit'][:90]}: tested on {new['tested']:g} items, {old['tested']:g} before")
      if old["side"] and len(old["bounds"]) == len(new["bounds"]) == 1 and (new["bounds"][0] - old["bounds"][0]) * old["side"] > 0:
        weaker.append(f"{new['limit'][:90]}: against {new['bounds'][0]:g}, {old['bounds'][0]:g} before")
    self.limits_history = now or before
    return ["The checker tests less than in the round before. Restore each test that was right:\n  - " + "\n  - ".join(weaker[:8])] if weaker else []

  async def limits_note(self) -> str:
    """The limits still open in the delivered files, as a note for the worker, or "" to go on."""
    self.looks_left = ()
    if not self.limits_apply():
      return ""
    if self.limit_rounds and self.tool_calls_run == self.limits_at:
      return ""  # the last note was answered without any work: the answer stands
    report = await self.run_limits()
    if report is None:
      return ""
    self.limits_report = report
    state = report["state"]
    if state == "prose":
      self.limits_off = True
      await self.session.log("limits check: only prose was delivered, nothing to test")
      return ""
    clashes, touches, self.contact_pairs = await self.contacts_open()
    if state == "none" and not clashes and (self.limits_looked or not report.get("doubt")):
      self.limits_left = []
      await self.session.log("limits check: the worker states that no measurable limit applies: " + report["error"])
      return ""
    if state == "missing":
      self.limits_left = ["no limits checker was written"] + clashes
      await self.session.log(f"limits check: no checker at {LIMITS_PATH}" + (", asked for" if self.limit_rounds < 2 else ""))
      if self.limit_rounds >= 2:
        return ""
      self.limit_rounds += 1
      self.limits_sent = True
      self.limits_at = self.tool_calls_run
      form = LIMITS_FORM + (LIMITS_OBJECTIVE if self.scored_words() else "")
      note = LIMITS_ASK.format(path=LIMITS_PATH, form=form.format(files=", ".join(report["files"])))
      return note + "".join(f"\n\nAlready found by the harness: {c}." for c in clashes)
    must, look = self.limits_open(report)
    look += self.weaker_tests(report)
    must, look = clashes + must, touches + look
    # files the checker changed have been put back: said once, and no reason to prefer an older version
    self.limits_left = [m for m in must if not m.startswith("BROKEN: your checker changed")]
    # a note that left fewer points open than the one before earns another, up to LIMITS_MOST
    count = self.contact_pairs + sum(f["count"] for f in report["fails"]) + len(must)
    gains = self.limits_count is None or count < self.limits_count
    # the same limits, broken as before: the worker was told, and could not or would not. It is asked once more, in short
    named = frozenset(re.sub(r"\]: .*", "]", m, flags=re.S)[:200] for m in must)
    still = bool(must) and not gains and named <= self.limits_named
    spent = self.limit_rounds >= (LIMITS_MOST if gains else LIMITS_ROUNDS) or still and self.limits_asked_again
    await self.session.log(
        f"limits check: {report['lines']} limit(s), {len(report['fails'])} broken, {len(report['left_out'])} left out"
        f" without the source's words, {len(report['empty'])} not tested, {len(report['untested']) + report.get('more_untested', 0)}"
        f" of the register not tested"
        + ("; no rounds left" if spent and must else ""))
    fresh = self.new_looks(look)
    items = must + (fresh if must or not self.limits_looked else [])  # a look that was sent is not sent again
    if spent or not items or (self.limit_rounds >= LIMITS_ROUNDS and not must):
      self.looks_left = fresh
      return ""
    self.limits_looked = True
    self.limits_count = count
    self.limit_rounds += 1
    self.limits_sent = True
    self.limits_at = self.tool_calls_run
    self.limits_named |= named
    listed = "\n".join(f"- {i}" for i in items + list(getattr(self, "contacts_gaps", ())))
    if still:
      self.limits_asked_again = True
      return LIMITS_STILL.format(items=listed)
    return LIMITS_BACK.format(path=LIMITS_PATH, lines=report["lines"], items=listed)
