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

"""Saves the workspace before the reviewer runs, and puts it back afterwards.

The reviewer's bash is not restricted, so it could change or delete any file.
Both scripts run in the task container with python3 and report as JSON.
"""

import json
import shlex

MANIFEST = "/tmp/ple_work/manifest.json"
LISTING = "/tmp/ple_work/files_before"

# argv: workspace, start marker, archive, listing, manifest, byte cap
SAVE = r'''
import json, os, subprocess, sys
root, mark, tar, listing, manifest, cap = sys.argv[1:7]
since = os.path.getmtime(mark) if os.path.exists(mark) else 0
files, changed, total, sizes, links = [], [], 0, {}, []
for folder, dirs, names in os.walk(root):
    dirs[:] = [d for d in dirs if d != ".git"]
    for n in names:
        p = os.path.join(folder, n)
        if os.path.islink(p):
            links.append(p)  # kept in the listing so a restore leaves it alone
            continue
        if not os.path.isfile(p):
            continue
        st = os.stat(p)
        files.append(p)
        sizes[p] = [st.st_size, st.st_mtime_ns]
        total += st.st_size
        if st.st_mtime > since:
            changed.append(p)
files.sort()
listed = sorted(files + links)
open(listing, "w").write("\n".join(listed) + ("\n" if listed else ""))
json.dump(sizes, open(manifest, "w"))
whole = total <= int(cap)
chosen = files if whole else changed
if os.path.exists(tar):
    os.remove(tar)
rc, err = 0, ""
if chosen:
    r = subprocess.run(["tar", "--null", "-T", "-", "-cPf", tar],
                       input="\0".join(chosen).encode(), capture_output=True)
    rc, err = r.returncode, r.stderr.decode("utf-8", "replace")[-300:]
print(json.dumps({"files": len(files), "saved": len(chosen), "whole": whole,
                  "changed": len(changed), "rc": rc, "error": err}))
'''

# argv: workspace, archive, listing, manifest
RESTORE = r'''
import json, os, subprocess, sys
root, tar, listing, manifest = sys.argv[1:5]
before = set(open(listing).read().splitlines()) if os.path.exists(listing) else set()
removed, rc, err = 0, 0, ""
for folder, dirs, names in os.walk(root):
    dirs[:] = [d for d in dirs if d != ".git"]
    for n in names:
        p = os.path.join(folder, n)
        if p not in before and not os.path.isdir(p):
            try:
                os.remove(p)
                removed += 1
            except OSError:
                pass
if os.path.exists(tar):
    r = subprocess.run(["tar", "-xPf", tar], capture_output=True)
    rc, err = r.returncode, r.stderr.decode("utf-8", "replace")[-300:]
sizes = json.load(open(manifest)) if os.path.exists(manifest) else {}
damaged = []
for p, (size, mtime) in sizes.items():
    try:
        st = os.stat(p)
    except OSError:
        damaged.append(p + " (deleted)")
        continue
    if st.st_size != size or st.st_mtime_ns != mtime:
        damaged.append(p + " (changed)")
print(json.dumps({"removed": removed, "rc": rc, "error": err, "damaged": damaged[:10], "damaged_count": len(damaged)}))
'''


def save_command(workdir: str, mark: str, tar: str, backup_mb: int,
                 listing: str = LISTING, manifest: str = MANIFEST) -> str:
  """Returns the command that saves the workspace before a review."""
  args = " ".join(shlex.quote(a) for a in [
      workdir, mark, tar, listing, manifest, str(backup_mb * 1_000_000)])
  return f"python3 - {args} <<'PLE_SAVE'\n{SAVE}\nPLE_SAVE"


def restore_command(workdir: str, tar: str,
                    listing: str = LISTING, manifest: str = MANIFEST) -> str:
  """Returns the command that puts the workspace back after a review."""
  args = " ".join(shlex.quote(a) for a in [workdir, tar, listing, manifest])
  return f"python3 - {args} <<'PLE_RESTORE'\n{RESTORE}\nPLE_RESTORE"


def parse(result: dict) -> dict:
  """Returns the JSON a script printed, or `{"rc": -1}` if it did not run."""
  lines = [l for l in str(result.get("output", "")).splitlines() if l.startswith("{")]
  try:
    return json.loads(lines[-1])
  except (IndexError, ValueError):
    return {"rc": -1, "error": str(result.get("output", ""))[-300:]}
