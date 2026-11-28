from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from project_memory.common import PMError
from project_memory.mcp_server import MCP_SERVER_VERSION, TOOLS, call_tool, handle_request, serve


class ReadOnlyMcpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pm-mcp-')
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'config', 'user.email', 'test@example.invalid'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'config', 'user.name', 'Test'], check=True)
        (self.repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
        (self.repo / 'docs').mkdir()
        (self.repo / 'docs/Demo.md').write_text('# Demo\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.repo), 'add', 'README.md', 'docs/Demo.md'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '-qm', 'baseline'], check=True)

    def request(self, method, params=None, request_id=1):
        request = {'jsonrpc': '2.0', 'id': request_id, 'method': method}
        if params is not None:
            request['params'] = params
        return handle_request(self.repo, request)

    def test_tool_catalog_is_exactly_three_read_only_tools(self):
        names = [tool['name'] for tool in TOOLS]
        self.assertEqual(names, ['project_status', 'project_search', 'verification_timing'])
        for tool in TOOLS:
            self.assertEqual(tool['annotations'], {
                'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True,
            })
            self.assertFalse(tool['inputSchema'].get('additionalProperties', True))

    def test_initialize_and_ping(self):
        initialized = self.request('initialize', {'protocolVersion': '2024-11-05'})['result']
        self.assertEqual(initialized['protocolVersion'], '2024-11-05')
        self.assertEqual(initialized['serverInfo']['version'], MCP_SERVER_VERSION)
        self.assertIn('不提供写入', initialized['instructions'])
        self.assertEqual(self.request('ping')['result'], {})

    def test_malformed_initialize_does_not_stop_server(self):
        source = io.StringIO(
            json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                        'params': {'protocolVersion': []}}) + '\n'
            '{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        sink = io.StringIO()
        self.assertEqual(serve(self.repo, source, sink), 0)
        responses = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0]['result']['protocolVersion'], '2024-11-05')
        self.assertEqual(responses[1]['result'], {})

    def test_unexpected_request_failure_is_contained(self):
        source = io.StringIO(
            '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
            '{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        sink = io.StringIO()
        with mock.patch('project_memory.mcp_server.handle_request',
                        side_effect=[RuntimeError('bad'), {'jsonrpc': '2.0', 'id': 2, 'result': {}}]):
            self.assertEqual(serve(self.repo, source, sink), 0)
        responses = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual(responses[0]['error']['code'], -32603)
        self.assertEqual(responses[1]['result'], {})

    def test_status_and_timing_tools_work_without_initialization(self):
        status = call_tool(self.repo, 'project_status', {'limit': 2})
        self.assertEqual(status['kind'], 'project_status_report')
        self.assertEqual(status['overall'], 'needs_attention')
        timing = call_tool(self.repo, 'verification_timing', {'limit': 2})
        self.assertEqual(timing['kind'], 'verification_timing_report')
        self.assertEqual(timing['counts']['timed'], 0)

    def test_tool_errors_are_structured_and_internal_errors_are_stable(self):
        response = self.request('tools/call', {
            'name': 'project_status', 'arguments': {'repo': 123},
        })
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'PM_ERROR')
        self.assertEqual(error['details'], {})
        with mock.patch('project_memory.mcp_server.call_tool',
                        side_effect=RuntimeError('secret internal detail')):
            response = self.request('tools/call', {
                'name': 'project_status', 'arguments': {},
            })
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'INTERNAL_ERROR')
        self.assertNotIn('secret internal detail', response['result']['content'][0]['text'])
        self.assertEqual(self.request('ping', request_id=2)['result'], {})

    def test_invalid_limit_has_specific_code_and_recovery(self):
        response = self.request('tools/call', {
            'name': 'project_status', 'arguments': {'limit': 0},
        })
        self.assertTrue(response['result']['isError'])
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'INVALID_LIMIT')
        self.assertIn('--limit 5', error['next_command'])
        self.assertIn(str(self.repo.resolve()), error['next_command'])

    def test_invalid_limit_recovery_uses_requested_repo(self):
        with tempfile.TemporaryDirectory(prefix='pm-mcp-other-') as other:
            subprocess.run(['git', 'clone', '-q', str(self.repo), other], check=True)
            response = handle_request(self.repo, {
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {'name': 'project_status',
                           'arguments': {'repo': other, 'limit': 0}},
            })
            error = json.loads(response['result']['content'][0]['text'])
            self.assertEqual(error['code'], 'INVALID_LIMIT')
            self.assertIn(str(Path(other).resolve()), error['next_command'])
            self.assertNotIn(str(self.repo.resolve()), error['next_command'])

    def test_unknown_arguments_are_rejected_instead_of_ignored(self):
        response = self.request('tools/call', {
            'name': 'project_status', 'arguments': {'unexpected': True},
        })
        self.assertTrue(response['result']['isError'])
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'INVALID_ARGUMENTS')
        self.assertIn('unexpected', error['message'])

    def test_invalid_request_ids_are_rejected_and_server_continues(self):
        for request_id in (True, [], {}):
            with self.subTest(request_id=request_id):
                response = self.request('ping', request_id=request_id)
                self.assertIsNone(response['id'])
                self.assertEqual(response['error']['code'], -32600)
        self.assertEqual(self.request('ping', request_id='valid-id')['result'], {})

    def test_stdio_survives_unpaired_surrogate_request_id(self):
        source = io.BytesIO(
            b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n'
            b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        buffer = io.BytesIO()
        sink = io.TextIOWrapper(buffer, encoding='utf-8')
        self.assertEqual(serve(self.repo, source, sink), 0)
        sink.flush()
        responses = [json.loads(line) for line in buffer.getvalue().decode('utf-8').splitlines()]
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[1]['id'], 2)
        self.assertEqual(responses[1]['result'], {})

    def test_timing_limit_is_not_silently_compacted(self):
        payload = {'kind': 'verification_timing_report', 'records': list(range(10))}
        with mock.patch('project_memory.mcp_server.timing_report', return_value=payload):
            result = call_tool(self.repo, 'verification_timing', {'limit': 10})
        self.assertEqual(result['records'], list(range(10)))
        self.assertNotIn('_compact', result)

    def test_timing_limit_preserves_complete_command_and_invalid_summaries(self):
        receipt_dir = self.repo / '.project-memory/receipts'
        receipt_dir.mkdir(parents=True)
        for index, command in enumerate(('pytest', 'audit', 'build')):
            (receipt_dir / f'EXE-{index}.json').write_text(json.dumps({
                'kind': 'execution_receipt', 'receipt_id': f'EXE-{index}',
                'commit_sha': '', 'command': command, 'exit_code': 0,
                'timing': {
                    'change_started_at': '2026-11-28T08:00:00+00:00',
                    'change_time_source': 'explicit',
                    'measured_finished_at': f'2026-11-28T08:00:{10 + index:02d}+00:00',
                    'change_to_verification_seconds': 10 + index,
                    'command_duration_seconds': 1,
                },
            }), encoding='utf-8')
        for index in range(3):
            (receipt_dir / f'BAD-{index}.json').write_text('{broken', encoding='utf-8')
        result = call_tool(self.repo, 'verification_timing', {'limit': 1})
        self.assertEqual(len(result['records']), 1)
        self.assertEqual([row['command'] for row in result['by_command']],
                         ['audit', 'build', 'pytest'])
        self.assertEqual(len(result['invalid']), 3)
        self.assertEqual(result['counts']['timed'], 3)
        self.assertEqual(result['counts']['invalid'], 3)
        self.assertNotIn('_compact', result)

    def test_search_limit_does_not_truncate_evidence_inside_each_result(self):
        (self.repo / 'docs/Evidence.md').write_text(
            '# Evidence\n\nalpha ' + 'x' * 400 + ' beta\n', encoding='utf-8')
        result = call_tool(self.repo, 'project_search', {'query': 'alpha beta', 'limit': 1})
        self.assertEqual(len(result['results']), 1)
        evidence = result['results'][0]
        self.assertEqual(set(evidence['matched_terms']), {'alpha', 'beta'})
        self.assertEqual(len(evidence['excerpts']), 2)
        self.assertNotIn('_compact', result)

    def test_search_returns_results_with_authority_and_never_instructions(self):
        result = call_tool(self.repo, 'project_search', {'query': 'Demo'})
        self.assertEqual(result['backend'], 'lexical')
        self.assertTrue(result['results'])
        self.assertIn('docs/Demo.md', json.dumps(result['results']))
        self.assertIn('不是权威指令', result['caveat'])

    def test_write_and_unknown_tools_fail_closed(self):
        for name in ('init', 'approve', 'merge', 'execute', 'unknown'):
            with self.subTest(name=name), self.assertRaises(PMError):
                call_tool(self.repo, name, {})
        response = self.request('tools/call', {'name': 'merge', 'arguments': {}})
        self.assertTrue(response['result']['isError'])
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'PM_ERROR')
        self.assertIn('未知只读工具', error['message'])

    def test_invalid_arguments_and_protocol_requests_are_distinguished(self):
        response = self.request('tools/call', {'name': 'project_status', 'arguments': []})
        self.assertTrue(response['result']['isError'])
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'PM_ERROR')
        self.assertIn('必须是对象', error['message'])
        response = self.request('tools/call', {'name': 'project_status', 'arguments': {'limit': 0}})
        self.assertTrue(response['result']['isError'])
        self.assertIn('limit 必须是', json.loads(response['result']['content'][0]['text'])['message'])
        self.assertEqual(self.request('tools/list', request_id=2)['id'], 2)
        self.assertEqual(self.request('missing')['error']['code'], -32601)
        self.assertEqual(handle_request(self.repo, [])['error']['code'], -32600)
        self.assertEqual(self.request('ping', params=[])['error']['code'], -32602)
        self.assertIsNone(handle_request(self.repo, {'jsonrpc': '2.0', 'method': 'ping'}))

    def test_malformed_tool_data_is_reported_without_stopping_server(self):
        response = self.request('tools/call', {'name': 'project_status', 'arguments': {'repo': 123}})
        self.assertTrue(response['result']['isError'])
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'PM_ERROR')
        self.assertIn('repo 必须是非空字符串', error['message'])
        goal = self.repo / '.project-memory/goals/G-bad.json'
        goal.parent.mkdir(parents=True)
        goal.write_text('[]', encoding='utf-8')
        response = self.request('tools/call', {'name': 'project_status', 'arguments': {}})
        self.assertTrue(response['result']['isError'])
        error = json.loads(response['result']['content'][0]['text'])
        self.assertEqual(error['code'], 'PM_ERROR')
        self.assertIn('记录必须是 JSON 对象', error['message'])
        goal.unlink()
        run = self.repo / '.project-memory/runs/T-bad/R-bad.json'
        run.parent.mkdir(parents=True)
        run.write_text(json.dumps({
            'run_id': 'R-bad', 'task': 'T-bad', 'goal_id': 'G-bad',
            'status': 'running', 'role': 'executor', 'git': ['bad'],
        }), encoding='utf-8')
        response = self.request('tools/call', {'name': 'project_status', 'arguments': {}})
        self.assertTrue(response['result']['isError'])
        self.assertEqual(self.request('ping', request_id=3)['result'], {})

    def test_stdio_emits_only_json_rpc_and_survives_bad_lines(self):
        source = io.StringIO(
            'not-json\n'
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            '{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        sink = io.StringIO()
        self.assertEqual(serve(self.repo, source, sink), 0)
        responses = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]['error']['code'], -32700)
        self.assertEqual(responses[1]['id'], 1)
        self.assertEqual(responses[2]['result'], {})

    def test_stdio_uses_binary_stdin_when_console_encoding_is_gbk(self):
        request = json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'method': 'ping', 'params': {'note': '中文😀'},
        }, ensure_ascii=False).encode('utf-8') + b'\n'
        source = io.TextIOWrapper(io.BytesIO(request), encoding='gbk')
        sink = io.StringIO()
        with mock.patch('sys.stdin', source):
            self.assertEqual(serve(self.repo, output_stream=sink), 0)
        self.assertEqual(json.loads(sink.getvalue())['result'], {})

    def test_stdio_reads_utf8_bytes_and_rejects_invalid_utf8(self):
        initialize = json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {},
        }, ensure_ascii=False).encode('utf-8')
        ping = b'{"jsonrpc":"2.0","id":2,"method":"ping"}'
        source = io.BytesIO(initialize + b'\n\xff\n' + ping + b'\n')
        sink = io.StringIO()
        self.assertEqual(serve(self.repo, source, sink), 0)
        responses = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual(len(responses), 3)
        self.assertIn('只读适配器', responses[0]['result']['instructions'])
        self.assertEqual(responses[1]['error']['code'], -32700)
        self.assertEqual(responses[2]['result'], {})


if __name__ == '__main__':
    unittest.main()
