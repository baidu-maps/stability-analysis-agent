"""Bounded, lexical read/write neighbourhood for the first fast-mode prompt.

Candidates are source facts, never proof of dispatch, aliasing or concurrency.
No repository symbol index or model call is used.
"""
import os
import re
import time
from pathlib import Path

from core.intelligence.scope.source_candidates import SourceCandidates
from core.intelligence.coding.code_request_executor import _read_definition

_SYMBOL = re.compile(r'([A-Za-z_]\w*(?:::[~\w]+)*)\s*\(')
_CONTROL = {'if', 'for', 'while', 'switch', 'catch', 'return', 'sizeof', 'static_cast', 'dynamic_cast'}
_MEMBER = re.compile(r'\bm_\w+\b')
_LOCK = re.compile(r'(?i)mutex|scopedlock|lockguard|lock_guard|uniquelock|unique_lock')


def _text(rec):
    return '\n'.join(rec['node'].get('snippet') or [])


def _name(rec):
    matches = _SYMBOL.findall(rec['node'].get('signature', ''))
    return matches[0] if matches else ''


def prioritize_source(records, roots, *, max_chars=16000, max_functions=16,
                      seconds=5.0):
    """Return whole functions and an audit; budgets include existing source.

    Expand only from crash/getter evidence, then same-field writers and two
    caller hops. Short-name/field matches remain explicitly unverified.
    """
    started = time.monotonic()
    deadline = started + max(0, seconds)
    seeds = [r for r in records if set(r.get('tags', ())) &
             {'崩溃函数', '崩溃行被调', '参数求值被调'}]
    pool = list(records)
    reasons = {id(r): '崩溃点/直接被调' for r in seeds}
    ranks = {id(r): 0 for r in seeds}
    anchors = list(dict.fromkeys(r['node'].get('file', '') for r in seeds + records))
    anchors = [p for p in anchors if p]
    files_read = 0
    # Filename/include discovery only. Read and definition counts are bounded.
    discovery = SourceCandidates(roots)
    candidates = discovery.related('', anchors[:2]) if roots and seeds and seconds > 0 else []
    candidates = list(dict.fromkeys(candidates[:8] + anchors[2:30] + candidates[8:])) if candidates else []
    seed_stems = {Path(p).stem for p in anchors[:2]}
    lock_files = {r['node'].get('file') for r in records if _LOCK.search(_text(r))}
    candidates.sort(key=lambda p: (0 if Path(p).stem in seed_stems else 1 if p in lock_files else 2))
    allowed = [Path(p).resolve() for p in roots]
    seen = {(str(r['node'].get('file')), r['node'].get('snippet_start_line')) for r in pool}
    definitions = 0
    for file in candidates[:60]:
        if time.monotonic() >= deadline or definitions >= 800:
            break
        path = Path(file).resolve()
        if not any(root == path or root in path.parents for root in allowed):
            continue
        try:
            if path.stat().st_size > 1024 * 1024:
                continue
            lines = path.read_text(encoding='utf-8', errors='ignore').splitlines()
        except OSError:
            continue
        files_read += 1
        file_definitions = 0
        for line, source in enumerate(lines, 1):
            if time.monotonic() >= deadline or definitions >= 800:
                break
            match = _SYMBOL.search(source)
            if not match:
                continue
            symbol = match.group(1)
            if symbol in _CONTROL or (str(path), line) in seen:
                continue
            # Ignore ordinary calls before invoking the bounded body extractor.
            prefix = source[:match.start()].strip()
            if not prefix or re.search(r'[;={}().]|->|\b(return|if|while|new)\b', prefix):
                continue
            body = _read_definition(str(path), line, symbol, 'function')
            if not body:
                continue
            definitions += 1
            file_definitions += 1
            if file_definitions > 120:
                break
            seen.add((str(path), line))
            pool.append({'node': {'id': '%s:%s' % (path, line), 'type': 'function',
                                 'file': str(path), 'line': line, 'snippet_start_line': line,
                                 'signature': body.split('{', 1)[0].strip(),
                                 'snippet': body.splitlines()},
                         'norm_id': '%s:%s' % (path, line), 'tags': set(), 'priority': 9})
    # Accessors expose the member behind the crash expression. Two hops only.
    frontier = seeds
    for _ in range(2):
        calls = set()
        for rec in frontier:
            calls.update(n.split('::')[-1] for n in _SYMBOL.findall(_text(rec).split('{', 1)[-1])
                         if n.split('::')[-1].startswith(('get', 'Get', 'read', 'Read')))
        frontier = [r for r in pool if id(r) not in ranks and _name(r).split('::')[-1] in calls]
        for rec in frontier:
            ranks[id(rec)] = 1
            reasons[id(rec)] = '读取入口候选（短符号匹配，归属待验证）'
    readers = [r for r in pool if id(r) in ranks]
    leaf_members = {m for r in readers if re.search(r'\breturn\s+m_\w+\s*;', _text(r))
                    for m in _MEMBER.findall(_text(r)) if not _LOCK.search(m)}
    # Ignore lock fields themselves: their assignment is not a data write.
    members = {m for r in readers for m in _MEMBER.findall(_text(r)) if not _LOCK.search(m)}
    for rec in pool:
        if id(rec) in ranks:
            continue
        body = _text(rec)
        writes = [m for m in members if re.search(
            r'\b' + re.escape(m) + r'\s*(?:=(?!=)|\.(?:reset|swap|clear|erase|insert|push_back|emplace\w*)\s*\()', body)]
        if writes:
            ranks[id(rec)] = 2 if not leaf_members or leaf_members.intersection(writes) else 5
            reasons[id(rec)] = '同名成员写候选（对象归属/别名待验证）: ' + ', '.join(sorted(writes))
    crash_owners = {_name(r).rsplit('::', 1)[0] for r in seeds if '::' in _name(r)}
    seed_names = {_name(r).split('::')[-1] for r in seeds}
    for rec in records:
        name = _name(rec)
        if (id(rec) not in ranks and '::' in name and name.rsplit('::', 1)[0] in crash_owners
                and seed_names.intersection(_SYMBOL.findall(_text(rec).split('{', 1)[-1]))):
            ranks[id(rec)] = 1
            reasons[id(rec)] = '崩溃入口的同类直接调用方候选'
    writer_callers = set()
    writer_names = {_name(r).split('::')[-1] for r in pool if ranks.get(id(r)) == 2}
    frontier = [r for r in pool if ranks.get(id(r), 9) <= 2]
    for _ in range(2):
        names = {_name(r).split('::')[-1] for r in frontier} - {''} - _CONTROL
        frontier = [r for r in pool if id(r) not in ranks and names.intersection(
            n.split('::')[-1] for n in _SYMBOL.findall(_text(r).split('{', 1)[-1]))]
        next_writer_names = set()
        for rec in frontier:
            called = {n.split('::')[-1] for n in _SYMBOL.findall(_text(rec).split('{', 1)[-1])}
            is_writer_caller = bool(writer_names.intersection(called))
            ranks[id(rec)] = 3 if is_writer_caller else 4
            if is_writer_caller:
                writer_callers.add(id(rec))
                next_writer_names.add(_name(rec).split('::')[-1])
            reasons[id(rec)] = '调用方候选（检查完整作用域、锁顺序及递归加锁）'
        writer_names.update(next_writer_names)
    locked_stack = [r for r in records if '::' in _name(r) and _LOCK.search(_text(r))]
    def proximity(rec):
        parts = Path(rec['node'].get('file', '')).resolve().parts
        return max((len(os.path.commonpath([str(Path(*parts)), str(Path(p).resolve())]).split('/'))
                    for p in anchors[:2]), default=0)
    nearest = max((proximity(r) for r in locked_stack), default=0)
    near_locked = [r for r in locked_stack if proximity(r) == nearest]
    stack_owners = {_name(r).rsplit('::', 1)[0] for r in near_locked}
    sync_entry_names = set()
    for rec in pool:
        name = _name(rec)
        if ('::' in name and name.rsplit('::', 1)[0] in stack_owners
                and name.split('::')[-1] in writer_names and _LOCK.search(_text(rec))):
            ranks[id(rec)] = 3
            writer_callers.add(id(rec))
            sync_entry_names.add(name.split('::')[-1])
            reasons[id(rec)] = '栈上类的同名同步入口候选（虚调用链待验证）'
    for rec in near_locked:
        if _LOCK.search(_text(rec)) and set(rec.get('tags', ())) & {'栈序保留', '调用链', '堆栈帧'}:
            ranks[id(rec)] = min(ranks.get(id(rec), 9), 3)
            reasons[id(rec)] = '栈上同步作用域（核对锁覆盖）'
    scope_dependencies = set()
    for parent in near_locked:
        owner = _name(parent).rsplit('::', 1)[0]
        calls = set(_SYMBOL.findall(_text(parent).split('{', 1)[-1]))
        for rec in pool:
            name = _name(rec)
            if ('::' in name and name.rsplit('::', 1)[0] == owner
                    and name.split('::')[-1] in calls and len(_text(rec)) <= 3000):
                ranks[id(rec)] = min(ranks.get(id(rec), 9), 3)
                scope_dependencies.add(id(rec))
                reasons[id(rec)] = '同步入口的同类被调候选（核对锁嵌套与释放边界）'
    # Relevant source first; cost breaks ties, not relevance. Do not let a
    # large distant stack frame crowd out the read/write pair.
    original_ids = {id(r) for r in records}
    eligible = [r for r in pool if id(r) in ranks or id(r) in original_ids]
    near_ids = {id(r) for r in near_locked}
    sync_counts = {name: sum(_name(r).split('::')[-1] == name and ranks.get(id(r)) == 3 for r in eligible)
                   for name in sync_entry_names}
    def scope_rank(rec):
        if id(rec) in scope_dependencies:
            return 0
        if id(rec) in near_ids:
            return 1
        short = _name(rec).split('::')[-1]
        if short in sync_counts:
            return 2 + sync_counts[short]
        return 20 if id(rec) in writer_callers else 21
    eligible.sort(key=lambda r: (ranks.get(id(r), 6), scope_rank(r), len(_text(r)), _name(r)))
    selected, omitted, used, seen_body = [], [], 0, set()
    for rec in eligible:
        body = _text(rec)
        key = (rec['node'].get('file'), re.sub(r'\s+', '', rec['node'].get('signature', '').rstrip('{').strip()))
        if not body or key in seen_body:
            continue
        seen_body.add(key)
        cost = len(body) + len(rec['node'].get('signature', '')) + len(rec['node'].get('file', '')) + 180
        if len(selected) >= max_functions or used + cost > max_chars:
            omitted.append(_name(rec))
            continue
        out = dict(rec)
        out['evidence_priority'] = ranks.get(id(rec), 6)
        out['evidence_reason'] = reasons.get(id(rec), '其它栈帧/上下文')
        selected.append(out)
        used += cost
    return selected, {'elapsed_seconds': round(time.monotonic()-started, 3),
                      'files_read': files_read, 'definitions_read': definitions,
                      'discovery_status': discovery.status, 'budget_exhausted': time.monotonic() >= deadline or definitions >= 800,
                      'estimated_chars': used, 'max_chars': max_chars,
                      'selected': [_name(r) for r in selected], 'omitted': omitted,
                      'locations': [{'file': r['node'].get('file'), 'symbol': _name(r),
                                     'line': r['node'].get('snippet_start_line') or r['node'].get('line'),
                                     'priority': r['evidence_priority']} for r in selected],
                      'members': sorted(members)}
