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

"""The independent check: a second agent works the deciding results out again, from the documents and the delivered choices.

The worker's own limits checker shares every reading of the worker: a rule that both misread
passes there. The second agent has a context of its own and the same tools. It gets the task,
the workspace note and the paths of the delivered files, not the worker's notes or programs.

It settles a list of limits that code makes, in a table that code reads and sends back where it has
gaps (stages/verdicts.py). RECHECK_SLICES deals the list out to several checkers, one after another,
each with a context of its own. After the rework they measure the files once more (RECHECK_AGAIN). Where
the list is too short for that, the second agent makes its own list and writes a report. Only the
worker changes the delivery.
"""

from __future__ import annotations

import json
import re
import collections
import shlex
from typing import Any

import clauses
import openai
import checks
import taskbridge
from config import (LIMITS_PATH, LIMITS_PROSE, NOTE_CHARS, RECHECK, RECHECK_AGAIN, RECHECK_AGAIN_ASK, RECHECK_AGAIN_NOTE, RECHECK_AGAIN_SEC,
                    RECHECK_AGAIN_TURNS, RECHECK_BACK, RECHECK_BACK_ROUNDS, RECHECK_BACK_TURNS, RECHECK_CLAUSES, RECHECK_DIR, RECHECK_HALF,
                    RECHECK_GRACE_SEC, RECHECK_MAX, RECHECK_MIN_SEC, RECHECK_NEAR, RECHECK_NOTE, RECHECK_PROMPT, RECHECK_REPLY, RECHECK_SEC, RECHECK_SHARE,
                    RECHECK_SLICE, RECHECK_SLICE_LEAST, RECHECK_SLICE_LIST, RECHECK_SLICE_LOOK, RECHECK_SLICE_MAX, RECHECK_SLICE_OTHERS,
                    RECHECK_SLICE_PROMPT, RECHECK_SLICE_SOON, RECHECK_SLICE_STOP, RECHECK_SLICE_TABLE, RECHECK_SLICE_TURNS, RECHECK_SLICES,
                    RECHECK_SOON, RECHECK_STOP, RECHECK_STORE, RECHECK_TOOLS, RECHECK_TURNS, SCRATCH_DIR, VERSION_DIR, VIEW_IMAGES)
from core.gateway import CutOff, OutOfTime, StreamBadRequest, StreamCut
from core.util import parse_arguments, visible, task_brief
from stages import verdicts
from stages.improve import Improve

# what a second agent takes over from the first: what the endpoint taught it, the task folder, the scan, the call numbers
SHARED = ("context_window", "token_limit", "effort", "refused_efforts", "responses", "cache_off", "output_ceiling", "max_output",
          "finish_margin", "margin_floor", "task_root", "intake", "calls_made", "tokens_used", "stream_options_off",
          "flat_history", "ladder_rung")

# a line of the report that opens a point, in the forms models give it: "WRONG: x", "2. **TIGHT** - x", "[WRONG] x"
OPENS = re.compile(r"[\s>#*_\u2022\d.)\[(-]*(?:(WRONG|TIGHT|AGREES?)\b|((?i:wrong|tight|agrees?))(?=[*_\])]*\s*[:\u2013\u2014]))"
                   r"[*_\])]*\s*[:\u2013\u2014-]?[*_]*\s*(.*)")


def report_points(text: str) -> list[str]:
  """The faults and doubts of a report, each once, with the lines that go with it, such as a WHY on a line of its own."""
  points: list[list[str]] = []
  for line in text.splitlines():
    m = OPENS.match(line)
    if m:
      points.append([(m[1] or m[2]).upper(), m[3]])
    elif points and not re.fullmatch(r"\W*DONE\W*", line):  # the word that a checker closes with is no part of a point
      points[-1][1] += " " + line
  return list(dict.fromkeys(f"{kind}: " + " ".join(words.split())[:900]
                            for kind, words in points if kind in ("WRONG", "TIGHT") and len(words.strip()) > 15))


def set_aside(table: str) -> str:
  """Where a checker's first table lies while it measures the reworked files."""
  return table.replace(".tsv", "_before.tsv")


def worst_first(points: list[str]) -> list[str]:
  order = ("WRONG", "TIGHT", "DIFFERS", "UNVERIFIED")
  return sorted(dict.fromkeys(points), key=lambda p: order.index(re.match(r"[A-Z]+", p)[0]) if re.match(r"[A-Z]+", p) and re.match(r"[A-Z]+", p)[0] in order else len(order))


class Recheck(Improve):
  """Has the version on disk checked once by agents that did not make it, after the search for a better one."""

  rechecked = False  # it has run
  recheck_sent = 0  # times that its points went back
  checkers: list[tuple[Any, ...]] | tuple[()] = ()  # who looks again after the rework: (agent, the lines of its table)
  checked_files: dict[str, str] | None = None  # the delivered files that they saw, by their hashes
  checked_prose: set[str] | tuple[str, ...] = ()  # prose basenames cited by checker findings
  _using_recheck_store = False  # True while again_note preserves pre-recheck VERSION_DIR backup
  _pending_recheck_version = False  # True when settle_version deferred overwriting VERSION_DIR
  unverified_limits: list[str] | tuple[str, ...] = ()  # advisory OPEN limits left unsettled by checkers
  overflow_limits: list[dict[str, Any]] | tuple[dict[str, Any], ...] = ()  # limits exceeding RECHECK_SLICES*RECHECK_SLICE
  clauses_listed = False  # the requirements list was made at the start (list_clauses)
  role = "worker"  # whose calls the log shows
  turn_words = (RECHECK_HALF, RECHECK_SOON, RECHECK_STOP)  # what a checker is told as its turns run out
  table = ""  # the file that a checker's result goes into, "" where the result is what it says
  items: list[dict[str, Any]] | tuple[()] = ()  # the limits that this table has to settle
  said: list[str] | tuple[()] = ()  # the last message of each round: lines of the table can stand there too

  def recheck_due(self) -> bool:
    """Whether the version on disk goes to a second agent: a program tested its limits, and time is left.

    That is a version that passes. It is also one that leaves a limit open after the rounds of the
    limits check, where no passing version stands in for it: that work needs the check most.
    """
    return RECHECK and not self.rechecked and self.can_check(RECHECK_MIN_SEC)

  def again_due(self) -> bool:
    """Whether the checkers look once more: their points went back, and the files are others now."""
    return bool(self.checkers) and self.can_check(RECHECK_AGAIN_SEC) and self.checked_files != self.measured_files()

  def can_check(self, seconds: float) -> bool:
    if self.versions_at != self.tool_calls_run or bool(self.version) == bool(self.limits_left):
      return False
    left = self.session.time_left()
    return (self.limits_report or {}).get("state") == "ran" and (left is None or left >= seconds)

  async def recheck_note(self) -> str:
    """What the check found, or after the rework what is left or new, as a note for the worker, or "".

    The check is an extra: an error inside it is logged, and the run goes on with the delivery as it was.
    """
    kept = await self.checker_files()
    try:
      return await self.checked_note()
    except taskbridge.Cancelled:
      try:
        await self.undo_changes()
      except Exception as exc:  # pylint: disable=broad-exception-caught  # the cancel has to go through
        self.event("cancel_undo_failed", error=type(exc).__name__)  # the session is cancelled: no log
      raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
      await self.session.log(f"independent check failed: {type(exc).__name__}: {str(exc)[:200]}")
      self.checkers = ()
      await self.undo_changes()
      return ""
    finally:
      await self.restore_files(kept)

  async def checker_files(self) -> dict[str, bytes]:
    """The worker's checker and basis as they are now: a second agent may write over them."""
    kept = {}
    for path in (LIMITS_PATH, checks.BASIS_PATH):
      try:
        kept[path] = await self.session.read_file(path)
      except (taskbridge.TaskError, OSError):
        pass
    return kept

  async def restore_files(self, kept: dict[str, bytes]) -> None:
    for path, data in kept.items():
      try:
        if await self.session.read_file(path) != data:
          await self.session.write_file(path, data.decode("utf-8"))
      except (taskbridge.TaskError, OSError, UnicodeDecodeError) as exc:
        await self.session.log(f"{path} could not be restored: {type(exc).__name__}")

  async def checked_note(self) -> str:
    if self.again_due():
      return await self.again_note()
    if not self.recheck_due():
      return ""
    self.rechecked = True
    if not self.version and await self.version_tool("save", RECHECK_STORE) is None:
      await self.session.log("independent check skipped: could not save backup copy to RECHECK_STORE")
      return ""  # nothing could put back what a checker changes
    self.unverified_limits = []
    self.overflow_limits = []
    slices = await self.limit_slices()
    points = await self.sliced_check(slices) if slices else await self.broad_check()
    overflow_note = (
        f"\n\nNote: {len(self.overflow_limits)} lower-priority limit(s) exceeded independent-check slice capacity"
        " and were not independently re-measured; verify them against your governing calculation/register."
        if self.overflow_limits else ""
    )
    if not points:
      self.checkers = ()
      await self._cleanup_recheck_store()
      if self.unverified_limits:
        advisory = "\n".join(f"- {u}" for u in self.unverified_limits[:6])
        await self.session.log(f"independent check: {len(self.unverified_limits)} limit(s) left UNVERIFIED: "
                               + "; ".join(self.unverified_limits[:6]))
        return ("Before you finish: the independent check could not settle the limit(s) below (they are NOT confirmed"
                " faults). Verify each one yourself against the governing documents, update files only if wrong, then"
                f" reply with your complete final answer:\n{advisory}{overflow_note}")
      return ""
    self.checked_prose = self._cited_prose(points)
    self.checked_files = self.measured_files()
    out_points = points[:RECHECK_SLICE_MAX if slices else RECHECK_MAX]
    note = self.sent_back(RECHECK_NOTE, out_points)
    if self.unverified_limits:
      note += ("\n\nAlso verify these unsettled limit(s) yourself (the checker could not settle them; they are NOT"
               " confirmed faults):\n" + "\n".join(f"- {u}" for u in self.unverified_limits[:6]))
    return note + overflow_note

  def _cited_prose(self, points: list[str]) -> set[str]:
    """Relative paths of delivered prose files explicitly referenced by checker findings."""
    hashes = (self.limits_report or {}).get("file_hashes") or {}
    prose_paths = [p for p in hashes if p.lower().endswith(LIMITS_PROSE)]
    base_counts: dict[str, int] = {}
    for p in prose_paths:
      b = p.rsplit("/", 1)[-1].lower()
      base_counts[b] = base_counts.get(b, 0) + 1
    joined = " ".join(points).lower()
    cited: set[str] = set()
    for p in prose_paths:
      pl = p.lower()
      base = pl.rsplit("/", 1)[-1]
      if re.search(r"(?<![\w/.-])" + re.escape(pl) + r"(?![\w.-])", joined):
        cited.add(pl)
      elif base_counts[base] == 1 and re.search(r"(?<![\w/.-])" + re.escape(base) + r"(?![\w.-])", joined):
        cited.add(pl)
    return cited

  def sent_back(self, note: str, points: list[str]) -> str:
    self.recheck_sent += 1
    self.limit_rounds, self.limits_count = 0, None  # a corrected method has its own rounds of the limits check
    return note.format(items="\n".join(f"- {p}" for p in points))

  def measured_files(self) -> dict[str, str]:
    """The delivered files by their hashes; prose files are included only when cited by checker findings."""
    cited = set(getattr(self, "checked_prose", ()) or ())
    return {p: h for p, h in ((self.limits_report or {}).get("file_hashes") or {}).items()
            if not p.lower().endswith(LIMITS_PROSE) or p.lower() in cited}

  async def _cleanup_recheck_store(self) -> None:
    """Removes temporary RECHECK_STORE backup once no further checker undo needs it."""
    try:
      await self.session.exec(f"rm -rf {shlex.quote(RECHECK_STORE)}", 30)
    except taskbridge.TaskError:
      pass

  def delivered(self) -> str:
    """The paths of the delivered files without the written reports, one to a line."""
    report = self.limits_report or {}
    listed = list(report.get("paths") or report.get("files", []))
    # and the data files that the saved copy of the run's work holds, which the checker's report may not name
    listed += [p for p in getattr(self, "tree_files", [])
               if re.search(r"(?i)\.(?:ifc|dxf|dwg|csv|xlsx|json|xml|geojson|inp)$", p)
               and not any(str(have).endswith(p) for have in listed)]
    return "\n".join(f"- {path}" for path in listed)

  def check_papers(self) -> str:
    """What every checker gets: the task, the paths of the delivered files and the workspace note."""
    scan = self.intake.note(NOTE_CHARS) if self.intake else ""
    return (f"TASK:\n{task_brief(self)}\n\nDELIVERED FILES (without the written reports, which argue for the work):\n{self.delivered()}"
            + (f"\n\nTHE WORKSPACE:\n{scan}" if scan else ""))

  def check_words(self) -> dict[str, str]:
    """The parts of a checker's instructions that depend on the task and the settings."""
    return {"workdir": self.root(), "scratch": SCRATCH_DIR, "limits": LIMITS_PATH, "image_tool": ", view_image for drawings" if VIEW_IMAGES else "",
            "clauses": RECHECK_CLAUSES.format(path=clauses.LIST_PATH) if self.clauses_listed else ""}

  def check_ends(self) -> float | None:
    """The seconds left on the clock at which the whole check has to be over."""
    left = self.session.time_left()
    return None if left is None else left - min(RECHECK_SEC, RECHECK_SHARE * left)

  # ---------------------------------------------------------------- one broad check
  async def broad_check(self) -> list[str]:
    """The points of one second agent that looks at the whole delivery and reports what it finds."""
    peer = self.second_agent(RECHECK_PROMPT.format(limit=RECHECK_MAX, turns=RECHECK_TURNS, **self.check_words()), self.check_papers())
    try:
      text, _ = await peer.heard(RECHECK_TURNS, self.check_ends())
    finally:
      await self.take_over(peer)
    points = report_points(text)
    await self.session.log(f"independent check: {len(points)} point(s)" if text.strip() else "independent check: no report")
    return points

  # ---------------------------------------------------------------- small checks, each with a slice of the limits
  async def limit_slices(self) -> list[list[dict[str, Any]]]:
    """The limits to settle, dealt out to the small checks; [] when these are off or the list is too short for them."""
    if RECHECK_SLICES <= 0:
      return []
    try:
      listed = json.loads(await self.session.read_file(clauses.JSON_PATH)) if self.clauses_listed else []
    except (taskbridge.TaskError, OSError, ValueError):
      listed = []
    items = verdicts.limit_list(self.limits_report or {}, listed if isinstance(listed, list) else [], task_brief(self))
    if len(items) < RECHECK_SLICE_LEAST:
      return []
    slices = verdicts.cut(items, RECHECK_SLICES, RECHECK_SLICE)
    kept_objs = {id(i) for s in slices for i in s}
    self.overflow_limits = [i for i in items if id(i) not in kept_objs]
    left_out = len(self.overflow_limits)
    await self.session.log(f"independent check: {len(items)} limits on the list" + (f", the {left_out} least telling left out" if left_out else ""))
    return slices

  async def sliced_check(self, slices: list[list[dict[str, Any]]]) -> list[str]:
    """The points of one small check after another, the most serious first."""
    turns = RECHECK_SLICE_TURNS + max(map(len, slices)) // 2
    system = RECHECK_SLICE_PROMPT.format(turns=turns, others=RECHECK_SLICE_OTHERS if len(slices) > 1 else "", **self.check_words())
    papers, ends = self.check_papers(), self.check_ends()
    points: list[str] = []
    self.checkers = []
    for n, items in enumerate(slices, 1):
      table = f"{RECHECK_DIR}/{n}/verdicts.tsv"
      # the list comes last: what stands before it is the same for every check, and is read from the cache
      peer = self.second_agent(system, "\n\n".join((papers, RECHECK_SLICE_TABLE.format(table=table),
                                                    RECHECK_SLICE_LIST.format(limits=verdicts.as_text(items)))))
      peer.turn_words, peer.table, peer.items = ("", RECHECK_SLICE_SOON, RECHECK_SLICE_STOP), table, items
      found, rows, goes_on = await self.hear(f"{n} of {len(slices)}", peer, turns, self.share_ends(ends, len(slices) - n + 1))
      points += found
      if not goes_on:
        break
      if RECHECK_AGAIN and rows:
        self.checkers.append((peer, rows))
    return worst_first(points)

  async def again_note(self) -> str:
    """What the same checkers find in the reworked files that is still broken, or new, as a note for the worker, or "".

    They have their scripts and their reading of the clauses, and get the worker's answer to their points.
    What the worker left tight, or reports otherwise on purpose, is settled and does not go back again.
    """
    checkers, self.checkers = self.checkers, ()
    self.unverified_limits = []
    if await self.version_tool("save", RECHECK_STORE) is None:
      self._pending_recheck_version = False
      await self.session.log("independent check re-run skipped: could not save backup copy to RECHECK_STORE")
      return ""
    ends, points, all_clean = self.check_ends(), [], True
    reply = (getattr(self.session, "final_message", "") or "").strip()
    reply = reply if len(reply) <= RECHECK_REPLY else reply[:RECHECK_REPLY] + " ... (cut)"
    self._using_recheck_store = True
    try:
      for n, (peer, before) in enumerate(checkers, 1):
        turns = RECHECK_AGAIN_TURNS + len(peer.items) // 8
        self.hand_over(peer)
        peer.messages.append({"role": "user", "content": RECHECK_AGAIN_ASK.format(
            files=self.delivered(), reply=reply, table=peer.table, aside=set_aside(peer.table), turns=turns)})
        found, rows, goes_on = await self.hear(f"{n} of {len(checkers)}, after the rework", peer, turns,
                                               self.share_ends(ends, len(checkers) - n + 1), before)
        points += found
        if (not goes_on or not rows or any(r["verdict"] == "OPEN" for r in rows)
            or {i["id"] for i in peer.items} - {r["limit"] for r in rows}):
          all_clean = False
        if not goes_on:
          break
    except BaseException:
      await self.undo_changes(RECHECK_STORE)
      raise
    finally:
      self._using_recheck_store = False
      await self._cleanup_recheck_store()
    points = worst_first(points)[:RECHECK_SLICE_MAX]
    if not points:
      if getattr(self, "_pending_recheck_version", False) and all_clean:
        self._pending_recheck_version = False
        await self.keep_version()
      elif self.unverified_limits:
        advisory = "\n".join(f"- {u}" for u in self.unverified_limits[:6])
        return ("Before you finish: the re-check could not settle the limit(s) below (NOT confirmed faults)."
                f" Verify each yourself, then reply with your complete final answer:\n{advisory}")
      return ""
    note = self.sent_back(RECHECK_AGAIN_NOTE, points)
    if self.unverified_limits:
      note += ("\n\nAlso verify these unsettled limit(s) yourself (NOT confirmed faults):\n"
               + "\n".join(f"- {u}" for u in self.unverified_limits[:6]))
    return note

  def share_ends(self, ends: float | None, checks: int) -> float | None:
    """The seconds left on the clock at which the next of so many checks has to be over."""
    left = self.session.time_left()
    return None if left is None or ends is None else left - (left - ends) / checks

  async def hear(self, which: str, peer: "Recheck", turns: int, stop_at: float | None,
                 before: list[dict[str, str]] | None = None) -> tuple[list[str], list[dict[str, str]], bool]:
    """Has one checker settle its slice: its points, the lines of its table, and whether another check can follow."""
    try:
      rows, others, lacking, rounds, goes_on = await peer.settle(turns, stop_at, again=before is not None)
    finally:
      await self.take_over(peer)
    if not rows:
      await self.session.log(f"independent check {which}: WARNING verdicts table is empty after {rounds} round(s)")
    open_ids = {r["limit"] for r in rows if r["verdict"] == "OPEN"}
    states, held = verdicts.item_states(peer.items, rows), {r["limit"] for r in rows}
    why = lambda i: ("was never checked" if i["id"] not in held else
                     "was settled in part and remained OPEN in part" if states[i["id"]] == "partial" else "remained OPEN")
    # a table with no line at all is a check that failed as a whole: logged above, and no version is taken on its word
    unverified = [f"UNVERIFIED: {i['id']} ({i['source'][:80]}): {i['words'][:120]} {why(i)}"
                  for i in peer.items if rows and states[i["id"]] in ("unverified", "partial")]
    if unverified:  # a limit without a line is no pass
      self.unverified_limits = list(getattr(self, "unverified_limits", ()) or ()) + unverified
    found = verdicts.findings(peer.items, rows, peer.table, before) + others
    self.event("recheck_table", check=which, limits=len(peer.items), lines=len(rows), lacking=len(lacking),
               open=len(open_ids), rounds=rounds, points=len(found), broken=sum(p.startswith("WRONG") for p in found),
               states=dict(collections.Counter(states.values())))
    await self.session.log(f"independent check {which}: {len(peer.items)} limits, {len(rows)} lines, {len(lacking)} still open, "
                           f"{len(found)} point(s)" + (f", {len(open_ids)} UNVERIFIED" if open_ids else ""))
    return found, rows, goes_on

  async def settle(self, turns: int, stop_at: float | None, again: bool = False) -> tuple[Any, ...]:
    """Runs this agent on its slice until the table is complete, or its rounds are used.

    `again` is the look after the rework: the first table is set aside, and the scripts stay.
    Returns the lines of the table, the faults it found off its list, what the table still lacks, the
    rounds it took, and whether another check can follow (not when the model or the clock gave out).
    """
    items, table = self.items, self.table
    folder = table.rsplit("/", 1)[0]
    try:
      await self.session.exec(f"mv -f {table} {set_aside(table)}" if again else f"rm -rf {folder}; mkdir -p {folder}")
    except taskbridge.TaskError as exc:
      await self.session.log(f"independent check: no folder for the table: {str(exc)[:200]}")
    self.said = []
    rows: list[dict[str, str]] = []
    lacking: list[str] = []
    for n in range(RECHECK_BACK_ROUNDS + 1):
      text, goes_on = await self.heard(RECHECK_BACK_TURNS + len(lacking) // 2 if n else turns, stop_at)
      self.said.append(text)
      rows = await self.table_rows()
      lacking = verdicts.still_open(items, rows, again=again or n > 0)
      left = self.session.time_left()
      if not lacking or not goes_on or stop_at is not None and left is not None and left < stop_at:
        break
      if n < RECHECK_BACK_ROUNDS:
        self.messages.append({"role": "user", "content": RECHECK_BACK.format(table=table, points="\n".join(f"- {p}" for p in lacking[:40]))})
    if again or n:  # asked for once more, and left open all the same
      unsettled = {r["limit"] for r in rows if r["verdict"] == "OPEN"}
      lacking += [f"{i['id']}: it is still OPEN." for i in items if i["id"] in unsettled]
    return rows, report_points("\n".join(self.said)), lacking, n + 1, goes_on

  async def table_rows(self) -> list[dict[str, str]]:
    """The lines of this checker's table as they are now."""
    try:
      held = (await self.session.read_file(self.table)).decode("utf-8", "replace")
    except (taskbridge.TaskError, OSError):
      held = ""
    return verdicts.merged(verdicts.read_table(held), verdicts.read_table("\n".join(self.said)))

  # ---------------------------------------------------------------- the second agent
  def second_agent(self, system: str, user: str) -> "Recheck":
    """An agent with a context of its own on the same container."""
    peer = type(self)(self.session)
    self.hand_over(peer)
    peer.role = "checker"
    peer.tools = [t for t in peer.tools if t["function"]["name"] in RECHECK_TOOLS]
    peer.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    return peer

  def hand_over(self, peer: "Recheck") -> None:
    for name in SHARED:
      setattr(peer, name, getattr(self, name))
    peer.tokens_kept = self.rework_tokens()

  async def take_over(self, peer: "Recheck") -> None:
    """Takes a checker's calls and log into this agent's, and undoes what it changed."""
    self.calls_made, self.tokens_used = peer.calls_made, peer.tokens_used
    self.events += peer.events
    peer.events = []  # it may be asked once more
    await self.undo_changes()

  async def undo_changes(self, store: str | None = None) -> None:
    """Puts back delivered files that a checker changed."""
    use_store = store or (RECHECK_STORE if (not self.version or getattr(self, "_using_recheck_store", False)) else VERSION_DIR)
    if await self.version_tool("same", use_store) == {"same": False} and await self.version_tool("swap", use_store):
      await self.session.log("independent check: it changed the delivered files; the saved ones are put back")
      if use_store == VERSION_DIR:
        await self.keep_version()
      else:
        await self.version_tool("save", use_store)

  async def heard(self, turns: int, stop_at: float | None) -> tuple[str, bool]:
    """This agent's last message, "" when it failed, and whether the model and the clock allow another agent after it."""
    try:
      return await self.converse(turns, stop_at), True
    except (OutOfTime, CutOff, openai.OpenAIError, StreamBadRequest, StreamCut, taskbridge.TaskError) as exc:
      await self.session.log(f"independent check ended early: {type(exc).__name__}: {str(exc)[:200]}")
      return "", isinstance(exc, (CutOff, StreamCut))

  async def converse(self, turns: int, stop_at: float | None) -> str:
    """Runs the check (talk_through) with its tools, too, cut to end by `stop_at` seconds left on the clock."""
    held = getattr(self, "finish_margin", 0.0)
    if stop_at is not None:  # commands and application calls end before the finish margin
      self.finish_margin = max(held, stop_at - RECHECK_GRACE_SEC)
    try:
      return await self.talk_through(turns, stop_at)
    finally:
      self.finish_margin = held

  async def talk_through(self, turns: int, stop_at: float | None) -> str:
    """Runs this agent's tools until it answers. After `turns` calls, or at `stop_at` seconds left, it has to.

    A model does not count its own calls: it is told when half of them are used, and when few are left. One
    that has a table to fill in hears of it in between, each time that the table has not grown: on Gemini a
    check that was cut off at call 21 had measured a lot by then, and had written none of it down.
    The last call still offers the tools. With tool choice "none" in the middle of a talk Gemini read all of
    the prompt anew, six of six times in the paid runs, for up to $0.48: the tools stand at its front. A tool
    call is a good end too where the harness reads a table: it writes the last lines.
    """
    half, soon, stop = self.turn_words
    # no call of the check, retries included, runs on into the time of the repairs
    cut = {} if stop_at is None else {"reserve": self.finish_margin}
    first, step = turns // 3, max(3, turns // 8)  # after how many calls the table is looked at
    bare = len(await self.without_line())  # how many limits had no line when it was last looked at
    silent = 0
    for turn in range(turns + 1):
      left = self.session.time_left()
      last = turn == turns or silent > 1 or stop_at is not None and left is not None and left < stop_at
      if last:
        self.messages.append({"role": "user", "content": stop})
      reply = await self.complete("auto", **cut)
      if last and reply.calls and not self.table:  # it would go on, but what it says is the result
        reply = await self.complete("none", **cut)
        reply.calls.clear()
      text = visible(reply.text or "")
      if not reply.calls and (last or text):
        self.messages.append(reply.message())  # the talk may go on from here
        return text
      if not reply.calls:  # neither text nor a tool call
        silent += 1
        self.messages.append({"role": "user", "content": "Your last reply was empty. Go on with the check, or report."})
        continue
      silent = 0
      arguments: list[Any] = [parse_arguments(call) for call in reply.calls.values()]
      self.messages.append(reply.message())
      await self.run_calls(reply, arguments)
      if last:
        return text
      used = turn + 1
      if half and used == turns // 2:
        self.messages.append({"role": "user", "content": half.format(used=used, turns=turns)})
      elif used == turns - RECHECK_NEAR:
        self.messages.append({"role": "user", "content": soon.format(left=RECHECK_NEAR)})
      elif self.table and used >= first and (used - first) % step == 0:
        without = await self.without_line()
        if without and len(without) >= bare:
          self.messages.append({"role": "user", "content": self.look_words(used, turns, without)})
        bare = len(without)
    return ""

  async def without_line(self) -> list[str]:
    """The numbers of the limits that have no line in the table yet."""
    if not self.table:
      return []
    held = {r["limit"] for r in await self.table_rows()}
    return [i["id"] for i in self.items if i["id"] not in held]

  def look_words(self, used: int, turns: int, without: list[str]) -> str:
    """What a checker is told whose table has not grown since the last look."""
    done = len(self.items) - len(without)
    state = f"it has lines for {done} of the {len(self.items)} limits, no more than at the last look" if done else "it holds no line yet"
    return RECHECK_SLICE_LOOK.format(table=self.table, used=used, turns=turns, state=state, without=", ".join(without) if done else "all of them")
