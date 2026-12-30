"""Checks for the faults of the 30 December review: numbers, coverage, closing claims and the draft reminder."""

import asyncio
import inspect
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import serve  # noqa: E402,F401  pylint: disable=unused-import,wrong-import-position
import checks  # noqa: E402
import intake  # noqa: E402
import classify  # noqa: E402
import config  # noqa: E402
from stages import improve, recheck  # noqa: E402
from core.schema import json_objects, model_schema  # noqa: E402
from core import tools  # noqa: E402
from stages import quality, verdicts  # noqa: E402


def room(value, bound):
  return verdicts.room({"value": value, "bound": bound, "why": "", "item": ""})


class Numbers(unittest.TestCase):

  def test_the_case_of_the_letters_tells_milli_from_mega(self):
    self.assertGreater(room("1 mW", "<= 1 W"), 0.99)
    self.assertLess(room("1 MW", "<= 1 W"), -1)
    self.assertLess(room("2 mPa", "<= 1 mPa"), 0)
    self.assertGreater(room("1 mPa", "<= 1 MPa"), 0.99)

  def test_a_strict_bound_is_broken_by_the_bound_itself(self):
    self.assertLess(room("5 m", "< 5 m"), 0)
    self.assertLess(room("5 m", "less than 5 m"), 0)
    self.assertLess(room("5 m", "> 5 m"), 0)
    self.assertEqual(0.0, room("5 m", "<= 5 m"))
    self.assertEqual(0.0, room("5 m", "not more than 5 m"))

  def test_a_bound_of_nothing_compares(self):
    self.assertEqual(0.0, room("0", "= 0"))
    self.assertLess(room("2", "= 0"), 0)
    self.assertLess(room("0.1 m", "<= 0 m"), 0)
    self.assertGreater(room("-1 m", "<= 0 m"), 0)

  def test_pieces_are_not_rounded(self):
    self.assertLess(room("10001", "= 10000"), 0)
    self.assertEqual(0.0, room("90.01 m", "<= 90 m"))


class DraftByTokens(unittest.TestCase):

  def test_tokens_running_out_bring_the_reminder_although_the_clock_has_time(self):
    class Worker(quality.Quality):
      time_total, draft_marks, tokens_used = 1000, 0, int(0.6 * quality.TOKEN_BUDGET)
      session = type("S", (), {"time_left": lambda self: 990.0, "log": lambda self, text: asyncio.sleep(0)})()

      async def missing_outputs(self):
        return ["output/a.zip"]

    text = asyncio.run(Worker.__new__(Worker).draft_reminder())
    self.assertIn("token limit", text)
    self.assertIn("output/a.zip", text)


class Lineage(unittest.TestCase):

  def scan(self, files):
    root, out = tempfile.mkdtemp(), tempfile.mkdtemp()
    for name in files:
      os.makedirs(os.path.join(root, os.path.dirname(name)), exist_ok=True)
      with open(os.path.join(root, name), "w") as f:
        f.write(f"Feeder criteria of {name}. The feeder shall not exceed 90 m.\n")
    command = intake.command(root, "Check the feeder.", False).replace(intake.TEXT_DIR, os.path.join(out, "text"))
    command = command.replace(intake.INDEX_PATH, os.path.join(out, "index.json")).replace(intake.INDEX_PART, os.path.join(out, "part"))
    os.makedirs(os.path.join(out, "text"), exist_ok=True)
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=False)
    with open(os.path.join(out, "index.json")) as f:
      return {d["path"]: d.get("older_of") for d in json.load(f)["docs"]}, done

  def test_two_projects_do_not_supersede_each_other(self):
    older, _ = self.scan(["Project_A/Spec_R1.txt", "Project_B/Spec_R2.txt"])
    self.assertEqual({None}, set(older.values()))

  def test_an_old_issue_in_an_archive_folder_still_ranks_below(self):
    older, _ = self.scan(["Spec_R1.txt", "current/Spec_R2.txt"])
    self.assertEqual("current/Spec_R2.txt", older["Spec_R1.txt"])


class GuideLeftovers(unittest.TestCase):

  def test_a_word_document_is_checked_like_a_text_file(self):
    root = tempfile.mkdtemp()
    body = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in ("SECTION 26 05 19", "PART 1", "Provide [copper] [aluminum] conductors."))
    path = os.path.join(root, "spec.docx")
    with zipfile.ZipFile(path, "w") as z:
      z.writestr("word/document.xml", f'<w:document xmlns:w="x"><w:body>{body}</w:body></w:document>')
    found = []
    scope = {"re": re, "start_files": [], "report": lambda p, text: found.append(text), "GUIDE": None}
    source = inspect.getsource(checks)
    start = source.index("GUIDE = re.compile")
    exec(source[start:source.index("def check(path, data", start)], scope)  # noqa: S102 - the script's own lines
    scope["guide_leftovers"](path, "SECTION 26 05 19\nProvide [copper] [aluminum] conductors.", "")
    self.assertTrue(found and "leftover" in found[0], found)

class Applications(unittest.TestCase):

  def test_an_object_inside_alternatives_comes_back_as_an_object(self):
    declared = model_schema({"type": "object", "properties": {"payload": {"anyOf": [{"type": "object"}, {"type": "number"}]},
                                                             "note": {"anyOf": [{"type": "object"}, {"type": "string"}]}}}, marked=True)
    got = json_objects(declared, {"payload": '{"a": 1}', "note": '{"a": 1}'})
    self.assertEqual({"a": 1}, got["payload"])
    self.assertEqual('{"a": 1}', got["note"])

  def test_a_change_after_the_first_statement_is_no_read(self):
    ask = lambda sql: classify.is_read_only({"name": "query_database"}, {"query": sql})
    self.assertFalse(ask("SELECT 1; DELETE FROM assets"))
    self.assertTrue(ask("SELECT 'a; delete' FROM assets; SELECT 2"))
    self.assertTrue(ask("SELECT * FROM assets -- ; delete later"))


class Checker(unittest.TestCase):

  def test_every_call_of_a_check_stops_before_the_time_of_the_repairs(self):
    asked = []

    class Peer(recheck.Recheck):
      finish_margin, table, items, turn_words = 120.0, "", [], ("", "", "stop")

      def __init__(self):  # pylint: disable=super-init-not-called
        self.messages = []
        self.session = type("S", (), {"time_left": lambda self: 900.0})()

      async def complete(self, tool_choice="auto", **kwargs):
        asked.append(kwargs)
        return type("R", (), {"calls": {}, "text": "DONE", "message": lambda self: {}})()

    self.assertEqual("DONE", asyncio.run(Peer().converse(3, 600.0)))
    self.assertEqual(600.0 - config.RECHECK_GRACE_SEC, asked[0]["reserve"])
    peer = Peer()
    peer.complete = None  # fails at once, inside the check
    with self.assertRaises(TypeError):
      asyncio.run(peer.converse(3, 600.0))
    self.assertEqual(120.0, peer.finish_margin, "the worker's margin is back after the check")

  def test_a_limit_without_a_line_is_said_to_be_unchecked(self):
    class Peer:
      items = [{"id": "L01", "source": "A.pdf", "words": "first", "figures": "", "clause": ""},
               {"id": "L02", "source": "A.pdf", "words": "second", "figures": "", "clause": ""}]
      table = "t.tsv"

      async def settle(self, *a, **k):
        row = dict.fromkeys(("limit", "item", "from", "value", "bound", "stated", "why"), "")
        return [{**row, "limit": "L01", "verdict": "NONE"}], [], ["L02: it has no line."], 1, True

    class Worker(recheck.Recheck):
      unverified_limits = ()
      session = type("S", (), {"log": lambda self, text: asyncio.sleep(0)})()

      def __init__(self):  # pylint: disable=super-init-not-called
        pass

      async def take_over(self, peer):
        pass

      def event(self, *a, **k):
        pass

    worker = Worker()
    asyncio.run(worker.hear("1 of 1", Peer(), 3, None))
    self.assertEqual(1, len(worker.unverified_limits), worker.unverified_limits)
    self.assertIn("L02", worker.unverified_limits[0])
    self.assertIn("never checked", worker.unverified_limits[0])

  def test_a_rewrite_that_was_put_back_does_not_count_against_the_files(self):
    class Worker(improve.Improve):
      def __init__(self):  # pylint: disable=super-init-not-called
        pass

      async def run_limits(self):
        return {"state": "ran"}

      async def contacts_open(self):
        return [], [], 0

      def limits_open(self, report):
        return ["BROKEN: your checker changed delivered files (a.csv). The harness put them back."], []

    worker = Worker()
    self.assertTrue(asyncio.run(worker.measure()))
    self.assertEqual([], worker.limits_left)


class ParallelImages(unittest.TestCase):

  def test_two_calls_of_one_server_keep_their_own_pictures(self):
    async def both():
      saving, other_done = asyncio.Event(), asyncio.Event()

      class Server(tools.MCPServer):
        tools, renewed = [], False

        def __init__(self):  # pylint: disable=super-init-not-called
          self.images = []

        async def call_tool(self, name, arguments):
          image = {"type": "image", "mimeType": "image/png", "data": name}
          blob = {"type": "resource", "resource": {"blob": "eA==", "uri": "x"}}
          return {"content": [image, blob] if name == "A" else [image]}

        async def keep_blob(self, held):
          saving.set()
          await other_done.wait()
          return "kept"

        def whole(self, text, what):
          return text

      server = Server()
      first = asyncio.create_task(server.call("A", {}))
      await saving.wait()
      second = await server.call("B", {})
      other_done.set()
      return await first, second

    first, second = asyncio.run(both())
    self.assertEqual(["A"], [data for _, data in first.images])
    self.assertEqual(["B"], [data for _, data in second.images])


class OneBrief(unittest.TestCase):

  def test_files_named_in_the_brief_count_like_those_in_the_instruction(self):
    def named(instruction, brief):
      agent = serve.Agent.__new__(serve.Agent)
      agent.session = type("S", (), {"instruction": instruction, "workdir": "/work"})()
      agent.brief_text = brief
      return sorted(agent.named_inputs())

    job = "Check `loads.xlsx` against criteria.pdf and write output/report.md."
    self.assertLessEqual(set(named(job, "")), set(named("Read `task.md` first.", job)))
    self.assertNotIn("output/report.md", named("Read `task.md` first.", job))


if __name__ == "__main__":
  unittest.main()
