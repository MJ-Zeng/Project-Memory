"""Rebuildable provenance graph and lexical/optional local semantic search."""
from __future__ import annotations
import collections
import math
import re
from pathlib import Path
from .common import PMError, relpath, safe_json
from .knowledge import iter_docs, load_doc, links, load_config, authority_of, infer_status

ARCHIVED_STATUSES = {'archived', 'superseded', 'historical'}

# Curated bilingual domain synonym groups for transparent, zero-dependency lexical recall.
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ('auth', 'authentication', 'permission', 'authorization', '权限', '认证', '授权'),
    ('verify', 'verification', 'review', '验证', '复核', '校验'),
    ('defect', 'bug', '缺陷', '故障'),
    ('handoff', 'handover', 'resume', '交接', '接手', '恢复'),
    ('audit', 'drift', 'stale', '审计', '漂移', '过期'),
    ('sandbox', 'isolation', 'bwrap', 'bubblewrap', 'wsl', '隔离', '沙箱'),
    ('anchor', 'trust', 'signature', 'signing', '信任', '签名'),
    ('goal', 'criterion', 'criteria', 'milestone', '目标', '标准', '判据'),
    ('config', 'configuration', 'layout', 'entry', '配置', '入口', '布局'),
    ('license', 'mit', '许可', '许可证'),
    ('dashboard', 'visual', '看板', '可视化', '界面'),
    ('mcp', 'stdio', '只读'),
)

_IDENTIFIER_PART_RE = re.compile(r'[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|[0-9]+')


# Latin words (with snake_case / camelCase sub-tokens) plus CJK overlapping bigrams.
# This is deterministic lexical matching, NOT model-based semantics.
def terms(text: str) -> list[str]:
    latin: list[str] = []
    for raw in re.findall(r'[A-Za-z0-9_]+', text):
        whole = raw.lower()
        latin.append(whole)
        if '_' in raw or any('A' <= ch <= 'Z' for ch in raw):
            for segment in raw.split('_'):
                if not segment:
                    continue
                for part in _IDENTIFIER_PART_RE.findall(segment):
                    sub = part.lower()
                    if len(sub) >= 2 and sub != whole:
                        latin.append(sub)
    cjk_runs = re.findall(r'[\u3400-\u9fff]+', text)
    cjk = [run[i:i + 2] for run in cjk_runs for i in range(max(1, len(run) - 1))]
    return latin + cjk


def _build_synonym_index() -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    for group in SYNONYM_GROUPS:
        group_tokens: set[str] = set()
        for phrase in group:
            group_tokens.update(terms(phrase))
        for tok in group_tokens:
            index.setdefault(tok, set()).update(group_tokens - {tok})
    return index


_SYNONYM_INDEX = _build_synonym_index()


def _expand_query_terms(direct: collections.Counter) -> set[str]:
    expanded: set[str] = set()
    for term in direct:
        expanded.update(_SYNONYM_INDEX.get(term, ()))
    expanded.difference_update(direct)
    return expanded


def issue_snapshots(repo: Path):
    for folder, prefix in [('issues', 'ISSUE'), ('prs', 'PR')]:
        for p in sorted((repo / '.project-memory' / folder).glob('*.json')):
            obj = safe_json(p)
            number = obj.get('number') if isinstance(obj, dict) else None
            if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                continue
            yield prefix, obj, relpath(repo, p)


def visible(node: dict, include_archived: bool = False, include_mirror: bool = False) -> bool:
    if node.get('type') in ('issue', 'pull_request'):
        return True
    authority = node.get('authority', 'canonical')
    if authority == 'legacy':
        return include_archived
    if authority == 'mirror' and not include_mirror:
        return False
    if not include_archived and node.get('status') in ARCHIVED_STATUSES:
        return False
    return True


def build_graph(repo: Path, config: dict | None = None) -> dict:
    cfg = config or load_config(repo)
    nodes: dict[str, dict] = {}
    edges: set[tuple[str, str, str]] = set()
    skipped = []
    for path in iter_docs(repo, cfg['doc_roots'] + cfg['mirror_roots'] + cfg['legacy_roots']):
        loc = relpath(repo, path)
        try:
            meta, text = load_doc(path)
        except PMError as e:
            skipped.append({'path': loc, 'reason': str(e)})
            continue
        authority = authority_of(loc, cfg)
        is_adr = loc.startswith(cfg['adr_dir'].rstrip('/') + '/') and meta.get('kind') == 'adr'
        ident = str(meta.get('id') or loc)
        node_id = ident if is_adr else 'DOC:' + loc
        nodes[node_id] = {
            'id': node_id,
            'type': 'adr' if is_adr else 'document',
            'path': loc,
            'title': str(meta.get('title') or path.stem),
            'status': infer_status(meta, loc, authority),
            'authority': authority,
            'text': text[:50000],
        }
        arefs, irefs, drefs = links(text)
        arefs.update(v for v in meta.get('related_adrs', []) if isinstance(v, str))
        irefs.update(v for v in meta.get('related_issues', []) if isinstance(v, int))
        for adr in arefs:
            if adr != node_id:
                edges.add((node_id, adr, 'references'))
        for num in irefs:
            edges.add((node_id, f'ISSUE:{num}', 'references'))
        for p in drefs:
            if p != loc:
                edges.add((node_id, 'DOC:' + p, 'references'))
        for pred in meta.get('supersedes', []):
            edges.add((node_id, str(pred), 'supersedes'))
    for prefix, obj, path in issue_snapshots(repo):
        num = obj['number']
        node_id = f'{prefix}:{num}'
        title = obj.get('title')
        if not isinstance(title, str) or not title:
            title = f'{prefix} #{num}'
        state = obj.get('state')
        status = state if isinstance(state, str) and state else 'unknown'
        content = (title + '\n' + str(obj.get('body') or ''))[:50000]
        nodes[node_id] = {'id': node_id, 'type': 'issue' if prefix == 'ISSUE' else 'pull_request', 'path': path, 'title': title, 'status': status, 'authority': 'canonical', 'text': content}
        ars, irs, docs = links(content)
        for adr in ars:
            edges.add((node_id, adr, 'references'))
        for ref in irs:
            if ref != num:
                edges.add((node_id, f'ISSUE:{ref}', 'references'))
        for p in docs:
            edges.add((node_id, 'DOC:' + p, 'references'))
    unresolved = []
    for src, dst, kind in edges:
        if dst not in nodes:
            unresolved.append({'from': src, 'to': dst, 'relation': kind})
    return {'schema_version': '1.1', 'kind': 'knowledge_graph', 'nodes': list(nodes.values()), 'edges': [{'from': a, 'to': b, 'relation': c} for a, b, c in sorted(edges)], 'unresolved': sorted(unresolved, key=lambda x: (x['from'], x['to'])), 'skipped': sorted(skipped, key=lambda x: x['path'])}


def lexical_search(graph: dict, query: str, top_k: int = 6, include_archived: bool = False, include_mirror: bool = False) -> list[dict]:
    nodes = [n for n in graph['nodes'] if visible(n, include_archived, include_mirror)]
    q = collections.Counter(terms(query))
    if not q:
        return []
    synonyms = _expand_query_terms(q)
    phrase = query.strip().lower()
    title_docs = [collections.Counter(terms(n.get('title', ''))) for n in nodes]
    path_docs = [collections.Counter(terms((n.get('path', '') + ' ' + n.get('id', '')))) for n in nodes]
    body_docs = [collections.Counter(terms(n.get('text', ''))) for n in nodes]
    all_docs = [t + p + b for t, p, b in zip(title_docs, path_docs, body_docs)]
    df = collections.Counter(t for d in all_docs for t in d)
    N = max(1, len(all_docs))
    scored = []
    for n, title_tf, path_tf, body_tf, tf in zip(nodes, title_docs, path_docs, body_docs, all_docs):
        score = 0.0
        direct_matched = []
        syn_matched = []
        for term, count in q.items():
            if term in tf:
                idf = 1 + math.log((N + 1) / (df[term] + 1))
                field_tf = body_tf[term] + 2.5 * title_tf[term] + 1.6 * path_tf[term]
                weight = min(3, count) * math.log1p(field_tf) * idf
                score += weight
                direct_matched.append((term, weight))
        for term in sorted(synonyms):
            if term in tf:
                idf = 1 + math.log((N + 1) / (df[term] + 1))
                field_tf = body_tf[term] + 2.0 * title_tf[term] + 1.2 * path_tf[term]
                weight = 0.3 * math.log1p(field_tf) * idf
                score += weight
                syn_matched.append((term, weight))
        if score > 0:
            text = (n['title'] + '\n' + n['text']).replace('\n', ' ')
            lowered = text.lower()
            if len(phrase) >= 3 and phrase in lowered:
                score *= 1.35
            direct_matched.sort(key=lambda item: (-item[1], item[0]))
            syn_matched.sort(key=lambda item: (-item[1], item[0]))
            matched_terms = [term for term, _ in direct_matched]
            expanded_hits = [term for term, _ in syn_matched]
            if not matched_terms:
                matched_terms = expanded_hits[:4]
            snippets = []
            for term in matched_terms:
                if any(term in snippet.lower() for snippet in snippets):
                    continue
                pos = lowered.find(term)
                if pos < 0:
                    continue
                start = max(0, pos - 75)
                if len(text) > 310:
                    start = min(start, len(text) - 310)
                snippets.append(text[start:start + 310])
                if len(snippets) == 3:
                    break
            if not snippets:
                snippets.append(text[:310])
            result = {
                'id': n['id'],
                'type': n['type'],
                'path': n['path'],
                'title': n['title'],
                'authority': n.get('authority', 'canonical'),
                'status': n.get('status', 'unknown'),
                'score': round(score, 5),
                'matched_terms': matched_terms,
                'excerpt': snippets[0],
            }
            if expanded_hits:
                result['expanded_terms'] = expanded_hits[:6]
            if len(snippets) > 1:
                result['excerpts'] = snippets
            scored.append(result)
    scored.sort(key=lambda x: (-x['score'], x['id']))
    return scored[:top_k]


def semantic_search(graph: dict, query: str, model_path: str, top_k: int = 6, include_archived: bool = False, include_mirror: bool = False) -> list[dict]:
    """True embedding search, opt-in and *local model only*; no download. No cache in MVP."""
    path = Path(model_path).expanduser().resolve()
    if not path.is_dir():
        raise PMError('--model 必须指向已存在的本地 sentence-transformers 模型目录；不允许使用远程标识')
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        raise PMError('语义检索需要额外的 sentence-transformers；请在受控环境中安装后再用') from None
    try:
        model = SentenceTransformer(str(path), local_files_only=True)
        nodes = [n for n in graph['nodes'] if visible(n, include_archived, include_mirror)]
        if not nodes:
            return []
        chunks = []
        for idx, n in enumerate(nodes):
            content = n['title'] + '\n' + n['text']
            for offset in range(0, min(len(content), 12000), 1000):
                chunks.append((idx, content[offset:offset + 1200]))
        vecs = model.encode([query] + [x[1] for x in chunks], normalize_embeddings=True)
        scores = {}
        for (idx, chunk), vec in zip(chunks, vecs[1:]):
            s = float(sum(float(a) * float(b) for a, b in zip(vecs[0], vec)))
            if idx not in scores or s > scores[idx][0]:
                scores[idx] = (s, chunk)
        result = []
        for idx, (s, chunk) in scores.items():
            n = nodes[idx]
            result.append({
                'id': n['id'],
                'type': n['type'],
                'path': n['path'],
                'title': n['title'],
                'authority': n.get('authority', 'canonical'),
                'status': n.get('status', 'unknown'),
                'score': round(s, 5),
                'excerpt': chunk[:300],
            })
        return sorted(result, key=lambda x: (-x['score'], x['id']))[:top_k]
    except (OSError, ValueError, RuntimeError) as e:
        raise PMError(f'本地嵌入模型运行失败：{type(e).__name__}: {e}') from None
