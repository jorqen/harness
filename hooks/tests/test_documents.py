#!/usr/bin/env python3
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpers.documents import document_anchors, document_references, inspect_document, map_document_path, reference_target


class DocumentValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="document-links-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, relative, content):
        path = self.tmp / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_inline_reference_import_and_anchors(self):
        target = self.write("docs/target.md", "# One\n\nRepeated\n--------\n\n# Repeated\n\n<a id=\"manual\"></a>\n<a name='legacy'></a>\n")
        source = self.write("CLAUDE.md", "[inline](docs/target.md#one)\n[reference][target]\n@docs/target.md#repeated-1\n[manual](docs/target.md#manual)\n[legacy](docs/target.md#legacy)\n[target]: <docs/target.md>\n")
        inspection = inspect_document(source)
        self.assertEqual(inspection.findings, [])
        self.assertEqual(document_references(source.read_text(encoding="utf-8"), source), inspection.references)
        self.assertEqual([reference.kind for reference in inspection.references],
                         ["markdown-link", "reference-link", "import", "markdown-link", "markdown-link"])
        self.assertEqual(document_anchors(target.read_text(encoding="utf-8")),
                         {"one", "repeated", "repeated-1", "manual", "legacy"})
        ordinary = self.write("notes.md", "@docs/target.md#repeated-1\n")
        self.assertEqual(document_references(ordinary.read_text(encoding="utf-8"), ordinary), [])

    def test_escaped_parentheses_and_underscores_in_github_slug(self):
        self.write("docs/with)paren.md", "# API_v2\n")
        source = self.write("AGENTS.md", "[target](docs/with\\)paren.md#api_v2)\n")
        self.assertEqual(inspect_document(source).findings, [])

    def test_terminal_line_suffix_checks_only_the_local_file(self):
        target = self.write("src/api.rs", "fn main() {}\n")
        source = self.write("AGENTS.md", "[api](%s:170)\n" % target)
        self.assertEqual(inspect_document(source).findings, [])
        self.assertEqual(reference_target("%s:170" % target), (str(target), ""))
        self.assertIsNone(reference_target("https://example.test/api.rs:170"))
        self.assertIsNone(reference_target("https:api.rs:170"))
        self.assertIsNone(reference_target("mailto:person@example.test"))

    def test_relative_terminal_line_suffix_preserves_missing_and_anchor_checks(self):
        self.write("target.md", "# Present\n")
        source = self.write("AGENTS.md", "[present](target.md:170)\n[missing](missing.md:2)\n[anchor](target.md:3#absent)\n")
        self.assertEqual(reference_target("target.md:170"), ("target.md", ""))
        findings = inspect_document(source).findings
        self.assertEqual([(finding.line, finding.message) for finding in findings], [
            (2, "local target does not exist"),
            (3, "local anchor does not exist"),
        ])

    def test_missing_paths_broken_symlinks_and_anchors_are_findings(self):
        self.write("present.md", "# Present\n")
        broken = self.tmp / "broken.md"
        broken.symlink_to(self.tmp / "vanished.md")
        source = self.write("AGENTS.md", "[missing](missing.md)\n[link](broken.md)\n[anchor](present.md#absent)\n")
        findings = inspect_document(source).findings
        self.assertEqual([(finding.line, finding.message) for finding in findings], [
            (1, "local target does not exist"),
            (2, "local target is a broken symbolic link"),
            (3, "local anchor does not exist"),
        ])

    def test_percent_decoded_unicode_and_spaces(self):
        self.write("docs/guide with space.md", "# Привет мир\n")
        source = self.write("AGENTS.md", "# Current\n[guide](<docs/guide%20with%20space.md#%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82-%D0%BC%D0%B8%D1%80>)\n[self](#current)\n")
        self.assertEqual(inspect_document(source).findings, [])

    def test_fenced_and_inline_code_examples_are_not_references(self):
        source = self.write("AGENTS.md", "`[inline](missing.md)`\n\n```md\n[example](missing.md)\n@missing.md\n[ref]: missing.md\n```\n")
        inspection = inspect_document(source)
        self.assertEqual(inspection.references, [])
        self.assertEqual(inspection.findings, [])

    def test_escaped_markdown_syntax_is_not_a_link(self):
        source = self.write("AGENTS.md", "\\[Kubernetes\\](unstable)\n")
        self.assertEqual(document_references(source.read_text(encoding="utf-8"), source), [])

    def test_external_urls_are_recorded_without_local_checks(self):
        source = self.write("AGENTS.md", "[web](https://example.test/path)\n[mail](mailto:person@example.test)\n")
        inspection = inspect_document(source)
        self.assertEqual(len(inspection.references), 2)
        self.assertEqual(inspection.findings, [])

    def test_snapshot_mapping_keeps_absolute_agents_links_inside_snapshot(self):
        logical_root = Path("/Users/matvey/.agents")
        snapshot = self.tmp / "snapshot"
        source = snapshot / "AGENTS.md"
        source.parent.mkdir(parents=True)
        source.write_text("[target](/Users/matvey/.agents/docs/target.md#inside)\n", encoding="utf-8")
        self.write("snapshot/docs/target.md", "# Inside\n")
        inspection = inspect_document(source, logical_path=logical_root / "AGENTS.md",
                                      logical_roots={logical_root: snapshot})
        self.assertEqual(inspection.findings, [])
        self.assertEqual(inspection.references[0].path, "/Users/matvey/.agents/AGENTS.md")

    def test_normalised_snapshot_path_and_allowed_targets(self):
        logical_root = Path("/canonical/agents")
        snapshot = self.tmp / "snapshot"
        self.write("snapshot/inside.md", "# Ok\n")
        secret = self.tmp / "secret.md"
        secret.write_bytes(b"\xff")
        permitted = self.write("permitted.md", "# Allowed\n")
        source = self.write("snapshot/docs/source.md", "[inside](../inside.md#ok)\n[secret](%s#hidden)\n[permitted](%s#allowed)\n" % (secret, permitted))
        inspection = inspect_document(source, logical_path=logical_root / "docs/source.md",
                                      logical_roots={logical_root: snapshot}, allowed_roots=[snapshot])
        self.assertEqual([(item.line, item.message) for item in inspection.findings],
                         [(2, "outside allowed roots"), (3, "outside allowed roots")])
        allowed_file = inspect_document(source, logical_path=logical_root / "docs/source.md",
                                        logical_roots={logical_root: snapshot}, allowed_files=[permitted])
        self.assertEqual([(item.line, item.message) for item in allowed_file.findings],
                         [(1, "outside allowed roots"), (2, "outside allowed roots")])

    def test_invalid_utf8_target_is_a_finding(self):
        target = self.tmp / "invalid.md"
        target.write_bytes(b"\xff")
        source = self.write("AGENTS.md", "[target](invalid.md#anchor)\n")
        finding = inspect_document(source).findings[0]
        self.assertEqual(finding.message.split(":", 1)[0], "unable to read local target")

    def test_target_filter_rejects_nested_auth_before_reading_it(self):
        self.write("guide.md", "# Good\n")
        auth = self.tmp / ".agents/auth.json"
        auth.parent.mkdir()
        auth.write_bytes(b"\xff")
        source = self.write("AGENTS.md", "[good](guide.md#good)\n[auth](.agents/auth.json#token)\n")
        inspection = inspect_document(source, target_filter=lambda path: path.name != "auth.json")
        self.assertEqual([(finding.line, finding.message) for finding in inspection.findings],
                         [(2, "target is outside configuration coverage")])

    def test_snapshot_absolute_file_aliases_map_sources_and_anchor_targets(self):
        logical_root = self.tmp / 'live'
        self.write('live/guide.md', '# Live\n')
        self.write('snapshot/guide.md', '# Snapshot\n')
        alias = self.tmp / 'snapshot/alias.md'
        alias.symlink_to(logical_root / 'guide.md')
        source = self.write('snapshot/README.md', '[guide](alias.md#snapshot)\n')
        options = {'logical_roots': {logical_root: self.tmp / 'snapshot'},
                   'allowed_roots': [self.tmp / 'snapshot']}
        self.assertEqual(inspect_document(source, logical_path=logical_root / 'README.md', **options).findings, [])
        self.assertEqual(inspect_document(alias, logical_path=logical_root / 'alias.md', **options).findings, [])

    def test_allowed_external_alias_source_and_cycles_retain_explicit_boundaries(self):
        permitted = self.write('external/guide.md', '# Allowed\n')
        self.write('snapshot/README.md', '[guide](alias.md#allowed)\n')
        alias = self.tmp / 'snapshot/alias.md'
        alias.symlink_to(permitted)
        source = self.tmp / 'snapshot/README.md'
        inspection = inspect_document(source, allowed_files=[permitted])
        self.assertEqual(inspection.findings, [])
        alias.unlink()
        alias.symlink_to('cycle.md')
        (alias.parent / 'cycle.md').symlink_to('alias.md')
        findings = inspect_document(source).findings
        self.assertEqual([finding.message for finding in findings], ['local target has a symbolic link cycle'])

    def test_snapshot_inside_logical_root_terminates_and_never_reads_live_alias_targets(self):
        live = self.tmp / 'live'
        selected = live / 'state/run/tree'
        self.write('live/guide.md', '# Live\n')
        self.write('live/state/run/tree/guide.md', '# Snapshot\n')
        source = self.write('live/state/run/tree/AGENTS.md',
                            '[relative](guide.md#snapshot)\n[absolute](%s#snapshot)\n[alias](alias.md#snapshot)\n'
                            % (live / 'guide.md'))
        (selected / 'alias.md').symlink_to(live / 'guide.md')
        code = '''import faulthandler,json,sys
from pathlib import Path
from helpers.documents import inspect_document
faulthandler.dump_traceback_later(1)
live,selected,source=map(Path,sys.argv[1:])
result=inspect_document(source,logical_path=live/'AGENTS.md',logical_roots={live:selected},allowed_roots=[selected])
faulthandler.cancel_dump_traceback_later()
print(json.dumps([item.message for item in result.findings]))
'''
        try:
            result = subprocess.run([sys.executable, '-c', code, str(live), str(selected), str(source)],
                                    cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=3)
        except subprocess.TimeoutExpired as error:
            self.fail('document resolver failed to terminate within 3 seconds: %s' % error.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '[]', result.stdout)

    def test_nested_logical_mappings_and_already_physical_paths_use_the_closest_root(self):
        live = self.tmp / 'live'
        selected = live / 'state/run/tree'
        nested = selected / 'nested-selection'
        self.write('live/package/guide.md', '# Live\n')
        ordinary = self.write('live/state/run/tree/package/guide.md', '# Outer snapshot\n')
        chosen = self.write('live/state/run/tree/nested-selection/guide.md', '# Nested snapshot\n')
        mappings = {live: selected, live / 'package': nested}
        for source, expected in ((live / 'package/guide.md', chosen), (chosen, chosen),
                                 (ordinary, ordinary)):
            with self.subTest(source=source):
                self.assertEqual(map_document_path(source, mappings).resolve(), expected.resolve())
        self.assertEqual(map_document_path(live / 'package/guide.md',
                                           {live: live, live / 'package': nested}).resolve(), chosen.resolve())


if __name__ == "__main__":
    unittest.main()
