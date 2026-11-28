"""Bounded, explicitly lossy output profiles for Agent integrations."""
from __future__ import annotations

import math

from .common import json_text

COMPACT_SCHEMA = '1.0'
COMPACT_MAX_LIST = 8
COMPACT_MAX_STRING = 800
_PROTECTED_LIST_KEYS = {'warnings', 'caveat', 'next_actions', 'manual_actions', 'blockers'}


def compact_payload(value, *, max_list: int = COMPACT_MAX_LIST,
                    max_string: int = COMPACT_MAX_STRING,
                    preserve_list_keys: frozenset[str] = frozenset()) -> dict:
    if isinstance(max_list, bool) or not isinstance(max_list, int) or max_list < 1:
        raise ValueError('max_list 必须是正整数')
    if isinstance(max_string, bool) or not isinstance(max_string, int) or max_string < 1:
        raise ValueError('max_string 必须是正整数')
    counts = {'lists_truncated': 0, 'strings_truncated': 0, 'items_removed': 0}

    def walk(item, key=None):
        if isinstance(item, dict):
            return {k: walk(v, k) for k, v in item.items()}
        if isinstance(item, list):
            if key in preserve_list_keys:
                limit = len(item)
            else:
                limit = max(max_list, 20) if key in _PROTECTED_LIST_KEYS else max_list
            if len(item) > limit:
                counts['lists_truncated'] += 1
                counts['items_removed'] += len(item) - limit
            return [walk(v) for v in item[:limit]]
        if isinstance(item, str) and len(item) > max_string and key != 'next_command':
            counts['strings_truncated'] += 1
            return item[:max_string] + '…'
        return item

    result = walk(value)
    if not isinstance(result, dict):
        raise ValueError('compact_payload 只接受 JSON 对象')
    if any(counts.values()):
        policy: dict[str, object] = {'max_list': max_list, 'max_string': max_string}
        if preserve_list_keys:
            policy['preserved_list_keys'] = sorted(preserve_list_keys)
        result['_compact'] = {'schema_version': COMPACT_SCHEMA, **counts,
                              'lossy': True, 'policy': policy}
    return result


def output_stats(payload: dict) -> dict:
    full = json_text(payload)
    compact = json_text(compact_payload(payload))
    return {
        'full': {'characters': len(full), 'estimated_tokens': math.ceil(len(full) / 4)},
        'compact': {'characters': len(compact), 'estimated_tokens': math.ceil(len(compact) / 4)},
        'token_estimate_method': 'characters / 4，向上取整；只是预算估算，不是具体模型分词结果',
    }
