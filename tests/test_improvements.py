"""Offline regression tests for harness repairs, compaction and content checks."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import zipfile

os.environ["MODEL_NAME"] = "test-model"  # the sizes these tests pin are not those of the shipped model
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks
import config
from core.context import Context
from core.gateway import Gateway, Reply
from core.util import marked, parse_arguments
from harness import Agent
import intake
import taskbridge


class _FakeSession:
  def __init__(self, workdir="/tmp/ple_test_ws", instruction="Write output/report.md."):
    self.workdir = workdir
    self.instruction = instruction
    self.final_message = ""
    self.limits = {}
    self.mcp_servers = []
    self.logs = []
    self.files = {}

  def time_left(self):
    return 1800.0

  async def log(self, msg):
    self.logs.append(msg)

  async def exec(self, command, timeout_sec=60):
    return {"ok": True, "exit_code": 0, "output": "", "timed_out": False}

  async def write_file(self, path, data, append=False):
    text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
    self.files[path] = (self.files.get(path, "") + text) if append else text
    return len(text.encode("utf-8"))

  async def read_file(self, path):
    if path in self.files:
      return self.files[path].encode("utf-8")
    raise taskbridge.TaskError(f"missing {path}")

  async def record(self, payload):
    pass


def _reply(text="", calls=None, finish="stop"):
  r = Reply()
  r.text = text
  r.calls = {
      k: {**v, "extra": v.get("extra", {}), "function_extra": v.get("function_extra", {})}
      for k, v in (calls or {}).items()
  }
  r.finish = finish
  return r


class HarnessImprovementsTests(unittest.TestCase):
  def test_repair_arguments_strips_stray_bracket_before_comma(self):
    bad = '{"command": "python3 - <<\'PY\'\nprint(1)\nPY"], "timeout_sec": 120}'
    call = {"id": "c1", "name": "bash", "arguments": bad}
    parsed = parse_arguments(call)
    self.assertIsInstance(parsed, dict)
    self.assertEqual(parsed["timeout_sec"], 120)
    self.assertTrue(parsed["command"].endswith("\nPY"))

  def test_marked_places_cache_control_at_system_pinned_and_tail(self):
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "inst"},
        {"role": "user", "content": "notes"},
        {"role": "assistant", "content": "thinking"},
        {"role": "tool", "tool_call_id": "1", "content": "res"},
    ]
    with patch("core.util.CACHE_MARK", True):
      out = marked(msgs, pinned=3)
    marked_idxs = [
        i for i, m in enumerate(out)
        if isinstance(m.get("content"), list)
        and any("cache_control" in p for p in m["content"])
    ]
    self.assertEqual(marked_idxs, [0, 2, 4])

  def test_complete_none_retries_without_tools_then_plain_text(self):
    s = _FakeSession()
    a = Agent(s)
    a.messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "inst"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"command\":\"ls\"}"}}
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    calls = []

    from core.gateway import StreamBadRequest

    async def fake_stream_plain(messages, tool_choice, reserve, head=None, effort=None, no_tools=False):
      calls.append((messages, tool_choice, no_tools))
      if not no_tools:
        return _reply(text="", calls={"c2": {"id": "c2", "name": "bash", "arguments": "{}"}}, finish="tool_calls")
      if any("tool_calls" in m for m in messages):
        raise StreamBadRequest("tool_calls requires tools")
      return _reply(text="Final plain summary.", finish="stop")

    a.stream = fake_stream_plain
    reply = asyncio.run(a.complete("none"))
    self.assertEqual(reply.text, "Final plain summary.")
    self.assertEqual(len(calls), 2)  # with tools, then straight to the record of the turns
    self.assertFalse(calls[0][2])
    self.assertTrue(calls[1][2])
    self.assertFalse(any("tool_calls" in m or m["role"] in ("assistant", "tool") for m in calls[1][0]))

  def test_compaction_mechanical_only_consolidation_and_tail_trim(self):
    s = _FakeSession()
    a = Agent(s)
    a.context_window = 24000
    a.output_ceiling = 4000
    a.max_output = 4000
    a.effort = {}
    complete_calls = []

    async def fake_complete(tool_choice="auto", messages=None, head=None, effort=None):
      complete_calls.append((tool_choice, messages))
      return _reply(
          text="1. Required deliverables: output/report.md.\n"
               "2. Sources: spec.md inspected.\n"
               "3. Derived numbers: load = 42.5 kN (spec Section 3.1).\n"
               "4. Files written and next steps: finalize report." * 2,
          finish="stop",
      )

    a.complete = fake_complete
    # Test mechanical_only never invokes complete("none")
    a.messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "inst"},
    ]
    for i in range(6):
      a.messages.append({"role": "assistant", "content": None, "tool_calls": [
          {"id": str(i), "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
      ]})
      a.messages.append({"role": "tool", "tool_call_id": str(i), "content": f"R{i}-" + ("x" * 16000)})
    a.prompt_tokens = a.estimate_prompt_tokens()
    self.assertTrue(asyncio.run(a.compact(mechanical_only=True)))
    self.assertEqual(complete_calls, [])

    # Test a full compaction: notes carried forward, and a large tail trimmed
    a.notes_texts = ["Prior note block 1"]
    a.messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "inst"},
        {"role": "user", "content": f"{config.NOTES_HEAD}:\n[notes 1 of 1]\nPrior note block 1"},
    ]
    for i in range(10):
      a.messages.append({"role": "assistant", "content": None, "tool_calls": [
          {"id": f"m{i}", "type": "function", "function": {"name": "bash", "arguments": "{}"}}
      ]})
      a.messages.append({"role": "tool", "tool_call_id": f"m{i}", "content": f"T{i}-" + ("z" * 12000)})
    a.prompt_tokens = a.estimate_prompt_tokens()
    import core.context as ctx_mod
    with patch.multiple(ctx_mod, COMPACT_AT_TOKENS=20000, KEEP_RECENT_RESULTS=12, COMPACT_LOW_SHARE=0.50):
      ok = asyncio.run(a.compact())
    self.assertTrue(ok)
    self.assertEqual(len(complete_calls), 1)
    # Consolidated note holds only latest note label [notes 2 of 2], not [notes 1 of 2]
    pinned_note = a.messages[2]["content"]
    self.assertIn("[notes 2 of 2]", pinned_note)
    self.assertNotIn("[notes 1 of 2]", pinned_note)
    self.assertIn("Files the task asks to be written: output/report.md", pinned_note)
    # Tail 12KB results were also trimmed to stay well under low share
    self.assertLessEqual(a.estimate_prompt_tokens(), 10000)

  def test_checks_xlsx_register_trailing_placeholder_ns0_docx_and_stale_zip(self):
    with tempfile.TemporaryDirectory() as tmp:
      root = os.path.join(tmp, "ws")
      text_dir = os.path.join(tmp, "txt")
      out_path = os.path.join(tmp, "report.txt")
      os.makedirs(os.path.join(root, "output"), exist_ok=True)
      os.makedirs(os.path.join(root, "old"), exist_ok=True)
      os.makedirs(text_dir, exist_ok=True)
      with open(os.path.join(root, "old", "legacy.pdf"), "wb") as f:
        f.write(b"%PDF-1.4\n%%EOF\n")
      os.makedirs(os.path.join(text_dir, "old"), exist_ok=True)
      with open(os.path.join(text_dir, "old", "legacy.pdf.txt"), "w") as f:
        f.write("Superseded 2018 spec.")

      start = os.path.join(tmp, "start")
      with open(start, "w"):
        pass
      import time
      time.sleep(0.02)

      # 1) Markdown with trailing placeholder + verbatim [page N] markers
      md_path = os.path.join(root, "output", "memo.md")
      with open(md_path, "w") as f:
        f.write("# Memo\n\nSection 1 has sufficient content.\n\nnarrative placeholder\n\n[page 1]\nraw dump\n[page 2]\nmore raw dump\n")

      # 2) DOCX with ns0: prefix + XML entity
      docx_path = os.path.join(root, "output", "brief.docx")
      with zipfile.ZipFile(docx_path, "w") as z:
        z.writestr("word/document.xml", '<ns0:document xmlns:ns0="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><ns0:body><ns0:p><ns0:r><ns0:t>' + ("Word text TBD placeholder. " * 25) + '</ns0:t></ns0:r></ns0:p></ns0:body></ns0:document>')

      # 3) XLSX with register sheet referencing superseded doc
      xlsx_path = os.path.join(root, "output", "compliance_register.xlsx")
      with zipfile.ZipFile(xlsx_path, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Compliance Register" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", '<sst><si><t>Document</t></si><si><t>Clause</t></si><si><t>Value</t></si><si><t>old/legacy.pdf</t></si><si><t>1.1</t></si><si><t>99</t></si></sst>')
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row><row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2" t="s"><v>4</v></c><c r="C2" t="s"><v>5</v></c></row></sheetData></worksheet>')

      # 4) Stale zip holding outdated copy with its own defect even though loose file exists
      good_csv = os.path.join(root, "output", "clean.csv")
      with open(good_csv, "w") as f:
        f.write("a,b\n1,2\n")
      zip_path = os.path.join(root, "output", "submission.zip")
      with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr("output/clean.csv", "a,b\n")  # differs (header-only!)

      import subprocess
      # Standalone execution must not depend on an earlier suite creating the
      # harness's global scratch directory.
      with patch.object(checks, "REPORT_PATH", os.path.join(tmp, "checks.json")):
        cmd = checks.command(root, start, "Write `output/memo.md`, `output/brief.docx`, `output/compliance_register.xlsx`, `output/submission.zip`.", True, "", True)
        subprocess.run(["bash", "-c", cmd], check=True)
        with open(checks.REPORT_PATH, "rb") as rf:
          parsed = checks.parse(rf.read())
      joined = "\n".join(parsed)
      self.assertIn("narrative placeholder", joined)
      self.assertIn("verbatim '[page N]' PDF extraction markers", joined)
      self.assertIn("row 2 cites 'legacy.pdf', which its path marks superseded", joined)
      self.assertNotIn("CHECK: output/compliance_register.xlsx: sheet Compliance Register: register:", joined)
      self.assertIn("differs from the current file", joined)
      self.assertIn("no data rows", joined)

  def test_intake_unxml(self):
    import subprocess
    with tempfile.TemporaryDirectory() as tmp:
      with zipfile.ZipFile(os.path.join(tmp, "note.docx"), "w") as z:
        z.writestr("word/document.xml", '<ns0:p><ns0:t>Line 1</ns0:t></ns0:p><ns0:p><ns0:t>Line 2</ns0:t></ns0:p>')
      subprocess.run(["bash", "-c", intake.command(tmp, "Check note.docx")], check=True)
      txt_copy = Path(intake.TEXT_DIR, "note.docx.txt").read_text(encoding="utf-8")
      self.assertEqual(txt_copy.strip().splitlines()[-2:], ["Line 1", "Line 2"])  # below a line that says how it was read

  def book(self, path, rows, name="Loads"):
    """A workbook of one sheet, its rows given as the XML of their cells."""
    sheet = "".join(f"<row>{r}</row>" for r in rows)
    with zipfile.ZipFile(path, "w") as z:
      z.writestr("xl/workbook.xml", f'<workbook><sheets><sheet name="{name}" sheetId="1" r:id="rId1"/></sheets></workbook>')
      z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
      z.writestr("xl/worksheets/sheet1.xml", f"<worksheet><sheetData>{sheet}</sheetData></worksheet>")

  CELLS = [
      '<c r="A1"><v>1</v></c><c r="B1" s="4"/><c r="C1"><v>3</v></c>',  # a blank cell with a style keeps its place
      '<c r="B2"><v>22</v></c><c r="D2"><v>44</v></c>',  # cells left out altogether
      '<c><v>5</v></c><c><v>6</v></c>',  # no addresses: in order
      '<c r="A4"><f>SUM(A1:A3)</f><v></v></c><c r="B4"><f>A4&gt;1</f></c><c r="C4"><f>1+1</f><v>2</v></c>',
      '<c r="A5"><v>7</v></c><c r="B5" t="str"><f>IF(A5="","",1)</f><v></v></c><c r="C5"><v>9</v></c>',  # a stored empty text
      '<c r="A6"><v>8</v></c><c r="CZ6"><v>99</v></c>',  # far to the right of the table
  ]

  def test_intake_keeps_workbook_values_under_their_headers(self):
    import subprocess
    with tempfile.TemporaryDirectory() as tmp:
      self.book(os.path.join(tmp, "loads.xlsx"), self.CELLS)
      subprocess.run(["bash", "-c", intake.command(tmp, "Check loads.xlsx")], check=True)
      lines = Path(intake.TEXT_DIR, "loads.xlsx.txt").read_text(encoding="utf-8").strip().split("\n")
    self.assertEqual("Workbook with the sheets Loads", lines[0])
    self.assertEqual(["[Loads]", "1 |  | 3", " | 22 |  | 44", "5 | 6", "=SUM(A1:A3) | =A4>1 | 2", "7 |  | 9"],
                     [x.rstrip() if x[:1] != " " else x for x in lines[1:7]])
    self.assertEqual("8 | [column 104] 99", lines[7])

  def test_the_checks_and_the_reader_read_a_workbook_the_same_way(self):
    import readers
    import re as _re
    with tempfile.TemporaryDirectory() as tmp:
      path = os.path.join(tmp, "loads.xlsx")
      self.book(path, self.CELLS)
      space = {"html": __import__("html"), "os": os, "re": _re}
      exec(checks.XLSX_ROWS, space)
      reader = {}
      exec(readers.READERS, reader)
      with zipfile.ZipFile(path) as z:
        rows = space["xlsx_rows"](z)["Loads"]
        (title, text), = reader["xlsx_sheets"](z)
    self.assertEqual(["1", "", "3"], rows[0])
    self.assertEqual(["", "22", "", "44"], rows[1])
    self.assertEqual(["5", "6"], rows[2])
    self.assertEqual(["=SUM(A1:A3)", "=A4>1", "2"], rows[3])
    self.assertEqual(["7", "", "9"], rows[4])
    self.assertEqual("99", rows[5][103])
    self.assertEqual("Loads", title)
    for row, line in zip(rows[:5], text.split("\n")):
      self.assertEqual(row, [c.strip() for c in line.split("|")])

  def test_formula_cells_are_judged_by_what_the_task_asks(self):
    import subprocess
    def found(instruction, cells):
      with tempfile.TemporaryDirectory() as tmp:
        start = os.path.join(tmp, "start")
        Path(start).touch()
        os.utime(start, (time.time() - 60,) * 2)
        os.makedirs(os.path.join(tmp, "ws"))
        self.book(os.path.join(tmp, "ws", "book.xlsx"), cells)
        subprocess.run(["bash", "-c", checks.command(os.path.join(tmp, "ws"), start, instruction)], check=True)
        return [x for x in json.loads(Path(checks.REPORT_PATH).read_text()) if "formula" in x]
    open_cells = ['<c r="A1"><f>1+1</f><v></v></c>']
    plain = found("Write book.xlsx.", open_cells)
    self.assertTrue(plain and not plain[0].startswith("CHECK: "), plain)
    self.assertFalse(found("Write book.xlsx.", ['<c r="A1" t="str"><f>IF(B1="","",1)</f><v></v></c>']))
    refused = found("Write book.xlsx. Cells are read as stored values, so write numbers, not formulas.", open_cells)
    self.assertTrue(refused and not refused[0].startswith("CHECK: "), refused)
    wanted = found("Write book.xlsx. Totals must be formulas referencing the line items.", open_cells)
    self.assertTrue(wanted and wanted[0].startswith("CHECK: ") and "keep them" in wanted[0], wanted)
    self.assertFalse(found("Write book.xlsx. ### Live formulas\nA workbook without cached values is acceptable.", open_cells))

  def test_leave_keeps_the_answer_and_logs_the_status(self):
    s = _FakeSession()
    a = Agent(s)
    a.vision_unavailable = True
    a.vision_unknown_paths = ["drawings/E-201.png"]
    asyncio.run(a.leave("Full engineering answer."))
    # the graded answer is the model's own; the harness's status goes to the run log
    self.assertEqual("Full engineering answer.", s.final_message)
    self.assertTrue(any(l.startswith("final status") and "took no images" in l and "E-201.png" in l for l in s.logs))

  def test_parallel_read_file_execution_preserves_order_and_final_message_guard(self):
    s = _FakeSession()
    a = Agent(s)
    active = 0
    max_active = 0
    order = []

    async def fake_timed_tool(name, args):
      nonlocal active, max_active
      active += 1
      max_active = max(max_active, active)
      await asyncio.sleep(0.02 if args["path"] == "a.md" else 0.005)
      order.append(args["path"])
      active -= 1
      return f"contents of {args['path']}"

    long_summary = "Detailed engineering summary: " + ("load = 12.5 kN; " * 50)
    turns = iter([
        _reply(
            text="",
            calls={
                "c1": {"id": "c1", "name": "read_file", "arguments": '{"path":"a.md"}'},
                "c2": {"id": "c2", "name": "read_file", "arguments": '{"path":"b.md"}'},
            },
            finish="tool_calls",
        ),
        _reply(text=long_summary, finish="stop"),
        _reply(text="Added row 4 and rebuilt submission.zip.", finish="stop"),
    ])

    async def fake_complete(*args, **kwargs):
      return next(turns)

    a.timed_tool = fake_timed_tool
    a.complete = fake_complete
    a.preflight_task_files = AsyncMock()
    a.preflight_named = AsyncMock()
    a.scan_workspace = AsyncMock()
    a.connect_mcp = AsyncMock(return_value="")

    notes = iter(["Fix row 4.", ""])

    async def fake_finish_note(text):
      return next(notes)

    a.finish_note = fake_finish_note
    final = asyncio.run(a.run())

    self.assertEqual(max_active, 2)
    tool_msgs = [m for m in a.messages if m["role"] == "tool"]
    self.assertEqual([m["tool_call_id"] for m in tool_msgs], ["c1", "c2"])
    self.assertTrue(tool_msgs[0]["content"].startswith("contents of a.md"))
    self.assertTrue(tool_msgs[1]["content"].startswith("contents of b.md"))
    self.assertIn("Detailed engineering summary", final)
    # a brief reply to the finish check is added to the full answer, not put in its place
    self.assertTrue(final.startswith("Detailed engineering summary"))
    self.assertIn("Added row 4", final)

  def test_reasoning_content_excluded_from_token_budget_and_shrink_keeps_calibration(self):
    s = _FakeSession()
    a = Agent(s)
    a.context_window = 131072
    a.output_ceiling = 32000
    a.max_output = 32000
    with patch("core.context.COMPACT_AT_TOKENS", 82000):
      a.messages = [
          {"role": "system", "content": "sys"},
          {"role": "user", "content": "inst"},
      ]
      for i in range(10):
        a.messages.append({
            "role": "assistant",
            "content": "step",
            "reasoning_content": "hidden chain of thought " * 2500,
            "tool_calls": [{"id": f"r{i}", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
        })
        a.messages.append({"role": "tool", "tool_call_id": f"r{i}", "content": f"R{i}-" + ("a" * 10000)})
      a.prompt_tokens = 44596
      a.measured_at = len(a.messages) - 1
      # Historical reasoning_content must not inflate estimate into phantom >82K compaction.
      self.assertLess(a.next_tokens(), 60000)

      # Shrinking old tool results must preserve positive provider calibration offset.
      with patch("core.context.COMPACT_AT_TOKENS", 20000):
        before_est = a.estimate_prompt_tokens()
        a.prompt_tokens = before_est + 4000
        a.measured_at = len(a.messages)
        with patch("core.context.KEEP_RECENT_RESULTS", 1), patch("core.context.COMPACT_LOW_SHARE", 0.5):
          changed = asyncio.run(a.compact(mechanical_only=True))
      self.assertTrue(changed)
      self.assertEqual(a.measured_at, len(a.messages))  # the new count covers all of them
      self.assertEqual(a.prompt_tokens, a.estimate_prompt_tokens() + 4000)
      self.assertEqual(a.next_tokens(), a.prompt_tokens)

  def test_complete_none_retries_after_empty_plain_stop(self):
    s = _FakeSession()
    a = Agent(s)
    a.effort = {"reasoning_effort": "high"}
    a.messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "inst"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    calls = []

    async def fake_stream_empty_then_plain(messages, tool_choice, reserve, head=None, effort=None, no_tools=False):
      calls.append((messages[-1]["content"], no_tools, effort))
      if len(calls) < 2:
        return _reply(text="", calls={"x": {"id": "x", "name": "bash", "arguments": "{}"}}, finish="tool_calls")
      if len(calls) == 2:
        return _reply(text="", calls={}, finish="stop")
      return _reply(text="The complete answer.", calls={}, finish="stop")

    a.stream = fake_stream_empty_then_plain
    with patch("core.gateway.SIDE_EFFORT", "low"):
      reply = asyncio.run(a.complete("none"))
    self.assertEqual(reply.text, "The complete answer.")
    self.assertEqual(len(calls), 3)
    self.assertEqual(calls[2][2], "low")
    self.assertIn("no visible text", calls[2][0])

    # an unknown tool's error names the tools there are
    unknown_err = asyncio.run(Agent(s).dispatch_tool("run_bash", {"cmd": "ls"}))
    self.assertIn("there is no tool named run_bash", unknown_err)
    self.assertIn("bash", unknown_err)

  def test_intake_note_counts_omitted_files(self):
    raw = json.dumps({
        "docs": [
            {"path": "docs/spec.pdf", "copies": [], "chars": 20000, "cut": False,
             "score": 10.0, "hits": ["limit"], "passage": "x", "title": "Spec"},
        ],
        "other": [],
        "scanned": [],
        "omitted": 17,
    })
    scan = intake.Intake(raw)
    self.assertIn("17 further workspace files omitted", scan.note())

  def test_regex_hygiene_terms_and_non_evidence_images(self):
    terms = intake.terms_of("Designer at Company wants a Word memo for Phase 1 on E119 and CFDME-2025-041 ampacity.")
    for noise in ("Designer", "Company", "Word", "Phase"):
      self.assertNotIn(noise, terms)
    for keep in ("E119", "CFDME-2025-041", "ampacity"):
      self.assertIn(keep, terms)

    idx = json.dumps({
        "docs": [],
        "other": [
            "tools/mcp_servers/powerpoint_v2/captures/ribbon/screenshot.webp",
            "assets/company_logo.png",
            "drawings/E-201_plan.png",
        ],
        "scanned": [],
    })
    it = intake.Intake(idx)
    it.add_images("Inspect the sheet plan and compute the load.")
    key_paths = [d["path"] for d in it.key]
    self.assertEqual(key_paths, ["drawings/E-201_plan.png"])

  def test_images_the_task_names_come_before_the_others(self):
    sheets = [f"drawings/A-{i:02d}.png" for i in range(1, 15)] + ["drawings/Z-90.png"]
    scan = intake.Intake(json.dumps({"docs": [], "other": sheets, "scanned": []}), named=["Z-90.png"])
    scan.add_images("Read the dimensions from drawing Z-90.png.")
    paths = [d["path"] for d in scan.key]
    self.assertEqual("drawings/Z-90.png", paths[0])
    self.assertEqual(sheets[:11], paths[1:])  # twelve in all


class StreamShapes(unittest.TestCase):
  """Odd but legal stream shapes from other model families must not crash the run."""

  def test_content_given_as_a_list_of_parts_is_joined(self):
    from core.gateway import content_text
    self.assertEqual(content_text([{"type": "text", "text": "a"}, "b", SimpleNamespace(text="c")]), "abc")
    self.assertEqual(content_text(None), "")
    self.assertEqual(content_text("plain"), "plain")

  def test_output_limit_spellings_become_length(self):
    from core.gateway import normal_finish
    for spelling in ("length", "max_tokens", "MAX_TOKENS", "max_output_tokens"):
      self.assertEqual(normal_finish(spelling), "length")
    self.assertEqual(normal_finish("stop"), "stop")
    self.assertIsNone(normal_finish(None))

  def test_arguments_sent_as_an_object_are_made_a_string(self):
    from core.gateway import Reply
    reply = Reply()
    part = SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="bash", arguments={"command": "ls"}))
    reply.add_call(part)
    self.assertEqual(json.loads(reply.calls[0]["arguments"]), {"command": "ls"})

  def test_checklist_sent_as_a_json_string_is_accepted(self):
    import harness
    agent = harness.Agent.__new__(harness.Agent)
    agent.todo = []
    out = agent.update_todo(json.dumps([{"text": "write report", "status": "pending"}]))
    self.assertFalse(out.startswith("error"), out)
    self.assertEqual(len(agent.todo), 1)

  def test_complete_none_asks_again_when_the_reply_is_a_tool_call_written_as_text(self):
    s = _FakeSession()
    a = Agent(s)
    a.messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "inst"},
    ]
    calls = []
    glm = "<tool_call>read_file<arg_key>path</arg_key><arg_value>task.md</arg_value></tool_call>"

    async def fake_stream(messages, tool_choice, reserve, head=None, effort=None, no_tools=False):
      calls.append((messages[-1]["content"], no_tools))
      return _reply(text=glm if len(calls) == 1 else "1. Deliverables: output/report.md. " * 8, finish="stop")

    a.stream = fake_stream
    reply = asyncio.run(a.complete("none"))
    self.assertTrue(reply.text.startswith("1. Deliverables"))
    self.assertEqual(len(calls), 2)
    self.assertTrue(calls[1][1])  # asked again without tools
    self.assertEqual(calls[1][0], "inst")  # the request itself, with no word on the refused reply
    self.assertTrue(any("tool call written as text" in x for x in s.logs), s.logs)

  def test_a_side_request_of_its_own_goes_out_without_tools(self):
    s = _FakeSession()
    a = Agent(s)
    a.messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "inst"}]
    sent = []

    async def fake_stream(messages, tool_choice, reserve, head=None, effort=None, no_tools=False):
      sent.append((no_tools, messages))
      return _reply(text="1. Write the memo.\n2. State the date.", finish="stop")

    a.stream = fake_stream
    self.assertIn("State the date", asyncio.run(a.side_text("Split the task.", "the task")))
    self.assertEqual([x[0] for x in sent], [True])  # nothing cached to keep, so no tools to call
    turns = [{"role": "user", "content": "inst"}, {"role": "assistant", "content": "I read it."}, {"role": "user", "content": "Write notes."}]
    asyncio.run(a.complete("none", messages=turns))
    self.assertEqual(sent[-1], (False, turns))  # the notes request keeps the worker's cached prompt

  def test_complete_none_returns_the_text_call_when_every_retry_is_one(self):
    s = _FakeSession()
    a = Agent(s)
    a.messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "inst"}]
    calls = []
    glm = "<tool_call>bash<arg_key>command</arg_key><arg_value>ls</arg_value></tool_call>"

    async def fake_stream(messages, tool_choice, reserve, head=None, effort=None, no_tools=False):
      calls.append(no_tools)
      return _reply(text=glm, finish="stop")

    a.stream = fake_stream
    reply = asyncio.run(a.complete("none"))
    self.assertEqual(calls, [False, True, True])  # once with tools, twice from the record of the turns
    self.assertIn("<tool_call>", reply.text)  # the caller decides: notes reject it, a summary drops it

  def test_the_record_of_the_turns_leaves_no_call_to_go_on_from(self):
    from core.gateway import _plain_text_messages
    from core.util import TOOL_MARKUP
    call = lambda i, name, args: {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": args}}
    turns = [
        {"role": "system", "content": "sys"}, {"role": "user", "content": "the task"},
        {"role": "user", "content": "NOTES of earlier turns"},
        {"role": "assistant", "content": "I will read the schedule.", "tool_calls": [call(1, "bash", '{"command": "cat a.csv"}'), call(2, "todo", '{"items": []}')]},
        {"role": "tool", "tool_call_id": "c1", "content": "feeder 12: 400 A" + "x" * 9000 + "TAIL"},
        {"role": "tool", "tool_call_id": "c2", "content": "saved"},
        {"role": "user", "content": [{"type": "text", "text": "page 3"}, {"type": "image_url", "image_url": {"url": "data:x"}}]},
        {"role": "assistant", "content": None, "tool_calls": [call(3, "bash", '{"command": "ls"}')]},
        {"role": "tool", "tool_call_id": "c3", "content": "b.csv"},
        {"role": "user", "content": "Write the notes now."},
    ]
    out = _plain_text_messages(turns)
    self.assertEqual([m["role"] for m in out], ["system", "user", "user", "user"])
    self.assertEqual(out[:3], turns[:3])
    text = out[-1]["content"]
    for part in ("It is over", "I will read the schedule.", "bash: {\"command\": \"cat a.csv\"}", "feeder 12: 400 A", "TAIL", "page 3", "(an image)", "b.csv"):
      self.assertIn(part, text)
    self.assertLess(len(text), 6000)  # a long result is cut
    self.assertTrue(text.endswith("END OF THE RECORD.\nWrite the notes now."), text[-80:])
    self.assertEqual(_plain_text_messages(turns[:3]), turns[:3])  # nothing to tell yet
    # a reply that goes on writing any of these marks is a call, not notes
    for line in text.splitlines():
      if line.startswith("["):
        self.assertTrue(line == "[...]" or TOOL_MARKUP.search("Let me go on.\n" + line), line)

  def test_a_model_that_answered_with_a_call_gets_the_record_first_next_time(self):
    s = _FakeSession()
    a = Agent(s)
    side = [{"role": "system", "content": "sys"}, {"role": "user", "content": "inst"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"}, {"role": "user", "content": "Write the notes."}]
    a.messages = side[:2]
    calls = []

    async def fake_stream(messages, tool_choice, reserve, head=None, effort=None, no_tools=False):
      calls.append((no_tools, [m["role"] for m in messages]))
      return _reply(text="<tool_call>bash</tool_call>" if not no_tools else "Load 42.5 kN (spec 3.1). " * 10, finish="stop")

    a.stream = fake_stream
    asyncio.run(a.complete("none", messages=side))
    self.assertEqual([c[0] for c in calls], [False, True])
    asyncio.run(a.complete("none", messages=side))
    self.assertEqual([c[0] for c in calls[2:]], [False, True])  # the whole conversation is offered first each time
    del calls[3:]
    asyncio.run(a.complete("none"))
    self.assertFalse(calls[3][0])  # the worker's own closing reply still starts from its conversation

  def test_an_endpoint_that_refuses_tool_turns_gets_the_record(self):
    from core.gateway import StreamBadRequest
    a = Agent(_FakeSession())
    side = [{"role": "user", "content": "inst"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok"}, {"role": "user", "content": "Write the notes."}]
    calls = []

    async def fake_stream(messages, tool_choice, reserve, head=None, effort=None, no_tools=False):
      calls.append(no_tools)
      if not no_tools:
        raise StreamBadRequest("tool_choice none is not supported")
      return _reply(text="The notes.", finish="stop")

    a.stream = fake_stream
    self.assertEqual(asyncio.run(a.complete("none", messages=side)).text, "The notes.")
    self.assertEqual(calls, [False, True])

  def test_text_tool_calls_of_each_family_are_recognised_and_prose_is_not(self):
    from core.util import TOOL_MARKUP, drop_tool_markup
    calls = [
        "<tool_call>read_file<arg_key>path</arg_key><arg_value>x</arg_value></tool_call>",
        '<tool_call>\n{"name": "bash", "arguments": {"command": "ls"}}\n</tool_call>',
        "<function=bash>\n<parameter=command>ls</parameter>\n</function>",
        "<|tool_calls_section_begin|><|tool_call_begin|>functions.bash:0",
        "commentary to=functions.bash <|constrain|>json<|message|>{}",
        '[TOOL_CALLS][{"name":"bash","arguments":{}}]',
        '{"name": "bash", "arguments": {"command": "ls"}}',
        # what the local Qwen wrote for its notes on lv-cable-sizing, 20 December
        'I need to read the remaining documents more carefully. Let me extract specific sections from each document.\n\n'
        '[Called tools: todo({"items": [{"text": "Read task.md and extract all requirements", "status": "done"}]})]',
        'I will go on.\n[ran] bash: {"command": "ls"}',
    ]
    for text in calls:
      self.assertTrue(TOOL_MARKUP.search(text), text)
    prose = [
        'Deliverables: design_basis.md holds {"name": "LV feeders", "circuits": 32}.',
        '{"name": "design basis", "circuits": 32}',
        "The function of each breaker and the tool call count are in the log.",
    ]
    for text in prose:
      self.assertFalse(TOOL_MARKUP.search(text), text)
    self.assertEqual(drop_tool_markup("Summary of results.<tool_call>bash<arg_key>c</arg_key>"), "Summary of results.")
    self.assertEqual(drop_tool_markup("Plain answer."), "Plain answer.")


if __name__ == "__main__":
  unittest.main()
