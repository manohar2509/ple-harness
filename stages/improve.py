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

"""The improvement round, and which version of the work is handed over.

A design task scores a quantity (a cost, a length, a weight) on top of its limits, and the first
layout that passes is rarely the best one. So the harness saves the delivered files each time they
pass its checks, sends the work back for clearly different designs, and lets the worker's own newest
checker judge the saved version and the new one: the better is handed over, with the answer that
belongs to it. The saved version also stands in when the time runs out in the middle of a change.
"""

from __future__ import annotations

import json
import shlex
from typing import Any

import checks
import taskbridge
from config import (IMPROVE, IMPROVE_ENOUGH_SEC, IMPROVE_GAIN, IMPROVE_LINE, IMPROVE_MIN_SEC, IMPROVE_MIN_SHARE, IMPROVE_NOTE, IMPROVE_ROUNDS,
                    PUT_BACK_NOTE, SCRATCH_DIR, START_MARK, VERSION_DIR)
from stages.limits import Limits
from snippets import MOVED_IN

# Runs in the task container. argv: save, same or swap, then the task folder, the start mark, the
# scratch folder, the folder of the saved version, the start manifest and the folder it was made in.
# save: a copy of every file the run wrote or changed, and of the worker's scripts.
# same: whether the files on disk are the saved ones.
# swap: the saved version goes on disk, and the one that was there becomes the saved one.
VERSION_SCRIPT = r'''
import hashlib, json, os, re, shutil, sys
action, root, mark, scratch, store, manifest, listed_from = sys.argv[1:8]
root, own = os.path.abspath(root), os.path.abspath(os.path.dirname(store))
if root == "/":
    sys.exit("the task folder is the whole container")
SKIP, MOST = {".git", "node_modules", "__pycache__", ".venv"}, 600_000_000
since = os.path.getmtime(mark)  # without the mark nothing is touched
try:
    with open(manifest) as f:
        _start = json.load(f)
except (OSError, ValueError):
    _start = {}
_start_files = _start.get("files", {}) if isinstance(_start, dict) else {}

def _sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()

''' + MOVED_IN + r'''
def moved_in(p):
    return came_after_the_start(p, listed_from, _start)

def tree(top, written):
    """{path under `top`: size} of the files there; `written`: only those the run wrote or changed."""
    found = {}
    for folder, dirs, names in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not (written and os.path.abspath(os.path.join(folder, d)) == own))
        for n in sorted(names):
            p = os.path.join(folder, n)
            if not os.path.islink(p) and os.path.isfile(p) and (not written or os.path.getmtime(p) > since or moved_in(p)):
                found[os.path.relpath(p, top)] = os.path.getsize(p)
    return found

def digest(p):
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()

def put(source, goal):
    os.makedirs(os.path.dirname(goal), exist_ok=True)
    shutil.copy2(source, goal + ".ple_part")
    os.replace(goal + ".ple_part", goal)

def save(goal):
    files, scripts = tree(root, True), tree(scratch, False)
    size = sum(files.values())
    free = shutil.disk_usage(own).free
    if size > MOST or free < 3 * size or free - size < 50_000_000:
        sys.exit(f"no room for a copy of {size:,} bytes (free {free:,})")
    scripts_saved = sum(scripts.values()) <= MOST // 3
    if not scripts_saved:
        scripts = {}
    part = goal + ".part"
    shutil.rmtree(part, ignore_errors=True)
    os.makedirs(part)
    for rel in files:
        put(os.path.join(root, rel), os.path.join(part, "files", rel))
    for rel in scripts:
        put(os.path.join(scratch, rel), os.path.join(part, "scripts", rel))
    with open(os.path.join(part, "manifest.json"), "w") as f:
        json.dump({rel: digest(os.path.join(part, "files", rel)) for rel in files}, f)
    with open(os.path.join(part, "meta.json"), "w") as f:
        json.dump({"scripts_saved": scripts_saved, "scripts": sorted(scripts)}, f)
    shutil.rmtree(goal, ignore_errors=True)
    os.rename(part, goal)
    return files

def saved():
    with open(os.path.join(store, "manifest.json")) as f:
        return json.load(f)

def shipped(rel, start):
    """Whether a file came with the task, as far as the start manifest tells."""
    path = os.path.relpath(os.path.join(root, rel), listed_from)
    if path.startswith("..") or path in start.get("files", {}):
        return True
    return not start.get("complete") and not re.search(r"(?:^|/)(?:outputs?|submission|deliverables?)/", path)

if action == "save":
    made = save(store)
    print(json.dumps({"files": len(made), "paths": sorted(made)[:60]}))
elif action == "same":
    was, now = saved(), tree(root, True)
    print(json.dumps({"same": set(was) == set(now) and all(digest(os.path.join(root, r)) == was[r] for r in now)}))
elif action == "swap":
    was, held = saved(), os.path.join(store, "files")
    if any(not os.path.isfile(os.path.join(held, r)) or digest(os.path.join(held, r)) != d for r, d in was.items()):
        sys.exit("the saved copy was changed")
    try:
        with open(manifest) as f:
            start = json.load(f)
    except (OSError, ValueError):
        start = {}
    now = save(store + ".other")
    try:
        for rel in was:
            put(os.path.join(held, rel), os.path.join(root, rel))
        for rel in now:
            if rel not in was and not shipped(rel, start):
                os.remove(os.path.join(root, rel))  # its copy is in the other version
    except OSError as exc:  # a full disk half way must not leave a mix of the two
        for rel in was:
            if rel not in now and os.path.isfile(os.path.join(root, rel)) and not shipped(rel, start):
                os.remove(os.path.join(root, rel))
        for rel in now:
            put(os.path.join(store + ".other", "files", rel), os.path.join(root, rel))
        sys.exit(f"the swap stopped and was undone: {exc}")
    try:
        with open(os.path.join(store, "meta.json")) as f:
            meta = json.load(f)
    except (OSError, ValueError):
        meta = {"scripts_saved": False}
    was_scripts = tree(os.path.join(store, "scripts"), False)
    cur_scripts = tree(scratch, False)
    for rel in was_scripts:
        put(os.path.join(store, "scripts", rel), os.path.join(scratch, rel))
    if meta.get("scripts_saved"):
        for rel in cur_scripts:
            if rel not in was_scripts:
                try:
                    os.remove(os.path.join(scratch, rel))
                except OSError:
                    pass
    shutil.rmtree(store)
    os.rename(store + ".other", store)
    print(json.dumps({"files": len(was)}))
'''


class Improve(Limits):
  """Keeps the last version that passed, asks for a better design once, and hands over the better of the two."""

  version: dict[str, Any] | None = None  # the saved version: its answer, its missing files and other faults
  versions_at = -1  # tool_calls_run when the versions were last settled
  improve_rounds = 0  # rounds sent
  improving = False  # the version on disk is an attempt at a better design
  gain: str = ""  # what the last round won, in words, when it won enough for another
  put_back = ""  # what the worker is told when the saved version was put back
  missing_left: list[str] | tuple[str, ...] = ()  # required files that the last file check did not find
  file_faults: list[str] | tuple[str, ...] = ()  # what that check found wrong with the files

  async def version_tool(self, action: str, store: str = VERSION_DIR) -> dict[str, Any] | None:
    """Saves, compares or swaps the delivered files (VERSION_SCRIPT); None when it did not work."""
    args = (action, self.root(), START_MARK, SCRATCH_DIR, store, checks.START_MANIFEST, self.session.workdir)
    try:
      result = await self.session.exec("python3 - " + " ".join(shlex.quote(a) for a in args)
                                       + f" <<'PLE_VERSION'\n{VERSION_SCRIPT}\nPLE_VERSION", self.gate_timeout(300))
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError(str(result.get("output", "")).strip()[-200:] or "it did not complete")
      told = json.loads(str(result.get("output", "")).strip().splitlines()[-1])
      if action == "save":
        self.tree_files = told.get("paths") or []
      return told
    except (taskbridge.TaskError, ValueError, IndexError) as exc:
      await self.session.log(f"versions: {action} did not work ({type(exc).__name__}): {str(exc)[:200]}")
      return None

  async def measure(self) -> bool:
    """Runs the worker's checker and the contact test on the files on disk; False when the checker could not run."""
    report = await self.run_limits()
    if report is None:
      return False
    clashes, _, self.contact_pairs = await self.contacts_open()
    self.limits_report = report
    # a rewrite that was put back says nothing about the design: limits_note leaves it out too
    self.limits_left = clashes + [m for m in self.limits_open(report)[0] if not m.startswith("BROKEN: your checker changed")]
    return True

  def standing(self) -> tuple[int, float | None]:
    """How many points the version last measured leaves open, and its total as the task counts it (lower is better)."""
    report = self.limits_report or {}
    # limits_left already includes one "BROKEN: ..." line per failing limit and per clash test,
    # so avoid double-counting against fails sum and contact_pairs.
    non_counted = [
        x for x in self.limits_left
        if not x.startswith("BROKEN: ") or "does not build its model" in x
    ]
    open_points = len(self.file_faults) + len(non_counted) + self.contact_pairs + sum(
        f["count"] for f in report.get("fails", []))
    return open_points, self.cost_of(report)

  @staticmethod
  def cost_of(report: dict[str, Any]) -> float | None:
    """The total that a checker's report prints, turned so that lower is better; None when it prints none."""
    total = report.get("objective") or {}
    value = total.get("value")
    return None if value is None else -value if total.get("better") == "higher" else value

  def describe(self) -> str:
    """The version last measured, in a few words."""
    points, _ = self.standing()
    total = (self.limits_report or {}).get("objective") or {}
    return f"{points} point(s) open" + (f", {total['name']} {total['value']:,.10g} {total['unit']}".rstrip() if total else "")

  async def keep_version(self) -> None:
    """Saves the files on disk, which passed, with the answer that belongs to them."""
    saved = await self.version_tool("save")
    self.version = saved and {"answer": getattr(self.session, "final_message", ""), "faults": list(self.file_faults),
                              "missing": list(self.missing_left)}

  def limits_pass(self) -> bool:
    """Whether the version on disk meets its limits and lacks no file that the saved one has.

    A file that no version has, after the rounds of the file check, may be one the task does not
    ask for: it holds nothing up.
    """
    return not self.limits_left and (not self.version or set(self.missing_left) <= set(self.version["missing"]))

  async def settle_version(self) -> None:
    """Once the checks of the version on disk are done: saves it, or decides between it and the saved one.

    A version that passes becomes the saved one, except an attempt at a better design, which
    must also beat it. The worker's newest checker judges both, so a limit that it learned to
    test since counts against the older version too.
    """
    passed = self.limits_pass()
    self.versions_at = self.tool_calls_run
    trying, self.improving = self.improving, False
    kept, self.gain = self.version, ""
    left = self.session.time_left()
    can_measure = left is None or left >= 60
    if (trying or getattr(self, "recheck_sent", False)) and self.limits_seen_at != self.tool_calls_run:
      passed = (await self.measure() and self.limits_pass()) if can_measure else False
    if kept is None:
      if passed:
        await self.keep_version()
      return
    same = await self.version_tool("same")
    if same is None or same["same"]:
      if same and passed:
        kept["answer"] = getattr(self.session, "final_message", "")
      if trying:
        await self.session.log("versions: the improvement round changed no file")
      return
    if passed and not trying:  # a correction stands, whatever it costs; keep pre-recheck backup until recheck confirms it
      if getattr(self, "again_due", lambda: False)():
        self._pending_recheck_version = True
      else:
        self._pending_recheck_version = False
        await self.keep_version()
      return
    if any(a.get("status") in ("ok", "unknown") for a in (getattr(self, "actions", None) or {}).values()):
      await self.session.log("versions: skipping rollback because application actions were already committed")
      return
    if not can_measure:
      await self.session.log("versions: skipping re-measurement because too little time remains")
      return
    mine = (self.limits_report, self.limits_left, self.contacts_report, self.contact_pairs, self.file_faults, self.missing_left)
    (points, cost), new = self.standing(), self.describe()
    if await self.version_tool("swap") is None:
      return
    self.file_faults, self.missing_left = kept["faults"], kept["missing"]
    judged = await self.measure()
    (old_points, old_cost), old = self.standing(), self.describe() if judged else "it passed before"
    costs = None not in (cost, old_cost)
    objective_dropped = trying and old_points == points and old_cost is not None and cost is None
    cost_worse = trying and old_points == points and costs and cost - old_cost > IMPROVE_GAIN * abs(old_cost)  # a little more stands for its margins
    worse = not passed if not judged else old_points < points or objective_dropped or cost_worse
    if worse or await self.version_tool("swap") is None:
      self.session.final_message = self.full_answer = kept["answer"]
      self.put_back = PUT_BACK_NOTE.format(new=new, old=old)
      await self.session.log(f"versions: the saved one is put back: {old}; the new one: {new}")
      await self.keep_version()
      return
    (self.limits_report, self.limits_left, self.contacts_report, self.contact_pairs, self.file_faults, self.missing_left) = mine
    await self.session.log(f"versions: the new one stands: {new}; the one before: {old}")
    if trying and passed and costs and old_cost and (old_cost - cost) / abs(old_cost) >= IMPROVE_GAIN:
      self.gain = f"{abs(old_cost):,.10g} to {abs(cost):,.10g} {self.limits_report['objective']['unit']}".strip()
    if passed:
      await self.keep_version()
    else:
      self.version = None  # by the newest checker it is no better than what is on disk

  def improve_due(self) -> bool:
    """Whether the work goes back for a better design: a passing version is saved, a quantity is scored, and time is left."""
    if not IMPROVE or not self.version or self.limits_left or self.versions_at != self.tool_calls_run:
      return False
    if self.improve_rounds >= IMPROVE_ROUNDS or self.improve_rounds and not self.gain:
      return False
    if (self.limits_report or {}).get("state") != "ran" or getattr(self, "actions", None):
      return False  # nothing measured, or something done in an application that no copy brings back
    left = self.session.time_left()
    if left is not None and left < max(IMPROVE_MIN_SEC, min(IMPROVE_MIN_SHARE * (self.time_total or 0), IMPROVE_ENOUGH_SEC)):
      return False
    return bool(self.scored_words())

  async def improve_note(self) -> str:
    """The note that asks for a clearly better design, or ""."""
    if not self.improve_due():
      return ""
    total = (self.limits_report or {}).get("objective")
    self.improve_rounds += 1
    self.improving = True
    self.limit_rounds, self.limits_count = 0, None  # a new design has its own rounds of the limits check
    await self.session.log(f"improvement round {self.improve_rounds} of {IMPROVE_ROUNDS}: the saved version has {self.describe()}")
    return IMPROVE_NOTE.format(
        gain=f"The new design beats the one before it ({self.gain}), so look once more. " if self.gain else "",
        total=f" ({total['name']}: {total['value']:,.10g} {total['unit']})".replace(" )", ")") if total else "",
        quotes="\n".join(f"> {q}" for q in self.scored_words()),
        folder=VERSION_DIR + "/files", line="" if total else IMPROVE_LINE)

  async def last_version(self, answer: str = "") -> bool:
    """At an exit that cuts the work short: puts the saved version back, unless the files on disk pass as well.

    `answer` is the worker's own final answer, if it gave one after its last change. Returns
    whether the saved version, with its answer, is what is handed over.
    """
    if not self.version or self.versions_at == self.tool_calls_run:
      return False
    self.versions_at = self.tool_calls_run
    same = await self.version_tool("same")
    if same is None or same["same"] and answer:
      return False
    if not same["same"]:
      if any(a.get("status") in ("ok", "unknown") for a in (getattr(self, "actions", None) or {}).values()):
        await self.session.log("versions: skipping rollback on exit because application actions were already committed")
        return False
      if not self.improving and await self.passes():
        return False
      if await self.version_tool("swap") is None:
        return False
      self.limits_left, self.file_faults = [], self.version["faults"]
      self.last_check = list(self.file_faults)
      await self.session.log("versions: the work was cut short, so the last version that passed is handed over")
    self.session.final_message = self.full_answer = self.version["answer"]
    return True

  async def passes(self) -> bool:
    """Whether the files on disk are to stay: they do unless something shows that they are worse than the saved version.

    A check that cannot run says nothing, and the newer work is what the grader should see.
    """
    missing = await self.missing_outputs()
    if not getattr(self, "output_check_unknown", "") and set(missing) - set(self.version["missing"]):
      return False
    faults = await self.code_faults()
    if getattr(self, "code_check_unknown", ""):
      await self.session.log("versions: the files could not be checked; they stay as they are")
    elif len(missing) + len(faults) > len(self.version["faults"]):
      return False
    left = self.session.time_left()
    if self.limits_off or left is not None and left < 60:
      return True
    if not await self.measure():
      await self.session.log("versions: the limits checker did not run; the files stay as they are")
      return True
    return not self.limits_left
