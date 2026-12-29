"""Code that several of the container's scripts share, as text. No imports of the entry, so any module can use it."""

# whether a file whose time is old is still not the file the task shipped with: copied or moved here after the start
MOVED_IN = r'''
def came_after_the_start(path, base, manifest):
    import hashlib, os
    if not isinstance(manifest, dict) or not manifest:
        return False
    try:
        size = os.path.getsize(path)
        name = os.path.relpath(path, base)
        if size > 20_000_000 or name.startswith(".."):
            return False
        was = manifest.get("files", {}).get(name)
        if was is None:
            return bool(manifest.get("complete"))
        if was[0] != size:
            return True
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return was[1] != h.hexdigest()
    except OSError:
        return False
'''
