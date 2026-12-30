"""Targeted adversarial regression tests for general harness fixes (no model, no network)."""

import asyncio
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

HARNESS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HARNESS))
os.environ.setdefault("MODEL_API_KEY", "x")

import checks
import config
import core.util as core_util
import readers
import solids
import stages.limits as limits
import stages.quality as quality
import stages.recheck as recheck
import stages.verdicts as verdicts
import taskbridge
from core.actions import Actions, _app_keys, is_read_only
from core.budget import Budget
from core.context import Context
from core.errors import reported_failure
from core.gateway import Gateway, OutOfTime, Reply
from core.tools import Tools


def _reply(text="", calls=None, finish=None):
  r = Reply()
  r.text = text
  r.finish = finish or ("tool_calls" if calls else "stop")
  if calls:
    r.calls = calls
  return r


class VerdictsAndRecheckFixes(unittest.TestCase):
  def test_meets_with_negative_free_is_wrong_and_not_suppressed(self):
    items = [{"id": "L01", "source": "Std, 1.1", "words": "Discharge <= 1 mg/L", "figures": "1 mg/L", "clause": ""}]
    bad_row = {"limit": "L01", "item": "C4", "from": "plan.csv", "value": "3.4 mg/L", "bound": "<= 1 mg/L",
               "stated": "-", "verdict": "MEETS", "why": "assumed diluted"}
    self.assertEqual("WRONG", verdicts._kind(bad_row))
    first = verdicts.findings(items, [bad_row])
    self.assertTrue(first and first[0].startswith("WRONG: "), first)
    repeat = verdicts.findings(items, [bad_row], before=[bad_row])
    self.assertTrue(repeat and repeat[0].startswith("WRONG, as before: "), repeat)

  def test_money_bounds_rank_correctly_and_mh_1_not_money(self):
    report = {
        "task_rules": ["Line shall not exceed 50 m.", "Total cost shall not exceed $5000."],
        "register": [
            ["Spec.pdf", "2.1", "Minimum clearance around MH-1", "3 m"],
            ["Spec.pdf", "9.1", "Markup limit", "10 % maximum"],
            ["Rates of Wages.pdf", "1.1", "Minimum wage", "$20/hr"],
        ],
        "limits_summary": {},
    }
    items = verdicts.limit_list(report, [], "Design the line.")
    by_word = {i["words"]: i["worth"] for i in items if i["source"] != "the harness"}
    self.assertIn("Line shall not exceed 50 m.", by_word)
    self.assertIn("Total cost shall not exceed $5000.", by_word)
    self.assertGreater(by_word["Line shall not exceed 50 m."], by_word["Total cost shall not exceed $5000."])
    self.assertGreater(by_word["Total cost shall not exceed $5000."], by_word["Markup limit"])
    self.assertGreater(by_word["Minimum clearance around MH-1"], 2.0)  # MH-1 is not man-hours!
    self.assertNotIn("Minimum wage", by_word)

  def test_unit_conversion_area_vol_force_temp_delta_and_incompatible(self):
    # Area & volume (ASCII & superscript)
    self.assertLess(verdicts.room({"value": "10 m2", "bound": "<= 100 ft2"}), 0.0)
    self.assertGreater(verdicts.room({"value": "10 m2", "bound": ">= 100 ft2"}), 0.0)
    self.assertGreater(verdicts.room({"value": "10 ft²", "bound": "<= 1 m²"}), 0.0)
    self.assertGreater(verdicts.room({"value": "10 m3/h", "bound": "<= 50 gpm"}), 0.0)  # 44.03 gpm <= 50 gpm
    self.assertLess(verdicts.room({"value": "12 m3/h", "bound": "<= 50 gpm"}), 0.0)  # 52.83 gpm > 50 gpm
    # Force vs mass (lbf must stay force, never lb mass)
    self.assertIsNotNone(verdicts.room({"value": "100 N", "bound": "<= 25 lbf"}))
    self.assertIsNone(verdicts.room({"value": "20 lbf", "bound": "<= 10 lb"}))
    # Temperature (spaced deg C/F, margin preserved in bound unit, delta-T)
    self.assertAlmostEqual(0.0, verdicts.room({"value": "100 C", "bound": "<= 212 F"}), places=4)
    self.assertLess(verdicts.room({"value": "100 deg C", "bound": "<= 100 deg F"}), 0.0)
    self.assertGreater(verdicts.room({"value": "10 C", "bound": "<= 50.4 F"}), 0.005)  # not crushed to 0.0 via K
    self.assertLess(verdicts.room({"value": "20 F", "bound": "<= 10 C", "why": "temperature rise"}), 0.0)
    self.assertIsNone(verdicts.room({"value": "10 kg", "bound": "<= 5 m"}))

    # limits.py exec namespace
    ns = {"re": __import__("re"), "os": os}
    exec(checks.NUMBERS + checks.UNITS_CONV + checks.CLAUSES + checks.WORDED, ns)
    snippet = limits.LIMITS_SCRIPT.split("UPPER = ")[1].split("LENGTH = ")[0]
    ns["short"] = lambda x, n=400: str(x)[:n]
    exec("UPPER = " + snippet, ns)
    self.assertTrue(ns["beyond"]("must not exceed 1 ft", "15 in against 1 ft"))
    self.assertFalse(ns["beyond"]("must not exceed 1 ft", "10 in against 1 ft"))
    self.assertTrue(ns["beyond"]("must not exceed 1 ft", {"value": "15 in", "bound": "<= 1 ft"}))
    self.assertTrue(ns["beyond"]("must not exceed 12 in", {"value": "13 in", "bound": "<= 1 ft"}))
    self.assertFalse(ns["beyond"]("must not exceed 10 m", "20 kg against 10 m"))  # incompatible -> None -> False
    self.assertTrue(ns["beyond"]("temperature rise must not exceed 10 C", "20 F against 10 C"))
    self.assertTrue(ns["beyond"]("must not exceed 10 m2", "150 ft2 against 10 m2"))
    self.assertIsNone(ns["worst_pair"]({"value": "10 m", "bound": "20 kg"}))

  def test_measured_files_prose_boundary_and_unique_basename(self):
    class Probe(recheck.Recheck):
      pass
    p = Probe.__new__(Probe)
    p.limits_report = {"file_hashes": {
        "output/calc.csv": "aaa",
        "output/area.md": "bbb",
        "output/a.md": "ccc",
        "output/sub1/summary.md": "ddd",
        "output/sub2/summary.md": "eee",
    }}
    p.checked_prose = p._cited_prose(["WRONG: area.md and output/sub1/summary.md differ"])
    self.assertEqual({"output/calc.csv": "aaa", "output/area.md": "bbb", "output/sub1/summary.md": "ddd"},
                     p.measured_files())

  def test_recheck_hear_accounts_tokens_on_exception_and_unverified_surfaces(self):
    class Probe(recheck.Recheck):
      pass
    parent = Probe.__new__(Probe)
    parent.calls_made, parent.tokens_used, parent.events, parent.version = 2, 100, [], None
    parent.session = type("S", (), {"logs": [], "log": AsyncMock(), "exec": AsyncMock(return_value={"exit_code": 0, "output": ""})})()
    parent.version_tool = AsyncMock(return_value={"same": True})
    peer = Probe.__new__(Probe)
    peer.calls_made, peer.tokens_used, peer.events, peer.items, peer.table = 5, 950, ['{"e":1}'], [], ""
    peer.settle = AsyncMock(side_effect=RuntimeError("boom"))
    with self.assertRaises(RuntimeError):
      asyncio.run(parent.hear("1 of 1", peer, 4, None))
    self.assertEqual(5, parent.calls_made)
    self.assertEqual(950, parent.tokens_used)
    self.assertEqual(['{"e":1}'], parent.events)

    # Empty points with OPEN limits still notifies worker as advisory
    parent.rechecked = False
    parent.recheck_due = lambda: True
    parent.again_due = lambda: False
    parent.limit_slices = AsyncMock(return_value=[[{"id": "L01", "source": "S", "words": "Check X"}]])
    async def fake_sliced(slices):
      parent.unverified_limits = ["UNVERIFIED: L01 (S): Check X remained OPEN"]
      return []
    parent.sliced_check = fake_sliced
    note = asyncio.run(parent.checked_note())
    self.assertIn("UNVERIFIED: L01", note)
    self.assertIn("NOT confirmed faults", note)

  def test_again_note_does_not_promote_empty_or_open_and_undoes_to_recheck_store(self):
    class Probe(recheck.Recheck):
      pass
    p = Probe.__new__(Probe)
    p.version = {"answer": "v1", "faults": [], "missing": []}
    p._pending_recheck_version = True
    p.keep_version = AsyncMock()
    p.undo_changes = AsyncMock()
    p.version_tool = AsyncMock(return_value={"files": 1})
    p.check_ends = lambda: None
    p.delivered = lambda: "- calc.csv"
    p.hand_over = lambda peer: None
    p.share_ends = lambda ends, c: None
    p.session = type("S", (), {"final_message": "v2", "log": AsyncMock(), "exec": AsyncMock(return_value={"exit_code": 0, "output": ""})})()
    peer = type("Peer", (), {"items": [{"id": "L01", "source": "S", "words": "w"}], "table": "/tmp/ple_work/check/1/verdicts.tsv", "messages": []})()
    p.checkers = [(peer, [])]
    p.hear = AsyncMock(return_value=([], [{"limit": "L01", "verdict": "OPEN"}], True))
    asyncio.run(p.again_note())
    p.keep_version.assert_not_awaited()

    p.checkers = [(peer, [])]
    p.hear = AsyncMock(side_effect=RuntimeError("boom"))
    with self.assertRaises(RuntimeError):
      asyncio.run(p.again_note())
    p.undo_changes.assert_awaited_once_with(config.RECHECK_STORE)

    p.checkers = [(peer, [])]
    p.version_tool = AsyncMock(return_value=None)
    asyncio.run(p.again_note())
    self.assertFalse(p._pending_recheck_version)

  def test_weaker_tests_one_to_one_and_bound_regression_on_reword(self):
    class Probe(limits.Limits):
      pass
    p = Probe.__new__(Probe)
    p.limits_history = {
        "k1": {"limit": "Maximum clearance 3 m around tank", "tested": 4, "side": 1, "bounds": [3.0]},
        "k2": {"limit": "Max bolt spacing 12 inches", "tested": 10, "side": 1, "bounds": [12.0]},
        "k3": {"limit": "Max depth 5 ft", "tested": 3, "side": 1, "bounds": [5.0]},
    }
    new_report = {"limits_summary": {
        "dummy": {"limit": "Dummy unrelated header count equals one", "tested": 1, "side": 0, "bounds": []},
        "k2_rw": {"limit": "Maximum bolt spacing 16 inches", "tested": 2, "side": 1, "bounds": [16.0]},
        "k3_rw": {"limit": "Maximum depth 5 feet", "tested": 3, "side": 1, "bounds": [5.0]},
    }}
    out = p.weaker_tests(new_report)
    joined = "\n".join(out)
    self.assertIn("clearance 3 m", joined)
    self.assertIn("tested on 2 items, 10 before", joined)
    self.assertIn("against 16, 12 before", joined)
    self.assertNotIn("depth 5", joined)  # synonym match max/maximum + ft/feet


class PromptAndSecondLookFixes(unittest.TestCase):
  def test_objective_regex_does_not_fire_on_ordinary_engineering_phrases(self):
    negatives = [
        "Report the highest capacity transformer on the site.",
        "Check the member with the greatest deflection in the framing plan.",
        "Minimize risk of schedule slippage during construction.",
        "Verify the lowest risk option recommended in the memo.",
        "Select the smallest area that triggers stormwater review.",
        "Determine the highest efficiency inverter listed in the submittal.",
        "Verify the fire-test simulation has lowest error vs test data.",
        "The highest power panel shall be fed from Switchgear A.",
    ]
    for s in negatives:
      self.assertEqual([], limits.scored_quantity(s), s)
    self.assertTrue(limits.scored_quantity("Minimize total life-cycle cost across all feasible designs."))

  def test_multiline_concern_missing_bold_and_headers_and_timeouts(self):
    class Sess:
      instruction = "Design system."
      workdir = "/tmp"
      final_message = ""
      def __init__(self): self.logs = []
      def time_left(self): return 10_000
      async def log(self, m): self.logs.append(m)
      async def read_file(self, p): raise taskbridge.TaskError("no file")

    class Probe(quality.Quality):
      def __init__(self, replies):
        self.session = Sess()
        self.replies = list(replies)
        self.calls = 0
        self.tool_calls_run = 3
        self.reviewed = False
        self.time_total = 20_000
        self.touched = set()
        self.intake = None
        self.asks = []
        self.actions = {}
        self.review_sent = False
      def root(self): return "/tmp"
      def compact_at(self): return 22_000
      def unopened_documents(self): return []
      async def delivered_text(self, cap): return "Result: OK."
      def limits_text(self, cap): return ""
      def review_documents(self): return (["a.txt"], [])
      async def documents_text(self, paths): return ("doc text", [])
      def review_pictures(self): return []
      async def complete(self, tool_choice, messages=None, effort=None, reserve=None):
        self.calls += 1
        step = self.replies.pop(0)
        if isinstance(step, Exception):
          raise step
        return _reply(step)

    multi = (
        "### Section to CHECK: Structural Design\n"
        "Please CHECK: everything below looks reasonable.\n"
        "- **CONCERN**: Discharge pH fails step 2.\n\n"
        "  CHECK: Chemistry table row 4 vs local limit.\n"
        "  continued on next line.\n"
        "not a doubt line\n"
        "MISSING:\n"
        "Include rinse-stage Cu concentration.\n"
        "BASIS: Spec section 3.2.\n"
    )
    p = Probe([multi])
    note = asyncio.run(p.second_look("Done."))
    self.assertIn("Discharge pH fails step 2", note)
    self.assertIn("Chemistry table row 4", note)
    self.assertIn("continued on next line", note)
    self.assertIn("Include rinse-stage Cu concentration", note)
    self.assertIn("Spec section 3.2", note)
    self.assertNotIn("Structural Design", note)
    self.assertNotIn("looks reasonable", note)
    self.assertNotIn("not a doubt line", note)

    for exc in (OutOfTime("late"), asyncio.TimeoutError("slow")):
      p2 = Probe([exc, "CONCERN: should never run. CHECK: x"])
      self.assertEqual("", asyncio.run(p2.second_look("Done.")))
      self.assertEqual(1, p2.calls)


class ProtocolBudgetGatewayFixes(unittest.TestCase):
  def test_session_request_limits_inflight_to_eight(self):
    peak = cur = 0
    sent = []

    class FakeWS:
      async def send(self, frame):
        nonlocal cur, peak
        msg = json.loads(frame)
        sent.append(msg["id"])
        cur += 1
        peak = max(peak, cur)
        await asyncio.sleep(0.01)

    sess = taskbridge.Session(FakeWS(), {"instruction": "t", "workdir": "/"})
    async def run_many():
      nonlocal cur
      tasks = [asyncio.create_task(sess.request("exec", command=f"echo {i}")) for i in range(12)]
      for _ in range(20):
        await asyncio.sleep(0.015)
        for rid in list(sess._waiting):
          fut = sess._waiting.pop(rid)
          if not fut.done():
            cur -= 1
            fut.set_result({"type": "result", "id": rid, "ok": True})
        if all(t.done() for t in tasks):
          break
      await asyncio.gather(*tasks)
    asyncio.run(run_many())
    self.assertEqual(12, len(sent))
    self.assertLessEqual(peak, taskbridge.MAX_INFLIGHT)

  def test_mutating_mcp_404_not_retried_and_sets_reinit_flag(self):
    calls = []
    class FakeSess:
      def __init__(self, replies): self.replies = list(replies)
      async def http(self, url, method, headers, body, timeout_sec=120):
        calls.append((json.loads(body), dict(headers)))
        return self.replies.pop(0)
    sess = FakeSess([
        {"status": 404, "headers": {"Mcp-Session-Id": "bad"}, "body": b"not found"},
        {"status": 200, "headers": {"Mcp-Session-Id": "new_sid"}, "body": b'{"jsonrpc":"2.0","id":2,"result":{"protocolVersion":"2025-06-18"}}'},
        {"status": 202, "headers": {}, "body": b""},
        {"status": 200, "headers": {}, "body": b'{"jsonrpc":"2.0","id":3,"result":{"tools":[]}}'},
    ])
    c = taskbridge.MCPClient(sess, "http://127.0.0.1:9/mcp")
    c.headers["Mcp-Session-Id"] = "orig"
    c.catalog_tools = [{"name": "create_item", "annotations": {"readOnlyHint": False}}]
    with self.assertRaises(taskbridge.MCPError):
      asyncio.run(c.call_tool("create_item", {"x": 1}))
    self.assertEqual(1, len(calls))  # NO blind retry of mutating call
    self.assertNotIn("Mcp-Session-Id", c.headers)
    self.assertTrue(c._needs_reinit)
    out = asyncio.run(c.rpc("tools/list", {}))
    self.assertEqual({"tools": []}, out)
    self.assertEqual("new_sid", c.headers["Mcp-Session-Id"])

  def test_is_read_only_and_taskbridge_standalone_match(self):
    mutators = ["inspect_and_repair", "check_and_fix", "verify_and_clean",
                "status_toggle", "crm_log_status", "jira_comment_status", "tracker_link_check", "docs_file_preview"]
    for name in mutators:
      t = {"name": name}
      self.assertFalse(is_read_only(t), name)
      self.assertFalse(taskbridge.is_read_only(t), name)
    for name in ["download_file", "openproject_get_work_package", "jira_comment_list", "docs_file_read"]:
      t = {"name": name}
      self.assertTrue(is_read_only(t), name)
      self.assertTrue(taskbridge.is_read_only(t), name)
    # 2-key read data record with "error" field is content, not failure
    self.assertEqual("", reported_failure({"structuredContent": {"id": 1, "error": "timeout"}}, reads=True))

  def test_finish_fallback_preserves_text_and_handles_empty_reply(self):
    class BProbe(Budget):
      def __init__(self, replies):
        self.messages = [{"role": "user", "content": "hi"}]
        self.finish_margin = 180.0
        self.session = type("S", (), {"final_message": "prev", "time_left": lambda self: 300.0})()
        self.last_version = AsyncMock(return_value=True)
        self.complete = AsyncMock(side_effect=replies)
    b = BProbe([_reply("Good summary", calls={0: {"id": "c1", "name": "bash", "arguments": "{}"}}), OutOfTime("no time")])
    out = asyncio.run(b.finish("Time is up."))
    b.last_version.assert_not_awaited()
    self.assertEqual("Good summary", out)
    self.assertFalse(b.closing)

    b2 = BProbe([_reply(""), _reply("Recovered summary")])
    self.assertEqual("Recovered summary", asyncio.run(b2.finish("Time is up.")))

    class GProbe(Gateway):
      pass
    g = GProbe.__new__(GProbe)
    g.closing = True
    g.max_output = 8000
    g.learn_context = lambda e: False
    g.output_limit = lambda: 8000
    g.compact = AsyncMock(return_value=True)
    g.cut_unread = AsyncMock(return_value=False)
    g.defer_mcp_tools = lambda e: False
    asyncio.run(g.remedy("context length exceeded"))
    g.compact.assert_awaited_once_with(force=True, mechanical_only=True)


class ChecksAndToolsFixes(unittest.TestCase):
  def _run_checks(self, files, instruction="Write `output/submission.zip`.", audit=False, kept=False, basis=""):
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as md:
      mark = os.path.join(md, "start")
      open(mark, "w").close()
      os.utime(mark, (time.time() - 10, time.time() - 10))
      for rel, data in files.items():
        p = os.path.join(td, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        mode = "wb" if isinstance(data, bytes) else "w"
        with open(p, mode) as f:
          f.write(data)
        os.utime(p, (time.time(), time.time()))
      cmd = checks.command(td, mark, instruction, audit=audit, content=True, kept=kept, basis=basis)
      subprocess.run(cmd, shell=True, check=True)
      with open(checks.REPORT_PATH, encoding="utf-8") as f:
        return json.load(f)

  def test_consistency_siblings_do_not_hide_third_file_or_prose_pairs(self):
    sib_csv = "metric,value\nannual_cost_usd,{}\n"
    r_sib = self._run_checks({
        "output/calc_A.csv": sib_csv.format(100),
        "output/calc_B.csv": sib_csv.format(250),
    }, "Write outputs.")
    self.assertFalse(any("disagree on annual_cost_usd" in x for x in r_sib), r_sib)

    r_third = self._run_checks({
        "output/calc_A.csv": sib_csv.format(100),
        "output/calc_B.csv": sib_csv.format(250),
        "output/summary.csv": sib_csv.format(100),
        "output/report.csv": sib_csv.format(999),
    }, "Write outputs.")
    self.assertTrue(any("disagree on annual_cost_usd" in x for x in r_third), r_third)

    for a, b in [("output/cost_estimate.csv", "output/cost_ledger.csv"),
                 ("output/cost_materials.csv", "output/cost_labor.csv"),
                 ("output/model_prelim.csv", "output/model_issued.csv"),
                 ("output/calc_final.csv", "output/calc_draft.csv")]:
      r = self._run_checks({a: sib_csv.format(100), b: sib_csv.format(250)}, "Write outputs.")
      self.assertTrue(any("disagree on annual_cost_usd" in x for x in r), (a, b, r))

  def test_values_in_preserves_magnitude_and_ignores_dates(self):
    ns = {"re": __import__("re")}
    exec(checks.NUMBERS, ns)
    self.assertEqual({-16.0, 16.0}, ns["values_in"]("-16"))
    self.assertNotIn(0.5, ns["values_in"]("issued 1/2/2026"))
    self.assertIn(0.5, ns["values_in"]("thickness 1/2 in"))

  def test_totals_dxf_py_and_pattern_member(self):
    # Real arithmetic error with Tax row MUST still produce an advisory CHECK: note
    bad_tax = "item,cost_usd\nItem A,100\nTax,10\nTotal,120\n"
    r_tax = self._run_checks({"output/cost.csv": bad_tax}, "Write outputs.")
    tax_hits = [x for x in r_tax if "add up to" in x]
    self.assertTrue(tax_hits and all(x.startswith("CHECK: ") for x in tax_hits), r_tax)

    dxf = "0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0\n20\n0\n11\n1\n21\n1\n0\nENDSEC\n0\nEOF\n"
    r_dxf = self._run_checks({"output/p.dxf": dxf}, "Write outputs.")
    ins_hits = [x for x in r_dxf if "$INSUNITS" in x]
    self.assertTrue(ins_hits and all(x.startswith("CHECK: ") for x in ins_hits), r_dxf)

    r_py = self._run_checks({"output/mod.py": "def helper():\n    pass\n\ndef run():\n    return 1\n"}, "Write outputs.")
    stub_hits = [x for x in r_py if "function(s) with no body" in x]
    self.assertTrue(stub_hits and all(x.startswith("CHECK: ") for x in stub_hits), r_py)

    # Appendix_A.pdf is concrete, not a template pattern
    self.assertFalse(checks.re.search(r"[_-](?:ID|NUM|NAME|TAG|SITE|PLANT|UNIT|YYYY|MM|DD)(?=[._/-]|$)", "Appendix_A.pdf"))

  def test_bash_spill_never_calls_read_file_and_handles_multibyte_and_truncated(self):
    class TProbe(Tools):
      pass
    t = TProbe.__new__(TProbe)
    t.finish_margin = 0
    with tempfile.TemporaryDirectory() as td:
      big = "".join(f"line {i} " + "x" * 100 + "\n" for i in range(1200))
      src = os.path.join(td, "big.txt")
      Path(src).write_text(big)
      # 498 lines * 45 emojis (>90 KB bytes, <23k chars) checks no missing-newline glue or 0-cut
      uni = os.path.join(td, "uni.txt")
      Path(uni).write_text("\n".join("😀" * 45 for _ in range(498)))

      async def run_exec(self_s, cmd, timeout_sec=120):
        p = await asyncio.create_subprocess_shell(cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, _ = await p.communicate()
        return {"exit_code": p.returncode, "output": out.decode("utf-8", "replace"), "timed_out": False, "truncated": False}
      t.session = type("S", (), {
          "workdir": td, "limits": {}, "time_left": lambda self: 1000,
          "exec": run_exec, "read_file": AsyncMock(side_effect=AssertionError("must not read_file back")),
      })()
      t.root = lambda: td
      out = asyncio.run(t.bash(f"cat {src}"))
      self.assertIn("are not shown here", out)
      self.assertIn("start_line=", out)
      uout = asyncio.run(t.bash(f"cat {uni}"))
      self.assertNotIn("0 characters cut", uout)
      t.session.read_file.assert_not_awaited()


class Batch1And2DeferredFixes(unittest.TestCase):
  def test_solids_moved_in_detects_cp_p_ifc(self):
    ns = {"__name__": "solids_mod"}
    exec(solids.SCRIPT, ns)
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as md:
      mark = os.path.join(md, "start")
      open(mark, "w").close()
      old_t = time.time() - 60
      os.utime(mark, (old_t, old_t))
      ifc = os.path.join(td, "output", "new_model.ifc")
      os.makedirs(os.path.dirname(ifc), exist_ok=True)
      Path(ifc).write_text("#1=IFCWALL('0123456789ABCDEFabcdef',$,'W1');\n")
      os.utime(ifc, (old_t - 30, old_t - 30))  # simulates cp -p from outside task
      manifest = {"complete": True, "files": {}}
      self.assertTrue(ns["_moved_in"](ifc, td, manifest))
      self.assertEqual([ifc], ns["delivered"](td, mark, "Write new_model.ifc", manifest=manifest))
      self.assertEqual(set(), ns["supplied"](td, os.path.getmtime(mark), manifest=manifest))

  def test_readers_zip_bomb_cap_tar_text_and_ifc_cap(self):
    import io, tarfile, zipfile
    space = {}
    exec(readers.source(), space)
    walls = "".join(f"#{n}=IFCWALL('g{n}',$,'Wall {n}',$,$,$,$,$,$);\n" for n in range(1, 60000))
    self.assertLess(len(space["ifc_text"](walls)), 1_600_000)
    self.assertFalse(hasattr(core_util, "reasoning_tokens"))
    with tempfile.TemporaryDirectory() as td:
      zpath = os.path.join(td, "bomb.zip")
      with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 41 MB of zeros compresses to ~40 KB; archive_text must skip on actual decompressed size
        zf.writestr("big.txt", b"0" * 41_000_000)
      tpath = os.path.join(td, "bundle.tar.gz")
      with tarfile.open(tpath, "w:gz") as tf:
        payload = b"hello from tar archive\n"
        ti = tarfile.TarInfo("notes.txt")
        ti.size = len(payload)
        tf.addfile(ti, io.BytesIO(payload))
      script = readers.source() + "\nprint(text_of(" + repr(zpath) + "))\nprint('---TAR---')\nprint(text_of(" + repr(tpath) + "))\n"
      proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=30)
      self.assertIn("exceeds 40 MB limit", proc.stdout)
      self.assertIn("hello from tar archive", proc.stdout)

      # Also verify bounded-chunk guard when zip central-directory file_size lies
      ns = {"__name__": "readers_mod"}
      exec(readers.READERS, ns)
      class _FakeInfo:
        filename = "forged.txt"
        file_size = 100
        flag_bits = 0
        def is_dir(self): return False
      class _FakeZip:
        def infolist(self): return [_FakeInfo()]
        def open(self, info): return io.BytesIO(b"0" * 41_000_000)
      out = ns["archive_text"](_FakeZip())
      self.assertIn("actual decompressed size exceeds limit", out)

  def test_taskbridge_usage_clamps_to_safe_int(self):
    sent = []
    class FakeWS:
      async def send(self, frame): sent.append(json.loads(frame))
    sess = taskbridge.Session(FakeWS(), {"instruction": "t", "workdir": "/"})
    asyncio.run(sess.usage("m", input_tokens=1 << 60, output_tokens=-5, cache_read_tokens=1 << 55))
    self.assertEqual(1, len(sent))
    cap = (1 << 53) - 1
    self.assertEqual(cap, sent[0]["input_tokens"])
    self.assertEqual(0, sent[0]["output_tokens"])
    self.assertEqual(cap, sent[0]["cache_read_tokens"])

  def test_actions_app_keys_synonyms_allow_retry_after_observation(self):
    self.assertEqual(_app_keys("mail"), _app_keys("email"))
    class FakeServer:
      def __init__(self): self.calls = []
      async def call(self, name, args):
        self.calls.append(name)
        if name == "mail_send" and len(self.calls) == 1:
          return "error: connection reset"
        return "ok"
    class AProbe(Actions):
      def __init__(self):
        self.actions = {}
        self.calls_made = 0
        self.session = type("S", (), {"write_file": AsyncMock(), "log": AsyncMock()})()
    a = AProbe()
    srv = FakeServer()
    res1 = asyncio.run(a.run_mcp("mail_send", {"name": "mail_send"}, srv, {"to": "x"}))
    self.assertTrue(res1.startswith("error: "))
    # Observe via synonym app name `email_list`
    asyncio.run(a.run_mcp("email_list", {"name": "email_list"}, srv, {}))
    res2 = asyncio.run(a.run_mcp("mail_send", {"name": "mail_send"}, srv, {"to": "x"}, retry_after_observation=True))
    self.assertEqual("ok", res2)
    self.assertEqual(["mail_send", "email_list", "mail_send"], srv.calls)

  def test_check_ifc_missing_ifcbuilding_is_note_and_archive_count_ignores_reference(self):
    ifc = (
        "ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n"
        "#1=IFCPROJECT('0',$,'P',$,$,$,$,$,#9);\n#2=IFCSITE('1',$,'S',$,$,$,$,$,$,$,$,$,$,$);\n"
        "#3=IFCWALL('2',$,'W',$,$,$,$,$,$);\n#4=IFCWALL('3',$,'W2',$,$,$,$,$,$);\n"
        "#5=IFCWALL('4',$,'W3',$,$,$,$,$,$);\n#6=IFCWALL('5',$,'W4',$,$,$,$,$,$);\n"
        "#7=IFCWALL('6',$,'W5',$,$,$,$,$,$);\n#8=IFCWALL('7',$,'W6',$,$,$,$,$,$);\n"
        "#9=IFCUNITASSIGNMENT((#10));\n#10=IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.);\n"
        "ENDSEC;\nEND-ISO-10303-21;\n"
    )
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as md:
      mark = os.path.join(md, "start")
      open(mark, "w").close()
      os.utime(mark, (time.time() - 10, time.time() - 10))
      p = os.path.join(td, "output", "m.ifc")
      os.makedirs(os.path.dirname(p), exist_ok=True)
      Path(p).write_text(ifc)
      os.utime(p, (time.time(), time.time()))
      cmd = checks.command(td, mark, "Write `output/m.ifc`.", audit=False, content=True)
      subprocess.run(cmd, shell=True, check=True)
      with open(checks.REPORT_PATH, encoding="utf-8") as f:
        report = json.load(f)
    bldg = [x for x in report if "IFCBUILDING" in x]
    self.assertTrue(bldg and all(x.startswith("CHECK: ") for x in bldg), report)

    spec = checks.archive_specs("Zip them into `output/submission.zip` containing `a.csv` and `b.csv`. Consult the 3 reference files.")
    self.assertTrue(spec and spec[0]["count"] is None, spec)
    self.assertNotIn("installed_cost_usd", Path(checks.__file__).read_text(encoding="utf-8"))

  def test_context_compact_refunds_archive_bytes_on_rollback(self):
    class CProbe(Context):
      pass
    c = CProbe.__new__(CProbe)
    c.pinned = 1
    c.notes_texts = []
    c.own_notes = ""
    c.call_list = []
    c.tools = []
    c.context_window = 200_000
    c.output_ceiling = 8000
    c.prompt_tokens = 100_000
    c.measured_at = 0
    c.saved_outputs = 0
    c.messages = [{"role": "system", "content": "sys"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i} " + ("x" * 200)}
        for i in range(20)
    ]
    c.unread = lambda: []
    c.compact_at = lambda: 10_000
    c.tokens_left = lambda: None
    c.stub = AsyncMock(side_effect=lambda x, head=400: x)
    c.complete = AsyncMock(return_value=_reply("notes summary"))
    c.deliverables_note = lambda: ""
    c.todo_note = lambda: ""
    c.compaction_limits = lambda: ""
    async def fake_write(self_s, path, data, append=False):
      if path.endswith("history-index.json"):
        raise taskbridge.TaskError("disk full")
      return len(data)
    c.session = type("S", (), {
        "workdir": "/tmp", "time_left": lambda self: 9999,
        "log": AsyncMock(),
        "exec": AsyncMock(return_value={"exit_code": 0, "output": ""}),
        "write_file": fake_write,
    })()
    asyncio.run(c.compact(force=True))
    self.assertEqual(0, getattr(c.session, "_context_archive_bytes", 0))
    self.assertEqual({}, getattr(c, "_evidence_archives", {}))

  def test_limits_tracks_duplicate_basenames_distinctly(self):
    with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as md:
      mark = os.path.join(md, "start")
      open(mark, "w").close()
      os.utime(mark, (time.time() - 10, time.time() - 10))
      for sub in ("sub1", "sub2"):
        p = os.path.join(td, sub, "data.csv")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        Path(p).write_text("k,v\na,1\n")
        os.utime(p, (time.time(), time.time()))
      checker = os.path.join(md, "check.py")
      Path(checker).write_text("import json\nopen('sub1/data.csv').read()\nprint(json.dumps({'limit':'max 1','result':'ok','value':1,'status':'pass'}))\n")
      out = os.path.join(md, "rep.json")
      cmd = (f"python3 -c {shlex.quote(limits.LIMITS_SCRIPT)} {shlex.quote(td)} {shlex.quote(mark)}"
             f" {shlex.quote(checker)} 20 {shlex.quote(out)} '' {shlex.quote(json.dumps(['.md', '.txt']))} 'Check data.'")
      subprocess.run(cmd, shell=True, check=True)
      with open(out, encoding="utf-8") as f:
        rep = json.load(f)
    self.assertEqual(["sub1/data.csv", "sub2/data.csv"], rep["files"])
    self.assertEqual(["sub2/data.csv"], rep["unread"])

  def test_recheck_overflow_limits_and_quality_ask_clip(self):
    class RProbe(recheck.Recheck):
      pass
    r = RProbe.__new__(RProbe)
    r.rechecked = False
    r.recheck_due = lambda: True
    r.again_due = lambda: False
    r.version = {"ok": True}
    r.unverified_limits = []
    r.overflow_limits = []
    r.clauses_listed = False
    r.limits_report = {
        "task_rules": [f"Rule {i} shall not exceed {i + 1} m." for i in range(80)],
        "register": [], "limits_summary": {},
    }
    r.session = type("S", (), {"instruction": "Design.", "log": AsyncMock(), "exec": AsyncMock(return_value={"exit_code": 0, "output": ""})})()
    slices = asyncio.run(r.limit_slices())
    self.assertTrue(slices and len(r.overflow_limits) > 0, r.overflow_limits)
    r.limit_slices = AsyncMock(return_value=slices)
    r.sliced_check = AsyncMock(return_value=[])
    r._cleanup_recheck_store = AsyncMock()
    self.assertEqual("", asyncio.run(r.checked_note()))  # silent when no faults and no OPEN limits

    class QProbe(quality.Quality):
      pass
    q = QProbe.__new__(QProbe)
    long_ask = "Provide " + ("engineering calculation " * 18) + "and verify margins."  # > 300 chars, < 600 chars
    self.assertGreater(len(long_ask), 300)
    q.session = type("S", (), {"instruction": "x" * 2500, "log": AsyncMock()})()
    q.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    q.side_text = AsyncMock(return_value=f"1. {long_ask}\n2. Second item.\n")
    q.scored_words = lambda: []
    asyncio.run(q.list_asks())
    self.assertEqual(long_ask, q.asks[0])


if __name__ == "__main__":
  unittest.main()
