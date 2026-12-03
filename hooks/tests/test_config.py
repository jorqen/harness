#!/usr/bin/env python3
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpers.config import (
    REQUIRED_ROLES,
    ConfigurationError,
    load_registry,
    load_skill_scopes,
    required_role_paths,
    resolve,
    runtime_environment,
    tool_path,
)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gate-config-"))
        self.registry = self.tmp / "gates.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, gates):
        self.registry.write_text(json.dumps({"version": 2, "gates": gates}))

    def test_defaults_and_workspace_excludes(self):
        root = str(self.tmp / "workspace")
        self.write({root: {"kind": "workspace", "command": "true", "timeout": 1,
                           "exclude": ["nested"]}})
        entry = load_registry(self.registry)["gates"][os.path.realpath(root)]
        self.assertEqual(entry["mode"], "working")
        self.assertNotIn("cache", entry)
        self.assertEqual(entry["exclude"], ["nested"])

    def test_reports_every_invalid_profile(self):
        self.registry.write_text(json.dumps({"version": 1, "gates": {
            "relative": {"kind": "files", "command": "", "timeout": 0, "mode": "staged",
                         "exclude": ["nested/**"]},
            str(self.tmp / "bad"): {"kind": "other", "command": "true", "timeout": True,
                                     "dependencies": ["../escape"], "environment": ["NO-DASH"],
                                     "addons": {"x": {"command": "", "timeout": 0}}}
        }}))
        with self.assertRaises(ConfigurationError) as raised:
            load_registry(self.registry)
        self.assertRegex(str(raised.exception), re.compile(r"relative.*root must be an absolute.*bad.*kind", re.S))
        self.assertIn("exclude must be a list", str(raised.exception))

    def test_resolve_linked_worktree_to_configured_root(self):
        primary = self.tmp / "primary"
        linked = self.tmp / "linked"
        primary.mkdir()
        subprocess.run(["/usr/bin/git", "init", "-q"], cwd=primary, check=True)
        subprocess.run(["/usr/bin/git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "--allow-empty", "-qm", "initial"], cwd=primary, check=True)
        subprocess.run(["/usr/bin/git", "worktree", "add", "-qb", "linked", str(linked)], cwd=primary, check=True)
        self.write({os.path.realpath(primary): {"kind": "git", "command": "true", "timeout": 1}})
        entry = resolve(linked, self.registry)
        self.assertEqual(entry["configured_root"], os.path.realpath(primary))
        self.assertEqual(entry["root"], os.path.realpath(linked))

    def test_resolve_single_noncanonical_symlink_root(self):
        target = self.tmp / "target"
        alias = self.tmp / "alias"
        target.mkdir()
        alias.symlink_to(target, target_is_directory=True)
        self.write({str(alias): {"kind": "files", "command": "true", "timeout": 1}})
        registry = load_registry(self.registry)
        self.assertIn(os.path.realpath(target), registry["gates"])
        entry = resolve(target, self.registry)
        self.assertEqual(entry["configured_root"], os.path.realpath(target))
        self.assertEqual(entry["root"], os.path.realpath(target))

    def test_unhashable_schema_values_and_aliases_are_reported(self):
        root = str(self.tmp / "root")
        self.write({root: {"kind": [], "command": "true", "timeout": 1, "mode": []},
                    root + "/.": {"kind": "files", "command": "true", "timeout": 1}})
        with self.assertRaises(ConfigurationError) as raised:
            load_registry(self.registry)
        self.assertIn("kind must be git", str(raised.exception))
        self.assertIn("mode must be working", str(raised.exception))
        self.assertIn("duplicate canonical root", str(raised.exception))

    def test_duplicate_json_keys_and_minimal_path_are_rejected_or_supported(self):
        self.registry.write_text('{"version":2,"version":2,"gates":{}}')
        with self.assertRaises(ConfigurationError):
            load_registry(self.registry)
        environment = runtime_environment({"PATH": "/usr/bin:/bin"})
        self.assertIn("/opt/homebrew/bin", environment["PATH"])
        self.assertTrue(tool_path("go", environment).endswith("/go"))


    def test_retired_cache_and_baseline_fields_are_rejected(self):
        root = str(self.tmp / "root")
        for name in ("cache", "metadata_only", "diff_check"):
            with self.subTest(name=name):
                self.write({root: {"kind": "git", "command": "true", "timeout": 1, name: True}})
                with self.assertRaises(ConfigurationError) as raised:
                    load_registry(self.registry)
                self.assertIn("unknown fields: " + name, str(raised.exception))

    def test_skill_scopes_reject_ambiguous_identities_and_names(self):
        identity = str(self.tmp / "project")
        valid = {"cwd": identity, "skills": ["research"]}
        cases = [
            {"version": True, "scopes": [valid]},
            {"version": 1, "scopes": [valid, dict(valid, cwd=identity + "/.")]},
            {"version": 1, "scopes": [dict(valid, git_common_dir=identity)]},
            {"version": 1, "scopes": [dict(valid, skills=["research", "research"])]},
            {"version": 1, "scopes": [dict(valid, skills=["../escape"])]},
            {"version": 1, "scopes": [dict(valid, skills=[{}])]},
        ]
        for manifest in cases:
            with self.subTest(manifest=manifest):
                self.registry.write_text(json.dumps(manifest))
                with self.assertRaises(ConfigurationError):
                    load_skill_scopes(self.registry)
        self.registry.write_text(json.dumps({"version": 1, "scopes": [valid]}))
        self.assertEqual(load_skill_scopes(self.registry), [("cwd", os.path.realpath(identity), ["research"])])

    def test_required_role_paths_match_the_client_contract(self):
        root = self.tmp / "agents"
        self.assertEqual(REQUIRED_ROLES, {
            "kimi": ("explorer.md", "worker.md", "reviewer.md", "architect.md"),
        })
        self.assertEqual(required_role_paths(root), (
            root / "agents/kimi/explorer.md",
            root / "agents/kimi/worker.md",
            root / "agents/kimi/reviewer.md",
            root / "agents/kimi/architect.md",
        ))


if __name__ == "__main__":
    unittest.main()
