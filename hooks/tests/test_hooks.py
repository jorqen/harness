#!/usr/bin/env python3
"""Фикстурные тесты общих хуков: временный HOME, временный git-репозиторий, JSON на stdin.

Запуск (голое окружение — так работают приложения):
    env -i HOME=$HOME PATH=/usr/bin:/bin:/usr/sbin:/sbin python3 -m unittest discover -s ~/.agents/hooks/tests
Гейты реальных проектов не запускаются.
"""
import json
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

AGENTS = Path(__file__).resolve().parents[2]
HOOKS = AGENTS / "hooks"
GIT = ["/usr/bin/git", "-c", "user.email=t@t", "-c", "user.name=t"]


def git(repo, *args):
    return subprocess.run(GIT + list(args), cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, check=True).stdout


class HookCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agents-hooks-")).resolve()
        self.home = self.tmp / "home"
        self.projects = self.home / "Projects"
        self.repo = self.projects / "repo"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "-q")
        (self.repo / "app.py").write_text("print('hi')\n")
        git(self.repo, "add", "app.py")
        git(self.repo, "commit", "-qm", "init")
        self.state_root = self.tmp / "state"
        self.gates = self.tmp / "gates.json"
        self.gates.write_text('{"version": 2, "gates": {}}')
        self.transcript = self.tmp / "session.jsonl"
        self.transcript.write_text("")
        self.session = "sess-1"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self, **extra):
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "AGENTS_HOME": str(AGENTS),
               "AGENTS_STATE_ROOT": str(self.state_root), "AGENTS_GATES": str(self.gates), "LC_ALL": "C.UTF-8"}
        env.update(extra)
        return env

    def payload(self, **fields):
        base = {"session_id": self.session, "cwd": str(self.repo), "transcript_path": str(self.transcript),
                "hook_event_name": "SessionStart"}
        base.update(fields)
        return base

    def run_hook(self, script, payload, timeout=60, **extra):
        proc = subprocess.run([str(script)], input=json.dumps(payload), cwd=self.repo, env=self.env(**extra),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
        return proc.returncode, proc.stdout, proc.stderr

    def state(self):
        digest = hashlib.sha256(self.session.encode("utf-8")).hexdigest()
        return self.state_root / "v2" / "sessions" / digest

    def start(self, source="startup", **extra):
        return self.run_hook(HOOKS / "session-start.sh", self.payload(hook_event_name="SessionStart", source=source), **extra)

class SessionStartLifecycleTests(HookCase):
    def test_startup_only_emits_context_without_a_store(self):
        broken_agents = self.tmp / "broken-agents"
        broken_agents.mkdir()
        (broken_agents / "hooks").symlink_to(HOOKS)
        code, out, err = self.start(AGENTS_HOME=str(broken_agents), AGENTS_HEALTH_ENABLE="1")
        self.assertEqual(code, 0, err)
        self.assertNotIn("Оснастка:", out)
        self.assertIn("Активный проект:", out)
        self.assertFalse(self.state_root.exists())

    def test_projects_map_is_referenced_only_at_the_map_directory(self):
        self.projects.joinpath('AGENTS.md').write_text('PROJECT-MAP-FIXTURE\n')
        payload = self.payload(cwd=str(self.projects), hook_event_name='SessionStart', source='startup')
        code, out, err = self.run_hook(HOOKS / 'session-start.sh', payload)
        self.assertEqual(code, 0, err)
        self.assertNotIn('PROJECT-MAP-FIXTURE', out)
        self.assertEqual(out.splitlines().count('- ' + str(self.projects / 'AGENTS.md')), 1)
        code, out, err = self.start()
        self.assertEqual(code, 0, err)
        self.assertNotIn('PROJECT-MAP-FIXTURE', out)
        self.assertNotIn(str(self.projects / 'AGENTS.md'), out)





    def test_all_hook_lifecycles_ignore_native_and_repo_memory(self):
        canonical = os.path.realpath(self.repo)
        memory = self.home / ".claude" / "projects" / canonical.replace("/", "-").replace(".", "-") / "memory"
        memory.mkdir(parents=True)
        local = self.repo / ".agents/memory"
        local.mkdir(parents=True)
        paths = [memory / "handoff.md", memory / "MEMORY.md", local / "MEMORY.md"]
        for path in paths:
            path.write_text("LEGACY-CONTENT: " + str(path))
        before = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
        for source in ("startup", "resume", "compact"):
            for subagent in (False, True):
                with self.subTest(source=source, subagent=subagent):
                    script = "subagent-start.sh" if subagent else "session-start.sh"
                    event = "SubagentStart" if subagent else "SessionStart"
                    code, out, err = self.run_hook(HOOKS / script,
                        self.payload(hook_event_name=event, source=source))
                    self.assertEqual((code, err), (0, ""), out)
                    self.assertNotIn("MEMORY", out)
                    self.assertNotIn("LEGACY-CONTENT", out)
                    self.assertNotIn("Общая память проекта", out)
                    self.assertIn("Активный проект", out)
        self.assertEqual(before, {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths})

    def test_hooks_do_not_create_missing_memory(self):
        for source in ("startup", "resume", "compact"):
            code, out, err = self.start(source=source)
            self.assertEqual((code, err), (0, ""), out)
            self.assertNotIn("MEMORY", out)
            self.assertFalse((self.home / ".claude/projects").exists())
            self.assertFalse((self.repo / ".agents/memory").exists())

    def test_session_start_leaves_legacy_store_untouched(self):
        stale = self.state().parent / "old-session"
        stale.mkdir(parents=True)
        stale.joinpath("base").write_text("x\n")
        os.utime(stale, (0, 0))
        code, _, _ = self.start()
        self.assertEqual(code, 0)
        self.assertTrue(stale.exists())
        self.assertFalse(self.state().exists())












    def test_paths_with_spaces_and_non_projects_parent_rules(self):
        workspace = self.home / "100 Exercises" / "Company Name"
        workspace.mkdir(parents=True)
        workspace.joinpath("AGENTS.md").write_text("ПРАВИЛО-ВНЕ-PROJECTS\n")
        repo = workspace / "service with spaces"
        repo.mkdir()
        git(repo, "init", "-q")
        repo.joinpath("a.txt").write_text("a\n")
        git(repo, "add", "a.txt")
        git(repo, "commit", "-qm", "init")
        nested = repo / "nested folder"
        nested.mkdir()
        nested.joinpath("AGENTS.md").write_text("ПРАВИЛО-NESTED-SPACE\n")
        self.projects.joinpath("AGENTS.md").write_text("КАРТА-PROJECTS\n")
        self.repo = nested
        code, out, err = self.start()
        self.assertEqual(code, 0, err)
        for path in (workspace / "AGENTS.md", nested / "AGENTS.md"):
            self.assertEqual(out.splitlines().count("- " + str(path)), 1)
        for marker in ("ПРАВИЛО-ВНЕ-PROJECTS", "ПРАВИЛО-NESTED-SPACE", "КАРТА-PROJECTS"):
            self.assertNotIn(marker, out)
        self.assertNotIn(str(self.projects / "AGENTS.md"), out)


class SessionStartTests(HookCase):
    def tree_digest(self, root):
        digest = hashlib.sha256()
        for path in sorted(root.rglob("*")):
            digest.update(str(path.relative_to(root)).encode())
            digest.update(b"L" if path.is_symlink() else b"D" if path.is_dir() else b"F")
            if path.is_symlink():
                digest.update(os.readlink(path).encode())
            elif path.is_file():
                digest.update(path.read_bytes())
        return digest.hexdigest()

    def write_skill(self, root, name="fixture-skill"):
        package = root / ".agents" / "skills" / name
        package.mkdir(parents=True)
        package.joinpath("SKILL.md").write_text(
            "---\nname: %s\ndescription: fixture skill\n---\n# Fixture\n" % name
        )
        return package

    def test_session_start_only_renders_context_and_never_creates_bridges(self):
        company = self.projects / "Company"
        company.mkdir()
        company.joinpath("AGENTS.md").write_text("COMPANY-RULE\n")
        self.repo = company / "service"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.repo.joinpath("app.py").write_text("print('hi')\n")
        git(self.repo, "add", "app.py")
        git(self.repo, "commit", "-qm", "init")
        self.write_skill(company)
        before = self.tree_digest(self.repo)

        code, out, err = self.start(AGENTS_CLIENT="kimi")

        self.assertEqual(code, 0, err)
        self.assertNotIn("COMPANY-RULE", out)
        self.assertIn("- " + str(company / "AGENTS.md"), out)
        self.assertEqual(before, self.tree_digest(self.repo))
        self.assertFalse((self.repo / ".agents" / "skills").exists())
        self.assertFalse((self.repo / ".claude").exists())
        self.assertNotIn("/.agents/skills", (self.repo / ".git" / "info" / "exclude").read_text())

    def test_clients_get_instruction_routes_without_a_memory_layer(self):
        company = self.projects / "Company"
        company.mkdir()
        company.joinpath("AGENTS.md").write_text("COMPANY-RULE\n")
        self.repo = company / "service"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.repo.joinpath("app.py").write_text("print('hi')\n")
        git(self.repo, "add", "app.py")
        git(self.repo, "commit", "-qm", "init")
        self.repo.joinpath("AGENTS.md").write_text("PROJECT-RULE\n")
        memory = self.home / ".claude" / "projects" / os.path.realpath(self.repo).replace("/", "-").replace(".", "-") / "memory"
        memory.mkdir(parents=True)
        memory.joinpath("MEMORY.md").write_text("MEMORY-INDEX\n")

        code, out, err = self.start()
        self.assertEqual(code, 0, err)
        self.assertNotIn("COMPANY-RULE", out)
        self.assertNotIn("PROJECT-RULE", out)
        for path in (company / "AGENTS.md", self.repo / "AGENTS.md"):
            self.assertEqual(out.splitlines().count("- " + str(path)), 1)
        self.assertNotIn(str(AGENTS / "AGENTS.md"), out)
        self.assertNotIn("MEMORY", out)
        self.assertNotIn("Общая память проекта", out)

    def test_worktree_uses_its_active_rules_without_main_checkout_fallback(self):
        company = self.projects / "Company"
        company.mkdir()
        company.joinpath("AGENTS.md").write_text("COMPANY-RULE\n")
        main = company / "service"
        self.repo.rename(main)
        self.repo = main
        self.repo.joinpath("AGENTS.md").write_text("MAIN-RULE\n")
        worktree = self.tmp / "worktree"
        git(self.repo, "worktree", "add", "-qb", "feature", str(worktree))
        worktree.joinpath("AGENTS.md").write_text("WORKTREE-RULE\n")
        self.repo = worktree
        self.assertNotIn(company, worktree.parents)

        for subagent in (False, True):
            with self.subTest(subagent=subagent):
                if subagent:
                    code, out, err = self.run_hook(
                        HOOKS / "subagent-start.sh",
                        self.payload(hook_event_name="SubagentStart", source="startup"),
                    )
                    out = json.loads(out)["hookSpecificOutput"]["additionalContext"]
                else:
                    code, out, err = self.start()

                self.assertEqual(code, 0, err)
                for path in (company / "AGENTS.md", worktree / "AGENTS.md"):
                    self.assertEqual(out.splitlines().count("- " + str(path)), 1)
                self.assertNotIn(str(AGENTS / "AGENTS.md"), out)
                self.assertNotIn(str(main / "AGENTS.md"), out)
                for marker in ("WORKTREE-RULE", "MAIN-RULE", "COMPANY-RULE"):
                    self.assertNotIn(marker, out)

    def test_catalog_is_rendered_on_startup_resume_and_compact(self):
        self.write_skill(self.repo, "always-listed")
        for source in ("startup", "resume", "compact"):
            with self.subTest(source=source):
                code, out, err = self.start(source=source)
                self.assertEqual(code, 0, err)
                self.assertIn('"name": "always-listed"', out)

    def test_subagent_start_returns_instruction_routes_and_catalog_without_baseline(self):
        self.repo.joinpath("AGENTS.md").write_text("SUBAGENT-RULE\n")
        self.write_skill(self.repo, "subagent-skill")
        payload = self.payload(hook_event_name="SubagentStart", source="startup")
        code, out, err = self.run_hook(HOOKS / "subagent-start.sh", payload)
        self.assertEqual(code, 0, err)
        event = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(event["hookEventName"], "SubagentStart")
        context = event["additionalContext"]
        self.assertNotIn("SUBAGENT-RULE", context)
        self.assertNotIn(str(AGENTS / "AGENTS.md"), context)
        self.assertIn("- " + str(self.repo / "AGENTS.md"), context)
        self.assertIn('"name": "subagent-skill"', context)
        self.assertFalse(self.state().exists())






class HookDefinitionTests(unittest.TestCase):
    def test_no_prompt_journal_subscription_or_script(self):
        definitions = json.loads((HOOKS / "hooks.json").read_text())
        self.assertNotIn("UserPromptSubmit", definitions["hooks"])
        self.assertFalse((HOOKS / "user-prompt.sh").exists())


class PostEditTests(HookCase):
    def test_product_memory_filename_does_not_trigger_special_metadata_health(self):
        target = self.repo / "MEMORY.md"
        target.write_text("# Product memory documentation\n")
        broken_agents = self.tmp / "broken-agents"
        broken_agents.mkdir()
        (broken_agents / "hooks").symlink_to(HOOKS)
        payload = self.payload(hook_event_name="PostToolUse", tool_name="Edit",
                               tool_input={"file_path": str(target)})
        code, out, err = self.run_hook(HOOKS / "post-edit.sh", payload,
                                      AGENTS_HOME=str(broken_agents), AGENTS_HEALTH_ENABLE="1")
        self.assertEqual((code, out, err), (0, "", ""))

    def test_metadata_edit_reports_a_structural_health_finding_as_context(self):
        target = self.repo / "AGENTS.md"
        target.write_text("# Fixture\n")
        broken_agents = self.tmp / "broken-agents"
        broken_agents.mkdir()
        (broken_agents / "hooks").symlink_to(HOOKS)
        payload = self.payload(hook_event_name="PostToolUse", tool_name="Edit",
                               tool_input={"file_path": str(target)})
        code, out, err = self.run_hook(HOOKS / "post-edit.sh", payload,
                                       AGENTS_HOME=str(broken_agents), AGENTS_HEALTH_ENABLE="1")
        self.assertEqual((code, err), (0, ""))
        context = json.loads(out)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Оснастка:", context)

    def test_bare_return_err_without_local_rules_is_silent(self):
        svc = self.repo / "svc"
        svc.mkdir(parents=True)
        target = svc / "h.go"
        target.write_text("package x\n\nfunc f() error {\n\treturn err\n}\n")
        payload = self.payload(hook_event_name="PostToolUse", tool_name="Edit", tool_input={"file_path": str(target)})
        code, out, err = self.run_hook(HOOKS / "post-edit.sh", payload)
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "")

    def test_unknown_tool_input_does_not_guess_paths_from_command_text(self):
        svc = self.repo / "svc"
        svc.mkdir(parents=True)
        (svc / "h.go").write_text("package x\n\nvar t = struct{ Title string }{Title: err.Error()}\n")
        payload = self.payload(hook_event_name="PostToolUse", tool_name="Bash", cwd=str(svc),
                               tool_input={"command": "cat h.go"})
        code, out, err = self.run_hook(HOOKS / "post-edit.sh", payload)
        self.assertEqual((code, out, err), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
