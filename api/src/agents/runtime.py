"""AgentRuntime: the durable, backend-owned agent loop.

The browser only creates runs, decides approvals and cancels. A run's progress
is a sequence of persisted steps; every resume rebuilds model input from them, so
a refresh, a lost response or a restart never re-generates an approved action.
"""
import asyncio
from dataclasses import dataclass
import hashlib
import json
import logging
import re
import time
from typing import Any, Callable
import uuid

from pydantic import ValidationError

from application import models as m
from application.store import ApplicationError
from agents.context import assemble
from agents.progress import TaskProgress, tracked
from agents.policy import APPROVAL_TTL_SECONDS, MAX_CONCURRENT_RUNS, MAX_DELEGATION_DEPTH, ROLES, Budget, PolicyDenied, PolicyEngine
from agents.providers import ProviderError
from agents.schema import TERMINAL_RUN_STATES
from agents.store import AgentStore, LostOwnership
from agents.tools import REGISTRY, ToolContext, ToolError, ToolUncertain, _notebook_roadmap, _project_for, clip, digest, is_probe, output_text, receipt_view
from kernel.gateway_client import GatewayError
from notebooks.store import NotebookError, source

log = logging.getLogger(__name__)
CELL_TOOLS = ('insert_code_cell', 'insert_markdown_cell', 'replace_cell_source', 'execute_cell')
# Covered by the single roadmap approval. Packages on that approval are covered separately.
PLAN_COVERED = frozenset({*CELL_TOOLS, 'delegate_task'})
QUESTION_ROUND_LIMIT = 6
# A Coding Agent turn with text and no tool call on an assigned task, before any cell was changed,
# is sent back once: the model announced work it did not do.
NUDGE = ('You replied without calling a tool, so nothing was written and the task is not done. '
         'Call the tool now: insert_code_cell (or replace_cell_source), then execute_cell. '
         'If you cannot do this task, reply with one sentence that says why.')
# An empty provider reply is not an attempt and does not finish the run.
EMPTY_REPLY = ('Your reply was empty. A response is required. '
               'Look at this task once, then call insert_code_cell or replace_cell_source and execute_cell. '
               'If you cannot, reply with one sentence that says why.')
# A coordinator turn that says it is drafting a roadmap, without calling propose_roadmap,
# saves nothing and never assigns the Coding Agent. Send it back once.
PLAN_NUDGE = ('You described a roadmap without calling propose_roadmap, so no plan was saved '
              'and the Coding Agent was not assigned. Call propose_roadmap now.')
_PLAN_CLAIM = re.compile(
    r'\b(?:draft(?:ing)?|propos(?:e|ing|ed)|creat(?:e|ing))\b[\s\S]{0,80}\broadmap\b',
    re.IGNORECASE)
_DISCOVERY = re.compile(r'\b(?:os\.(?:listdir|getcwd|walk|scandir)|glob\.glob|Path\.cwd)\s*\(')
_SUBSTITUTE = re.compile(r'\b(?:fetch_openml|load_boston|sklearn\.datasets)\b')
_MISSING_FILE = re.compile(r'file not found|no txt dataset|dataset not found|no dataset file', re.IGNORECASE)


def _distribution(spec):
    return re.split(r'[<>=!~;\s\[]', (spec or '').strip(), maxsplit=1)[0]


def _forbidden_cell(tool_name, source):
    """Coding-agent cells must not hunt for a dataset, probe the kernel, or download a substitute."""
    if tool_name != 'insert_markdown_cell' and is_probe(source):
        return ('Do not insert a diagnostic probe (globals, dir(), or a package check). '
                'Write the analysis cell for this task.')
    if tool_name != 'insert_markdown_cell' and _DISCOVERY.search(source or ''):
        return ('Do not search the filesystem or print the working directory. '
                'The owner names the dataset file; load it with a relative path.')
    if _SUBSTITUTE.search(source or ''):
        return 'Do not download or assume a dataset. Use only the file the owner named.'
    if tool_name == 'insert_markdown_cell' and _MISSING_FILE.search(source or ''):
        return 'Do not write a missing-file note. Ask which file in the notebook folder to use.'
    return None
STOP_REQUEST = re.compile(r"^\s*(stop|cancel|halt|pause)\b|^\s*don'?t continue\b|^\s*do not continue\b", re.IGNORECASE)
PREEMPT_SETTLE_SECONDS = 5.0
STALE_REASON = 'stale_revision'
STALE_SUMMARY = 'The notebook changed since this was proposed. Re-read it and propose again.'
SIDE_EFFECT_FREE = {'read'}


class BudgetExhausted(Exception):
    pass


@dataclass
class Services:
    app: Any
    notebooks: Any
    workspace: Any
    mutation: Any
    notebook_service: Callable[[], Any]
    runtime: Any = None
    packages: Callable[[], Any] = lambda: None  # Phase 4D-B package installer, when local


def _model_content(result):
    body = {'status': result.get('status', 'ok'), 'summary': result.get('summary', '')}
    if 'data' in result: body['data'] = result['data']
    if result.get('reason'): body['reason'] = result['reason']
    if result.get('changes'): body['changes'] = result['changes']
    return clip(json.dumps(body, ensure_ascii=False, default=str), 8000)


def _public(result):
    return {k: result[k] for k in ('status', 'summary', 'links') if k in result}


def invalid_arguments(exc):
    """One line per field (`tasks.0.status: extra field not allowed`), without pydantic URLs or input echoes."""
    if not isinstance(exc, ValidationError): return str(exc)
    return '\n'.join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: "
                     + ('extra field not allowed' if e['type'] == 'extra_forbidden' else e['msg']) for e in exc.errors())


class AgentRuntime:
    def __init__(self, services, provider, *, policy=None, max_concurrent=MAX_CONCURRENT_RUNS,
                 approval_ttl=APPROVAL_TTL_SECONDS, model_timeout=120.0, poll_interval=0.5, auto_continue=True):
        self.services, self.provider = services, provider
        services.runtime = self
        self.store = AgentStore(services.app)
        self.policy = policy or PolicyEngine()
        self.owner = uuid.uuid4().hex
        self.max_concurrent, self.approval_ttl = max_concurrent, approval_ttl
        self.model_timeout, self.poll_interval = model_timeout, poll_interval
        # The demo provider keeps the step-by-step approval journey the acceptance tests drive.
        # A live model treats the roadmap approval as permission to finish the remaining tasks.
        self.auto_continue = bool(auto_continue) and getattr(provider, 'name', '') != 'demo'
        self._resume_after: dict[str, str] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self._wake = asyncio.Event()
        self._scheduler_task = None
        self._assign_lock = asyncio.Lock()
        self.progress = TaskProgress(self)
        self.closed = False

    # ------------------------------------------------------------------ lifecycle
    def status(self):
        return {'enabled': True, 'provider': self.provider.name, 'model': self.provider.model, 'reason': None}

    async def start(self):
        await self.recover()
        self._scheduler_task = asyncio.create_task(self._scheduler())

    async def close(self, grace=10.0):
        self.closed = True
        self._wake.set()
        if self._scheduler_task:
            self._scheduler_task.cancel()
            await asyncio.gather(self._scheduler_task, return_exceptions=True)
        running = tuple(self.tasks.values())
        if running:
            # A cancelled worker leaves the run 'running'; restart recovery reconciles it.
            _, pending = await asyncio.wait(running, timeout=grace)
            for task in pending: task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
        await self.provider.close()

    def wake(self):
        self._wake.set()

    async def _scheduler(self):
        while not self.closed:
            try:
                await asyncio.to_thread(self.store.expire_approvals)
                free = self.max_concurrent - len(self.tasks)
                if free > 0:
                    for run_id in await asyncio.to_thread(self.store.queued, free):
                        if run_id not in self.tasks:
                            task = asyncio.create_task(self._run(run_id))
                            self.tasks[run_id] = task
                            task.add_done_callback(lambda _t, r=run_id: (self.tasks.pop(r, None), self.wake()))
            except Exception:  # Storage hiccup: keep scheduling; runs stay durable.
                log.exception('Agent scheduler iteration failed')
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def idle(self, timeout=30.0):
        """Test helper: wait until no run is queued or running."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            active = await asyncio.to_thread(self.store.active_count)
            queued = await asyncio.to_thread(self.store.queued, 1)
            if not active and not queued and not self.tasks: return
            await asyncio.sleep(0.05)
        raise TimeoutError('Agent runtime did not become idle')

    # ------------------------------------------------------------------ public operations
    def _scope_for(self, conversation_id, message_id):
        app = self.services.app
        conversation = app.get(conversation_id, 'conversation')
        with app.transaction():
            if app._workspace_conversation(conversation_id):
                role, notebook, project = 'home_coordinator', None, None
            else:
                canonical = app.db.execute('SELECT notebook_id FROM canonical_notebook_conversations WHERE conversation_id=?',
                                           (conversation_id,)).fetchone()
                if canonical is None:
                    raise ApplicationError('Agents run only in Home or notebook conversations', 409)
                role, notebook = 'notebook_coordinator', canonical['notebook_id']
                membership = app.db.execute('SELECT project_id FROM memberships WHERE notebook_id=? AND associated=1',
                                            (notebook,)).fetchone()
                project = membership['project_id'] if membership else None
            message = app._row(message_id, 'message')
            data = json.loads(message['data'])
            if message['parent_id'] != conversation['id']:
                raise ApplicationError('Message belongs to another conversation', 422)
            if data['author_role'] != 'user':
                raise ApplicationError('Agent runs respond only to owner messages', 422)
        return role, notebook, project

    async def start_run(self, *, operation_id, conversation_id, message_id):
        role, notebook, project = await asyncio.to_thread(self._scope_for, conversation_id, message_id)
        payload = {'conversation': conversation_id, 'message': message_id}
        existing = await asyncio.to_thread(self.store.run_by_operation, operation_id, payload)
        if existing:
            return existing
        if self.auto_continue:
            # The owner's message preempts work already in flight, then the Coordinator continues.
            await self._preempt(conversation_id, message_id)
        budget = ROLES[role].budget.as_dict()
        run, created = await asyncio.to_thread(
            self.store.create_run, operation_id=operation_id, payload=payload,
            role=role, conversation_id=conversation_id, trigger_message_id=message_id, notebook_id=notebook,
            project_id=project, parent_run_id=None, depth=0, task=None, provider=self.provider.name,
            model=self.provider.model, budget=budget)
        if created: self.wake()
        return run

    async def _preempt(self, conversation_id, message_id):
        self._resume_after[conversation_id] = message_id
        runs = await asyncio.to_thread(self.store.runs_for_conversation, conversation_id)
        stopped = [run for run in runs if run['state'] not in TERMINAL_RUN_STATES]
        for run in stopped:
            await self.cancel(run['id'])
            await self._interrupt_cells(run)
        # A cancelled coding run resets its task when it settles. Let that land before the new
        # run reads the plan, so a revised plan binds to the current roadmap revision.
        deadline = asyncio.get_running_loop().time() + PREEMPT_SETTLE_SECONDS
        while stopped and asyncio.get_running_loop().time() < deadline:
            states = await asyncio.to_thread(lambda: [self.store.get_run(run['id'])['state'] for run in stopped])
            if all(state in TERMINAL_RUN_STATES for state in states):
                break
            await asyncio.sleep(self.poll_interval)

    async def _interrupt_cells(self, run):
        """Stop Python for a cell this run is executing. The receipt settles on its own."""
        service = self.services.notebook_service()
        if service is None or not run.get('notebook_id'):
            return
        calls = await asyncio.to_thread(self.store.tool_calls, run['id'], 'executing')
        for call in calls:
            execution = (call['result'] or {}).get('execution_id')
            if call['name'] != 'execute_cell' or not execution:
                continue
            try:
                await service.interrupt(run['notebook_id'], execution)
            except (NotebookError, GatewayError) as exc:
                # Already finished or already interrupted: the run is cancelled either way.
                log.info('Interrupt of execution %s was not sent (%s)', execution, exc)

    def _plan_paused_by_owner(self, conversation_id):
        """True when the owner's newest run-starting message came after the approved plan and did
        not itself produce an approved plan. The old plan then waits for a new plan or a delegated fix."""
        with self.services.app.bookkeeping() as db:
            owner = db.execute(
                """SELECT agent_runs.seq, agent_runs.trigger_message_id FROM agent_runs
                   JOIN records ON records.id = agent_runs.trigger_message_id
                   WHERE agent_runs.conversation_id=? AND agent_runs.role='notebook_coordinator'
                     AND json_extract(records.data, '$.author_role')='user'
                   ORDER BY agent_runs.seq DESC LIMIT 1""", (conversation_id,)).fetchone()
            plan = db.execute(
                """SELECT agent_runs.seq, agent_runs.trigger_message_id FROM agent_tool_calls
                   JOIN agent_runs ON agent_runs.id = agent_tool_calls.run_id
                   WHERE agent_runs.conversation_id=? AND agent_tool_calls.name='propose_roadmap'
                     AND agent_tool_calls.state='succeeded'
                   ORDER BY agent_tool_calls.rowid DESC LIMIT 1""", (conversation_id,)).fetchone()
        if owner is None or plan is None:
            return False
        return owner['seq'] > plan['seq'] and owner['trigger_message_id'] != plan['trigger_message_id']

    def _plan_grant(self, notebook_id):
        """The roadmap revision the owner approved, when it is still current. None otherwise."""
        if not notebook_id or not self.auto_continue:
            return None
        with self.services.app.bookkeeping() as db:
            row = db.execute(
                """SELECT agent_tool_calls.result FROM agent_tool_calls
                   JOIN agent_runs ON agent_runs.id = agent_tool_calls.run_id
                   WHERE agent_runs.notebook_id=? AND agent_tool_calls.name='propose_roadmap'
                     AND agent_tool_calls.state='succeeded'
                   ORDER BY agent_tool_calls.rowid DESC LIMIT 1""", (notebook_id,)).fetchone()
        if row is None or not row['result']:
            return None
        result = json.loads(row['result'])
        data = result.get('data') or {}
        roadmap_id = (result.get('links') or {}).get('roadmap_id') or data.get('roadmap_id')
        approved = data.get('tasks') or []
        if not roadmap_id or not approved:
            return None
        try:
            current = self.services.app.get(roadmap_id, 'roadmap')
        except ApplicationError:
            return None
        # Task progress updates the revision and statuses. The grant holds while the
        # approved titles, criteria and dependencies are still the current plan.
        def shape(tasks, identity):
            return [(task[identity], task['title'], tuple(task.get('acceptance_criteria') or []),
                     tuple(task.get('dependencies') or [])) for task in tasks]
        if current.get('notebook_id') != notebook_id or shape(approved, 'task_id') != shape(current['data']['tasks'], 'id'):
            return None
        return {'roadmap_id': roadmap_id, 'revision': current['revision'], 'tasks': current['data']['tasks'],
                'packages': list(data.get('packages') or [])}

    def _question_rounds(self, conversation_id):
        items = self.services.app.listing('message', parent=conversation_id, limit=100)['items']
        return sum(1 for item in items if item['data'].get('state') == 'needs_input')

    def _install_covered(self, notebook_id, specs):
        """True when every requested package was named on the approved roadmap."""
        grant = self._plan_grant(notebook_id)
        allowed = {_distribution(name) for name in (grant or {}).get('packages') or [] if _distribution(name)}
        if not allowed:
            return False
        return all(_distribution(spec) in allowed for spec in specs)

    @staticmethod
    def _next_ready(grant):
        tasks = {task['id']: task for task in grant['tasks']}
        for task in grant['tasks']:
            if task['status'] != 'pending':
                continue
            if any(tasks.get(dependency, {}).get('status') != 'completed' for dependency in task['dependencies']):
                continue
            return task
        return None

    @staticmethod
    def _blocked_ready(grant):
        """A blocked task whose dependencies are done. The plan retries it once."""
        tasks = {task['id']: task for task in grant['tasks']}
        for task in grant['tasks']:
            if task['status'] != 'blocked':
                continue
            if any(tasks.get(dependency, {}).get('status') != 'completed' for dependency in task['dependencies']):
                continue
            return task
        return None

    def _attempt(self, notebook_id, task_id):
        with self.services.app.bookkeeping() as db:
            rows = db.execute("SELECT task FROM agent_runs WHERE role='coding_agent' AND notebook_id=?", (notebook_id,)).fetchall()
        count = 0
        for row in rows:
            task = json.loads(row['task'] or 'null')
            if isinstance(task, dict) and task.get('task_id') == task_id:
                count += 1
        return count

    def _coding_run(self, notebook_id, task_id):
        with self.services.app.bookkeeping() as db:
            rows = db.execute("SELECT id, task FROM agent_runs WHERE role='coding_agent' AND notebook_id=? ORDER BY seq DESC",
                              (notebook_id,)).fetchall()
        for row in rows:
            task = json.loads(row['task'] or 'null')
            if isinstance(task, dict) and task.get('task_id') == task_id:
                return self.store.get_run(row['id'])
        return None

    def _already_retried(self, notebook_id, task_id):
        """True when the latest coding run for this task was already the plan's retry."""
        run = self._coding_run(notebook_id, task_id)
        return bool(run) and 'Previous failure:' in ((run.get('task') or {}).get('instructions') or '')

    def _settle_open_tasks(self, notebook_id):
        """Complete an in-progress task whose last coding run now verifies, so the next task can start."""
        grant = self._plan_grant(notebook_id)
        if not grant:
            return
        for task in grant['tasks']:
            if task['status'] != 'in_progress':
                continue
            run = self._coding_run(notebook_id, task['id'])
            if not run or run['state'] != 'completed':
                continue
            try:
                self.progress.complete_if_verified(run)
            except Exception:
                log.exception('Could not complete task %s from its last run', task['id'])

    async def _continue_plan(self, run):
        """Start the next ready task under an approved roadmap. Never raises into the caller."""
        if not self.auto_continue or not run.get('notebook_id'):
            return
        conversation = run['conversation_id']
        held = self._resume_after.get(conversation)
        if held:
            if run.get('trigger_message_id') != held or run.get('role') != 'notebook_coordinator':
                return
            self._resume_after.pop(conversation, None)
            if run.get('state') != 'completed':
                return
            try:
                text = await asyncio.to_thread(self._trigger_text, run)
            except Exception:
                text = ''
            if STOP_REQUEST.search(text or ''):
                return
        try:
            await asyncio.to_thread(self._settle_open_tasks, run['notebook_id'])
            if await asyncio.to_thread(self._plan_paused_by_owner, conversation):
                return
            grant = await asyncio.to_thread(self._plan_grant, run['notebook_id'])
            if not grant:
                return
            if await asyncio.to_thread(self.store.active_child, run['notebook_id']):
                return
            task = self._next_ready(grant)
            if task is None:
                task = self._blocked_ready(grant)
                if task is None or await asyncio.to_thread(self._already_retried, run['notebook_id'], task['id']):
                    return
            attempt = await asyncio.to_thread(self._attempt, run['notebook_id'], task['id'])
            operation_id = f"plan-continue-{grant['roadmap_id']}-{task['id']}-{attempt}"
            instructions = ' '.join(task.get('acceptance_criteria') or []) or 'Complete the task and meet its acceptance criteria.'
            if task['status'] == 'blocked':
                failure = (task.get('explanation') or 'the last attempt failed').strip()
                instructions += (f' Previous failure: {failure} Retry that failure. '
                                 'Look at this task once: read one relevant cell, then write and run the analysis. '
                                 'Return a response.')
            app = self.services.app

            def post(ready):
                message = app.message_append(conversation, m.MessageCreate(
                    operation_id='plan-note-' + hashlib.sha256(operation_id.encode()).hexdigest()[:40],
                    content=clip(f'Continuing "{ready["title"]}" under the approved plan.', 4000)), author_role='system/tool')
                return message['id']

            await self._start_coding(
                operation_id=operation_id,
                payload={'plan': grant['roadmap_id'], 'revision': grant['revision'], 'task': task['id'], 'attempt': attempt},
                notebook_id=run['notebook_id'], roadmap_id=grant['roadmap_id'], task_id=task['id'],
                instructions=instructions, assigned_by='plan', conversation_id=conversation,
                trigger_message=None, parent=None, before_create=post)
        except Exception:
            log.exception('Could not continue the approved plan after run %s', run.get('id'))

    def _kickoff_scope(self, notebook_id, conversation_id, origin_message_id):
        app = self.services.app
        with app.transaction():
            canonical = app.db.execute('SELECT conversation_id FROM canonical_notebook_conversations WHERE notebook_id=?',
                                       (notebook_id,)).fetchone()
            if canonical is None or canonical['conversation_id'] != conversation_id:
                raise ApplicationError('Kickoff conversation is not the notebook conversation', 409)
            message = app._row(origin_message_id, 'message')
            if message['parent_id'] != conversation_id:
                raise ApplicationError('Origin message belongs to another conversation', 422)
            membership = app.db.execute('SELECT project_id FROM memberships WHERE notebook_id=? AND associated=1',
                                        (notebook_id,)).fetchone()
        return membership['project_id'] if membership else None

    async def start_kickoff(self, notebook_id, conversation_id, origin_message_id, purpose, *, operation_id):
        """Internal, trusted path (never exposed over REST): start the Notebook Coordinator
        kickoff run of a notebook that Home just created. Its trigger is the coordinator-authored
        origin message, which REST start_run rejects. Replaying the operation ID is a no-op."""
        project = await asyncio.to_thread(self._kickoff_scope, notebook_id, conversation_id, origin_message_id)
        purpose = clip(purpose, 1000)
        run, created = await asyncio.to_thread(
            self.store.create_run, operation_id=operation_id,
            payload={'kickoff': notebook_id, 'conversation': conversation_id, 'message': origin_message_id, 'purpose': purpose},
            role='notebook_coordinator', conversation_id=conversation_id, trigger_message_id=origin_message_id,
            notebook_id=notebook_id, project_id=project, parent_run_id=None, depth=0,
            task={'kickoff': True, 'purpose': purpose}, provider=self.provider.name, model=self.provider.model,
            budget=ROLES['notebook_coordinator'].budget.as_dict(), event={'kickoff': True})
        if created: self.wake()
        return run

    async def _kickoff_after_create(self, run, lease, call, result, *, record=True):
        """Start the kickoff run for a succeeded create_project_notebook call. Only results that
        carry origin_message_id (Phase 4D and later) qualify. Failure never fails the Home run."""
        data = (result or {}).get('data') or {}
        if call['name'] != 'create_project_notebook' or not data.get('origin_message_id'):
            return None
        try:
            return await self.start_kickoff(data['notebook_id'], data['conversation_id'], data['origin_message_id'],
                                            (call.get('arguments') or {}).get('purpose') or '',
                                            operation_id='agent-kickoff-' + call['id'])
        except Exception as exc:
            log.warning('Kickoff for notebook %s was not started (%s)', data.get('notebook_id'), type(exc).__name__)
            if record:
                try:
                    await asyncio.to_thread(self.store.event, run['id'], 'kickoff_failed',
                                            {'notebook_id': data.get('notebook_id'),
                                             'error': clip(str(exc) or type(exc).__name__, 300)}, lease)
                except LostOwnership:
                    raise
                except Exception:
                    log.exception('Could not record kickoff failure')
            return None

    async def decide(self, approval_id, *, operation_id, decision, digest_value, changes=''):
        if decision == 'repropose':
            await asyncio.to_thread(self._require_stale, approval_id)
        approval, changed = await asyncio.to_thread(self.store.decide, approval_id, operation_id=operation_id,
                                                    decision=decision, digest_value=digest_value, changes=changes)
        if changed: self.wake()
        return approval

    def _require_stale(self, approval_id):
        """Re-propose (Phase 4D) is allowed only for a cell proposal whose bound notebook revision is
        no longer the notebook's current revision; otherwise 409 and nothing changes."""
        approval = self.store.approval(approval_id)
        if approval['tool'] not in CELL_TOOLS or approval['revision'] is None or not approval['notebook_id']:
            raise ApplicationError('Only notebook cell proposals can be re-proposed', 409)
        current = self.services.notebooks.open(approval['notebook_id'])['metadata']['europa']['revision']
        if current == approval['revision']:
            raise ApplicationError('This proposal is still current; approve or deny it', 409)

    async def cancel(self, run_id):
        run = await asyncio.to_thread(self.store.request_cancel, run_id)
        if run['state'] == 'cancelled':  # queued or waiting: settled here; a running run settles in its worker
            await self._settle(run, 'cancelled')
        self.wake()
        return run

    async def _settle(self, run, outcome, *, reason=None, message=None, report=''):
        """Apply the roadmap row for a finished Coding Agent run (see agents.progress). Never raises."""
        if not tracked(run): return
        try:
            if outcome == 'completed':
                await asyncio.to_thread(self.progress.finished, run, message, report)
            elif outcome == 'cancelled':
                await asyncio.to_thread(self.progress.reset, run, 'the run was cancelled')
            else:
                await asyncio.to_thread(self.progress.blocked, run, reason or outcome)
        except Exception as exc:
            log.exception('Could not update roadmap progress for run %s', run['id'])
            try:
                await asyncio.to_thread(self.store.event, run['id'], 'task_update_failed', {'error': type(exc).__name__})
            except Exception:
                pass

    async def record_progress(self, ctx, partial):
        await asyncio.to_thread(self.store.merge_call_result, ctx.call_id, ctx.run['id'], ctx.run['_lease'], partial)

    # ------------------------------------------------------------------ Coding Agent assignment
    # Two paths start a Coding Agent run, sharing assignable() and _start_coding():
    # - the Notebook Coordinator's approved delegate_task: a child run (parent_run_id = the
    #   coordinator run, depth 1) whose trigger is the coordinator run's trigger message;
    # - the owner's "Assign to Coding Agent" (POST /agent/tasks/assign): a top-level run
    #   (parent_run_id None) triggered by a system/tool message in the notebook conversation.
    #   It still has depth 1, so policy keeps the Coding Agent unable to delegate, and the
    #   UI renders its panel after that message like any other top-level run.
    ASSIGNABLE = ('pending', 'blocked', 'needs_input')

    def assignable(self, notebook_id, task_id, roadmap_id=None):
        """(roadmap, task) when `task_id` of this notebook's roadmap may start now; else ToolError."""
        ctx = ToolContext(run={'notebook_id': notebook_id}, services=self.services)
        project = _project_for(ctx)
        if project is None: raise ToolError('This notebook is not in a project; assignment needs its roadmap', 'conflict')
        roadmap = _notebook_roadmap(ctx, project)
        if roadmap is None: raise ToolError('No roadmap exists for this notebook', 'conflict')
        if roadmap_id is not None and roadmap['id'] != roadmap_id:
            raise ToolError("That roadmap is not this notebook's current roadmap", 'conflict')
        tasks = {t['id']: t for t in roadmap['data']['tasks']}
        task = tasks.get(task_id)
        if task is None: raise ToolError(f'Task {task_id} is not in the approved roadmap', 'conflict')
        if task['status'] not in self.ASSIGNABLE:
            raise ToolError(f"Task {task_id} is {task['status'].replace('_', ' ')}; only pending, blocked or needs-input tasks can be assigned", 'conflict')
        blocking = [d for d in task['dependencies'] if tasks[d]['status'] != 'completed']
        if blocking: raise ToolError(f"Task {task_id} depends on unfinished tasks: {', '.join(blocking)}", 'conflict')
        active = self.store.active_child(notebook_id)
        if active: raise ToolError(f'A Coding Agent run ({active[:8]}) is already active in this notebook', 'conflict')
        return roadmap, task

    async def _start_coding(self, *, operation_id, payload, notebook_id, roadmap_id, task_id, instructions, assigned_by,
                            conversation_id, trigger_message, parent, roadmap_revision=None, before_create=None):
        """Validate and create a Coding Agent run. Serialized, so two requests cannot both pass
        the one-active-run rule. An exact replay of `operation_id` returns the same run."""
        async with self._assign_lock:
            existing = await asyncio.to_thread(self.store.run_by_operation, operation_id, payload)
            if existing: return existing, False
            roadmap, task = await asyncio.to_thread(self.assignable, notebook_id, task_id, roadmap_id)
            if roadmap_revision is not None and roadmap['revision'] != roadmap_revision:
                raise ToolError('The roadmap changed after this assignment was proposed; nothing was assigned', 'conflict')
            trigger = trigger_message if before_create is None else await asyncio.to_thread(before_create, task)
            brief = {'roadmap_id': roadmap['id'], 'task_id': task_id, 'title': task['title'],
                     'acceptance_criteria': task['acceptance_criteria'], 'instructions': instructions, 'assigned_by': assigned_by}
            run, created = await asyncio.to_thread(
                self.store.create_run, operation_id=operation_id, payload=payload, role='coding_agent',
                conversation_id=conversation_id, trigger_message_id=trigger, notebook_id=notebook_id,
                project_id=roadmap['project_id'], parent_run_id=parent['id'] if parent else None, depth=1, task=brief,
                provider=self.provider.name, model=self.provider.model, budget=ROLES['coding_agent'].budget.as_dict(),
                event={'parent_run_id': parent['id'] if parent else None, 'task_id': task_id, 'assigned_by': assigned_by})
        if created:
            await asyncio.to_thread(self.progress.start, run)
            self.wake()
        return run, created

    async def assign_task(self, *, operation_id, roadmap_id, task_id, instructions=None):
        """Owner assignment (trusted REST path): post a system/tool message, then start a top-level run."""
        app = self.services.app
        record = await asyncio.to_thread(app.get, roadmap_id, 'roadmap')
        notebook = record['notebook_id'] or record['data'].get('notebook_id')
        if not notebook: raise ApplicationError('This roadmap is not bound to a notebook', 409)
        conversation = (await asyncio.to_thread(app.ensure_notebook_conversation, notebook))['id']
        text = (instructions or '').strip() or 'Complete the task and meet its acceptance criteria.'

        def post(task):
            message = app.message_append(conversation, m.MessageCreate(
                operation_id='assign-' + hashlib.sha256(operation_id.encode()).hexdigest()[:40],
                content=clip(f'Owner assigned "{task["title"]}" to the Coding Agent.', 4000)), author_role='system/tool')
            return message['id']
        try:
            run, _ = await self._start_coding(
                operation_id=operation_id, payload={'roadmap': roadmap_id, 'task': task_id, 'instructions': text, 'by': 'user'},
                notebook_id=notebook, roadmap_id=roadmap_id, task_id=task_id, instructions=text, assigned_by='user',
                conversation_id=conversation, trigger_message=None, parent=None, before_create=post)
        except ToolError as exc:
            raise ApplicationError(str(exc), 409 if exc.kind == 'conflict' else 422) from None
        return run

    async def delegate(self, parent, task_id, instructions, *, operation_id, roadmap_revision=None):
        if parent['depth'] + 1 > MAX_DELEGATION_DEPTH:
            raise ToolError('Delegation depth limit reached', 'policy')
        child, created = await self._start_coding(
            operation_id=operation_id, payload={'parent': parent['id'], 'task': task_id, 'instructions': instructions},
            notebook_id=parent['notebook_id'], roadmap_id=None, task_id=task_id, instructions=instructions,
            assigned_by='coordinator', conversation_id=parent['conversation_id'], trigger_message=parent['trigger_message_id'],
            parent=parent, roadmap_revision=roadmap_revision)
        return child

    # ------------------------------------------------------------------ worker
    async def _run(self, run_id):
        run = await asyncio.to_thread(self.store.claim, run_id, self.owner)
        if run is None: return
        lease = (self.owner, run['fence'])
        run['_lease'] = lease
        usage = run['usage']
        started = time.monotonic()

        def snapshot():
            return {**usage, 'active_seconds': round(usage['active_seconds'] + time.monotonic() - started, 3)}
        try:
            await self._drive(run, lease, usage, snapshot)
        except LostOwnership:
            return
        except BudgetExhausted as exc:
            await self._fail(run, lease, snapshot(), f'Budget exhausted: {exc}', 'budget_exhausted')
        except asyncio.CancelledError:
            raise  # Shutdown: the run stays 'running' and is reconciled on restart.
        except ProviderError as exc:
            await self._fail(run, lease, snapshot(), str(exc), 'run_failed')
        except Exception as exc:
            log.exception('Agent run %s failed', run_id)
            await self._fail(run, lease, snapshot(), f'Internal harness error ({type(exc).__name__})', 'run_failed')

    async def _fail(self, run, lease, usage, message, event):
        try:
            await asyncio.to_thread(self.store.finish, run['id'], lease, 'failed', error=message, usage=usage,
                                    event=(event, {'error': message}))
        except LostOwnership:
            return
        await self._settle(run, 'failed', reason=f'run failed: {message}')
        if (self._resume_after.get(run['conversation_id']) == run.get('trigger_message_id')
                and run.get('role') == 'notebook_coordinator'):
            self._resume_after.pop(run['conversation_id'], None)
            return
        await self._continue_plan({**run, 'state': 'failed'})

    IMPORT_ERRORS = ('ModuleNotFoundError', 'ImportError')

    def _import_failure(self, notebook_id, call):
        """True when the execute call's applied error receipt is ModuleNotFoundError/ImportError."""
        execution = ((call['result'] or {}).get('links') or {}).get('execution_receipt_id')
        if not execution or not notebook_id:
            return False
        try:
            receipt = self.services.notebooks.execution(notebook_id, execution)
        except Exception:
            return False
        outputs = (receipt.get('result') or {}).get('outputs') or []
        return receipt['state'] == 'applied' and any(
            o.get('output_type') == 'error' and o.get('ename') in self.IMPORT_ERRORS for o in outputs)

    def _cell_hash(self, notebook_id, cell_id):
        from notebooks.store import source_hash
        document = self.services.notebooks.open(notebook_id)
        return source_hash(self.services.notebooks.cell(document, cell_id))

    def _repair_violation(self, run_id, name, args, notebook_id=None):
        """Repair rule: after a run of a cell whose receipt is applied with an error, the next
        supervised actions must be replace_cell_source on that cell then execute_cell on it,
        or an insert_markdown_cell note. Phase 4D-B extension (owner conditions): after a
        ModuleNotFoundError/ImportError receipt, one install_packages proposal per failed
        execution is also allowed; after it succeeds, only execute_cell of the same cell with
        an unchanged source hash; after a denied/failed/uncertain install the normal rule
        applies and no further install is allowed for that execution. Returns the rejection
        reason, or None."""
        calls = self.store.tool_calls(run_id)
        failed, index, failed_call = None, -1, None
        for i, c in enumerate(calls):
            if c['name'] == 'execute_cell' and c['state'] == 'succeeded':
                data = (c['result'] or {}).get('data') or {}
                failed = data.get('cell_id') if data.get('state') == 'applied' and data.get('status') == 'error' else None
                index, failed_call = i, c
        if failed is None:
            if name == 'install_packages':
                return ('install_packages is allowed only after a cell this task ran failed with '
                        'ModuleNotFoundError or ImportError.')
            return None
        after = calls[index + 1:]
        installs = [c for c in after if c['name'] == 'install_packages' and c['state'] != 'rejected']
        if installs and installs[-1]['state'] == 'succeeded':
            if name == 'execute_cell' and args.cell_id == failed:
                try:
                    unchanged = self._cell_hash(notebook_id, failed) == failed_call['binding']['source_hash']
                except Exception:
                    unchanged = False
                if unchanged: return None
            return (f'The package install succeeded. The next action must be execute_cell on cell {failed} '
                    'with its source unchanged.')
        if name == 'install_packages':
            if installs:
                return 'At most one install_packages proposal is allowed per failed execution.'
            if not self._import_failure(notebook_id, failed_call):
                return ('install_packages is allowed only after a cell this task ran failed with '
                        'ModuleNotFoundError or ImportError.')
            return None
        expected = 'repair'
        for c in after:
            if c['state'] != 'succeeded': continue
            if c['name'] == 'insert_markdown_cell': return None
            if c['name'] == 'replace_cell_source' and c['binding']['cell_id'] == failed: expected = 'run'
        if name == 'insert_markdown_cell': return None
        if expected == 'repair' and name == 'replace_cell_source' and args.cell_id == failed: return None
        if expected == 'run' and name in ('execute_cell', 'replace_cell_source') and args.cell_id == failed: return None
        step = 'replace_cell_source on that cell' if expected == 'repair' else 'execute_cell on the repaired cell'
        return (f'Cell {failed} failed when run. The next action must be {step}, or an insert_markdown_cell note '
                'explaining the failure.')

    async def _missing_specs(self, binding):
        """Specs that are not already installed, or None when the environment could not be listed.

        None leaves the proposal unchanged. An empty list means every requested package is present.
        """
        installer = (getattr(self.services, 'packages', None) or (lambda: None))()
        listed = getattr(installer, 'installed', None)
        specs = list(binding.get('specs') or [])
        if installer is None or listed is None or not specs:
            return None
        try:
            present = await listed(binding['env_id'])
        except Exception:
            return None
        from packaging.utils import canonicalize_name
        names = {canonicalize_name(item['name']) for item in present or []
                 if isinstance(item, dict) and item.get('name')}
        return [spec for spec in specs if canonicalize_name(_distribution(spec)) not in names]

    @staticmethod
    def _same_install(calls, binding):
        key = (binding['env_id'], sorted(binding['specs']))
        return any(c['name'] == 'install_packages' and c['state'] != 'rejected' and c['binding']
                   and (c['binding']['env_id'], sorted(c['binding']['specs'])) == key for c in calls)

    def _coding_record(self, run):
        """Harness-written execution facts for the report, taken only from receipts. Never model text."""
        calls = [c for c in self.store.tool_calls(run['id']) if c['name'] == 'execute_cell']
        settled = [c for c in calls if c['state'] in ('succeeded', 'failed', 'uncertain', 'denied', 'expired', 'cancelled')]
        if not settled:
            return 'Execution record: nothing ran (no run of a cell was approved).', None, None
        last = settled[-1]
        result = last['result'] or {}
        execution = (result.get('links') or {}).get('execution_receipt_id') or result.get('execution_id')
        if last['state'] != 'succeeded' or not execution:
            why = {'denied': 'the run was denied', 'expired': 'the approval expired', 'cancelled': 'it was cancelled',
                   'uncertain': 'its outcome is unknown and it was not retried'}.get(last['state'], result.get('summary') or last['state'])
            return f'Execution record: nothing ran ({clip(why, 300)}).', None, None
        try:
            receipt = self.services.notebooks.execution(run['notebook_id'], execution)
        except Exception:
            return 'Execution record: the receipt could not be read; no output is claimed.', None, None
        view = receipt_view(receipt)
        if receipt['state'] != 'applied':
            return f"Execution record: receipt {execution} is {receipt['state']}; no output is claimed.", execution, receipt['cell_id']
        output = output_text((receipt.get('result') or {}).get('outputs'), 1500) or '(no output)'
        return (f"Execution record: receipt {execution} applied, status {view['status']}.\nObserved output:\n{output}",
                execution, receipt['cell_id'])

    def _trigger_text(self, run):
        if run['role'] == 'coding_agent':
            task = run['task']
            return (f"Task {task['task_id']}: {task['title']}\nAcceptance criteria:\n- " + '\n- '.join(task['acceptance_criteria'])
                    + f"\n\nInstructions: {task['instructions']}" + self._owner_correction(run))
        if (run.get('task') or {}).get('kickoff'):
            return f"Kickoff for a new notebook. Owner's purpose: {run['task']['purpose']}"
        message = self.services.app.get(run['trigger_message_id'], 'message')
        text = message['data']['content']
        if message['data'].get('cell_id'):
            text += f"\n\n(The owner attached cell {message['data']['cell_id']}.)"
        return text

    def _owner_correction(self, run):
        """The owner message behind a delegated fix, with the current source of the cell they attached."""
        if not run.get('trigger_message_id'):
            return ''
        message = self.services.app.get(run['trigger_message_id'], 'message')['data']
        if message.get('author_role') != 'user':
            return ''
        text = f"\n\nThe owner's message: {clip(message['content'], 2000)}"
        cell_id = message.get('cell_id')
        if not cell_id:
            return text
        try:
            document = self.services.notebooks.open(run['notebook_id'])
            cell = next(c for c in document['cells'] if c.get('id') == cell_id)
        except (NotebookError, StopIteration):
            return text + f"\nThe owner attached cell {cell_id}; it is no longer in the notebook."
        return (text + f"\nThe owner attached cell {cell_id}. Fix that cell with replace_cell_source before inserting a new cell. "
                f"Its current source:\n<untrusted source=\"cell {cell_id}\">\n{clip(source(cell), 4000)}\n</untrusted>")

    @staticmethod
    def _messages(steps):
        messages = []
        for step in steps:
            if step['kind'] == 'user':
                if 'system' in step: messages.append({'role': 'system', 'content': step['system']})
                messages.append({'role': 'user', 'content': step['content']})
            elif step['kind'] == 'assistant':
                messages.append({'role': 'assistant', 'content': step['content'], 'tool_calls': step['tool_calls']})
            else:
                messages.append({'role': 'tool', 'tool_call_id': step['tool_call_id'], 'content': step['content']})
        return messages

    async def _drive(self, run, lease, usage, snapshot):
        role = self.policy.role(run['role'])
        budget = Budget(**run['budget'])
        specs = [tool.spec() for tool in self.policy.tools_for(run['role'])]
        steps = await asyncio.to_thread(self.store.steps, run['id'])
        if not steps:
            if run['role'] == 'notebook_coordinator':
                await asyncio.to_thread(self._settle_open_tasks, run.get('notebook_id'))
            system, user, provenance = await asyncio.to_thread(
                assemble, self.services, run, await asyncio.to_thread(self._trigger_text, run), budget_chars=budget.context_chars)
            await asyncio.to_thread(self.store.add_step, run['id'], lease, 'user',
                                    {'system': system, 'content': user, 'provenance': provenance},
                                    event=('context_assembled', {'sources': provenance}))
        while True:
            if await self._stop_if_cancelled(run, lease, snapshot):
                return
            if snapshot()['active_seconds'] > budget.active_seconds:
                raise BudgetExhausted('active runtime')
            steps = await asyncio.to_thread(self.store.steps, run['id'])
            if len(steps) > budget.steps: raise BudgetExhausted('steps')
            last = next((s for s in reversed(steps) if s['kind'] == 'assistant'), None)
            answered = {s['tool_call_id'] for s in steps if s['kind'] == 'tool'}
            pending = [c for c in (last or {}).get('tool_calls', []) if c['id'] not in answered]
            if pending:
                supervised = False
                for call in pending:
                    outcome = await self._handle_call(run, lease, last['idx'], call, usage, budget, supervised)
                    if outcome == 'wait':
                        await asyncio.to_thread(self.store.finish, run['id'], lease, 'waiting_for_approval', usage=snapshot(),
                                                event=('waiting_for_approval', {}))
                        return
                    supervised = supervised or outcome == 'supervised'
                continue
            if last is not None and not last['tool_calls'] and steps[-1]['kind'] == 'assistant':
                await self._complete(run, lease, last['content'], snapshot())
                return
            if usage['model_calls'] >= budget.model_calls: raise BudgetExhausted('model requests')
            try:
                response = await asyncio.wait_for(self.provider.complete(self._messages(steps), specs, max_tokens=budget.max_output_tokens),
                                                  timeout=self.model_timeout)
            except asyncio.TimeoutError:
                raise ProviderError('Model request timed out') from None
            usage['model_calls'] += 1
            for key in ('prompt_tokens', 'completion_tokens'):
                usage[key] += response.usage.get(key, 0)
            if await self._stop_if_cancelled(run, lease, snapshot):
                return  # A response that arrives after cancellation is discarded, never published.
            calls = [{'id': c.id, 'name': c.name, 'arguments': c.arguments} for c in response.tool_calls[:8]]
            content = clip(response.content or '', 8000)
            note = ('agent_note', {'text': clip(content, 1000)}) if content.strip() and calls else None
            await asyncio.to_thread(self.store.add_step, run['id'], lease, 'assistant', {'content': content, 'tool_calls': calls},
                                    usage=snapshot(), event=note)
            if not calls:
                if not content.strip():
                    asked = sum(1 for step in steps if step['kind'] == 'user' and step.get('empty_reply'))
                    if asked < 2:
                        await asyncio.to_thread(self.store.add_step, run['id'], lease, 'user',
                                                {'content': EMPTY_REPLY, 'empty_reply': True},
                                                event=('reply_required', {}))
                        continue
                elif await asyncio.to_thread(self._needs_nudge, run, steps, content):
                    nudge = PLAN_NUDGE if run['role'] == 'notebook_coordinator' else NUDGE
                    await asyncio.to_thread(self.store.add_step, run['id'], lease, 'user', {'content': nudge, 'nudge': True},
                                            event=('agent_nudged', {}))
                    continue
                await self._complete(run, lease, content, snapshot())
                return

    def _needs_nudge(self, run, steps, content=''):
        """True once per run when the model announced work it did not do."""
        if any(step['kind'] == 'user' and step.get('nudge') for step in steps):
            return False
        if run['role'] == 'coding_agent' and (run.get('task') or {}).get('task_id'):
            # A run that proposed a cell change (even one denied or refused) is reporting, not stalling.
            return not any(call['name'] in CELL_TOOLS for call in self.store.tool_calls(run['id']))
        if run['role'] == 'notebook_coordinator' and not (run.get('task') or {}).get('kickoff'):
            if self._plan_grant(run.get('notebook_id')) is not None:
                return False
            if not _PLAN_CLAIM.search(content or ''):
                return False
            return not any(call['name'] == 'propose_roadmap' for call in self.store.tool_calls(run['id']))
        return False

    async def _stop_if_cancelled(self, run, lease, snapshot):
        if not await asyncio.to_thread(self.store.cancel_requested, run['id']):
            return False
        await asyncio.to_thread(self.store.finish, run['id'], lease, 'cancelled', usage=snapshot(),
            event=('run_cancelled', {'note': 'Stopped before further agent work. Committed edits or executions are not undone.'}))
        await self._settle(run, 'cancelled')
        # Stop pauses the approved plan: the next task starts only after a new owner message.
        return True

    async def _record(self, run, lease, step_idx, call, name, state, result, **extra):
        row = await asyncio.to_thread(self.store.add_tool_call, run['id'], lease, step_idx=step_idx, provider_call_id=call['id'],
                                      name=name, version=extra.pop('version', 0), arguments=extra.pop('arguments', {}),
                                      state=state, result=result, event=('tool_rejected', {'tool': name, **_public(result)}), **extra)
        await asyncio.to_thread(self.store.add_step, run['id'], lease, 'tool', {'tool_call_id': call['id'], 'content': _model_content(result)})
        return row

    async def _handle_call(self, run, lease, step_idx, call, usage, budget, supervised):
        existing = await asyncio.to_thread(self.store.tool_call, run['id'], step_idx, call['id'])
        if existing:
            tool = REGISTRY.get(existing['name'])
            state = existing['state']
            if state == 'awaiting_approval':
                return 'wait'
            if state == 'approved':
                await self._execute(run, lease, tool, existing, usage)
                return 'supervised' if tool.approval else 'done'
            if state in {'denied', 'expired', 'cancelled'}:
                verb = {'denied': 'denied by the owner', 'expired': 'expired before an owner decision',
                        'cancelled': 'cancelled'}[state]
                result = {'status': state, 'summary': f'The proposed {existing["name"]} was {verb}. Nothing was changed.'}
                if (existing['result'] or {}).get('reason') == STALE_REASON:
                    # Owner chose Re-propose on a stale card: a conflict to react to, not a refusal.
                    result = {'status': 'conflict', 'summary': STALE_SUMMARY, 'reason': STALE_REASON}
                elif (existing['result'] or {}).get('reason') == 'change_note':
                    note = (existing['result'] or {}).get('changes') or ''
                    result = {'status': 'denied', 'reason': 'change_note', 'changes': note,
                              'summary': f'The owner did not approve this. They asked for this change: {note}. Nothing was saved. Propose again.'}
                await asyncio.to_thread(self.store.set_call, existing['id'], run['id'], lease, state=state, result=result,
                                        event=('tool_result', {'tool': existing['name'], **_public(result)}))
                await asyncio.to_thread(self.store.add_step, run['id'], lease, 'tool', {'tool_call_id': call['id'], 'content': _model_content(result)})
                return 'done'
            if state == 'executing':
                raise RuntimeError('Tool call left executing outside recovery')
            result = existing['result'] or {'status': state, 'summary': state}
            await asyncio.to_thread(self.store.add_step, run['id'], lease, 'tool', {'tool_call_id': call['id'], 'content': _model_content(result)})
            return 'done'
        usage['tool_calls'] += 1
        if usage['tool_calls'] > budget.tool_calls: raise BudgetExhausted('tool calls')
        try:
            tool = self.policy.check(run, call['name'])
        except PolicyDenied as exc:
            await self._record(run, lease, step_idx, call, call['name'][:64] or 'unknown', 'rejected',
                               {'status': 'policy', 'summary': f'Not permitted: {exc}'})
            return 'done'
        if tool.per_run is not None:
            earlier = [c for c in await asyncio.to_thread(self.store.tool_calls, run['id'])
                       if c['name'] == tool.name and c['state'] not in {'rejected', 'failed'}]
            if len(earlier) >= tool.per_run:
                await self._record(run, lease, step_idx, call, tool.name, 'rejected',
                                   {'status': 'policy', 'summary': f'{tool.name} may be used at most {tool.per_run} time(s) per run; '
                                                                   'wait for the owner to answer.'}, version=tool.version)
                return 'done'
        try:
            raw = json.loads(call['arguments'] or '{}')
            if not isinstance(raw, dict): raise ValueError('arguments must be an object')
            args = tool.args.model_validate(raw)
        except (ValueError, ValidationError) as exc:
            detail = clip(invalid_arguments(exc), 1500)
            await self._record(run, lease, step_idx, call, tool.name, 'rejected', {'status': 'invalid', 'summary': f'Invalid arguments: {detail}'},
                               version=tool.version)
            return 'done'
        arguments = args.model_dump(mode='json')
        identity = uuid.uuid4().hex
        ctx = ToolContext(run=run, services=self.services, call_id=identity, operation_id='agent-' + identity)
        if tool.approval:
            if supervised:
                await self._record(run, lease, step_idx, call, tool.name, 'rejected',
                                   {'status': 'policy', 'summary': 'Only one supervised action can be proposed per step. Propose it again after this one settles.'},
                                   version=tool.version, arguments=arguments)
                return 'done'
            if run['role'] == 'coding_agent' and usage['repairs'] > budget.repairs:
                await self._record(run, lease, step_idx, call, tool.name, 'rejected',
                                   {'status': 'policy', 'summary': 'Repair budget exhausted. Stop and report the failure to the Coordinator.'},
                                   version=tool.version, arguments=arguments)
                return 'done'
            if run['role'] == 'coding_agent':
                # Packages named on the approved roadmap install under that approval, before analysis.
                named = tool.name == 'install_packages' and await asyncio.to_thread(
                    self._install_covered, run.get('notebook_id'), arguments.get('specs') or [])
                reason = None if named else await asyncio.to_thread(
                    self._repair_violation, run['id'], tool.name, args, run.get('notebook_id'))
                if reason:
                    await self._record(run, lease, step_idx, call, tool.name, 'rejected', {'status': 'policy', 'summary': reason},
                                       version=tool.version, arguments=arguments)
                    return 'done'
            try:
                binding = await tool.bind(ctx, args)
            except ToolError as exc:
                await self._record(run, lease, step_idx, call, tool.name, 'rejected', {'status': exc.kind, 'summary': str(exc)},
                                   version=tool.version, arguments=arguments)
                return 'done'
            if run['role'] == 'coding_agent' and tool.name in {'insert_code_cell', 'insert_markdown_cell', 'replace_cell_source'}:
                reason = _forbidden_cell(tool.name, getattr(args, 'source', '') or '')
                if reason:
                    await self._record(run, lease, step_idx, call, tool.name, 'rejected', {'status': 'policy', 'summary': reason},
                                       version=tool.version, arguments=arguments)
                    return 'done'
            if tool.name == 'install_packages':
                missing = await self._missing_specs(binding)
                if missing is not None:
                    if not missing:
                        await self._record(run, lease, step_idx, call, tool.name, 'rejected',
                                           {'status': 'policy', 'summary': 'These packages are already installed; nothing was installed again.'},
                                           version=tool.version, arguments=arguments)
                        return 'done'
                    binding = {**binding, 'specs': missing}
                if self._same_install(await asyncio.to_thread(self.store.tool_calls, run['id']), binding):
                    await self._record(run, lease, step_idx, call, tool.name, 'rejected',
                                       {'status': 'policy', 'summary': 'This install (same environment and packages) was already '
                                        'proposed in this run; it is not proposed again.'},
                                       version=tool.version, arguments=arguments)
                    return 'done'
                if await asyncio.to_thread(self._install_covered, run.get('notebook_id'), binding.get('specs') or []):
                    preview = tool.preview(ctx, args, binding)
                    value = digest(tool, arguments, binding, run['id'])
                    row = await asyncio.to_thread(self.store.add_tool_call, run['id'], lease, step_idx=step_idx, provider_call_id=call['id'],
                        name=tool.name, version=tool.version, arguments=arguments, binding=binding, digest_value=value,
                        state='executing', identity=identity, event=('plan_covered', {'tool': tool.name}))
                    await self._execute(run, lease, tool, row, usage, started=False)
                    return 'supervised'
                if run['role'] == 'coding_agent':
                    usage['repairs'] += 1  # An install that is not on the approved list counts as a repair.
            preview = tool.preview(ctx, args, binding)
            value = digest(tool, arguments, binding, run['id'])
            if tool.name in PLAN_COVERED and await asyncio.to_thread(self._plan_grant, run.get('notebook_id')):
                # The owner already approved this roadmap. Edits, runs and the next assignment
                # proceed under that approval. The binding and digest are still recorded.
                row = await asyncio.to_thread(self.store.add_tool_call, run['id'], lease, step_idx=step_idx, provider_call_id=call['id'],
                    name=tool.name, version=tool.version, arguments=arguments, binding=binding, digest_value=value,
                    state='executing', identity=identity, event=('plan_covered', {'tool': tool.name}))
                await self._execute(run, lease, tool, row, usage, started=False)
                return 'supervised'
            await asyncio.to_thread(self.store.add_tool_call, run['id'], lease, step_idx=step_idx, provider_call_id=call['id'],
                name=tool.name, version=tool.version, arguments=arguments, binding=binding, digest_value=value,
                state='awaiting_approval', identity=identity,
                approval={'preview': preview, 'notebook_id': binding.get('notebook_id') or run.get('notebook_id'),
                          'project_id': binding.get('project_id') or run.get('project_id'),
                          'revision': binding.get('revision', binding.get('roadmap_revision')), 'ttl': self.approval_ttl},
                event=('approval_requested', {'tool': tool.name, 'title': preview.get('title', tool.name)}))
            return 'wait'
        if tool.name == 'ask_owner':
            rounds = await asyncio.to_thread(self._question_rounds, run['conversation_id'])
            if rounds >= QUESTION_ROUND_LIMIT:
                await self._record(run, lease, step_idx, call, tool.name, 'rejected',
                                   {'status': 'policy', 'summary': 'Question limit reached (6). Propose a roadmap from the answers you have, '
                                    'or wait until the owner says to plan now.'},
                                   version=tool.version, arguments=arguments)
                return 'done'
        row = await asyncio.to_thread(self.store.add_tool_call, run['id'], lease, step_idx=step_idx, provider_call_id=call['id'],
            name=tool.name, version=tool.version, arguments=arguments, state='executing', identity=identity,
            event=('tool_started', {'tool': tool.name}))
        await self._execute(run, lease, tool, row, usage, started=False)
        return 'done'

    async def _execute(self, run, lease, tool, call, usage, started=True):
        args = tool.args.model_validate(call['arguments'])
        ctx = ToolContext(run=run, services=self.services, call_id=call['id'], operation_id=call['operation_id'])
        if call['state'] != 'executing':
            # Durable intent before the side effect: the reconciliation anchor.
            await asyncio.to_thread(self.store.set_call, call['id'], run['id'], lease, state='executing', started=True,
                                    event=('tool_started', {'tool': tool.name}))
        side_effect = tool.idempotency not in SIDE_EFFECT_FREE
        try:
            result = await asyncio.wait_for(tool.execute(ctx, args, call['binding']), timeout=tool.timeout)
            state = 'succeeded'
        except ToolUncertain as exc:
            result, state = {'status': 'uncertain', 'summary': str(exc)}, 'uncertain'
        except ToolError as exc:
            result, state = {'status': exc.kind, 'summary': str(exc)}, 'failed'
        except asyncio.TimeoutError:
            result = {'status': 'uncertain' if side_effect else 'error',
                      'summary': f'{tool.name} did not settle within {int(tool.timeout)}s' + ('; its outcome is unknown and it will not be retried automatically' if side_effect else '')}
            state = 'uncertain' if side_effect else 'failed'
        except (ApplicationError, OSError) as exc:
            result = {'status': 'uncertain' if side_effect else 'error', 'summary': f'{tool.name} failed: {clip(str(exc), 300)}'}
            state = 'uncertain' if side_effect else 'failed'
        result.setdefault('status', 'ok')
        if tool.name == 'execute_cell' and result.get('status') == 'error' and state == 'succeeded':
            usage['repairs'] += 1
        partial = (await asyncio.to_thread(self.store.tool_call, run['id'], call['step_idx'], call['provider_call_id']))['result'] or {}
        result = {**{k: v for k, v in partial.items() if k == 'execution_id'}, **result}
        await asyncio.to_thread(self.store.set_call, call['id'], run['id'], lease, state=state, result=result,
                                event=('tool_result', {'tool': tool.name, **_public(result)}))
        if state == 'succeeded':
            # After the durable 'succeeded' state, never from inside the tool. A crash
            # before this point is covered by the recovery sweep (same operation ID).
            await self._kickoff_after_create(run, lease, call, result)
        await asyncio.to_thread(self.store.add_step, run['id'], lease, 'tool',
                                {'tool_call_id': call['provider_call_id'], 'content': _model_content(result)})

    async def _complete(self, run, lease, content, usage):
        role = self.policy.role(run['role'])
        content = content.strip() or '(No reply was produced.)'
        calls = await asyncio.to_thread(self.store.tool_calls, run['id'])
        links = {}
        for call in calls:
            if call['state'] == 'succeeded':
                for key, value in ((call['result'] or {}).get('links') or {}).items():
                    links[key] = value
        message_links = {}
        if run['role'] == 'home_coordinator' and links.get('notebook_id'):
            message_links['notebook_id'] = links['notebook_id']
        if run['role'] == 'coding_agent':
            record, receipt_id, receipt_cell = await asyncio.to_thread(self._coding_record, run)
            content = f'{content}\n\n{record}'
            if receipt_id:
                message_links.update(execution_receipt_id=receipt_id, cell_id=receipt_cell)
            elif links.get('cell_id'):
                message_links['cell_id'] = links['cell_id']
        if run['role'] == 'coding_agent' and run.get('task'): message_links['task_id'] = run['task']['task_id']

        def post():
            body = dict(operation_id='agent-reply-' + run['id'], content=clip(content, 30000), **{k: v for k, v in message_links.items() if v})
            try:
                return self.services.app.message_append(run['conversation_id'], m.MessageCreate(**body), author_role=role.author)
            except ApplicationError as exc:
                if exc.status_code not in {404, 409, 422}: raise
                # A referenced cell/receipt/task may have changed; the reply itself must still persist.
                return self.services.app.message_append(run['conversation_id'], m.MessageCreate(
                    operation_id='agent-reply-plain-' + run['id'], content=clip(content, 30000)), author_role=role.author)
        message = await asyncio.to_thread(post)
        # One task write per finished run (replaces the former agent-evidence-<run> append): a verified
        # completion carries the evidence; otherwise the report is kept as unverified evidence.
        await self._settle(run, 'completed', message=message, report=content)
        await asyncio.to_thread(self.store.finish, run['id'], lease, 'completed', usage=usage,
                                result={'message_id': message['id'], 'links': message_links},
                                event=('reply_posted', {'message_id': message['id'], 'author': role.author}))
        await self._continue_plan({**run, 'state': 'completed'})

    # ------------------------------------------------------------------ recovery
    async def recover(self):
        """Reconcile runs a previous control plane left running. Never blindly replays effects."""
        for stale in await asyncio.to_thread(self.store.unowned_active_runs):
            run = await asyncio.to_thread(self.store.recover_claim, stale['id'], self.owner)
            lease = (self.owner, run['fence'])
            run['_lease'] = lease
            uncertain = []
            for call in await asyncio.to_thread(self.store.tool_calls, run['id'], 'executing'):
                tool = REGISTRY[call['name']]
                ctx = ToolContext(run=run, services=self.services, call_id=call['id'], operation_id=call['operation_id'])
                if tool.idempotency in SIDE_EFFECT_FREE or tool.reconcile is None:
                    outcome, result = 'not_applied', None  # read-only, or operation-ID idempotent creation
                else:
                    partial = {**(call['result'] or {}), 'started_at': call['started_at'] or call['created_at']}
                    try:
                        outcome, result = await tool.reconcile(ctx, tool.args.model_validate(call['arguments']), call['binding'], partial)
                    except Exception as exc:
                        outcome, result = 'uncertain', {'summary': f'Reconciliation failed ({type(exc).__name__}); not retried'}
                if outcome == 'not_applied':
                    await asyncio.to_thread(self.store.set_call, call['id'], run['id'], lease, state='approved',
                                            event=('tool_reconciled', {'tool': call['name'], 'outcome': 'not_applied'}))
                    continue
                state = {'succeeded': 'succeeded', 'failed': 'failed'}.get(outcome, 'uncertain')
                result = {'status': (result or {}).get('status', 'ok' if state == 'succeeded' else state), **(result or {})}
                await asyncio.to_thread(self.store.set_call, call['id'], run['id'], lease, state=state, result=result,
                                        event=('tool_reconciled', {'tool': call['name'], 'outcome': state, **_public(result)}))
                if state == 'succeeded':
                    await self._kickoff_after_create(run, lease, call, result)
                await asyncio.to_thread(self.store.add_step, run['id'], lease, 'tool',
                                        {'tool_call_id': call['provider_call_id'], 'content': _model_content(result)})
                if state == 'uncertain': uncertain.append(call['name'])
            if run['cancel_requested']:
                await asyncio.to_thread(self.store.finish, run['id'], lease, 'cancelled',
                                        event=('run_cancelled', {'note': 'Cancelled during restart recovery.'}))
                await self._settle(run, 'cancelled')
            elif uncertain:
                await asyncio.to_thread(self.store.finish, run['id'], lease, 'interrupted', error='Uncertain side effect after restart',
                                        event=('run_interrupted', {'reason': 'A side effect could not be verified after restart; it was not retried.',
                                                                   'tools': uncertain}))
                await self._settle(run, 'interrupted', reason='interrupted by a server restart; the outcome of '
                                   + ', '.join(uncertain) + ' could not be verified and was not retried')
            else:
                await asyncio.to_thread(self.store.update, run['id'], lease, state='queued', owner=None,
                                        event=('run_recovered', {'note': 'Resumed after server restart from persisted steps.'}))
        # A crash after a create call reached 'succeeded' but before its kickoff started leaves
        # no other trace: start any missing kickoff. The operation ID makes this exactly-once,
        # and creations from before Phase 4D (no origin_message_id) never get a kickoff.
        for call in await asyncio.to_thread(self.store.tool_calls, None, 'succeeded'):
            if call['name'] == 'create_project_notebook':
                await self._kickoff_after_create({'id': call['run_id']}, None, call, call['result'], record=False)
