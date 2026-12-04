"""Exercise readiness through the CLI and the real protected-anchor verifier."""
import hashlib
import json
import subprocess

import pytest

from openssl_support import require_openssl
from project_memory import authority
from project_memory.cli import main
from project_memory.verification_preflight import PROBE_KIND


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    path = tmp_path / 'repo'
    path.mkdir()
    git(path, 'init', '-q')
    git(path, 'config', 'user.email', 'preflight@example.invalid')
    git(path, 'config', 'user.name', 'Preflight')
    git(path, 'commit', '--allow-empty', '-qm', 'baseline')
    for name in (authority.ANCHOR_ENV, authority.TRUST_ANCHOR_JSON_ENV, authority.CI_CONTEXT_ENV,
                 authority.EXECUTION_ANCHOR_ENV, authority.EXECUTION_ANCHOR_JSON_ENV):
        monkeypatch.delenv(name, raising=False)
    return path


def preflight(repo, capsys, *args):
    result = main(['verification', 'preflight', '--repo', str(repo), '--format', 'json', *args])
    return result, json.loads(capsys.readouterr().out)


def test_preflight_uses_the_execution_backend_and_preserves_project_files(repo, capsys, monkeypatch):
    from project_memory import execution

    monkeypatch.setattr(execution.linux_exec, 'available', lambda: (True, 'ok'))
    code, report = preflight(repo, capsys, '--role', 'executor', '--trusted-backend', 'linux')
    assert code == 0 and report['status'] == 'ready'
    assert report['head_sha'] == git(repo, 'rev-parse', 'HEAD')
    assert report['checks']['execution_backend']['backend'] == 'linux'
    assert 'verification_anchor' not in report['checks']

    monkeypatch.setattr(execution.trusted_exec, 'wsl_available', lambda distro: (False, f'不可用：{distro}'))
    code, report = preflight(repo, capsys, '--role', 'executor', '--wsl-distro', 'test-distro')
    assert code == 2 and report['status'] == 'blocked'
    assert report['checks']['execution_backend']['code'] == 'VERIFICATION_BACKEND_UNAVAILABLE'
    assert 'test-distro' in report['checks']['execution_backend']['message']
    assert not (repo / '.project-memory').exists()


def test_preflight_reports_missing_anchor_and_rejects_role_option_mismatches(repo, capsys):
    code, report = preflight(repo, capsys, '--role', 'reviewer')
    assert code == 2 and report['status'] == 'blocked'
    assert report['checks']['verification_anchor']['code'] == 'VERIFICATION_ANCHOR_UNAVAILABLE'
    assert main(['--json-errors', 'verification', 'preflight', '--repo', str(repo), '--probe', 'request.json']) == 1
    assert json.loads(capsys.readouterr().err)['code'] == 'INVALID_PREFLIGHT_OPTIONS'
    assert not (repo / '.project-memory').exists()


def test_reviewer_checks_real_signing_probe_without_producing_verification(repo, tmp_path, monkeypatch, capsys):
    openssl = require_openssl('探测往返需要生成并验证真实测试签名')
    key, pem = tmp_path / 'test.key', tmp_path / 'test.pub'
    subprocess.run([openssl, 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048',
                    '-out', str(key)], check=True, capture_output=True)
    subprocess.run([openssl, 'pkey', '-in', str(key), '-pubout', '-out', str(pem)], check=True, capture_output=True)
    public = pem.read_text(encoding='utf-8')
    anchor = {'schema_version': '1.0', 'kind': 'project_memory_trust_anchor', 'anchor_id': 'preflight-test',
              'issuer': 'signer@example.invalid', 'algorithm': 'rsa-sha256', 'public_key_pem': public}
    monkeypatch.setenv(authority.CI_CONTEXT_ENV, 'true')
    monkeypatch.setenv(authority.TRUST_ANCHOR_JSON_ENV, json.dumps({**anchor, 'algorithm': 'ecdsa-sha256'}))
    code, report = preflight(repo, capsys)
    assert code == 2 and report['checks']['verification_anchor']['code'] == 'VERIFICATION_ANCHOR_KEY_INVALID'

    monkeypatch.setenv(authority.TRUST_ANCHOR_JSON_ENV, json.dumps(anchor))
    code, report = preflight(repo, capsys)
    assert code == 2 and report['status'] == 'configured'
    assert report['checks']['verification_anchor']['fingerprint_sha256'] == authority.public_key_fingerprint(public)
    assert 'public_key_pem' not in json.dumps(report)
    probe, sig = tmp_path / 'probe.json', tmp_path / 'probe.sig'
    request = ['verification', 'probe-request', '--repo', str(repo), '--output', str(probe)]
    assert main(request) == 0
    issued = json.loads(capsys.readouterr().out)
    raw = probe.read_bytes()
    assert issued['payload_sha256'] == hashlib.sha256(raw).hexdigest()
    assert json.loads(raw)['kind'] == PROBE_KIND
    assert main(['--json-errors', *request]) == 1
    assert json.loads(capsys.readouterr().err)['code'] == 'VERIFICATION_PROBE_OUTPUT_EXISTS'
    assert probe.read_bytes() == raw

    verify = ['--probe', str(probe), '--signature', str(sig)]
    sig.write_bytes(b'bad signature')
    code, report = preflight(repo, capsys, *verify)
    assert code == 2 and report['checks']['signing_probe']['code'] == 'VERIFICATION_PROBE_SIGNATURE_INVALID'
    subprocess.run([openssl, 'dgst', '-sha256', '-sign', str(key), '-out', str(sig), str(probe)],
                   check=True, capture_output=True)
    code, report = preflight(repo, capsys, *verify)
    assert code == 0 and report['status'] == 'ready'
    assert report['checks']['signing_probe']['payload_sha256'] == issued['payload_sha256']
    assert not (repo / '.project-memory').exists()
    # Even a valid signature under the shared legacy key cannot satisfy a probe
    # created for another role.
    code, report = preflight(repo, capsys, '--role', 'execution-signer', *verify)
    assert code == 2 and report['checks']['signing_probe']['code'] == 'VERIFICATION_PROBE_MISMATCH'
    monkeypatch.setenv(authority.EXECUTION_ANCHOR_JSON_ENV, '')
    code, report = preflight(repo, capsys, *verify)
    assert code == 2 and report['checks']['execution_anchor']['code'] == 'EXECUTION_ANCHOR_UNAVAILABLE'
    monkeypatch.delenv(authority.EXECUTION_ANCHOR_JSON_ENV)

    probe.write_bytes(raw + b'\n')
    code, report = preflight(repo, capsys, *verify)
    assert code == 2 and report['checks']['signing_probe']['code'] == 'VERIFICATION_PROBE_INVALID'
    probe.write_bytes(raw)
    from project_memory import verification_preflight
    with monkeypatch.context() as patch:
        patch.setattr(verification_preflight.time, 'time', lambda: issued['expires_at_unix'] + 1)
        code, report = preflight(repo, capsys, *verify)
        assert code == 2 and report['checks']['signing_probe']['code'] == 'VERIFICATION_PROBE_OUTSIDE_WINDOW'
    git(repo, 'commit', '--allow-empty', '-qm', 'advance target')
    code, report = preflight(repo, capsys, *verify)
    assert code == 2 and report['checks']['signing_probe']['code'] == 'VERIFICATION_PROBE_MISMATCH'
    assert not (repo / '.project-memory').exists()
