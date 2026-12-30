"""The offline acceptance cases of the third review's cards: states, permissions, brief, images, endings, stress."""

import asyncio
import inspect
import os
import pathlib
import re
import resource
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import serve  # noqa: E402
import checks  # noqa: E402
import classify  # noqa: E402
import config  # noqa: E402
import taskbridge  # noqa: E402
from core import tools  # noqa: E402
from core.util import named_outputs  # noqa: E402
from stages import improve, limits, quality, verdicts  # noqa: E402


def stub(cls, **fields):
  made = cls.__new__(cls)
  made.__dict__.update(fields)
  return made


def session(**fields):
  fields.setdefault("workdir", "/work")
  return type("S", (), {**fields, "log": lambda self, text: asyncio.sleep(0)})()


class States(unittest.TestCase):  # N03

  def test_each_limit_ends_in_one_state_and_only_two_of_them_are_settled(self):
    items = [{"id": f"L0{n}"} for n in range(1, 7)]
    line = lambda n, word, value="", bound="": {"limit": f"L0{n}", "item": "a", "from": "", "value": value, "bound": bound, "stated": "", "why": "", "verdict": word}
    rows = [line(1, "MEETS", "4 m", "<= 5 m"), line(2, "MEETS", "6 m", "<= 5 m"), line(3, "NONE"), line(4, "OPEN"),
            line(5, "OPEN"), line(5, "MEETS", "1 m", "<= 5 m")]
    self.assertEqual({"L01": "passed", "L02": "failed", "L03": "not_applicable", "L04": "unverified", "L05": "partial", "L06": "unverified"},
                     verdicts.item_states(items, rows))


class Permissions(unittest.TestCase):  # N18

  def test_a_second_send_needs_more_than_being_let_run_beside_others(self):
    self.assertTrue(classify.may_retry({"name": "get_rows"}))
    self.assertTrue(classify.may_retry({"name": "upsert_row", "annotations": {"idempotentHint": True}}))
    self.assertFalse(classify.may_retry({"name": "query_update"}))
    self.assertFalse(classify.may_retry({"name": "send_mail"}))
    for sql in ("SELECT 1; DELETE FROM a", "SELECT 1;\nexec wipe", "with x as (select 1) update t set a=1"):
      self.assertFalse(classify.may_retry({"name": "get_query"}, {"query": sql}), sql)

  def test_a_checker_holds_no_application_tool(self):
    self.assertEqual(set(), set(config.RECHECK_TOOLS) - {"bash", "read_file", "view_image"})


class OneBrief(unittest.TestCase):  # N05, N13

  JOB = "Check `loads.xlsx` against criteria.pdf. Write output/report.md and output/model.ifc."

  def agent(self, instruction, brief=""):
    return stub(serve.Agent, session=session(instruction=instruction), brief_text=brief, task_root="", asked_outputs=[])

  def test_a_task_in_a_brief_file_gives_what_a_direct_one_gives(self):
    direct, delegated = self.agent(self.JOB), self.agent("Read `task.md` and do what it says.", self.JOB)
    self.assertEqual(direct.required_outputs(), delegated.required_outputs())
    self.assertEqual(["output/report.md", "output/model.ifc"], delegated.required_outputs())
    self.assertLessEqual(set(direct.named_inputs()), set(delegated.named_inputs()))
    self.assertNotIn("output/report.md", delegated.named_inputs())

  def test_an_optional_output_is_not_required_and_a_folder_name_changes_nothing(self):
    self.assertEqual(["output/a.csv"], named_outputs("Write output/a.csv, optionally output/b.csv."))
    for folder in ("Project_A", "final_batch4"):
      self.assertEqual([f"{folder}/output/r.md"], named_outputs(f"Write your report to {folder}/output/r.md."))


class Images(unittest.TestCase):  # N08

  def test_a_cancelled_call_leaves_no_picture_for_the_next_one(self):
    async def run():
      started = asyncio.Event()

      class Server(tools.MCPServer):
        tools, renewed = [], False

        def __init__(self):  # pylint: disable=super-init-not-called
          self.images = []

        async def call_tool(self, name, arguments):
          image = {"type": "image", "mimeType": "image/png", "data": name}
          blob = {"type": "resource", "resource": {"blob": "eA==", "uri": "x"}}
          return {"content": [image, blob] if name == "A" else [{"type": "text", "text": "rows"}]}

        async def keep_blob(self, held):
          started.set()
          await asyncio.sleep(60)

        def whole(self, text, what):
          return text

      server = Server()
      first = asyncio.create_task(server.call("A", {}))
      await started.wait()
      first.cancel()
      second = await server.call("B", {})
      return second.images, server.images

    self.assertEqual(([], []), asyncio.run(run()))


class Endings(unittest.TestCase):  # N23

  def finish(self, why, missing, reply="The report is in output/report.md.", full=""):
    class Probe(serve.Agent):
      async def complete(self, *a, **k):
        if reply is None:
          raise asyncio.TimeoutError()
        return type("R", (), {"calls": {}, "text": reply})()

      async def missing_outputs(self):
        return missing

      async def last_version(self):
        return False

    agent = stub(Probe, messages=[], full_answer=full, tool_calls_run=1, full_at=-1, closing=False, finish_margin=60.0,
                 session=session(final_message=full or "kept answer", time_left=lambda self: 400.0))
    try:
      return asyncio.run(agent.finish(why))
    except asyncio.TimeoutError:
      return agent.session.final_message

  def test_each_way_of_stopping_names_what_was_not_delivered(self):
    for why in ("Time is up.", "The token limit of this task is almost used up.", "The model is not answering."):
      said = self.finish(why, ["output/report.md"])
      self.assertTrue(said.startswith("Not delivered: output/report.md"), said)

  def test_a_delivered_file_gets_no_such_line(self):
    self.assertEqual("The report is in output/report.md.", self.finish("Time is up.", []))

  def test_an_empty_closing_reply_keeps_the_answer_that_was_there(self):
    self.assertEqual("kept answer", self.finish("Time is up.", [], reply=""))


class SideCalls(unittest.TestCase):  # N20

  def test_a_side_call_ends_in_time_for_the_repairs(self):
    asked = {}

    class Probe(quality.Quality):
      async def complete(self, *a, **k):
        asked.update(k)
        raise asyncio.TimeoutError()

    probe = stub(Probe, finish_margin=60.0, session=session(time_left=lambda self: 5000.0))
    self.assertEqual("", asyncio.run(probe.side_text("s", "u", who="reviewer")))
    self.assertEqual(5000.0 - config.SIDE_CALL_SEC, asked["reserve"])


class Rollback(unittest.TestCase):  # N17

  def version(self, action, root, work):
    mark, scratch, store, manifest = (os.path.join(work, n) for n in ("mark", "scratch", "best", "manifest.json"))
    return subprocess.run([sys.executable, "-", action, root, mark, scratch, store, manifest, root], input=improve.VERSION_SCRIPT,
                          capture_output=True, text=True, check=False)

  def test_a_swap_that_stops_half_way_is_undone(self):
    root, work = tempfile.mkdtemp(), tempfile.mkdtemp()
    os.makedirs(os.path.join(work, "scratch"))
    open(os.path.join(work, "mark"), "w").close()
    time.sleep(1.1)
    write = lambda name, text: (os.makedirs(os.path.dirname(os.path.join(root, name)), exist_ok=True),
                                pathlib.Path(root, name).write_text(text))
    write("output/a.txt", "saved a")
    write("output/sub/b.txt", "saved b")
    self.assertEqual(0, self.version("save", root, work).returncode)
    os.remove(os.path.join(root, "output/sub/b.txt"))
    os.rmdir(os.path.join(root, "output/sub"))
    write("output/a.txt", "newer a")
    write("output/sub", "a file where the saved version had a folder")
    done = self.version("swap", root, work)
    self.assertNotEqual(0, done.returncode)
    self.assertIn("undone", done.stderr)
    with open(os.path.join(root, "output/a.txt")) as f:
      self.assertEqual("newer a", f.read())


class Stress(unittest.TestCase):  # N16

  def test_hostile_files_are_reported_in_bounded_time_and_memory(self):
    root, work = tempfile.mkdtemp(), tempfile.mkdtemp()
    mark = os.path.join(work, "mark")
    open(mark, "w").close()
    time.sleep(1.1)
    os.makedirs(os.path.join(root, "output"))
    os.makedirs(os.path.dirname(checks.REPORT_PATH), exist_ok=True)
    with zipfile.ZipFile(os.path.join(root, "output/bomb.docx"), "w", zipfile.ZIP_DEFLATED) as z:
      with z.open("word/document.xml", "w", force_zip64=True) as f:
        for _ in range(600):
          f.write(b"0" * 1_000_000)
    with open(os.path.join(root, "output/broken.pdf"), "wb") as f:
      f.write(b"%PDF-1.7 cut off")
    for n in range(2000):
      with open(os.path.join(root, "output", f"n{n}.txt"), "w") as f:
        f.write("x\n")
    before, started = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, time.time()
    done = subprocess.run(["bash", "-c", checks.command(root, mark)], capture_output=True, text=True, check=False, timeout=200)
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    peak = peak / 1e6 if sys.platform == "darwin" else peak / 1e3
    self.assertLess(time.time() - started, 120)
    self.assertLess(peak, 1500, f"{peak:.0f} MB, {before} before")
    self.assertEqual(0, done.returncode, done.stderr[-600:])
    with open(checks.REPORT_PATH) as f:
      found = f.read()
    self.assertIn("broken.pdf", found)
    self.assertIn("bomb.docx", found)


class Patterns(unittest.TestCase):  # N22: new wording, not the wording each rule was written from

  def test_strict_bounds(self):
    for text in ("< 40 kPa", "fewer than 12 bolts", "> 3 m", "greater than 2 in"):
      self.assertTrue(verdicts.STRICT.search(text), text)
    for text in ("<= 40 kPa", "not more than 12", "no less than 3 m", "A -> B", ">= 2", "=> done"):
      self.assertFalse(verdicts.STRICT.search(text), text)

  def test_contact_counted_strictly(self):
    for text in ("Ducts must not touch the steel.", "Any contact is a clash."):
      self.assertTrue(limits.STRICT_CONTACT.search(text), text)
    for text in ("Contact the engineer about the duct.", "The beams touch the columns at each joint.", "Do not touch live parts."):
      self.assertFalse(limits.STRICT_CONTACT.search(text), text)

  def test_guide_leftovers(self):
    source = inspect.getsource(checks)
    start = source.index("GUIDE = re.compile")
    scope = {"re": re}
    exec(source[start:source.index("def guide_leftovers", start)], scope)  # noqa: S102 - the script's own lines
    for text in ("Provide [PVC] [HDPE] pipe.", "[Insert project name]", "Test at [specify pressure]."):
      self.assertTrue(scope["GUIDE"].search(text), text)
    for text in ("See [1][2] for the method.", "The value [sic] is as printed.", "Array a[i] holds it."):
      self.assertFalse(scope["GUIDE"].search(text), text)


if __name__ == "__main__":
  unittest.main()
