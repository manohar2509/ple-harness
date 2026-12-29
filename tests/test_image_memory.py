"""Very large drawing scans are viewed within the serve container's memory."""

import base64
import io
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MODEL_NAME", "test-model")

from PIL import Image
from core.util import encode_image

# four views at once of an A0 sheet at 300 dpi, in a process of their own so that its peak is theirs
FOUR_VIEWS = r'''
import asyncio, io, resource, sys
sys.path.insert(0, sys.argv[1])
from PIL import Image
from core.util import encode_image
out = io.BytesIO()
Image.new("P", (14043, 9933), 0).save(out, "PNG")
data = out.getvalue()
async def main():
    await asyncio.gather(*(asyncio.to_thread(encode_image, data, 1, [0.0, 0.0, 1.0, 1.0]) for _ in range(4)))
asyncio.run(main())
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(peak if sys.platform == "darwin" else peak * 1024)
'''


def shown(data):
  url, note = encode_image(data, 1, [0.0, 0.0, 1.0, 1.0])
  return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGB"), note


class Memory(unittest.TestCase):
  def test_four_large_scans_at_once_stay_under_the_limit(self):
    result = subprocess.run([sys.executable, "-c", FOUR_VIEWS, str(ROOT)], capture_output=True, text=True,
                            env={**os.environ, "MODEL_NAME": "gemini-4-hydrogen"}, timeout=600)
    self.assertEqual(0, result.returncode, result.stderr[-800:])
    self.assertLess(int(result.stdout.split()[-1]), 1_200_000_000)

  def test_transparent_areas_still_show_white(self):
    for mode, colour in (("RGBA", (0, 0, 0, 0)), ("LA", (0, 0)), ("P", 0)):
      image = Image.new(mode, (3000, 2000), colour)
      out = io.BytesIO()
      image.save(out, "PNG", **({"transparency": 0} if mode == "P" else {}))
      picture, note = shown(out.getvalue())
      self.assertEqual((255, 255, 255), picture.getpixel((10, 10)), mode)
      self.assertIn("3000x2000 px, shown as", note)


if __name__ == "__main__":
  unittest.main(verbosity=2)
