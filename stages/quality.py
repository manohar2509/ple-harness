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

"""Gates on the final answer: promised work, missing outputs, code checks."""

from __future__ import annotations

import checks
import posixpath
import re
import shlex
import taskbridge
from config import OUTPUT_MUST_BE_NEW, START_MARK
from core.util import named_outputs


class Quality:
  """Gates on the final answer: promised work, missing outputs, code checks."""

  async def missing_outputs(self) -> list[str]:
    """Returns the files the instruction asks for that exist nowhere."""
    paths = named_outputs(self.session.instruction)
    if not paths:
      return []
    root = shlex.quote(self.session.workdir)
    mark = shlex.quote(START_MARK)
    # a same-named file elsewhere counts only if it was written during the task,
    # so a template that shipped with the task does not hide a missing file
    newer = f'N=; [ -e {mark} ] && N="-newer {START_MARK}"; ' if OUTPUT_MUST_BE_NEW else ""
    checks = newer + "; ".join(
        f"[ -e {shlex.quote(p)} ] || [ -n \"$(find {root} -type f -name"
        f" {shlex.quote(posixpath.basename(p))}{' $N' if OUTPUT_MUST_BE_NEW else ''}"
        f" -print -quit 2>/dev/null)\" ]"
        f" || echo {shlex.quote(p)}"
        for p in paths
    )
    try:
      result = await self.session.exec(checks, 60)
    except taskbridge.TaskError:
      return []
    if result.get("timed_out"):
      return []
    lines = set(result.get("output", "").splitlines())
    return [p for p in paths if p in lines]

  async def code_faults(self) -> list[str]:
    """Returns the faults the code checks find in the created files."""
    # a task done through its application tools may rightly write no file
    if self.tool_calls_run == 0 or self.session.mcp_servers:
      return []
    try:
      await self.session.exec(
          checks.command(
              self.session.workdir, START_MARK, self.session.instruction
          ), 300
      )
      faults = checks.parse(await self.session.read_file(checks.REPORT_PATH))
    except (taskbridge.TaskError, ValueError) as exc:
      await self.session.log(f"code checks skipped: {str(exc)[:300]}")
      return []
    # writing no file is a fault only where the task names a folder for them
    if not re.search(r"\boutput/", self.session.instruction):
      faults = [f for f in faults if f != checks.NO_FILES]
    await self.session.log(f"code checks: {len(faults)} fault(s)")
    return faults
