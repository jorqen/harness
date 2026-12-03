#!/usr/bin/env python3
"""Regression coverage for the snapshot boundary used by the review runner."""
import importlib.util
import copy
import os
import shutil
import subprocess
import tempfile
import unittest
import sys
from unittest import mock
from pathlib import Path


SNAPSHOT_PATH = Path(__file__).resolve().parents[1] / "snapshot.py"
sys.path.insert(0, str(SNAPSHOT_PATH.parent))
SPEC = importlib.util.spec_from_file_location("snapshot", SNAPSHOT_PATH)
snapshot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(snapshot)
GIT = ["/usr/bin/git", "-c", "user.email=t@example.test", "-c", "user.name=t"]


def git(repo, *args):
    return subprocess.run(GIT + list(args), cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True).stdout


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="snapshot-"))
        self.previous_store = os.environ.get("AGENTS_SNAPSHOT_STORE")
        os.environ["AGENTS_SNAPSHOT_STORE"] = str(self.tmp / "snapshot-store")
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.write("обычный файл.txt", b"old\n")
        self.write("newline\nname.txt", b"old newline\n")
        self.write("delete me", b"delete\n")
        self.write("build/tracked.py", b"generated but tracked\n")
        self.write("Cargo.lock", b"tracked lock\n")
        self.write("mode.sh", b"#!/bin/sh\n")
        os.chmod(self.repo / "mode.sh", 0o755)
        os.symlink("обычный файл.txt", self.repo / "link")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "initial")

    def tearDown(self):
        if self.previous_store is None:
            os.environ.pop("AGENTS_SNAPSHOT_STORE", None)
        else:
            os.environ["AGENTS_SNAPSHOT_STORE"] = self.previous_store
        self.assertFalse((self.tmp / "snapshot-store").exists())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, path, content):
        output = self.repo / path
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(content)

    def test_working_tracks_unusual_names_deletion_renames_modes_and_symlinks(self):
        self.write("обычный файл.txt", b"changed\n")
        (self.repo / "newline\nname.txt").rename(self.repo / "renamed name.txt")
        (self.repo / "delete me").unlink()
        os.chmod(self.repo / "mode.sh", 0o644)
        (self.repo / "link").unlink()
        os.symlink("renamed name.txt", self.repo / "link")
        self.write("dist/untracked.py", b"ignored output\n")
        self.write("new.lock", b"untracked lock\n")
        captured = snapshot.capture(self.repo)
        self.assertIn("обычный файл.txt", captured["entries"])
        self.assertIn("delete me", captured["entries"])
        self.assertEqual(captured["entries"]["delete me"]["kind"], "deleted")
        self.assertEqual(captured["entries"]["newline\nname.txt"]["kind"], "deleted")
        self.assertIn("renamed name.txt", captured["entries"])
        self.assertNotIn("dist/untracked.py", captured["entries"])
        self.assertIn("Cargo.lock", captured["entries"])
        self.assertIn("build/tracked.py", captured["entries"])
        self.assertIn("new.lock", captured["entries"])
        self.assertEqual(captured["entries"]["mode.sh"]["mode"], 0o100644)
        self.assertEqual(captured["entries"]["link"]["kind"], "symlink")
        self.assertEqual(captured["entries"]["link"]["target"], "renamed name.txt")

    def test_modes_are_distinct_and_materialize_never_takes_working_version(self):
        self.write("обычный файл.txt", b"staged\n")
        git(self.repo, "add", "обычный файл.txt")
        self.write("обычный файл.txt", b"working\n")
        staged = snapshot.capture(self.repo, mode="staged")
        working = snapshot.capture(self.repo, mode="working")
        head = snapshot.capture(self.repo, mode="head")
        self.assertNotEqual(staged["digest"], working["digest"])
        self.assertNotEqual(staged["digest"], head["digest"])
        destination = self.tmp / "materialized"
        result = snapshot.materialize(staged, destination)
        self.assertTrue(result["source_head_tree"])
        self.assertTrue(result["selected_tree"])
        self.assertEqual((destination / "обычный файл.txt").read_bytes(), b"staged\n")
        self.assertEqual(set(git(destination, "ls-files", "-z").decode().split("\0")),
                         {"", "Cargo.lock", "build/tracked.py", "link", "mode.sh", "newline\nname.txt",
                          "delete me", "обычный файл.txt"})
        self.assertEqual(git(destination, "show", "HEAD:обычный файл.txt"), b"old\n")
        self.assertEqual(git(destination, "show", ":обычный файл.txt"), b"staged\n")
        check = subprocess.run(["/usr/bin/git", "diff", "--cached", "--check"], cwd=destination)
        self.assertEqual(check.returncode, 0)
        self.assertTrue(snapshot.verify_materialized(staged, destination, result))

    def test_materialized_git_copy_exposes_actual_diff_check_failure(self):
        self.write("обычный файл.txt", b"trailing whitespace \n")
        git(self.repo, "add", "обычный файл.txt")
        captured = snapshot.capture(self.repo, mode="staged")
        destination = self.tmp / "whitespace-copy"
        snapshot.materialize(captured, destination)
        self.assertNotEqual(subprocess.run(["/usr/bin/git", "diff", "--cached", "--check"], cwd=destination,
                                            stdout=subprocess.DEVNULL).returncode, 0)

    def test_working_materialize_keeps_source_index_and_selected_worktree(self):
        self.write("обычный файл.txt", b"working trailing \n")
        captured = snapshot.capture(self.repo, mode="working")
        destination = self.tmp / "working-copy"
        snapshot.materialize(captured, destination)
        self.assertEqual(git(destination, "show", "HEAD:обычный файл.txt"), b"old\n")
        self.assertEqual(git(destination, "show", ":обычный файл.txt"), b"old\n")
        self.assertNotEqual(subprocess.run(["/usr/bin/git", "diff", "--check"], cwd=destination,
                                            stdout=subprocess.DEVNULL).returncode, 0)

    def test_working_case_only_rename_uses_live_spelling_and_materializes_round_trip(self):
        indexed = self.repo / "AGENTS.MD"
        indexed.write_text("rules\n")
        git(self.repo, "add", "AGENTS.MD")
        git(self.repo, "commit", "-qm", "add instructions")
        live = self.repo / "AGENTS.md"
        indexed.rename(live)
        if not indexed.exists():
            self.skipTest("case-sensitive filesystem cannot reproduce a case-only working rename")
        self.assertTrue(live.exists())
        self.assertIn("AGENTS.MD", git(self.repo, "ls-files", "-z").decode().split("\0"))

        working = snapshot.capture(self.repo, mode="working")
        staged = snapshot.capture(self.repo, mode="staged")
        head = snapshot.capture(self.repo, mode="head")

        self.assertIn("AGENTS.md", working["entries"])
        self.assertNotIn("AGENTS.MD", working["entries"])
        self.assertIn("AGENTS.MD", staged["entries"])
        self.assertIn("AGENTS.MD", head["entries"])
        self.assertIn("AGENTS.MD", working["head_entries"])
        destination = self.tmp / "case-only-working-copy"
        materialization = snapshot.materialize(working, destination)
        self.assertTrue((destination / "AGENTS.md").is_file())
        self.assertIn("AGENTS.md", {child.name for child in destination.iterdir()})
        self.assertNotIn("AGENTS.MD", {child.name for child in destination.iterdir()})
        self.assertTrue(snapshot.verify_materialized(working, destination, materialization))

    def test_missing_git_spelling_never_borrows_a_casefolded_untracked_file(self):
        actual = self.repo / "untracked-name.txt"
        actual.write_text("untracked\n")
        requested = self.repo / "UNTRACKED-NAME.TXT"
        if requested.exists():
            self.skipTest("case-insensitive filesystem aliases the requested spelling")

        with self.assertRaises(FileNotFoundError):
            snapshot._working_source(self.repo, "UNTRACKED-NAME.TXT")

    def test_head_materialize_has_selected_commit_index_and_worktree(self):
        self.write("обычный файл.txt", b"committed snapshot\n")
        git(self.repo, "add", "обычный файл.txt")
        git(self.repo, "commit", "-qm", "selected")
        captured = snapshot.capture(self.repo, mode="head")
        destination = self.tmp / "head-copy"
        snapshot.materialize(captured, destination)
        self.assertEqual(git(destination, "show", "HEAD:обычный файл.txt"), b"committed snapshot\n")
        self.assertEqual(git(destination, "show", ":обычный файл.txt"), b"committed snapshot\n")
        self.assertEqual((destination / "обычный файл.txt").read_bytes(), b"committed snapshot\n")

    def test_materialize_keeps_staged_generated_file_that_matches_gitignore(self):
        self.write(".gitignore", b"generated/\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-qm", "ignore generated output")
        self.write("generated/openapi/errors/error.txt", b"staged generated input\n")
        git(self.repo, "add", "-f", "generated/openapi/errors/error.txt")
        captured = snapshot.capture(self.repo, mode="staged")
        destination = self.tmp / "generated-copy"
        snapshot.materialize(captured, destination)
        self.assertEqual((destination / "generated/openapi/errors/error.txt").read_bytes(),
                         b"staged generated input\n")
        self.assertTrue(snapshot.verify_materialized(captured, destination))

    def test_unborn_staged_is_captured_and_working_changes_are_detected(self):
        unborn = self.tmp / "unborn"
        unborn.mkdir()
        git(unborn, "init", "-q")
        (unborn / "a file").write_text("staged\n")
        git(unborn, "add", "a file")
        staged = snapshot.capture(unborn, mode="staged")
        head = snapshot.capture(unborn, mode="head")
        self.assertIsNone(staged["head"])
        self.assertIn("a file", staged["entries"])
        self.assertEqual(head["entries"], {})
        self.assertTrue(snapshot.assert_unchanged(staged))
        (unborn / "a file").write_text("working\n")
        self.assertTrue(snapshot.assert_unchanged(staged))
        working = snapshot.capture(unborn)
        (unborn / "a file").write_text("again\n")
        self.assertFalse(snapshot.assert_unchanged(working))

    def test_materialize_preserves_capture_after_source_changes(self):
        captured = snapshot.capture(self.repo)
        self.write("обычный файл.txt", b"later\n")
        destination = self.tmp / "copy"
        persisted = copy.deepcopy(captured)
        snapshot.materialize(persisted, destination)
        self.assertEqual((destination / "обычный файл.txt").read_bytes(), b"old\n")
        self.assertTrue(snapshot.verify_materialized(captured, destination))

    def test_materialize_validates_a_deleted_head_entry_as_absent(self):
        (self.repo / "delete me").unlink()
        captured = snapshot.capture(self.repo)
        destination = self.tmp / "deleted-copy"
        snapshot.materialize(captured, destination)
        self.assertFalse((destination / "delete me").exists())
        self.assertTrue(snapshot.verify_materialized(captured, destination))

    def test_materialized_copy_rejects_new_input_created_by_gate(self):
        captured = snapshot.capture(self.repo)
        destination = self.tmp / "gate-copy"
        snapshot.materialize(captured, destination)
        (destination / "created-by-gate.txt").write_text("new input\n")
        self.assertFalse(snapshot.verify_materialized(captured, destination))

    def test_verify_materialized_honours_explicit_shared_exclusions(self):
        self.write("models/generated.go", b"shared\n")
        captured = snapshot.capture(self.repo, exclude=("models",))
        destination = self.tmp / "excluded-copy"
        snapshot.materialize(captured, destination)
        self.assertTrue(snapshot.verify_materialized(captured, destination))

    def test_capture_rejects_input_changed_while_reading(self):
        source = self.repo / "обычный файл.txt"
        before = os.lstat(source)
        original_lstat = snapshot.os.lstat

        def changed_after_read(path):
            self.write("обычный файл.txt", b"changed during capture\n")
            return original_lstat(path)

        with mock.patch.object(snapshot.os, "lstat", side_effect=changed_after_read):
            with self.assertRaisesRegex(RuntimeError, "unstable snapshot input"):
                snapshot._stable_file(source, before)

    def test_working_capture_never_follows_replaced_tracked_directory_link(self):
        self.write("dir/file.txt", b"inside repo\n")
        git(self.repo, "add", "dir/file.txt")
        git(self.repo, "commit", "-qm", "tracked child")
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "file.txt").write_text("outside content\n")
        shutil.rmtree(self.repo / "dir")
        os.symlink(outside, self.repo / "dir")
        with self.assertRaisesRegex(RuntimeError, "symlink ancestor"):
            snapshot.capture(self.repo)

    def test_materialize_rejects_link_parent_and_tampered_digest(self):
        captured = snapshot.capture(self.repo)
        captured["entries"]["link/child"] = {
            "kind": "file", "mode": 0o100644, "digest": captured["entries"]["Cargo.lock"]["digest"],
        }
        captured["digest"] = snapshot.snapshot_digest(captured)
        with self.assertRaisesRegex(ValueError, "traverses a symlink"):
            snapshot.materialize(captured, self.tmp / "unsafe-copy")
        captured["digest"] = "tampered"
        with self.assertRaisesRegex(ValueError, "digest"):
            snapshot.materialize(captured, self.tmp / "tampered-copy")
        captured = snapshot.capture(self.repo)
        captured["head_entries"].pop("Cargo.lock")
        with self.assertRaisesRegex(ValueError, "head digest"):
            snapshot.materialize(captured, self.tmp / "tampered-baseline-copy")

    def test_public_digest_allows_selected_entries_to_be_replaced(self):
        captured = snapshot.capture(self.repo)
        captured["entries"] = {"Cargo.lock": captured["entries"]["Cargo.lock"]}
        self.assertNotEqual(captured["digest"], snapshot.snapshot_digest(captured))

    def test_workspace_skips_nested_git_and_files_does_not_follow_directory_symlink(self):
        workspace = self.tmp / "workspace"
        workspace.mkdir()
        (workspace / "top.txt").write_text("top\n")
        nested = workspace / "nested"
        nested.mkdir()
        git(nested, "init", "-q")
        (nested / "private.txt").write_text("nested\n")
        target = workspace / "target"
        target.mkdir()
        (target / "hidden.txt").write_text("hidden\n")
        os.symlink("target", workspace / "linked-dir")
        captured = snapshot.capture(workspace, kind="workspace")
        self.assertEqual(set(captured["entries"]), {"top.txt", "linked-dir"})
        self.assertEqual(captured["entries"]["linked-dir"]["kind"], "symlink")
        self.assertNotIn("linked-dir/hidden.txt", captured["entries"])

    def test_workspace_preserves_empty_skill_directory_and_link(self):
        workspace = self.tmp / "workspace-skills"
        (workspace / ".agents" / "skills").mkdir(parents=True)
        (workspace / ".claude").mkdir()
        os.symlink("../.agents/skills", workspace / ".claude" / "skills")
        captured = snapshot.capture(workspace, kind="workspace")
        self.assertIn(".agents/skills", captured["directories"])
        destination = self.tmp / "workspace-skills-copy"
        snapshot.materialize(captured, destination)
        self.assertTrue((destination / ".agents" / "skills").is_dir())
        self.assertEqual(os.readlink(destination / ".claude" / "skills"), "../.agents/skills")
        (workspace / ".agents" / "skills" / "SKILL.md").write_text("changed\n")
        self.assertNotEqual(captured["digest"], snapshot.capture(workspace, kind="workspace")["digest"])

    def test_submodule_fails_closed(self):
        head = git(self.repo, "rev-parse", "HEAD").decode().strip()
        git(self.repo, "update-index", "--add", "--cacheinfo", "160000," + head + ",module")
        with self.assertRaisesRegex(RuntimeError, "submodules"):
            snapshot.capture(self.repo, mode="staged")

    @unittest.skipIf(os.geteuid() == 0, 'root can read mode-000 directories')
    def test_unreadable_files_subtree_cannot_become_an_empty_snapshot(self):
        root = self.tmp / 'files'
        hidden = root / 'hidden'
        hidden.mkdir(parents=True)
        (hidden / 'input').write_text('must be inspected')
        hidden.chmod(0)
        try:
            with self.assertRaisesRegex(RuntimeError, 'cannot enumerate snapshot inputs'):
                snapshot.capture(root, kind='files')
        finally:
            hidden.chmod(0o700)

    def test_head_advance_with_unchanged_content_invalidates_current_snapshot(self):
        captured = snapshot.capture(self.repo)
        git(self.repo, 'commit', '--allow-empty', '-qm', 'same content, new commit')
        self.assertFalse(snapshot.assert_unchanged(captured))


if __name__ == "__main__":
    unittest.main()
