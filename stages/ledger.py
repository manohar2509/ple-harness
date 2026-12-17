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

"""The requirement ledger and its check against the source files."""

from __future__ import annotations

import json
import re
import shlex
import taskbridge
import checks
from typing import Any
from config import SOURCE_TYPED, LEDGER_EVIDENCE, LEDGER_FIELDS, LEDGER_NOTE_CHARS, LEDGER_PATH, SOURCE_AUTHORITY, SOURCE_CHECK, SOURCE_PAGES
from intake import TEXT_DIR
from core.tools import tool
from core.util import clip, instruction_asks, named_outputs


LEDGER_TOOL = tool(
    "record_requirements",
    "Add to, or update, the list of requirements the work has to meet. Each is"
    " checked against its source file, and the list is kept when older turns"
    " are removed.",
    ["items"],
    items={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "Give it to update an entry already listed.",
                },
                "source": {
                    "type": "string",
                    "description": "Path of the file that states it, or 'task instruction' for an ask in the task itself.",
                },
                "clause": {
                    "type": "string",
                    "description": "Section, table or paragraph number as written.",
                },
                "requirement": {"type": "string"},
                "value": {"type": "string", "description": "Literal source value, sign, limit direction and unit. Keep converted or derived quantities in evidence so source matching does not confuse a conversion with a quotation."},
                "kind": {"type": "string", "description": "hard or soft"},
                "applies_to": {"type": "string"},
                "evidence": {
                    "type": "string",
                    "description": "For met: exact deliverable path or application object, observed result, and the readback or calculation that checked it. A plan is not evidence.",
                },
                "status": {
                    "type": "string",
                    "description": "open, met (requires evidence from the current deliverable) or n/a (explain why in evidence). For seeded T task asks, verify the requested disposition and mark met with evidence; n/a leaves that task ask open. Source text matching alone does not prove met.",
                },
            },
        },
    },
)


# Bind extracted text to the source bytes. Unversioned or stale text copies may
# help discovery, but cannot support a provenance check after the source changes.
SOURCE_WRAPPER = r'''
import contextlib, hashlib, io, json, os, shutil, sys, tempfile
items = json.load(open(sys.argv[1]))
original = sys.argv[4]
fresh = tempfile.mkdtemp(prefix="source-check-", dir="/tmp/ple_work")
hashes = {}
digests = {}
def digest(path):
    if path in digests:
        return digests[path]
    h = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    digests[path] = h.hexdigest()
    return digests[path]
try:
    for item in items:
        path = item["source"]
        try:
            sha = digest(path)
        except OSError:
            continue
        hashes[item["id"]] = sha
        rel = os.path.relpath(path, sys.argv[2]) + ".txt"
        if rel.startswith("../") or os.path.isabs(rel):
            continue
        copy = os.path.join(original, rel)
        try:
            expected = TRUSTED.get(path, {})
            text_sha = digest(copy)
            current = (not expected.get("cut")
                       and expected.get("source_sha256") == sha
                       and expected.get("text_sha256") == text_sha
                       and open(copy + ".sha256").read().strip() == sha
                       and open(copy + ".text.sha256").read().strip() == text_sha)
        except OSError:
            current = False
        if current and os.path.isfile(copy):
            target = os.path.join(fresh, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not os.path.lexists(target):
                os.symlink(copy, target)
    sys.argv[4] = fresh
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exec(CHECK_SCRIPT, {})
    result = json.loads(output.getvalue().strip().splitlines()[-1])
    result["source_hashes"] = hashes
    print(json.dumps(result))
finally:
    shutil.rmtree(fresh, ignore_errors=True)
'''


class Ledger:
  """The requirement ledger and its check against the source files."""

  async def seed_ledger(self) -> None:
    """Starts the requirement list with the task's own asks, T01, T02, ..., all open.

    The model marks each met (with evidence) or n/a as it checks it against the
    deliverables; open rows are reported in the completion audit, never counted
    as faults.
    """
    if self.ledger:
      return
    asks = instruction_asks(self.session.instruction)
    if not asks:
      return
    for i, ask in enumerate(asks, 1):
      self.ledger[f"T{i:02d}"] = {"status": "open", "kind": "task", "source": "task instruction", "requirement": ask}
    try:
      await self.session.write_file(LEDGER_PATH, json.dumps([{"id": k, **v} for k, v in self.ledger.items()], indent=1))
    except taskbridge.TaskError:
      pass
    await self.session.log(f"requirement list: started with the task's {len(asks)} asks")

  async def record_requirements(self, items: Any) -> str:
    """Adds or updates requirements, and looks them up in their sources.

    Args:
      items: List of entries with the fields in `LEDGER_FIELDS`, and `id` to
        update one.

    Returns:
      The ids recorded, and what could not be found in the sources.
    """
    if isinstance(items, str):
      items = json.loads(items)
    if not isinstance(items, list):
      raise ValueError("items must be a list")
    ids, changed, bind_ids, rejected = [], [], [], 0
    identity_rejected = []
    for item in items:
      if not isinstance(item, dict):
        rejected += 1
        continue
      key = str(item.get("id") or "")
      fields = {
          f: str(item[f]).strip() for f in LEDGER_FIELDS if item.get(f) is not None
      }
      if "evidence" in item:
        fields["evidence"] = str(item["evidence"]).strip()
      if key not in self.ledger:
        if not fields.get("requirement"):
          rejected += 1
          continue
        # the same requirement recorded again updates its entry
        same = [
            k
            for k, v in self.ledger.items()
            if all(v.get(f) == fields.get(f) for f in ("source", "clause", "requirement"))
        ]
        key = same[0] if same else f"R{len(self.ledger) + 1:03d}"
      entry = self.ledger.setdefault(key, {"status": "open"})
      if key.startswith("T") and entry.get("kind") == "task":
        # Task asks are seeded from the actual instruction. A status update
        # must not replace the ask with an easier requirement or a different
        # source and then declare that replacement satisfied.
        for field in ("source", "requirement", "kind"):
          if field in fields and fields[field] != entry.get(field):
            identity_rejected.append(key)
            fields.pop(field)
      if {"source", "clause", "requirement", "value"} & fields.keys():
        entry.pop("source_check", None)
      entry.update(fields)
      ids.append(key)
      if fields.get("evidence"):
        bind_ids.append(key)
      if {"source", "clause", "requirement", "value"} & fields.keys() or fields.get("status", "").lower() == "met":
        changed.append(key)
    if not ids:
      return "error: nothing recorded; give each entry a requirement, or the id to update"
    source_note = await self.check_sources(changed)
    await self.refresh_requirement_evidence(bind_ids)
    await self.session.write_file(
        LEDGER_PATH,
        json.dumps([{"id": k, **v} for k, v in self.ledger.items()], indent=1),
    )
    said = f"recorded {', '.join(ids[:40])}; {len(self.ledger)} in the list"
    if rejected:
      said += f"; {rejected} entries without a requirement were skipped"
    if identity_rejected:
      said += "; task requirement identities preserved for " + ", ".join(dict.fromkeys(identity_rejected))
    return said + source_note

  async def refresh_requirement_evidence(self, bind: list[str] | None = None) -> list[str]:
    """Binds file observations to bytes and invalidates them after a mutation.

    A model's evidence text remains an assertion, not an independent numerical
    proof. The digest only prevents that assertion surviving a file/source edit.
    Application object evidence still requires application readback.
    """
    bind = set(bind or [])
    records = []
    for key, entry in self.ledger.items():
      if entry.get("status", "").casefold() != "met":
        continue
      evidence = entry.get("evidence", "")
      paths = named_outputs(evidence) if evidence else []
      for path in named_outputs(self.session.instruction):
        if path in evidence and path not in paths:
          paths.append(path)
      source = entry.get("source", "")
      source = ("/tmp/ple_work/task_instruction.txt" if source.casefold() in
                {"task", "task instruction", "task instructions", "instruction", "instructions"}
                else self.path(source)) if source else ""
      previous = entry.get("evidence_files", "")
      try:
        previous = json.loads(previous) if previous else {}
      except (ValueError, TypeError):
        previous = {}
      records.append({"id": key, "source": source, "source_sha256": entry.get("source_sha256", ""),
                      "paths": {p: self.path(p) for p in paths}, "before": previous,
                      "bind": key in bind})
    if not records:
      return []
    script = r'''
import hashlib,json,os,sys
digests={}
unknown=set()
cap=int(sys.argv[2])
def digest(p):
    if p in digests:return digests[p]
    if not os.path.isfile(p) or os.path.islink(p):
        digests[p]=None
        return None
    if os.path.getsize(p)>cap:
        unknown.add(p)
        digests[p]=None
        return None
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    digests[p]=h.hexdigest()
    return digests[p]
out=[]
for row in json.load(open(sys.argv[1])):
    files={p:digest(target) for p,target in row['paths'].items()}
    missing=any(v is None and target not in unknown for p,target in row['paths'].items() for v in [files[p]])
    stale=bool(row['before']) and row['before']!=files and not row['bind']
    source_changed=bool(row['source_sha256']) and digest(row['source'])!=row['source_sha256']
    out.append({'id':row['id'],'files':files,'missing':missing,'stale':stale,'source_changed':source_changed,
                'unknown':any(p in unknown for p in row['paths'].values()) or row['source'] in unknown})
print(json.dumps(out))
'''
    try:
      evidence_path = "/tmp/ple_work/evidence_check.json"
      await self.session.write_file(evidence_path, json.dumps(records))
      cap = getattr(checks, "ARTIFACT_MAX_FILE_BYTES", 95 << 20)
      result = await self.session.exec("python3 -c " + shlex.quote(script) + " " + evidence_path + " " + str(cap), self.gate_timeout(120))
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError("evidence identity check did not complete")
      observed = json.loads(result.get("output", "").strip())
      if not isinstance(observed, list):
        raise ValueError("invalid evidence identity result")
    except (taskbridge.TaskError, ValueError):
      for row in records:
        self.ledger[row["id"]]["evidence_check"] = "unknown"
      return [row["id"] for row in records]
    invalid = []
    for row in observed:
      entry = self.ledger[row["id"]]
      if row.get("unknown"):
        entry["evidence_check"] = "unknown"
        entry["status"] = "open"
        invalid.append(row["id"])
      elif row["missing"] or row["stale"] or row["source_changed"]:
        entry["evidence_check"] = "stale" if row["stale"] or row["source_changed"] else "missing"
        entry["status"] = "open"
        invalid.append(row["id"])
      elif row["files"]:
        entry["evidence_files"] = json.dumps(row["files"], sort_keys=True)
        entry["evidence_check"] = "bytes_bound"
      else:
        entry["evidence_check"] = "model_assertion"
    if invalid:
      await self.session.write_file(LEDGER_PATH, json.dumps([{"id": k, **v} for k, v in self.ledger.items()], indent=1))
    return invalid

  async def check_sources(self, ids: list[str]) -> str:
    """Returns what of these entries their source files do not show."""
    items = []
    instruction_path = "/tmp/ple_work/task_instruction.txt"
    instruction_written = False
    for key in ids:
      entry = self.ledger[key]
      source = entry.get("source", "")
      if not source:
        entry["source_check"] = "unknown"
        continue
      if source.strip().casefold() in {"task", "task instruction", "task instructions", "instruction", "instructions"}:
        if not instruction_written:
          await self.session.write_file(instruction_path, self.session.instruction)
          instruction_written = True
        path = instruction_path
      else:
        path = self.path(source)
      items.append({"id": key, **entry, "source": path})
    if not items:
      return ""
    asked = "/tmp/ple_work/check.json"
    trusted = {}
    if self.intake:
      trusted = {self.path(d["path"]): {f: d.get(f) for f in ("source_sha256", "text_sha256", "cut")}
                 for d in self.intake.docs if d.get("source_sha256") and d.get("text_sha256")}
    try:
      await self.session.write_file(asked, json.dumps(items))
      checker_path = "/tmp/ple_work/source_checker.py"
      await self.session.write_file(checker_path, 'CHECK_SCRIPT = ' + repr(SOURCE_CHECK) + '\nTRUSTED = ' + repr(trusted) + '\n' + SOURCE_WRAPPER)
      result = await self.session.exec(
          f"cd /tmp && python3 {checker_path} {asked}"
          f" {shlex.quote(self.root())} {'1' if SOURCE_PAGES else '0'}"
          f" {shlex.quote(TEXT_DIR)} {'1' if SOURCE_AUTHORITY else '0'} {'1' if SOURCE_TYPED else '0'}",
          120,
      )
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError("source check did not complete")
      data = json.loads(result["output"].strip().splitlines()[-1])
      if not isinstance(data, dict) or not isinstance(data.get("problems"), list):
        raise ValueError("invalid source check result")
    except (taskbridge.TaskError, ValueError, IndexError, KeyError) as exc:
      await self.session.log(f"source check failed ({type(exc).__name__})")
      for item in items:
        self.ledger[item["id"]]["source_check"] = "unknown"
      return "\nUNKNOWN: source checking failed; these requirements remain unverified. Do not mark them met without checking the original source and the deliverable."
    if data.get("errors"):
      await self.session.log(f"source check could not read {len(data['errors'])} source(s)")
    found = data.get("problems", [])
    by_id = {str(key): str(problem) for key, problem in found}
    for item in items:
      entry = self.ledger[item["id"]]
      problem = by_id.get(item["id"], "")
      read_error = any(str(error).startswith(item["source"].rsplit("/", 1)[-1] + ":") for error in data.get("errors", []))
      entry["source_check"] = "unknown" if problem.startswith("UNKNOWN:") or read_error else "failed" if problem else "located"
      digest = data.get("source_hashes", {}).get(item["id"])
      if digest:
        previous = entry.get("source_sha256")
        if previous and previous != digest and entry.get("status", "").lower() == "met":
          entry["status"] = "open"
          entry["evidence"] = ""
          found.append([item["id"], "source bytes changed; recheck its interpretation and deliverable evidence before marking met"])
        entry["source_sha256"] = digest
    if not found:
      return ""
    return "\nCheck these against the source and correct them:\n" + "\n".join(
        f"{key}: {problem}" for key, problem in found[:30]
    )

  def ledger_note(self) -> str:
    """Returns the requirement list as lines, to follow the notes."""
    if not self.ledger:
      return ""
    lines = [
        " | ".join(
            [k]
            + [
                v.get(f, "")[:160]
                for f in ("status", "kind", "source", "clause", "requirement", "value", "source_check", "evidence")
            ]
        )
        for k, v in self.ledger.items()
    ]
    room = min(LEDGER_NOTE_CHARS, self.compact_at())
    return (
        f"\n\nRequirements recorded so far (all of them are in {LEDGER_PATH}):\n"
        + clip("\n".join(lines), room)
    )

  async def changed_since_ledger(self) -> list[str]:
    """Returns the workspace files written after the requirement list was last saved."""
    try:
      result = await self.session.exec(
          f"[ -f {LEDGER_PATH} ] && find {shlex.quote(self.root())} -type f -newer {LEDGER_PATH}"
          " -not -path '*/input/*' -not -path '*/.git/*' 2>/dev/null | head -20",
          self.gate_timeout(60),
      )
    except taskbridge.TaskError:
      return []
    root = self.root().rstrip("/") + "/"
    return [p[len(root):] if p.startswith(root) else p for p in result.get("output", "").splitlines() if p]

  def open_requirements(self) -> list[str]:
    """Returns the ids of requirements not yet marked met or not applicable."""
    return [
        k
        for k, v in self.ledger.items()
        if v.get("status", "").lower() not in ("met", "n/a", "na")
        # A task ask still needs a checked disposition, including when it is
        # conditional. Mark it met with evidence explaining the disposition;
        # n/a cannot silently delete a seeded ask from the completion contract.
        or (k.startswith("T") and v.get("kind") == "task" and v.get("status", "").lower() in ("n/a", "na"))
        or (
            LEDGER_EVIDENCE
            and v.get("status", "").lower() == "met"
            and (not v.get("evidence") or not v.get("source")
                 or v.get("source_check") in {"unknown", "failed"}
                 or v.get("evidence_check") in {"unknown", "stale", "missing"}
                 or (v.get("evidence_check") == "model_assertion" and bool(self.required_outputs())))
        )
        or (LEDGER_EVIDENCE and v.get("status", "").lower() in ("n/a", "na") and not v.get("evidence"))
    ]
