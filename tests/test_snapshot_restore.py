"""Selective review rollback preserves untouched source identities and full undo."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from stages import snapshot


class SelectiveSnapshotRestore(unittest.TestCase):
  def setUp(self):
    self.temporary = tempfile.TemporaryDirectory(prefix="ple-selective-restore-")
    self.addCleanup(self.temporary.cleanup)
    self.base = Path(self.temporary.name)
    self.root = self.base / "workspace"
    self.root.mkdir()
    self.mark = self.base / "start"
    self.mark.touch()
    self.tar, self.listing, self.manifest = [str(self.base / name) for name in ("before.tar", "listing.json", "manifest.json")]

  def execute(self, command):
    result = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
    self.assertEqual(0, result.returncode, result.stderr)
    data = snapshot.parse({"output": result.stdout, "exit_code": result.returncode})
    self.assertEqual(0, data["rc"], data)
    return data

  def save(self):
    return self.execute(snapshot.save_command(str(self.root), str(self.mark), self.tar, 10, self.listing, self.manifest))

  def restore(self):
    result = self.execute(snapshot.restore_command(str(self.root), self.tar, self.listing, self.manifest))
    self.assertEqual(0, result["damaged_count"], result)
    return result

  def test_read_only_review_preserves_inode_ctime_and_no_file_is_extracted(self):
    source = self.root / "criteria.txt"
    source.write_text("Original governing criterion")
    self.save()
    before = source.stat()
    result = self.restore()
    after = source.stat()
    self.assertEqual(0, result["restored"])
    self.assertEqual((before.st_ino, before.st_ctime_ns), (after.st_ino, after.st_ctime_ns))

  def test_mixed_changes_restore_files_types_links_modes_and_empty_directories(self):
    outside = self.base / "outside"
    outside.mkdir()
    (outside / "victim").write_text("External data must stay untouched")
    for name in ("unchanged", "changed", "deleted", "mode", "type"):
      (self.root / name).write_text(name + " original")
    os.chmod(self.root / "mode", 0o640)
    (self.root / "empty").mkdir()
    folder = self.root / "folder"
    folder.mkdir()
    (folder / "source").write_text("Nested source")
    os.chmod(folder, 0o750)
    os.utime(folder, ns=(1_700_000_000_123_456_789, 1_700_000_000_123_456_789))
    (self.root / "link").symlink_to("unchanged")
    (self.root / "directory-link").symlink_to("folder", target_is_directory=True)
    self.save()
    unchanged = (self.root / "unchanged").stat()
    folder_before = folder.stat()
    file_before = (self.root / "mode").stat()
    (self.root / "changed").write_text("wrong")
    (self.root / "deleted").unlink()
    os.chmod(self.root / "mode", 0o777)
    (self.root / "type").unlink()
    (self.root / "type").mkdir()
    (self.root / "type" / "child").write_text("new")
    (self.root / "new" / "deep").mkdir(parents=True)
    (self.root / "new" / "deep" / "extra").write_text("new")
    (self.root / "link").unlink()
    (self.root / "link").symlink_to(outside)
    shutil.rmtree(folder)
    folder.symlink_to(outside, target_is_directory=True)
    (self.root / "directory-link").unlink()
    (self.root / "directory-link").mkdir()
    (self.root / "directory-link" / "new-file").write_text("New content")
    (self.root / "empty").rmdir()
    self.restore()
    for name in ("unchanged", "changed", "deleted", "mode", "type"):
      self.assertEqual(name + " original", (self.root / name).read_text())
    self.assertEqual(0o640, stat.S_IMODE((self.root / "mode").stat().st_mode))
    self.assertTrue((self.root / "empty").is_dir())
    self.assertFalse((self.root / "new").exists())
    self.assertEqual(Path("unchanged"), (self.root / "link").readlink())
    self.assertEqual(Path("folder"), (self.root / "directory-link").readlink())
    self.assertEqual("Nested source", (folder / "source").read_text())
    self.assertEqual((stat.S_IMODE(folder_before.st_mode), folder_before.st_mtime_ns),
                     (stat.S_IMODE(folder.stat().st_mode), folder.stat().st_mtime_ns))
    self.assertEqual(file_before.st_mtime_ns, (self.root / "mode").stat().st_mtime_ns)
    self.assertEqual("External data must stay untouched", (outside / "victim").read_text())
    after = (self.root / "unchanged").stat()
    self.assertEqual((unchanged.st_ino, unchanged.st_ctime_ns), (after.st_ino, after.st_ctime_ns))

  def test_hardlinked_originals_survive_other_changed_files(self):
    first, alias = self.root / "first", self.root / "alias"
    first.write_text("Shared original bytes")
    os.link(first, alias)
    changed = self.root / "changed"
    changed.write_text("Other original bytes")
    self.save()
    before = first.stat()
    changed.write_text("wrong")
    self.restore()
    self.assertEqual(first.stat().st_ino, alias.stat().st_ino)
    self.assertEqual((before.st_ino, before.st_ctime_ns), (first.stat().st_ino, first.stat().st_ctime_ns))

  def test_snapshot_above_cap_preserves_the_earlier_archive(self):
    (self.root / "large").write_bytes(b"some source bytes")
    Path(self.tar).write_bytes(b"earlier valid snapshot")
    result = self.execute(snapshot.save_command(str(self.root), str(self.mark), self.tar, 0, self.listing, self.manifest))
    self.assertFalse(result["whole"])
    self.assertEqual(0, result["saved"])
    self.assertEqual(b"earlier valid snapshot", Path(self.tar).read_bytes())


if __name__ == "__main__":
  unittest.main()
