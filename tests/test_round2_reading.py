"""Second-review cards for reading and images: T55, T57, T65, T66. No model is used."""

import io
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import config  # noqa: E402
import intake  # noqa: E402
from core import util  # noqa: E402
from harness import Agent  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402


class Standards(unittest.TestCase):
  def test_standards_of_other_countries_are_reference_material(self):
    for title in ("ASHRAE Standard 90.1", "AS 3600-2018 Concrete structures", "NZS 3101 Concrete", "Eurocode 2: Design",
                  "OSHA 1926.451", "CSA Code C22.1", "ACI 318-19"):
      self.assertTrue(intake.is_standard({"title": title, "path": "docs/a.pdf"}, config.REFERENCE_FOLDERS), title)
    self.assertTrue(intake.is_standard({"title": "Loads", "path": "codes/loads.pdf"}, config.REFERENCE_FOLDERS))
    for doc in ({"title": "Project Design Criteria", "path": "references/project_criteria.md"},
                {"title": "Is 3 enough pumps?", "path": "docs/memo.md"}):
      self.assertFalse(intake.is_standard(doc, config.REFERENCE_FOLDERS), doc)


class Terms(unittest.TestCase):
  def test_a_one_line_instruction_keeps_its_terms(self):
    said = intake.terms_of("You are working in /app/files/cmms_world. Update work order WO-4471 for chiller CH-2.")
    self.assertIn("wo-4471", [t.lower() for t in said])
    self.assertIn("ch-2", [t.lower() for t in said])


class Estimate(unittest.TestCase):
  def test_typographic_text_is_not_counted_twice(self):
    agent = Agent(MemorySession([]))
    agent.tools = []
    text = "\u00b1 25 \u00b0C \u2265 40 \u00b5m \u201cquoted\u201d " * 500
    got = agent.message_tokens([{"role": "user", "content": text}])
    self.assertLess(got, 1.25 * len(text.encode()) / 4)


class Images(unittest.TestCase):
  def test_a_16_bit_raster_can_be_viewed(self):
    from PIL import Image
    image = Image.new("I;16", (64, 64))
    image.putdata([i % 4000 for i in range(64 * 64)])
    out = io.BytesIO()
    image.save(out, "TIFF")
    url, _ = util.encode_image(out.getvalue(), 1, [0.0, 0.0, 1.0, 1.0])
    self.assertTrue(url.startswith("data:image/"))


if __name__ == "__main__":
  unittest.main(verbosity=2)
