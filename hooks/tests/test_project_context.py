"""Contract tests for the read-only project-context loader."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock


HOOKS = Path(__file__).resolve().parents[1]
MODULE_PATH = HOOKS / "project_context.py"
CLI_PATH = HOOKS.parent / "bin" / "project-skills"
SPEC = importlib.util.spec_from_file_location("project_context", MODULE_PATH)
project_context = importlib.util.module_from_spec(SPEC)
if SPEC.loader is not None:
    SPEC.loader.exec_module(project_context)


class ProjectContextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="project-context-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name).resolve()
        self.company = self.base / "company"
        self.company.mkdir()
        self.home = self.base / "agents-home"
        self.home.mkdir()
        self.optional = self.home / "optional-skills"
        self.optional.mkdir()

    def git(self, directory, *args):
        return subprocess.run(["/usr/bin/git", "-C", str(directory), *args], check=True,
                              text=True, capture_output=True).stdout.strip()

    def repository(self, name="repo"):
        root = self.company / name
        root.mkdir()
        self.git_init(root)
        return root

    def git_init(self, root):
        subprocess.run(["/usr/bin/git", "init", "--initial-branch=main", str(root)], check=True,
                       text=True, capture_output=True)
        self.git(root, "config", "user.email", "tests@example.invalid")
        self.git(root, "config", "user.name", "Project context tests")
        (root / "tracked.txt").write_text("initial\n")
        self.git(root, "add", "tracked.txt")
        self.git(root, "commit", "-m", "initial")

    def write_skill(self, name, *, root=None, body=None):
        package = (root or self.optional) / name
        package.mkdir(parents=True)
        (package / "SKILL.md").write_text(body or "---\nname: %s\ndescription: %s skill\n---\n# %s\n" %
                                        (name, name, name))
        return package

    def test_gitkeep_service_file_does_not_break_skill_discovery(self):
        repo = self.repository()
        skills = repo / ".agents/skills"
        skills.mkdir(parents=True)
        (skills / ".gitkeep").write_text("")
        empty = project_context.discover(repo, self.home)
        self.assertEqual(empty["errors"], [])
        self.assertEqual(empty["skills"], [])
        self.write_skill("valid", root=skills)
        populated = project_context.discover(repo, self.home)
        self.assertEqual(populated["errors"], [])
        self.assertEqual([item["name"] for item in populated["skills"]], ["valid"])

    def write_scopes(self, scopes):
        (self.home / "skill-scopes.json").write_text(json.dumps({"version": 1, "scopes": scopes}))

    def discover(self, cwd):
        return project_context.discover(str(cwd), str(self.home))

    def assert_record_shape(self, record):
        self.assertEqual(set(record), {"context", "skills", "fingerprint", "errors"})
        self.assertEqual(set(record["context"]), {"cwd", "active_root", "canonical_root", "git_common_dir",
                                                  "instructions"})
        self.assertIsInstance(record["skills"], list)
        self.assertIsInstance(record["errors"], list)
        self.assertTrue(record["fingerprint"])

    def test_native_and_repo_memory_are_not_a_discovery_contract(self):
        repo = self.repository()
        self.write_skill("local", root=repo / ".agents/skills")
        user_home = self.base / "user-home"
        user_home.mkdir()
        native = user_home / ".agents/projects" / str(repo).replace("/", "-").replace(".", "-") / "memory/MEMORY.md"
        local = repo / ".agents/memory/MEMORY.md"
        with mock.patch.object(project_context.Path, "home", return_value=user_home):
            before = self.discover(repo)
            self.assertFalse(native.parent.exists())
            self.assertFalse(local.parent.exists())
            for path in (native, local):
                path.parent.mkdir(parents=True)
                path.write_text("Different legacy index: " + str(path))
            after = self.discover(repo)
            self.assertEqual(after["errors"], [])
            self.assert_record_shape(after)
            self.assertEqual(after, before)
            for path in (native, local):
                self.assertEqual(path.read_text(), "Different legacy index: " + str(path))

    def test_external_worktree_uses_its_own_content_and_main_checkout_identity(self):
        main = self.repository()
        (main / "AGENTS.md").write_text("# main instructions\n")
        self.git(main, "add", "AGENTS.md")
        self.git(main, "commit", "-m", "instructions")
        worktree = self.company / "feature"
        self.git(main, "worktree", "add", "-b", "feature", str(worktree))
        (worktree / "AGENTS.md").write_text("# worktree instructions\n")
        (worktree / ".agents" / "skills").mkdir(parents=True)
        self.write_skill("local", root=worktree / ".agents" / "skills")
        self.write_skill("optional")
        common = self.git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.write_scopes([{ "git_common_dir": common, "skills": ["optional"] }])

        result = self.discover(worktree)

        self.assert_record_shape(result)
        context = result["context"]
        self.assertEqual(context["active_root"], str(worktree))
        self.assertEqual(context["canonical_root"], str(main))
        self.assertEqual(context["git_common_dir"], common)
        paths = {item["path"] for item in context["instructions"]}
        self.assertIn(str(worktree / "AGENTS.md"), paths)
        self.assertNotIn(str(main / "AGENTS.md"), paths)
        self.assertEqual({skill["name"] for skill in result["skills"]}, {"local", "optional"})
        self.assertEqual({skill["scope_kind"] for skill in result["skills"]}, {"repo", "optional"})

    def test_worktree_skill_ids_are_stable_but_deleted_active_content_never_falls_back_to_main(self):
        main = self.repository()
        package = self.write_skill("shared", root=main / ".agents" / "skills",
                                   body="---\nname: shared\ndescription: main\n---\n# main body\n")
        self.git(main, "add", ".agents/skills/shared/SKILL.md")
        self.git(main, "commit", "-m", "add shared skill")
        worktree = self.company / "feature"
        self.git(main, "worktree", "add", "-b", "feature", str(worktree))
        main_catalog, worktree_catalog = self.discover(main), self.discover(worktree)
        self.assertEqual(main_catalog["skills"][0]["id"], worktree_catalog["skills"][0]["id"])
        self.assertIn("main body", project_context.resolve_skill(worktree, worktree_catalog["skills"][0]["id"], self.home)["text"])

        shutil.rmtree(worktree / ".agents" / "skills" / "shared")
        after = self.discover(worktree)

        self.assertEqual(after["skills"], [])
        self.assertTrue(package.exists())

    def test_binary_asset_change_with_preserved_length_and_mtime_changes_hash_not_id(self):
        directory = self.company / "plain"
        directory.mkdir()
        package = self.write_skill("asset", root=directory / ".agents" / "skills")
        asset = package / "assets" / "icon.bin"
        asset.parent.mkdir()
        asset.write_bytes(b"ABCD")
        before = self.discover(directory)
        stamp = asset.stat().st_mtime_ns
        asset.write_bytes(b"WXYZ")
        os.utime(asset, ns=(stamp, stamp))
        after = self.discover(directory)
        self.assertEqual(before["skills"][0]["id"], after["skills"][0]["id"])
        self.assertNotEqual(before["skills"][0]["package_sha256"], after["skills"][0]["package_sha256"])
        self.assertNotEqual(before["fingerprint"], after["fingerprint"])

    def test_instruction_override_priority_empty_fallback_and_legacy_filename_diagnostic(self):
        directory = self.company / "plain"
        directory.mkdir()
        (directory / "AGENTS.md").write_text("# base\n")
        override = directory / "AGENTS.override.md"
        override.write_text("# override\n")
        first = self.discover(directory)
        self.assertEqual(first["context"]["instructions"], [{"path": str(override), "kind": "project"}])
        override.write_text("\n")
        second = self.discover(directory)
        self.assertEqual(second["context"]["instructions"], [{"path": str(directory / "AGENTS.md"), "kind": "project"}])
        (directory / "AGENTS.md").unlink()
        (directory / "AGENTS.MD").write_text("# legacy\n")
        legacy = self.discover(directory)
        self.assertTrue(any("AGENTS.MD" in error for error in legacy["errors"]))

    def test_instruction_symlink_boundaries_and_allowed_local_targets(self):
        first, second = self.repository("first"), self.repository("second")
        foreign = second / "AGENTS.md"
        foreign.write_text("# foreign instruction\n")
        (first / "AGENTS.md").symlink_to(foreign)
        self.assert_instruction_not_read(first, foreign)

        main = self.repository("main")
        canonical = main / "AGENTS.md"
        canonical.write_text("# canonical instruction\n")
        self.git(main, "add", "AGENTS.md")
        self.git(main, "commit", "-m", "canonical instructions")
        worktree = self.company / "worktree"
        self.git(main, "worktree", "add", "-b", "worktree", str(worktree))
        (worktree / "AGENTS.md").unlink()
        (worktree / "AGENTS.md").symlink_to(canonical)
        self.assert_instruction_not_read(worktree, canonical)

        company_instruction = self.company / "AGENTS.md"
        company_instruction.symlink_to(foreign)
        child = self.company / "plain"
        child.mkdir()
        self.assert_instruction_not_read(child, foreign)

        company_instruction.unlink()
        company_instruction.write_text("# company instruction\n")
        (first / "AGENTS.md").unlink()
        (first / "AGENTS.md").symlink_to(company_instruction)
        deduplicated = self.discover(first)
        self.assertEqual(deduplicated["context"]["instructions"],
                         [{"path": str(company_instruction), "kind": "company"}])

        (first / "AGENTS.md").unlink()
        rules = first / "docs" / "rules.md"
        rules.parent.mkdir()
        rules.write_text("# local rules\n")
        (first / "AGENTS.md").symlink_to("docs/rules.md")
        accepted = self.discover(first)
        self.assertEqual(accepted["context"]["instructions"][-1],
                         {"path": str(first / "AGENTS.md"), "kind": "project"})
        self.assertFalse(accepted["errors"])

    def assert_instruction_not_read(self, cwd, foreign):
        original = project_context._read_bytes
        reads = []

        def spy(path, expected=None):
            reads.append(Path(path).resolve())
            return original(path, expected)

        with mock.patch.object(project_context, "_read_bytes", side_effect=spy):
            result = self.discover(cwd)
        self.assertNotIn(foreign.resolve(), reads)
        self.assertNotIn(str(foreign), [item["path"] for item in result["context"]["instructions"]])
        self.assertTrue(result["errors"])

    def test_company_original_repeated_through_project_alias_is_deduplicated_to_company_scope(self):
        company_package = self.write_skill("shared", root=self.company / ".agents" / "skills")
        repo = self.repository()
        (repo / ".agents").mkdir()
        (repo / ".agents" / "skills").symlink_to(self.company / ".agents" / "skills", target_is_directory=True)

        result = self.discover(repo)

        self.assertEqual(len(result["skills"]), 1)
        self.assertEqual(result["skills"][0]["scope_kind"], "company")
        self.assertEqual(result["skills"][0]["path"], str(company_package))

    def test_nested_same_names_have_scoped_ids_and_resolve_exactly_one_package(self):
        repo = self.repository()
        outer = repo / ".agents" / "skills"
        inner = repo / "nested" / ".agents" / "skills"
        self.write_skill("shared", root=outer, body="---\nname: shared\ndescription: outer\n---\n# outer\n")
        self.write_skill("shared", root=inner, body="---\nname: shared\ndescription: inner\n---\n# inner\n")

        result = self.discover(repo / "nested")
        duplicates = [skill for skill in result["skills"] if skill["name"] == "shared"]
        self.assertEqual(len(duplicates), 2)
        self.assertEqual(len({skill["id"] for skill in duplicates}), 2)
        for skill in duplicates:
            resolved = project_context.resolve_skill(repo / "nested", skill["id"], self.home)
            self.assertEqual(resolved["id"], skill["id"])
            self.assertIn(skill["description"], resolved["text"])
        with self.assertRaises(project_context.ProjectContextError):
            project_context.resolve_skill(repo / "nested", "shared", self.home)

    def test_projects_do_not_leak_scoped_skills_or_instructions(self):
        first, second = self.repository("first"), self.repository("second")
        (first / "AGENTS.md").write_text("# first\n")
        self.write_skill("first-only", root=first / ".agents" / "skills")
        self.write_skill("second-only", root=second / ".agents" / "skills")

        result = self.discover(first)

        self.assertEqual({item["name"] for item in result["skills"]}, {"first-only"})
        self.assertNotIn(str(second), "\n".join(item["path"] for item in result["context"]["instructions"]))

    def test_company_chain_is_available_to_a_non_git_child_without_crossing_into_neighbors(self):
        shared = self.write_skill("company", root=self.company / ".agents" / "skills")
        first = self.company / "plain-first"
        second = self.base / "plain-second"
        first.mkdir()
        second.mkdir()
        self.write_skill("first", root=first / ".agents" / "skills")
        self.write_skill("second", root=second / ".agents" / "skills")

        result = self.discover(first)

        records = {item["name"]: item for item in result["skills"]}
        self.assertEqual(set(records), {"company", "first"})
        self.assertEqual(records["company"]["scope_kind"], "company")
        self.assertEqual(records["company"]["original_root"], str(shared))
        self.assertEqual(records["first"]["scope_kind"], "directory")

    def test_non_git_alias_uses_the_physical_company_chain_and_context(self):
        self.write_skill("company", root=self.company / ".agents" / "skills")
        physical = self.company / "plain"
        physical.mkdir()
        self.write_skill("physical", root=physical / ".agents" / "skills")
        alias = self.base / "plain-alias"
        alias.symlink_to(physical, target_is_directory=True)

        result = self.discover(alias)

        self.assertEqual(result["context"]["cwd"], str(physical))
        self.assertEqual({item["name"] for item in result["skills"]}, {"company", "physical"})

    def test_optional_scope_reloads_after_manifest_change_and_removal(self):
        repo = self.repository()
        package = self.write_skill("scoped")
        common = self.git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.write_scopes([{ "git_common_dir": common, "skills": ["scoped"] }])
        first = self.discover(repo)
        self.assertEqual([skill["name"] for skill in first["skills"]], ["scoped"])
        self.write_scopes([])
        second = self.discover(repo)
        self.assertEqual(second["skills"], [])
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        package.rename(self.optional / "removed")
        self.write_scopes([{ "git_common_dir": common, "skills": ["scoped"] }])
        third = self.discover(repo)
        self.assertEqual(third["skills"], [])
        self.assertTrue(any("scoped" in error for error in third["errors"]))

    def test_content_change_with_restored_mtime_changes_fingerprint(self):
        directory = self.company / "plain"
        directory.mkdir()
        package = self.write_skill("mutable", root=directory / ".agents" / "skills")
        before = self.discover(directory)
        document = package / "SKILL.md"
        stamp = document.stat().st_mtime_ns
        document.write_text("---\nname: mutable\ndescription: changed content\n---\n# mutable\n")
        os.utime(document, ns=(stamp, stamp))
        after = self.discover(directory)
        self.assertNotEqual(before["fingerprint"], after["fingerprint"])

    def test_missing_skill_resources_and_invalid_packages_are_diagnostics(self):
        directory = self.company / "plain"
        directory.mkdir()
        (directory / "AGENTS.md").write_text("# instructions\n")
        malformed = self.write_skill("broken", root=directory / ".agents" / "skills",
                                     body="---\nname: broken\nname: duplicate\ndescription: {native: map}\n---\n# broken\n")
        self.write_skill("missing-reference", root=directory / ".agents" / "skills",
                         body="---\nname: missing-reference\ndescription: resource check\n---\n[missing](references/gone.md)\n")
        result = self.discover(directory)
        self.assertEqual(result["skills"], [])
        self.assertTrue(any("missing" in error for error in result["errors"]))
        validated = project_context.validate_package(str(malformed))
        self.assertIsNone(validated["name"])
        self.assertIsNone(validated["description"])
        self.assertTrue(validated["errors"])

    def test_package_metadata_rejects_yaml_syntax_duplicates_and_native_values(self):
        cases = {
            "syntax": "---\nname: [unterminated\ndescription: broken\n---\n# broken\n",
            "duplicate": "---\nname: one\nname: two\ndescription: broken\n---\n# broken\n",
            "native": "---\nname: [not, text]\ndescription: {not: text}\n---\n# broken\n",
        }
        for name, body in cases.items():
            with self.subTest(name=name):
                package = self.write_skill(name, body=body)
                value = project_context.validate_package(str(package))
                self.assertEqual(value["path"], str(package))
                self.assertIsNone(value["name"])
                self.assertIsNone(value["description"])
                self.assertTrue(value["errors"])

    def test_rejects_unsupported_client_metadata_and_executable_markdown(self):
        cases = {
            "allowed-tools": "allowed-tools: Read",
            "model": "model: sonnet",
            "context": "context: fork",
            "hooks": "hooks: {}",
            "arguments": None,
            "client-directory": None,
            "executable-markdown": None,
        }
        for name, field in cases.items():
            with self.subTest(name=name):
                body = "---\nname: %s\ndescription: unsupported\n" % name
                body += (field + "\n" if field else "") + "---\n"
                body += ("$ARGUMENTS\n" if name == "arguments" else "${CLAUDE_SKILL_DIR}\n"
                         if name == "client-directory" else "!`date`\n"
                         if name == "executable-markdown" else "# skill\n")
                package = self.write_skill(name, body=body)
                result = project_context.validate_package(str(package))
                self.assertIsNone(result["name"])
                self.assertTrue(result["errors"])

    def test_compatibility_rejects_empty_or_whitespace_but_license_allows_empty(self):
        for name, compatibility in (("empty", "''"), ("spaces", "'   '")):
            with self.subTest(compatibility=compatibility):
                package = self.write_skill(name, body="---\nname: %s\ndescription: compatibility\ncompatibility: %s\n---\n# skill\n" %
                                           (name, compatibility))
                value = project_context.validate_package(str(package))
                self.assertIsNone(value["name"])
                self.assertTrue(value["errors"])
        licensed = self.write_skill("licensed", body="---\nname: licensed\ndescription: license\nlicense: ''\n---\n# skill\n")
        value = project_context.validate_package(str(licensed))
        self.assertEqual(value["errors"], [])
        self.assertEqual(value["metadata"]["license"], "")

    def test_package_contract_returns_hash_and_implicit_invocation_policy(self):
        package = self.write_skill("policy")
        value = project_context.validate_package(str(package))
        self.assertEqual(set(value), {"path", "original_root", "entry_path", "metadata", "name", "description",
                                      "package_sha256", "implicit_allowed", "errors"})
        self.assertEqual(value["path"], str(package))
        self.assertEqual(value["entry_path"], str(package / "SKILL.md"))
        self.assertEqual(value["name"], "policy")
        self.assertEqual(value["description"], "policy skill")
        self.assertTrue(value["package_sha256"])
        self.assertIsInstance(value["implicit_allowed"], bool)
        self.assertEqual(value["errors"], [])

    def test_ui_policy_requires_a_boolean_and_controls_implicit_invocation(self):
        package = self.write_skill("ui-policy")
        ui = package / "agents" / "openai.yaml"
        ui.parent.mkdir()
        ui.write_text("policy:\n  allow_implicit_invocation: never\n")
        invalid = project_context.validate_package(str(package))
        self.assertIsNone(invalid["name"])
        self.assertTrue(any("invocation policy" in error for error in invalid["errors"]))
        ui.write_text("policy:\n  allow_implicit_invocation: false\n")
        valid = project_context.validate_package(str(package))
        self.assertFalse(valid["implicit_allowed"])
        self.assertEqual(valid["errors"], [])

    def test_manifest_allows_only_the_explicit_optional_symlink_target(self):
        repo = self.repository()
        common = self.git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        external = self.home / "external"
        selected = self.write_skill("selected", root=external)
        unselected = self.write_skill("unselected", root=external)
        (self.optional / "selected").symlink_to(selected, target_is_directory=True)
        (self.optional / "unselected").symlink_to(unselected, target_is_directory=True)
        self.write_scopes([{ "git_common_dir": common, "skills": ["selected"] }])

        result = self.discover(repo)

        self.assertEqual([item["name"] for item in result["skills"]], ["selected"])
        self.assertEqual(result["errors"], [])

    def test_paths_with_spaces_remain_resolvable(self):
        root = self.company / "repo with spaces"
        root.mkdir()
        self.git_init(root)
        package = self.write_skill("spaced", root=root / ".agents" / "skills")

        catalog = self.discover(root)
        skill = catalog["skills"][0]
        resolved = project_context.resolve_skill(root, skill["id"], self.home)

        self.assertEqual(resolved["path"], str(package))
        self.assertIn("spaced skill", resolved["text"])

    def test_unsafe_and_broken_symlinks_never_load_target_content(self):
        directory, outside = self.company / "plain", self.base / "outside"
        directory.mkdir()
        outside.mkdir()
        secret = outside / "SKILL.md"
        secret.write_text("---\nname: secret\ndescription: secret\n---\n# secret\n")
        skills = directory / ".agents" / "skills"
        skills.mkdir(parents=True)
        (skills / "escape").symlink_to(outside, target_is_directory=True)
        (skills / "broken").symlink_to(directory / "vanished", target_is_directory=True)
        (directory / "AGENTS.md").symlink_to(secret)
        result = self.discover(directory)
        self.assertEqual(result["skills"], [])
        self.assertTrue(result["errors"])
        self.assertNotIn("secret", json.dumps(result))

    def test_inner_package_rejects_broken_escaping_and_sibling_cycle_symlinks(self):
        directory = self.company / "plain"
        directory.mkdir()
        skills = directory / ".agents" / "skills"
        self.write_skill("broken-inner", root=skills)
        self.write_skill("escaping-inner", root=skills)
        self.write_skill("cycle-inner", root=skills)
        (skills / "broken-inner" / "missing").symlink_to("vanished")
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "ordinary.txt").write_text("outside package\n")
        (skills / "escaping-inner" / "escape").symlink_to(outside, target_is_directory=True)
        cycle = skills / "cycle-inner"
        (cycle / "a").mkdir()
        (cycle / "b").mkdir()
        (cycle / "a" / "next").symlink_to("../b")
        (cycle / "b" / "next").symlink_to("../a")

        result = self.discover(directory)

        self.assertEqual(result["skills"], [])
        errors = "\n".join(result["errors"])
        self.assertIn("broken-inner", errors)
        self.assertIn("escaping-inner", errors)
        self.assertIn("escapes original root", errors)
        self.assertIn("cycle-inner", errors)

    def test_mutation_of_another_asset_during_read_is_reported_as_unstable(self):
        package = self.write_skill("unstable")
        first, second = package / "a.bin", package / "b.bin"
        first.write_bytes(b"first")
        second.write_bytes(b"second")
        original = project_context._read_bytes
        changed = False

        def mutate(path, expected=None):
            nonlocal changed
            data = original(path, expected)
            if Path(path) == first and not changed:
                changed = True
                second.write_bytes(b"other!")
            return data

        with mock.patch.object(project_context, "_read_bytes", side_effect=mutate):
            result = project_context.validate_package(str(package))

        self.assertIsNone(result["package_sha256"])
        self.assertTrue(any("changed while" in error for error in result["errors"]))

    def test_poisoned_git_environment_cannot_redirect_discovery_to_another_repository(self):
        first, second = self.repository("first"), self.repository("second")
        self.write_skill("first-only", root=first / ".agents" / "skills")
        self.write_skill("second-only", root=second / ".agents" / "skills")

        with mock.patch.dict(os.environ, {"GIT_DIR": str(second / ".git"),
                                          "GIT_WORK_TREE": str(second)}, clear=False):
            result = self.discover(first)

        self.assertEqual(result["context"]["active_root"], str(first))
        self.assertEqual([item["name"] for item in result["skills"]], ["first-only"])

    def test_discovery_is_read_only_and_cli_handles_bare_path_with_json_error(self):
        directory = self.company / "plain"
        directory.mkdir()
        self.write_skill("local", root=directory / ".agents" / "skills")
        before = self.tree_digest(self.base)
        result = self.discover(directory)
        self.assertFalse(result["errors"])
        self.assertEqual(before, self.tree_digest(self.base))
        process = subprocess.run([str(CLI_PATH), "context", "--cwd", str(directory),
                                  "--agents-home", str(self.home), "--json"], text=True, capture_output=True,
                                 env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(process.returncode, 0, process.stderr)
        cli = json.loads(process.stdout)
        self.assertEqual(cli["context"]["cwd"], str(directory))
        missing = subprocess.run([str(CLI_PATH), "context", "--cwd", str(self.base / "gone"),
                                  "--agents-home", str(self.home), "--json"], text=True, capture_output=True,
                                 env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertNotEqual(missing.returncode, 0)
        self.assertTrue(json.loads(missing.stdout)["errors"])
        usage = subprocess.run([str(CLI_PATH)], text=True, capture_output=True,
                                env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(usage.returncode, 2)
        self.assertTrue(json.loads(usage.stdout)["errors"])

    @staticmethod
    def tree_digest(root):
        digest = hashlib.sha256()
        for path in sorted(root.rglob("*")):
            relative = str(path.relative_to(root))
            digest.update(relative.encode())
            digest.update(b"L" if path.is_symlink() else b"D" if path.is_dir() else b"F")
            if path.is_symlink():
                digest.update(os.readlink(path).encode())
            elif path.is_file():
                digest.update(path.read_bytes())
        return digest.hexdigest()


if __name__ == "__main__":
    unittest.main()
