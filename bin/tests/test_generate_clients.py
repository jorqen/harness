"""Tests for client profile generation and drift detection."""
import copy
import importlib.machinery
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


SCRIPT = Path(__file__).resolve().parents[1] / "generate-clients"
generate_clients = importlib.machinery.SourceFileLoader("generate_clients", str(SCRIPT)).load_module()


class GenerateClientsTest(unittest.TestCase):
    def seed_fixture(self, root, profile=None):
        (root / "config").mkdir(parents=True)
        (root / "config" / "client-profile.json").write_text(
            json.dumps(profile or self.profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def write_fixture(self, root):
        self.seed_fixture(root)
        result = subprocess.run(
            [str(SCRIPT), "--write", "--agents-home", str(root)], text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def setUp(self):
        self.profile = json.loads(generate_clients.PROFILE_PATH.read_text(encoding="utf-8"))

    def test_write_then_check_generates_the_complete_fixture(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_fixture(root)
            self.assertEqual(generate_clients.check_outputs(root, generate_clients.expected_files(self.profile, root / "skills", root)), [])
            self.assertEqual(
                subprocess.run([str(SCRIPT), "--check", "--agents-home", str(root)], text=True, capture_output=True).returncode,
                0,
            )

    def test_role_context_precedes_every_kimi_role_instruction(self):
        files = generate_clients.expected_files(self.profile, generate_clients.GLOBAL_SKILLS_ROOT, generate_clients.SOURCE_ROOT)
        context = self.profile["roleContextInstruction"]
        for name, role in self.profile["roles"].items():
            instructions = f"{context}\n\n{role['instruction']}"
            self.assertIn(instructions, files[Path("agents/kimi") / f"{name}.md"])

    def test_shared_profile_carries_only_kimi_roles(self):
        self.assertNotIn("managedSettings", self.profile)
        for name, role in self.profile["roles"].items():
            self.assertEqual(set(role), {"description", "instruction", "kimi"}, name)

    def test_check_reports_missing_and_changed_outputs_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_fixture(root)
            missing = root / "agents/kimi/worker.md"
            missing.unlink()
            changed = root / "agents/kimi/reviewer.md"
            changed.write_text("drift\n", encoding="utf-8")
            result = subprocess.run([str(SCRIPT), "--check", "--agents-home", str(root)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("missing: agents/kimi/worker.md", result.stderr)
            self.assertIn("different: agents/kimi/reviewer.md", result.stderr)
            self.assertFalse(missing.exists())
            self.assertEqual(changed.read_text(encoding="utf-8"), "drift\n")

    def test_canonical_change_invalidates_the_derived_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_fixture(root)
            changed = copy.deepcopy(self.profile)
            changed["roles"]["worker"]["description"] = "Changed canonical description"
            (root / "config" / "client-profile.json").write_text(
                json.dumps(changed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            result = subprocess.run([str(SCRIPT), "--check", "--agents-home", str(root)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("different: agents/kimi/worker.md", result.stderr)

    def test_extra_generated_role_is_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_fixture(root)
            extra = root / "agents/kimi/obsolete.md"
            extra.write_text("---\nname: obsolete\n---\n", encoding="utf-8")
            self.assertEqual(generate_clients.check_outputs(root, generate_clients.expected_files(self.profile, root / "skills", root)), ["unexpected: agents/kimi/obsolete.md"])

    def test_write_refuses_unexpected_role_without_changing_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_fixture(root)
            managed = root / "agents/kimi/worker.md"
            before = managed.read_text(encoding="utf-8")
            extra = root / "agents/kimi/obsolete.md"
            extra.write_text("---\nname: obsolete\n---\n", encoding="utf-8")
            result = subprocess.run([str(SCRIPT), "--write", "--agents-home", str(root)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("unexpected generated role files: unexpected: agents/kimi/obsolete.md", result.stderr)
            self.assertTrue(extra.exists())
            self.assertEqual(managed.read_text(encoding="utf-8"), before)

    def test_kimi_roles_use_native_tools_without_claude_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_fixture(root)
            generated = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
            expected = {"config/client-profile.json"}
            expected.update(f"agents/kimi/{name}.md" for name in self.profile["roles"])
            self.assertEqual(generated, expected)
            for name, role in self.profile["roles"].items():
                document = (root / "agents/kimi" / f"{name}.md").read_text(encoding="utf-8")
                metadata = yaml.safe_load(document.split("---\n", 2)[1])
                self.assertNotIn("model", metadata)
                self.assertEqual(metadata["tools"], role["kimi"]["tools"])
                self.assertNotIn("LSP", metadata["tools"])
                self.assertNotIn("TodoWrite", metadata["tools"])

    def test_profile_failures_do_not_write_outputs(self):
        cases = {
            "duplicate": '{"roles": {}, "roles": {}}\n',
            "traversal": None,
            "malformed": None,
            "version": None,
            "role-field": None,
            "managed-settings": None,
        }
        for name, raw in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.write_fixture(root)
                managed = root / "agents/kimi/worker.md"
                before = managed.read_text(encoding="utf-8")
                profile = copy.deepcopy(self.profile)
                if name == "traversal":
                    profile["roles"]["../escape"] = profile["roles"].pop("worker")
                elif name == "malformed":
                    profile["roles"]["worker"]["kimi"]["tools"] = [""]
                elif name == "version":
                    profile["version"] = 2
                elif name == "role-field":
                    profile["roles"]["worker"]["model"] = "foreign-client"
                elif name == "managed-settings":
                    profile["managedSettings"] = {}
                content = raw or json.dumps(profile, ensure_ascii=False, indent=2) + "\n"
                (root / "config/client-profile.json").write_text(content, encoding="utf-8")
                result = subprocess.run([str(SCRIPT), "--write", "--agents-home", str(root)], text=True, capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(managed.read_text(encoding="utf-8"), before)
                self.assertFalse((root.parent / "escape.md").exists())

    def test_write_refuses_output_symlink_before_changing_any_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_fixture(root)
            profile = root / "config/client-profile.json"
            profile_before = profile.read_bytes()
            expected = generate_clients.expected_files(self.profile, root / "skills", root)
            malicious = root / "agents/kimi/worker.md"
            malicious.unlink()
            malicious.symlink_to(profile)
            other_outputs = {
                relative: (root / relative).read_bytes()
                for relative in expected
                if relative != Path("agents/kimi/worker.md")
            }

            result = subprocess.run(
                [str(SCRIPT), "--write", "--agents-home", str(root)], text=True, capture_output=True
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("generated path is a symlink: agents/kimi/worker.md", result.stderr)
            self.assertEqual(profile.read_bytes(), profile_before)
            self.assertTrue(malicious.is_symlink())
            for relative, before in other_outputs.items():
                self.assertEqual((root / relative).read_bytes(), before, relative)

    def test_role_text_and_tools_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = copy.deepcopy(self.profile)
            role = profile["roles"]["worker"]
            role["instruction"] = 'line one\\path\n""" and "quotes"'
            role["kimi"]["tools"] = ['Read "quoted"', "Bash\\path"]
            self.seed_fixture(root, profile)
            result = subprocess.run([str(SCRIPT), "--write", "--agents-home", str(root)], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            document = (root / "agents/kimi/worker.md").read_text(encoding="utf-8")
            metadata = yaml.safe_load(document.split("---\n", 2)[1])
            self.assertNotIn("model", metadata)
            self.assertEqual(metadata["tools"], role["kimi"]["tools"])
            self.assertIn(generate_clients.role_instructions(profile, role), document)


if __name__ == "__main__":
    unittest.main()
