"""Derived change-to-verification timing metrics for execution receipts."""
from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

from .common import PMError, ensure_inside_repo, utc_now

TIMING_SCHEMA = '1.0'
TIMING_KIND = 'verification_timing_report'


def parse_iso_utc(value, label='时间') -> dt.datetime:
    if not isinstance(value, str) or not value.strip():
        raise PMError(f'{label}必须是非空 ISO 8601 时间字符串')
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise PMError(f'{label}不是合法 ISO 8601 时间：{value!r}') from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PMError(f'{label}必须带时区，例如 2026-11-28T08:00:00Z')
    return parsed.astimezone(dt.timezone.utc)


def normalize_change_start(value, now: dt.datetime | None = None) -> dt.datetime:
    started = parse_iso_utc(value, '改动开始时间')
    current = now or dt.datetime.now(dt.timezone.utc)
    if started > current:
        raise PMError('改动开始时间不能晚于当前时间')
    return started


def make_timing(change_started: dt.datetime, source: str, finished: dt.datetime,
                command_duration: float) -> dict:
    if source not in ('commit', 'explicit'):
        raise PMError(f'未知改动时间来源：{source}')
    if command_duration < 0:
        raise PMError('命令执行时长不能为负数')
    return {
        'change_started_at': change_started.isoformat(timespec='microseconds'),
        'change_time_source': source,
        'measured_finished_at': finished.isoformat(timespec='microseconds'),
        'change_to_verification_seconds': round(
            (finished - change_started).total_seconds(), 3),
        'command_duration_seconds': round(command_duration, 3),
    }


def _seconds(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _summary(values: list[float]) -> dict | None:
    if not values:
        return None
    ordered = sorted(values)
    count = len(ordered)
    middle = count // 2
    median = (ordered[middle] if count % 2 else
              ordered[middle - 1] / 2 + ordered[middle] / 2)
    p90_index = max(0, math.ceil(0.9 * count) - 1)
    scale = ordered[-1]
    mean = 0.0 if scale == 0 else scale * (math.fsum(value / scale for value in ordered) / count)
    return {
        'count': count,
        'min': round(ordered[0], 3),
        'median': round(median, 3),
        'mean': round(mean, 3),
        'p90': round(ordered[p90_index], 3),
        'max': round(ordered[-1], 3),
    }


def timing_report(repo: Path, limit: int = 100) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise PMError('limit 必须是 1 到 1000 之间的整数')
    memory_dir = repo / '.project-memory'
    ensure_inside_repo(repo, memory_dir, '项目记忆目录')
    receipt_dir = memory_dir / 'receipts'
    ensure_inside_repo(repo, receipt_dir, '收据目录')
    records = []
    invalid = []
    legacy = 0
    files = []
    if receipt_dir.is_dir():
        for path in sorted(receipt_dir.glob('*.json')):
            ensure_inside_repo(repo, path, '收据文件')
            if path.is_file():
                files.append(path)
    for path in files:
        try:
            receipt = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            invalid.append({'path': path.name, 'problem': f'无法读取 JSON：{exc}'})
            continue
        if not isinstance(receipt, dict) or receipt.get('kind') != 'execution_receipt':
            invalid.append({'path': path.name, 'problem': '不是 execution_receipt 对象'})
            continue
        timing = receipt.get('timing')
        if 'timing' not in receipt:
            legacy += 1
            continue
        if not isinstance(timing, dict):
            invalid.append({'path': path.name, 'problem': 'timing 必须是对象'})
            continue
        change_seconds = _seconds(timing.get('change_to_verification_seconds'))
        duration_seconds = _seconds(timing.get('command_duration_seconds'))
        source = timing.get('change_time_source')
        problems = []
        if change_seconds is None:
            problems.append('change_to_verification_seconds 缺失或不是非负有限数')
        if duration_seconds is None:
            problems.append('command_duration_seconds 缺失或不是非负有限数')
        if source not in ('commit', 'explicit'):
            problems.append('change_time_source 必须是 commit 或 explicit')
        for field in ('change_started_at', 'measured_finished_at'):
            try:
                parse_iso_utc(timing.get(field), field)
            except PMError as exc:
                problems.append(str(exc))
        if not problems:
            started = parse_iso_utc(timing['change_started_at'], 'change_started_at')
            finished = parse_iso_utc(timing['measured_finished_at'], 'measured_finished_at')
            if finished < started:
                problems.append('measured_finished_at 早于 change_started_at')
            elif change_seconds is not None and abs(
                    (finished - started).total_seconds() - change_seconds) > 0.01:
                problems.append('change_to_verification_seconds 与起止时间不一致')
        if not isinstance(receipt.get('command'), str) or not receipt['command']:
            problems.append('command 缺失或为空')
        if isinstance(receipt.get('exit_code'), bool) or not isinstance(receipt.get('exit_code'), int):
            problems.append('exit_code 缺失或不是整数')
        if problems:
            invalid.append({'path': path.name, 'problem': '；'.join(problems)})
            continue
        receipt_id = receipt.get('receipt_id')
        if not isinstance(receipt_id, str) or not receipt_id:
            receipt_id = path.stem
        records.append({
            'receipt_id': receipt_id,
            'path': path.name,
            'commit_sha': receipt.get('commit_sha') or '',
            'command': receipt['command'],
            'exit_code': receipt['exit_code'],
            'started_at': receipt.get('started_at') or '',
            'finished_at': receipt.get('finished_at') or '',
            'change_started_at': timing['change_started_at'],
            'change_time_source': source,
            'measured_finished_at': timing['measured_finished_at'],
            'change_to_verification_seconds': change_seconds,
            'command_duration_seconds': duration_seconds,
        })
    by_receipt_id: dict[str, list[dict]] = {}
    for record in records:
        by_receipt_id.setdefault(record['receipt_id'], []).append(record)
    unique_records = []
    for receipt_id, items in by_receipt_id.items():
        comparable = [{key: value for key, value in item.items() if key != 'path'}
                      for item in items]
        if all(item == comparable[0] for item in comparable[1:]):
            unique_records.append(items[0])
        else:
            invalid.extend({'path': item['path'],
                            'problem': f'receipt_id 冲突：{receipt_id} 对应不同收据内容'}
                           for item in items)
    records = unique_records
    records.sort(key=lambda item: (parse_iso_utc(item['measured_finished_at']),
                                   str(item['receipt_id'])), reverse=True)
    grouped: dict[str, list[dict]] = {}
    for record in records:
        grouped.setdefault(record['command'], []).append(record)
    by_command = []
    for command, items in grouped.items():
        by_command.append({
            'command': command,
            'count': len(items),
            'passed': sum(item['exit_code'] == 0 for item in items),
            'failed': sum(item['exit_code'] != 0 for item in items),
            'change_to_verification_seconds': _summary(
                [item['change_to_verification_seconds'] for item in items]),
            'command_duration_seconds': _summary(
                [item['command_duration_seconds'] for item in items]),
        })
    by_command.sort(key=lambda item: (-item['count'], item['command']))
    by_change_time_source = {}
    for source in ('explicit', 'commit'):
        items = [record for record in records if record['change_time_source'] == source]
        if items:
            by_change_time_source[source] = {
                'count': len(items),
                'exit_zero': sum(item['exit_code'] == 0 for item in items),
                'nonzero': sum(item['exit_code'] != 0 for item in items),
                'change_to_verification_seconds': _summary(
                    [item['change_to_verification_seconds'] for item in items]),
                'command_duration_seconds': _summary(
                    [item['command_duration_seconds'] for item in items]),
            }
    return {
        'schema_version': TIMING_SCHEMA,
        'kind': TIMING_KIND,
        'generated_at': utc_now(),
        'definition': {
            'change_to_verification': 'change_started_at → measured_finished_at',
            'default_change_start': '被验证提交的 Git committer timestamp',
            'explicit_change_start': 'test-run --changed-at 显式提供的带时区时间',
            'command_duration': '命令执行期间的 monotonic 时钟差值',
            'p90': 'nearest-rank（排序后第 ceil(0.9 × 样本数) 个）',
        },
        'counts': {
            'receipt_files': len(files),
            'timed': len(records),
            'legacy_without_timing': legacy,
            'invalid': len(invalid),
            'passed': sum(item['exit_code'] == 0 for item in records),
            'failed': sum(item['exit_code'] != 0 for item in records),
        },
        'summary': {
            'change_to_verification_seconds': _summary(
                [item['change_to_verification_seconds'] for item in records]),
            'command_duration_seconds': _summary(
                [item['command_duration_seconds'] for item in records]),
        },
        'by_command': by_command,
        'by_change_time_source': by_change_time_source,
        'records': records[:limit],
        'invalid': invalid,
        'caveat': ('统计来自收据中保存的时间字段，不重新验证快照、日志或测试语义，'
                   '也不证明审批权威；旧收据没有 timing 字段时只计入 legacy。'),
    }


def _cell(value) -> str:
    return str(value).replace('|', '\\|').replace('\n', ' ')


def _summary_row(label: str, summary: dict | None) -> str:
    if summary is None:
        return f'| {label} | 0 | - | - | - | - | - |'
    return (f'| {label} | {summary["count"]} | {summary["min"]:.3f} | '
            f'{summary["median"]:.3f} | {summary["mean"]:.3f} | '
            f'{summary["p90"]:.3f} | {summary["max"]:.3f} |')


def timing_markdown(report: dict) -> str:
    counts = report['counts']
    lines = [
        '# 验证耗时统计', '',
        f'- 生成时间：{report["generated_at"]}',
        f'- 收据文件：{counts["receipt_files"]}；有计时：{counts["timed"]}；'
        f'旧格式：{counts["legacy_without_timing"]}；无效：{counts["invalid"]}',
        f'- 退出码 0：{counts["passed"]}；非 0：{counts["failed"]}',
        f'- 改动→验证口径：{report["definition"]["change_to_verification"]}',
        f'- 默认改动起点：{report["definition"]["default_change_start"]}',
        '', '## 汇总', '',
        '| 指标 | 样本 | 最小(s) | 中位数(s) | 平均(s) | P90(s) | 最大(s) |',
        '|---|---:|---:|---:|---:|---:|---:|',
        _summary_row('改动→验证', report['summary']['change_to_verification_seconds']),
        _summary_row('命令执行', report['summary']['command_duration_seconds']),
        '', '## 按改动起点来源', '',
        '| 来源 | 样本 | exit 0 | 非 0 | 改动→验证中位数(s) | 执行中位数(s) |',
        '|---|---:|---:|---:|---:|---:|',
    ]
    source_labels = {'explicit': '显式改动时间', 'commit': '提交时间'}
    for source, label in source_labels.items():
        item = report['by_change_time_source'].get(source)
        if item is None:
            continue
        change = item['change_to_verification_seconds']
        duration = item['command_duration_seconds']
        lines.append(
            f'| {label} | {item["count"]} | {item["exit_zero"]} | {item["nonzero"]} | '
            f'{change["median"]:.3f} | {duration["median"]:.3f} |')
    lines.extend([
        '', '上面的汇总混合不同起点来源；比较效率时请使用本表，不能把提交年龄当作验证耗时。',
        '', '## 按命令', '',
        '| 命令 | 次数 | exit 0 | 非 0 | 改动→验证中位数(s) | 执行中位数(s) |',
        '|---|---:|---:|---:|---:|---:|',
    ])
    for item in report['by_command']:
        change = item['change_to_verification_seconds']
        duration = item['command_duration_seconds']
        lines.append(
            f'| {_cell(item["command"])} | {item["count"]} | {item["passed"]} | '
            f'{item["failed"]} | {change["median"]:.3f} | {duration["median"]:.3f} |')
    lines.extend(['', '## 最近记录', ''])
    if report['records']:
        lines.extend([
            '| 完成时间 | 提交 | 命令 | 退出码 | 改动→验证(s) | 执行(s) | 起点 |',
            '|---|---|---|---:|---:|---:|---|',
        ])
        for item in report['records']:
            lines.append(
                f'| {_cell(item["measured_finished_at"])} | `{_cell(item["commit_sha"])}` | '
                f'{_cell(item["command"])} | {item["exit_code"]} | '
                f'{item["change_to_verification_seconds"]:.3f} | '
                f'{item["command_duration_seconds"]:.3f} | {item["change_time_source"]} |')
    else:
        lines.append('没有可统计的计时收据。')
    if report['invalid']:
        lines.extend(['', '## 无效收据', ''])
        for item in report['invalid']:
            lines.append(f'- `{_cell(item["path"])}`：{_cell(item["problem"])}')
    lines.extend(['', report['caveat'], ''])
    return '\n'.join(lines)
