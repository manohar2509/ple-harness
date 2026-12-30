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

"""Turns engineering files into text a model can read without losing what they say.

READERS runs in the task container, inside the workspace scan (intake.py), the reading
tool (core/tools.py) and the view of the delivered files (stages/quality.py), so an input
and a deliverable are read the same way. It needs only the standard library. PyMuPDF,
pdftotext, ezdxf, xlrd and LibreOffice are used where the container has them.

What each kind of file must keep:
  PDF            a table's values under their own header, blank cells blank; exponents; form values
  spreadsheet    dates, percentages and units as shown, the formulas, what is hidden, comments
  Word           a table row on one line, automatic clause numbers, comments, where the pictures are
  CAD drawing    units, each text and shape with its layer and position
  building model storeys, the place, section and length of each element, property sets
  anything else  read by what it holds, not by its name: solver decks, specifications, archives
Nothing here looks for the content of a particular task.
"""

import base64
import zlib

READERS = r'''
import colorsys, datetime, email, hashlib, html, io, json, math, os, re, shutil, signal, struct, subprocess, sys, tempfile, time, zipfile
from email import policy
from xml.etree import ElementTree

SLOW_AFTER = time.time() + 200  # past this, pages are read as plain text and nothing is converted
NO_TEXT = "[a picture with little or no text on this page: look at it with view_image]"
flat = lambda text: " ".join(text.split())
def short(x, digits=10):
    """A number as people write it: 0.30000000000000004 is 0.3."""
    return f"{x:.{digits}g}"
def cut_list(items, most, what, sep="\n"):
    return sep.join(items[:most]) + (f"{sep}[{len(items) - most:,} more {what} are in the file]" if len(items) > most else "")

# --- tables on a page, from the place of each word -----------------------------------------------
# An outline number or a bullet in front of a sentence is not a label in a table.
OUTLINE = re.compile(r"\W{0,2}(?:[A-Z]{0,2}-?\d{1,4}(?:[.-]\d{1,3}){0,5}|[A-Za-z]|[ivxIVX]{1,5})[.):]{0,2}|\W{1,2}")
wordy = lambda text: len(text) >= 28 and text.count(" ") >= 4
SYMBOL = re.compile(r"[=+\u2212\u00d7\u00f7()\[\]{}\u2032\u221a\u2211\u222b\u2264\u2265\u0370-\u03ff\ue000-\uf8ff]|[\U0001d400-\U0001d7ff]")
EQUATION = "[an equation on this page is set over several lines and is scrambled in this text: read it with view_image]"

def cells_of(words):
    """The words of one line as cells [x0, y0, x1, y1, text]: a wide gap starts the next cell."""
    out, letter = [], [(w[2] - w[0]) / len(w[4]) for w in words if len(w[4]) > 1]
    even = len(letter) > 2 and max(letter) < 1.03 * min(letter)  # a typewriter font: two spaces are no gap
    for x0, y0, x1, y1, word in words:
        box = out and out[-1][4][-1:] == "[" and word[0] == "]"  # an empty check box
        if out and (-2 < x0 - out[-1][2] <= (2.4 * letter[0] if even else 0.62 * (y1 - y0)) or box):
            last = out[-1]
            last[1], last[2], last[3], last[4] = min(last[1], y0), max(last[2], x1), max(last[3], y1), last[4] + " " + word
        else:
            out.append([x0, y0, x1, y1, word])
    return out

def columns_of(rows):
    """The [left, right] of each column: the stretches of the page that the cells of most rows cover."""
    full = max(len(r) for r in rows)
    dense = [r for r in rows if len(r) >= max(2, 0.6 * full)]
    edges = sorted(e for r in dense for c in r for e in ((c[0], 1), (c[2], -1)))
    allowed, depth, start, found = max(0.1 * len(dense), 1 if len(dense) > 5 else 0), 0, 0, []  # a few cells may span columns
    for x, step in edges:
        was, depth = depth, depth + step
        if was <= allowed < depth:
            start = x
        elif depth <= allowed < was:
            found.append([start, x])
    for c in sorted(c for r in rows for c in r):  # a column that few rows fill
        if not any(c[0] < b and c[2] > a for a, b in found):
            found.append([c[0], c[2]])
    return sorted(found)

def place(cell, cols):
    """The column of a cell: the first of those it covers a fair part of."""
    share = [min(cell[2], b) - max(cell[0], a) for a, b in cols]
    fair = [i for i, s in enumerate(share) if s > 0.3 * min(cell[2] - cell[0], cols[i][1] - cols[i][0])]
    return fair[0] if fair else max(range(len(cols)), key=lambda i: share[i])

def misfits(rows):
    """How badly rows fit one set of columns: cells that lie across several, and columns with two cells of a row."""
    cols, bad = columns_of(rows), 0
    for r in rows:
        bad += len(r) - len({place(c, cols) for c in r})
        bad += sum(sum(min(c[2], b) - max(c[0], a) > 0.5 * (b - a) for a, b in cols) > 1 for c in r)
    return bad

def split_tables(rows, deep=0):
    """Rows that do not share their columns, as the tables they are: two tables with no space between them."""
    bad = misfits(rows) if 3 < len(rows) < 100 and deep < 6 else 0
    if bad <= max(2, 0.08 * sum(map(len, rows))):
        return [rows]
    starts = [{round(c[0] / 4) for c in r} for r in rows]
    tries = [i for i in range(1, len(rows)) if len(rows[i]) != len(rows[i - 1]) or len(starts[i] & starts[i - 1]) < 0.6 * len(starts[i])][:40]
    best = min(((misfits(rows[:i]) + misfits(rows[i:]), i) for i in tries), default=(bad, 0))
    return split_tables(rows[:best[1]], deep + 1) + split_tables(rows[best[1]:], deep + 1) if best[0] < 0.65 * bad else [rows]

def join_rows(rows, cols, rules):
    """The rows as lines of text, " | " between the columns. A cell of several lines is one cell: the ruled
    lines say where a row ends, or, with none, the wider space between rows."""
    middle = lambda r: sum(c[1] + c[3] for c in r) / 2 / len(r)
    def lines_of(group):
        lines = {}
        for c in sorted(group, key=lambda c: c[1] + c[3]):
            y = (c[1] + c[3]) / 2
            lines.setdefault(next((k for k in lines if abs(k - y) < 0.3 * (c[3] - c[1])), y), []).append(c)
        return [lines[k] for k in sorted(lines)]
    fill = lambda lines: sum(map(len, lines)) / len(lines) / len({place(c, cols) for l in lines for c in l})
    ruled = sum(r[1] - r[0] > 0.6 * (cols[-1][1] - cols[0][0]) for r in rules) > 2
    if ruled:  # by the line above each cell
        held = {}
        for r in rows:
            for c in r:
                x, y = (c[0] + c[2]) / 2, (c[1] + c[3]) / 2
                above = max((ry for a, b, ry in rules if ry < y and a - 1 <= x <= b + 1), default=-1)
                held.setdefault(next((k for k in held if abs(k - above) < 1.5), above), []).append(c)
        groups = [lines_of(held[k]) for k in sorted(held)]
        # lines around blocks of rows, not around each row, say nothing about the rows inside
        ruled = sum(len(g) > 1 and fill(g) > 0.75 for g in groups) <= 0.34 * len(groups) or len(groups) == 2 and len(groups[1]) < 4
    if not ruled:
        steps = [middle(b) - middle(a) for a, b in zip(rows, rows[1:])]
        order = sorted(steps)
        high = sorted(c[3] - c[1] for r in rows for c in r)[sum(map(len, rows)) // 2]
        jump = max(((b / max(a, 0.1), a) for a, b in zip(order, order[1:]) if a <= 1.25 * high), default=(0, 0))
        groups = []
        for r, step in zip(rows, [1e9] + steps):
            if jump[0] >= 1.22 and step <= jump[1] + 0.01 and groups:
                # avoid collapsing distinct sparse unruled rows that both populate multiple cols including col 0
                prev_cols = {place(c, cols) for c in groups[-1]}
                cur_cols = {place(c, cols) for c in r}
                sparse_rows = (len(cur_cols) >= 2 and 0 in cur_cols and 0 in prev_cols
                               and fill(lines_of(groups[-1] + r)) <= 0.78)
                if sparse_rows:
                    groups.append(list(r))
                else:
                    groups[-1] += r
            else:
                groups.append(list(r))
        groups = [lines_of(g) for g in groups]
    out = []
    for lines in groups:
        # a group whose columns hold a value on nearly every line is several rows, not one row of tall cells
        several = len(lines) > 1 and fill(lines) > 0.78 and (len(lines) > 3 or not ruled and (len(lines) > 2 or max(map(len, lines)) > 2))
        for part in lines if several else [sum(lines, [])]:
            row, last, home = [""] * len(cols), {}, []
            for c in part:
                i = place(c, cols)
                # the lines of a cell that spans columns can start at different ones: they stay together
                wide = [j for p, j in home if min(c[2], p[2]) - max(c[0], p[0]) > 0.7 * min(c[2] - c[0], p[2] - p[0]) and p[1] < c[1] - 2]
                i = wide[0] if wide else i
                home.append((c, i))
                row[i] += ("  " if i in last and abs(last[i] - c[1]) < 2 else " " if row[i] else "") + c[4]
                last[i] = c[1]
            out.append(" | ".join(row).rstrip(" |"))
    return [r for r in out if r]

def ruled_areas(rules):
    """The boxes [x0, y0, x1, y1, the heights of its lines] of the ruled tables on a page: three lines or more with the same ends."""
    sets = {}
    for x0, x1, y in rules:
        key = next((k for k in sets if abs(k[0] - x0) < 3 and abs(k[1] - x1) < 3), (x0, x1))
        sets.setdefault(key, []).append(y)
    areas = []
    for (x0, x1), ys in sets.items():
        ys, part = sorted(ys), []
        for y in ys + [1e9]:
            if part and y - part[-1] > 170:
                if len(part) > 2 and part[-1] - part[0] > 12:
                    areas.append([x0, part[0], x1, part[-1], part])
                part = []
            part.append(y)
    keep = []
    for a in sorted(areas, key=lambda a: (a[2] - a[0]) * (a[3] - a[1])):
        # lines that cross only some columns of a wider ruled table are part of that table
        if not any(b is not a and b[0] < a[0] + 3 and b[2] > a[2] - 3 and b[1] < a[1] + 3 and b[3] > a[3] - 3
                   and sum(a[1] - 3 < y < a[3] + 3 for y in b[4]) > max(2, 0.4 * len(a[4])) for b in areas):
            keep.append(a)
    return keep

def ruled_parts(held, x0, x1, ys):
    """The parts of a ruled area that hold a table, each as its cells: a line under the head of the page, or
    under the table above, bounds running text as well."""
    inside = lambda a, b: [c for c in held if x0 - 2 < (c[0] + c[2]) / 2 < x1 + 2 and a - 2 < (c[1] + c[3]) / 2 < b + 2]
    parts, now = [], None
    for i, (a, b) in enumerate(zip(ys, ys[1:])):
        rows = in_rows([c for c in inside(a, b) if a < (c[1] + c[3]) / 2 < b])
        left = sum(wordy(r[0][4]) and "....." not in r[0][4] and r[0][0] < x0 + 0.12 * (x1 - x0) for r in rows)  # sentences from the left edge
        beside = sum(len(r) > 1 and min(len(c[4]) for c in r) < 28 for r in rows)  # with hardly a short cell beside them
        if left and beside <= 0.25 * len(rows) and sum(len(r) > 2 for r in rows) <= 0.1 * len(rows) and len(rows) >= (4 if i in (0, len(ys) - 2) else 8):
            now = None
        elif now:
            now[1] = b
        else:
            now = [a, b]
            parts.append(now)
    return [inside(a, b) for a, b in parts]

def lined_up(by):
    """Whether the cells of each column share an edge or a middle: words of a sentence with gaps in it do not."""
    good = every = 0
    for i, cells in by.items():
        if i != min(by):
            every += len(cells)
            good += max(sum(abs(v - m) < 3 for v in vs) for vs in ([c[0] for c in cells], [c[2] for c in cells], [(c[0] + c[2]) / 2 for c in cells])
                        for m in vs[:12])
    return good >= 0.55 * every

def in_rows(cells):
    """Cells as rows from top to bottom, by the height of their text."""
    rows = []
    for c in sorted(cells, key=lambda c: (c[1] + c[3], c[0])):
        y = (c[1] + c[3]) / 2
        row = next((r for r in rows[-3:] if abs(r[0] - y) < max(0.22 * (c[3] - c[1]), 1.2)), None)
        if row:
            row[1].append(c)
        else:
            rows.append([y, [c]])
    return [sorted(r) for _, r in sorted(rows, key=lambda r: r[0])]

def tabular(r):
    if len(r) == 2:
        return not OUTLINE.fullmatch(r[0][4]) and min(len(r[0][4]), len(r[1][4])) <= 30
    return len(r) > 2

def runs_of(rows):
    """The stretches of rows that are set in columns."""
    runs, now, waiting = [], [], []
    for r in rows + [None]:
        last = (waiting or now or [None])[-1]
        high = r and max(r[0][3] - r[0][1], 6)
        near = r and last and r[0][1] - last[0][3] < 2.2 * high
        if r and now and not near and len(r) > 1 and not waiting and r[0][1] - last[0][3] < 7 * high:
            cols = columns_of(now)  # a total under some empty rows still belongs to the table
            near = len(cols) > 2 and all(any(a - 6 < c[0] and c[2] < b + 6 for a, b in cols) for c in r[-(len(r) - 1):])
        if r and tabular(r) and (near or not now):
            now, waiting = now + waiting + [r], []
        elif r and now and near and len(waiting) < 4 and not (
                len(r) == 1 and r[0][2] - r[0][0] > 0.6 * (max(c[2] for x in now for c in x) - min(c[0] for x in now for c in x))):
            waiting.append(r)  # the second line of a cell, or a heading inside the table
        else:
            if now:
                runs.append(now)
            now, waiting = ([r] if r and tabular(r) else []), []
    return runs

def beside(cells, part):
    """Whether a column is running text beside a table: it keeps an even spacing of its own."""
    ys = sorted(c[1] for c in cells)
    steps = sorted(b - a for a, b in zip(ys, ys[1:]))
    alone = sum(not any(abs(c[1] - o[1]) < 1.2 for r in part if c in r for o in r if o is not c) for c in cells)
    return (len(cells) >= 8 and sum(wordy(c[4]) for c in cells) > 0.6 * len(cells)
            and steps[-1] < 1.3 * steps[len(steps) // 2] and alone > 0.5 * len(cells))

def loose_schedules(held):
    """The schedules on a drawing sheet that no lines enclose. Labels line up by chance there, so only this counts:
    four rows or more in three columns or more, nearly full, standing apart from what is drawn beside them."""
    groups = []
    for r in in_rows(held):
        parts = [[r[0]]]
        for c in r[1:]:
            if c[0] - parts[-1][-1][2] > 18 * (c[3] - c[1]):
                parts.append([])
            parts[-1].append(c)
        for part in parts:
            x0, x1, y, high = part[0][0], part[-1][2], part[0][1], part[0][3] - part[0][1]
            near = [g for g in groups if y - g[-1][0][3] < 3 * high and min(x1, g[-1][-1][2]) - max(x0, g[-1][0][0]) > 0.5 * min(x1 - x0, g[-1][-1][2] - g[-1][0][0])]
            if near:
                near[-1].append(part)
            else:
                groups.append([part])
    found = []
    for run in (run for g in groups for run in runs_of(g)):
        cols, by = columns_of(run), {}
        for c in (c for r in run for c in r):
            by.setdefault(place(c, cols), []).append(c)
        if len(run) > 3 and len(cols) > 2 and sum(map(len, run)) > 0.6 * len(run) * len(cols) and lined_up(by):
            x0, x1, high = cols[0][0], cols[-1][1], run[0][0][3] - run[0][0][1]  # with its heading, and what stands far to the side in a row
            found.append(in_rows([c for c in held if x0 - high < c[0] and c[2] < x1 + high and run[0][0][1] - 2.5 * high < (c[1] + c[3]) / 2 < run[-1][0][3]]))
    return found

def placed_labels(texts, words, left, size):
    """What stands on a drawing sheet outside its tables: {line number: text}. Lines set under one another stay one
    note; each note or label ends with its place, as fractions of the sheet from its top left corner."""
    notes = []
    for n, text in enumerate(texts):
        text = left.get(n, text).strip()
        if not text or not words[n]:
            continue
        x0, y0, x1, y1 = (f(w[i] for w in words[n]) for i, f in enumerate((min, min, max, max)))
        high = sorted(w[3] - w[1] for w in words[n])[len(words[n]) // 2]
        now = notes and notes[-1]
        gap = now and y0 - now[4]
        if now and 0.75 < high / max(now[5], 0.1) < 1.34 and -0.4 * high < gap < (2.3 if wordy(text) or wordy(now[6][-1]) else 0.9) * high and (
                -1.5 * high < x0 - now[1] < 4 * high or abs(x0 + x1 - now[1] - now[3]) < 2 * high):
            now[1:5] = min(now[1], x0), min(now[2], y0), max(now[3], x1), max(now[4], y1)
            now[6].append(text)
        else:
            notes.append([n, x0, y0, x1, y1, high, [text]])
    out = {}
    for n, x0, y0, x1, y1, _, lines in notes:
        lines[0] += f"  (at {(x0 + x1) / 2 / size[0]:.3f}, {(y0 + y1) / 2 / size[1]:.3f})"
        out[n] = "\n".join(lines)
    return out

def page_tables(lines, rules, sheet=False):
    """The parts of a page that are laid out as a table: ([(its first line, its rows)], {line number: what
    is left of a line that is wholly or partly in a table}).

    lines: the words [(x0, y0, x1, y1, word)] of each line of the page's text, in reading order.
    rules(): the drawn horizontal lines [(x0, x1, y)], asked for only when there may be a table.
    sheet: a drawing sheet, whose labels line up by chance: only what is ruled is a table there.
    """
    held, of = [], {}
    for n, words in enumerate(lines):
        for c in cells_of(words):
            held.append(c)
            of[id(c)] = n
    if not sheet and sum(len(r) > 1 for r in in_rows(held)) < 2:
        return [], {}
    drawn, found, runs, every, taken = rules(), [], [], list(held), set()
    for x0, _, x1, _, ys in ruled_areas(drawn):
        for within in ruled_parts(held, x0, x1, ys):
            area = in_rows(within)
            if len(area) > 5 or sum(map(tabular, area)) > 1:  # not the shading behind a few lines of one cell
                runs.append((area, True))
                inner = set(map(id, within))
                held = [c for c in held if id(c) not in inner]
    runs += [(run, False) for run in (loose_schedules(held) if sheet else runs_of(in_rows(held)))]
    for run, ruled in runs:
        parts = split_tables(run)
        for part in parts:
            full = [r for r in part if tabular(r)]
            if not full or not ruled and (len(full) < 3 and min(map(len, full)) < 3 or len(full) < 2 and len(parts) < 2):
                continue
            cells = [c for r in part for c in r]
            if sum(not re.search(r"\w", c[4]) and len(c[4]) != 1 or c[4] in "|+" for c in cells) > 0.2 * len(cells):
                continue  # a sketch made of characters
            if not ruled and sum(len(c[4]) < 3 for c in cells) > 0.4 * len(cells) and sum(bool(SYMBOL.search(c[4])) for c in cells) > 0.2 * len(cells):
                continue  # an equation
            cols, by = columns_of(part), {}
            for c in cells:
                by.setdefault(place(c, cols), []).append(c)
            text = [] if ruled else [i for i, column in by.items() if beside(column, part)]
            if text:
                part = [r for r in ([c for c in r if place(c, cols) not in text] for r in part) if r]
                if len([r for r in part if len(r) > 1]) < 3:
                    continue
                cols, by = columns_of(part), {i: v for i, v in by.items() if i not in text}
            if len(cols) < 2 or not ruled and (not lined_up(by) or all(sum(wordy(c[4]) for c in v) > 0.5 * len(v) for v in by.values() if len(v) > 1)):
                continue  # columns of running text
            top, bottom = part[0][0][1] - 14, part[-1][0][3] + 14
            made = join_rows(part, cols, [r for r in drawn if top < r[2] < bottom and r[1] > cols[0][0] and r[0] < cols[-1][1]])
            found.append((min(of[id(c)] for r in part for c in r), made))
            taken |= {id(c) for r in part for c in r}
    left = {of[k]: "" for k in taken}
    for c in every:
        if id(c) not in taken and of[id(c)] in left:
            left[of[id(c)]] = (left[of[id(c)]] + "  " + c[4]).strip()
    return found, left

def with_tables(texts, words, rules, sheet=None, form=False):
    """The text of a page, line by line, with each table written row by row in place of its scattered cells.
    sheet: the size of a drawing sheet."""
    turned = [w for l in words for w in l if len(w[4]) > 2]
    if len(turned) > 10 and sum(w[3] - w[1] > 1.5 * (w[2] - w[0]) for w in turned) > 0.6 * len(turned):
        # a table printed sideways: turn it so that its lines run across
        up = sum((l[0][1] > l[-1][1]) - (l[0][1] < l[-1][1]) for l in words if len(l) > 1) >= 0
        turn = (lambda w: (-w[3], w[0], -w[1], w[2], w[4])) if up else (lambda w: (w[1], -w[2], w[3], -w[0], w[4]))
        words, rules = [[turn(w) for w in l] for l in words], lambda: []
    if form:  # each label with what is filled in beside it
        order, rows = sorted((c for l in words for c in cells_of(l)), key=lambda c: (c[1] + c[3], c[0])), []
        for c in order:
            if rows and abs(rows[-1][0][1] + rows[-1][0][3] - c[1] - c[3]) < 0.9 * (c[3] - c[1]):
                rows[-1].append(c)
            else:
                rows.append([c])
        return "\n".join(" | ".join(c[4] for c in sorted(r)) for r in rows)
    tables, left = page_tables(words, rules, bool(sheet))
    if not tables and not (sheet and any(words)):
        return None
    out = [f"[a drawing sheet, {sheet[0] / 72:.3g} x {sheet[1] / 72:.3g} in; (at x, y) is a place on it as fractions from the top left corner, as the region of view_image takes them]"] if sheet else []
    here = placed_labels(texts, words, left, sheet) if sheet else None
    for n, text in enumerate(texts):
        out += [row for first, rows in tables if first == n for row in rows]
        text = here.get(n) if sheet else left.get(n, text)
        if text:
            out.append(text)
    return "\n".join(out)

# --- PDF -----------------------------------------------------------------------------------------
def pdf_notes(page):
    """The comments and markups on a page, which its text leaves out."""
    found = []
    for a in page.annots() or []:
        info = a.info or {}
        text = flat(info.get("content") or "")
        if text:
            found.append(f"[annotation by {info.get('title') or 'unknown'}] {text}")
    return cut_list(found, 40, "annotations") if found else ""

def pdf_rules(page, high=11, notes=None):
    """The horizontal lines drawn on a page, and the edges of its shaded cells: [(x0, x1, y)]. high: of its text."""
    try:
        if len(page.read_contents()) > 2_000_000:
            if notes is not None:
                notes.append("[note: ruled-line table detection skipped on this page (>2 MB content stream)]")
            return []
        turn, found, shade = page.rotation_matrix if page.rotation else None, [], []
        for path in page.get_cdrawings():
            fc = path.get("fill")
            if path.get("type") == "f" and fc and (
                (len(fc) == 4 and max(fc) < 0.02) or (len(fc) in (1, 3) and min(fc) > 0.98)
            ):
                continue  # white on white (RGB/gray or CMYK), as some programs put behind each line of text
            for item in path.get("items", ()):
                if item[0] == "l":
                    box = (*item[1], *item[2])
                elif item[0] == "re":
                    box = tuple(item[1])
                else:
                    continue
                if turn:
                    a, b, c, d, e, f = turn
                    box = (box[0] * a + box[1] * c + e, box[0] * b + box[1] * d + f, box[2] * a + box[3] * c + e, box[2] * b + box[3] * d + f)
                x0, x1, y0, y1 = min(box[0], box[2]), max(box[0], box[2]), min(box[1], box[3]), max(box[1], box[3])
                if x1 - x0 > 8 and path.get("type") == "f" and y1 - y0 > 3:
                    shade.append((round(x0), round(x1), str(path.get("fill")), y0, y1))
                elif x1 - x0 > 8:
                    found += [(x0, x1, y0)] + ([(x0, x1, y1)] if y1 - y0 > 3 else [])
        whole = []  # the shading behind the lines of a cell's text is not the edge of a cell
        shade = sorted(set(shade))
        for x0, x1, tone, y0, y1 in shade:
            if len(shade) < 800 and any(a <= x0 and x1 <= b and t == tone and c - 0.5 <= y0 and y1 <= d + 0.5 and (b - a) * (d - c) > (x1 - x0) * (y1 - y0) + 1
                                        for a, b, t, c, d in shade):
                continue
            if y1 - y0 < 1.3 * high and whole and whole[-1][:3] == [x0, x1, tone] and abs(whole[-1][4] - y0) < 0.8:
                whole[-1][4] = y1
            else:
                whole.append([x0, x1, tone, y0, y1])
        found += [(x0, x1, y) for x0, x1, _, y0, y1 in whole for y in (y0, y1)]
        lines = []  # the pieces of one line, cell by cell, as one
        for x0, x1, y in sorted(found, key=lambda r: (round(r[2]), r[0])):
            if lines and abs(lines[-1][2] - y) < 1 and x0 <= lines[-1][1] + 3:
                lines[-1][1] = max(lines[-1][1], x1)
            else:
                lines.append([x0, x1, y])
        return lines
    except TimeoutError:
        raise
    except Exception:
        return []

def _apply_exponents(words_line, made):
    """Propagates '^' superscript markers from `made` onto `words_line` even when PyMuPDF splits tokens."""
    toks = made.split()
    if len(toks) == len(words_line):
        return [(*w[:4], t) for w, t in zip(words_line, toks)]
    out, wi = [], 0
    for t in toks:
        if wi >= len(words_line):
            break
        if "^" not in t:
            out.append(words_line[wi])
            wi += 1
            continue
        bare = t.replace("^", "")
        if words_line[wi][4] == bare:
            out.append((*words_line[wi][:4], t))
            wi += 1
            continue
        # merge consecutive split word tuples (e.g. "10" + "6" -> "10^6")
        acc, j = words_line[wi][4], wi + 1
        while j < len(words_line) and len(acc) < len(bare):
            acc += words_line[j][4]
            j += 1
        if acc == bare:
            grp = words_line[wi:j]
            out.append((grp[0][0], min(w[1] for w in grp), grp[-1][2], max(w[3] for w in grp), t))
            wi = j
        else:
            out.append(words_line[wi])
            wi += 1
    return out + words_line[wi:] if len(out) == len(toks) else words_line

def pdf_page(page, careful, flags=None):
    """A page as text: tables by rows, raised exponents as 10^6, a form's values beside their labels."""
    if time.time() > SLOW_AFTER:
        return page.get_text()
    try:
        sheet = page.get_textpage(**({"flags": flags} if flags is not None else {}))
        plain = page.get_text("text", textpage=sheet)
        fields = [f for f in (page.widgets() or [])] if careful else []
        # a page of sentences has no table to rebuild
        if not careful and sum(0 < len(l.strip()) < 26 for l in plain.split("\n")) < 8:
            return plain
        texts, words, at = [], [], {}
        for b in page.get_text("blocks", textpage=sheet):
            if b[6] == 0:
                for n, line in enumerate(b[4].rstrip("\n").split("\n")):
                    at[(b[5], n)] = len(texts)
                    texts.append(line)
                    words.append([])
        box = page.rotation_matrix if page.rotation else None
        for x0, y0, x1, y1, word, block, line, _ in page.get_text("words", textpage=sheet):
            if box:
                a, b, c, d, e, f = box
                xs, ys = (x0 * a + y0 * c + e, x1 * a + y1 * c + e), (x0 * b + y0 * d + f, x1 * b + y1 * d + f)
                x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
            words[at[(block, line)]].append((x0, y0, x1, y1, word))
        raised = False
        if careful and re.search(r"[\w)][-+\u2212]?\d{1,2}(?!\d)", plain):
            for b in page.get_text("dict", textpage=sheet)["blocks"]:
                for n, line in enumerate(b.get("lines", ())):
                    spans = line["spans"]
                    # flag 1: set above the line. "x 10" and a raised "6" are 10^6, not 106
                    if any(s["flags"] & 1 and i and re.fullmatch(r"[-+\u2212]?\d{1,2}", s["text"].strip())
                           and re.search(r"[\w)]$", spans[i - 1]["text"]) for i, s in enumerate(spans)):
                        made = "".join(("^" if s["flags"] & 1 and i and re.fullmatch(r"[-+\u2212]?\d{1,2}", s["text"].strip())
                                        and re.search(r"[\w)]$", spans[i - 1]["text"]) else "") + s["text"] for i, s in enumerate(spans))
                        k = at.get((b["number"], n))
                        if k is not None and made.replace("^", "").strip() == texts[k].replace("^", "").strip():
                            texts[k], raised = made, True
                            words[k] = _apply_exponents(words[k], made)
        wide, tall = page.rect.width, page.rect.height  # larger than A3, or as large and lying: a drawing sheet
        big = (wide, tall) if wide * tall > 1.1 * 842 * 1191 or wide > tall and wide * tall > 0.9 * 792 * 1224 else None
        tall = sorted(w[3] - w[1] for l in words for w in l)
        rule_notes = []
        made = with_tables(texts, words, lambda: pdf_rules(page, tall[len(tall) // 2] if tall else 11, rule_notes), big, bool(fields))
        ticks = [f"{f.field_name or f.field_label} = {f.field_value}" for f in fields if getattr(f, "field_type_string", "") in ("CheckBox", "RadioButton")]
        fvals = [f"{f.field_name or f.field_label} = {flat(str(f.field_value))}" for f in fields
                 if getattr(f, "field_type_string", "") in ("Text", "ComboBox", "ListBox") and f.field_value not in (None, "")]
        out = made if made is not None else ("\n".join(texts) + "\n" if raised else plain)
        if ticks:
            out += "\n[boxes on the form] " + cut_list(ticks, 120, "boxes", "; ")
        if fvals:
            out += "\n[form fields] " + cut_list(fvals, 120, "fields", "; ")
        if rule_notes:
            out += "\n" + "\n".join(rule_notes)
        return out
    except TimeoutError:
        raise
    except Exception:
        return page.get_text()

def pdf_text(path):
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
    except ImportError:
        return pdf_without_library(path)
    pages, warned_slow, warned_careful = [], False, False
    with fitz.open(path) as doc:
        total = len(doc) if hasattr(doc, "__len__") else 0
        for n, page in enumerate(doc):
            slow_now = time.time() > SLOW_AFTER
            careful = (n < 150) or (not slow_now and total <= 300)
            body = pdf_page(page, careful, getattr(fitz, "TEXTFLAGS_TEXT", None))
            prefix = ""
            if slow_now and not warned_slow:
                prefix += "[warning: slow-mode time limit reached; remaining pages read as plain text without tables/exponents/forms]\n"
                warned_slow = True
            elif not careful and total > 150 and not warned_careful:
                prefix += "[note: careful table/exponent/form extraction paused after page 150 to stay within scan budget]\n"
                warned_careful = True
            if sum(0 < len(l.strip()) < 4 and bool(SYMBOL.search(l)) for l in body.split("\n")) > 5:
                body += "\n" + EQUATION
            raw_len = len(re.sub(r"\s", "", body))
            try:
                notes = pdf_notes(page)
                if notes:
                    body += "\n" + notes
            except TimeoutError:
                raise
            except Exception:
                pass
            if raw_len < 40:
                try:
                    if page.get_images():
                        body += "\n" + NO_TEXT
                except TimeoutError:
                    raise
                except Exception as exc:
                    body += f"\n[warning: could not check page images: {type(exc).__name__}]"
            pages.append(f"[page {n + 1}]\n{prefix}{tidy(body)}\n")
    return "\n".join(pages)

PLAIN_LETTERS = {0xFB00: "ff", 0xFB01: "fi", 0xFB02: "fl", 0xFB03: "ffi", 0xFB04: "ffl", 0xFB05: "st", 0xFB06: "st", 0xA0: " ", 0xAD: None, 0x2010: "-", 0x2011: "-", 0x2212: "-"}
def tidy(text):
    """A page as it is searched: plain letters for joined ones (\ufb01), no run of empty lines, and a label
    drawn many times over (S-A on each bay of a plan) told once."""
    text = re.sub(r"\n[ \t]*(?:\n[ \t]*)+(?=\n)", "\n", text.translate(PLAIN_LETTERS).strip()) + "\n"
    return re.sub(r"(?m)^(.{1,40})\n(?:\1\n){5,}", lambda m: f"{m.group(1)}\n[the same label {m.group(0).count(chr(10)) - 1} more times]\n", text)[:-1]

def pdf_without_library(path):
    """poppler, else pypdf."""
    if shutil.which("pdftotext"):
        try:
            made = subprocess.run(["pdftotext", "-bbox-layout", path, "-"], capture_output=True, timeout=90, check=True).stdout.decode("utf-8", "replace")
            pages, warned_slow = [], False
            for n, sheet in enumerate(re.findall(r"<page\b.*?</page>", made, re.S)):
                words = []
                for line in re.findall(r"<line\b.*?</line>", sheet, re.S):
                    wrow = []
                    for attrs, wtxt in re.findall(r"<word\b([^>]*)>(.*?)</word>", line, re.S):
                        coords = [re.search(rf'\b{k}="([-\d.]+)"', attrs) for k in ("xMin", "yMin", "xMax", "yMax")]
                        if all(coords):
                            wrow.append((*map(lambda m: float(m.group(1)), coords), html.unescape(wtxt)))
                    words.append(wrow)
                texts = [" ".join(w[4] for w in line) for line in words]
                slow_now = time.time() > SLOW_AFTER
                body = None if slow_now else with_tables(texts, words, lambda: [])
                body = body if body is not None else "\n".join(texts)
                prefix = ""
                if slow_now and not warned_slow:
                    prefix = "[warning: slow-mode time limit reached; plain text extraction used]\n"
                    warned_slow = True
                if len(re.sub(r"\s", "", body)) < 40:
                    body += "\n" + NO_TEXT
                pages.append(f"[page {n + 1}]\n{prefix}{body}\n")
            if pages:
                return "\n".join(pages)
        except TimeoutError:
            raise
        except Exception:
            pass
        made = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True, timeout=90, check=True).stdout
        pages = made.split("\f")
        return "\n".join(f"[page {i + 1}]\n{page}" for i, page in enumerate(pages[:-1] if len(pages) > 1 and not pages[-1].strip() else pages))
    try:
        from pypdf import PdfReader
    except ImportError:
        return pdf_bare(path)
    reader = PdfReader(path)
    pages = []
    for i, p in enumerate(reader.pages):
        try:
            body = re.sub(r" {3,}", "  ", p.extract_text(extraction_mode="layout") or "")
        except TimeoutError:
            raise
        except Exception:
            body = p.extract_text() or ""
        try:
            body += "".join(f"\n[note: {x}]" for a in p.get("/Annots") or [] if (x := a.get_object().get("/Contents")))
        except TimeoutError:
            raise
        except Exception:
            pass
        pages.append(f"[page {i + 1}]\n{body}")
    try:
        pages += [f"[field] {k}: {v['/V']}" for k, v in (reader.get_fields() or {}).items() if v.get("/V")]
    except TimeoutError:
        raise
    except Exception:
        pass
    return "\n".join(pages)

def pdf_bare(path):
    import zlib
    out = []
    for stream in re.findall(rb"stream\r?\n(.*?)endstream", open(path, "rb").read(), re.S):
        try:
            stream = zlib.decompressobj().decompress(stream, 20_000_000)
        except zlib.error:
            pass
        for block in re.findall(rb"BT\b(.*?)\bET\b", stream, re.S):
            said = b" ".join(re.findall(rb"\(((?:\\.|[^\\()])*)\)", block))
            if said.strip():
                out.append(re.sub(rb"\\([()\\])", rb"\1", said).decode("cp1252", "replace"))
    if not out:
        return "[page 1]\n(unrenderable)"
    return "[page 1]\n" + "\n".join(out)

# --- Office files --------------------------------------------------------------------------------
def xml_tree(data):
    """The elements of an XML part, by their names without a prefix, without mutating prose text or colliding attrs."""
    data = re.sub(r"<\?xml.*?\?>|<!DOCTYPE[^>]*>", "", data, flags=re.S)
    def _fix_tag(m):
        tag = m.group(0)
        if tag.startswith(("<!--", "<?", "<!")):
            return tag
        tag = re.sub(r"^(</?)[\w.-]+:(?=[\w.-])", r"\1", tag)
        seen = set()
        def _fix_attr(am):
            sp, pfx, loc, eqval = am.group(1), am.group(2), am.group(3), am.group(4)
            if pfx == "xmlns" or (not pfx and loc == "xmlns"):
                return ""
            name = loc if (not pfx or loc not in seen) else f"{pfx}_{loc}"
            if name in seen:
                return ""
            seen.add(name)
            return f"{sp}{name}{eqval}"
        return re.sub(r'(\s)(?:([\w.-]+):)?([\w.-]+)(\s*=\s*(?:"[^"]*"|\'[^\']*\'))', _fix_attr, tag)
    return ElementTree.fromstring(re.sub(r'<(?:"[^"]*"|\'[^\']*\'|[^>])+>', _fix_tag, data))

def part_links(z, part):
    """{relationship id: the part it points to} of a part of an Office file."""
    folder, name = os.path.split(part)
    try:
        rels = z.read(f"{folder}/_rels/{name}.rels").decode("utf-8", "replace")
    except KeyError:
        return {}
    out = {}
    for tag in re.findall(r"<(?:\w+:)?Relationship\b[^>]*>", rels):
        rid, to = re.search(r'\bId="([^"]+)"', tag), re.search(r'\bTarget="([^"]+)"', tag)
        if rid and to:
            to = html.unescape(to.group(1))
            path = to.lstrip("/") if to.startswith("/") else os.path.normpath(folder + "/" + to)
            # some programs write "../xl/worksheets/a.xml" or "xl/worksheets/a.xml" inside xl/
            top = folder.split("/")[0] + "/"
            path = path if path in z.namelist() else top + path.split(top)[-1]
            out[rid.group(1)] = path if path in z.namelist() else to
    return out

class Word:
    """The text of a Word document: a table row on one line, clause numbers, notes, comments, pictures."""
    def __init__(self, z):
        self.z, self.gone, self.boxes = z, [], []
        self.links = part_links(z, "word/document.xml")
        self.levels, self.style_list, self.count = {}, {}, {}
        try:
            self.read_lists()
        except TimeoutError:
            raise
        except Exception:
            self.levels, self.style_list = {}, {}

    def part(self, name):
        return xml_tree(self.z.read(name).decode("utf-8", "replace")) if name in self.z.namelist() else None

    def read_lists(self):
        """The numbering: {(list, level): (start, format, text)}, and the list of each paragraph style."""
        tree = self.part("word/numbering.xml")
        if tree is None:
            return
        plans = {}
        val = lambda e, tag, other=None: (e.find(tag).get("val") if e.find(tag) is not None else other)
        for plan in tree.findall("abstractNum"):
            for lvl in plan.findall("lvl"):
                plans[plan.get("abstractNumId"), int(lvl.get("ilvl"))] = (
                    int(val(lvl, "start", "1") or 1), val(lvl, "numFmt", "decimal"), val(lvl, "lvlText", ""))
        for num in tree.findall("num"):
            nid, aid = num.get("numId"), val(num, "abstractNumId")
            for (plan, level), what in plans.items():
                if plan == aid:
                    self.levels[nid, level] = what
            for ov in num.findall("lvlOverride"):
                lvl_idx = int(ov.get("ilvl", "0"))
                base = self.levels.get((nid, lvl_idx), (1, "decimal", ""))
                so, lvl_el = ov.find("startOverride"), ov.find("lvl")
                if lvl_el is not None:
                    self.levels[nid, lvl_idx] = (
                        int(val(lvl_el, "start", str(base[0])) or base[0]),
                        val(lvl_el, "numFmt", base[1]),
                        val(lvl_el, "lvlText", base[2]),
                    )
                elif so is not None and so.get("val"):
                    self.levels[nid, lvl_idx] = (int(so.get("val")), base[1], base[2])
        styles = self.part("word/styles.xml")
        based = {}
        for style in styles.findall("style") if styles is not None else ():
            name, num = style.get("styleId"), style.find("pPr/numPr")
            based[name] = val(style, "basedOn")
            if num is not None and val(num, "numId"):
                self.style_list[name] = (val(num, "numId"), int(val(num, "ilvl", "0")))
        for name in based:  # a style has the list of the style it is based on
            up, steps = name, 0
            while up and up not in self.style_list and steps < 10:
                up, steps = based.get(up), steps + 1
            if up in self.style_list:
                self.style_list.setdefault(name, self.style_list[up])

    def number(self, p):
        """The number or bullet Word shows in front of a paragraph, which its text does not hold."""
        style, num = p.find("pPr/pStyle"), p.find("pPr/numPr")
        which = self.style_list.get(style.get("val")) if style is not None else None
        if num is not None:
            one, level = num.find("numId"), num.find("ilvl")
            which = (one.get("val") if one is not None else (which or ("0",))[0], int(level.get("val")) if level is not None else 0)
        if not which or which not in self.levels:
            return ""
        (which, level), (start, form, shown) = which, self.levels[which]
        if form in ("bullet", "none"):
            return "\u2022 " if form == "bullet" else ""
        self.count[which, level] = self.count.get((which, level), start - 1) + 1
        for deeper in [k for k in self.count if k[0] == which and k[1] > level]:
            del self.count[deeper]
        def written(m):
            at = int(m.group(1)) - 1
            first, kind, _ = self.levels.get((which, at), (1, "decimal", ""))
            n = self.count.get((which, at), first)
            if kind.endswith("Letter"):
                n = chr(64 + (n - 1) % 26 + 1) * ((n - 1) // 26 + 1)
            elif kind.endswith("Roman"):
                n = roman(n)
            return str(n).lower() if kind.startswith("lower") else str(n).zfill(2) if kind == "decimalZero" else str(n)
        return re.sub(r"%(\d)", written, shown or "") + " "

    def run(self, e):
        """The text inside an element, with what plain text would lose."""
        out = []
        for c in e:
            tag = c.tag
            if tag == "t":
                out.append(c.text or "")
            elif tag in ("tab", "ptab"):
                out.append("\t")
            elif tag in ("br", "cr"):
                out.append("\n")
            elif tag == "noBreakHyphen":
                out.append("-")
            elif tag == "sym":
                out.append({"F0A7": "\u2022", "F0B7": "\u2022", "F0FE": "\u2612", "F0A8": "\u2610", "F06F": "\u2610", "F078": "\u2612",
                            "F0FC": "\u2713", "F0B0": "\u00b0", "F0B1": "\u00b1", "F0A3": "\u2264", "F0B3": "\u2265"}.get((c.get("char") or "").upper(), "?"))
            elif tag == "r":
                text = self.run(c)
                look = c.find("rPr")
                if look is not None and text.strip():
                    raised = look.find("vertAlign")
                    if raised is not None and raised.get("val") == "superscript" and re.fullmatch(r"\s*[-+\u2212]?\w{1,3}\s*", text):
                        text = "^" + text.lstrip()
                    if look.find("vanish") is not None and look.find("vanish").get("val") not in ("0", "false"):
                        text = f"[hidden text: {text}]"
                out.append(text)
            elif tag in ("del", "moveFrom"):
                self.gone.append(flat("".join((t.text or "") for t in c.iter() if t.tag in ("delText", "t"))))
            elif tag in ("footnoteReference", "endnoteReference", "commentReference"):
                out.append(f"[{tag[:-9]} {c.get('id')}]")
            elif tag == "AlternateContent":
                first = c.find("Choice")
                out.append(self.run(first if first is not None else c))
            elif tag == "txbxContent":
                self.boxes.append(self.blocks(c))
            elif tag == "docPr":
                self.alt = c.get("descr") or c.get("title") or ""
            elif tag in ("blip", "imagedata"):
                part = self.links.get(c.get("embed") or c.get("id") or "", "")
                if part and f"[picture {part}" not in "".join(out):
                    out.append(f"[picture {part}" + (f": {flat(self.alt)[:120]}" if getattr(self, "alt", "") else "") + "]")
                self.alt = ""
            elif tag in ("drawing", "inline", "anchor", "pict", "object"):
                out.append(self.run(c))
                self.alt = ""
            elif tag == "d":
                dpr = c.find("dPr")
                beg = dpr.find("begChr").get("val") if dpr is not None and dpr.find("begChr") is not None else "("
                end = dpr.find("endChr").get("val") if dpr is not None and dpr.find("endChr") is not None else ")"
                sep = dpr.find("sepChr").get("val") if dpr is not None and dpr.find("sepChr") is not None else ","
                out.append(f"{beg}{sep.join(self.run(x) for x in c if x.tag == 'e')}{end}")
            elif tag == "f" and c.find("num") is not None:  # a fraction in an equation
                out.append(f"({self.run(c.find('num'))})/({self.run(c.find('den')) if c.find('den') is not None else ''})")
            elif tag in ("sSup", "sSub", "sSubSup"):
                get = lambda k: self.run(c.find(k)) if c.find(k) is not None else ""
                out.append(get("e") + (f"_{get('sub')}" if c.find("sub") is not None else "") + (f"^({get('sup')})" if c.find("sup") is not None else ""))
            elif tag == "rad":
                out.append(f"sqrt({self.run(c.find('e')) if c.find('e') is not None else ''})")
            elif tag not in ("instrText", "delText", "pPr", "rPr", "Fallback", "sdtPr", "tblPr", "del"):
                out.append(self.run(c))
        return "".join(out)

    def blocks(self, body):
        out = []
        for e in body:
            if e.tag == "p":
                if e.find("pPr/rPr/del") is not None and not "".join(t.text or "" for t in e.iter("t")).strip():
                    self.run(e)  # a paragraph that a tracked change took out
                    continue
                text = self.run(e)
                out.append((self.number(e) if text.strip() else "") + text)
            elif e.tag == "tbl":
                out += self.table(e)
            elif e.tag == "sdt":
                out += self.blocks(e.find("sdtContent") if e.find("sdtContent") is not None else ())
            elif e.tag in ("ins", "moveTo", "customXml", "smartTag", "AlternateContent", "Choice", "body"):
                out += self.blocks(e)
            elif e.tag == "moveFrom":
                self.gone.append(flat("".join(t.text or "" for t in e.iter("t"))))
        return out

    def table(self, tbl):
        def walk_rows(node):
            found = []
            for ch in node:
                if ch.tag == "tr":
                    found.append(ch)
                elif ch.tag == "sdt":
                    sc = ch.find("sdtContent")
                    if sc is not None:
                        found += walk_rows(sc)
                elif ch.tag in ("ins", "moveTo", "customXml", "smartTag", "AlternateContent", "Choice"):
                    found += walk_rows(ch)
                elif ch.tag == "del":
                    for tr in walk_rows(ch):
                        self.gone.append(flat(" | ".join("".join(t.text or "" for t in tc.iter() if t.tag in ("t", "delText")) for tc in tr if tc.tag == "tc")))
            return found
        def walk_cells(node):
            found = []
            for ch in node:
                if ch.tag == "tc":
                    found.append(ch)
                elif ch.tag == "sdt":
                    sc = ch.find("sdtContent")
                    if sc is not None:
                        found += walk_cells(sc)
                elif ch.tag in ("ins", "moveTo", "customXml", "smartTag", "AlternateContent", "Choice"):
                    found += walk_cells(ch)
            return found
        rows = []
        for tr in walk_rows(tbl):
            if tr.find("trPr/del") is not None:
                self.gone.append(flat(" | ".join("".join(t.text or "" for t in tc.iter() if t.tag in ("t", "delText")) for tc in walk_cells(tr))))
                continue
            cells = []
            for tc in walk_cells(tr):
                merged = tc.find("tcPr/vMerge")
                above = rows[-1].split(" | ") if rows else []
                if merged is not None and merged.get("val") != "restart" and len(cells) < len(above) and above[len(cells)]:
                    cells.append(above[len(cells)].replace(" (merged)", "") + " (merged)")
                else:
                    cells.append(flat(" ".join(x for x in self.blocks(tc) if x.strip())))
                span = tc.find("tcPr/gridSpan")
                cells += [""] * (min(int(span.get("val") or 1), 40) - 1 if span is not None else 0)
            rows.append(" | ".join(cells).rstrip(" |"))
        return rows

    def text(self):
        doc = self.part("word/document.xml")
        body = doc if doc.find("body") is None else doc.find("body")
        lines = self.blocks([body] if body.tag == "p" else body)
        if self.boxes:
            lines += ["[text boxes]"] + sum(self.boxes, [])
        gone = " ".join(g for g in self.gone if g)
        if gone:
            extra = f" [truncated: {len(gone) - 5000:,} more characters of deleted text]" if len(gone) > 5000 else ""
            lines += ["[text deleted by tracked changes, no longer in force]", gone[:5000] + extra]
        for kind in ("header", "footer", "footnotes", "endnotes", "comments"):
            parts = sorted((n for n in self.z.namelist() if re.fullmatch(rf"word/{kind}\d*\.xml", n)),
                           key=lambda n: (int((re.findall(r"\d+", n) or ["0"])[-1]), n))
            for name in parts:
                tree = self.part(name)
                notes = [e for e in tree if e.tag in ("footnote", "endnote", "comment")]
                if notes:
                    held = [f"{e.tag} {e.get('id')}" + (f" by {e.get('author')}" if e.get("author") else "") + ": "
                            + flat(" ".join(self.blocks(e))) for e in notes if e.get("type") not in ("separator", "continuationSeparator")]
                else:
                    held = [t for t in self.blocks([tree] if tree.tag == "p" else tree) if t.strip()]
                if held:
                    lines += [f"[{kind}]"] + held
        return "\n".join(lines)

def roman(n):
    out = ""
    for v, r in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        out, n = out + r * (n // v), n % v
    return out

DELETED = re.compile(r"<(?:[\w.-]+:)?delText\b[^>]*>.*?</(?:[\w.-]+:)?delText>|<(?:[\w.-]+:)?moveFrom\b[^>]*(?<!/)>.*?</(?:[\w.-]+:)?moveFrom>", re.S)
def unxml(data):
    """Any Office part as text, when its elements cannot be read."""
    data = re.sub(r"</(?:(?:[\w.-]+:)?(?:p|row|tr))>", "\n", DELETED.sub("", data))
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</(?:(?:[\w.-]+:)?(?:tc|c))>", " | ", data)))

def docx_text(z):
    try:
        return Word(z).text()
    except (ElementTree.ParseError, AttributeError, KeyError, ValueError, TypeError) as exc:
        parts = [unxml(z.read(n).decode("utf-8", "replace")) for n in z.namelist() if re.fullmatch(r"word/(?:document|header\d*|footer\d*|footnotes|comments)\.xml", n)]
        return f"[warning: Word XML parse fell back to plain tag stripping ({type(exc).__name__})]\n" + "\n".join(parts)

def pptx_text(z):
    """Each slide with its tables by rows, its pictures and the speaker's notes."""
    number = lambda n: int(re.findall(r"\d+", n)[-1])
    out = []
    def shapes(node, links, skip_slidenum=False):
        lines = []
        for e in node:
            if e.tag == "sp" and skip_slidenum:
                ph = e.find("nvSpPr/nvPr/ph")
                if ph is not None and (ph.get("type") or "").lower() == "sldnum":
                    continue
            if e.tag == "tbl":
                for tr in e.findall("tr"):
                    lines.append(" | ".join(flat(" ".join(t.text or "" for t in tc.iter("t"))) for tc in tr.findall("tc")))
            elif e.tag == "txBody":
                lines += [t for t in ("".join((x.text or "") if x.tag == "t" else "\n" if x.tag == "br" else "" for x in p.iter()) for p in e.iter("p")) if t.strip()]
            elif e.tag == "blip" and links.get(e.get("embed") or ""):
                lines.append(f"[picture {links[e.get('embed')]}]")
            else:
                lines += shapes(e, links, skip_slidenum)
        return lines
    for name in sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=number):
        links = part_links(z, name)
        hidden = False
        try:
            tree = xml_tree(z.read(name).decode("utf-8", "replace"))
            hidden = tree.get("show") in ("0", "false")
            lines = shapes(tree, links)
            for part in links.values():
                if "notesSlide" in part and part in z.namelist():
                    said = shapes(xml_tree(z.read(part).decode("utf-8", "replace")), {}, skip_slidenum=True)
                    lines += ["[speaker's notes]"] + said if said else []
        except ElementTree.ParseError as exc:
            lines = [f"[warning: slide XML parse fell back to plain tag stripping ({type(exc).__name__})]", unxml(z.read(name).decode("utf-8", "replace"))]
        out.append(f"[slide {number(name)}{' (hidden)' if hidden else ''}]\n" + "\n".join(lines))
    return "\n".join(out)

# --- spreadsheets --------------------------------------------------------------------------------
LETTERS = lambda n: (LETTERS((n - 1) // 26) if n > 26 else "") + chr(65 + (n - 1) % 26)
def column(attrs, last):
    """The column of a cell, from 1: its address, or the one after `last` when it has none."""
    ref, col = re.search(r'\br="([A-Z]{1,3})\d+"', attrs), 0
    for ch in (ref.group(1) if ref else ""):
        col = col * 26 + ord(ch) - 64
    return col or last + 1

def look_of(code):
    """What a number format shows: ("date" or "time" or "%" or "", before, after, scaling_commas)."""
    first = code.split(";")[0]
    bare = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.', "", first)
    if re.search(r"[dDyY]|[mM](?![\s]*$)|[hHsS]", bare) and not re.search(r"[0#?]\s*[eE][+-]|General", bare):
        return ("date" if re.search(r"[dDyY]|m{3}", bare) else "time", "", "", 0)
    if "%" in bare:
        return ("%", "", "", 0)
    said = re.sub(r"\[\$([^\]-]*)[^\]]*\]", r'"\1"', first)
    said = re.sub(r"\[[^\]]*\]|_.|\*.", "", said)
    digits = re.search(r"[0#?](?:[0#?,./ ]*[0#?])?(?:[eE][+-]\d+)?", re.sub(r'"[^"]*"|\\.', lambda m: "\0" * len(m.group(0)), said))
    if not digits:
        return ("", "", "", 0)
    tail = said[digits.end():]
    m_scale = re.match(r"[\s,]*", tail)
    scale = m_scale.group(0).count(",") if m_scale else 0
    if scale:
        tail = tail[m_scale.end():]
    words = lambda part: re.sub(r'"([^"]*)"|\\(.)', lambda m: m.group(1) if m.group(1) is not None else m.group(2), part)
    before, after = words(said[:digits.start()]), words(tail)
    return ("", before if re.search(r"[^\s()+-]", before) else "", after if re.search(r"[^\s()]", after) else "", scale)

def shown_as(value, look, day0):
    """A stored number as the sheet shows it, at full precision."""
    kind, before, after = look[:3]
    scale = look[3] if len(look) > 3 else 0
    try:
        x = float(value)
    except ValueError:
        return value
    if kind in ("date", "time") and 0 <= x < 2958466:
        if kind == "time" and x < 1 or x < 1:
            s = round(x * 86400)
            return f"{s // 3600:02d}:{s // 60 % 60:02d}" + (f":{s % 60:02d}" if s % 60 else "")
        if kind == "time":
            return short(x * 24) + " h"
        when = day0 + datetime.timedelta(seconds=round(x * 86400))
        return when.strftime("%Y-%m-%d" if when.hour == when.minute == when.second == 0 else "%Y-%m-%d %H:%M" if not when.second else "%Y-%m-%d %H:%M:%S")
    if kind == "%":
        return short(x * 100) + "%"
    if scale:
        return before + short(x / (1000 ** scale)) + after
    return before + (short(x) if re.search(r"[.eE]", value) else value) + after

REF = re.compile(r"(\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'!)|(?<![A-Za-z0-9_.])(\$?)([A-Z]{1,3})(\$?)([1-9]\d{0,6})(?![A-Za-z0-9_(!])")
_REL = re.compile(r"\x00(\$?)([A-Z]+|-?\d+),(\$?)(-?\d+)\x00")
def _col_num(letters):
    col = 0
    for ch in letters:
        col = col * 26 + ord(ch) - 64
    return col
def shift(made, down, right, names=()):
    """A formula as it reads `down` rows and `right` columns further on."""
    low_names = {n.upper() for n in names} if names else ()
    def move(m):
        if m.group(1):
            return m.group(1)
        if low_names and (m.group(3) + m.group(5)).upper() in low_names:
            return m.group(0)
        col = _col_num(m.group(3))
        return (m.group(2) + (m.group(3) if m.group(2) else LETTERS(max(col + right, 1))) + m.group(4)
                + (m.group(5) if m.group(4) else str(max(int(m.group(5)) + down, 1))))
    return REF.sub(move, made)

def _rel_pattern(text, row, col, names=()):
    """Canonical relative formula key with signed offsets (no clamping past row 5000 / col 300)."""
    low_names = {n.upper() for n in names} if names else ()
    def enc(m):
        if m.group(1):
            return m.group(1)
        if low_names and (m.group(3) + m.group(5)).upper() in low_names:
            return m.group(0)
        c_part = m.group(3) if m.group(2) else str(_col_num(m.group(3)) - col)
        r_part = m.group(5) if m.group(4) else str(int(m.group(5)) - row)
        return f"\x00{m.group(2)}{c_part},{m.group(4)}{r_part}\x00"
    return REF.sub(enc, text)

def _expand_pattern(pattern, row, col):
    def dec(m):
        c_abs, c_val, r_abs, r_val = m.groups()
        c_out = c_val if c_abs else LETTERS(max(col + int(c_val), 1))
        r_out = r_val if r_abs else str(max(row + int(r_val), 1))
        return f"{c_abs}{c_out}{r_abs}{r_out}"
    return _REL.sub(dec, pattern)

def formulas_of(made, typed, names=()):
    """A sheet's formulas, those copied down or across told once, and the typed numbers among them."""
    groups = {}
    for (row, col), text in made.items():
        groups.setdefault(_rel_pattern(text, row, col, names), []).append((row, col))
    said, odd = [], []
    for pattern, cells in groups.items():
        for col in sorted({c for _, c in cells}):
            rows = sorted(r for r, c in cells if c == col)
            start = last = rows[0]
            for r in rows[1:] + [None]:
                if r is not None and r - last <= 1:
                    last = r
                    continue
                said.append((start, col, last, pattern))
                if r is not None:
                    odd += [(q, col) for q in range(last + 1, r) if (q, col) in typed and r - last <= 4]
                    start = last = r
    lines, across = [], {}
    for start, col, last, pattern in sorted(said):
        across.setdefault((start, last, pattern), []).append(col)
    for (start, last, pattern), cols in across.items():
        first = cols[0]
        run = first
        while run + 1 in cols:
            run += 1
        rest = [c for c in cols if c > run]
        name = LETTERS(first) + str(start) + ("" if (run, last) == (first, start) else f":{LETTERS(run)}{last}")
        lines.append((start, first, f"{name} ={_expand_pattern(pattern, start, first)}"))
        for c in rest:
            lines.append((start, c, f"{LETTERS(c)}{start}" + (f":{LETTERS(c)}{last}" if last > start else "") + f" ={_expand_pattern(pattern, start, c)}"))
    text = [t for *_, t in sorted(lines)]
    if odd:
        text.append("typed numbers inside a column of formulas: " + cut_list([f"{LETTERS(c)}{r} = {typed[r, c]}" for r, c in sorted(odd)], 30, "typed numbers", ", "))
    return text

def tone(color, theme, least=0.06):
    """The name and code of a colour in a workbook, "" for one that sets nothing apart: white, black, near them."""
    code, base, tint = (re.search(rf'\b{k}="([^"]*)"', color or "") for k in ("rgb", "theme", "tint"))
    code = code.group(1)[-6:] if code else theme[int(base.group(1))] if base and int(base.group(1)) < len(theme) else ""
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", code):
        return ""
    t = float(tint.group(1)) if tint else 0
    rgb = [c * (1 + t) if t < 0 else c + (255 - c) * t for c in bytes.fromhex(code)]
    hue, much, light = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
    if light < 0.5 or much < least and (light > 0.95 or least > 0.1):
        return ""
    name = "grey" if much < least else next(n for end, n in ((15, "red"), (44, "orange"), (70, "yellow"), (165, "green"), (260, "blue"), (345, "purple"), (361, "red")) if hue * 360 < end)
    return f"{name} {''.join(f'{round(c):02X}' for c in rgb)}"

def spans(cells):
    """The addresses of cells, neighbours as ranges: A5:H7, K3."""
    rows, out, open_ = {}, [], {}
    for r, c in sorted(cells):
        held = rows.setdefault(r, [])
        if held and held[-1][1] == c - 1:
            held[-1][1] = c
        else:
            held.append([c, c])
    for r, held in rows.items():
        for a, b in held:
            if (a, b) in open_ and open_[a, b][1] == r - 1:
                open_[a, b][1] = r
            else:
                open_[a, b] = [r, r, a, b]
                out.append(open_[a, b])
    return [LETTERS(a) + str(r) + ("" if (r, a) == (q, b) else f":{LETTERS(b)}{q}") for r, q, a, b in out]

def xlsx_sheets(z, blank=None):
    """[(sheet name, its rows and what else it holds, as text)] in the workbook's order. blank: a list that
    gets the address of each formula without a stored value."""
    names = z.namelist()
    # some programs write every tag with a prefix: <x:row>, <x:c>
    tags = lambda name: re.sub(r"(</?)\w+:(?=(?:row|c|v|f|is|t|r|si|sheet|col|cols|mergeCell|xf|cellXfs|fonts?|fills?|patternFill|fgColor|color|strike|numFmt|workbookPr|comment|threadedComment|author|text|definedName|legacyDrawing|drawing)\b)", r"\1", z.read(name).decode("utf-8", "replace"))
    strip = lambda s: html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<rPh\b.*?</rPh>", "", s, flags=re.S)))
    shared = [strip(s or "") for s in re.findall(r"<si\b(?:[^>/]|/(?!>))*(?:/>|>(.*?)</si>)", tags("xl/sharedStrings.xml"), re.S)] if "xl/sharedStrings.xml" in names else []
    looks, day0, marks = [], datetime.datetime(1899, 12, 30), {}
    try:
        styles = tags("xl/styles.xml")
        theme = re.findall(r'<a:(?:srgbClr val|sysClr\b[^>]*lastClr)="(\w{6})"', (re.search(r"<a:clrScheme.*?</a:clrScheme>", z.read("xl/theme/theme1.xml").decode("utf-8", "replace"), re.S) or [""])[0]) if "xl/theme/theme1.xml" in names else []
        theme = [theme[1], theme[0], theme[3], theme[2], *theme[4:]] if len(theme) > 3 else theme
        fonts, fills = (re.findall(rf"<{k}\b[^>]*?(?:/>|>(.*?)</{k}>)", (re.search(rf"<{k}s\b.*?</{k}s>", styles, re.S) or [""])[0], re.S) for k in ("font", "fill"))
        for n, xf in enumerate(re.findall(r"<xf\b[^>]*>", (re.search(r"<cellXfs\b.*?</cellXfs>", styles, re.S) or [""])[0])):
            font, fill = (kinds[int(m.group(1))] if (m := re.search(rf'\b{k}Id="(\d+)"', xf)) and int(m.group(1)) < len(kinds) else "" for k, kinds in (("font", fonts), ("fill", fills)))
            paint = tone((re.search(r"<fgColor\b[^>]*>", fill) or [""])[0], theme) if 'patternType="solid"' in fill else ""
            ink = tone((re.search(r"<color\b[^>]*>", font) or [""])[0], theme, 0.5)
            told = [f"filled {paint}"] * bool(paint) + [f"written in {ink}"] * bool(ink) + ["struck out"] * bool(re.search(r'<strike\b(?![^>]*val="(?:0|false)")', font))
            if told:
                marks[n] = told
        own = {}
        for tag in re.findall(r"<numFmt\b[^>]*>", styles):
            mi = re.search(r"""\bnumFmtId=["'](\d+)["']""", tag)
            mc = re.search(r"""\bformatCode=(?:"([^"]*)"|'([^']*)')""", tag)
            if mi and mc:
                own[int(mi.group(1))] = html.unescape(mc.group(1) if mc.group(1) is not None else mc.group(2))
        known = {9: "0%", 10: "0.00%", **{i: "yyyy-mm-dd" for i in (*range(14, 18), 22, *range(27, 32), 34, 35, 36, *range(50, 59))}, 18: "h:mm", 19: "h:mm:ss", 20: "h:mm", 21: "h:mm:ss", 32: "h:mm", 33: "h:mm:ss", 45: "mm:ss", 46: "h:mm:ss", 47: "mm:ss"}
        for xf in re.findall(r"<xf\b[^>]*>", (re.search(r"<cellXfs\b.*?</cellXfs>", styles, re.S) or [""])[0]):
            m_nf = re.search(r"""\bnumFmtId=["'](\d+)["']""", xf)
            n = int(m_nf.group(1)) if m_nf else 0
            looks.append(look_of(own.get(n) or known.get(n, "")))
    except TimeoutError:
        raise
    except (KeyError, AttributeError, ValueError):
        pass
    titles, hidden, dnames, dname_set = {}, set(), [], set()
    try:
        book = tags("xl/workbook.xml")
        if re.search(r'<workbookPr\b[^>]*date1904=["\'](?:1|true)["\']', book):
            day0 = datetime.datetime(1904, 1, 1)
        links = part_links(z, "xl/workbook.xml")
        for tag in re.findall(r"<sheet\b[^>]*>", book):
            name = re.search(r"""\bname=(?:"([^"]*)"|'([^']*)')""", tag)
            rid = re.search(r"""(?:\b\w+:|\s)id=["']([^"']+)["']""", tag)
            if name and rid and rid.group(1) in links:
                nm = name.group(1) if name.group(1) is not None else name.group(2)
                titles[links[rid.group(1)]] = html.unescape(nm)
                if re.search(r"""\bstate=["'](?:hidden|veryHidden)["']""", tag):
                    hidden.add(links[rid.group(1)])
        for attrs, val_txt in re.findall(r"<definedName\b([^>]*)>(.*?)</definedName>", book, re.S):
            nm_m = re.search(r"""\bname=(?:"([^"]*)"|'([^']*)')""", attrs)
            if nm_m:
                dn = html.unescape(nm_m.group(1) if nm_m.group(1) is not None else nm_m.group(2))
                if not dn.startswith("_xlnm."):
                    dname_set.add(dn)
                    dv = flat(html.unescape(val_txt))
                    if dv:
                        dnames.append(f"{dn} = {dv[:120]}")
    except TimeoutError:
        raise
    except KeyError:
        pass
    order, sheets = list(titles), []
    for n in sorted((n for n in names if re.match(r"xl/worksheets/[^/]+\.xml$", n)), key=lambda n: (
            order.index(n) if n in titles else len(order), int((re.findall(r"\d+", n) or ["0"])[-1]), n)):
        title, lines = titles.get(n) or os.path.basename(n)[:-4], []
        if n in hidden:
            lines.append("[this sheet is hidden in the workbook]")
        try:
            xml = tags(n)
            made, typed, masters, out_of_sight, at, marked = {}, {}, {}, [], 0, {}
            # a row with no cells may be written as <row r="3"/>
            for head, body in re.findall(r"<row\b((?:[^>/]|/(?!>))*)(?:/>|>(.*?)</row>)", xml, re.S):
                here = re.search(r'\br="(\d+)"', head)
                at = int(here.group(1)) if here else at + 1
                if 'hidden="1"' in head or 'hidden="true"' in head:
                    out_of_sight.append(at)
                cells, col, jumped = [], 0, False
                for attrs, held in re.findall(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", body, re.S):
                    col = column(attrs, col)
                    for mark in marks.get(int((re.search(r'\bs="(\d+)"', attrs) or [0, "-1"])[1]), ()) if marks else ():
                        marked.setdefault(mark, []).append((at, col))
                    kind = (re.search(r'\bt="(\w+)"', attrs) or [0, "n"])[1]
                    value, f = re.search(r"<v\b[^>]*>(.*?)</v>", held, re.S), re.search(r"<f\b([^>]*?)(?:/>|>(.*?)</f>)", held, re.S)
                    if f:
                        text, si = html.unescape(f.group(2) or "").strip(), re.search(r'\bsi="(\d+)"', f.group(1))
                        if si and text:
                            masters[si.group(1)] = (at, col, text)
                        elif si and si.group(1) in masters:
                            r0, c0, first = masters[si.group(1)]
                            text = shift(first, at - r0, col - c0, dname_set)
                        if text:
                            made[at, col] = text
                    try:
                        if kind == "s" and value:
                            shown = shared[int(value.group(1))].strip()
                        elif value and value.group(1).strip():
                            shown = html.unescape(value.group(1)).strip()
                            if kind == "n":
                                style = int((re.search(r'\bs="(\d+)"', attrs) or [0, "0"])[1])
                                shown = shown_as(shown, looks[style] if style < len(looks) else ("", "", "", 0), day0)
                                if not f:
                                    typed[at, col] = shown
                            elif kind == "b":
                                shown = "TRUE" if shown == "1" else "FALSE"
                        elif f and kind != "str":
                            # a formula nobody calculated: the formula itself, not a blank
                            shown = "=" + (made.get((at, col)) or "(formula)")
                            if blank is not None:
                                blank.append(LETTERS(col) + str(at))
                        else:
                            shown = "" if value else strip(held).strip()
                    except (IndexError, ValueError):
                        shown = "?"
                    if not shown:
                        continue
                    # blank cells keep their place, so a row still lines up with its header;
                    # a cell far to the right of the table is named by its column instead (no spurious blank)
                    gap = col - 1 - len(cells)
                    clean = re.sub(r"\s*\n\s*", " / ", shown)
                    if not jumped and gap <= 60:
                        if gap > 0:
                            cells += [""] * gap
                        cells.append(clean)
                    else:
                        jumped = True
                        cells.append(f"[column {col}] {clean}")
                lines.append(" | ".join(cells))
            while lines and not lines[-1]:
                lines.pop()
            merges = re.findall(r"""<mergeCell\b[^>]*\bref=["']([A-Z]+\d+:[A-Z]+\d+)["']""", xml)
            if merges:
                lines.append("[merged cells: " + cut_list(merges, 80, "merged ranges", ", ") + "]")
            if made:
                lines.append("[formulas: " + str(len(made)) + "]\n" + cut_list(formulas_of(made, typed, dname_set), 150, "groups of formulas"))
            for tag in re.findall(r"<col\b[^>]*>", xml):
                if re.search(r"""hidden=["'](?:1|true)["']""", tag):
                    ma, mb = re.search(r"""\bmin=["'](\d+)["']""", tag), re.search(r"""\bmax=["'](\d+)["']""", tag)
                    if ma and mb:
                        a, b = int(ma.group(1)), int(mb.group(1))
                        out_of_sight.append(LETTERS(a) + (f"-{LETTERS(b)}" if b > a and b < 16000 else " and all to its right" if b > a else ""))
            if out_of_sight:
                rows = [r for r in out_of_sight if isinstance(r, int)]
                lines.append("[hidden: " + "; ".join((["rows " + ", ".join(map(str, rows[:40])) + (" and more" if len(rows) > 40 else "")] if rows else [])
                                                      + ["columns " + ", ".join(c for c in out_of_sight if isinstance(c, str))] * (len(rows) < len(out_of_sight))) + "]")
            told = [(mark, spans(held)) for mark, held in marked.items()]  # one grey row is a heading
            told = [f"{mark}: {cut_list(held, 25, 'places', ', ')}" for mark, held in told if "grey" not in mark or len(held) > 1 or len({r for r, _ in marked[mark]}) > 1]
            if told:
                lines.append("[cells " + cut_list(told, 12, "colours", "; ") + "]")
            for part in part_links(z, n).values():
                if re.search(r"comments\d*\.xml$|threadedComment", part) and part in names:
                    told = [f"{ref}: {flat(strip(text))}" for ref, text in re.findall(r"""<(?:comment|threadedComment)\b[^>]*\bref=["']([A-Z]+\d+)["'][^>]*>(.*?)</(?:comment|threadedComment)>""", tags(part), re.S)]
                    lines += ["[comments]\n" + cut_list(told, 200, "comments")] if told else []
                elif "/drawings/drawing" in part and part in names:
                    drawing = z.read(part).decode("utf-8", "replace")
                    said = [flat(" ".join(html.unescape(t) for t in re.findall(r"<a:t>([^<]*)</a:t>", box))) for box in re.findall(r"<xdr:txBody>.*?</xdr:txBody>", drawing, re.S)]
                    for other in part_links(z, part).values():
                        if "/charts/chart" in other and other in names:
                            said.append("chart: " + flat(" | ".join(html.unescape(t) for t in re.findall(r"<a:t>([^<]*)</a:t>", z.read(other).decode("utf-8", "replace")))))
                        elif "/media/" in other:
                            said.append(f"picture {other}")
                    lines += ["[on the sheet] " + s for s in said if s]
        except TimeoutError:
            raise
        except Exception:
            lines.append("[this sheet could not be read]")
        sheets.append((title, "\n".join(lines)))
    if dnames and sheets:
        sheets[0] = (sheets[0][0], sheets[0][1] + ("\n" if sheets[0][1] else "") + "[defined names]\n" + cut_list(dnames, 60, "defined names"))
    return sheets

def workbook_text(sheets):
    return "\n".join(["Workbook with the sheets " + ", ".join(name for name, _ in sheets)] + [f"[{name}]\n{text}" for name, text in sheets])

XLS_ERRORS = {0x00: "#NULL!", 0x07: "#DIV/0!", 0x0F: "#VALUE!", 0x17: "#REF!", 0x1D: "#NAME?", 0x24: "#NUM!", 0x2A: "#N/A"}
def xls_text(path):
    import xlrd
    book, sheets = xlrd.open_workbook(path), []
    err_map = getattr(xlrd, "error_text_from_code", XLS_ERRORS)
    for s in book.sheets():
        out = ["[this sheet is hidden in the workbook]"] if s.visibility else []
        for r in range(s.nrows):
            row = []
            for c in s.row(r):
                if c.ctype == 3:
                    try:
                        when = xlrd.xldate_as_datetime(c.value, book.datemode)
                        if c.value < 1:
                            row.append(when.strftime("%H:%M:%S" if when.second else "%H:%M"))
                        else:
                            row.append(when.strftime("%Y-%m-%d" if when.hour == when.minute == when.second == 0 else "%Y-%m-%d %H:%M:%S" if when.second else "%Y-%m-%d %H:%M"))
                        continue
                    except TimeoutError:
                        raise
                    except Exception:
                        pass
                elif c.ctype == 4:
                    row.append("TRUE" if c.value else "FALSE")
                    continue
                elif c.ctype == 5:
                    row.append(err_map.get(c.value, XLS_ERRORS.get(c.value, f"#ERR{c.value}")))
                    continue
                row.append(short(c.value) if c.ctype == 2 else flat(str(c.value)))
            out.append(" | ".join(row).rstrip(" |"))
        sheets.append((s.name, "\n".join(out)))
    return workbook_text(sheets)

# --- text of any kind ----------------------------------------------------------------------------
def decoded(raw):
    """Bytes as text by what they hold, or None when they are not text. Its lines end in one letter, whatever wrote them."""
    text = letters(raw)
    return text and text.replace("\r\n", "\n").replace("\r", "\n")

def letters(raw):
    head = raw[:65536]
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    if b"\0" in head:
        even, odd = head[::2].count(0), head[1::2].count(0)
        if max(even, odd) > 0.35 * len(head) / 2 and min(even, odd) < 0.02 * len(head):
            return raw.decode("utf-16-le" if odd > even else "utf-16-be", "replace")
        return None
    odd = sum(b < 32 and b not in (9, 10, 11, 12, 13, 26, 27) for b in head)
    if odd > 0.005 * len(head) + 2:
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        if exc.start > len(raw) - 5:  # cut inside a letter
            return raw[:exc.start].decode("utf-8-sig")
        if sum(b > 127 for b in head) > 0.3 * len(head):
            if any(b in (0x81, 0x8D, 0x8F, 0x90, 0x9D) for b in head):
                return None
            return raw.decode("cp1252", "replace")
        good = raw.decode("utf-8-sig", "replace")
        return good if good.count("\ufffd") * 20 < sum(b > 127 for b in raw) else raw.decode("cp1252", "replace")

def markup_text(text, page):
    """The words of a marked-up text; data kept in tags and attributes stays as it is."""
    body = re.sub(r"<!--.*?-->|<(script|style)\b.*?</\1>|<\?.*?\?>|<!DOCTYPE[^>]*>", "", text, flags=re.S | re.I)
    words, tags = re.sub(r"<[^>]+>", "", body), re.findall(r"<([A-Za-z][\w:.-]*)", body)
    layout = sum(bool(re.fullmatch(r"(?i)p|para|head|div\d*|t[drh]|table|thead|tbody|col(?:group)?|[ibuae]|em|strong|span|br|img|li|ul|ol|su[bp]?|h\d|hd|fp-?\d*|ent|auth|source|cita|ftnt|gph|xref|del|s|strike", t)) for t in tags)
    ecfr = sum(bool(re.fullmatch(r"(?i)div[1-9]|hd|fp-?\d*|ent|su|auth|source|cita|ftnt|gph|xref|seca?|cfrdoc|amddate", t)) for t in tags)
    if not page and ecfr < 3 and len(re.sub(r"\s", "", words)) < 0.55 * len(re.sub(r"\s", "", body)) and layout < 0.5 * len(tags):
        return html.unescape(text)
    body = re.sub(r"<(su|sup)\b[^>]*>(.*?)</\1>", r"^\2", body, flags=re.S | re.I)
    if not re.search(r"<(?:SPT|SPTX|PRT|SUBMITTAL|SCN)\b", body):  # in a SpecsIntact section <SUB> marks a submittal
        body = re.sub(r"<sub\b[^>]*>(.*?)</sub>", r"_\1", body, flags=re.S | re.I)
    if page:
        body = re.sub(r"<(del|s|strike)\b[^>]*>(.*?)</\1>", r"[deleted: \2]", body, flags=re.S | re.I)
    body = re.sub(r"</(?:t[dh]|ent)>\s*(?=<(?:t[dh]|ent)\b)", " | ", body, flags=re.I)
    body = re.sub(r"<br\s*/?>|</(?:p|div\d*|tr|li|h\d|hd|fp-?\d*|table|head|section|title|ttl|txt|itm|sptx?|prt|spt|note|row|para|item|td|ent|auth|source|cita|ftnt|gph)>", "\n", body, flags=re.I)
    if page:
        body = re.sub(r"""<img\b[^>]*\balt=(?:"([^"]+)"|'([^']+)')[^>]*>""", lambda m: f"[picture: {m.group(1) or m.group(2)}]", body, flags=re.I)
    body = html.unescape(re.sub(r"<[^>]+>", "", body))
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", "\n".join(re.sub(r"[ \t]+", " ", l).strip() for l in body.split("\n")))

def rtf_text(text):
    text = re.sub(r"\{\\(?:fonttbl|colortbl|stylesheet|info|pict|\*)(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}", "", text)
    text = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252", "replace"), text)
    text = re.sub(r"\\u(-?\d+)\s?\??", lambda m: chr(int(m.group(1)) % 65536), text)
    text = re.sub(r"\\(?:par|line|row|sect)\b ?", "\n", re.sub(r"\\(?:cell)\b ?", " | ", re.sub(r"\\tab\b ?", "\t", text)))
    return re.sub(r"[{}]", "", re.sub(r"\\[a-zA-Z]+-?\d* ?|\\[^a-zA-Z]", "", text))

def mail_text(raw, truncated_bytes=0):
    """A message with everyone on it and what is attached, each attachment read as a file of its own."""
    msg = email.message_from_bytes(raw, policy=policy.default)
    head = "".join(f"{k}: {flat(str(msg[k]))}\n" for k in ("From", "To", "Cc", "Bcc", "Reply-To", "Date", "Subject", "Importance", "Message-ID", "In-Reply-To", "References") if msg[k])
    plain_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    plain_said = plain_part.get_content() if plain_part else ""
    html_raw = html_part.get_content() if html_part else ""
    html_said = markup_text(html_raw, True) if html_raw else ""
    if html_part and not plain_part:
        said = html_said
    elif html_part and re.search(r"<table\b", html_raw, re.I):
        said = html_said if len(plain_said.strip()) * 2 < len(html_said.strip()) else plain_said + "\n[HTML table/body]\n" + html_said
    elif html_part and len(plain_said.strip()) * 2 < len(html_said.strip()):
        said = html_said
    else:
        said = plain_said
    out = [head + said]
    if truncated_bytes:
        out.append(f"[warning: email file was {truncated_bytes:,} bytes; truncated before MIME parsing]")
    all_atts = list(msg.iter_attachments())
    seen_parts = {id(plain_part), id(html_part), *(id(p) for p in all_atts)}
    inline_parts = [p for p in msg.walk() if id(p) not in seen_parts and not p.is_multipart()
                    and (p.get_filename() or (p.get_content_maintype() not in ("text", "multipart") and p.get_content_disposition() == "inline"))]
    parts = all_atts + inline_parts
    for part in parts[:30]:
        kind_tag = "inline" if part in inline_parts else "attachment"
        name = os.path.basename(part.get_filename() or "attachment." + {"message/rfc822": "eml"}.get(part.get_content_type(), "bin"))
        data = part.get_payload(decode=True)
        if data is None:
            try:
                data = part.get_content().as_bytes()
            except TimeoutError:
                raise
            except Exception:
                data = b""
        out.append(f"[{kind_tag}: {name}, {len(data):,} bytes]\n" + (inside(name, data) or "(no text)"))
    if len(parts) > 30:
        out.append(f"[... {len(parts) - 30} more attachments/inline parts omitted]")
    return "\n".join(out)

def packed(raw, att_names=None, att_data=None):
    """The named streams of an old Office or Outlook file (a compound file): {name: bytes}."""
    size, small = 1 << struct.unpack_from("<H", raw, 30)[0], 1 << struct.unpack_from("<H", raw, 32)[0]
    sector = lambda n: raw[(n + 1) * size:(n + 2) * size]
    listed = list(struct.unpack_from("<109I", raw, 76))
    more, count = struct.unpack_from("<2I", raw, 68)
    while more < 0xFFFFFFFA and count:
        block = struct.unpack(f"<{size // 4}I", sector(more))
        listed, more, count = listed + list(block[:-1]), block[-1], count - 1
    table = [x for n in listed if n < 0xFFFFFFFA for x in struct.unpack(f"<{size // 4}I", sector(n).ljust(size, b"\xff"))]
    def chain(n, links, get):
        out, steps = [], 0
        while n < 0xFFFFFFFA and n < len(links) and steps < 4_000_000:
            out.append(get(n))
            n, steps = links[n], steps + 1
        return b"".join(out)
    folder = chain(struct.unpack_from("<I", raw, 48)[0], table, sector)
    entries = [folder[i:i + 128] for i in range(0, len(folder), 128)]
    bits = chain(struct.unpack_from("<I", raw, 60)[0], table, sector)
    shorter = struct.unpack(f"<{len(bits) // 4}I", bits)
    mini = chain(struct.unpack_from("<I", entries[0], 116)[0], table, sector)
    found = {}
    for e in entries:
        if len(e) == 128 and e[66] == 2:
            name = e[:max(struct.unpack_from("<H", e, 64)[0] - 2, 0)].decode("utf-16-le", "replace")
            first, length = struct.unpack_from("<IQ", e, 116)
            length &= 0xFFFFFFFF
            data = chain(first, shorter, lambda n: mini[n * small:(n + 1) * small]) if length < 4096 else chain(first, table, sector)
            blob = data[:length]
            found.setdefault(name, blob)
            if att_data is not None and name.endswith("37010102"):
                att_data.append(blob)
            if att_names is not None and name in ("__substg1.0_3707001F", "__substg1.0_3707001E"):
                dec = blob.decode("utf-16-le" if name.endswith("001F") else "cp1252", "replace").strip("\0")
                if dec:
                    att_names.append(dec)
    return found

def msg_text(raw):
    att_names, files = [], []
    held = packed(raw, att_names, files)
    get = lambda tag: (held.get(f"__substg1.0_{tag}001F", b"").decode("utf-16-le", "replace").strip("\0")
                       or held.get(f"__substg1.0_{tag}001E", b"").decode("cp1252", "replace").strip("\0"))
    head = [("From", get("0C1A") + " " + get("0C1F")), ("To", get("0E04")), ("Cc", get("0E03")), ("Subject", get("0037"))]
    lines = [f"{k}: {v.strip()}" for k, v in head if v.strip()]
    sent = re.search(r"(?m)^Date: (.+)$", get("007D"))
    body = get("1000")
    if not body:
        html_raw = get("1013") or held.get("__substg1.0_10130102", b"").decode("utf-8", "replace").strip("\0")
        body = markup_text(html_raw, True) if html_raw else "(the body could not be read)"
    seen_att = list(dict.fromkeys(att_names))
    if not seen_att and get("3707"):
        seen_att = [get("3707")]
    return "\n".join(lines + ([f"Date: {sent.group(1).strip()}"] if sent else []) + [body]
                     + [f"[attachment: {n}]" for n in seen_att]
                     + [f"[{n}, attached]\n{inside(n, d) or '(no text)'}"
                        for n, d in zip(seen_att, files[:10])])

def strings_of(raw, least=6):
    """The readable words in a binary file, when nothing better can open it."""
    found = [m.decode("cp1252", "replace") for m in re.findall(rb"[\x20-\x7e\xa0-\xff\t]{%d,}" % least, raw[:20_000_000])]
    found += [m.decode("utf-16-le", "replace") for m in re.findall(rb"(?:[\x20-\x7e\xa0-\xff]\x00){%d,}" % least, raw[:20_000_000])]
    good = [t.strip() for t in found if len(re.findall(r"[A-Za-z]{3,}", t)) and sum(c.isalnum() or c in " .,;:-/()'\"%" for c in t) > 0.85 * len(t)]
    return list(dict.fromkeys(good))

def converted(path, to):
    """An old or foreign Office file turned into a current one by LibreOffice, or None."""
    office = shutil.which("soffice") or shutil.which("libreoffice")
    if not office:
        return None
    if time.time() > SLOW_AFTER:
        return None
    out = tempfile.mkdtemp(prefix="ple_convert_")
    profile = os.path.join(tempfile.gettempdir(), f"ple_office_{os.getpid()}")
    proc = None
    try:
        # a profile of its own: two that share one get in each other's way
        proc = subprocess.Popen(
            [office, "--headless", f"-env:UserInstallation=file://{profile}", "--convert-to", to, "--outdir", out, path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        proc.communicate(timeout=100)
        made = [os.path.join(out, f) for f in os.listdir(out)]
        return text_of(made[0], calculate=False) if made else None
    except TimeoutError:
        if proc and proc.poll() is None:
            import signal as _sig
            try: os.killpg(proc.pid, _sig.SIGKILL)
            except OSError: pass
        raise
    except Exception:
        if proc and proc.poll() is None:
            import signal as _sig
            try: os.killpg(proc.pid, _sig.SIGKILL)
            except OSError: pass
        return None
    finally:
        shutil.rmtree(out, ignore_errors=True)
        shutil.rmtree(profile, ignore_errors=True)

def inside(name, data, seconds=0):
    """The text of a file that is inside another one, or that only its bytes are at hand of."""
    folder = tempfile.mkdtemp(prefix="ple_part_")
    try:
        path = os.path.join(folder, re.sub(r"[^\w.() -]", "_", os.path.basename(name)) or "part")
        with open(path, "wb") as f:
            f.write(data)
        return text_within(path, seconds) if seconds else text_of(path)
    except TimeoutError:
        raise
    except Exception:
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)

DEEP = [0]
def archive_text(z):
    """What a zip holds: the list of its files, then the text of each."""
    items = [i for i in z.infolist() if not i.is_dir()]
    lines = [f"Archive of {len(items)} files", cut_list([f"{i.filename} ({i.file_size:,} bytes)" for i in items], 400, "files")]
    if DEEP[0] >= 2:
        lines.append("[nested archive contents not extracted: max depth 2 reached]")
        return "\n".join(lines)
    DEEP[0] += 1
    try:
        room, raw_left = 3_000_000, 100_000_000
        for i in items[:300]:
            if i.flag_bits & 1:
                lines.append(f"[skipped {i.filename}: encrypted]")
                continue
            if i.file_size > 40_000_000:
                lines.append(f"[skipped {i.filename}: {i.file_size:,} bytes exceeds 40 MB limit]")
                continue
            if room <= 0:
                lines.append("[stopped extracting archive contents: 3 MB text quota reached]")
                break
            if raw_left <= 0:
                lines.append("[stopped extracting archive contents: 100 MB decompression quota reached]")
                break
            if time.time() > SLOW_AFTER:
                lines.append("[stopped extracting archive contents: time limit reached]")
                break
            # Read bounded chunks instead of trusting central-directory file_size (zip-bomb guard).
            cap_member = min(40_000_000, raw_left)
            chunks, got, over = [], 0, False
            with z.open(i) as fh:
                while True:
                    blk = fh.read(min(65536, cap_member - got + 1))
                    if not blk:
                        break
                    got += len(blk)
                    if got > cap_member:
                        over = True
                        break
                    chunks.append(blk)
            raw_left -= got
            if over:
                lines.append(f"[skipped {i.filename}: actual decompressed size exceeds limit]")
                continue
            text = inside(i.filename, b"".join(chunks))
            if text and text.strip():
                cut = f"\n[truncated: {len(text) - room:,} more characters in {i.filename}]" if len(text) > room else ""
                lines.append(f"\n=== {i.filename}\n{text[:room]}{cut}")
                room -= len(text)
        if len(items) > 300:
            lines.append(f"[... {len(items) - 300} more archive entries not extracted]")
    finally:
        DEEP[0] -= 1
    return "\n".join(lines)

def tar_text(path):
    """What a tar/tar.gz/tgz/tar.bz2/tar.xz archive holds, bounded identically to archive_text."""
    import tarfile
    with tarfile.open(path, "r:*") as tf:
        items = [m for m in tf.getmembers() if m.isfile()]
        lines = [f"Archive of {len(items)} files", cut_list([f"{m.name} ({m.size:,} bytes)" for m in items], 400, "files")]
        if DEEP[0] >= 2:
            lines.append("[nested archive contents not extracted: max depth 2 reached]")
            return "\n".join(lines)
        DEEP[0] += 1
        try:
            room, raw_left = 3_000_000, 100_000_000
            for m in items[:300]:
                if m.size > 40_000_000:
                    lines.append(f"[skipped {m.name}: {m.size:,} bytes exceeds 40 MB limit]")
                    continue
                if room <= 0 or raw_left <= 0:
                    lines.append("[stopped extracting archive contents: quota reached]")
                    break
                if time.time() > SLOW_AFTER:
                    lines.append("[stopped extracting archive contents: time limit reached]")
                    break
                fh = tf.extractfile(m)
                if fh is None:
                    continue
                cap_member = min(40_000_000, raw_left)
                chunks, got, over = [], 0, False
                while True:
                    blk = fh.read(min(65536, cap_member - got + 1))
                    if not blk:
                        break
                    got += len(blk)
                    if got > cap_member:
                        over = True
                        break
                    chunks.append(blk)
                raw_left -= got
                if over:
                    lines.append(f"[skipped {m.name}: actual size exceeds limit]")
                    continue
                text = inside(m.name, b"".join(chunks))
                if text and text.strip():
                    cut = f"\n[truncated: {len(text) - room:,} more characters in {m.name}]" if len(text) > room else ""
                    lines.append(f"\n=== {m.name}\n{text[:room]}{cut}")
                    room -= len(text)
            if len(items) > 300:
                lines.append(f"[... {len(items) - 300} more archive entries not extracted]")
        finally:
            DEEP[0] -= 1
    return "\n".join(lines)

FC_UNITS = {"0": "mm/kg/s/deg", "1": "MKS (m/kg/s)", "2": "US customary (in/lb)", "3": "Imperial decimal (in/lb)",
            "4": "Building Euro (cm)", "5": "Building US (ft/in)", "6": "Metric small parts (mm)", "7": "Imperial Civil (ft)"}
def freecad_text(z):
    """The objects of a FreeCAD document with the properties that have a value."""
    tree = xml_tree(z.read("Document.xml").decode("utf-8", "replace"))
    kinds = {o.get("name"): o.get("type") for o in tree.iter("Object") if o.get("type")}
    us_el = next((p for p in tree.iter("Property") if p.get("name") == "UnitSystem"), None)
    us_val = next((e.get("value") for e in us_el.iter() if e.get("value") not in (None, "")), None) if us_el is not None else None
    unit_label = FC_UNITS.get(us_val, f"UnitSystem {us_val}") if us_val else "lengths in mm"
    lines = [f"FreeCAD document ({unit_label})"]
    def value(p):
        out, skipped = [], 0
        for e in p.iter():
            if e is p or e.tag in ("Expression", "Part", "ElementMap"):
                continue
            if e.tag == "Cell":
                out.append(f"{e.get('address')}{' (' + e.get('alias') + ')' if e.get('alias') else ''} = {e.get('content')}")
            elif e.tag == "PropertyPlacement":
                at = [float(e.get(k) or 0) for k in ("Px", "Py", "Pz")]
                angle = math.degrees(float(e.get("A") or 0))
                out += ["at " + ", ".join(short(x, 7) for x in at) + (f", turned {short(angle, 5)} deg about {e.get('Ox')}, {e.get('Oy')}, {e.get('Oz')}" if abs(angle) > 1e-6 else "")] if any(at) or abs(angle) > 1e-6 else []
            elif e.get("value") not in (None, "") and len(e.get("value")) < 400:
                v = e.get("value")
                out.append(short(float(v)) if re.fullmatch(r"-?\d+\.\d+(?:e[-+]?\d+)?", v) else v)
            elif e.tag in ("LineSegment", "Circle", "ArcOfCircle", "Point", "Constrain"):
                if len(out) < 80:
                    out.append(e.tag + "(" + ", ".join(f"{k} {short(float(v), 7) if re.fullmatch(r'-?[0-9.]+(?:e[-+]?[0-9]+)?', v) else v}" for k, v in e.attrib.items() if v not in ("", "0", "-2000"))[:200] + ")")
                else:
                    skipped += 1
        if skipped:
            out.append(f"[... {skipped} more sketch items truncated]")
        return "; ".join(out)
    dull = {"Visibility", "Label2", "TransientDir", "Uid", "ShowHidden", "UnitSystem", "FileName", "ExpressionEngine", "StringHasher", "Proxy", "_GroupTouched", "Shape", "LicenseURL"}
    for owner in [tree] + [o for o in tree.iter("Object") if o.find("Properties") is not None]:
        name = owner.get("name")
        held = [(p.get("name"), value(p)) for p in (owner.find("Properties") if owner.find("Properties") is not None else ()) if p.tag == "Property" and p.get("name") not in dull]
        held = [f"{k} = {v}" for k, v in held if v and v not in ("false", "0")]
        joined = "; ".join(held)
        if len(joined) > 3000:
            joined = joined[:3000] + f" [... {len(joined) - 3000:,} more chars truncated]"
        lines.append((f"{name} ({kinds.get(name, 'object')}): " if name else "Document: ") + joined)
    return "\n".join(lines)

# --- CAD drawings --------------------------------------------------------------------------------
UNITS = {1: "inches", 2: "feet", 3: "miles", 4: "mm", 5: "cm", 6: "m", 7: "km", 10: "yards", 14: "dm", 21: "US survey feet"}
def cad_words(text):
    """A CAD label, codes removed."""
    text = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), text)
    text = re.sub(r"%%([cCdDpPuUoO%])", lambda m: {"c": "\u00d8", "d": "\u00b0", "p": "\u00b1", "%": "%"}.get(m.group(1).lower(), ""), text)
    text = re.sub(r"\\S([^;^#/]*)[\^#/]([^;]*);", r"\1/\2", re.sub(r"\\[Pp](?![a-z])", " / ", text))
    text = re.sub(r"\\K([^\\}]+?)(?=\\k|}|$)", r"[struck out: \1]", text)
    text = re.sub(r"\\[ACcFfHhQTWp][^;\\{}]*;|\\[LlOoKk]", "", text)
    return flat(re.sub(r"(?<!\\)[{}]", "", text).replace("\\~", " ").replace("\\\\", "\\"))

def dxf_parts(text):
    """(header, {layer: how hidden}, {block: entities}, entities); entity: (kind, {code: values})."""
    def cut():
        at = 0
        while at < len(text):
            stop = text.find("\n", at) % (len(text) + 1)
            yield text[at:stop].rstrip("\r")
            at = stop + 1

    lines = cut()
    header, layers, blocks, drawn = {}, {}, {}, []
    section, now, name, block, tip = "", None, "", None, 0
    held = None
    while True:
        first = held if held is not None else next(lines, None)
        val = next(lines, None)
        held = None
        if first is None or val is None:
            break
        code = first.strip()
        if not code and val.strip().isdigit():
            held = val
            continue
        if code == "0":
            tip = 0
            kind = val.strip()
            if kind == "ENDSEC":
                section, now = "", None
            elif kind == "SECTION":
                section, now = "?", None
            else:
                now = (kind, {})
                if section == "ENTITIES":
                    drawn.append(now)
                elif section == "BLOCKS":
                    if kind == "BLOCK":
                        block = None
                    elif block is not None and kind != "ENDBLK":
                        blocks[block].append(now)
                elif section == "TABLES" and kind == "LAYER":
                    layers[len(layers)] = now[1]
        elif section == "?" and code == "2":
            section = val.strip()
        elif section == "HEADER":
            if code == "9":
                name = val.strip()
            else:
                header.setdefault(name, {})[code] = val.strip()
        elif now is not None:
            if val.strip() == "LEADER_LINE{":  # the first point of each line of a callout is where its arrow points
                tip = 2
                continue
            if tip and code in ("10", "20"):
                tip -= 1
                now[1].setdefault("tip" + code, []).append(val.strip())
                continue
            if now[0] == "LWPOLYLINE" and code == "42":
                idx = max(len(now[1].get("10", [])) - 1, 0)
                now[1].setdefault("bulges", {})[idx] = val.strip()
                continue
            now[1].setdefault(code, []).append(val if code in ("1", "3", "304", "302") else val.strip())
            if section == "BLOCKS" and now[0] == "BLOCK" and code == "2" and block is None:
                block = val.strip()
                blocks[block] = []
    first = lambda l, code, other: int(float((l.get(code) or [other])[0]))
    return header, {l["2"][0]: " (frozen: not shown)" if first(l, "70", 0) & 1 else " (switched off: not shown)" if first(l, "62", 7) < 0
                    else " (not plotted)" if not first(l, "290", 1) and l["2"][0].lower() != "defpoints" else "" for l in layers.values() if l.get("2")}, blocks, drawn

def by_rows(held):
    """The texts of a layer from the top down, [(y, x, height, text, its place)], as lines. The rows of a schedule
    drawn as loose texts stand close together for the height of their letters: each is one line, with | between."""
    rows, out, run = [], [], []
    for t in sorted(held, key=lambda t: (-t[0], t[1])):
        if rows and abs(rows[-1][0][0] - t[0]) < 0.3 * t[2]:
            rows[-1].append(t)
        else:
            rows.append([t])
    for r in rows + [None]:
        starts = [t[1] for x in run for t in x]
        if r and (len(r) > 2 or run and all(min(abs(t[1] - s) for s in starts) < t[2] for t in r)) and (
                not run or run[-1][0][0] - r[0][0] < 4.5 * r[0][2]):
            run.append(r)
            continue
        if sum(len(x) > 2 for x in run) > 2:
            cols = []  # where each column starts
            for x, high in sorted((t[1], t[2]) for x in run for t in x):
                if not cols or x - cols[-1][-1] > 1.5 * high:
                    cols.append([])
                cols[-1].append(x)
            for x in run:
                line = [""] * len(cols)
                for t in sorted(x, key=lambda t: t[1]):
                    i = next(i for i, c in enumerate(cols) if c[0] <= t[1] <= c[-1])
                    line[i] = (line[i] + " " + t[3]).strip()
                out.append(" | ".join(line).rstrip(" |") + f"  (at {min(x, key=lambda t: t[1])[4]})")
        else:
            out += [f"{t[3]}  (at {t[4]})" for x in run for t in sorted(x, key=lambda t: t[1])]
        run = [r] if r and len(r) > 2 else []
        out += [f"{t[3]}  (at {t[4]})" for t in sorted(r, key=lambda t: t[1])] if r and not run else []
    return out

def dxf_text(text):
    """A drawing as text: its units and size, then for each layer the labels and the shapes with their places."""
    header, layers, blocks, drawn = dxf_parts(text)
    def num(e, code, i=0, other=0.0):
        try:
            return float(e[1][code][i])
        except (KeyError, IndexError, ValueError):
            return other
    xy = lambda e, a="10", b="20", i=0: f"{short(round(num(e, a, i), 3), 9)}, {short(round(num(e, b, i), 3), 9)}"
    count, labels, shapes, placed, lines, corners = {}, {}, {}, {}, {}, None
    whole = []  # old polylines and inserts own the entities that follow them
    for e in drawn:
        kind = e[0]
        if kind in ("VERTEX", "ATTRIB") and whole and whole[-1][0] in ("POLYLINE", "INSERT"):
            whole[-1][2].append(e)
        elif kind != "SEQEND":
            whole.append((kind, e[1], []))
            count[kind] = count.get(kind, 0) + 1
    seen_x, seen_y, arrows = [], [], {}
    for e in whole:
        if e[0] == "LEADER" and (e[1].get("340") or ["0"])[0] != "0":
            arrows.setdefault(e[1]["340"][0], []).append(xy(e))
    def measured(e):
        """The length of a dimension: the stored one, or that between its points along its direction."""
        kind, turn = int(num(e, "70")) & 7, math.radians(num(e, "50"))
        x, y = (num(e, "14") - num(e, "13"), num(e, "24") - num(e, "23")) if kind < 2 else (num(e, "15") - num(e, "10"), num(e, "25") - num(e, "20"))
        size = num(e, "42", 0, None)
        return size if size is not None or kind not in (0, 1, 3, 4) else abs(x * math.cos(turn) + y * math.sin(turn)) if not kind else math.hypot(x, y)
    for e in whole:
        kind, codes, parts = e
        layer = (codes.get("8") or ["0"])[0]
        paper = ", on the paper sheet" if (codes.get("67") or ["0"])[0] == "1" else ""
        if codes.get("10") and not paper and kind not in ("VIEWPORT", "HATCH"):
            seen_x += [num(e, "10")] + ([num(e, "11")] if kind == "LINE" else [])
            seen_y += [num(e, "20")] + ([num(e, "21")] if kind == "LINE" else [])
        said = cad_words("".join(codes.get("3", [])) + "".join(codes.get("1", [])) if kind in ("TEXT", "MTEXT", "ATTDEF") else "".join(codes.get("304", []) or codes.get("302", []) or codes.get("1", [])) if kind in ("MULTILEADER", "MLEADER", "ACAD_TABLE") else "")
        if said:
            # text set to the middle or the right has its real place in the second point
            second = kind == "TEXT" and codes.get("11") and (codes.get("72", ["0"])[0] != "0" or codes.get("73", ["0"])[0] != "0")
            at = ("11", "21") if second else ("10", "20")
            to = arrows.get((codes.get("5") or [""])[0], []) + [xy(e, "tip10", "tip20", i) for i in range(len(codes.get("tip10", [])))]
            labels.setdefault(layer, []).append((num(e, at[1]), num(e, at[0]), num(e, "40") or 1, said, xy(e, *at) + (f", its arrow to {' and '.join(to)}" if to else "") + paper))
        elif kind == "LEADER" and codes.get("10") and codes.get("340", ["0"])[0] == "0":
            shapes.setdefault(layer, []).append(f"leader with its arrow at {xy(e)}, from {xy(e, i=len(codes['10']) - 1)}" + paper)
        elif kind == "DIMENSION":
            told, size = cad_words("".join(codes.get("1", []))), measured(e)
            size = short(round(size, 4), 9) if size is not None else "?"
            labels.setdefault(layer, []).append((num(e, "20"), num(e, "10"), 0, f"dimension {told.replace('<>', size) if told else size}" + (f", drawn length {size}" if told and "<>" not in told else ""),
                                                 xy(e) + (f", from {xy(e, '13', '23')} to {xy(e, '14', '24')}" if codes.get("13") else "") + paper))
        elif kind == "INSERT":
            name = (codes.get("2") or ["?"])[0]
            tags = ", ".join(f"{(a[1].get('2') or ['?'])[0]} {cad_words(''.join(a[1].get('1', [])))}" for a in parts if a[0] == "ATTRIB")
            turned = f", turned {short(num(e, '50'), 5)} deg" if num(e, "50") else ""
            sx, sy, sz = num(e, "41", 0, 1.0), num(e, "42", 0, 1.0), num(e, "43", 0, 1.0)
            scaled = (f", scale {short(sx, 5)}, {short(sy, 5)}" + (f", {short(sz, 5)}" if abs(sz - 1.0) > 1e-6 else "")) if (abs(sx - 1.0) > 1e-6 or abs(sy - 1.0) > 1e-6 or abs(sz - 1.0) > 1e-6) else ""
            cols_n, rows_n = int(num(e, "70", 0, 1)), int(num(e, "71", 0, 1))
            arr = f", array {cols_n}x{rows_n} (spacing {short(num(e, '44'), 6)}, {short(num(e, '45'), 6)})" if (cols_n > 1 or rows_n > 1) else ""
            placed.setdefault((name, layer), []).append(xy(e) + turned + scaled + arr + (f" [{tags}]" if tags else ""))
        elif kind in ("LWPOLYLINE", "POLYLINE"):
            if parts:
                pts = [(num(v, "10"), num(v, "20")) for v in parts]
                bulges = [num(v, "42") for v in parts]
            else:
                pts = [(num(e, "10", i), num(e, "20", i)) for i in range(len(codes.get("10", [])))]
                bmap = codes.get("bulges") or {}
                bulges = [float(bmap.get(i, 0.0) or 0.0) for i in range(len(pts))]
            if not pts:
                continue
            closed = int(num(e, "70")) & 1 or len(pts) > 2 and pts[0] == pts[-1]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            arc_len, arc_area, has_bulge = 0.0, 0.0, False
            seg_count = len(pts) if closed else len(pts) - 1
            for i in range(seg_count):
                p0, p1, b = pts[i], pts[(i + 1) % len(pts)], bulges[i]
                chord = math.dist(p0, p1)
                if abs(b) > 1e-9 and chord > 1e-12:
                    has_bulge = True
                    theta = 4.0 * math.atan(abs(b))
                    rad = chord * (1.0 + b * b) / (4.0 * abs(b))
                    arc_len += rad * theta
                    arc_area += 0.5 * rad * rad * (theta - math.sin(theta)) * (1.0 if b > 0 else -1.0)
                    # center & sample arc points so bbox covers curved bulge extents
                    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                    mx, my = (p0[0] + p1[0]) / 2.0, (p0[1] + p1[1]) / 2.0
                    h = chord * (1.0 - b * b) / (4.0 * b)
                    cx, cy = mx - h * dy / chord, my + h * dx / chord
                    a0 = math.atan2(p0[1] - cy, p0[0] - cx)
                    sweep = 4.0 * math.atan(b)
                    for k in range(1, 16):
                        ang = a0 + sweep * k / 16.0
                        xs.append(cx + rad * math.cos(ang))
                        ys.append(cy + rad * math.sin(ang))
                else:
                    arc_len += chord
            seen_x += xs
            seen_y += ys
            size = f"{short(round(max(xs) - min(xs), 3), 7)} x {short(round(max(ys) - min(ys), 3), 7)}, from {short(round(min(xs), 3), 9)}, {short(round(min(ys), 3), 9)} to {short(round(max(xs), 3), 9)}, {short(round(max(ys), 3), 9)}"
            if closed:
                shoelace = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(pts, pts[1:] + pts[:1])) / 2
                area = abs(shoelace + arc_area)
                box = not has_bulge and abs(area - (max(xs) - min(xs)) * (max(ys) - min(ys))) < 1e-6 * max(area, 1)
                told = f"{'rectangle' if box and len(set(pts)) == 4 else f'closed shape of {len(set(pts))} points'} {size}, area {short(round(area, 3), 8)}"
                if has_bulge:
                    told += f", perimeter {short(round(arc_len, 3), 8)}"
                told += "" if box or len(pts) > 24 else "; points " + " ".join(f"({short(round(x, 3), 9)}, {short(round(y, 3), 9)})" for x, y in pts)
            else:
                told = f"line of {len(pts)} points, length {short(round(arc_len, 3), 8)}: " + " ".join(f"({short(round(x, 3), 9)}, {short(round(y, 3), 9)})" for x, y in pts[:24]) + (" ..." if len(pts) > 24 else "")
            shapes.setdefault(layer, []).append(told + paper)
        elif kind in ("CIRCLE", "ARC"):
            shapes.setdefault(layer, []).append(f"{kind.lower()} of radius {short(round(num(e, '40'), 4), 8)} at {xy(e)}" + (f", {short(num(e, '50'), 6)} to {short(num(e, '51'), 6)} deg" if kind == "ARC" else "") + paper)
        elif kind == "HATCH" and len(codes.get("10", [])) > 2:  # the first point only tells its height
            xs, ys = [num(e, "10", i) for i in range(1, len(codes["10"]))], [num(e, "20", i) for i in range(1, len(codes["10"]))]
            if not paper:
                seen_x += xs
                seen_y += ys
            shapes.setdefault(layer, []).append(f"area filled with {(codes.get('2') or ['a pattern'])[0]}, within {short(min(xs), 9)}, {short(min(ys), 9)} to {short(max(xs), 9)}, {short(max(ys), 9)}" + paper)
        elif kind == "LINE":
            lines.setdefault(layer, []).append((math.dist((num(e, "10"), num(e, "20")), (num(e, "11"), num(e, "21"))), f"line {xy(e)} to {xy(e, '11', '21')}"))
    unit = UNITS.get(int(num((0, {"70": [header.get("$INSUNITS", {}).get("70", "0")]}), "70")), "")
    layer_str = ", ".join(l + layers.get(l, "") for l in dict.fromkeys(list(layers) + [(e[1].get("8") or ["0"])[0] for e in whole]))
    if len(layer_str) > 6000:
        layer_str = layer_str[:6000] + f" [truncated: {len(layer_str) - 6000:,} more chars of layer names]"
    out = [f"DXF drawing, units {unit or 'not stated in the file (see the notes on the drawing)'}"
           + (f", from {short(min(seen_x), 8)}, {short(min(seen_y), 8)} to {short(max(seen_x), 8)}, {short(max(seen_y), 8)}" if seen_x and seen_y else ""),
           "Layers: " + layer_str,
           "Entities: " + ", ".join(f"{k} {v}" for k, v in sorted(count.items(), key=lambda kv: -kv[1])[:20])]
    if labels:
        out.append("Text on the drawing, by layer, with its place (at x, y):")
        room = 5000
        litems = list(labels.items())
        for idx, (layer, held) in enumerate(litems):
            share = max(25, room // max(len(litems) - idx, 1)) if room > 0 else 0
            rows_l = by_rows(held)
            cap_l = min(share, len(rows_l))
            out.append(f"[layer {layer}{layers.get(layer, '')}]\n" + cut_list(rows_l, cap_l, "texts"))
            room -= cap_l
    if placed:
        out.append("Symbols placed (block on layer: x, y [attributes]):")
        for (name, layer), at in placed.items():
            inner = [cad_words("".join(b[1].get("1", []))) for b in blocks.get(name, []) if b[0] in ("TEXT", "MTEXT", "ATTDEF")]
            inner_s = "; ".join(t for t in inner if t)
            if len(inner_s) > 200:
                inner_s = inner_s[:200] + f" [... {len(inner_s) - 200:,} more chars]"
            out.append(f"{name} on {layer}{layers.get(layer, '')}, {len(at)}: " + cut_list(at, 200, "places", "; ") + (f" (its own text: {inner_s})" if inner_s else ""))
    if shapes or lines:
        out.append("Shapes, by layer:")
        for layer in dict.fromkeys(list(shapes) + list(lines)):
            held, straight = shapes.get(layer, []), lines.get(layer, [])
            alike = {}
            for t in held:
                alike[t] = alike.get(t, 0) + 1
            told = [t + (f" (drawn {n} times)" if n > 1 else "") for t, n in alike.items()]
            told += [t for _, t in straight] if len(straight) <= 60 else [f"{len(straight)} straight lines, {short(sum(l for l, _ in straight), 8)} long in all"]
            out.append(f"[layer {layer}{layers.get(layer, '')}]\n" + cut_list(told, 250, "shapes"))
    return "\n".join(out)

# --- building models -----------------------------------------------------------------------------
def step_args(text):
    """The arguments of a STEP entity: strings without their quotes, lists as they stand."""
    out, item, depth, quoted, i = [], "", 0, False, 0
    while i < len(text):
        ch = text[i]
        if ch == "'":
            if quoted and text[i + 1:i + 2] == "'":
                item += "'"
                i += 1
            else:
                quoted = not quoted
        elif quoted:
            item += ch
        elif ch == "," and depth == 0:
            out.append(item.strip())
            item = ""
        else:
            depth += (ch == "(") - (ch == ")")
            item += ch
        i += 1
    return out + [item.strip()]

def step_entities(raw):
    """(number, kind, arguments) of each entity of a STEP file, in one pass."""
    held = ""
    for part in re.sub(r"/\*.*?\*/", "", raw, flags=re.S).split(";"):
        held += part
        if held.count("'") % 2 and len(held) < 2_000_000:
            held += ";"  # it stands inside a quoted text
            continue
        m = re.match(r"\s*#(\d+)\s*=\s*([A-Za-z][A-Za-z0-9_]*)\s*\(", held)
        end = held.rfind(")")
        if m and end >= m.end():
            yield m.group(1), m.group(2).upper(), held[m.end():end]
        held = ""

def step_text(text):
    """A STEP string with its coded characters read."""
    try:
        text = re.sub(r"\\X2\\([0-9A-Fa-f]+)\\X0\\", lambda m: bytes.fromhex(m.group(1)).decode("utf-16-be"), text)
        return re.sub(r"\\X\\([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), text)
    except ValueError:
        return text

def step_value(arg):
    """A property's value: IFCREAL(3.2) is 3.2, IFCLABEL('x') is x, .T. is T, .5 is 0.5, .NET stays .NET."""
    arg = re.sub(r"(?i)\bIFC[A-Z0-9]+\(((?:[^()]|\([^()]*\))*)\)", r"\1", arg.strip())
    if arg in ("$", "*") or re.fullmatch(r"#\d+", arg):
        return ""
    s = step_text(re.sub(r"^\((.*)\)$", r"\1", arg))
    m_enum = re.fullmatch(r"\.([A-Za-z0-9_]+)\.", s)
    if m_enum:
        return m_enum.group(1)
    if re.fullmatch(r"-?\.\d+(?:[eE][-+]?\d+)?", s):
        return s.replace(".", "0.", 1)
    if re.fullmatch(r"-?\d+\.", s):
        return s[:-1]
    return s

def ifc_places(named, raw_of, most=1500):
    """A line for each element with a place: its storey, where it stands, its section and length, its material."""
    ids = lambda text: re.findall(r"#(\d+)", text or "")
    args = lambda key: step_args(raw_of[key][1]) if key in raw_of else []
    floats = lambda text: [float(x) for x in re.findall(r"-?\d+\.?\d*(?:[eE][-+]?\d+)?", text or "")]
    def point(key):
        return (floats(raw_of[key][1]) + [0.0, 0.0, 0.0])[:3] if key in raw_of else [0.0, 0.0, 0.0]
    def axes(key):
        """(origin, x axis, y axis, z axis) of a placement, normalized and orthogonalized."""
        a = args(key)
        z = point(ids(a[1])[0]) if len(a) > 1 and ids(a[1]) else [0.0, 0.0, 1.0]
        nz = math.hypot(*z)
        z = [v / nz for v in z] if nz > 1e-12 else [0.0, 0.0, 1.0]
        x = point(ids(a[2])[0]) if len(a) > 2 and ids(a[2]) else [1.0, 0.0, 0.0]
        d = sum(p * q for p, q in zip(x, z))
        x = [p - d * q for p, q in zip(x, z)]
        nx = math.hypot(*x)
        if nx < 1e-9:
            fallback = [1.0, 0.0, 0.0] if abs(z[0]) < 0.9 else [0.0, 1.0, 0.0]
            d = sum(p * q for p, q in zip(fallback, z))
            x = [p - d * q for p, q in zip(fallback, z)]
            nx = math.hypot(*x)
        x = [v / nx for v in x] if nx > 1e-12 else [1.0, 0.0, 0.0]
        y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]]
        return point(ids(a[0])[0]) if a and ids(a[0]) else [0.0, 0.0, 0.0], x, y, z
    known = {}
    def world(key, deep=0):
        """The placement of an element in the model: its own, on top of the one it stands on."""
        if key not in raw_of or raw_of[key][0] != "IFCLOCALPLACEMENT" or deep > 40:
            return [0.0] * 3, [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]
        if key not in known:
            a = args(key)
            up = world(ids(a[0])[0], deep + 1) if ids(a[0]) else ([0.0] * 3, [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
            own = axes(ids(a[1])[0]) if len(a) > 1 and ids(a[1]) else ([0.0] * 3, [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
            turn = lambda v: [sum(up[1 + k][i] * v[k] for k in range(3)) for i in range(3)]
            known[key] = ([p + q for p, q in zip(up[0], turn(own[0]))], *map(turn, own[1:]))
        return known[key]
    def section(key):
        kind, a = raw_of[key][0].replace("PROFILEDEF", "").replace("IFC", "").lower(), args(key)
        sizes = [short(float(x), 7) for x in a[3:] if re.fullmatch(r"-?\d+\.?\d*(?:[eE][-+]?\d+)?", x)]
        name = step_text(a[1]) if len(a) > 1 and a[1] != "$" else ""
        if not sizes and kind.startswith("arbitrary") and ids(a[2]):  # an outline: the size of its box
            pts = [point(p)[:2] for p in ids(raw_of.get(ids(a[2])[0], ("", ""))[1]) if raw_of.get(p, ("",))[0] == "IFCCARTESIANPOINT"]
            if pts:
                xs, ys = zip(*pts)
                sizes = [f"{short(max(xs) - min(xs), 7)} x {short(max(ys) - min(ys), 7)} outline"]
        return " ".join(([name] if name else []) + [kind if not kind.startswith("arbitrary") else "", " x ".join(sizes)]).strip()
    def body(key, deep=0):
        for r in ids((args(key) + [""] * 3)[2]) if key in raw_of else []:
            for item in ids((args(r) + [""] * 4)[3]) if r in raw_of else []:
                if item in raw_of and raw_of[item][0] == "IFCEXTRUDEDAREASOLID":
                    a = args(item)
                    profile = ids(a[0])[0] if ids(a[0]) else ""
                    if profile in raw_of and "PROFILE" in raw_of[profile][0]:
                        return f"{section(profile)}, extruded {short(float(a[3]), 7)}" if re.fullmatch(r"-?[\d.]+(?:[eE][-+]?\d+)?", a[3]) else section(profile)
                elif item in raw_of and raw_of[item][0] == "IFCSWEPTDISKSOLID":
                    return "pipe of radius " + short(float(args(item)[1]), 6)
        return ""
    storey, made_of = {}, {}
    for key, (kind, text) in raw_of.items():
        if kind in ("IFCRELCONTAINEDINSPATIALSTRUCTURE", "IFCRELAGGREGATES"):
            a = args(key)
            one, many = (ids(a[-1]), ids(a[-2])) if kind.endswith("STRUCTURE") else (ids(a[-2]), ids(a[-1]))
            for m in many:
                if one:
                    storey[m] = one[0]
        elif kind == "IFCRELASSOCIATESMATERIAL":
            a = args(key)
            todo, seen_m, mats = ids(a[-1]), set(), []
            steps = 0
            while todo and steps < 50:
                cur = todo.pop(0)
                if cur in seen_m or cur not in raw_of:
                    continue
                seen_m.add(cur)
                if raw_of[cur][0] == "IFCMATERIAL":
                    mats.append(step_text(args(cur)[0]))
                else:
                    todo += [i for i in ids(raw_of[cur][1]) if i in raw_of]
                    steps += 1
            if mats:
                uniq = list(dict.fromkeys(m for m in mats if m))
                label = ", ".join(uniq[:6]) + (f" (+{len(uniq) - 6} more layers)" if len(uniq) > 6 else "")
                for m in ids(a[-2]):
                    made_of[m] = label
    lines, failed = [], 0
    for key, (kind, name) in named.items():
        try:
            a = args(key)
            if len(a) < 7 or not ids(a[5]) or raw_of.get(ids(a[5])[0], ("",))[0] != "IFCLOCALPLACEMENT" or kind in ("IFCSITE", "IFCBUILDING"):
                continue
            at, x, _, z = world(ids(a[5])[0])
            level = storey.get(key, "")
            while level and named.get(level, ("",))[0] not in ("IFCBUILDINGSTOREY", "") and storey.get(level):
                level = storey[level]
            shape = body(ids(a[6])[0]) if ids(a[6]) else ""
            along = "" if abs(z[2]) > 0.999 and abs(x[0]) > 0.999 else f", its x axis along {', '.join(short(round(v, 3), 4) for v in x)}, z along {', '.join(short(round(v, 3), 4) for v in z)}"
            lines.append(" | ".join((kind, name or "(no name)", named.get(level, ("", ""))[1], ", ".join(short(round(v, 4), 9) for v in at) + along, shape, made_of.get(key, ""))).rstrip(" |"))
        except TimeoutError:
            raise
        except Exception:
            failed += 1
    out = cut_list(lines, most, "elements") if lines else ""
    if failed:
        out += ("\n" if out else "") + f"[note: {failed} element placement(s) could not be resolved]"
    return out

def ifc_text(raw, cap=1_500_000):
    """An IFC model as text: entity counts, units, the named elements with their places, and the property sets with their values."""
    counts, units, unit_map, conv_raw, mw_raw, named, props, prop_units, sets, uses, type_psets, type_insts, type_names, places, raw_of = {}, [], {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, [], {}
    wanted = {"IFCLOCALPLACEMENT", "IFCAXIS2PLACEMENT3D", "IFCDIRECTION", "IFCPRODUCTDEFINITIONSHAPE", "IFCSHAPEREPRESENTATION", "IFCEXTRUDEDAREASOLID", "IFCSWEPTDISKSOLID",
              "IFCMAPPEDITEM", "IFCCARTESIANPOINT", "IFCPOLYLINE", "IFCRELCONTAINEDINSPATIALSTRUCTURE", "IFCRELAGGREGATES", "IFCRELASSOCIATESMATERIAL", "IFCMATERIAL"}
    for key, kind, body in step_entities(raw):
        counts[kind] = counts.get(kind, 0) + 1
        if kind in wanted or "PROFILEDEF" in kind or kind.startswith("IFCMATERIAL"):
            raw_of[key] = (kind, body)
        if kind == "IFCSIUNIT":
            u_str = " ".join(step_value(a) for a in step_args(body)[1:4] if step_value(a))
            unit_map[key] = u_str
            units.append(u_str)
        elif kind == "IFCCONVERSIONBASEDUNIT":
            conv_raw[key] = step_args(body)
        elif kind == "IFCMEASUREWITHUNIT":
            mw_raw[key] = step_args(body)
        elif kind.startswith("IFCPROPERTY") and kind not in ("IFCPROPERTYSET", "IFCPROPERTYSETTEMPLATE") or kind.startswith("IFCQUANTITY"):
            args = step_args(body)
            if kind.startswith("IFCQUANTITY"):
                value = args[3:4]
                if len(args) > 2 and re.fullmatch(r"#\d+", args[2].strip()):
                    prop_units[key] = args[2].strip()[1:]
            else:
                value = args[2:3] if kind == "IFCPROPERTYSINGLEVALUE" else args[2:]
                if kind == "IFCPROPERTYSINGLEVALUE" and len(args) > 3 and re.fullmatch(r"#\d+", args[3].strip()):
                    prop_units[key] = args[3].strip()[1:]
            props[key] = (step_text(args[0]), "; ".join(v for v in map(step_value, value) if v))
        elif kind in ("IFCPROPERTYSET", "IFCELEMENTQUANTITY"):
            args = step_args(body)
            if len(args) >= 5:
                sets[key] = (step_text(args[2]), re.findall(r"#(\d+)", args[-1]))
        elif kind == "IFCRELDEFINESBYPROPERTIES":
            args = step_args(body)
            for one in re.findall(r"#(\d+)", args[-1]):
                uses.setdefault(one, []).extend(re.findall(r"#(\d+)", args[-2]))
        elif kind == "IFCRELDEFINESBYTYPE":
            args = step_args(body)
            for tkey in re.findall(r"#(\d+)", args[-1]):
                type_insts.setdefault(tkey, []).extend(re.findall(r"#(\d+)", args[-2]))
        elif kind.endswith("TYPE") and re.match(r"\s*'[^']{1,40}'\s*,", body):
            args = step_args(body)
            if len(args) > 2 and args[2] != "$":
                type_names.setdefault(kind, []).append(step_text(args[2]))
            if len(args) >= 6:
                ps = re.findall(r"#(\d+)", args[5])
                if ps:
                    type_psets[key] = ps
        elif (re.match(r"\s*'[^']{1,40}'\s*,\s*(?:\$|\*|#\d+)\s*,\s*['$]", body) and not kind.startswith(("IFCREL", "IFCMATERIAL"))):
            args = step_args(body)
            named[key] = (kind, step_text(args[2]) if len(args) > 2 and args[2] != "$" else "")
            raw_of[key] = (kind, body)
            if kind in ("IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCSPACE") and len(places) < 80:
                places.append(kind + ": " + ", ".join(step_text(a) for a in args[2:] if a not in ("$", "*", "") and not re.match(r"\(?#\d", a))[:160])
    # Resolve IFCCONVERSIONBASEDUNIT conversion factors & inherit type-level property sets
    for key, args in conv_raw.items():
        base = " ".join(step_value(a) for a in args[1:3] if step_value(a))
        cf_id = args[3].lstrip("#") if len(args) > 3 and args[3].startswith("#") else ""
        if cf_id in mw_raw and len(mw_raw[cf_id]) >= 2:
            fac = step_value(mw_raw[cf_id][0])
            ref_u = unit_map.get(mw_raw[cf_id][1].lstrip("#"), "")
            note = f"{base} ({fac} {ref_u})".strip() if fac else base
        else:
            note = base
        unit_map[key] = note
        units.append(note)
    for tkey, objs in type_insts.items():
        for pset in type_psets.get(tkey, ()):
            if pset in sets:
                uses.setdefault(pset, []).extend(objs)
    main = sorted(((k, v) for k, v in counts.items() if any(n[0] == k for n in named.values()) and k not in ("IFCPROJECT", "IFCSITE", "IFCBUILDING")), key=lambda kv: -kv[1])
    lines = ["IFC model with " + ", ".join(f"{v} {k[3:].lower()}" for k, v in main[:8]), "Entity counts: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:25])]
    if units:
        lines.append("Units: " + ", ".join(dict.fromkeys(units)))
    lines += places
    kinds = {}
    for kind, name in named.values():
        kinds.setdefault(kind, []).append(name or "(no name)")
    lines.append("Elements:")
    for kind, names in sorted({**type_names, **kinds}.items()):
        if kind not in ("IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCSPACE"):
            once = list(dict.fromkeys(names))
            lines.append(f"{kind} {len(names)}: " + ", ".join(once[:60]) + (f" and {len(once) - 60} more names" if len(once) > 60 else ""))
    try:
        stand = ifc_places(named, raw_of)
    except TimeoutError:
        raise
    except Exception as exc:
        stand = f"[note: element placements could not be computed ({type(exc).__name__})]"
    if stand:
        lines += ["Where each element stands (kind | name | storey | x, y, z of its origin in the model | section | material):"] + stand.split("\n")
    alike = {}  # one line for all the elements that share a set with the same values
    for key, (name, members) in sets.items():
        vals_l = []
        for p in members:
            if p in props:
                u = unit_map.get(prop_units.get(p, ""), "")
                vals_l.append(f"{props[p][0]} = {props[p][1]}" + (f" [{u}]" if u and props[p][1] else ""))
        values = "; ".join(vals_l)
        alike.setdefault((name, values), []).extend(uses.get(key, []))
    if alike:
        lines.append("Property sets (set | on which elements | values):")
    for (name, values), on in alike.items():
        shown = list(dict.fromkeys(f"{named[o][0]} {named[o][1]}".strip() for o in on if o in named))
        lines.append(f"{name} | {', '.join(shown[:12]) or '(no element)'}" + (f" and {len(shown) - 12} more" if len(shown) > 12 else "") + f" | {values}")
    text = "\n".join(" ".join(line.split()) for line in lines)
    return text if len(text) <= cap else text[:cap] + f"\n[cut here: {len(text) - cap:,} more characters of property sets are in the model]"

def step_parts(text, most=300):
    """The parts a STEP file names, the box of each solid in them, and where an assembly puts them."""
    of = {key: (kind, a) for key, kind, a in step_entities(text)}
    kind, ids = lambda key: of.get(key, ("",))[0], lambda key: re.findall(r"#(\d+)", of.get(key, ("", ""))[1])
    said = lambda key, i: step_text((step_args(of[key][1]) + [""] * 4)[i]) if key in of else ""
    def point(key):
        return ([float(x) for x in re.findall(r"-?\d+\.?\d*(?:[eE][-+]?\d+)?", step_args(of[key][1])[-1])] + [0.0] * 3)[:3]
    def axes(key):
        """(origin, x axis, z axis) of a placement."""
        a = [point(i) for i in ids(key)]
        return a[0], a[2] if len(a) > 2 else [1.0, 0.0, 0.0], a[1] if len(a) > 1 else [0.0, 0.0, 1.0]
    dot, minus = lambda a, b: sum(p * q for p, q in zip(a, b)), lambda a, b: [p - q for p, q in zip(a, b)]
    def arc(edge):
        """Points along an edge that runs on a circle, so that a round part has its full width."""
        (a, b, on), a5 = ids(edge)[:3], step_args(of[edge][1])[-1]
        at, x, z = axes(ids(on)[0])
        y, r = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]], float(step_args(of[on][1])[-1])
        turn = [math.atan2(dot(minus(point(ids(v)[0]), at), y), dot(minus(point(ids(v)[0]), at), x)) for v in ((a, b) if ".T." in a5 else (b, a))]
        over = (turn[1] - turn[0]) % math.tau if a != b else math.tau
        return [[at[i] + r * (math.cos(t) * x[i] + math.sin(t) * y[i]) for i in range(3)] for t in (turn[0] + over * k / 24 for k in range(25))]
    def box(key):
        todo, seen, pts = [key], set(), []
        while todo:
            k = todo.pop()
            if k in seen:
                continue
            seen.add(k)
            if kind(k) in ("VERTEX_POINT", "POLY_LOOP"):
                pts += [point(i) for i in ids(k)]
            else:
                pts += arc(k) if kind(k) == "EDGE_CURVE" and kind(ids(k)[2]) == "CIRCLE" else []
                todo += ids(k)
        ends = lambda f: ", ".join(short(round(f(p[i] for p in pts), 4) + 0.0, 7) for i in range(3))
        return f"from {ends(min)} to {ends(max)}" if pts else "of unknown size"
    product = lambda pd: ids(ids(pd)[0])[0] if ids(pd) and ids(ids(pd)[0]) else ""
    near, solids, puts = {}, {}, []  # a shape is often held by a second representation tied to the first
    for key, (what, _) in of.items():
        if what == "SHAPE_REPRESENTATION_RELATIONSHIP":
            a, b = ids(key)[-2:]
            near.setdefault(a, []).append(b)
            near.setdefault(b, []).append(a)
    moved = dict(re.findall(r"#(\d+)\s*=\s*\(\s*REPRESENTATION_RELATIONSHIP\s*\([^;]*?REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION\s*\(\s*#(\d+)", text))
    for key, (what, _) in of.items():
        if what == "SHAPE_DEFINITION_REPRESENTATION":
            shape, rep = ids(key)[:2]
            if ids(shape) and kind(ids(shape)[0]).startswith("PRODUCT_DEFINITION"):
                held = [i for r in [rep] + near.get(rep, []) for i in ids(r) if re.search("BREP|SURFACE_MODEL", kind(i))]
                solids.setdefault(product(ids(shape)[0]), []).extend(held)
        elif what == "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION" and len(ids(key)) > 1 and ids(ids(key)[1]):
            use = ids(ids(key)[1])[0]
            ends = [i for i in ids(moved.get(ids(key)[0], "")) if kind(i) == "AXIS2_PLACEMENT_3D"]
            if kind(use) == "NEXT_ASSEMBLY_USAGE_OCCURRENCE" and ends and len(ids(use)) > 1:
                at, x, z = next((a for a in map(axes, ends[::-1]) if any(a[0]) or a[1] != [1.0, 0.0, 0.0] or a[2] != [0.0, 0.0, 1.0]), ([0.0] * 3, [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]))
                numbers = lambda v: ", ".join(short(round(n, 4) + 0.0, 7) for n in v)
                puts.append(f"{said(product(ids(use)[1]), 0)} in {said(product(ids(use)[0]), 0)}: its origin at {numbers(at)}" + (
                    "" if abs(z[2]) > 0.9999 and abs(x[0]) > 0.9999 else f", its x axis along {numbers(x)}, z along {numbers(z)}"))
    room, lines = most, []
    for key in [k for k, (what, _) in of.items() if what == "PRODUCT"]:
        held = solids.get(key, [])
        lines.append(" | ".join(x for x in (said(key, 0), said(key, 1) if said(key, 1) != said(key, 0) else "", said(key, 2),
                                            "; ".join(f"{said(i, 0) or 'solid'} {box(i)}" for i in held[:max(room, 0)])) if x))
        room -= len(held)
    out = ["Parts (name | what it is | the box of each solid, in the part's own coordinates):\n" + cut_list(lines, most, "parts")] if lines else []
    return out + ["Where the assembly puts them:\n" + cut_list(puts, most, "parts")] if puts else out

def solid_text(raw, ext):
    """The size of a solid or a mesh (STEP, STL, OBJ, PLY), and what a STEP file names."""
    ends = lambda f, pts: ", ".join(short(round(f(p[i] for p in pts), 6) + 0.0, 7) for i in range(3))
    box = lambda pts: f"from {ends(min, pts)} to {ends(max, pts)}" if pts else "unknown"
    n = r"\s*(-?[\d.]+(?:[eE][-+]?\d+)?)\s*"
    if ext in (".step", ".stp"):
        text = raw.decode("utf-8", "replace")
        points = [tuple(map(float, p)) for p in re.findall(rf"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\({n},{n},{n}\)", text)]
        round_ = {}
        for r in re.findall(rf"CYLINDRICAL_SURFACE\s*\(\s*'[^']*'\s*,\s*#\d+\s*,{n}\)", text):
            round_[float(r)] = round_.get(float(r), 0) + 1
        part_warn = ""
        try:
            parts = step_parts(text) if len(text) < 60_000_000 else []
            if len(text) >= 60_000_000:
                part_warn = "[note: full STEP assembly tree skipped (>=60 MB)]"
        except TimeoutError:
            raise
        except Exception as exc:
            parts = []
            part_warn = f"[warning: STEP part analysis failed ({type(exc).__name__}); listing product names only]"
        parts = parts or ["Parts: " + cut_list(list(dict.fromkeys(step_text(x) for x in re.findall(r"\bPRODUCT\s*\(\s*'((?:[^']|'')*)'", text))), 300, "parts", ", ")]
        up = text.upper()
        if re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'(?:INCH|INCHES|IN\.?)'", up):
            unit = "inches"
        elif re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'(?:FOOT|FEET|FT\.?)'", up):
            unit = "feet"
        elif re.search(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.", up):
            unit = "mm"
        elif re.search(r"SI_UNIT\s*\(\s*\.CENTI\.\s*,\s*\.METRE\.", up):
            unit = "cm"
        elif re.search(r"SI_UNIT\s*\(\s*\.DECI\.\s*,\s*\.METRE\.", up):
            unit = "dm"
        elif re.search(r"SI_UNIT\s*\(\s*\.MICRO\.\s*,\s*\.METRE\.", up):
            unit = "um"
        elif re.search(r"SI_UNIT\s*\(\s*\$\s*,\s*\.METRE\.", up):
            unit = "m"
        else:
            unit = "not found"
        kinds = {k: len(re.findall(rf"=\s*{k}\s*\(", text)) for k in ("MANIFOLD_SOLID_BREP", "ADVANCED_FACE", "NEXT_ASSEMBLY_USAGE_OCCURRENCE")}
        return "\n".join([f"STEP model in {unit}", *([part_warn] if part_warn else []), *parts, "Counts: " + ", ".join(f"{k} {v}" for k, v in kinds.items()),
                          "All points lie " + box(points)] + ["Cylinders (radius: faces): " + ", ".join(f"{short(r, 6)}: {c}" for r, c in sorted(round_.items())[:80])] * bool(round_))
    if ext == ".stl":
        capped_note = ""
        if len(raw) >= 84 and len(raw) == 84 + 50 * struct.unpack_from("<I", raw, 80)[0]:
            total_tris = struct.unpack_from("<I", raw, 80)[0]
            points = [struct.unpack_from("<3f", raw, 84 + 50 * i + 12 * k) for i in range(min(total_tris, 400_000)) for k in (1, 2, 3)]
            if total_tris > 400_000:
                capped_note = f" [TRUNCATED: read first 400,000 of {total_tris:,} triangles; bounding box and volume are partial]"
        else:
            points = [tuple(map(float, p)) for p in re.findall(rf"vertex\s+{n}\s{n}\s{n}", raw.decode("latin-1"))]
            total_tris = len(points) // 3
        volume = sum(a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]) for a, b, c in zip(points[::3], points[1::3], points[2::3])) / 6
        vol_line = f"Partial volume {short(abs(volume), 7)} (sampled subset only; not full mesh volume)" if capped_note else f"Enclosed volume {short(abs(volume), 7)} if the mesh is closed"
        return f"STL mesh of {total_tris:,} triangles (an STL states no units), {box(points)}{capped_note}\n{vol_line}"
    if ext == ".obj":
        points = [tuple(map(float, p)) for p in re.findall(rf"(?m)^v\s+{n}\s{n}\s{n}", raw.decode("latin-1"))]
        return f"OBJ mesh of {len(points):,} points, {box(points)}\nNamed parts: " + ", ".join(re.findall(rb"(?m)^[og]\s+(\S.*)$".decode(), raw.decode("latin-1"))[:200])
    eh = raw.find(b"end_header")
    if eh == -1:
        return "PLY file: missing end_header marker"
    h_end = eh + 10
    if raw[h_end:h_end + 2] == b"\r\n":
        h_end += 2
    elif raw[h_end:h_end + 1] in (b"\n", b"\r"):
        h_end += 1
    head = raw[:h_end].decode("latin-1")
    count = int((re.search(r"element vertex (\d+)", head) or [0, "0"])[1])
    kinds = re.findall(r"property (?:float32|float|double|float64|uchar|uint8|int|short|\w+) (\w+)", head.split("element face")[0])
    points, sub_note = [], ""
    if "format ascii" in head:
        points = [tuple(map(float, l.split()[:3])) for l in raw[len(head):].decode("latin-1").split("\n")[:count] if len(l.split()) >= 3]
    else:
        size = {"float": "f", "float32": "f", "double": "d", "float64": "d", "uchar": "B", "uint8": "B", "char": "b", "int8": "b", "short": "h", "int16": "h", "ushort": "H", "uint16": "H", "int": "i", "int32": "i", "uint": "I", "uint32": "I"}
        form = ("<" if "little" in head else ">") + "".join(size[t] for t in re.findall(r"property (\w+) \w+", head.split("element face")[0]) if t in size)
        step = struct.calcsize(form)
        stride = max(1, count // 200_000)
        if stride > 1:
            sub_note = f" (subsampled 1 of every {stride} points for bounding box)"
        points = [struct.unpack_from(form, raw, len(head) + i * step)[:3] for i in range(0, count, stride) if len(head) + (i + 1) * step <= len(raw)]
    notes = re.findall(r"(?m)^(?:comment|obj_info) (.+)$", head)
    return f"PLY file of {count:,} points with {', '.join(kinds)}, {box(points)}{sub_note}\n" + "\n".join(notes[:60])

# --- any file ------------------------------------------------------------------------------------
def database_text(path):
    """The tables of an SQLite database (a GeoPackage is one): their columns, size and first rows."""
    import sqlite3, urllib.parse
    out = ["SQLite database"]
    base = sqlite3.connect(f"file:{urllib.parse.quote(path, safe='/')}?mode=ro", uri=True)
    try:
        all_tables = base.execute("select name from sqlite_master where type='table' order by name").fetchall()
        for (name,) in all_tables[:80]:
            qname = name.replace('"', '""')
            columns = [c[1] for c in base.execute(f'pragma table_info("{qname}")')]
            rows = base.execute(f'select * from "{qname}" limit 12').fetchall()
            size = base.execute(f'select count(*) from "{qname}"').fetchone()[0]
            def fmt_cell(v):
                if isinstance(v, bytes):
                    return "(data)"
                s = flat(str(v))
                return s if len(s) <= 80 else s[:80] + f"...[+{len(s) - 80}]"
            out.append(f"[{name}] {size:,} rows\n" + " | ".join(columns) + "".join("\n" + " | ".join(fmt_cell(v) for v in r) for r in rows))
        if len(all_tables) > 80:
            out.append(f"[... {len(all_tables) - 80} more tables omitted]")
    finally:
        base.close()
    return "\n".join(out)

KNOWN = ((b"AutoCAD Binary DXF", "binary DXF: ezdxf reads it"), (b"AC10", "AutoCAD drawing (DWG): not readable here without a converter; look for a PDF or DXF of it"), (b"\x89HDF", "HDF5 data: h5py reads it"),
         (b"MATLAB", "MATLAB data: scipy.io.loadmat reads it"), (b"PAR1", "Parquet table: pandas reads it"), (b"CDF", "NetCDF data: scipy.io.netcdf_file reads it"),
         (b"\x93NUMPY", "NumPy array: numpy.load reads it"), (b"LASF", "LiDAR points (LAS)"), (b"7z\xbc\xaf", "7-Zip archive: 7z x opens it"), (b"Rar!", "RAR archive"), (b"\x1f\x8b", "gzip file: gunzip opens it"))
def kind_of(path):
    """What a file without text is, by its first bytes, or ""."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        return next((what for mark, what in KNOWN if head.startswith(mark)), "")
    except OSError:
        return ""

def text_of(path, limit=5_000_001, calculate=True):
    """The text of a file of any kind, or None when it holds none that can be read."""
    ext = os.path.splitext(path)[1].lower()
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(4096)
    if head[:5] == b"%PDF-" or ext == ".pdf":
        return pdf_text(path)
    if re.search(r"\.(?:png|jpe?g|gif|bmp|tiff?|webp|ico|heic|mp4|mov|avi|mp3|wav|ttf|otf|woff2?|exe|dll|so|pyc)$", ext):
        return None
    if re.search(r"\.(?:tar|tgz|tbz2?|txz)$", ext) or ext in (".gz", ".bz2", ".xz") and ".tar" in os.path.basename(path).lower():
        try:
            return tar_text(path)
        except TimeoutError:
            raise
        except Exception:
            return None
    if head[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "word/document.xml" in names:
                return docx_text(z)
            if "xl/workbook.xml" in names:
                blank = []
                sheets = xlsx_sheets(z, blank)
                too_big = size > 15_000_000
                slow_skip = blank and calculate and (time.time() > SLOW_AFTER or too_big)
                made = converted(path, "xlsx") if blank and calculate and not too_big else None
                if made:
                    return f"[the file holds no value for {len(blank)} formulas; LibreOffice calculated them for this text]\n{made}"
                wb = workbook_text(sheets)
                if slow_skip:
                    why = "for large workbook (>15 MB)" if too_big else "after time limit"
                    wb = f"[warning: LibreOffice formula calculation skipped {why}; {len(blank)} formulas uncached]\n" + wb
                return wb
            if any(n.startswith("ppt/slides/") for n in names):
                return pptx_text(z)
            if "Document.xml" in names and ext in (".fcstd", ".zip"):
                return freecad_text(z)
            if "content.xml" in names:  # OpenDocument
                slow_skip = time.time() > SLOW_AFTER
                made = converted(path, {".ods": "xlsx", ".odp": "pptx"}.get(ext, "docx"))
                body = z.read("content.xml").decode("utf-8", "replace")
                body = re.sub(r"</text:p>\s*</table:table-cell>\s*(?=<table:(?:covered-)?table-cell)", " | ", body)
                plain_od = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</(?:text:p|text:h|table:table-row)>", "\n", re.sub(r"<text:tab/>", "\t", body))))
                return made or (("[warning: LibreOffice conversion skipped after time limit]\n" if slow_skip else "") + plain_od)
            return archive_text(z)
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":  # Office before 2007, or an Outlook message
        with open(path, "rb") as f:
            raw = f.read(60_000_000)
        if ext == ".msg":
            return msg_text(raw)
        if ext in (".xls", ".xlt"):
            try:
                return xls_text(path)
            except TimeoutError:
                raise
            except Exception:
                pass
        slow_skip = time.time() > SLOW_AFTER
        made = converted(path, {".xls": "xlsx", ".xlt": "xlsx", ".ppt": "pptx", ".pps": "pptx"}.get(ext, "docx"))
        if made and made.strip():
            return made
        if ext == ".doc" and shutil.which("catdoc"):
            return subprocess.run(["catdoc", "-w", path], capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
        found = strings_of(raw)
        warn = "[warning: LibreOffice conversion skipped after time limit] " if slow_skip else ""
        return f"{warn}[only loose words could be read from this old file]\n" + "\n".join(found[:20_000]) if found else None
    if head[:15] == b"SQLite format 3":
        return database_text(path)
    if ext in (".step", ".stp", ".stl", ".obj", ".ply"):
        with open(path, "rb") as f:
            raw = f.read(150_000_000)
        try:
            return solid_text(raw, ext)
        except TimeoutError:
            raise
        except Exception:
            pass
    is_eml = ext == ".eml" or bool(re.match(rb"(?:Return-Path|Received|From|Delivered-To|MIME-Version|Message-ID): ?[^\n]+\r?\n[\w-]+: ?", head))
    read_cap = 120_000_000 if ext == ".ifc" else 32_000_000 if ext == ".dxf" else 60_000_000 if is_eml else limit
    with open(path, "rb") as f:
        raw = f.read(read_cap)
    if is_eml:
        return mail_text(raw, truncated_bytes=size if size > read_cap else 0)
    text = decoded(raw)
    if text is None:
        return None
    trunc_note = f"\n[TRUNCATED: file is {size:,} bytes; only the first {read_cap:,} bytes were read]\n" if size > read_cap else ""
    # a note may speak of a format, or hold a sample of it: the kind is in the first words, or in the file's name
    if ext == ".ifc" or text.lstrip()[:12].upper() == "ISO-10303-21" and "FILE_SCHEMA(('IFC" in text[:4000]:
        return (ifc_text(text) if re.search(r"(?m)^\s*#\d+\s*=", text) else "IFC file with no element in it\n" + text) + trunc_note
    if ext == ".dxf":
        return dxf_text(text) + trunc_note
    if text.startswith("{\\rtf"):
        return converted(path, "docx") or (("[warning: LibreOffice conversion skipped after time limit]\n" if time.time() > SLOW_AFTER else "") + rtf_text(text))
    if len(text) > 2000:  # pictures and other data written as letters; a table of digits without spaces is not one
        coded = lambda m: sum(map(str.isalpha, m.group(0)[:4000])) > 0.3 * len(m.group(0)[:4000])
        text = re.sub(r"[A-Za-z0-9+/]{400,}={0,2}|(?:[A-Za-z0-9+/]{60,100}\n){8,}(?:(?:[A-Za-z0-9+/]{4})+={0,2}(?![^\n]))?", lambda m: f"[{len(m.group(0)):,} characters of encoded data]" if coded(m) else m.group(0), text)
    notes = ext in (".md", ".txt", ".csv", ".tsv", ".rst", ".log", ".py", ".json", ".yaml", ".yml")
    if re.match(r"\s*<(?:!DOCTYPE\s+html|html|\?xml" + ("" if notes else r"|[A-Za-z][\w:.-]*[\s>]") + ")", text, re.I):
        page = bool(re.match(r"(?:\s|<!--.*?-->|<\?.*?\?>)*<(?:!DOCTYPE\s+html|html)\b", text[:4000], re.I | re.S))
        return markup_text(text, page) + trunc_note
    return text + trunc_note

def text_within(path, seconds):
    """text_of for a file that may take only so long: past that its pages are read plainly, and past half as much again it is given up."""
    global SLOW_AFTER
    before = SLOW_AFTER
    if before > 0 and time.time() >= before:
        SLOW_AFTER = time.time() + max(seconds * 4 // 5, 1)
    def late(*_):
        global SLOW_AFTER
        SLOW_AFTER = 0
        signal.signal(signal.SIGALRM, stop)
        signal.alarm(max(seconds // 2, 1))
    def stop(*_):
        signal.alarm(5)  # should the code below catch this one
        raise TimeoutError(f"reading it took more than {seconds} seconds")
    signal.signal(signal.SIGALRM, late)
    signal.alarm(seconds)
    try:
        return text_of(path)
    finally:
        signal.alarm(0)
        SLOW_AFTER = before
'''


# Makes a PDF of a CAD drawing or an Office file, so that view_image can show it page by page. It runs in
# the task container. argv: the file, or file!part for a part of a Word file or an archive; the path to
# write, without an extension. It prints MADE, the file made, and what its pages are.
DRAWING = r'''
import io
import os, re, shutil, subprocess, sys, tempfile, zipfile
path, out = sys.argv[1:3]
folder = tempfile.mkdtemp(prefix="ple_draw_")

def drawing(path):
    """Each layout of a DXF drawing as a page: black lines on white, hatches as outlines so that they hide no text."""
    try:
        import ezdxf, pymupdf
        from ezdxf import recover
        from ezdxf.addons.drawing import Frontend, RenderContext, config, layout, pymupdf as backend
    except ImportError as exc:
        sys.exit(f"no library here draws a DXF ({exc}); its text copy lists the texts and shapes of each layer with their coordinates")
    try:
        doc = ezdxf.readfile(path)
    except Exception:
        doc, _ = recover.readfile(path)
    look = config.Configuration(background_policy=config.BackgroundPolicy.WHITE, color_policy=config.ColorPolicy.BLACK,
                                hatch_policy=config.HatchPolicy.SHOW_OUTLINE)
    sheets = [("model space", doc.modelspace())] + [(f"sheet {n}", doc.layout(n)) for n in doc.layout_names_in_taborder() if n != "Model"]
    book, names = pymupdf.open(), []
    for name, sheet in sheets:
        if any(e.dxftype() != "VIEWPORT" for e in sheet):
            made = backend.PyMuPdfBackend()
            Frontend(RenderContext(doc), made, config=look).draw_layout(sheet)
            data = made.get_pdf_bytes(layout.Page(0, 0, layout.Units.mm, layout.Margins.all(5), max_width=420, max_height=297))
            book.insert_pdf(pymupdf.open(stream=data, filetype="pdf"))
            names.append(name)
    if not names:
        sys.exit("the drawing is empty")
    book.save(out + ".pdf")
    return "; ".join(f"page {i + 1}: {n}" for i, n in enumerate(names))

def one_wide(path):
    """A copy of a workbook whose sheets print one page wide, or the workbook itself."""
    try:
        import openpyxl
        with zipfile.ZipFile(path) as z:
            if any(n.startswith(("xl/charts/", "xl/drawings/")) for n in z.namelist()):
                return path  # openpyxl would lose its charts
        book, made = openpyxl.load_workbook(path), os.path.join(folder, os.path.basename(path))
        for sheet in book.worksheets:
            sheet.sheet_properties.pageSetUpPr = openpyxl.worksheet.properties.PageSetupProperties(fitToPage=True)
            sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
            sheet.page_setup.orientation = "landscape" if sheet.max_column > 6 else "portrait"
        book.save(made)
        return made
    except Exception:
        return path

def printed(path, to):
    """An Office file as LibreOffice prints it, or in MuPDF's simpler layout."""
    office, ext = shutil.which("soffice") or shutil.which("libreoffice"), os.path.splitext(path)[1].lower()
    if office:
        path = one_wide(path) if ext in (".xlsx", ".xlsm") else path
        subprocess.run([office, "--headless", f"-env:UserInstallation=file://{folder}/profile", "--convert-to", to, "--outdir", folder, path], capture_output=True, timeout=150)
        made = os.path.join(folder, os.path.splitext(os.path.basename(path))[0] + "." + to)
        if os.path.exists(made):
            shutil.move(made, f"{out}.{to}")
            return "as LibreOffice prints it"
    if ext.startswith((".xls", ".ods")):
        sys.exit("no program here prints a workbook; read_file shows its sheets, with values and formulas")
    try:
        import pymupdf
    except ImportError:
        sys.exit("nothing here can draw this file; its text copy has its words and tables")
    data = pymupdf.open(path).convert_to_pdf()
    with open(out + ".pdf", "wb") as f:
        f.write(data)
    return "in a simple layout: fonts, page breaks and the place of pictures differ from the real one"

try:
    if not os.path.isfile(path if os.path.exists(path) else path.split("!", 1)[0]):
        sys.exit("there is no such file")
    if "!" in path and not os.path.exists(path):
        path, part = path.split("!", 1)
        with zipfile.ZipFile(path) as z:
            if part not in z.namelist():
                sys.exit(f"there is no {part} in it; it holds " + ", ".join(n for n in z.namelist() if not n.endswith((".xml", ".rels", "/")))[:1500])
            path = os.path.join(folder, os.path.basename(part))
            with open(path, "wb") as f:
                f.write(z.read(part))
    ext = os.path.splitext(path)[1].lower()
    if ext == ".dxf":
        said = drawing(path)
    elif ext in (".emf", ".wmf"):
        said = printed(path, "png")
    elif re.fullmatch(r"\.(?:pdf|png|jpe?g|gif|bmp|tiff?|webp)", ext):
        shutil.copy(path, out + ext)
        said = ""
    else:
        said = printed(path, "pdf")
    made = next(out + e for e in (".pdf", ".png", ext) if os.path.exists(out + e))
    print("MADE", made, said)
finally:
    shutil.rmtree(folder, ignore_errors=True)
'''


def source(code: str = READERS) -> str:
  """Python source that defines what `code` defines. It is packed, so that a command with it stays short."""
  packed = base64.b64encode(zlib.compress(code.encode("utf-8"), 9)).decode("ascii")
  return f'import base64, zlib\nexec(zlib.decompress(base64.b64decode("{packed}")).decode("utf-8"), globals())\n'
