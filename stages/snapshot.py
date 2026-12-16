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
import hashlib, json, os, subprocess, sys
root, mark, tar, listing, manifest, cap = sys.argv[1:7]
since = os.path.getmtime(mark) if os.path.exists(mark) else 0
files, changed, total, sizes, links = [], [], 0, {}, []
def digest(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()
for folder, dirs, names in os.walk(root):
    dirs[:] = [d for d in dirs if d != ".git"]
    for n in names + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
        p = os.path.join(folder, n)
        if os.path.islink(p):
            links.append(p)
            sizes[p] = {"link": os.readlink(p)}
            continue
        if not os.path.isfile(p):
            continue
        st = os.stat(p)
        files.append(p)
        sizes[p] = {"size": st.st_size, "sha256": digest(p)}
        total += st.st_size
        if st.st_mtime > since:
            changed.append(p)
files.sort()
listed = sorted(files + links)
whole = total <= int(cap)
chosen = files + links if whole else changed + links
rc, err = 0, ""
temporary = tar + ".pending"
if os.path.exists(temporary):
    os.remove(temporary)
if chosen:
    r = subprocess.run(["tar", "--null", "-T", "-", "-cPf", temporary],
                       input=("\0".join(chosen) + "\0").encode(), capture_output=True)
    rc, err = r.returncode, r.stderr.decode("utf-8", "replace")[-300:]
if rc == 0:
    if chosen:
        os.replace(temporary, tar)
    elif os.path.exists(tar):
        os.remove(tar)
    json.dump(listed, open(listing, "w"))
    json.dump(sizes, open(manifest, "w"))
print(json.dumps({"files": len(files), "saved": len(chosen), "whole": whole,
                  "changed": len(changed), "rc": rc, "error": err}))
'''

# argv: workspace, archive, listing, manifest
RESTORE = r'''
import hashlib, json, os, subprocess, sys
root, tar, listing, manifest = sys.argv[1:5]
if not os.path.exists(listing) or not os.path.exists(manifest):
    print(json.dumps({"rc": -1, "error": "snapshot listing or manifest is missing"}))
    sys.exit(0)
raw = open(listing).read()
try:
    before = set(json.loads(raw))
except ValueError:
    before = set(raw.splitlines())  # snapshots made by earlier harness versions
removed, rc, err = 0, 0, ""
sizes = json.load(open(manifest))
for folder, dirs, names in os.walk(root):
    dirs[:] = [d for d in dirs if d != ".git"]
    for n in names + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
        p = os.path.join(folder, n)
        # Remove new links, and links replacing prior regular files/directories,
        # before tar can encounter them while restoring an earlier path.
        is_link = os.path.islink(p)
        was_link = isinstance(sizes.get(p), dict) and "link" in sizes[p]
        if (p not in before or (is_link and not was_link)) and (is_link or not os.path.isdir(p)):
            try:
                os.remove(p)
                removed += 1
            except OSError:
                pass
if os.path.exists(tar):
    r = subprocess.run(["tar", "-xPf", tar], capture_output=True)
    rc, err = r.returncode, r.stderr.decode("utf-8", "replace")[-300:]
damaged = []
for p, entry in sizes.items():
    if isinstance(entry, dict) and "link" in entry:
        if not os.path.islink(p) or os.readlink(p) != entry["link"]:
            damaged.append(p + " (link changed)")
        continue
    try:
        st = os.stat(p)
    except OSError:
        damaged.append(p + " (deleted)")
        continue
    if isinstance(entry, dict):
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                h.update(block)
        mismatch = os.path.islink(p) or st.st_size != entry["size"] or h.hexdigest() != entry["sha256"]
    else:
        mismatch = st.st_size != entry[0] or st.st_mtime_ns != entry[1]
    if mismatch:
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
  if result.get("timed_out") or result.get("exit_code", 0) != 0:
    return {"rc": -1, "error": "snapshot process did not complete successfully"}
  lines = [l for l in str(result.get("output", "")).splitlines() if l.startswith("{")]
  try:
    return json.loads(lines[-1])
  except (IndexError, ValueError):
    return {"rc": -1, "error": str(result.get("output", ""))[-300:]}
