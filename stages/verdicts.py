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

"""The list of limits that a check has to settle, cut into slices, and the table of verdicts that comes back.

A checker that is asked to look at everything looks at what it meets first, and its report does
not say what it left out. So code makes the list: the rules of the task's own text, the rows of
the register that limit or forbid something, and the limits that only the worker's checker knows.
Each check gets a slice of it and fills in a table, with a line for each bound. Code reads what is
missing there, what its own numbers contradict, and what goes back to the worker.

Nothing here calls a model or the task container.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
from typing import Any

import checks
from config import LIMITS_AGREE, ROOM_PCT

# numbers, clause numbers, units and document names are read as the scripts in the task container read them
_shared: dict[str, Any] = {"re": re, "os": os}
exec(checks.NUMBERS + checks.UNITS_CONV + checks.CLAUSES + checks.DOC_NAMES + checks.WORDED, _shared)  # noqa: S102 - constants of this repository
values_in, as_value, plain, _unit_pair, _DELTA_TEMP = (
    _shared["values_in"], _shared["as_value"], _shared["plain"], _shared["_unit_pair"], _shared["_DELTA_TEMP"])
clause_words, same_clause, stands_for = _shared["clause_words"], _shared["same_clause"], _shared["stands_for"]
worded_rule, all_names, cites = (_shared[n] for n in ("worded_rule", "all_names", "cites"))

# words that set a bound (beside a figure), and words that forbid or restrict (with or without one)
BOUNDS = re.compile(
    r"\b(?:min(?:imum)?|max(?:imum)?|at least|at most|(?:not|nor|no) (?:to )?(?:be )?(?:exceed\w*|less|more|greater|fewer|closer|nearer|under|over|longer|larger|higher)"
    r"|(?:less|greater|more|fewer|closer) than|exceeds?|within|clear(?:ance|ances)?|cover|limit(?:s|ed)?|allowable|capacity|setback|separation"
    r"|spacing|safety factor|radius|(?<!-)up to|beyond|tolerance)\b|[<>]=?\s*\d|[\u2264\u2265]", re.I)
FORBIDS = re.compile(
    r"\b(?:shall|must|may|do|does|is|are|to) not\b|\bnot (?:be )?(?:permitted|allowed|authori[sz]ed|acceptable|combined|superimposed|applied|carried"
    r"|placed|used?|steeper|inside|over|under|within|where)\b|\bno(?!\.)\b|\b(?:never|only|cannot|prohibited|forbidden|excluded|without)\b", re.I)
DEMANDS = re.compile(r"\b(?:shall|must|required?|every)\b", re.I)  # beside a figure, these set one as well
# a size that a rule sets by a method, with no figure of its own: "in the same ratio", "sized by the rating", "per NFPA 70 Table 9"
METHOD = re.compile(
    r"\b(?:in (?:the )?(?:same |direct |inverse )?(?:[\w-]+ ){0,2}(?:proportion|ratio)|proportional(?:ly)?"
    r"|(?:siz|select|rat|dimension)(?:ed|e) (?:[\w-]+ ){0,3}?(?:per|by|from|on|for|in accordance with|according to)"
    r"|(?:per|by|from|in accordance with|according to) (?:[\w.&-]+ ){0,4}?(?:table|chart|formula|equation))\b", re.I)
# what is about money or working time says nothing of what is built
MONEY = re.compile(
    r"\$|\b(?:usd|dollars?|costs?|pric(?:e|es|ed|ing)|mark-?ups?|profit|surety|bond (?:rates?|premium)|escalation|overhead (?:rate|percent)|wages?|labou?r|fringe"
    r"|tax(?:es)?|mobili[sz]ation|surcharges?|man-?hours?|rental|invoices?|subcontract\w*|payroll)\b", re.I)
PRICES = re.compile(r"\b(?:wages?|cost estimat\w*|fuel prices?|price lists?|pricing|rate schedule)\b", re.I)  # titles of papers on nothing else
# what a line of the worker's checker says of the papers themselves is the file check's business
PAPERS = re.compile(r"\b(?:files?|sheets?|columns?|headers?|rows?|register|workbook|formulas?|zip|reports?|template)\b", re.I)
FILE = re.compile(r"\.(?:pdf|docx?|xls[xm]?|csv|dxf|dwg|ifc|txt|md)\b", re.I)
ITEMS = re.compile(r"\b[A-Z]{1,4}-?[A-Z]?\d{1,3}\b")  # what the task calls its parts: MB-1, C05, USS-A1
SHOWN = 900  # characters of a clause that stand on the list
# the harness's own limit, for every task: a delivery is read by programs that open one of its parts
AGREE = {"source": "the harness", "words": "Where two parts of the delivery describe one thing, they agree point for point", "figures": "", "worth": 10.0,
         "clause": "Each pair of parts that describe one thing gets a line, with the number of differences as its value and = 0 as its bound: " + LIMITS_AGREE}


def flat(text: Any) -> str:
  return " ".join(str(text or "").split())


def word_set(text: str) -> set[str]:
  return {w[:6] for w in re.findall(r"[a-z]{4,}", text.lower())}


def _papers(cell: str, listed: dict[str, list[dict[str, Any]]]) -> list[str]:
  """The documents of the clause list that a register's document cell means."""
  low = cell.lower()
  named = [doc for doc in listed if os.path.basename(doc).lower() in low]
  return named or [doc for doc in listed if stands_for(cell, os.path.basename(doc))]


def clause_text(cell: str, clause: str, listed: dict[str, list[dict[str, Any]]], figures: set[float]) -> tuple[str, str]:
  """The clause a register row cites, in the document's own words, and why it was listed; "" when the clause list lacks it."""
  wanted, best, why = clause_words(clause), ("", (-1, 0, 0)), ""
  for doc in _papers(cell, listed):
    for row in listed[doc]:
      own = clause_words(row["clause"])
      if not (wanted and own and same_clause(wanted, own)) and flat(row["clause"]).lower() != flat(clause).lower():
        continue
      text = flat(row["text"])
      rank = (len(figures & values_in(text)), set(own) == set(wanted), len(text))
      if rank > best[1]:
        best, why = (text, rank), str(row.get("why") or "")
  return best[0], why


def excerpt(text: str, figures: set[float], room: int = SHOWN) -> str:
  """A clause cut to `room` characters: its beginning and the parts around the row's figures."""
  if len(text) <= room:
    return text
  spans = [(0, 220)]
  for m in re.finditer(r"\d+(?:[.,]\d+)*", text):
    if as_value(plain(m[0])) in figures:
      spans.append((max(0, m.start() - 160), min(len(text), m.end() + 160)))
  kept: list[list[int]] = []
  for a, b in sorted(spans):
    if kept and a <= kept[-1][1] + 20:
      kept[-1][1] = max(kept[-1][1], b)
    elif sum(y - x for x, y in kept) + b - a <= room:
      kept.append([a, b])
  return " ... ".join(text[a:b].strip() for a, b in kept)[:room + 60] + " ..."


def binds(own: str, clause: str, figures: set[float]) -> bool:
  """Whether a requirement limits, forbids or arranges something, rather than handing over an input.

  A row's own words decide, or the clause's sentence that holds the row's figure: a register
  may say no more than "2 gages". A size may also be set by a method: a list without the rule "increase
  the grounding conductor in the same ratio" let the one conductor pass that was not increased.
  """
  if FORBIDS.search(own) or worded_rule(own) or METHOD.search(own) or figures and (BOUNDS.search(own) or DEMANDS.search(own)):
    return True
  return any(figures & values_in(s) and (BOUNDS.search(s) or FORBIDS.search(s) or DEMANDS.search(s)) for s in re.split(r"(?<=[.;])\s+", clause))


def limit_list(report: dict[str, Any], clauses: list[dict[str, Any]], instruction: str = "") -> list[dict[str, Any]]:
  """The limits to settle, most telling first: {source, words, figures, clause}.

  `report` is the limits report (stages/limits.py), `clauses` the harness's list of the documents'
  clauses. What is about money is left out: what is built comes first, and a price limits nothing.
  After the rules of the task come the bounds, the prohibitions and the rules on arrangement of the
  project's own papers and of the clauses that these cite, first those that name a part of the task, then
  those that speak of what the task speaks of: the delivery shows these, and hardly the strength of its concrete.
  """
  listed: dict[str, list[dict[str, Any]]] = {}
  for row in clauses:
    if isinstance(row, dict) and row.get("doc") and row.get("clause"):
      listed.setdefault(row["doc"], []).append(row)
  found = []
  for rule in report.get("task_rules", []):
    is_money = bool(MONEY.search(rule))
    has_bound = bool(values_in(rule) - {0.0} and (BOUNDS.search(rule) or FORBIDS.search(rule)))
    if not is_money:
      found.append({"source": "the task", "words": flat(rule), "figures": "", "clause": "", "worth": 9.0})
    elif has_bound:
      found.append({"source": "the task", "words": flat(rule), "figures": "", "clause": "", "worth": 5.0})
  tasked, held, asked, parts = [word_set(f["words"]) for f in found], [], word_set(instruction), set(ITEMS.findall(instruction))
  for doc, clause, words, value in report.get("register", []):
    own, figures = flat(f"{words} {value}"), values_in(value) - {0.0}
    text, why = clause_text(doc, clause, listed, figures)
    if not why and FILE.search(doc) and not _papers(doc, listed):
      why = "project"  # a file of the task without numbered clauses, such as a log of questions and answers
    held.append((doc, clause_words(clause)))
    if not PRICES.search(doc) and binds(own, text, figures):
      if about_money(own, text):
        # Cost and labor bounds rank below physical/safety limits so they never crowd them out,
        # while still getting checked on cost- or resource-focused tasks.
        worth = 0.5
      else:
        said, forbids = word_set(own), bool(FORBIDS.search(own) or worded_rule(own))
        limits = bool(figures and BOUNDS.search(own) or METHOD.search(own))
        worth = (2 * (limits or forbids) + (limits and forbids) / 2 + (why in ("project", "cited")) + len(said & asked) / max(1, len(said))
                 + bool(parts & set(ITEMS.findall(own))) / 2)
      found.append({"source": flat(f"{doc}, {clause}"), "words": flat(words), "figures": flat(value), "clause": excerpt(text, figures), "worth": worth})
  every = all_names(r[0] for r in report.get("register", []))
  for line in (report.get("limits_summary") or {}).values():
    source, words = re.sub(r"(?i)^(?:the )?task(?:\.md)?$", "the task", flat(line.get("source"))), flat(line.get("limit"))
    said = word_set(words)
    if (PAPERS.search(words) or not line.get("tested") or not (BOUNDS.search(words) or FORBIDS.search(words))
        or any(cites(source, doc, own, every) for doc, own in held)):
      continue
    if any(2 * len(said & t) >= len(said) for t in tasked):
      continue  # a rule of the task that is on the list already
    found.append({"source": source or "the task", "words": words, "figures": "", "clause": "", "worth": 0.5 if MONEY.search(words) else 3.0})
  if found:
    found.append(dict(AGREE))
  once: list[dict[str, Any]] = []
  for item in sorted(found, key=lambda f: (-f["worth"], -len(f["words"]))):
    item["values"] = values_in(item["figures"]) - {0.0}
    same = [o for o in once if item["source"].lower() == o["source"].lower() and (item["words"] == o["words"] or item["source"] != "the task")]
    twin = next((o for o in same if item["words"] == o["words"] and o["values"] <= item["values"]), None)
    if twin:  # one row, read from the register as "125" and from the list of requirements as "125 percent"
      twin.update(figures=item["figures"] or twin["figures"], values=item["values"])
    elif not any(item["source"] == "the task" or item["values"] <= o["values"] for o in same):
      once.append(item)  # else a row on the same clause that adds no figure
  return once


def about_money(own: str, clause: str) -> bool:
  """Whether a requirement is mainly about prices, labor or working time rather than physical limits."""
  return bool(MONEY.search(own)) or len({m[0].lower().rstrip("s") for m in MONEY.finditer(clause)}) > 3


def _place(item: dict[str, Any]) -> tuple[Any, ...]:
  """Sorts the harness's own limit and the rules of the task first, then document by document, in the order of the clauses."""
  return item["source"] != "the harness", item["source"] != "the task", re.sub(r"\d+", lambda m: m[0].zfill(5), item["source"].lower())


def cut(items: list[dict[str, Any]], most: int, size: int) -> list[list[dict[str, Any]]]:
  """The list in at most `most` slices of about `size`, neighbours together, each limit with its number.

  What does not fit into `most` slices a third longer than `size` is left out, the last first.
  """
  room = most * math.ceil(size * 4 / 3)
  kept = sorted(items[:room], key=_place)
  for n, item in enumerate(kept, 1):
    item["id"] = f"L{n:02d}"
  count = min(most, max(1, math.ceil(len(kept) / size))) if kept else 0
  sizes = [len(kept) // count + (i < len(kept) % count) for i in range(count)]
  return [kept[sum(sizes[:i]):sum(sizes[:i + 1])] for i in range(count)]


def as_text(items: list[dict[str, Any]]) -> str:
  """A slice as the checker reads it."""
  return "\n".join(
      f"{i['id']} | {i['source']} | {i['words']}" + (f" | {i['figures']}" if i["figures"] else "")
      + (f"\n    clause: {i['clause']}" if i["clause"] else "") for i in items)


# ---------------------------------------------------------------- the table that comes back
COLUMNS = ("limit", "item", "from", "value", "bound", "stated", "verdict", "why")
VERDICTS = ("MEETS", "TIGHT", "BREAKS", "DIFFERS", "NONE", "OPEN")
SAID_AS = {"MEET": "MEETS", "MET": "MEETS", "PASS": "MEETS", "PASSES": "MEETS", "OK": "MEETS", "COMPLIES": "MEETS", "HOLDS": "MEETS",
           "BREAK": "BREAKS", "BROKEN": "BREAKS", "FAIL": "BREAKS", "FAILS": "BREAKS", "FAILED": "BREAKS", "VIOLATES": "BREAKS", "WRONG": "BREAKS",
           "DIFFER": "DIFFERS", "N/A": "NONE", "NA": "NONE", "NOT": "NONE", "UNKNOWN": "OPEN", "UNCLEAR": "OPEN"}
CLOSE = ROOM_PCT / 100  # less room than this share of the bound is tight
_NUMBER = r"(?:(?:\d+[ -])?\d+/\d+|\d+(?:\.\d+)?)\s*[a-z%]*(?:/[a-z\d.]+)*"
# figures that set no bound themselves: "0.006 units/m x 2", "36 x 24 in", and "h / 400", whose value the checker works out
WORKED_OUT = re.compile(rf"(?<![\w.]){_NUMBER}(?:\s*(?:[x\u00d7*]|times)\s*(?:{_NUMBER}|(?=[(a-z])))+|\b[a-z]\s*/\s*\d+\b", re.I)
# numbers that name a place in a document, "listed in 1.4" or "see SEC 5.1", or a standard, "STD 3-701-01"
REFERS = re.compile(
    r"\b(?:in|of|see|per|clause|section|sec\.?|table|note|rfp)\s+(?:(?-i:[A-Z][A-Z0-9-]{1,11})\s+){0,2}\d+(?:\.\d+)+"
    r"(?![\d%]|\s*(?:%|percent|ft|feet|in|inch\w*|[kcm]?m|kips?|k|lbs?|[pk]s[fi]|plf|k?N|[kMG]?Pa|h|min|s|days?)\b)"
    r"|\b[A-Z]{2,6}[ -]?\d+(?:-\d+)+\b", re.I)
SPACED = re.compile(r"\bspac(?:ed|ings?)\b|\bon cent(?:er|re)|\bo\.?c\b|\bapart\b|\bintervals?\b|\bbraces?\b|\bsupport(?:s|ed)\b", re.I)
LENGTHS = {"ft", "in", "m", "mm", "cm"}
FEET_INCHES = re.compile(r"(\d+)\s*(?:ft|feet|foot|')\s*-?\s*(\d+(?:\.\d+)?)\s*(?:in(?:ch(?:es)?)?\b|\")")  # 8 ft 6 in is one length
CASE = re.compile(r"\b(?:where|when|if|then|unless|needs?|requires?)\b", re.I)  # "a guy where > 5 deg" is the case of a rule, not a bound
# "< 5 m" is broken by 5 m itself; "<= 5 m" and "not more than 5 m" are not
STRICT = re.compile(r"(?<![<>=-])[<>](?![=>])|(?<!not )(?<!no )\b(?:less|fewer|more|greater) than\b", re.I)
# sizes whose number falls as the thing gets thicker, "8 AWG" or "22 gage", and "#8", which is a wire or a bar: they do not compare as numbers
GAUGE = re.compile(r"\d\s*-?\s*(?:awg|ga(?:u?ge)?)\b|#\s*\d|\bawg\s*#?\s*\d", re.I)
UNITS = {"feet": "ft", "foot": "ft", "'": "ft", "inches": "in", "inch": "in", '"': "in", "degrees": "deg", "degree": "deg", "\u00b0": "deg",
         "percent": "%", "pct": "%", "pounds": "lb", "lbs": "lb", "metres": "m", "meters": "m", "metre": "m", "meter": "m",
         "amps": "a", "amperes": "a", "kips": "kip", "millimetres": "mm", "millimeters": "mm"}


def _limit_ids(cell: str) -> list[str]:
  return [f"L{int(n):02d}" for n in re.findall(r"(?<![A-Za-z0-9])L[\s-]?0*(\d{1,3})(?!\d)", cell)]


def _cells(line: str) -> list[str]:
  """The cells of a line that is separated by tabs, or by bars, commas or wide gaps as models write a table too."""
  gaps = re.split(r" {2,}", line.strip())
  if "\t" in line:
    parts = line.split("\t")
  elif "|" in line:
    parts = line.strip().strip("|").split("|")
  elif len(gaps) >= len(COLUMNS) - 2:
    parts = gaps
  else:
    parts = next(csv.reader([line]), [])
  return [flat(c).strip("*`").replace('""', '"') for c in parts]


def _as_json(line: str) -> dict[str, str]:
  """A line that is a JSON object with the columns as its keys; else {}."""
  try:
    found = json.loads(line.strip().rstrip(",")) if line.strip().startswith("{") else None
  except ValueError:
    found = None
  return {str(k).lower(): flat(v) for k, v in found.items()} if isinstance(found, dict) else {}


def read_table(text: str) -> list[dict[str, str]]:
  """The lines of a verdict table; what is no line of one is passed over."""
  rows, order = [], list(COLUMNS)
  for line in text.splitlines():
    named = _as_json(line)
    cells = _cells(line)
    low = [c.lower() for c in cells]
    if "limit" in low and "verdict" in low:
      order = low
      continue
    if len(cells) > len(order):  # a bar inside the reason
      cells[len(order) - 1:] = [" | ".join(cells[len(order) - 1:])]
    row = {**dict.fromkeys(COLUMNS, ""), **(named or dict(zip(order, cells)))}
    word = re.match(r"[A-Z/]+", row["verdict"].upper())
    row["verdict"] = SAID_AS.get(word[0], word[0]) if word else ""
    if row["verdict"] in VERDICTS:
      rows += [{**row, "limit": name} for name in _limit_ids(row["limit"])]
  return rows


def merged(*tables: list[dict[str, str]]) -> list[dict[str, str]]:
  """Several tables as one; a later line on the same thing takes the place of the earlier one."""
  held: dict[tuple[str, ...], dict[str, str]] = {}
  for row in (r for table in tables for r in table):
    held[tuple(row[c].lower() for c in ("limit", "item", "from", "bound"))] = row
  return list(held.values())


def item_states(items: list[dict[str, Any]], rows: list[dict[str, str]]) -> dict[str, str]:
  """What the check established on each limit: failed, unverified, partial, not_applicable or passed.

  Only "passed" and "not_applicable" are settled. A limit without a line is unverified, never passed.
  """
  states = {}
  for item in items:
    mine = [r for r in rows if r["limit"] == item["id"]]
    words = {r["verdict"] for r in mine}
    if any(_kind(r) == "WRONG" for r in mine):
      states[item["id"]] = "failed"
    elif not mine:
      states[item["id"]] = "unverified"
    elif words == {"NONE"}:
      states[item["id"]] = "not_applicable"
    elif "OPEN" in words:
      states[item["id"]] = "partial" if words - {"OPEN"} else "unverified"
    else:
      states[item["id"]] = "passed"
  return states


def quantity(cell: str) -> tuple[str, float, str] | None:
  """(sign, number, unit) of a cell that states one number: "<= 400 ft" is ("<=", 400.0, "ft"); else None, as for a gauge."""
  text = FEET_INCHES.sub(lambda m: f"{int(m[1]) + float(m[2]) / 12:.6g} ft", plain(cell.replace("\u2212", "-"))).strip()
  found = re.findall(r"(?<![\w.])-?(?:\d+(?:\.\d+)?|\.\d+)(?![\d.]*\d)", text)
  if len(found) != 1 or GAUGE.search(text) or re.search(r"\d\s*[/:x^]\s*\d|\de[-+]?\d", text, re.I):
    return None
  before, _, after = text.partition(found[0])
  unit = re.match(r"\s*(?!m(?:in|ax)imum)(deg\s?[cfk]|[a-z%\u00b0'\"]+[23\u00b2\u00b3]?(?:/[a-z0-9]+)?)", after.lower())  # 90 min is a time, 36 in min a bound
  low = f" {before} {after[unit.end():] if unit else after} ".lower()
  if re.search(r"<|\u2264|\bmax|at most|(?:not|no) (?:more|exceed|over|greater|longer|above)|up to|within|(?<!not )(?<!no )\b(?:less|fewer) than\b", low):
    sign = "<="
  elif re.search(r">|\u2265|\bmin(?:imum)?\b|at least|(?:not|no) (?:less|under|closer|below|fewer|shorter)|(?<!not )(?<!no )\b(?:more|greater) than\b", low):
    sign = ">="
  else:
    sign = "=" if "=" in before or "exactly" in low else ""
  name = (unit[1].replace("\u00b2", "2").replace("\u00b3", "3") if unit else "")
  if unit:  # mW and MW, mPa and MPa: only the case of the letters tells them apart
    cased = after[unit.start(1):unit.end(1)].replace("\u00b2", "2").replace("\u00b3", "3")
    if cased in _shared["_CASED"]:
      return sign, float(found[0]), cased
  name = re.sub(r"^deg\s+([cfk])$", r"deg\1", name)
  return sign, float(found[0]), UNITS.get(name, name)


def room(row: dict[str, str]) -> float | None:
  """The share of the bound that a line's own numbers leave free, below 0 where they break it; None where they do not compare."""
  value, bound = quantity(row["value"]), quantity(row["bound"])
  if not value or not bound or not bound[0] or CASE.search(row["bound"]):
    return None
  is_delta = bool(_DELTA_TEMP.search(f"{row.get('bound', '')} {row.get('why', '')} {row.get('item', '')}"))
  pair = _unit_pair(value[1], value[2], bound[1], bound[2], temp_delta=is_delta)
  if pair is None:
    return None
  v_num, b_num = pair
  if b_num:
    over = (v_num - b_num) / abs(b_num)
  else:  # a bound of nothing has no share to measure by: any difference is the whole of it
    over = float((v_num > 0) - (v_num < 0))
  count = not value[2] and not bound[2] and v_num == int(v_num) and b_num == int(b_num)  # pieces are not rounded
  if abs(over) < 1e-3 and not count:
    return -1e-9 if STRICT.search(row["bound"]) and v_num == b_num else 0.0  # the bound itself, as far as a rounded value tells
  if not over:
    return -1e-9 if STRICT.search(row["bound"]) else 0.0
  return -over if bound[0] == "<=" else over if bound[0] == ">=" else -abs(over)


def still_open(items: list[dict[str, Any]], rows: list[dict[str, str]], again: bool = False) -> list[str]:
  """What a table lacks: a limit without a line, a figure of it that no line names, a verdict that its numbers contradict.

  Two things are asked for once more, and not `again`: a limit left OPEN, and a spacing that stands
  exactly on its bound. That one mostly comes from a count, which may or may not need a piece at
  both ends, and only the easier reading was worked out. A rule of the documents on the count
  comes first: a stricter one than the project asks for makes a quantity wrong.
  """
  points, on_it = [], []
  for item in items:
    mine = [r for r in rows if r["limit"] == item["id"]]
    if not mine:
      points.append(f"{item['id']}: it has no line.")
      continue
    if any(r["verdict"] == "NONE" and not values_in(r["bound"]) for r in mine):
      continue  # the delivery holds nothing that the limit applies to
    if any(r["verdict"] == "OPEN" for r in mine):
      if not again:
        points.append(f"{item['id']}: it is still OPEN. Settle it if the documents and the delivery allow it.")
      continue
    named = set().union(*(values_in(" ".join(r[c] for c in COLUMNS if c not in ("limit", "verdict"))) for r in mine))
    asked = [(flat(part), values_in(part) - {0.0, 1.0}) for part in re.split(r"\s*;\s*|,\s+", REFERS.sub(" ", WORKED_OUT.sub(" ", item["figures"])))]
    lacking = [part for part, values in asked if values and not values & named]
    if lacking:
      points.append(f"{item['id']}: no line on {', '.join(lacking[:8])}.")
    for r in mine:
      free = room(r)
      if free is not None and (free < 0 and r["verdict"] == "MEETS" or free > 0 and r["verdict"] == "BREAKS"):
        points.append(f"{item['id']}, {r['item'][:80]}: {r['value']} against {r['bound']} is not {r['verdict']}.")
      elif free == 0 and r["verdict"] == "MEETS" and _is_spacing(item, r):
        on_it.append(f"{item['id']} ({r['item'][:60]}, {r['value']})")
      elif r["verdict"] not in ("NONE", "OPEN") and not r["value"].strip("-\u2013 "):
        points.append(f"{item['id']}, {r['item'][:80]}: no measured value.")
  if on_it and not again:
    points.append(f"Exactly on the largest spacing allowed: {'; '.join(on_it[:8])}. Where that is a length divided by a count, search the documents"
                  " for a rule on how these pieces are counted (a take-off or quantity rule, a detail) and go by it: MEETS, with its words in why."
                  " Where there is none, work out the count with a piece at both ends as well, and the widest gap between two pieces: TIGHT if only"
                  " the easier reading holds.")
  return points


def _is_spacing(item: dict[str, Any], row: dict[str, str]) -> bool:
  """Whether a line is on the largest distance between two pieces: a count follows from it, and may be read two ways."""
  bound = quantity(row["bound"])
  if not bound or bound[0] != "<=" or bound[2] not in LENGTHS:
    return False
  said = [s for s in re.split(r"(?<=[.;])\s+", item["clause"]) if bound[1] in values_in(s)]
  return any(SPACED.search(text) for text in (row["item"], item["words"], *said))


def _cited(source: str) -> str:
  """A source in short: without the file name that follows the title in brackets, and never without its clause."""
  title, comma, clause = source.rpartition(", ")
  title = re.sub(r"\s*\[[^\]]*\]\s*$", "", title) or title
  return title[:90] + comma + clause[:60]


def _names(item: str) -> Any:
  """The marks that an item goes by, "P3" and "A07-2" in "connect A07-2 to P3"; without one, its words."""
  return frozenset(w for w in re.findall(r"(?<![\w.])[A-Za-z][\w-]*", item) if re.search(r"\d", w)) or item


def _line(row: dict[str, str], why: bool = False) -> str:
  own = row["stated"].strip("-\u2013 ")
  return ((row["item"] or "the delivery")[:160] + (f" (from {row['from'][:90]})" if row["from"].strip("-\u2013 ") else "") + f": {row['value']}"
          + (f", limit {row['bound']}" if row["bound"].strip("-\u2013 ") and not why else "") + (f", stated as {own}" if own else "")
          + (f" ({row['why'][:160]})" if why and row["why"] else ""))


def _kind(row: dict[str, str]) -> str:
  """What a line asks of the worker: WRONG, TIGHT, DIFFERS, or "" where there is nothing to settle."""
  free = room(row)
  if row["verdict"] == "BREAKS" or row["verdict"] == "MEETS" and free is not None and free < 0:
    return "WRONG"
  if row["verdict"] == "TIGHT":
    return "TIGHT"
  return "DIFFERS" if row["verdict"] == "DIFFERS" else ""


def findings(items: list[dict[str, Any]], rows: list[dict[str, str]], table: str = "", before: list[dict[str, str]] | None = None) -> list[str]:
  """What the worker has to settle, one point for each limit and kind: broken, then tight, then what the delivery reports otherwise.

  The numbers of a line stand above its word: a bound that is passed is no MEETS, and a value just
  inside it is tight. A value that lies on its bound stays out, as a standard size does. Where two
  documents ask for the same and the same items fall short by the same, one point names both. Where the
  items of a point have different reasons, each stands with its own: they ask for different repairs. Two
  parts that do not agree are a fault of its own each time, so these lines all stand.
  What is cut can be read in the file `table`.

  With `before`, the table of the first look, this is the look after the rework: what is broken stands,
  marked where nothing changed, and the rest only where that item was not named under that limit then.
  The worker has settled it otherwise, and has its reasons in the delivery.
  """
  named = {(r["limit"], _names(r["item"])) for r in before or [] if _kind(r)}
  broken = {(r["limit"], _names(r["item"]), r["value"], r["bound"]) for r in before or [] if _kind(r) == "WRONG"}
  points: dict[str, dict[tuple[Any, ...], dict[str, Any]]] = {"WRONG": {}, "TIGHT": {}, "DIFFERS": {}}
  for item in items:
    sorted_in: dict[str, list[dict[str, str]]] = {"WRONG": [], "TIGHT": [], "DIFFERS": []}
    for r in (r for r in rows if r["limit"] == item["id"]):
      kind = _kind(r)
      if kind == "WRONG" or kind and (r["limit"], _names(r["item"])) not in named:
        sorted_in[kind].append(r)
    for kind, lines in sorted_in.items():
      if lines:
        same = tuple((_names(r["item"]), r["value"], r["stated"] if kind == "DIFFERS" else r["bound"]) for r in lines)
        points[kind].setdefault(same, {"words": item["words"] or item["figures"], "sources": [], "lines": lines})["sources"].append(item["source"])
  told = []
  for kind, held in points.items():
    for p in held.values():
      lines, apart = p["lines"], p["sources"] == [AGREE["source"]]
      reasons = list(dict.fromkeys(r["why"] for r in lines if r["why"]))
      each = not apart and len(reasons) > 1
      most, size = (12, 2400) if apart else (6, 2400 if each else 800)
      more = f"; and {len(lines) - most} more" + (f" in {table}" if table else "") if len(lines) > most else ""
      reason = "" if apart or each else "".join(reasons)
      same = kind == "WRONG" and all((r["limit"], _names(r["item"]), r["value"], r["bound"]) in broken for r in lines)
      text = "; ".join(_line(r, apart) + (f" (WHY: {r['why'][:300]})" if each and r["why"] else "") for r in lines[:most])
      text = text if len(text) <= size else text[:size] + " ... (cut)"
      told.append(f"{kind}{', as before' if same else ''}: {p['words'][:200]} [{'; '.join(map(_cited, p['sources'][:3]))}]. "
                  + text + more + "." + (f" WHY: {reason[:400]}" if reason else ""))
  return told
