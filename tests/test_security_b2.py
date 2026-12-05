"""B2: a valid verification signature must not wrap a forged execution receipt.

Content integrity (``receipt_integrity_valid``) only proves a receipt is
internally consistent with its snapshot, log and commit.  It does not prove the
execution happened under a protected launcher.  These tests pin the new gate:

* a handwritten receipt, even with a valid verification signature, is rejected;
* a receipt that merely claims ``execution_provenance.trusted=true`` is rejected;
* a signed execution attestation (or a signed human exception) is required;
* swapping the receipt, editing provenance, changing the commit or recomputing
  the receipt hash all fail.

The tests use a test-time RSA key and patch ``authority.load_anchor`` so the
cryptographic path is exercised without production keys.  Production code is
not relaxed; without a protected anchor every execution record stays untrusted.
"""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from openssl_support import require_openssl
from project_memory import authority, execution, trusted_exec
from project_memory.cli import main as cli_main
from project_memory.common import PMError, git_sha
from project_memory.coordination import (_verification_current, _verification_ok,
                                         add_confirmed_goal_evidence, add_goal_evidence,
                                         create_goal, evaluate_goal, finish_run,
                                         load_goal, start_run, verify_run, write_approval_request)
from project_memory.execution import run_command, verify_receipt
from project_memory.knowledge import create_document
from project_memory.execution_attestation import (execution_attestation_attach,
                                                  execution_attestation_request)
from project_memory.verification_bundle import verification_export, verification_import
from project_memory.verification_result import verification_export_result, verification_import_result
from project_memory.verification_signing import verification_signing_attach, verification_signing_request

CRITERION = '模块通过测试'
REAL_LOAD_ANCHOR = authority.load_anchor


class B2ExecutionProvenanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.openssl = require_openssl('B2 签名测试需要测试期签名者')
        cls.keydir = tempfile.TemporaryDirectory()
        work = Path(cls.keydir.name)
        cls.key = work / 'test-key.pem'
        public = work / 'test-key.pub.pem'
        subprocess.run([cls.openssl, 'genpkey', '-algorithm', 'RSA',
                        '-pkeyopt', 'rsa_keygen_bits:2048', '-out', str(cls.key)],
                       check=True, capture_output=True)
        subprocess.run([cls.openssl, 'pkey', '-in', str(cls.key), '-pubout',
                        '-out', str(public)], check=True, capture_output=True)
        cls.anchor = {
            'schema_version': '1.0', 'kind': 'project_memory_trust_anchor',
            'anchor_id': 'b2-test-anchor', 'issuer': 'b2-test-reviewer@example.invalid',
            'algorithm': 'rsa-sha256',
            'public_key_pem': public.read_text(encoding='utf-8'),
        }

    @classmethod
    def tearDownClass(cls):
        cls.keydir.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp._ignore_cleanup_errors = True
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.email', 'b2@example.invalid')
        self.git('config', 'user.name', 'B2')
        (self.repo / 'README.md').write_text('hello\n', encoding='utf-8')
        (self.repo / 'tests').mkdir()
        (self.repo / 'tests/test_auth.py').write_text(
            'def test_ok():\n    assert True\n', encoding='utf-8')
        self.git('add', 'README.md', 'tests/test_auth.py')
        self.git('commit', '-qm', 'base')
        self.base = git_sha(self.repo)
        patcher = mock.patch('project_memory.authority.load_anchor',
                             return_value=(dict(self.anchor), 'ok'))
        patcher.start()
        self.addCleanup(patcher.stop)

    # ------------------------------------------------------------ fixtures

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True,
                              capture_output=True, text=True, encoding='utf-8')

    def sign(self, record, payload_builder, name):
        payload = payload_builder(record)
        work = Path(self.tmp.name)
        payload_file = work / f'{name}.payload'
        signature_file = work / f'{name}.sig'
        payload_file.write_bytes(payload)
        subprocess.run([self.openssl, 'dgst', '-sha256', '-sign', str(self.key),
                        '-out', str(signature_file), str(payload_file)],
                       check=True, capture_output=True)
        record['authority'] = {
            'status': 'trusted', 'anchor_id': self.anchor['anchor_id'],
            'issuer': self.anchor['issuer'], 'algorithm': 'rsa-sha256',
            'signed_payload_sha256': hashlib.sha256(payload).hexdigest(),
            'signature_b64': base64.b64encode(signature_file.read_bytes()).decode('ascii'),
        }
        return record

    def make_receipt(self):
        return run_command(
            self.repo, [sys.executable, '-c',
                        "import sys; print('1 passed'); sys.exit(0)"],
            self.base, executed_by='test-harness')

    def make_isolated_receipt(self):
        def isolated_fixture(repo, tree, receipt_id, command, **options):
            local = {'ok': True, 'mode': trusted_exec.MODE, 'receipt_id': receipt_id,
                     'snapshot': '/snapshot', 'uid': 0, 'pid': 1, 'pid_ns_levels': 1,
                     'env_count': 5, 'command_sha256': hashlib.sha256(command.encode()).hexdigest()}
            path = repo / '.project-memory/attest' / receipt_id / 'attest.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(local), encoding='utf-8')
            return {'stdout': 'isolated fixture', 'stderr': '', 'exit_code': 0,
                    'attestation': local, 'attestation_path': path.relative_to(repo).as_posix(),
                    'distro': 'Fixture'}

        with (mock.patch.object(trusted_exec, 'wsl_available', return_value=(True, 'test fixture')),
              mock.patch.object(trusted_exec, 'run_trusted', side_effect=isolated_fixture)):
            return run_command(self.repo, 'fixture command', self.base, mode='trusted', trusted_backend='wsl')

    def test_detached_isolation_signature_keeps_pending_verification_current(self):
        out = self.make_isolated_receipt()
        draft = self.prepare_verification(out)
        receipt_path = self.repo / out['path']
        old_bytes = receipt_path.read_bytes()
        work = Path(self.tmp.name)
        request = work / 'request.json'
        signature = work / 'request.sig'
        public = work / 'anchor.json'
        public.write_text(json.dumps(self.anchor), encoding='utf-8')
        receipt_id = out['receipt']['receipt_id']
        self.assertTrue(execution_attestation_request(self.repo, receipt_id, request)['created'])
        self.assertFalse(execution_attestation_request(self.repo, receipt_id, request)['created'])
        subprocess.run([self.openssl, 'dgst', '-sha256', '-sign', str(self.key),
                        '-out', str(signature), str(request)], check=True, capture_output=True)
        with mock.patch.object(authority, 'load_anchor', return_value=(None, 'no protected anchor')):
            saved = execution_attestation_attach(self.repo, request, signature, public)
            self.assertTrue(saved['signature_valid'])
            self.assertFalse(saved['authority']['trusted'])
            self.assertFalse(execution.verify_execution_provenance(
                self.repo, out['receipt'], self.base)['authenticated'])
        self.assertFalse(execution_attestation_attach(self.repo, request, signature, public)['created'])
        self.assertEqual(old_bytes, receipt_path.read_bytes())
        review = self.signed_verified(draft)
        result = add_goal_evidence(self.repo, 'G-1', 'C1', 'verification', review['verification_id'])
        self.assertEqual(result['criterion'], 'C1')
        self.assertTrue(evaluate_goal(self.repo, 'G-1')['satisfied'])
        receipt_path.write_text(json.dumps({**out['receipt'], 'executed_by': 'swapped'}), encoding='utf-8')
        with self.assertRaisesRegex(PMError, '执行收据校验失败'):
            execution_attestation_attach(self.repo, request, signature, public)
        self.assertFalse(evaluate_goal(self.repo, 'G-1')['satisfied'])

    def test_separate_anchors_enforce_roles_before_accepting_goal_evidence(self):
        def identity(name):
            key, pem = self.repo / f'{name}.key', self.repo / f'{name}.pem'
            subprocess.run([self.openssl, 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                            '-out', str(key)], check=True, capture_output=True)
            subprocess.run([self.openssl, 'pkey', '-in', str(key), '-pubout', '-out', str(pem)],
                           check=True, capture_output=True)
            anchor = {**self.anchor, 'anchor_id': name, 'issuer': f'{name}@example.invalid',
                      'public_key_pem': pem.read_text(encoding='utf-8')}
            return key, anchor

        def sign_bytes(key, request, signature):
            subprocess.run([self.openssl, 'dgst', '-sha256', '-sign', str(key),
                            '-out', str(signature), str(request)], check=True, capture_output=True)

        execution_key, execution_anchor = identity('execution-signer')
        approval_key, approval_anchor = identity('approval-signer')
        out = self.make_isolated_receipt()
        draft = self.prepare_verification(out)
        verification_id = draft['verification_id']
        draft_path = self.repo / '.project-memory/verifications/325' / f'{verification_id}.json'
        draft_bytes = draft_path.read_bytes()
        receipt_id = out['receipt']['receipt_id']
        attachment = execution.signed_attestation_path(self.repo, receipt_id)
        request, signature, document = (self.repo / name for name in ('request.json', 'signature.bin', 'anchor.json'))
        env = {authority.CI_CONTEXT_ENV: 'true', authority.ANCHOR_ENV: '', authority.EXECUTION_ANCHOR_ENV: '',
               authority.APPROVAL_ANCHOR_ENV: '', authority.TRUST_ANCHOR_JSON_ENV: json.dumps(self.anchor),
               authority.EXECUTION_ANCHOR_JSON_ENV: json.dumps(execution_anchor),
               authority.APPROVAL_ANCHOR_JSON_ENV: json.dumps(approval_anchor)}
        with mock.patch.dict(os.environ, env), mock.patch.object(authority, 'load_anchor', REAL_LOAD_ANCHOR):
            execution_attestation_request(self.repo, receipt_id, request)
            sign_bytes(self.key, request, signature)
            document.write_text(json.dumps(self.anchor), encoding='utf-8')
            with self.assertRaises(PMError) as refused:
                execution_attestation_attach(self.repo, request, signature, document)
            self.assertEqual(refused.exception.code, 'EXECUTION_ATTESTATION_UNTRUSTED')
            self.assertFalse(attachment.exists())

            sign_bytes(execution_key, request, signature)
            document.write_text(json.dumps(execution_anchor), encoding='utf-8')
            attached = execution_attestation_attach(self.repo, request, signature, document)
            self.assertEqual(attached['authority']['anchor_id'], execution_anchor['anchor_id'])
            self.assertTrue(attached['authority']['trusted'])

            coverage = self.repo / 'coverage.json'
            verification_signing_request(self.repo, '325', verification_id, ['C1'], coverage)
            sign_bytes(execution_key, coverage, signature)
            with self.assertRaisesRegex(PMError, '签名未通过'):
                verification_signing_attach(self.repo, '325', verification_id, coverage, signature)
            self.assertEqual(draft_path.read_bytes(), draft_bytes)
            sign_bytes(self.key, coverage, signature)
            reviewed = verification_signing_attach(self.repo, '325', verification_id, coverage, signature)
            self.assertEqual(reviewed['authority']['anchor_id'], self.anchor['anchor_id'])
            self.assertEqual(add_confirmed_goal_evidence(self.repo, 'G-1', verification_id)['added_criteria'], ['C1'])
            self.assertTrue(evaluate_goal(self.repo, 'G-1')['satisfied'])
            self.assertNotIn(authority.EXECUTION_ANCHOR_JSON_ENV, execution._local_env(self.repo, None))

            with mock.patch.dict(os.environ, {authority.EXECUTION_ANCHOR_JSON_ENV: ''}):
                self.assertIsNone(authority.load_execution_anchor(self.repo)[0])
                self.assertFalse(evaluate_goal(self.repo, 'G-1')['satisfied'])
            duplicate = {**self.anchor, 'anchor_id': 'unrelated-label'}
            with mock.patch.dict(os.environ, {authority.EXECUTION_ANCHOR_JSON_ENV: json.dumps(duplicate)}):
                anchor, reason = authority.load_execution_anchor(self.repo)
                self.assertIsNone(anchor)
                self.assertIn('同一公钥', reason)

            _, exception = self.attach_signed_exception(self.make_receipt())
            self.assertFalse(authority.verify_execution_exception_authority(self.repo, exception)['trusted'])
            exception.pop('authority')
            document.write_bytes(authority.execution_record_payload(exception))
            sign_bytes(approval_key, document, signature)
            exception['authority'] = {'anchor_id': approval_anchor['anchor_id'], 'issuer': approval_anchor['issuer'],
                                      'algorithm': 'rsa-sha256', 'signature_b64': base64.b64encode(
                                          signature.read_bytes()).decode('ascii'),
                                      'signed_payload_sha256': authority.execution_record_digest(exception)}
            self.assertIn('issued_by', authority.verify_execution_exception_authority(self.repo, exception)['reason'])
            exception['issued_by'] = approval_anchor['issuer']
            document.write_bytes(authority.execution_record_payload(exception))
            sign_bytes(approval_key, document, signature)
            exception['authority'].update(signature_b64=base64.b64encode(signature.read_bytes()).decode('ascii'),
                                          signed_payload_sha256=authority.execution_record_digest(exception))
            self.assertTrue(authority.verify_execution_exception_authority(self.repo, exception)['trusted'])

    def test_unisolated_receipt_cannot_request_an_isolation_signature(self):
        out = self.make_receipt()
        output = Path(self.tmp.name) / 'request.json'
        with self.assertRaisesRegex(PMError, 'test-run --trusted'):
            execution_attestation_request(self.repo, out['receipt']['receipt_id'], output)
        self.assertFalse(output.exists())

    def test_coverage_signing_rechecks_each_receipt_and_preserves_draft_on_rejection(self):
        primary, _ = self.attach_signed_attestation(self.make_receipt(), 'ATT-primary')
        secondary, _ = self.attach_signed_attestation(self.make_receipt(), 'ATT-secondary')
        second_criterion = '另一个模块通过测试'
        create_goal(self.repo, 'G-1', 'Coverage', 'background', 'outcome',
                    'owner', [CRITERION, second_criterion])
        start_run(self.repo, 'G-1', '325', 'run-target', 'dev-agent', 'qodercn', 'auto', base_sha=self.base)
        finish_run(self.repo, '325', 'run-target', ['implemented'], ['verify'], head_sha=self.base)
        start_run(self.repo, 'G-1', '325', 'run-verifier', 'verifier-agent', 'qodercn',
                  'verifier-model', base_sha=self.base, role='verifier')
        first = self.mapping(primary)['criteria'][0]
        second = self.mapping(secondary, criterion='C2')['criteria'][0]
        second.update(evidence_id='EV-2', criterion_description=second_criterion)
        result = verify_run(self.repo, 'run-target', 'run-verifier', 'acceptance', 'pass', 'locally_observed',
                            test_receipt=primary['path'], criterion_evidence={'criteria': [first, second]})
        verification = result['verification']
        draft = self.repo / result['path']
        initial = draft.read_bytes()
        work = Path(self.tmp.name)
        request = work / 'coverage.request.json'
        signature = work / 'coverage.sig'
        identity = (self.repo, '325', verification['verification_id'])
        with self.assertRaisesRegex(PMError, '--confirm'):
            verification_signing_request(*identity, ['C1', 'C1'], request)
        self.assertFalse(request.exists())
        self.assertTrue(verification_signing_request(*identity, ['C2', 'C1'], request)['created'])
        self.assertFalse(verification_signing_request(*identity, ['C1', 'C2'], request)['created'])
        self.assertEqual(draft.read_bytes(), initial)

        signature.write_bytes(b'invalid signature')
        with self.assertRaisesRegex(PMError, '签名未通过'):
            verification_signing_attach(*identity, request, signature)
        subprocess.run([self.openssl, 'dgst', '-sha256', '-sign', str(self.key),
                        '-out', str(signature), str(request)], check=True, capture_output=True)
        with mock.patch.object(authority, 'load_anchor', return_value=(None, 'no protected anchor')):
            with self.assertRaisesRegex(PMError, '受保护的验证信任锚'):
                verification_signing_attach(*identity, request, signature)
        goal = self.repo / '.project-memory/goals/G-1.json'
        original_goal = goal.read_bytes()
        updated = json.loads(original_goal)
        updated['success_criteria'][1]['statement'] = '标准已变化'
        goal.write_text(json.dumps(updated), encoding='utf-8')
        with self.assertRaisesRegex(PMError, '材料未就绪'):
            verification_signing_attach(*identity, request, signature)
        self.assertEqual(draft.read_bytes(), initial)
        goal.write_bytes(original_goal)

        self.assertTrue(verification_signing_attach(*identity, request, signature)['changed'])
        self.assertFalse(verification_signing_attach(*identity, request, signature)['changed'])
        for criterion in ('C1', 'C2'):
            add_goal_evidence(self.repo, 'G-1', criterion, 'verification', verification['verification_id'])
        self.assertTrue(evaluate_goal(self.repo, 'G-1')['satisfied'])
        (self.repo / secondary['log']).write_text('changed', encoding='utf-8')
        self.assertFalse(evaluate_goal(self.repo, 'G-1')['satisfied'])
        ref = {'kind': 'verification', 'ref': verification['verification_id']}
        self.assertTrue(_verification_ok(self.repo, ref, 'G-1', 'C1')[0])
        self.assertFalse(_verification_ok(self.repo, ref, 'G-1', 'C2')[0])

    def test_return_signed_review_then_attach_all_confirmed_evidence(self):
        second_criterion = '后续验证通过'
        previous_head = self.base
        create_document(self.repo, 'DOC-COVERAGE', 'Coverage', 'canonical', 'draft', 'maintainer',
                        'docs/coverage.md')
        create_goal(self.repo, 'G-1', 'Coverage', 'background', 'outcome', 'owner', [CRITERION, second_criterion])
        self.git('add', '.project-memory/goals/G-1.json', 'docs/coverage.md')
        self.git('commit', '-qm', 'Track the Goal definition')
        self.base = git_sha(self.repo)
        primary, _ = self.attach_signed_attestation(self.make_receipt(), 'ATT-return')
        secondary, _ = self.attach_signed_exception(self.make_receipt(), criterion='C2', name='EXC-return')
        start_run(self.repo, 'G-1', '325', 'run-target', 'dev-agent', 'qodercn', 'auto', base_sha=previous_head)
        finish_run(self.repo, '325', 'run-target', ['implemented'], [])
        start_run(self.repo, 'G-1', '325', 'run-verifier', 'verifier-agent', 'qodercn',
                  'verifier-model', role='verifier')
        first, = self.mapping(primary)['criteria']
        second, = self.mapping(secondary, criterion='C2')['criteria']
        second.update(evidence_id='EV-2', criterion_description=second_criterion)
        draft = verify_run(self.repo, 'run-target', 'run-verifier', 'return flow', 'pass', 'locally_observed',
                           test_receipt=primary['path'], criterion_evidence={'criteria': [first, second]})
        verification_id = draft['verification']['verification_id']
        original = self.repo / draft['path']
        original_content = original.read_bytes()
        sources = [self.repo / primary['receipt']['execution_attestation_path'],
                   self.repo / secondary['receipt']['execution_exception_path']]

        outbound = self.repo / 'outbound'
        verification_export(self.repo, '325', verification_id, outbound)
        receiver = Path(self.tmp.name).parent / (Path(self.tmp.name).name + '-reviewer')
        self.addCleanup(lambda: shutil.rmtree(receiver, ignore_errors=True))
        # Git's local clone helper cannot create its Cygwin named object inside
        # the restricted Windows test runner. Copying the repository preserves
        # the independent checkout and commit identity needed by this flow.
        shutil.copytree(self.repo, receiver, ignore=shutil.ignore_patterns('outbound', 'reviewer'))
        subprocess.run(['git', '-C', str(receiver), 'reset', '--quiet', '--hard', 'HEAD'],
                       check=True, capture_output=True)
        verification_import(receiver, outbound)
        for source in sources:
            source.unlink()

        request = self.repo / 'coverage-return.json'
        signature = self.repo / 'coverage-return.sig'
        verification_signing_request(receiver, '325', verification_id, ['C1', 'C2'], request)
        subprocess.run([self.openssl, 'dgst', '-sha256', '-sign', str(self.key),
                        '-out', str(signature), str(request)], check=True, capture_output=True)
        verification_signing_attach(receiver, '325', verification_id, request, signature)
        returned = self.repo / 'returned.json'
        self.assertTrue(verification_export_result(receiver, '325', verification_id, returned)['created'])
        self.assertFalse(verification_export_result(receiver, '325', verification_id, returned)['created'])
        package = json.loads(returned.read_bytes())
        self.assertEqual(set(package), {'schema_version', 'kind', 'repo_id', 'verification', 'execution_sources'})
        self.assertEqual(len(package['execution_sources']), 2)

        with mock.patch.object(authority, 'load_anchor', return_value=(None, 'missing local anchor')):
            with self.assertRaisesRegex(PMError, '签名未通过'):
                verification_import_result(self.repo, returned)
        tampered = self.repo / 'tampered.json'
        relative = sources[1].relative_to(self.repo).as_posix()
        changed = json.loads(base64.b64decode(package['execution_sources'][relative]))
        changed['scope'] = '改写签名内容'
        package['execution_sources'][relative] = base64.b64encode(json.dumps(changed).encode()).decode()
        tampered.write_text(json.dumps(package))
        with self.assertRaisesRegex(PMError, '材料未就绪'):
            verification_import_result(self.repo, tampered)
        self.assertEqual(original.read_bytes(), original_content)
        self.assertFalse(any(path.exists() for path in sources))

        result = verification_import_result(self.repo, returned)
        self.assertTrue(result['changed'])
        self.assertEqual(result['confirmed_criteria'], ['C1', 'C2'])
        self.assertEqual(len(result['created_sources']), 2)
        repeat = verification_import_result(self.repo, returned)
        self.assertFalse(repeat['changed'])
        self.assertEqual(repeat['created_sources'], [])
        self.assertFalse(evaluate_goal(self.repo, 'G-1')['satisfied'])

        output = self.repo / 'completion.json'
        finish = ['finish', '--repo', str(self.repo), '--task', '325',
                  '--verification', verification_id, '--docs-impact', 'updated',
                  '--output', str(output), '--require-ready']

        def completion(*args, status):
            self.assertEqual(cli_main([*finish, *args]), status)
            report = json.loads(output.read_bytes())
            self.assertFalse(report['close_issue_automatically'])
            return report

        self.assertEqual(completion('--scope', 'local', status=2)['blockers'], ['goal_criteria'])
        goal_path = self.repo / '.project-memory/goals/G-1.json'
        goal_before = goal_path.read_bytes()
        valid_proof = sources[1].read_bytes()
        sources[1].write_text('{}')
        with self.assertRaisesRegex(PMError, 'C2'):
            add_confirmed_goal_evidence(self.repo, 'G-1', verification_id)
        self.assertEqual(goal_path.read_bytes(), goal_before)
        sources[1].write_bytes(valid_proof)
        added = add_confirmed_goal_evidence(self.repo, 'G-1', verification_id)
        self.assertEqual(added['added_criteria'], ['C1', 'C2'])
        self.assertEqual(added['goal_status'], 'proposed')
        after = goal_path.read_bytes()
        self.assertEqual(add_confirmed_goal_evidence(self.repo, 'G-1', verification_id)['added_criteria'], [])
        self.assertEqual(goal_path.read_bytes(), after)
        self.assertTrue(evaluate_goal(self.repo, 'G-1')['satisfied'])
        signed = original.read_bytes()
        completed = completion('--scope', 'local', status=0)
        self.assertEqual(completed['recommendation'], 'ready_for_local_review')
        self.assertEqual(completed['verification']['confirmed_criteria'], ['C1', 'C2'])
        self.assertEqual(goal_path.read_bytes(), after)
        self.assertEqual(original.read_bytes(), signed)
        with mock.patch.object(authority, 'load_anchor', return_value=(None, 'missing local anchor')):
            blocked = completion('--scope', 'local', status=2)
        self.assertIn('independent_verification', blocked['blockers'])
        self.assertEqual(blocked['verification']['authority_status'], 'unconfigured')

        # The PR and check-run lookups are mocked at the transport boundary.
        # The approval, test sources, verification and goal are checked from disk.
        approval_path = self.repo / 'commit-approval.json'
        approval = write_approval_request(self.repo, self.base, self.anchor['issuer'], output=approval_path)
        approval_path.write_text(json.dumps(self.sign(approval['request'], authority.signed_record_payload,
                                                       'approve-completion')), encoding='utf-8')
        pr = {'number': 7, 'merged_at': '2026-11-01T00:00:00Z', 'head': {'sha': self.base},
              'base': {'repo': {'full_name': 'org/repo'}}}
        checks = {'check_runs': [{'status': 'completed', 'conclusion': 'success'}], 'total_count': 1}
        pr_files = [{'filename': 'docs/coverage.md'}]
        pr_args = ('--slug', 'org/repo', '--pr', '7', '--approval-record', str(approval_path))
        with (mock.patch('project_memory.completion.repo_identity', return_value={'remote': 'github.com/org/repo'}),
              mock.patch('project_memory.gh.GitHubReader.get',
                         side_effect=[pr, pr_files, pr, checks, pr, pr_files, pr, checks,
                                      pr, pr_files, {**pr, 'head': {'sha': previous_head}}, checks]),
              mock.patch.dict(os.environ, {'GITHUB_TOKEN': 'synthetic-test-token'})):
            self.assertEqual(completion(*pr_args, status=0)['recommendation'], 'ready_for_human_verification')
            approval_path.write_text('{}', encoding='utf-8')
            self.assertEqual(completion(*pr_args, status=2)['blockers'], ['review_attestation'])
            self.assertIn('ci_evidence', completion(*pr_args, status=2)['blockers'])

        legacy = json.loads(original.read_bytes())
        legacy_tests = legacy['checks']['tests']
        legacy_tests['tracked_change_scope'] = 'exclude_verification_audit'
        del legacy_tests['tracked_goal_definition_sha256']
        self.assertTrue(_verification_current(self.repo, legacy))
        edited = json.loads(after)
        edited['constraints'] = ['新增限制条件']
        goal_path.write_text(json.dumps(edited), encoding='utf-8')
        self.assertFalse(evaluate_goal(self.repo, 'G-1')['satisfied'])
        self.assertFalse(_verification_current(self.repo, legacy))
        self.assertIn('independent_verification', completion('--scope', 'local', status=2)['blockers'])

    def _rewrite_receipt(self, out):
        path = self.repo / out['path']
        out['receipt']['content_sha256'] = execution._canonical_receipt_digest(out['receipt'])
        path.write_text(json.dumps(out['receipt'], ensure_ascii=False, indent=2),
                        encoding='utf-8')

    def attach_signed_attestation(self, out, name='ATT-1'):
        ref = f'.project-memory/attestations/{name}.json'
        out['receipt']['execution_attestation_path'] = ref
        self._rewrite_receipt(out)
        receipt = out['receipt']
        record = {
            'schema_version': '1.0', 'kind': 'execution_attestation',
            'attestation_id': name,
            'receipt_id': receipt['receipt_id'],
            'receipt_sha256': receipt['content_sha256'],
            'commit_sha': receipt['commit_sha'],
            'tree_sha': receipt['tree_sha'],
            'snapshot_id': receipt['snapshot_id'],
            'snapshot_sha256': receipt['snapshot_sha256'],
            'command_sha256': hashlib.sha256(receipt['command'].encode('utf-8')).hexdigest(),
            'launcher': 'project_memory.trusted_exec',
            'launcher_mode': trusted_exec.MODE,
            'isolation': {'mode': trusted_exec.MODE, 'uid': 0, 'pid_ns_levels': 1,
                          'env_count': 5, 'network': 'isolated'},
            'created_at': '2026-01-01T00:00:00Z',
        }
        self.sign(record, authority.execution_record_payload, name)
        path = self.repo / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        return out, record

    def attach_signed_exception(self, out, *, criterion='C1', goal='G-1',
                                signed=True, name='EXC-1'):
        ref = f'.project-memory/exceptions/{name}.json'
        out['receipt']['execution_exception_path'] = ref
        self._rewrite_receipt(out)
        receipt = out['receipt']
        record = {
            'schema_version': '1.0', 'kind': 'execution_exception',
            'exception_id': name, 'goal_id': goal, 'criterion_ids': [criterion],
            'receipt_id': receipt['receipt_id'],
            'receipt_sha256': receipt['content_sha256'],
            'commit_sha': receipt['commit_sha'],
            'reason': '该本地执行无法 attestation，由人类为本次试点承担来源责任',
            'scope': 'one-off B2 fixture execution',
            'issued_by': 'human@example.invalid',
            'created_at': '2026-01-01T00:00:00Z',
        }
        if signed:
            self.sign(record, authority.execution_record_payload, name)
        else:
            record['authority'] = authority.untrusted_envelope('agent wrote this exception')
        path = self.repo / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        return out, record

    def mapping(self, out, goal='G-1', task='325', criterion='C1'):
        receipt = out['receipt']
        return {'criteria': [{
            'criterion_id': criterion, 'goal_id': goal, 'task_id': task,
            'criterion_description': CRITERION, 'target_repository': str(self.repo),
            'target_commit_sha': self.base, 'evidence_id': 'EV-1',
            'evidence_source': 'test', 'evidence_command': receipt['command'],
            'evidence_log': out['log'], 'evidence_exit_code': receipt['exit_code'],
            'evidence_receipt': out['path'], 'execution_status': 'passed',
            'coverage_claim': '覆盖对应标准', 'coverage_review_status': 'confirmed',
            'independent_verifier': 'verifier-agent', 'verification_result': 'pass'}]}

    def prepare_verification(self, out, goal='G-1', task='325', criterion='C1'):
        create_goal(self.repo, goal, goal + ' title', 'background', 'outcome',
                    'owner', [CRITERION])
        start_run(self.repo, goal, task, 'run-target', 'dev-agent', 'qodercn',
                  'auto', base_sha=self.base, role='executor')
        finish_run(self.repo, task, 'run-target', ['implemented'], ['verify'],
                   head_sha=self.base,
                   tests=[{'command': out['receipt']['command'],
                           'exit_code': 0, 'log': out['log']}])
        start_run(self.repo, goal, task, 'run-verifier', 'verifier-agent',
                  'qodercn', 'verifier-model', base_sha=self.base, role='verifier')
        result = verify_run(self.repo, 'run-target', 'run-verifier', 'acceptance',
                            'pass', 'locally_observed', test_receipt=out['path'],
                            criterion_evidence=self.mapping(
                                out, goal=goal, task=task, criterion=criterion))
        self.assertIsNotNone(result['verification'])
        return result['verification']

    def signed_verified(self, record, *, goal_sha=None):
        record = json.loads(json.dumps(record))
        record['status'] = 'VERIFIED'
        record['verified'] = True
        record['mapping_status'] = 'complete'
        for entry in record.get('criterion_evidence', []):
            entry['evidence_matched'] = True
        if goal_sha is not None:
            record['goal_criteria_sha256'] = goal_sha
        record.pop('authority', None)
        self.sign(record, authority.verification_payload, record['verification_id'])
        path = self.repo / '.project-memory/verifications' / str(record['task']) \
            / f"{record['verification_id']}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
        return record

    def assert_rejected(self, record, trust='untrusted'):
        evidence = {'kind': 'verification', 'ref': record['verification_id']}
        ok, reason, actual = _verification_ok(self.repo, evidence, record['goal_id'], 'C1')
        self.assertFalse(ok, reason)
        self.assertEqual(actual, trust, reason)
        with self.assertRaises(PMError):
            add_goal_evidence(self.repo, record['goal_id'], 'C1', 'verification',
                              record['verification_id'])
        self.assertFalse(evaluate_goal(self.repo, record['goal_id'])['satisfied'])
        return reason

    # ------------------------------------------------------------ AC-1 / AC-4

    def test_handwritten_untrusted_receipt_with_valid_signature_is_rejected(self):
        out = self.make_receipt()
        record = self.signed_verified(self.prepare_verification(out))
        self.assertFalse(out['receipt']['execution_provenance']['trusted'])
        reason = self.assert_rejected(record)
        self.assertIn('执行来源不可信', reason)
        self.assertIn('人类例外缺失', reason)

    def test_local_untrusted_receipt_is_rejected_by_default(self):
        out = self.make_receipt()
        self.assertEqual(out['receipt']['trust'], 'local_untrusted')
        checked = verify_receipt(self.repo, out['path'])
        self.assertTrue(checked['valid'])
        self.assertEqual(checked['provenance']['kind'], 'local_untrusted')
        self.assertFalse(checked['provenance']['trusted'])
        reason = self.assert_rejected(
            self.signed_verified(self.prepare_verification(out)))
        self.assertIn('人类例外缺失', reason)

    # ------------------------------------------------------------ AC-2

    def test_claimed_trusted_boolean_without_attestation_is_rejected(self):
        out = self.make_receipt()
        out['receipt']['execution_provenance'] = {
            'kind': 'local_untrusted', 'trusted': True,
            'reason': 'agent wrote trusted=true by hand',
        }
        self._rewrite_receipt(out)
        checked = verify_receipt(self.repo, out['path'])
        self.assertTrue(checked['valid'], checked['problems'])
        # The parser does not believe the boolean, but the test still matters:
        # the forged field must not be what the gate consults.
        self.assertFalse(checked['provenance']['trusted'])
        reason = self.assert_rejected(
            self.signed_verified(self.prepare_verification(out)))
        self.assertIn('人类例外缺失', reason)

    def test_self_written_launcher_attestation_is_not_execution_proof(self):
        out = self.make_receipt()
        receipt = out['receipt']
        attest_ref = f'.project-memory/attest/{receipt["receipt_id"]}/attest.json'
        receipt['isolation'] = {'mode': trusted_exec.MODE,
                                'snapshot_wsl': '/tmp/snapshot'}
        receipt['execution_provenance'] = {
            'kind': 'trusted_launcher', 'launcher': 'project_memory.trusted_exec',
            'attested': True, 'trusted': True,
        }
        receipt['attestation_path'] = attest_ref
        self._rewrite_receipt(out)
        launcher_attestation = {
            'ok': True, 'mode': trusted_exec.MODE,
            'receipt_id': receipt['receipt_id'], 'snapshot': '/tmp/snapshot',
            'command_sha256': hashlib.sha256(
                receipt['command'].encode('utf-8')).hexdigest(),
        }
        path = self.repo / attest_ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(launcher_attestation), encoding='utf-8')
        checked = verify_receipt(self.repo, out['path'])
        self.assertTrue(checked['valid'], checked['problems'])
        self.assertEqual(checked['provenance']['kind'], 'trusted_launcher_attested')
        self.assertFalse(checked['provenance']['trusted'])
        reason = self.assert_rejected(
            self.signed_verified(self.prepare_verification(out)))
        self.assertIn('人类例外缺失', reason)

    # ------------------------------------------------------------ AC-3

    def test_signed_attestation_is_accepted_and_goal_evidence_succeeds(self):
        out, _ = self.attach_signed_attestation(self.make_receipt())
        record = self.signed_verified(self.prepare_verification(out))
        evidence = {'kind': 'verification', 'ref': record['verification_id']}
        ok, reason, trust = _verification_ok(self.repo, evidence, 'G-1', 'C1')
        self.assertTrue(ok, reason)
        self.assertEqual(trust, 'evidence_matched')
        added = add_goal_evidence(self.repo, 'G-1', 'C1', 'verification',
                                  record['verification_id'])
        self.assertEqual(added['evidence']['kind'], 'verification')

    def test_signed_attestation_satisfies_bound_criterion(self):
        out, _ = self.attach_signed_attestation(self.make_receipt())
        record = self.prepare_verification(out)
        goal_path = self.repo / '.project-memory/goals/G-1.json'
        goal = json.loads(goal_path.read_text(encoding='utf-8'))
        goal['success_criteria'][0].setdefault('evidence', []).append(
            {'kind': 'verification', 'ref': record['verification_id'], 'note': ''})
        goal_path.write_text(json.dumps(goal, ensure_ascii=False, indent=2),
                             encoding='utf-8')
        goal_sha = authority.canonical_digest(
            load_goal(self.repo, 'G-1')['success_criteria'])
        self.signed_verified(record, goal_sha=goal_sha)
        evaluation = evaluate_goal(self.repo, 'G-1')
        self.assertTrue(evaluation['satisfied'])
        self.assertEqual(evaluation['recommendation'], 'achieved')

    # ------------------------------------------------------------ AC-4 (exception)

    def test_signed_human_exception_allows_local_execution(self):
        out, _ = self.attach_signed_exception(self.make_receipt())
        record = self.signed_verified(self.prepare_verification(out))
        evidence = {'kind': 'verification', 'ref': record['verification_id']}
        ok, reason, trust = _verification_ok(self.repo, evidence, 'G-1', 'C1')
        self.assertTrue(ok, reason)
        self.assertEqual(trust, 'evidence_matched')

    def test_unsigned_exception_is_rejected(self):
        out, _ = self.attach_signed_exception(self.make_receipt(), signed=False)
        reason = self.assert_rejected(
            self.signed_verified(self.prepare_verification(out)))
        self.assertIn('人类例外缺失', reason)
        self.assertIn('签名未通过', reason)

    def test_exception_out_of_scope_is_rejected(self):
        out, _ = self.attach_signed_exception(self.make_receipt(), criterion='C9')
        reason = self.assert_rejected(
            self.signed_verified(self.prepare_verification(out)))
        self.assertIn('范围不覆盖', reason)

    # ------------------------------------------------------------ AC-5

    def test_swapping_the_receipt_is_rejected(self):
        out, _ = self.attach_signed_attestation(self.make_receipt())
        record = self.signed_verified(self.prepare_verification(out))
        other = self.make_receipt()
        (self.repo / out['path']).write_text(
            json.dumps(other['receipt'], ensure_ascii=False, indent=2), encoding='utf-8')
        reason = self.assert_rejected(record, trust='invalid')
        self.assertTrue('内容不完整' in reason or '不一致' in reason, reason)

    def test_provenance_edit_with_recomputed_hash_is_rejected(self):
        out, _ = self.attach_signed_attestation(self.make_receipt())
        record = self.signed_verified(self.prepare_verification(out))
        out['receipt']['execution_provenance'] = {'kind': 'local_untrusted',
                                                  'trusted': True, 'reason': 'edited'}
        self._rewrite_receipt(out)
        reason = self.assert_rejected(record)
        self.assertIn('不一致', reason)

    def test_attestation_commit_edit_breaks_signature(self):
        out, attestation = self.attach_signed_attestation(self.make_receipt())
        record = self.signed_verified(self.prepare_verification(out))
        attestation['commit_sha'] = '1' * 40
        path = self.repo / out['receipt']['execution_attestation_path']
        path.write_text(json.dumps(attestation, ensure_ascii=False, indent=2),
                        encoding='utf-8')
        reason = self.assert_rejected(record)
        self.assertIn('签名未通过', reason)

    def test_attestation_from_another_receipt_is_rejected(self):
        out_a, _ = self.attach_signed_attestation(self.make_receipt(), name='ATT-A')
        record = self.signed_verified(self.prepare_verification(out_a))
        out_b = self.make_receipt()
        # Move B's signed attestation onto A: its bindings name B, not A.
        out_b, attestation_b = self.attach_signed_attestation(out_b, name='ATT-B')
        (self.repo / out_a['receipt']['execution_attestation_path']).write_text(
            json.dumps(attestation_b, ensure_ascii=False, indent=2), encoding='utf-8')
        reason = self.assert_rejected(record)
        self.assertIn('不一致', reason)


if __name__ == '__main__':
    unittest.main()
