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

"""Finds the solids of a 3D model that touch or overlap, by any amount.

A task that wants a model free of clashes often states a tolerance ("overlapping by more
than 2 mm"). The test that decides may have none: a collision test on meshes counts every
contact, and rounding turns two faces that share a plane into an overlap. So the harness
tests for contact of any size, and gives the worker the same program to run while it designs.
"""

import re
import shlex
from snippets import MOVED_IN

TOOL_PATH = "/tmp/ple_work/contacts.py"
REPORT_PATH = "/tmp/ple_work/contacts.json"
MODEL_RUN_SEC = 300  # the longest a delivered script may take to build its model

_MODEL = re.compile(r"\bifc(?:4x3|4|2x3)?\b|\.ifc\b|\bifcopenshell\b", re.I)
_CLASH = re.compile(r"\bclash\w*|\binterpenetrat\w*|\bcollisions?\b|\bcollid\w+|\binterferenc\w*|\bintersect\w*", re.I)
# said of shifts, areas and dates as much as of solids, so it counts only beside the plainer things that are built
_OVERLAP = re.compile(r"\boverlap(?:s|ping)?\b", re.I)


# said outright, this needs no built thing beside it
_STATED = re.compile(r"\b(?:zero|no)\s+(?:hard\s+)?clash\w*|\bclash[- ]free\b", re.I)
_REQUIRE = re.compile(r"\b(?:no|not|none|nothing|never|zero|without|avoid\w*|resolv\w+)\b|\bfree (?:of|from)\b|-free\b", re.I)
_SOLID = re.compile(r"\b(?:pipe|duct|tray|busway|conduit|element|solid|service|member|equipment|geometr\w*)s?\b", re.I)
_PART = re.compile(_SOLID.pattern + r"|\b(?:beam|column|girder|brace|slab|wall|footing|foundation|pile|plate|bolt|structure|cable"
                   r"|ladder|panel|rack|fixture|luminaire|sprinkler|sewer|culvert|model|object|component|part|MEP|discipline)s?\b", re.I)


def applies(instruction: str) -> bool:
  """Whether the task wants a 3D model whose solids must keep clear of one another.

  A clash word alone says nothing ("shifts may overlap", "tributary areas of beams"): within two sentences
  there has to be a clash word, a word that forbids it and a thing that is built.
  """
  text = instruction or ""
  if not _MODEL.search(text):
    return False
  sentences = [" ".join(s.split()) for s in re.split(r"(?<=[.;!?])\s+|\n\s*\n|\n\s*[-*]\s+", text)]
  return bool(_STATED.search(text)) or any(_REQUIRE.search(two) and (_CLASH.search(two) and _PART.search(two) or _OVERLAP.search(two) and _SOLID.search(two))
             for two in (" ".join(sentences[i:i + 2]) for i in range(len(sentences))))


# Runs in the task container, for the worker (`contacts.py model.ifc`, or a script that writes
# one) and for the harness (`contacts.py --report <json> <task folder> <start mark> <instruction>`).
SCRIPT = r'''
"""Lists every pair of solids in an IFC model that touch or overlap, by any amount.

    python3 /tmp/ple_work/contacts.py model.ifc        (or a .py that writes the model to argv[1])

Exit code 0: no pair. 1: pairs found. 2: the model could not be read.
"""
import json, os, re, shutil, subprocess, sys, tempfile, time

TEST_SEC = 240  # the longest the test of one model may take
NOISE_MM = 0.01  # an overlap smaller than this in a box test is rounding, not contact
MAX_MODELS = 8  # maximum delivered models tested before warning about skipped ones
# parts of a building that a run may have to go through
CROSSED = ("IfcCovering", "IfcSlab", "IfcWall", "IfcRoof", "IfcPlate", "IfcCurtainWall")


# members that bear on one another by design
BEARING = ("IfcBeam", "IfcColumn", "IfcFooting", "IfcSlab", "IfcMember", "IfcPlate", "IfcPile", "IfcWall")
BEARING_MM = 1.0  # two such members that overlap by no more than this in some direction only rest on each other


def joined(model):
    """The pairs of element ids that the model itself says are connected: by an element relation or by ports."""
    pairs, owner = set(), {}
    for rel in model.by_type("IfcRelNests"):
        for part in rel.RelatedObjects or ():
            if part.is_a("IfcPort") and rel.RelatingObject:
                owner[part.id()] = rel.RelatingObject.id()
    for rel in model.by_type("IfcRelConnectsPortToElement"):
        owner[rel.RelatingPort.id()] = rel.RelatedElement.id()
    for rel in model.by_type("IfcRelConnectsPorts"):
        a, b = owner.get(rel.RelatingPort.id()), owner.get(rel.RelatedPort.id())
        if a and b:
            pairs.add(frozenset((a, b)))
    for rel in model.by_type("IfcRelConnectsElements"):
        if rel.RelatingElement and rel.RelatedElement:
            pairs.add(frozenset((rel.RelatingElement.id(), rel.RelatedElement.id())))
    return pairs


def structural(a, b):
    """Whether both are structural members, which are meant to meet where they are connected."""
    return all(any(e.is_a(kind) for kind in BEARING) for e in (a, b))


def rests(a, b, extents):
    """Whether two structural members only touch, given the lengths by which their extents overlap."""
    return (structural(a, b)
            and bool(extents) and min(extents) <= BEARING_MM)


def contacts(path, given=(), mesh=True):
    """(number of solids, [{"a", "b", "kind", "overlap"}]) of the model at `path`.

    kind: "routed" when equipment or a run of a service is one of the two, "crossing" when a run
    goes right through a floor, wall, roof or covering, "given" when both parts come from a model
    the task supplied (their GlobalIds are in `given`), "other" for the rest. Without `mesh` only
    solids that are boxes along the axes are compared.
    """
    import ifcopenshell, ifcopenshell.geom
    model = ifcopenshell.open(path)
    parents = {rel.RelatingObject.id() for rel in model.by_type("IfcRelAggregates") if rel.RelatingObject and rel.RelatedObjects}
    solids = [e for e in model.by_type("IfcElement")
              if not e.is_a("IfcFeatureElement") and not e.is_a("IfcVirtualElement")
              and e.id() not in parents and e.Representation]
    if not solids:
        return 0, []
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    tree, boxes = ifcopenshell.geom.tree(), {}
    shapes = ifcopenshell.geom.iterator(settings, model, 1, include=solids)
    if shapes.initialize():
        while True:
            shape = shapes.get()
            if mesh:
                tree.add_element(shape)
            v, faces = shape.geometry.verts, shape.geometry.faces
            if v:
                axes = [v[0::3], v[1::3], v[2::3]]
                low, high = [min(a) * 1000 for a in axes], [max(a) * 1000 for a in axes]
                box = (high[0] - low[0]) * (high[1] - low[1]) * (high[2] - low[2])
                volume = 0.0
                if len(faces) <= 300:  # a box has twelve triangles
                    for i in range(0, len(faces), 3):
                        p, q, r = ([v[3 * faces[i + k] + n] * 1000 for n in range(3)] for k in range(3))
                        volume += (p[0] * (q[1] * r[2] - q[2] * r[1]) - p[1] * (q[0] * r[2] - q[2] * r[0])
                                   + p[2] * (q[0] * r[1] - q[1] * r[0])) / 6
                boxes[shape.id] = (low, high, box > 0 and abs(abs(volume) - box) <= 1e-3 * box)
            if not shapes.next():
                break
    by_id = {e.id(): e for e in solids}
    connected = joined(model)
    name = lambda e: f"{e.Name or e.GlobalId} ({e.is_a()})"
    found = {}

    def through(run, part):
        """Whether a run comes out on both sides of a floor, wall, roof or covering."""
        if not run.is_a("IfcDistributionElement") or not any(part.is_a(c) for c in CROSSED):
            return False
        if run.id() not in boxes or part.id() not in boxes:
            return False
        (lr, hr, _), (lp, hp, _) = boxes[run.id()], boxes[part.id()]
        return any(lr[k] < lp[k] and hr[k] > hp[k] for k in range(3))

    def add(a, b):
        key = frozenset((a, b))
        if len(key) < 2 or key in found or a not in by_id or b not in by_id:
            return
        ea, eb = by_id[a], by_id[b]
        size, extents = "", []
        if a in boxes and b in boxes:
            (la, ha, _), (lb, hb, _) = boxes[a], boxes[b]
            extents = [max(0.0, min(ha[k], hb[k]) - max(la[k], lb[k])) for k in range(3)]
            size = " x ".join(f"{x:.2f}" for x in extents) + " mm"
        routed = ea.is_a("IfcDistributionElement") or eb.is_a("IfcDistributionElement")
        kind = ("given" if ea.GlobalId in given and eb.GlobalId in given
                else "crossing" if through(ea, eb) or through(eb, ea)
                else "joint" if key in connected and structural(ea, eb) or rests(ea, eb, extents) else "routed" if routed else "other")
        # how far one would have to move to come apart is at most the smallest of the shared extents
        found[key] = {"a": name(ea), "b": name(eb), "overlap": size, "kind": kind,
                      "depth": round(min(extents), 3) if extents else None}

    if mesh:
        for c in tree.clash_collision_many(solids, solids, allow_touching=False):
            add(c.a.id(), c.b.id())
        # a solid wholly inside another has no faces that meet: found by how far it reaches in
        for c in tree.clash_intersection_many(solids, solids, tolerance=0.001, check_all=False):
            add(c.a.id(), c.b.id())
    # two boxes along the axes overlap exactly where their extents do, which a mesh test can miss
    exact = sorted((low[0], i) for i, (low, _, is_box) in boxes.items() if is_box)
    for n, (_, i) in enumerate(exact):
        li, hi, _ = boxes[i]
        for start, j in exact[n + 1:]:
            if start >= hi[0]:
                break
            lj, hj, _ = boxes[j]
            if all(min(hi[k], hj[k]) - max(li[k], lj[k]) > NOISE_MM for k in range(3)):
                add(i, j)
    order = {"routed": 0, "other": 1, "crossing": 2, "joint": 3, "given": 4}
    return len(solids), sorted(found.values(), key=lambda p: (order[p["kind"]], p["a"], p["b"]))


def build(script, folder, seconds):
    """Runs a script that writes a model, in a folder of its own: (path of the model or "", what went wrong)."""
    out = os.path.join(folder, "model.ifc")
    started = time.time()
    try:
        run = subprocess.run([sys.executable, os.path.abspath(script), out], cwd=folder, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, errors="replace", timeout=seconds,
                             env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    except subprocess.TimeoutExpired:
        return "", f"it was still running after {seconds} seconds"
    if not os.path.isfile(out):
        others = sorted(
            os.path.join(d, n) for d, _, names in os.walk(folder) for n in names if n.lower().endswith(".ifc")
        )
        if not others:
            # also detect absolute .ifc paths printed by the script or written beside it during this run
            script_dir = os.path.dirname(os.path.abspath(script))
            abs_hits = [p.strip().strip("'\"") for p in re.findall(r"(?:/[^\s'\"<>|]+?\.ifc)\b", run.stdout or "", re.I)]
            if os.path.isdir(script_dir):
                abs_hits += [os.path.join(script_dir, n) for n in sorted(os.listdir(script_dir)) if n.lower().endswith(".ifc")]
            others = sorted(dict.fromkeys(
                p for p in abs_hits if os.path.isfile(p) and os.path.getmtime(p) >= started - 1.0
            ))
        out = max(others, key=lambda p: (os.path.getmtime(p), p)) if others else ""
    if run.returncode:
        return out, f"it stopped with exit code {run.returncode}: " + " ".join((run.stderr or run.stdout).split())[-300:]
    return out, "" if out else "it wrote no .ifc file"


def tested(path, given=()):
    """contacts(), in a process of its own: the geometry library can crash or fail on a mesh.

    Then the boxes alone are compared, and the report says so (rough=True).
    """
    with tempfile.TemporaryDirectory(prefix="ple_contacts_") as folder:
        ids, out = os.path.join(folder, "given.json"), os.path.join(folder, "pairs.json")
        with open(ids, "w") as f:
            json.dump(sorted(given), f)
        last_err = ""
        for mode in ("mesh", "boxes"):
            try:
                run = subprocess.run([sys.executable, os.path.abspath(__file__), "--pairs", mode, path, ids, out],
                                     stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                                     timeout=TEST_SEC)
            except subprocess.TimeoutExpired:
                last_err = f"{mode} check timed out after {TEST_SEC} seconds"
                continue
            if run.returncode == 0 and os.path.isfile(out):
                with open(out) as f:
                    count, pairs = json.load(f)
                return count, pairs, mode == "boxes"
            last_err = " ".join((run.stderr or run.stdout).split())[-300:] or f"exit code {run.returncode}"
    raise ValueError(last_err or "the geometry library failed on it")


def shown(path, given=()):
    """The contacts of a model, or of the model a script writes: a dict for the report."""
    folder = tempfile.mkdtemp(prefix="ple_model_")
    try:
        built, wrong = (path, "")
        if path.lower().endswith(".py"):
            built, wrong = build(path, folder, int(os.environ.get("CONTACTS_BUILD_SEC", "300")))
        if not built:
            return {"solids": 0, "pairs": [], "error": wrong}
        count, pairs, rough = tested(os.path.abspath(built), given)
        return {"solids": count, "pairs": pairs, "error": wrong, "rough": rough}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


''' + MOVED_IN + r'''
def _moved_in(p, root, manifest):
    return came_after_the_start(p, (manifest or {}).get("base") or root, manifest)

def supplied(root, since, manifest=None):
    """The GlobalIds of the parts in the models the task supplied: how they meet is not the worker's doing."""
    ids = set()
    input_dirs = {"input", "inputs", "supplied", "reference", "existing", "source", "sources"}
    output_dirs = {"output", "outputs", "submission"}
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv", "venv"})
        for n in sorted(names):
            if not n.lower().endswith(".ifc"):
                continue
            p = os.path.join(folder, n)
            rel_parts = [seg.lower() for seg in os.path.relpath(p, root).split(os.sep)[:-1]]
            in_input = any(seg in input_dirs for seg in rel_parts) and not any(seg in output_dirs for seg in rel_parts)
            try:
                is_new = os.path.getmtime(p) > since or _moved_in(p, root, manifest)
                if (not is_new or in_input) and os.path.getsize(p) < 300_000_000:
                    with open(p, encoding="latin-1") as f:
                        ids.update(re.findall(r"=\s*IFC\w+\s*\(\s*'([0-9A-Za-z_$]{22})'", f.read(), re.I))
            except OSError:
                continue
    return ids


def delivered(root, mark, instruction, limit=None, manifest=None):
    """The models the task wrote, and the scripts it names as deliverables that write one."""
    since = os.path.getmtime(mark) if os.path.exists(mark) else 0
    models, scripts = [], []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv", "venv"})
        for n in sorted(names):
            p = os.path.join(folder, n)
            if os.path.islink(p) or (os.path.getmtime(p) <= since and not _moved_in(p, root, manifest)):
                continue
            if n.lower().endswith(".ifc"):
                models.append(p)
            elif n.lower().endswith(".py") and re.search(r"(?<![\w.-])" + re.escape(n) + r"(?![\w-])", instruction):
                with open(p, encoding="utf-8", errors="replace") as f:
                    if re.search(r"\bifcopenshell\b|\.ifc\b", f.read()):
                        scripts.append(p)
    # a script that is the deliverable is what will be run: a model beside it counts only when the task names it
    named = lambda p: re.search(r"(?<![\w.-])" + re.escape(os.path.basename(p)) + r"(?![\w-])", instruction)
    found = scripts + [p for p in models if named(p) or not scripts]
    return found[:limit] if limit is not None else found


def main(argv):
    if argv[:1] == ["--pairs"]:
        mode, path, ids, out = argv[1:5]
        with open(ids) as f:
            result = contacts(path, set(json.load(f)), mode == "mesh")
        with open(out, "w") as f:
            json.dump(result, f)
        return 0
    if argv[:1] == ["--report"]:
        out, root, mark, instruction = argv[1:5]
        manifest = None
        if len(argv) > 5 and argv[5]:
            try:
                with open(argv[5]) as f:
                    manifest = json.load(f)
            except (OSError, ValueError):
                manifest = None
        report = {"state": "ran", "models": []}
        try:
            import ifcopenshell, ifcopenshell.geom  # noqa: F401
        except Exception as exc:
            report["state"] = f"no ifcopenshell here ({type(exc).__name__})"
        else:
            all_files = delivered(root, mark, instruction, manifest=manifest)
            files = all_files[:MAX_MODELS]
            if len(all_files) > MAX_MODELS:
                report["skipped"] = [os.path.relpath(p, root) for p in all_files[MAX_MODELS:]]
                report["warning"] = f"{len(all_files) - MAX_MODELS} model(s) skipped after limit of {MAX_MODELS}"
            given = supplied(root, os.path.getmtime(mark), manifest=manifest) if files and os.path.exists(mark) else set()
            for p in files:
                held = {"file": os.path.relpath(p, root)}
                try:
                    held.update(shown(p, given))
                except Exception as exc:
                    held.update(solids=0, pairs=[], error="", untested=f"{type(exc).__name__}: {str(exc)[:200]}")
                # a model beside the script that wrote it says the same thing twice
                if not any(held["pairs"] and held["pairs"] == m["pairs"] for m in report["models"]):
                    report["models"].append(held)
        with open(out, "w") as f:
            json.dump(report, f)
        return 0
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    try:
        report = shown(argv[0])
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}")
        return 2
    if report["error"]:
        print("error:", report["error"])
        if not report["solids"]:
            return 2
    pairs = report["pairs"]
    count = lambda kind: sum(p["kind"] == kind for p in pairs)
    print(f"{report['solids']} solids. Pairs that touch or overlap: {len(pairs)} ({count('routed')} with equipment or a"
          f" run of a service, {count('other')} of other parts, {count('crossing')} runs through a floor, wall or covering, {count('joint')} joints)")
    if report.get("rough"):
        print("The geometry library failed on this model: only solids that are boxes along the axes were compared.")
    for p in pairs[:200]:
        print(f"- {p['a']} x {p['b']}" + (f": extents overlap {p['overlap']}" if p["overlap"] else "")
              + (" (passes through)" if p["kind"] == "crossing" else " (a joint)" if p["kind"] == "joint" else ""))
    return 1 if pairs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def report_command(root: str, mark: str, instruction: str, manifest_path: str = "/tmp/ple_work/start_manifest.json") -> str:
  """The shell command that tests the delivered models and writes the report to REPORT_PATH."""
  args = " ".join(shlex.quote(a) for a in (REPORT_PATH, root, mark, (instruction or "")[:60000], manifest_path))
  return f"rm -f {REPORT_PATH}; CONTACTS_BUILD_SEC={MODEL_RUN_SEC} python3 {TOOL_PATH} --report {args}"
