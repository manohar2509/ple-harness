"""Acceptance cases of the third review that run whole steps: the brief, app images, zip members, large files, endings."""

import asyncio
import base64
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_limits as base  # noqa: E402  (it sets the path and the settings)

from PIL import Image  # noqa: E402

import checks  # noqa: E402
import config  # noqa: E402
from core import tools  # noqa: E402
from harness import Agent  # noqa: E402
from stages import improve, verdicts  # noqa: E402


def agent(instruction, brief=""):
  made = Agent.__new__(Agent)
  made.session = type("S", (), {"instruction": instruction, "workdir": "/work", "log": lambda self, text: asyncio.sleep(0),
                                "time_left": lambda self: None})()
  made.brief_text = brief
  return made


class BriefReachesTheRequestList(unittest.TestCase):  # N05

  JOB = ("Size the feeders in feeders.csv. The voltage drop shall not exceed 3 percent. Report the governing feeder, "
         "list every assumption, and write output/report.md. ") * 4

  def asked(self, instruction, brief=""):
    made = agent(instruction, brief)
    seen = []

    async def side_text(system, user, *a, **k):
      seen.append(user)
      return "1. Report the governing feeder"

    made.side_text = side_text
    asyncio.run(made.list_asks())
    return seen[0]

  def test_the_list_of_requests_is_made_from_the_brief_as_from_the_instruction(self):
    self.assertIn(self.JOB.strip(), self.asked(self.JOB))
    self.assertIn(self.JOB.strip(), self.asked("Read `task.md` and do the job it describes.", self.JOB))


class ImagesReachTheModel(unittest.TestCase):  # N08

  def test_each_call_shows_its_own_picture_under_its_own_name(self):
    def png(colour):
      held = io.BytesIO()
      Image.new("RGB", (8, 8), colour).save(held, "PNG")
      return base64.b64encode(held.getvalue()).decode()

    made = agent("x")
    made.pending_images, made.tools = [], [{"type": "function", "function": {"name": "view_image"}}]
    saved = []

    async def save_evidence(data, suffix=""):
      saved.append(data)
      return {"path": f"/tmp/x{len(saved)}{suffix}"}

    made.save_evidence = save_evidence
    server = type("Server", (), {"images": []})()
    for name, colour in (("draw_plan", "red"), ("draw_section", "blue")):
      result = tools.MCPResult("ok", images=[("image/png", png(colour))])
      paths, shown, warnings = asyncio.run(made._show_mcp_images(name, server, result))
      self.assertEqual((1, 1, []), (len(paths), shown, warnings))
    captions = [caption for caption, _ in made.pending_images]
    self.assertTrue(captions[0].startswith("draw_plan") and captions[1].startswith("draw_section"), captions)
    colours = [Image.open(io.BytesIO(data)).getpixel((0, 0)) for data in saved]
    self.assertEqual([(255, 0, 0), (0, 0, 255)], colours)


class ZipMembers(unittest.TestCase):  # N13

  def test_a_member_that_the_task_lists_and_the_zip_lacks_is_named(self):
    root, work = tempfile.mkdtemp(), tempfile.mkdtemp()
    mark = os.path.join(work, "mark")
    open(mark, "w").close()
    time.sleep(1.1)
    os.makedirs(os.path.join(root, "output"))
    with zipfile.ZipFile(os.path.join(root, "output/submission.zip"), "w") as z:
      z.writestr("loads.csv", "a,b\n1,2\n")
    task = "Write `output/submission.zip` containing exactly these files:\n- `loads.csv`\n- `schedule.csv`\n"
    os.makedirs(os.path.dirname(checks.REPORT_PATH), exist_ok=True)
    done = subprocess.run(["bash", "-c", checks.command(root, mark, task)], capture_output=True, text=True, check=False)
    self.assertEqual(0, done.returncode, done.stderr[-500:])
    with open(checks.REPORT_PATH) as f:
      self.assertIn("schedule.csv", f.read())


class ZipPatternsAndNesting(unittest.TestCase):  # N13

  def report(self, task, members):
    root, work = tempfile.mkdtemp(), tempfile.mkdtemp()
    mark = os.path.join(work, "mark")
    open(mark, "w").close()
    time.sleep(1.1)
    os.makedirs(os.path.join(root, "output"))
    with zipfile.ZipFile(os.path.join(root, "output/submission.zip"), "w") as z:
      for name, data in members.items():
        z.writestr(name, data)
    os.makedirs(os.path.dirname(checks.REPORT_PATH), exist_ok=True)
    done = subprocess.run(["bash", "-c", checks.command(root, mark, task)], capture_output=True, text=True, check=False)
    self.assertEqual(0, done.returncode, done.stderr[-500:])
    with open(checks.REPORT_PATH) as f:
      return f.read()

  def test_a_member_inside_an_inner_zip_does_not_count(self):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
      z.writestr("loads.csv", "a\n1\n")
    task = "Write `output/submission.zip` containing exactly these files:\n- `loads.csv`\n"
    self.assertIn("loads.csv", self.report(task, {"inner.zip": inner.getvalue()}))

  def test_names_that_are_patterns_accept_the_files_that_fill_them(self):
    task = "Write `output/submission.zip` containing, for each pump:\n- `pump_ID.csv`\n- `summary.csv`\n"
    said = self.report(task, {"pump_P1.csv": "a\n1\n", "pump_P2.csv": "a\n2\n", "summary.csv": "a\n3\n"})
    self.assertNotIn("missing", said.lower())


class LargePictures(unittest.TestCase):  # N16

  def test_a_very_large_scan_is_shrunk_or_refused_with_a_reason(self):
    from core.util import encode_image
    for mode, form in (("L", "PNG"), ("RGB", "JPEG"), ("RGBA", "PNG")):
      held = io.BytesIO()
      Image.new(mode, (12000, 9000)).save(held, form)
      try:
        url, _ = encode_image(held.getvalue(), 1, [0.0, 0.0, 1.0, 1.0])
        self.assertLess(len(url), 8_000_000, (mode, form))
      except ValueError as exc:
        self.assertIn("large", str(exc), (mode, form))


class LargeFiles(base.LimitsCheck):  # N17

  def test_a_large_file_that_cannot_be_put_back_is_said_to_be_altered(self):
    big = self.file("output/big.bin", b"")
    os.truncate(big, 101_000_000)  # over the size that a copy is kept of
    self.checker(base.line(), "open('output/big.bin', 'r+b').write(b'changed')\n", opens="output/big.bin")
    report = asyncio.run(self.agent.run_limits())
    self.assertEqual(["output/big.bin"], report["altered"])
    self.assertEqual([], report["rewrote"])
    self.assertIn("could not be put back", " ".join(self.agent.limits_open(report)[0]))


# the inherited cases run in their own suite
for _name in [n for n in dir(base.LimitsCheck) if n.startswith("test_")]:
  if _name not in LargeFiles.__dict__:
    setattr(LargeFiles, _name, None)


class AppActionsStandAtTheEnd(unittest.TestCase):  # N23

  def test_files_are_not_rolled_back_once_the_applications_were_changed(self):
    class Probe(improve.Improve):
      def __init__(self):  # pylint: disable=super-init-not-called
        self.version = {"answer": "old answer", "faults": [], "missing": []}
        self.actions = {"1": {"status": "ok"}}
        self.session = type("S", (), {"final_message": "new answer", "log": lambda self, text: asyncio.sleep(0),
                                      "time_left": lambda self: 900.0})()
        self.swapped, self.tool_calls_run = False, 3

      async def version_tool(self, action, store=""):
        self.swapped = self.swapped or action == "swap"
        return {"same": False}

    probe = Probe()
    self.assertFalse(asyncio.run(probe.last_version()))
    self.assertFalse(probe.swapped)
    self.assertEqual("new answer", probe.session.final_message)


class RulesOnNewWording(unittest.TestCase):  # N22

  def check(self, rule, yes, no):
    for text in yes:
      self.assertTrue(rule.search(text), text)
    for text in no:
      self.assertFalse(rule.search(text), text)

  def test_scored_quantity(self):
    self.check(config.OBJECTIVE, ["Minimise the total installed cost.", "Keep the duct route as short as possible.",
                                  "The lowest-weight frame scores best.", "Designs are ranked by life-cycle cost."],
               ["The minimum cover is 40 mm.", "Minimise disruption to tenants.", "Costs are listed in the price book."])

  def test_announced_and_waiting_work(self):
    self.check(config.ANNOUNCES_WORK, ["Next, I will compute the loads.", "Let me now build the model."],
               ["The pipe will carry 20 L/s.", "I would use copper here."])
    self.check(config.WAITS_FOR_OTHERS, ["Once you approve, I will proceed.", "After the engineer confirms, we start."],
               ["I will now write the file.", "If the span is long, deflection governs."])

  def test_money(self):
    self.check(verdicts.MONEY, ["Unit price of pipe is $12.", "Labor rate 45 per man-hour."],
               ["Total load shall not exceed 40 kN.", "Bond strength of rebar shall be 2 MPa."])


if __name__ == "__main__":
  unittest.main()
