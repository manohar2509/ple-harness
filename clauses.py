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

"""Lists the numbered clauses of a task's documents that set a requirement.

A register of requirements is scored on what it leaves out, and a worker that reads by
searching never sees the clause it did not search for. So code reads every text copy and
lists the clauses: those of the project's own documents, those of the long standards that
the project's documents cite by number, and the clauses of a long standard that are
closest to the task's words. The worker gets the list before it starts, and at the finish
the register is compared with it (checks.py).
"""

from __future__ import annotations

import json
import re
import shlex

from config import CLAUSE_CHARS
from intake import OLD_NAME

JSON_PATH = "/tmp/ple_work/clauses.json"
LIST_PATH = "/tmp/ple_work/clauses.tsv"
MORE_PATH = "/tmp/ple_work/clauses_more.tsv"

# an instruction that asks for a list of requirements, whatever it calls it
WANTS_REGISTER = re.compile(
    r"\b(?:requirements?|constraints?|compliance|code|criteria|regulatory)[- _]?(?:register|matrix|matrices)\b"
    r"|\b(?:requirements?|constraints?|compliance|regulatory)[- _]?(?:checklist|tracker|schedule|list)\b"
    r"|\b(?:verification|code[- _]review)[- _]checklist\b"
    r"|\bbasis_of_design\b"
    r"|\bcompliance[- _]table\b"
    r"|(?:(?:deliver|submit|provide|produce|file|create|build|write|include|prepare|output|compile|generate|maintain|attach|return)\b[^.\n]{0,40}"
    r"|[`*_]|^[ \t]*(?:\d+[.)]|[-*|#])\s*`?)\b(?:(?:code|criteria)[- _]?(?:table|log|list|schedule)|compliance[- _]log)\b"
    r"|\b(?:(?:code|criteria)[- _]?(?:table|log|list|schedule)|compliance[- _]log)\.\w{2,5}\b"
    r"|\bregister\b(?:\.\w{2,5}\b)?[^.\n]{0,80}\b(?:requirements?|constraints?|clauses?|criteria|limits?)\b"
    r"|\b(?:requirements?|constraints?|clauses?|criteria)\b[^.\n]{0,80}\bregister\b"
    r"|\btraceab\w+ matrix\b|`Register`", re.I | re.M)


def applies(instruction: str) -> bool:
  """Whether the task asks for a register of the requirements it applies."""
  from core.util import named_outputs  # here: this module also runs without the harness
  return bool(WANTS_REGISTER.search(instruction or "")) or any(
      re.search(r"(^|/)criteria\.(?:csv|xlsx)$", p, re.I) for p in named_outputs(instruction or ""))


# Runs in the task container with the standard library only. argv: the folder of text copies,
# the JSON and the two text files to write, the documents to leave out (JSON), the task's text,
# the characters of a clause to keep in each of the two files.
SCRIPT = r'''
import collections, html, json, math, os, re, sys

text_dir, json_path, list_path, more_path, left_out, instruction = sys.argv[1:7]
left_out = set(json.loads(left_out))
# characters kept of a clause: in the first list, in the second
SHOWN, SHOWN_MORE = (int(n) for n in (sys.argv[7] if len(sys.argv) > 7 else "220,220").split(","))
LONG = 60000    # characters: longer reference documents hold few clauses that matter
MAX_OWN = 150000  # above this, treat as reference material even without standard keywords
REF_STD = re.compile(
    r"(?:^|[/._ -])(?:ufc|ufgs|cfr|ecfr|asce|nfpa|ibc|imc|ipc|ashrae|ieee|faa|ansi|aisc|aci|astm|asme|awwa|osha|api|std"
    r"|iso|iec|en|bs|eurocode|csa|ul|fm|smacna|aashto|sdi|sji|aisi|aws)(?:$|[/._ -]|\d)"
    r"|(?:^|[/._ -])(?-i:AS(?:/NZS)?|NZS|DIN|JIS|GB|IS|NBC)[ _.-]?\d", re.I)
REF_DIR = re.compile(r"(^|/)(?:ref(?:erence)?s?|standards?|std|codes?|rules?|regulations?|statutes?)(/|$)", re.I)
CLOSEST = 60    # clauses taken from each long document by the task's words
READ = 6_000_000
OLD = re.compile(''' + repr(OLD_NAME) + r''', re.I)
BRIEF = re.compile(r"(^|/)(?:(?:task|instructions?)(?:\.(?:md|txt|rst|pdf|docx?))?|readme(?:[._-][^/]*)?)$", re.I)
SKIP = re.compile(r"(^|/)(outputs?|submission|templates?)(/|$)|" + BRIEF.pattern, re.I)

KIND = (r"Sec(?:tion)?\.?|Art(?:icle)?\.?|Clause|Note|Table|Fig(?:ure)?\.?|Appendix|App\.?|Response|Item|Part"
        r"|Paragraph|Para\.?|RFI|Detail|Sheet|Annex")
NUMBER = r"(?:[A-Z]{1,2}[.-]?)?\d{1,4}(?:[.-]\d{1,3}){0,5}[a-z]?(?:\([a-zA-Z0-9]{1,4}\))*"
HEAD = re.compile(r"^\s*(?:[\[*#|]|\((?![a-zA-Z0-9]{1,4}\)))*\s*(?:(?P<kind>\u00a7|(?i:" + KIND + r"))\s*[:#]?\s*)?(?P<id>" + NUMBER
                  + r"|(?<=(?i:annex) )[A-Z]\b|(?<=(?i:annex)  )[A-Z]\b|\([a-zA-Z0-9]{1,4}\)(?:\([a-zA-Z0-9]{1,4}\))*)(?P<end>[.):]?)[\s|:\u2014-]+(?P<text>\S.*)$")
DATE_ID = re.compile(r"(?:\d{4}[-/]\d{2}[-/]\d{2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})")
SCI_ID = re.compile(r"\d+(?:\.\d+)?[eE]$")
# "A.", "1.", "a." and roman "i."/"ii."/"iv." below an article, as specifications number them: 2.2.A.1.a
ITEM = re.compile(r"^[\s/]*(?P<mark>[A-Z]|\d{1,2}|ii|iii|iv|vi|vii|viii|ix|xi|xii|[a-z])[.)]\s+(?P<text>\S.*)$")
ROMAN_LIST = "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split()
SETS = re.compile(
    r"\b(?:shall|must|may not|cannot|can not|prohibited|forbidden|never|avoid|omit|exclude[sd]?|banned"
    r"|no\s+\w+\s+shall|separate[sd]?|dedicated|isolated|watertight|fire-rated"
    r"|ground(?:ed|ing)?|bond(?:ed|ing)?|support(?:ed)?|brace[sd]?|seal(?:ed)?"
    r"|verify|coordinate|ensure|maintain|provide|comply|install|furnish|protect|clear(?:ance)?"
    r"|minimum|maximum|min\.?|max\.?|at least|at most|not (?:less|more|exceed|to exceed|be less"
    r"|be more|permitted|allowed|authorized)|no (?:less|more|greater)|required?|requires?|limit(?:s|ed)?"
    r"|exceeds?|within|governs?|only|do not|is to be|are to be|use)\b|[<>\u2264\u2265]", re.I)
STRONG_REQ = re.compile(r"\b(?:shall|must|may not|cannot|can not|prohibited|forbidden|minimum|maximum|at least|at most|not exceed|required?)\b", re.I)
NOISE_LINE = re.compile(r"^(?:(?:cui\s+)?(?:title|cover)\s+page\b|definitions?\s*(?:[:.]|\s*$)|revision\s+(?:log|history|record)\b|invoice\b|example\s*:)", re.I)
META_DIGITS = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}"
    r"|(?:page|pg\.?|rev(?:ision)?\.?|ver(?:sion)?\.?|dated?|invoice|inv\.?|p\.o\.?|fig(?:ure)?\.?|appendix|draft)\s*[#:\-.]?\s*[A-Za-z0-9./-]*\d[A-Za-z0-9./-]*"
    r"|\d{1,2}(?:-\d{1,2})?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{2,4})\b", re.I)
def has_rule(words):
    """Whether words state a requirement rather than revision-log, invoice, cover-page or definition noise."""
    if NOISE_LINE.match(words) and not STRONG_REQ.search(words):
        return False
    if SETS.search(words):
        return True
    return bool(re.search(r"\d", META_DIGITS.sub(" ", words)))
# "20.00 kips reaction" is a quantity, and a line of dots is the table of contents
UNIT = re.compile(
    r"(?:kPa|MPa|Pa|psig|psf|psi|ksi|kN|MN|kg|dBA|dB|mV|kV|mW|kW|MW|kVA|kva|kw|MVA|gal|gpd|cfs|fps|mph|deg"
    r"|kHz|MHz|Hz|Ohms?|mil|mm|cm|km|ft|feet|inch(?:es)?|yd|sf|sy|cy|lbs?|pcf|plf|klf|kips?|tons?|amps?"
    r"|gpm|cfm|BTU|hrs?|hours?|days?|years?|percent|times|bar|lbf|sec|ms)\b(?!\s*[.:])"
    r"|in\b(?!\s*(?:[.:]|(?:the|a|an|this|that|these|those|each|all|any|no|case|order|which|accordance|compliance|lieu|addition|general|particular|fact|part|full)\b))"
    r"|min\b(?=\s*(?:[,;)/]|$|(?:duration|exposure|delay|hold|run|period|fire|rated|rating|wait|interval|cycle|test)\b))"
    r"|m\b(?=\s*(?:[,;)/²³^]|$|\d|(?:wide|long|deep|high|thick|clear|tall|above|below|from|min|max|spacing|cover|radius|diameter|offset|distance|run|span|elevation|length|width|height|depth|clearance|minimum|maximum|total|net|gross|oc|typ)\b))"
    r"|s\b(?=\s*(?:[,;)/]|$|\d|(?:delay|hold|duration|exposure|interval|max|min|total|period)\b))"
    r"|g\b(?=\s*(?:[,;)/]|$|\d|(?:max|min|peak|accel|acceleration|load|force|total)\b))"
    r"|(?:V|W|N|K|C|F)\b(?=\s*(?:[,;)/]|$|\d|(?:max|min|rms|RMS|ac|AC|dc|DC|peak|nominal|rated|rating|total|ambient|temp|temperature|rise|drop|delta)\b))"
    r"|A\b(?=\s*(?:[,;)/]|$|(?:AC|DC|RMS)\b))|%|Ω")  # as written: a title opens with a capital
SHORT_UNIT = re.compile(r"[A-Za-z]{3}|\d\s*(?:ft|in|mm|cm|km|yd|sf|sy|cy|lb|kV|kW|MW|mV|mW|kN|MN|Pa|Hz|dB|g|m|s|N|V|W|A|K|C|F)\b|\d\s*[%Ω]")
NOT_DOC_ACRO = (r"OSHA|NFPA|ASCE|HVAC|MIN|MAX|TYP|REV|PSI|PSF|KSI|KPA|MPA|GPM|CFM|CFS|FPS|MPH|BTU"
                r"|NEMA|NEC|IBC|IPC|IMC|IFC|ADA|EPA|DOT|FAA|ANSI|ASTM|ASME|IEEE|ASHRAE|AISC|ACI|AWWA|VDC|VAC|AWG|REQ|QTY|NTE|GFE|TBD")
# the end of a line whose sentence goes on in the next one: "as specified in UFC", "taken on 14 April"
GOES_ON = re.compile(r"(?:[,(&]|\b(?:and|or|nor|of|the|an?|to|(?<!\d )in|on|by|with|per|see|at|from|than|for|as|is|are|was|were|be"
                     r"|under|that|which|[Ss]ection|[Pp]aragraph|[Tt]able|[Cc]lause|[Ff]igure|[Aa]rticle"
                     r"|(?<!\d )(?!(?:" + NOT_DOC_ACRO + r")\b)[A-Z]{2,6}"
                     r"|January|February|March|April|May|June|July|August|September|October|November|December))\s*$")
one_line = lambda text: re.sub(r"\s+", " ", text).strip()
def is_long(doc, text):
    """Whether a document over 60k chars is reference material rather than a project spec."""
    if len(text) <= LONG:
        return False
    if len(text) > MAX_OWN or text.startswith("IFC model"):
        return True
    stem = os.path.splitext(doc)[0]
    if REF_DIR.search(stem) or REF_STD.search(stem):
        return True
    shalls = len(re.findall(r"\b(?:shall|must)\b", text, re.I))
    numbered = len(re.findall(r"(?m)^\s*\d{1,3}(?:[.-]\d{1,3}){1,4}\b", text))
    return not (shalls >= 10 and numbered >= 10)
def real(number, words):
    """Whether a line that opens with a number is a clause."""
    if DATE_ID.fullmatch(number) or (SCI_ID.fullmatch(number) and re.match(r"\s*[+-]?\s*\d", words)):
        return False
    if re.search(r"\.{6,}|(?:\. ){5,}", words[:200]) and len(words) < 260:
        return False
    return not (re.fullmatch(r"\d+(?:\.\d+)?", number) and UNIT.match(words))

def titled(number, words, standard=False):
    """Whether a line opens with the name of a document of the workspace ("S-201 | Roof Framing Plan") or with the
    title of a specification section ("Section 01 33 00"), not with a clause. A long standard names no sheet of the
    project: its clause B-1 is not the boring log B-1."""
    number = number.split()[-1]
    if re.fullmatch(r"\d\d", number) and re.match(r"\d\d \d\d\b", words):
        return True
    parts = re.findall(r"[A-Za-z]+|\d+", number)
    if standard or len(parts) < 2 or not parts[0].isalpha():
        return False
    if "|" not in words and (len(words) >= 90 or STRONG_REQ.search(words)):
        return False  # a mandatory requirement sentence, not a drawing/sheet title line
    name = parts[0]
    for one, two in zip(parts, parts[1:]):  # S-201 is also written S201, but B-1.1 is not B-11
        name += (r"[ ._-]+" if one.isdigit() and two.isdigit() else r"[ ._-]*") + two
    return bool(re.search(r"(?m)(?:^|[^A-Za-z0-9])" + name + r"(?![A-Za-z0-9])", CALLED, re.I))

def wrapped(above, m):
    """Whether a line opens with a number only because the sentence above it was wrapped there: "... specified in UFC" and
    then "3-501-01. The overall calculations". The marks of a list, "(a)", are left alone."""
    if m["id"][0] == "(":
        return False
    if m["kind"] and re.match(r"Note$", m["kind"]) and m["text"][0].isupper() and (
            m["end"] in (":", ".") or not re.search(r"\b(?:see|per|in|of|under|by|from|and|or)$", above, re.I)):
        return False
    if m["kind"] and m["kind"][0].islower() and not m["end"]:  # "paragraph 3-2.1 in the demand load calculation"
        return True
    above = above.strip()
    # "in accordance with ASCE 7-22" and then "Section 12.4.2 or", "Figure 6-14 as curves"
    if m["kind"] and len(above) > 40 and not re.search(r"[.:;!?|]$", above) and (
            m["text"][0].islower() or re.search(r"\b[A-Z]{2,}[A-Z/ ]*[ -]?\d[\d.-]*$", above)):
        return True
    return (above in ("\u2022", "\uf0b7", "\u25cf", "\u25aa")
            or len(above) > 40 and bool(re.search("[a-z]", above) and GOES_ON.search(above)))

def item(path, mark):
    """The number of a list item below an article, or "" when its mark does not follow the ones before it.
    path is [article, capital, number, small letter, roman], and is moved to the item."""
    if not path[0]:
        return ""
    if mark.isupper():
        level, ok = 1, mark == "A" or bool(path[1] and 0 < ord(mark) - ord(path[1]) <= 6)
    elif mark.isdigit():
        level, ok = 2, mark == "1" or bool(path[2] and 0 < int(mark) - int(path[2]) <= 3)
    elif len(mark) > 1 and mark in ROMAN_LIST:
        idx = ROMAN_LIST.index(mark)
        level, ok = 4, bool(path[4] in ROMAN_LIST and 0 < idx - ROMAN_LIST.index(path[4]) <= 3)
    elif mark == "i" and (path[2] or path[3]) and path[3] != "h":
        level, ok = 4, True
    else:
        level, ok = 3, mark == "a" or bool(path[3] and 0 < ord(mark) - ord(path[3]) <= 3)
    if not ok:
        return ""
    path[level:] = [mark] + [""] * (4 - level)
    article, capital, number, small, roman = path
    # with no capital between them, "3.2.1" would be another article: its first item is 3.2(1)
    return (article + (f".{capital}" if capital else "") + (f".{number}" if number and capital else f"({number})" if number else "")
            + (f".{small}" if small else "") + (f".{roman}" if roman else ""))

def documents():
    """{path: text} of the current documents."""
    found = {}
    for folder, _, names in os.walk(text_dir):
        for name in sorted(names):
            path = os.path.join(folder, name)
            doc = os.path.relpath(path, text_dir)[:-4]
            if not name.endswith(".txt") or doc in left_out or OLD.search(doc) or SKIP.search(doc):
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                found[doc] = f.read(READ)
    return found

def regulation(text):
    """The paragraphs of a regulation, numbered as it is cited: 1926.451(a)(1), and Appendix B(c)(2) in its appendices."""
    raw_lines = [re.sub(r"\s*\|\s*", " ", line) for line in text.split("\n")]
    lines = [line.strip() for line in raw_lines]
    opening = re.compile(r"\W{0,4}((?:\([A-Za-z0-9]{1,4}\)\s*)+)(.*)")
    firsts = [(n, re.findall(r"\w+", m[1])) for n, m in enumerate(map(opening.match, lines)) if m]
    sec_re = re.compile(r"\W{0,4}\u00a7+\s*(\d+\.\d+[a-z]?)\b\.?(?:\s+(.*)|$)")
    part_re = re.compile(r"\W{0,4}(appendix\s+[A-Z0-9]{1,2})\s+to\s+(?:(?:sub)?part|\u00a7|section)\s*[\w.]+"
                         r"(?:\s+of\s+(?:sub)?part\s+\w+)*\W*(.*)", re.I)
    sec_starts = [n for n, flat in enumerate(lines) if (
        (h := sec_re.match(flat)) and re.match(r"[A-Z\[(\"\u201c]", h[2] or "") or part_re.match(flat))]
    found, path, indents, before, own = [], [""] * 6, {}, "", ""
    title = re.search(r"\b\d{1,3}\s+(?:CFR|C\.F\.R\.)\s+(?:Part\s+)?(\d{1,4}\.\d{1,4})\b", text[:600])
    section = title[1] if title else ""
    place = lambda s: [int(x) for x in re.findall(r"\d+", s)]
    ROMAN = ROMAN_LIST

    def scan_ahead(start_n):
        """Returns (ii_ahead, next_is_j, next_is_sub) scanning past intermediate (A)/(B)/(1) items."""
        sec_end = next((s for s in sec_starts if s > start_n), len(lines))
        next_sub, seen_j = False, False
        for fn, fmarks in firsts:
            if fn <= start_n:
                continue
            if fn >= sec_end:
                break
            for fm in fmarks:
                if fm == "ii":
                    return True, seen_j, next_sub
                if fm == "j":
                    return False, True, next_sub
                if fm.isupper():
                    next_sub = True
                    continue
                if fm.isdigit():
                    continue
                if fm != "i":
                    return False, seen_j, next_sub
        return False, seen_j, next_sub

    def step(mark, ii_ahead=False, next_is_j=False, next_is_sub=False, indent=0):
        """Puts a mark at its 6-slot CFR level: (a), (1), (i), (A), (1), (i)."""
        if mark.isdigit():
            if mark == "1" and path[3]:
                level = 4
            elif path[4] and int(mark) == int(path[4]) + 1:
                level = 4
            else:
                level = 1
        elif mark.isupper():
            level = 3
        elif mark in ROMAN:
            idx = ROMAN.index(mark)
            if path[4] and (mark == "i" or (path[5] in ROMAN and idx == ROMAN.index(path[5]) + 1)):
                level = 5
            elif path[0] == mark and not path[1]:
                level = 0  # duplicate (i): never nest (i)(i)
            elif mark == "i" and path[2] == "i" and not path[3] and not path[4]:
                level = 2  # duplicate (i) under (i): stay at level 2
            elif (len(mark) > 1 and (path[1] or (idx > 0 and path[2] == ROMAN[idx - 1]))
                  or (idx > 0 and path[2] == ROMAN[idx - 1])
                  or (path[1] and path[0] != chr(ord(mark) - 1))
                  or (mark == "i" and (ii_ahead or (path[1] and (
                      next_is_sub or (not next_is_j and (
                          re.search(r"(?:[:;\u2014]|--)$", before) or indent > indents.get(1, indents.get(0, indent))))
                      or indent > indents.get(0, 99) + 1))))):
                level = 2
            else:
                level = 0
        else:
            level = 0
        path[level] = mark
        path[level + 1:] = [""] * (5 - level)
        indents[level] = indent
        for k in list(indents):
            if k > level:
                del indents[k]

    def add(words):
        found.append([(own or section) + "".join(f"({x})" for x in path if x), words])

    for n, flat in enumerate(lines):
        indent = len(raw_lines[n]) - len(raw_lines[n].lstrip(" \t"))
        head = sec_re.match(flat)  # not "\u00a7 1926.452(w)", a reference
        words = head[2] or "" if head else ""
        if head and not words:  # the title can stand in the lines below; the head of a page has none
            below = re.match(r"([A-Z][^.\u00a7]{3,160}\.)\s*(?:\((?:a|1)\)|[A-Z])", " ".join(x for x in lines[n + 1:n + 6] if x))
            words = below[1] if below and place(head[1]) > place(section) else ""
        part = part_re.match(flat)
        # before any section is known, the head of a page names the one that goes on there
        if head and (re.match(r"[A-Z\[(\"\u201c]", words) or not (words or section)) or part:
            section, path[:], own, indents = part[1].capitalize()[:9] + part[1][9:].upper() if part else head[1], [""] * 6, "", {}
            add(part[2] if part else words)
            before = flat
            continue
        # an appendix can number its paragraphs, A.0.1 or 2.3, and so can a section that holds a code: 401.2.1 in 434.401
        first = r"(?:[A-Z]\.)?\d+" if section.startswith("App") else section.rpartition(".")[2] or "no section"
        number = re.match(rf"({first}(?:\.\d+)+)\.?(?:\s+(\S.*))?$", flat)
        if number:
            path[:], own, indents = [""] * 6, number[1], {}
            add(number[2] or "")
            before = flat
            continue
        marks = opening.match(flat)
        blank_above = n == 0 or not lines[n - 1]
        # a wrapped sentence can open with a reference: "(b)(2) of this section"
        starts = marks and (re.match(r"[\"\u201c'*_]*[A-Z\[]", marks[2]) or not marks[2]
                            or re.search(r"(?:[:;.\u2014]|; and|; or)$", before) or not before
                            or (re.match(r"[\"\u201c'*_]*\d", marks[2]) and (blank_above or indent > 0)))
        if section and starts:
            ii_ahead, next_is_j, next_is_sub = scan_ahead(n)
            here = re.findall(r"\w+", marks[1])
            for idx, mark in enumerate(here):
                tail = here[idx + 1:]
                m_ii = ("ii" in tail) or ii_ahead
                m_j = (tail[0] == "j") if tail else next_is_j
                m_sub = bool(tail and tail[0].isupper()) or next_is_sub
                step(mark, m_ii, m_j, m_sub, indent)
            rest = marks[2]
            add(rest)
            # "(a) Capacity. (1) Except as provided", "(e) Decking\u2014(1) Hoisting. (i) Straps": inline sub-paragraphs
            while inner := re.match(
                    r"([A-Z*_][^().]{0,120}(?:\.|\u2014|\u2013|--|:)[*_]*)\s*\(([1-9]\d?|i{1,3}|iv|vi{0,3}|ix|x|xi{0,2}|[A-Z])\)\s*(.*)", rest):
                if re.search(r"\b(?:see|para(?:graph)?\.?|sec(?:tion)?\.?|clause|ref(?:erence)?\.?|items?)\s*[:.]?$", inner[1], re.I):
                    break
                im = inner[2]
                in_ii = bool(re.search(r"\(ii\)", inner[3])) or ii_ahead
                step(im, in_ii, next_is_j, next_is_sub, indent)
                rest = inner[3]
                add(inner[1] + " " + rest)
        elif found and len(found[-1][1]) < 4000:
            found[-1][1] += " " + flat
        before = flat or before
    return [(a, one_line(b)) for a, b in found if b.strip()]

def clauses(text, standard=None):
    """[(clause as the document numbers it, its title and words)] in the document's order."""
    if "</" in text[:4000]:
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</(?:HEAD|P|DIV\d?|FP|TD|TR|h\d|p|li|tr)>", "\n", text)))
    para_count = len(re.findall(r"^\W{0,4}\([a-z0-9]{1,4}\)", text, re.M))
    has_sec = bool(re.search(r"^\W{0,4}\u00a7\s*\d+\.\d+", text, re.M))
    if (has_sec and para_count >= 1) or (re.search(r"\bC\.?F\.?R\b", text[:600]) and para_count >= 5):
        listed = regulation(text)
        if listed:
            return listed
    if standard is None:
        standard = len(text) > LONG
    # the place of a text on a drawing is no part of the note
    text = re.sub(r"[ \t]+\(at -?\d[^()\n]*\)$", "", text, flags=re.M)
    # a number alone on its line: its title is the next line
    text = re.sub(r"^([ \t]*(?:(?:Table|Figure|Section|Appendix)[ \t]+)?(?:[A-Z]-)?\d{1,3}(?:[.-]\d{1,3}){1,5}\.?)[ \t]*\n+[ \t]*(?=[A-Za-z\[(])",
                  r"\1  ", text, flags=re.M)
    drawn = text.startswith("DXF drawing")
    if not drawn:  # "G-2" above a sentence or a title with its full stop; a tag alone is none
        text = re.sub(r"^([ \t]*[A-Z]-\d{1,3}\.?)[ \t]*\n+[ \t]*(?!(?i:" + KIND + r")\s*\d)(?=[A-Z][^\n]*(?:\.[ \t]*$|(?:[ \t]+\S+){5}))",
                      r"\1  ", text, flags=re.M)
    found, now, path, above = [], None, ["", "", "", "", ""], ""
    ordered_under, order = None, []
    parent, inside = "", ["", "", ""]  # the numbered heading a bare "(A)", "(1)" or "(a)" stands under
    for line in text.split("\n"):
        if drawn and re.match(r"\[layer |Shapes, by layer:", line):  # a note ends with its layer
            found, now, above = found + [now] * bool(now), None, line
            continue
        m = HEAD.match(line) if len(line) < 2000 else None
        if m and (
                DATE_ID.fullmatch(m["id"])
                or (SCI_ID.fullmatch(m["id"]) and re.match(r"\s*[+-]?\s*\d", line[m.end("id"):]))
                or (not m["kind"] and not m["end"] and re.fullmatch(r"\d+(?:\.\d+)?[a-zA-Z]", m["id"]))):
            m = None
        if m and now and wrapped(above, m):
            m = None
        above = line
        listed = ITEM.match(line) if len(line) < 2000 else None
        below = item(path, listed["mark"]) if listed else ""
        if below:
            if now:
                found.append(now)
            now = [below, listed["text"].strip()]
        elif (m and (m["kind"] or m["end"] or re.search(r"[.-]\d|\(", m["id"])) and SHORT_UNIT.search(m["text"])
              and not (now and titled(m["id"], m["text"], standard))):  # the foot of a page, or a reference: the clause goes on
            if now:
                found.append(now)
            kind = m["kind"] if m["kind"] and m["kind"] != "\u00a7" else ""
            number = m["id"]
            if number.startswith("("):
                marks = re.findall(r"\([a-z0-9A-Z]{1,4}\)", number)
                sort = lambda m: "A" if m[1:-1].isupper() else "1" if m[1:-1].isdigit() else "a"
                if parent != ordered_under:
                    ordered_under, order = parent, []
                order += [t for t in map(sort, marks) if t not in order]
                level = min(order.index(sort(marks[0])), 2)
                if parent and len(marks) == 1:
                    inside[level:] = [number] + [""] * (2 - level)
                    number = parent + "".join(inside)
                elif parent:
                    number = parent + number
            elif re.search(r"\d[.-]\d", number):
                parent, inside = re.sub(r"(?:\([a-zA-Z0-9]{1,4}\))+$", "", number), ["", "", ""]
                for mark in re.findall(r"\([a-zA-Z0-9]{1,4}\)", number):
                    inside[0 if mark[1:-1].isupper() else 1 if mark[1:-1].isdigit() else 2] = mark
            now = [(kind + " " if kind else "") + number, m["text"].strip()]
            if re.fullmatch(r"\d{1,3}(?:[.-]\d{1,3}){1,4}", m["id"]) and real(m["id"], now[1]):
                path = [m["id"], "", "", "", ""]
            elif re.fullmatch(r"[A-Z]{1,2}[.-]\d{1,3}(?:[.-]\d{1,3})*", m["id"]) and real(m["id"], now[1]):
                path = ["", "", "", "", ""]
        elif now and len(now[1]) < 4000:
            now[1] += " " + line.strip()
    if now:
        found.append(now)
    found = [(a, one_line(b)) for a, b in found if real(a, one_line(b))]
    # a title that has clauses below it, and no text of its own
    return found[1:] if len(found) > 1 and len(found[0][1]) < 250 and titled(*found[0], standard) else found

docs = documents()
CALLED = "\n".join(os.path.basename(d) for d in docs)  # the names of the documents
long_ones = {d for d, t in docs.items() if is_long(d, t)}
own = {d: t for d, t in docs.items() if d not in long_ones}
rows, kept = [], {}
def add(doc, clause, text, why):
    key = (doc, clause)
    if key not in kept:
        kept[key] = {"doc": doc, "clause": clause, "why": why, "text": text}
        rows.append(kept[key])
    elif kept[key]["why"] == why and len(text) > len(kept[key]["text"]):
        kept[key]["text"] = text
    return kept[key]
for doc, text in own.items():
    drawn = text.startswith("DXF drawing")  # its notes fix what the work starts from, also those that set no limit
    fullest = {}
    for clause, words in clauses(text, standard=False):
        if drawn:  # every block of notes numbers from 1: a second note "1" is another note
            base, n = clause, 2
            while clause in fullest and fullest[clause] != words:
                clause, n = base + " [" + str(n) + "]", n + 1
        if len(words) > len(fullest.get(clause, "")):
            fullest[clause] = words  # keep the fullest occurrence, not a TOC stub
    ruled = {clause for clause, words in fullest.items() if has_rule(words)}
    # among rules, a clause without a figure or a "shall" sets one too: a method, a definition, what a package contains
    rules = len(ruled) >= 8 and len(ruled) >= 0.7 * len(fullest)
    for clause, words in fullest.items():
        if drawn or clause in ruled or rules and len(words) >= 60 and re.search(r"[a-z]{3}", words) and not NOISE_LINE.match(words):
            add(doc, clause, words, "project")
for doc, text in docs.items():
    if text.startswith("IFC model"):  # cited by its property sets: keep distinct values
        sets = collections.defaultdict(list)
        for name, words in re.findall(r"^([A-Za-z][A-Za-z0-9_.-]{1,80}) \| (.+)$", text, re.M):
            if words not in sets[name]:
                sets[name].append(words)
        items = list(sets.items())
        for name, entries in items[:200]:
            add(doc, name, "; ".join(entries)[:4000], "project")
        if len(items) > 200:
            add(doc, "(more property sets)", f"{len(items) - 200} additional property sets omitted", "project")

# the clauses of a long standard that the project's papers cite: the standard's number, then a clause number near it
brief = [instruction]
for folder, _, names in os.walk(text_dir):
    for name in names:
        if name.endswith(".txt") and BRIEF.search(name[:-4]):
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                brief.append(f.read(400_000))
brief = "\n".join(brief)
papers = re.sub(r"[ _]+", " ", "\n".join(own.values()) + "\n" + brief)
held = {doc: clauses(docs[doc], standard=True) for doc in long_ones}
whole = collections.defaultdict(set)  # the appendices of a long standard that are cited without a clause: "Appendix B"
PART = r"\b(?:Appendix|Annex|App\.)\s*([A-Z])\b(?![-.]?\d)"
CITE_NUM = r"(?<![\d.])(?:[A-Z]-)?\d{1,4}(?:[.-]\d{1,3}){1,5}(?:\([a-z0-9]{1,4}\))*"
XREF = re.compile(r"\b(?:see|per|in|under|refer\s+to|accordance\s+with)\s+(?:Section|Sec\.?|Paragraph|Para\.?|Clause|Article|Art\.?|Table|Figure|Fig\.?)\s+(" + CITE_NUM + ")", re.I)
bare = lambda c: re.sub(r"^(?:Table|Section|Sec\.?|Note|Figure|Fig\.?|Appendix|Part|Paragraph)\s+", "", c, flags=re.I)
# "UFC 3-301-01 Table E-1", "ASCE 7 Figure 26": a table is meant by its kind and its number, and "Table 3-1" is not paragraph 3-1
TABLED = re.compile(r"\b(Table|Fig)(?:ure)?\.?\s+((?:[A-Z]{1,2}[.-]?)?\d{1,4}(?:[.-]\d{1,3}){0,4}[a-z]?)(?![\w(]|[.-]\d)", re.I)
kinds_of = lambda text: {(kind.lower(), number.upper()) for kind, number in TABLED.findall(text)}
for doc in sorted(long_ones):
    tokens = re.findall(r"[A-Za-z]+|\d+", os.path.splitext(os.path.basename(doc))[0])
    start = next((i for i, x in enumerate(tokens) if x.isalpha() and i + 1 < len(tokens) and tokens[i + 1].isdigit()), None)
    patterns = []
    if start is not None:
        end = start + 1
        while end < len(tokens) and tokens[end].isdigit():
            end += 1
        for stop in range(end, start + 1, -1):  # the forms of its number in use: UFC 3-550-01 2016, UFC 3-550-01, NFPA 70
            if sum(len(x) for x in tokens[start + 1:stop]) < 2:
                break
            patterns.append(r"(?<![A-Za-z])" + r"[\s._-]*".join(map(re.escape, tokens[start:stop])) + r"(?!\d)")
    elif len(tokens) >= 2 and re.fullmatch(r"(?:19|20)\d{2}", tokens[0]) and tokens[1].isalpha() and len(tokens[1]) >= 2:
        yr, code = re.escape(tokens[0]), re.escape(tokens[1])
        patterns.append(r"(?<![A-Za-z])(?:" + yr + r"[\s._-]+" + code + r"|" + code + r"[\s._-]+" + yr + r")(?!\d)")
        if tokens[1].isupper() and len(tokens[1]) >= 3:
            patterns.append(r"(?<![A-Za-z])" + code + r"(?![A-Za-z])")
    near, tabled, plain = set(), set(), set()
    for named in patterns:
        for m in re.finditer(named, papers, re.I):
            after = papers[m.end():m.end() + 200]
            before_span = papers[max(0, m.start() - 60):m.start()]
            near |= set(re.findall(CITE_NUM, after))
            tabled |= kinds_of(after)
            plain |= set(re.findall(CITE_NUM, TABLED.sub(" ", after)))
            if re.search(r"\b(?:of|to|in|per|under|from)\s+(?:the\s+)?$", before_span, re.I):
                near |= set(re.findall(CITE_NUM, before_span))
                tabled |= kinds_of(before_span)
                plain |= set(re.findall(CITE_NUM, TABLED.sub(" ", before_span)))
            whole[doc] |= set(re.findall(PART, papers[m.end():m.end() + 60]))
            whole[doc] |= set(re.findall(PART + r",? (?:of|to|in) (?:the )?$", before_span))
    ids = {clause for clause, _ in held[doc]}
    ruled = 3 * sum(bool(re.match(r"\d+\.\d+\(", c)) for c in ids) > len(ids)
    if ruled:  # a regulation cited by its own structured numbering, whatever its file is called
        near = {n for n in re.findall(r"(?<![\d.])\d{1,4}\.\d{1,4}(?:\([A-Za-z0-9]{1,4}\))+", papers)
                + re.findall(r"(?:C\.?F\.?R\.?|\u00a7)\s*(?:Part\s*)?(\d{1,4}\.\d{1,4})(?![\d(])", papers) if n in ids}
    fullest = {}
    for clause, words in held[doc]:
        if len(words) > len(fullest.get(clause, "")):  # not its line in the table of contents
            fullest[clause] = words
    below = "(" if ruled else "."
    matched_cited = {}
    for clause, words in fullest.items():
        c = bare(clause)
        if kinds_of(clause) & tabled or any(c == n or c.startswith(n + below) and c.count(below) - n.count(below) <= 2 for n in near):
            matched_cited[clause] = words
    # chase simple internal cross-references ("see/per/in Section X") up to 2 hops
    frontier, seen_ref = list(matched_cited.values()), set(bare(c) for c in matched_cited)
    for _ in range(2):
        if not frontier or len(matched_cited) >= 120:
            break
        targets = {bare(t) for w in frontier for t in XREF.findall(w)} - seen_ref
        seen_ref |= targets
        frontier = []
        if not targets:
            break
        for clause, words in fullest.items():
            if clause not in matched_cited and bare(clause) in targets:
                matched_cited[clause] = words
                frontier.append(words)
    for clause, words in matched_cited.items():
        r = add(doc, clause, words, "cited")
        if kinds_of(clause) & tabled or clause in (near if ruled else plain) and not re.fullmatch(r"\d+\.\d+", clause):  # 2.13 may be an amount
            r["named"] = 1  # the project's papers cite this very number, not only the chapter it stands in

# the clauses of the long standards closest to the task's words, and to words that are rare in the standards
ENG_TERMS = (r"kv|kw|kva|kvar|mw|mv|ph|db|dba|hz|khz|mhz|ft|mm|cm|km|yd|sf|sy|cy|lb|lbs|psi|psf|ksi|kpa|mpa|pa|kn|mn|kg|"
             r"gpm|cfm|cfs|fps|mph|deg|ohm|mil|pcf|plf|klf|bar|lbf|sec|ms|btu|hr|hrs|"
             r"nec|ibc|imc|ipc|ifc|aci|aisc|ashrae|nfpa|osha|astm|asme|asce|ansi|ieee|awwa|ufc|ufgs|cfr|ada|epa|faa|hvac|vfd|gfci|afci|led|ups")
WORDS_RE = re.compile(r"[a-z]{4,}|\d+/\d+|\d+[a-z]{1,4}\b|(?<=\d\s)in\b|(?<=\d)in\b|\b(?:" + ENG_TERMS + r")\b", re.I)
words_of = lambda text: {m.lower() for m in WORDS_RE.findall(text)}
asked, used = words_of(brief), words_of(" ".join(own.values()))
def in_whole(doc, clause):
    bm = re.match(r"([A-Z])[.-]?\d", bare(clause))
    return bool(bm and bm[1] in whole[doc])
pool = [(doc, c, w, words_of(w)) for doc in sorted(long_ones) for c, w in held[doc]
        if has_rule(w) and (len(w) > 60 or (len(w) > 15 and in_whole(doc, c)))]
common = collections.Counter(w for *_, ws in pool for w in ws)
total = len(pool) or 1
best = collections.defaultdict(list)
for n, (doc, clause, words, ws) in enumerate(pool):
    title = words_of(words[:90])  # says what a clause is about
    score = sum(math.log(total / common[w]) * (2 if w in asked else 1) * (3 if w in title else 1) for w in ws
                if w in asked or w in used and common[w] < total / 20) / math.sqrt(len(ws) + 8)
    best[doc].append((score, -n, clause, words))
for doc in sorted(best):
    ranked = sorted(best[doc], reverse=True)
    for _, _, clause, words in [r for r in ranked if in_whole(doc, r[2])][:CLOSEST]:
        add(doc, clause, words, "cited")
    for _, _, clause, words in [r for r in ranked if len(r[3]) > 60][:CLOSEST]:
        add(doc, clause, words, "words")

for r in rows:  # how close each one is to the task's words, for the order in which the finish check names them
    ws = words_of(r["text"][:220])  # its title and first words name its subject
    r["near"] = round(sum(1 for w in ws if w in asked) / math.sqrt(len(ws) + 8), 3)
with open(json_path, "w", encoding="utf-8") as f:
    json.dump(rows, f, ensure_ascii=False)
kinds = ("project", "cited", "words")
close = collections.defaultdict(list)
for r in rows:
    close[r["why"], r["doc"]].append(r["near"])
def shown(text, limit, mark):
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0] if " " in text[:limit] else text[:limit]
    return (cut or text[:limit]) + mark
for path, held_kinds in ((list_path, kinds[:2]), (more_path, kinds[2:])):
    with open(path, "w", encoding="utf-8") as f:
        f.write("clause\ttext (\u2026: it goes on in the document)\n")
        above = None
        # by document, the ones closest to the task first
        for r in sorted((r for r in rows if r["why"] in held_kinds), key=lambda r: (
                kinds.index(r["why"]), -sum(close[r["why"], r["doc"]]) / len(close[r["why"], r["doc"]]), r["doc"])):
            if (r["why"], r["doc"]) != above:
                above = r["why"], r["doc"]
                f.write(f"\n== {r['doc']}\n")
            limit, mark = (SHOWN_MORE, " \u2026 [cut]") if r["why"] == "words" else (SHOWN, " \u2026")
            f.write(f"{r['clause']}\t{shown(r['text'], limit, mark)}\n")
print(json.dumps({why: sum(r["why"] == why for r in rows) for why in kinds}))
'''


def command(text_dir: str, left_out: list[str], instruction: str) -> str:
  """The shell command that writes the list and prints how many clauses it holds, by kind."""
  args = " ".join(shlex.quote(a) for a in (
      text_dir, JSON_PATH, LIST_PATH, MORE_PATH, json.dumps(left_out), (instruction or "")[:60000], CLAUSE_CHARS))
  return f"rm -f {JSON_PATH} {LIST_PATH} {MORE_PATH}; python3 - {args} <<'PLE_CLAUSES'\n{SCRIPT}\nPLE_CLAUSES"


def note(counts: dict[str, int], use: str = "") -> str:
  """What the worker is told about the list, or "" when it is too short to help; `use`: what to do with it, in other words."""
  own, cited, words = (counts.get(k, 0) for k in ("project", "cited", "words"))
  if own + cited + words < 1:
    return ""
  return (
      f"\n\nRequirements list: {LIST_PATH} holds the numbered clauses that set a requirement in the project's own documents"
      f" ({own}), and those of the long standards that these documents cite by number ({cited})."
      + (f" {MORE_PATH} holds the {words} clauses of the long standards whose words are closest to the task's." if words else "")
      + " One per line: clause, text (\u2026 where it goes on: read the rest in the document), below the path of their document"
      " (the documents closest to the task come first)."
      " They are made by code and are not complete: the other texts of drawings, the values of models,"
      " surveys, price and data tables, scans and the rest of each long standard are not in them."
      + (use or " Read the first list whole before you design, and in the second the part of"
         " each standard that your work uses. When you write the register, go through both again: each clause that your work"
         " applies, meets or checks gets a row of its own."))
