import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from project_memory import bootstrap, cli
from project_memory.common import frontmatter, json_text, write_new


class InitAdoptionTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.repo / '.project-memory/config.json'

    def invoke(self, *options):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(['--json-errors', 'init', '--repo', str(self.repo), *options])
        return code, json.loads(stdout.getvalue() or stderr.getvalue())

    def test_rerun_reports_existing_layout_and_installs_missing_skill(self):
        code, first = self.invoke('--install', 'none', '--profile', 'overlay',
                                  '--docs-root', 'handbook', '--mirror-root', 'mirror',
                                  '--legacy-root', 'old-handbook')
        self.assertEqual(code, 0)
        self.assertEqual(first['layout_source'], 'new_config')
        self.assertIsNone(first['entry_doc'])

        config = json.loads(self.config.read_text(encoding='utf-8'))
        config['doc_roots'].append('platform-handbook')
        config['entry_doc'] = 'platform-handbook/STATUS.md'
        original_config = json_text(config)
        self.config.write_text(original_config, encoding='utf-8')
        entry = self.repo / config['entry_doc']
        entry.parent.mkdir()
        entry.write_text('# Team state\n', encoding='utf-8')

        code, report = self.invoke('--install', 'both')
        self.assertEqual(code, 0)
        self.assertEqual(report['layout_source'], 'existing_config')
        self.assertEqual(report['profile'], 'overlay')
        self.assertEqual(report['docs_root'], 'handbook')
        self.assertEqual(report['doc_roots'], ['handbook', 'platform-handbook'])
        self.assertEqual(report['mirror_roots'], ['mirror'])
        self.assertEqual(report['legacy_roots'], ['old-handbook'])
        self.assertEqual(report['entry_doc'], 'platform-handbook/STATUS.md')
        self.assertEqual(self.config.read_text(encoding='utf-8'), original_config)
        self.assertEqual(entry.read_text(encoding='utf-8'), '# Team state\n')
        for folder in ('.agents', '.claude'):
            self.assertTrue((self.repo / folder / 'skills/project-memory/SKILL.md').is_file())
        for path in ('docs', '.github', 'handbook/INDEX.md', 'handbook/CURRENT_STATE.md'):
            self.assertFalse((self.repo / path).exists(), path)

    def test_conflicting_options_fail_before_writing(self):
        code, _ = self.invoke('--install', 'none', '--profile', 'overlay', '--docs-root', 'handbook')
        self.assertEqual(code, 0)
        original = self.config.read_bytes()
        for flag, value in (('--docs-root', 'docs'), ('--profile', 'full'),
                            ('--entry-doc', 'handbook/STATUS.md'),
                            ('--mirror-root', 'mirror'), ('--legacy-root', 'archive')):
            with self.subTest(flag=flag):
                code, error = self.invoke('--install', 'both', flag, value)
                self.assertEqual(code, 1)
                self.assertEqual(error['code'], 'INIT_LAYOUT_CONFLICT')
                self.assertEqual(self.config.read_bytes(), original)
                self.assertFalse((self.repo / '.agents').exists())
                self.assertFalse((self.repo / 'docs').exists())

    def test_overlay_entry_is_a_draft_and_explicit_retries_preserve_or_restore_it(self):
        relative = 'handbook/team/STATUS.md'
        options = ('--install', 'none', '--profile', 'overlay', '--docs-root', 'handbook',
                   '--entry-doc', relative)
        code, report = self.invoke(*options)
        self.assertEqual(code, 0)
        self.assertEqual(report['entry_doc'], relative)
        self.assertIn(relative, report['created'])
        entry = self.repo / relative
        draft = entry.read_text(encoding='utf-8')
        metadata, _ = frontmatter(draft)
        self.assertEqual(metadata['status'], 'draft')
        self.assertNotIn('last_verified_at', metadata)
        self.assertFalse((self.repo / '.github').exists())
        original_config = self.config.read_bytes()

        edited = draft + '\n## Notes\n'
        entry.write_text(edited, encoding='utf-8')
        code, report = self.invoke(*options)
        self.assertEqual(code, 0)
        self.assertIn(relative, report['skipped_existing'])
        self.assertEqual(entry.read_text(encoding='utf-8'), edited)
        entry.unlink()
        code, report = self.invoke(*options)
        self.assertEqual(code, 0)
        self.assertIn(relative, report['created'])
        self.assertEqual(entry.read_text(encoding='utf-8'), draft)
        self.assertEqual(self.config.read_bytes(), original_config)

    def test_overlay_can_select_an_existing_entry_without_editing_it(self):
        relative = 'handbook/STATUS.md'
        entry = self.repo / relative
        entry.parent.mkdir()
        entry.write_bytes(b'# Team state\n\nPreserve these bytes.\n')
        code, report = self.invoke('--install', 'none', '--profile', 'overlay',
                                   '--docs-root', 'handbook', '--entry-doc', relative)
        self.assertEqual(code, 0)
        self.assertEqual(report['entry_doc'], relative)
        self.assertIn(relative, report['skipped_existing'])
        self.assertEqual(entry.read_bytes(), b'# Team state\n\nPreserve these bytes.\n')

    def test_invalid_overlay_entries_are_rejected_before_creating_config(self):
        (self.repo / 'handbook/a-dir.md').mkdir(parents=True)
        for relative in ('other/STATUS.md', 'handbook/status.rst', 'handbook/a-dir.md',
                         'handbook/decisions/README.md', 'handbook/mirror/status.md',
                         'handbook/../outside.md', 'handbook/file:stream.md'):
            with self.subTest(relative=relative):
                code, error = self.invoke('--install', 'none', '--profile', 'overlay',
                                          '--docs-root', 'handbook', '--mirror-root', 'handbook/mirror',
                                          '--entry-doc', relative)
                self.assertEqual(code, 1)
                self.assertIn('--entry-doc', error['message'])
                self.assertFalse(self.config.exists())
        code, error = self.invoke('--install', 'none', '--entry-doc', 'docs/STATE.md')
        self.assertEqual(code, 1)
        self.assertIn('--profile overlay', error['message'])
        self.assertFalse(self.config.exists())

    def test_legacy_config_keeps_unrecorded_profile_and_configured_entry(self):
        original = json_text({'canonical_root': 'doc/team', 'entry_doc': 'doc/team/STATUS.md'})
        self.config.parent.mkdir()
        self.config.write_text(original, encoding='utf-8')
        code, report = self.invoke('--install', 'none', '--profile', 'full')
        self.assertEqual(code, 0)
        self.assertNotIn('profile', report)
        self.assertEqual(report['entry_doc'], 'doc/team/STATUS.md')
        self.assertEqual(report['doc_roots'], ['doc/team'])
        self.assertEqual(self.config.read_text(encoding='utf-8'), original)
        self.assertFalse((self.repo / 'doc').exists())
        self.assertFalse((self.repo / '.github').exists())

    def test_invalid_doc_roots_return_a_cli_error_before_writes(self):
        self.config.parent.mkdir()
        for roots in ([], None, {}):
            with self.subTest(roots=roots):
                self.config.write_text(json_text({'doc_roots': roots}), encoding='utf-8')
                code, response = self.invoke('--install', 'both')
                self.assertEqual(code, 1)
                self.assertIn('doc_roots', response['message'])
                self.assertFalse((self.repo / '.project-memory/tooling').exists())
                self.assertFalse((self.repo / '.agents').exists())

    def test_losing_config_creation_uses_the_other_init_layout(self):
        other_config = json_text({'doc_roots': ['handbook'], 'init_profile': 'overlay'})

        def create_competing_config(path, content):
            if path.resolve() == self.config.resolve():
                self.assertTrue(write_new(path, other_config))
                return False
            return write_new(path, content)

        with patch.object(bootstrap, 'write_new', side_effect=create_competing_config):
            code, report = self.invoke('--install', 'none')

        self.assertEqual(code, 0)
        self.assertEqual(report['layout_source'], 'existing_config')
        self.assertEqual(report['doc_roots'], ['handbook'])
        self.assertFalse((self.repo / 'docs').exists())
        self.assertFalse((self.repo / '.github').exists())
