"""Coerce the tool arguments live models actually send into the schemas we validate.

The harness still rejects anything that does not fit after this pass. This only
repairs the mismatches seen in real runs: extra read arguments, questions sent as
one string, roadmap tasks carrying status or `dependencies`, and blank cell fields.
"""
import json
import re

from agents.tools import REGISTRY

_CELL_TOOLS = {'insert_code_cell', 'insert_markdown_cell', 'replace_cell_source'}
_TASK_FIELDS = ('key', 'title', 'acceptance_criteria', 'depends_on')


def question_lines(value):
    if isinstance(value, list):
        lines = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        return lines[:6]
    if not isinstance(value, str):
        return []
    text = value.strip()
    if text.startswith('['):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, list):
            return question_lines(parsed)
    parts = re.split(r'\n+|(?<=\?)\s+(?=\d+[\).\]:])', text)
    cleaned = []
    for part in parts:
        part = re.sub(r'^\s*(?:\d+[\).\]:]|[-*])\s*', '', part).strip()
        if part:
            cleaned.append(part[:500])
    return (cleaned or ([text[:500]] if text else []))[:6]


def _key(title, used):
    slug = re.sub(r'[^A-Za-z0-9]+', '-', str(title)).strip('-').lower()[:32] or 'task'
    candidate, number = slug, 2
    while candidate in used or not candidate:
        candidate = f'{slug}-{number}'[:40]
        number += 1
    used.add(candidate)
    return candidate


def _tasks(raw):
    tasks = raw.get('tasks')
    if isinstance(tasks, str):
        try:
            tasks = json.loads(tasks)
        except ValueError:
            return raw
    if not isinstance(tasks, list):
        return raw
    used, cleaned = set(), []
    for task in tasks:
        if isinstance(task, str):
            try:
                task = json.loads(task)
            except ValueError:
                continue
        if not isinstance(task, dict):
            continue
        item = dict(task)
        if 'depends_on' not in item and 'dependencies' in item:
            item['depends_on'] = item.pop('dependencies')
        item.pop('dependencies', None)
        criteria = item.get('acceptance_criteria')
        if isinstance(criteria, str) and criteria.strip():
            item['acceptance_criteria'] = [criteria.strip()]
        if not item.get('key'):
            item['key'] = _key(item.get('title') or 'task', used)
        else:
            used.add(str(item['key']))
        cleaned.append({field: item[field] for field in _TASK_FIELDS if field in item})
    raw['tasks'] = cleaned
    return raw


def normalize_arguments(name, raw):
    if not isinstance(raw, dict):
        return raw
    tool = REGISTRY.get(name)
    if tool is None:
        return raw
    if tool.args.__name__ == 'NoArgs':
        return {}
    raw = dict(raw)
    if name == 'ask_owner' and 'questions' in raw and not isinstance(raw['questions'], list):
        raw['questions'] = question_lines(raw['questions'])
    if name == 'propose_roadmap':
        raw = _tasks(raw)
    if name in _CELL_TOOLS:
        if not isinstance(raw.get('explanation'), str) or not raw['explanation'].strip():
            raw['explanation'] = 'Fits the assigned task.'
        if raw.get('after_cell_id') == '':
            raw.pop('after_cell_id', None)
    return raw
