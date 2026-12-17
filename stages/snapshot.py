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
import hashlib, json, os, stat, subprocess, sys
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
    st = os.stat(folder)
    sizes[folder] = {"directory": True, "mode": stat.S_IMODE(st.st_mode), "mtime_ns": st.st_mtime_ns}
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
        sizes[p] = {"size": st.st_size, "mode": stat.S_IMODE(st.st_mode), "mtime_ns": st.st_mtime_ns}
        total += st.st_size
        if st.st_mtime > since:
            changed.append(p)
files.sort()
listed = sorted(sizes)
whole = total <= int(cap)
# Every caller requires a complete reversible snapshot before it can use this
# candidate. Do not hash or archive a known oversized workspace only to reject
# it afterwards, and leave an earlier valid snapshot untouched.
if not whole:
    print(json.dumps({"files": len(files), "saved": 0, "whole": False,
                      "changed": len(changed), "rc": 0, "error": "workspace exceeds snapshot byte cap"}))
    sys.exit(0)
for p in files:
    sizes[p]["sha256"] = digest(p)
chosen = sorted(sizes)
rc, err = 0, ""
temporary = tar + ".pending"
if os.path.exists(temporary):
    os.remove(temporary)
if chosen:
    r = subprocess.run(["tar", "--no-recursion", "--null", "-T", "-", "-cPf", temporary],
                       input=("\0".join(chosen) + "\0").encode(), capture_output=True)
    rc, err = r.returncode, r.stderr.decode("utf-8", "replace")[-300:]
if rc == 0:
    if chosen:
        os.replace(temporary, tar)
    elif os.path.exists(tar):
        os.remove(tar)
    json.dump(listed, open(listing, "w"))
    json.dump(sizes, open(manifest, "w"))
print(json.dumps({"files": len(files), "saved": len(files) + len(links), "whole": whole,
                  "changed": len(changed), "rc": rc, "error": err}))
'''

# argv: workspace, archive, listing, manifest
RESTORE = r'''
import hashlib, json, os, shutil, stat, subprocess, sys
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
with_dirs = any(isinstance(e, dict) and e.get("directory") for e in sizes.values())
def remove(p):
    global removed
    if os.path.isdir(p) and not os.path.islink(p):
        shutil.rmtree(p)
    else:
        os.unlink(p)
    removed += 1
# Check directory ancestors before inspecting descendants: never traverse a
# symlink the reviewer substituted for an original directory.
for p in sorted(sizes, key=lambda value: value.count(os.sep)):
    if not isinstance(sizes[p], dict) or not sizes[p].get("directory"):
        continue
    try:
        mode = os.lstat(p).st_mode
    except OSError:
        continue
    if not stat.S_ISDIR(mode):
        remove(p)
def digest(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()
def same(p, entry):
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if isinstance(entry, dict) and "link" in entry:
        return stat.S_ISLNK(st.st_mode) and os.readlink(p) == entry["link"]
    if isinstance(entry, dict) and entry.get("directory"):
        return (stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == entry["mode"]
                and st.st_mtime_ns == entry["mtime_ns"])
    if not stat.S_ISREG(st.st_mode):
        return False
    if not isinstance(entry, dict):
        return st.st_size == entry[0] and st.st_mtime_ns == entry[1]
    return (st.st_size == entry["size"] and digest(p) == entry["sha256"]
            and ("mode" not in entry or stat.S_IMODE(st.st_mode) == entry["mode"])
            and ("mtime_ns" not in entry or st.st_mtime_ns == entry["mtime_ns"]))
# Remove newly created paths bottom-up without following links. Include new
# empty directories in new snapshots; legacy manifests did not record them.
for folder, dirs, names in os.walk(root, topdown=False):
    if ".git" in os.path.relpath(folder, root).split(os.sep):
        continue
    for n in names + dirs:
        p = os.path.join(folder, n)
        if n == ".git":
            continue
        if p not in before and (with_dirs or not os.path.isdir(p) or os.path.islink(p)):
            try:
                remove(p)
            except OSError:
                pass
restore = [p for p, entry in sizes.items() if not same(p, entry)]
# A symlink or a directory may have replaced a saved regular path (or vice
# versa). Remove conflicting types before tar can traverse an untrusted link.
for p in sorted(restore, key=lambda value: value.count(os.sep), reverse=True):
    entry = sizes[p]
    try:
        mode = os.lstat(p).st_mode
    except OSError:
        continue
    want_dir = isinstance(entry, dict) and entry.get("directory")
    want_link = isinstance(entry, dict) and "link" in entry
    conflict = (stat.S_ISLNK(mode) or (stat.S_ISDIR(mode) != bool(want_dir))
                or (want_link and not stat.S_ISLNK(mode)))
    if conflict:
        remove(p)
if restore and os.path.exists(tar):
    restore_list = manifest + ".restore"
    with open(restore_list, "wb") as f:
        f.write(("\0".join(restore) + "\0").encode())
    try:
        r = subprocess.run(["tar", "--no-recursion", "--null", "-T", restore_list, "-xPf", tar], capture_output=True)
    finally:
        os.unlink(restore_list)
    rc, err = r.returncode, r.stderr.decode("utf-8", "replace")[-300:]
    # Tar formats vary in timestamp precision and extraction umask handling.
    # Restore exact saved metadata only for paths that needed restoration.
    metadata = set(restore) | {p for p, entry in sizes.items() if isinstance(entry, dict) and entry.get("directory")}
    for p in sorted(metadata, key=lambda value: value.count(os.sep), reverse=True):
        entry = sizes[p]
        if not isinstance(entry, dict) or "link" in entry or not os.path.exists(p):
            continue
        if "mode" in entry and stat.S_IMODE(os.stat(p).st_mode) != entry["mode"]:
            os.chmod(p, entry["mode"])
        if "mtime_ns" in entry and os.stat(p).st_mtime_ns != entry["mtime_ns"]:
            os.utime(p, ns=(os.stat(p).st_atime_ns, entry["mtime_ns"]))
damaged = []
for p, entry in sizes.items():
    if not same(p, entry):
        damaged.append(p + " (changed)")
print(json.dumps({"removed": removed, "restored": len(restore), "rc": rc, "error": err, "damaged": damaged[:10], "damaged_count": len(damaged)}))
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
