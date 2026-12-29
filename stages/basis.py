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

"""The requirements first: one list of what binds the work, written before the design and checked as soon as it is there.

A worker that is only told to collect the requirements early does it when something stops it,
at the finish, with the design made and the register written from memory. So the list is a step
of its own: the start note asks for it, the harness compares it with the clauses of the
documents (the audit of checks.py) when it appears, and asks again when it does not. The
design, the limits checker and the register are then made from it.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from typing import Any

import checks
import intake
import taskbridge
from core.util import task_brief
from config import (BASIS_ASK, BASIS_ASKS, BASIS_CHECKS, BASIS_FIRST, BASIS_NEXT, BASIS_PATH, BASIS_REPORT, BASIS_UNOPENED,
                    BASIS_UNREAD, START_MARK)

_BASH_WRITE = re.compile(r"(?:>>?|\|\s*tee\b|\b(?:python3?|node|perl|ruby|bash|sh|cp|mv|touch|make|awk)\b|\bsed\s+-i)", re.I)
_BASH_READ = re.compile(r"^\s*(?:grep|rg|cat|head|tail|less|more|ls|find|stat|wc|echo|printf|pwd|cksum|md5sum|sha256sum|sed\s+-n)\b")
_LOW_DOC = re.compile(r"\.(?:dxf|dwg|xlsx?|xlsm|csv|ifc|pdf)$|(?:drawing|schedule|plan|sheet|criteria|spec|detail)", re.I)


def _could_write_basis(args: Any, name: str, already_named: bool) -> bool:
  if not isinstance(args, dict):
    return False
  if "content" in args or "old_text" in args:
    return name in str(args.get("path", ""))
  if "command" in args:
    cmd = str(args.get("command", ""))
    if _BASH_READ.match(cmd) and not _BASH_WRITE.search(cmd):
      return False
    if name in cmd and _BASH_WRITE.search(cmd):
      return True
    if already_named and _BASH_WRITE.search(cmd):
      return True
  return False


def _is_design_write(args: Any) -> bool:
  if not isinstance(args, dict) or ("content" not in args and "old_text" not in args):
    return False
  path = str(args.get("path", "")).strip()
  if not path:
    return False
  norm = posixpath.normpath(path)
  return norm != posixpath.normpath(BASIS_PATH) and not norm.startswith("/tmp/ple_work/")


def _stub_note(reason: str, unread: str) -> str:
  return (f"\n[{BASIS_PATH} {reason} Write non-empty tab-separated rows with header "
          f"(document, clause, requirement, value, applies_to) and one requirement row per line below it.{unread}]")


class Basis:
  """Follows the worker's list of requirements from the first turns to the design."""

  basis_named = False  # a write/script call has touched the file
  basis_seen = ""  # its size and checksum at the last valid check
  basis_stub_seen = ""  # size and checksum of the last empty/header-only/stub note
  basis_checks = 0  # valid versions checked
  basis_asked = 0  # turn reminders sent
  basis_write_asked = False  # one-shot reminder when first design/code/output write happens

  async def basis_word(self, arguments: list[Any]) -> str:
    """What a turn's results say of the list: what its check found, or that it is still missing; else ""."""
    wanted = self.basis_wanted if hasattr(self, "basis_wanted") else self.clauses_listed
    if not BASIS_FIRST or not wanted or self.basis_checks >= BASIS_CHECKS or self.finish_rounds:
      return ""
    name = posixpath.basename(BASIS_PATH)
    maybe_write = any(_could_write_basis(a, name, self.basis_named) for a in arguments)
    if maybe_write:
      self.basis_named = True
    should_check = maybe_write or (self.basis_named and self.tool_calls_run % 3 == 0)
    if should_check:
      q = shlex.quote(BASIS_PATH)
      try:
        result = await self.session.exec(
            f"if [ -s {q} ]; then cksum {q}; echo __NONWS__; grep -c '[^[:space:]]' {q} || true; fi; true", 30)
      except taskbridge.TaskError:
        return ""
      raw = str(result.get("output", ""))
      if not raw.strip():
        self.basis_seen = ""
        self.basis_stub_seen = ""
      else:
        head, sep, tail = raw.partition("__NONWS__")
        now = " ".join(head.split())
        nonws = None
        if sep:
          m = re.search(r"\d+", tail)
          nonws = int(m.group(0)) if m else 0
        if now and now != self.basis_seen and now != self.basis_stub_seen:
          if nonws == 0:
            self.basis_stub_seen = now
            self.basis_seen = ""
            await self.session.log("requirements list: whitespace-only file; asking for header + rows")
            return _stub_note("is empty (whitespace only).", self.unread_word())
          if nonws == 1:
            self.basis_stub_seen = now
            self.basis_seen = ""
            await self.session.log("requirements list: single non-empty line (stub); asking for header + rows")
            return _stub_note("has only one non-empty line (no requirement rows).", self.unread_word())
          return await self.basis_report(now)
    marks = sum(self.tool_calls_run >= turns for turns in BASIS_ASKS)
    if self.basis_seen:
      return ""
    if not self.basis_write_asked and self.tool_calls_run >= 2 and any(_is_design_write(a) for a in arguments):
      self.basis_write_asked = True
      if marks > self.basis_asked:
        self.basis_asked = marks
      await self.session.log(f"requirements list: design/output write before {BASIS_PATH} at turn {self.tool_calls_run}")
      return BASIS_ASK.format(unread=self.unread_word())
    if marks <= self.basis_asked:
      return ""
    self.basis_asked = marks
    await self.session.log(f"requirements list: not written after {self.tool_calls_run} turns; the model is asked for it")
    return BASIS_ASK.format(unread=self.unread_word())

  def unread_word(self) -> str:
    """Names the current documents that bear on the task and that no call has opened, best first; "" when there are none.

    The reviewer names them too, but after the work is done.
    """
    names = [d for d in self.unopened_documents(40) if not intake.OLD_PATH.search(d.split(": ")[0])]
    scan = getattr(self, "intake", None)
    if len(names) < BASIS_UNOPENED and scan and getattr(scan, "docs", None):
      gone = set(getattr(self, "touched", ())) | set(getattr(scan, "opened", ()))
      seen_paths = {n.split(": ")[0] for n in names}
      extra = [d for d in scan.docs
               if d["path"] not in gone and d["path"] not in seen_paths
               and not d["path"].startswith(("output/", "outputs/", "submission/"))
               and not intake.OLD_PATH.search(d["path"])
               and (len(scan.docs) <= 25 or _LOW_DOC.search(d["path"]) or _LOW_DOC.search(d.get("title", "")))]
      extra.sort(key=lambda d: (not d.get("named"), -d.get("rank", 0), d["path"]))
      for d in extra[:40 - len(names)]:
        names.append(f"{d['path']}" + (f": {d['title']}" if d.get("title") else ""))
    more = f"; and {len(names) - BASIS_UNOPENED} more" if len(names) > BASIS_UNOPENED else ""
    return BASIS_UNREAD.format(names="; ".join(n[:140] for n in names[:BASIS_UNOPENED]) + more) if names else ""

  async def basis_report(self, now: str = "") -> str:
    """Compares the list with the documents, as the register is at the finish, and names what comes next."""
    check_num = self.basis_checks + 1
    try:
      result = await self.session.exec(
          f"rm -f {shlex.quote(checks.REPORT_PATH)}; " + checks.command(
              self.session.workdir, START_MARK, task_brief(self), True,
              self.root() if self.root() != self.session.workdir else "", False, True, BASIS_PATH, check_num), 300)
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError(str(result.get("output", ""))[-200:])
      found = checks.parse(await self.session.read_file(checks.REPORT_PATH))
    except (taskbridge.TaskError, ValueError) as exc:
      await self.session.log(f"requirements list: not checked ({type(exc).__name__}: {str(exc)[:200]})")
      return ""
    lead = f"{BASIS_PATH}: "
    points = [p.removeprefix("CHECK: ").removeprefix(lead) for p in found if not p.startswith("UNKNOWN: ")]
    size, points = (points[0], points[1:]) if points else ("", [])
    is_stub = (not size or size.startswith("0 lines")
               or any("name the columns" in p for p in points))
    if is_stub:
      if now:
        self.basis_stub_seen = now
      self.basis_seen = ""
      if not points:
        points = ["the first line is to name the columns, separated by tabs: document, clause, requirement, value, applies_to,"
                  " with non-empty tab-separated requirement rows below it"]
      unread = self.unread_word().strip()
      if unread:
        points.append(unread)
      await self.session.log(f"requirements list: stub/invalid ({size}), {len(points)} point(s); check not counted")
      return BASIS_REPORT.format(path=BASIS_PATH, size=size or "empty",
                                 points="".join(f"\n- {p}" for p in points), next="")
    self.basis_seen = now
    self.basis_stub_seen = ""
    self.basis_checks = check_num
    unread = self.unread_word().strip() if self.basis_checks == 1 else ""
    points += [unread] if unread else []
    await self.session.log(f"requirements list: check {self.basis_checks} of {BASIS_CHECKS}: {size}, {len(points)} point(s)")
    self.event("basis", check=self.basis_checks, size=size, points=len(points))
    return BASIS_REPORT.format(path=BASIS_PATH, size=size, points="".join(f"\n- {p}" for p in points) or " No fault found.",
                               next=BASIS_NEXT if self.basis_checks == 1 else "")
