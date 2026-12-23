"""Deterministic, rule-based demo provider. It is not an LLM.

It lets the Home Coordinator journey run end to end without credentials:
- an owner message that states an intent ("want to", "create", "set up",
  "analyze", "understand", "forecast", "explore") becomes one
  create_project_notebook proposal named from the message's key words;
- any other message gets a short discussion reply and a question;
- after a tool result it reports the success, denial or conflict summary.

It reads only the unfenced owner message (the last "Owner message:" section the
harness appends) and tool results; fenced workspace/conversation data is ignored.

Notebook Coordinator runs (system prompt contains "Role: Notebook Coordinator")
take a separate branch; rules apply in this order:
1. after a propose_roadmap result: report saved / denied / not saved;
2. a planning request when the context says "Project: none" (outside fences) is
   refused honestly: planning needs a project;
3. a planning request ("plan", "roadmap", "step(s)", "break down") becomes one
   propose_roadmap call: the Markov chain tasks when "markov" appears in the
   message or context, otherwise a generic three-task plan; an existing roadmap
   is revised by reusing its task IDs as keys and appending new tasks;
4. a status request ("status", "left", "blocked", "progress", "done") calls
   read_roadmap and lists task states taken only from that tool result;
5. anything else gets a short reply naming the notebook's cell count and revision.

Phase 4D Stage 1 adds two Notebook Coordinator behaviours:
- kickoff runs (the trusted system prompt contains "Kickoff run:") call ask_owner
  once and stop. They do not propose a roadmap and they do not choose a dataset.
  Questions name the purpose's subject, ask whether a dataset or libraries are
  needed, and list files already in the notebook folder;
- a later owner answer proposes a roadmap only when it names the goal and either
  "no dataset" or a file in that folder, or says to plan now, or six question
  rounds have already been asked. Otherwise the coordinator asks again;
- a propose_roadmap result with reason change_note does not report success. It
  proposes the plan again with the note. An empty approval is what saves it.

Phase 4D Stage 2:
- Coding Agent runs (system prompt contains "Role: Coding Agent") propose one
  insert_code_cell with pure-Python Markov code chosen by the task title (matrix,
  simulate, stationary, convergence; a small generic cell otherwise; the title
  never enters the code), then execute_cell on the inserted cell, then a short
  report (the harness appends receipt facts). On an applied error receipt it
  proposes one replace_cell_source repair of that cell and runs it again; a
  denial or conflict is reported honestly as "nothing ran". A stale proposal the owner
  sends back with Re-propose is re-read (read_notebook) and proposed again once; a
  second stale conflict is reported honestly.
- Phase 4D-B: an applied error receipt whose output names a missing module
  ("No module named 'x'") gets one install_packages proposal for that module; after a
  succeeded install the same cell is re-run with execute_cell; a denied, failed or
  uncertain install is reported honestly and never re-proposed. A task title naming
  europa_test_pkg gets a cell importing that offline test package.
- Notebook Coordinator: "assign"/"start" (outside an open-questions answer)
  proposes delegate_task for the first task whose dependencies are completed.
"""
import json
import re
import uuid

from agents.providers import ModelResponse, Provider, ToolCallRequest

LABEL = 'Deterministic demo provider (not an LLM)'
MARKER = 'Owner message:\n'
INTENT = re.compile(r'\b(want(?:s|ed)? to|create|set ?up|analy[sz]e|understand|forecast|explore)\b', re.IGNORECASE)
# Filler words dropped when deriving a project name from the owner's objective.
STOPWORDS = frozenset('''
a about an and any are as at be been build by can could do does for from get go have help how i i'd i'm in
into is it its just learn let like make me more my of on or our please quick quickly really set setup simple
basic some something that the their them then these this those to try up us use using want wants wanted
we what when where which while who why will with would you your new notebook project analysis analyze analyse
understand forecast explore create small little few data
'''.split())
MAX_WORDS = 4


def owner_message(messages):
    """The trusted owner text: everything after the last harness marker."""
    user = next((m['content'] for m in reversed(messages) if m['role'] == 'user'), '') or ''
    return user.rpartition(MARKER)[2].strip() if MARKER in user else user.strip()


def key_words(text):
    words = re.findall(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?", text)
    return [w for w in words if w.lower() not in STOPWORDS and "'" not in w]


def proposal_names(text):
    """Return (project_name, notebook_name) or None when no name can be derived."""
    match = None
    for match in INTENT.finditer(text):
        pass
    tail = text[match.end():] if match else text
    words = key_words(tail) or key_words(text)
    if not words:
        return None
    words = words[:MAX_WORDS]
    project = ' '.join(w if w.isupper() and len(w) > 1 else w[:1].upper() + w[1:].lower() for w in words)[:80].strip()
    slug = '-'.join(w.lower() for w in words)[:74].strip('-')
    if not project or not slug:
        return None
    return project, f'{slug}.ipynb'


def _result(messages):
    """The tool result the model must answer, if the conversation ends with one."""
    if not messages or messages[-1]['role'] != 'tool':
        return None
    try:
        payload = json.loads(messages[-1]['content'])
    except (TypeError, ValueError):
        return {'status': 'error', 'summary': 'The tool returned an unreadable result.'}
    return payload if isinstance(payload, dict) else {'status': 'error', 'summary': str(payload)}


def report(result):
    status, summary = result.get('status', 'ok'), (result.get('summary') or '').strip()
    if status == 'ok':
        return f'{summary}. Use Open notebook to start working in it.' if summary.startswith('Created ') else summary or 'Done.'
    if status == 'denied':
        return 'Understood, you denied the proposal. Nothing was created. Tell me if you want a different name or approach.'
    if status in {'expired', 'cancelled'}:
        return f'The proposal {status} before it was approved. Nothing was created.'
    if status == 'conflict':
        return f'I could not create it: {summary} Nothing was overwritten. Choose another name and I will propose again.'
    return f'The action did not complete ({status}): {summary} Nothing else was attempted.'


# --------------------------------------------------------------------------- Notebook Coordinator branch

NOTEBOOK_ROLE = 'Role: Notebook Coordinator'
PLAN = re.compile(r'\b(plan|roadmap|steps?|break down)', re.IGNORECASE)
STATUS = re.compile(r'\b(status|left|blocked|progress|done)\b', re.IGNORECASE)
FENCE = re.compile(r'<untrusted source="([^"]*)">\n(.*?)\n</untrusted>', re.DOTALL)
MARKOV_TASKS = (
    ('matrix', 'Define a transition matrix', 'A square transition matrix whose rows sum to 1 is defined'),
    ('simulate', 'Simulate transitions', 'A sequence of states is simulated from the matrix'),
    ('stationary', 'Estimate the stationary distribution', 'The stationary distribution is computed and compared with the simulation'),
    ('convergence', 'Visualize convergence', 'A plot shows state frequencies converging to the stationary distribution'),
)
GENERIC_TASKS = (
    ('inspect', 'Inspect the data', 'The data source, shape and columns are described'),
    ('explore', 'Explore key relationships', 'Key relationships are shown with summaries or plots'),
    ('summarize', 'Summarize findings', 'Findings are summarized in a Markdown cell'),
)
STEP_PREFIX = re.compile(r'^(?:please\s+)?(?:add|include|append)\s+(?:a|an|another|one more)?\s*(?:new\s+)?'
                         r'(?:step|task)s?\s*(?:to\s+|for\s+|that\s+)?', re.IGNORECASE)


def _system(messages):
    return next((m['content'] or '' for m in messages if m['role'] == 'system'), '')


def _context(messages):
    """The harness-assembled context (everything before the owner message)."""
    user = next((m['content'] for m in messages if m['role'] == 'user'), '') or ''
    return user.rpartition(MARKER)[0] if MARKER in user else ''


def _fenced(context, label):
    return next((body for source, body in FENCE.findall(context) if source == label), None)


def _unfenced(context):
    return FENCE.sub('', context)


def _last_tool(messages):
    """Name of the tool whose result ends the conversation."""
    call_id = messages[-1].get('tool_call_id')
    for message in reversed(messages):
        for item in message.get('tool_calls') or []:
            if item['id'] == call_id:
                return item['name']
    return None


def _call(name, content, arguments=None):
    return ModelResponse(content=content, finish_reason='tool_calls', tool_calls=[
        ToolCallRequest(id='demo_' + uuid.uuid4().hex[:12], name=name, arguments=json.dumps(arguments or {}))])


def _step_title(text):
    title = STEP_PREFIX.sub('', text.strip()).strip().rstrip('.!?').strip()
    return (title[:1].upper() + title[1:])[:200] if title else 'Next step'


def plan_arguments(text, context, roadmap):
    """propose_roadmap arguments: a new plan, or a revision of `roadmap` (a roadmap view)."""
    template = MARKOV_TASKS if 'markov' in (text + context).lower() else GENERIC_TASKS
    existing = (roadmap or {}).get('tasks') or []
    ids = {t['task_id'] for t in existing}
    tasks = [{'key': t['task_id'], 'title': t['title'], 'acceptance_criteria': t['acceptance_criteria'],
              'depends_on': [d for d in t['dependencies'] if d in ids]} for t in existing]
    titles = {t['title'].casefold() for t in existing}
    new = [(key, title, [criterion]) for key, title, criterion in template if title.casefold() not in titles]
    if existing and not new:
        title = _step_title(text)
        new = [('step', title, [f'The notebook shows the result of: {title}'])]
    previous = tasks[-1]['key'] if tasks else None
    for key, title, criteria in new:
        while key in ids: key += '-n'
        ids.add(key)
        tasks.append({'key': key, 'title': title, 'acceptance_criteria': criteria,
                      'depends_on': [previous] if previous else []})
        previous = key
    objective = roadmap['objective'] if roadmap else (text.strip()[:2000] or 'Plan the work in this notebook')
    return {'objective': objective, 'tasks': tasks, 'rationale': 'Deterministic demo plan (not an LLM).'}, len(existing), len(new)


def _propose(text, context, roadmap):
    arguments, kept, added = plan_arguments(text, context, roadmap)
    if roadmap:
        note = (f'I propose revising the roadmap: keep its {kept} existing tasks and add {added}. '
                'Please review the plan; nothing is saved until you approve it.')
    else:
        note = (f'I propose a roadmap with {added} tasks: ' + ' → '.join(t['title'] for t in arguments['tasks'])
                + '. Please review the plan; nothing is saved until you approve it.')
    return _call('propose_roadmap', note, arguments)


def revise_from_note(previous, note):
    """A new proposal. The approved binding is not edited."""
    base = dict(previous or {})
    tasks = [dict(task) for task in base.get('tasks') or []]
    keys = {task.get('key') for task in tasks}
    key = 'change'
    while key in keys:
        key += '-n'
    previous_key = tasks[-1]['key'] if tasks else None
    tasks.append({'key': key, 'title': clip_title(f"Apply the owner's change: {note}"),
                  'acceptance_criteria': [clip_title(f'The plan reflects: {note}')],
                  'depends_on': [previous_key] if previous_key else []})
    base['tasks'] = tasks
    base['packages'] = list(base.get('packages') or [])
    base['rationale'] = clip_title(f'Owner change note: {note}', 2000)
    base.setdefault('objective', 'Plan the work in this notebook')
    return base


def plan_report(result):
    status, summary = result.get('status', 'ok'), (result.get('summary') or '').strip()
    if status == 'ok':
        counted = re.search(r'with (\d+) tasks', summary)
        count = counted.group(1) if counted else len(((result.get('data') or {}).get('tasks')) or [])
        return f'Saved the roadmap with {count} tasks. Accept tasks in the Roadmap panel as you verify them.'
    if status == 'denied':
        return 'No plan was saved.'
    return f'The plan was not saved: {summary}'


def status_report(result):
    """Task states quoted only from a read_roadmap result."""
    if result.get('status', 'ok') != 'ok':
        return f"I could not read the roadmap: {(result.get('summary') or '').strip()}"
    data = result.get('data') or {}
    if data.get('project_id') is None:
        return 'This notebook is not in a project, so it has no roadmap. Planning needs a project.'
    roadmap = data.get('roadmap')
    if not roadmap:
        return 'There is no roadmap for this notebook yet. Ask me to plan it and I will propose one for your approval.'
    tasks = roadmap.get('tasks') or []
    by_id = {t['task_id']: t for t in tasks}
    lines = [f"Roadmap revision {roadmap['revision']} ({roadmap['progress']:g}% complete):"]
    for task in tasks:
        line = f"- {task['title']}: {task['status'].replace('_', ' ')}"
        if task.get('explanation'): line += f" ({task['explanation']})"
        waiting = [by_id[d]['title'] for d in task['dependencies'] if d in by_id and by_id[d]['status'] != 'completed']
        if task['status'] not in {'completed', 'cancelled'} and waiting:
            line += ' — waits for ' + ', '.join(waiting)
        lines.append(line)
    lines.append('Only tasks marked completed in the roadmap are done. You accept work in the Roadmap panel.')
    return '\n'.join(lines)


# --------------------------------------------------------------------------- Phase 4D kickoff and answers

KICKOFF_ROLE = 'Kickoff run:'
KICKOFF_TEXT = re.compile(r"^Kickoff for a new notebook\. Owner's purpose:\s*(.*)$", re.DOTALL)
PURPOSE_PREFIX = re.compile(r'^\s*owner objective:\s*', re.IGNORECASE)


def subject(purpose):
    """The purpose's key subject in the owner's own words, e.g. 'Markov chain'."""
    text = PURPOSE_PREFIX.sub('', purpose)
    match = None
    for match in INTENT.finditer(text):
        pass
    words = key_words(text[match.end():] if match else text) or key_words(text)
    return ' '.join(words[:MAX_WORDS]) or 'this notebook'


def notebook_files(context):
    """File names in the fenced notebook-directory listing. Empty when it is missing."""
    body = _fenced(context, 'notebook-directory')
    try:
        data = json.loads(body) if body else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        return []
    return [item['name'] for item in data.get('entries') or []
            if isinstance(item, dict) and item.get('type') == 'file' and isinstance(item.get('name'), str)]


def kickoff_questions(purpose, files=()):
    topic = subject(purpose)
    listed = ', '.join(files) if files else 'none yet'
    return [f'What do you want done with the {topic}, and how will you know it succeeded?',
            'Does this need a dataset, extra libraries, both, or neither?',
            f'If it needs a dataset, which file already in this notebook folder should be used? '
            f'Files here: {listed}. I will not choose or assume a dataset, and I will not download a substitute.']


def no_data_file(files):
    """True when the notebook folder holds nothing but notebooks: the owner may need to upload a dataset."""
    return not any(not name.lower().endswith('.ipynb') for name in files)


def question_rounds(context):
    return sum(1 for item in _history(context) if isinstance(item, dict) and item.get('needs_input'))


def ready_to_plan(text, files):
    """True when the owner named a goal and either no dataset or a file in the folder, or said to plan now."""
    lowered = ' '.join((text or '').lower().split())
    if 'plan now' in lowered:
        return True
    names_file = any(name.lower() in lowered for name in files if name)
    no_dataset = 'no dataset' in lowered or 'no data file' in lowered or 'without a dataset' in lowered
    has_goal = len(lowered.split()) >= 4
    return has_goal and (names_file or no_dataset)


def _history(context):
    """The fenced conversation history, or [] when it is missing or truncated."""
    body = next((body for source, body in FENCE.findall(context) if source.startswith('conversation:')), None)
    try:
        items = json.loads(body) if body else []
    except ValueError:
        return []
    return items if isinstance(items, list) else []


def open_questions(context):
    """True when the newest needs_input coordinator message has no owner message after it
    other than the current one (the last entry), i.e. the owner is answering it now."""
    history = _history(context)
    for index in range(len(history) - 1, -1, -1):
        item = history[index] if isinstance(history[index], dict) else {}
        if item.get('author') == 'coordinator' and item.get('needs_input'):
            later = [x for x in history[index + 1:] if isinstance(x, dict) and x.get('author') == 'user']
            return len(later) == 1
    return False


def answer_arguments(text, context, roadmap):
    """A revision (or a fresh draft when nothing was saved) that incorporates the answer."""
    answer = ' '.join(text.split())
    title = clip_title(f'Use your answer: {answer}')
    if roadmap:
        arguments, kept, _ = plan_arguments('', '', roadmap)
        arguments['tasks'] = arguments['tasks'][:kept]
    else:
        arguments, kept, _ = plan_arguments(text, context, None)
        arguments['objective'] = clip_title(f'Plan for: {answer}', 2000)
    keys = {t['key'] for t in arguments['tasks']}
    key = 'answer'
    while key in keys: key += '-n'
    previous = arguments['tasks'][-1]['key'] if arguments['tasks'] else None
    arguments['tasks'].append({'key': key, 'title': title, 'acceptance_criteria': [clip_title(f'The notebook reflects the owner answer: {answer}')],
                               'depends_on': [previous] if previous else []})
    arguments['rationale'] = 'Deterministic demo revision from the owner answer (not an LLM).'
    return arguments


def clip_title(text, limit=200):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def _answer_proposal(text, context, roadmap):
    arguments = answer_arguments(text, context, roadmap)
    verb = 'revising the roadmap' if roadmap else 'a draft roadmap'
    return _call('propose_roadmap', f'Thanks. I propose {verb} that adds a task for your answer. '
                 'Please review the plan; nothing is saved until you approve it.', arguments)


def _roadmap_from_context(context):
    """(found, roadmap view or None). found=False means the fenced roadmap was unreadable."""
    fenced = _fenced(context, 'roadmap')
    if fenced is None or fenced == 'No roadmap yet.':
        return True, None
    try:
        roadmap = json.loads(fenced)
    except ValueError:
        return False, None
    return True, roadmap if isinstance(roadmap, dict) else None


def kickoff_turn(messages, available, text, context, standalone):
    purpose = (KICKOFF_TEXT.match(text) or [None, text])[1].strip()
    result = _result(messages)
    if result is None:
        if 'ask_owner' not in available:
            return ModelResponse(content='The notebook is ready. Tell me what you want to do first.', finish_reason='stop')
        files = notebook_files(context)
        return _call('ask_owner', 'A few questions before we start. I will not choose a dataset.', {
            'preamble': f'Before we start on the {subject(purpose)}, a few questions:',
            'questions': kickoff_questions(purpose, files), 'request_upload': no_data_file(files)})
    tool = _last_tool(messages)
    if tool == 'ask_owner':
        if standalone or 'propose_roadmap' not in available:
            return ModelResponse(finish_reason='stop', content=(
                'Please answer the questions above. Planning needs a project, and this notebook is not in one, so I did not draft a roadmap.'))
        return ModelResponse(finish_reason='stop', content=(
            'Please answer the questions above. I will not choose a dataset or propose a plan until you answer.'))
    return ModelResponse(content='Please answer the questions above.', finish_reason='stop')


# --------------------------------------------------------------------------- Phase 4D Stage 2: Coding Agent

CODING_ROLE = 'Role: Coding Agent'
ASSIGN = re.compile(r'\b(assign|start)\b', re.IGNORECASE)
MATRIX = 'P = [[0.9, 0.1], [0.5, 0.5]]\n'
STEP = 'pi = [sum(pi[i] * P[i][j] for i in range(2)) for j in range(2)]\n'
CODE = (
    ('matrix', MATRIX + "for state, row in zip(['A', 'B'], P):\n    print(f'{state}: row sum = {sum(row)}')\n"),
    ('simulat', 'import random\n\nrandom.seed(7)\n' + MATRIX + 'state, visits = 0, [0, 0]\nfor _ in range(10000):\n'
                '    visits[state] += 1\n    state = 0 if random.random() < P[state][0] else 1\n'
                "print('visit frequencies:', [round(v / sum(visits), 3) for v in visits])\n"),
    ('stationary', MATRIX + 'pi = [0.5, 0.5]\nfor _ in range(100):\n    ' + STEP
                   + "print('stationary distribution:', [round(p, 4) for p in pi])\n"),
    ('converg', MATRIX + 'target = [5 / 6, 1 / 6]\npi = [1.0, 0.0]\nfor step in range(1, 11):\n    ' + STEP
                + '    gap = max(abs(a - b) for a, b in zip(pi, target))\n'
                + "    print(f'step {step}: gap = {gap:.4f}')\n"),
)
GENERIC_CODE = "values = [1, 2, 3]\nprint('sum =', sum(values))\n"
# Phase 4D-B: a task naming the offline test package imports it (ModuleNotFoundError until installed).
PACKAGE_CODE = 'import europa_test_pkg\nprint(europa_test_pkg.VALUE)\n'
MISSING = re.compile(r"(?:ModuleNotFoundError|ImportError): No module named '([A-Za-z0-9_]+)")


def task_code(title):
    """Task-specific Markov code chosen by title; the title itself never enters the code."""
    lowered = (title or '').lower()
    if 'europa_test_pkg' in lowered:
        return PACKAGE_CODE
    return next((code for key, code in CODE if key in lowered), GENERIC_CODE)


def _task_title(messages):
    user = next((m['content'] for m in messages if m['role'] == 'user'), '') or ''
    body = _fenced(user, 'coordinator-instructions') or ''
    match = re.match(r'Task [^:]+: (.*)', body)
    return match.group(1).strip() if match else ''


def _calls_made(messages, name):
    return [c for m in messages for c in (m.get('tool_calls') or []) if c['name'] == name]


def coding_report(result, what):
    status, summary = result.get('status', 'ok'), (result.get('summary') or '').strip()
    if status == 'denied':
        return f'You denied the {what}, so nothing ran. Nothing else was attempted.'
    if status in {'expired', 'cancelled'}:
        return f'The {what} {status} before approval, so nothing ran.'
    if status == 'conflict':
        return f'The {what} hit a conflict: {summary} Nothing was overwritten and nothing ran.'
    return f'The {what} did not complete ({status}): {summary}'


STALE = 'The notebook changed since this was proposed. Re-read it and propose again.'


def _stale_calls(messages):
    """The proposals the owner sent back with Re-propose (stale notebook revision), oldest first."""
    calls = {c['id']: c for m in messages for c in (m.get('tool_calls') or [])}
    found = []
    for message in messages:
        if message['role'] == 'tool':
            try:
                payload = json.loads(message['content'])
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict) and payload.get('summary') == STALE and message.get('tool_call_id') in calls:
                found.append(calls[message['tool_call_id']])
    return found


def coding_turn(messages):
    """Insert a task-specific cell, run it, repair once on an error receipt, then report. A stale
    proposal sent back with Re-propose is re-read and proposed again once."""
    result = _result(messages)
    title = _task_title(messages)
    stale = _stale_calls(messages)
    if result is not None and result.get('summary') == STALE:
        if len(stale) >= 2:
            return ModelResponse(finish_reason='stop', content=(
                'The notebook changed again before my proposal could be approved, so nothing was applied for it. '
                'Assign the task again when the notebook is settled.'))
        return _call('read_notebook', 'The notebook changed; re-reading it before proposing again.')
    if result is not None and _last_tool(messages) == 'read_notebook' and stale:
        again = stale[-1]
        return _call(again['name'], 'Proposing the same change again against the current notebook.', json.loads(again['arguments'] or '{}'))
    if result is None:
        return _call('insert_code_cell', f'I will add a cell for "{title or "this task"}".',
                     {'source': task_code(title), 'explanation': f'Code for the task: {title or "assigned task"}'[:2000]})
    tool = _last_tool(messages)
    data = result.get('data') or {}
    if tool in ('insert_code_cell', 'replace_cell_source'):
        if result.get('status', 'ok') != 'ok' or not data.get('cell_id'):
            return ModelResponse(content=coding_report(result, 'cell edit'), finish_reason='stop')
        return _call('execute_cell', 'Proposing to run the cell.', {'cell_id': data['cell_id'], 'explanation': 'Run the new cell'})
    if tool == 'execute_cell':
        if result.get('status') == 'ok':
            return ModelResponse(content='- Added the cell and ran it.', finish_reason='stop')
        missing = MISSING.search(data.get('output') or '')
        if (data.get('state') == 'applied' and data.get('status') == 'error' and missing
                and not _calls_made(messages, 'install_packages')):
            return _call('install_packages', f'The cell needs the missing package {missing.group(1)}; proposing to install it.', {
                'specs': [missing.group(1)], 'explanation': f'Cell failed: No module named {missing.group(1)!r}'})
        if data.get('state') == 'applied' and data.get('status') == 'error' and not _calls_made(messages, 'replace_cell_source'):
            return _call('replace_cell_source', 'The run failed; proposing one repair of the same cell.', {
                'cell_id': data['cell_id'], 'source': '# Repaired after an error receipt\n' + task_code(title),
                'explanation': 'Repair after the failed run'})
        if data.get('state') == 'applied':
            return ModelResponse(content='- The cell ran but failed; I stopped after one repair.', finish_reason='stop')
        return ModelResponse(content=coding_report(result, 'run'), finish_reason='stop')
    if tool == 'install_packages':
        if result.get('status', 'ok') == 'ok':
            ran = _calls_made(messages, 'execute_cell')
            cell = json.loads(ran[-1]['arguments'] or '{}').get('cell_id') if ran else None
            return _call('execute_cell', 'The package is installed; re-running the same cell.',
                         {'cell_id': cell, 'explanation': 'Re-run after installing the missing package'})
        return ModelResponse(content=coding_report(result, 'package install'), finish_reason='stop')
    return ModelResponse(content=coding_report(result, 'action'), finish_reason='stop')


def _ready_task(roadmap):
    tasks = {t['task_id']: t for t in (roadmap or {}).get('tasks') or []}
    return next((t for t in tasks.values() if t['status'] in ('pending', 'blocked', 'needs_input')
                 and all(tasks.get(d, {}).get('status') == 'completed' for d in t['dependencies'])), None)


def notebook_turn(messages, available):
    text, context = owner_message(messages), _context(messages)
    standalone = 'Project: none' in _unfenced(context)
    if KICKOFF_ROLE in _system(messages):
        return kickoff_turn(messages, available, text, context, standalone)
    answering = (not standalone and 'propose_roadmap' in available and not STATUS.search(text)
                 and open_questions(context))
    if not answering and _result(messages) is None and ASSIGN.search(text) and 'delegate_task' in available and not standalone:
        found, roadmap = _roadmap_from_context(context)
        task = _ready_task(roadmap) if found else None
        if task is None:
            return ModelResponse(finish_reason='stop', content='No roadmap task is ready to assign: each needs its dependencies completed first.')
        return _call('delegate_task', f"I propose assigning \"{task['title']}\" to the Coding Agent. Please review; nothing starts until you approve.",
                     {'task_id': task['task_id'], 'instructions': f"Complete \"{task['title']}\" and meet its acceptance criteria."})
    result = _result(messages)
    if result is not None:
        tool = _last_tool(messages)
        if tool == 'propose_roadmap' and result.get('reason') == 'change_note':
            calls = _calls_made(messages, 'propose_roadmap')
            previous = json.loads(calls[-1]['arguments'] or '{}') if calls else None
            note = result.get('changes') or ''
            return _call('propose_roadmap',
                         'Revising the plan from your note. Nothing is saved until you approve it with an empty note.',
                         revise_from_note(previous, note))
        if tool == 'propose_roadmap':
            return ModelResponse(content=plan_report(result), finish_reason='stop')
        if tool == 'read_roadmap' and answering and result.get('status') == 'ok' and (result.get('data') or {}).get('project_id'):
            return _answer_proposal(text, context, (result.get('data') or {}).get('roadmap'))
        if tool == 'read_roadmap' and PLAN.search(text) and result.get('status') == 'ok' \
                and (result.get('data') or {}).get('project_id') and 'propose_roadmap' in available:
            return _propose(text, context, (result.get('data') or {}).get('roadmap'))
        if tool == 'read_roadmap':
            return ModelResponse(content=status_report(result), finish_reason='stop')
        return ModelResponse(content=(result.get('summary') or 'Done.').strip(), finish_reason='stop')
    if answering:
        files = notebook_files(context)
        if not ready_to_plan(text, files) and question_rounds(context) < 6 and 'ask_owner' in available:
            return _call('ask_owner', 'One more question before a plan. I will not assume a dataset.', {
                'preamble': 'A follow-up before I propose a plan:',
                'questions': kickoff_questions(text, files), 'request_upload': no_data_file(files)})
        found, roadmap = _roadmap_from_context(context)
        if not found:  # Context was truncated: read the authoritative roadmap first.
            return _call('read_roadmap', 'Reading the current roadmap before revising it with your answer.')
        return _answer_proposal(text, context, roadmap)
    if standalone and PLAN.search(text):
        return ModelResponse(finish_reason='stop', content=(
            'Planning needs a project. This notebook is not in a project, so I cannot create a roadmap for it. '
            'Add the notebook to a project and ask again; meanwhile we can still discuss its cells.'))
    if PLAN.search(text) and 'propose_roadmap' in available:
        fenced = _fenced(context, 'roadmap')
        if fenced is None or fenced == 'No roadmap yet.':
            return _propose(text, context, None)
        try:
            roadmap = json.loads(fenced)
        except ValueError:  # Context was truncated: read the authoritative roadmap first.
            return _call('read_roadmap', 'Reading the current roadmap before proposing a revision.')
        return _propose(text, context, roadmap if isinstance(roadmap, dict) else None)
    if STATUS.search(text) and 'read_roadmap' in available:
        return _call('read_roadmap', 'Reading the roadmap.')
    source = next((label for label, _ in FENCE.findall(context) if label.startswith('notebook:')), '')
    revision = source.rpartition('@')[2] or 'unknown'
    count = re.search(r'"cell_count": (\d+)', _fenced(context, source) or '')
    cells = int(count.group(1)) if count else None
    described = (f"This notebook has {cells} cell{'s' if cells != 1 else ''} and is at revision {revision}."
                 if cells is not None else f'This notebook is at revision {revision}.')
    follow = ('It is not in a project, so planning needs a project first.' if standalone
              else 'Ask me to plan next steps or for the roadmap status.')
    return ModelResponse(finish_reason='stop', content=(
        f'{described} {follow} I can discuss it with you, but I cannot edit cells or run code in this phase.'))


class DemoProvider(Provider):
    name, model = 'demo', 'deterministic-demo'
    label = LABEL

    async def complete(self, messages, tools, *, max_tokens):
        if CODING_ROLE in _system(messages):
            return coding_turn(messages)
        if NOTEBOOK_ROLE in _system(messages):
            return notebook_turn(messages, {t['name'] for t in tools})
        result = _result(messages)
        if result is not None:
            return ModelResponse(content=report(result).strip(), finish_reason='stop')
        text = owner_message(messages)
        available = {t['name'] for t in tools}
        names = proposal_names(text) if INTENT.search(text) else None
        if names and 'create_project_notebook' in available:
            project, notebook = names
            arguments = {'project_name': project, 'notebook_name': notebook,
                         'purpose': f'Owner objective: {text[:900]}'}
            return ModelResponse(
                content=f'I can set up a project folder {project}/ with the notebook {project}/{notebook}. '
                        'Please review the proposal.',
                tool_calls=[ToolCallRequest(id='demo_' + uuid.uuid4().hex[:12], name='create_project_notebook',
                                            arguments=json.dumps(arguments))],
                finish_reason='tool_calls')
        terms = ', '.join(key_words(text)[:MAX_WORDS])
        return ModelResponse(
            content=('This sounds like something to discuss before building anything.'
                     + (f' Key terms I noticed: {terms}.' if terms else '')
                     + ' What data do you have, and what question should the answer settle?'
                     ' Would you like me to set up a notebook for this? If so, tell me what you want to analyze or explore.'),
            finish_reason='stop')
