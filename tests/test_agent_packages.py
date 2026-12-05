"""Phase 4D-B/4b: the approval-gated install_packages tool and the repair-rule extension."""
import asyncio

import pytest_asyncio

from agents.demo import DemoProvider, PACKAGE_CODE
from agents.policy import ROLES
from agents.tools import REGISTRY, ToolContext, reconcile_install
from application import models as m
from runtime.environments import WORKSPACE_DEFAULT
from runtime.packages import PYPI_WARNING, validate_specs
from agent_support import Harness, call, op, reply
from test_agent_coding import ERROR_OUTPUT, OK_OUTPUT, FakeService, Roles, approve_all, assign, insert

MISSING_OUTPUT = [{'output_type': 'error', 'ename': 'ModuleNotFoundError',
                   'evalue': "No module named 'missing_mod'", 'traceback': []}]


class ImportService(FakeService):
    """FakeService plus a 'missing' mode: an applied ModuleNotFoundError receipt."""

    async def submit(self, notebook, cell, revision, *, kernel_id=None, timeout=30, execution_id=None):
        if self.modes and self.modes[0] == 'missing':
            self.modes.pop(0)
            receipt, _ = await asyncio.to_thread(self.store.begin, notebook, cell, revision, execution_id)
            self.begun.append(receipt['execution_id'])
            await asyncio.to_thread(self.store.finish, notebook, receipt['execution_id'],
                                    {'status': 'error', 'outputs': MISSING_OUTPUT, 'execution_count': 1})
            return receipt
        return await super().submit(notebook, cell, revision, kernel_id=kernel_id, timeout=timeout, execution_id=execution_id)


class FakeEnvironments:
    @staticmethod
    def env_id(project):
        return project or WORKSPACE_DEFAULT


class FakeInstaller:
    """Records submissions; outcomes come from a queue ('succeeded' | 'failed' | 'uncertain')."""

    def __init__(self, outcomes=()):
        self.environments, self.outcomes, self.submitted, self.records = FakeEnvironments(), list(outcomes), [], {}

    async def submit(self, env_id, operation_id, specs, requested_by):
        self.submitted.append((env_id, operation_id, validate_specs(specs), requested_by))
        state = self.outcomes.pop(0) if self.outcomes else 'succeeded'
        record = {'id': op(), 'env_id': env_id, 'operation_id': operation_id, 'specs': specs, 'state': state,
                  'requested_by': requested_by, 'output_tail': 'Successfully installed', 'error': None if state == 'succeeded' else state}
        self.records[operation_id] = record
        return record

    async def wait(self, install_id):
        return next(r for r in self.records.values() if r['id'] == install_id)

    def by_operation(self, operation_id):
        return self.records.get(operation_id)


@pytest_asyncio.fixture
async def make(tmp_path):
    created = []

    async def factory(roles=None, modes=(), outcomes=(), provider=None):
        harness = Harness(tmp_path, provider or roles or Roles())
        harness.service = ImportService(harness.notebooks, modes)
        harness.app.state.notebook_service = harness.service
        harness.installer = FakeInstaller(outcomes)
        created.append(harness)
        await harness.start()
        harness.runtime.services.packages = lambda: harness.installer
        return harness
    yield factory
    for harness in created:
        await harness.stop(); harness.close()


def setup(h, title='Load the data'):
    nid, project, conversation = h.project_notebook(cells=['owner_cell = 1'])
    roadmap = h.application.roadmap_create(m.RoadmapCreate(operation_id=op(), project_id=project, notebook_id=nid,
        objective='Analyse', tasks=[m.Task(id='t1', title=title, acceptance_criteria=['It runs'])]))
    return nid, project, conversation, roadmap


def states(h, run):
    return [(c['name'], c['state'], (c['result'] or {}).get('status')) for c in h.runtime.store.tool_calls(run['id'])]


def task_status(h, roadmap):
    return h.application.get(roadmap['id'], 'roadmap')['data']['tasks'][0]['status']


class Cell:
    def __init__(self): self.id = None

    def run_inserted(self, last):
        self.id = last['data']['cell_id']
        return call('execute_cell', cell_id=self.id)

    def run(self, last=None):
        return call('execute_cell', cell_id=self.id)

    def install(self, *specs):
        return lambda last: call('install_packages', specs=list(specs or ['missing-mod']), explanation='Missing module')

    def replace(self, source):
        return lambda last: call('replace_cell_source', cell_id=self.id, source=source, explanation='repair')


def test_registry_and_roles_expose_an_approval_gated_install():
    tool = REGISTRY['install_packages']
    assert tool.approval is True and tool.capability == 'install:packages' and tool.idempotency == 'operation_id'
    for role in ('coding_agent', 'notebook_coordinator'):
        assert 'install_packages' in ROLES[role].tools and 'install:packages' in ROLES[role].capabilities
    assert 'install_packages' not in ROLES['home_coordinator'].tools


async def test_success_install_then_rerun_same_cell_completes_the_task(make):
    cell = Cell()
    h = await make(Roles(coder=[insert('import missing_mod'), cell.run_inserted, cell.install(),
                                cell.replace('x = 1'),          # after a succeeded install only the re-run is allowed
                                cell.run, reply('Installed and re-ran.')]), modes=['missing', 'ok'])
    nid, project, conversation, roadmap = setup(h)
    run = (await assign(h, roadmap)).json()
    for _ in range(2):
        await h.settle(run['id']); await h.approve(run['id'])
    await h.settle(run['id'])
    approval = h.pending_approval(run['id'])
    assert approval['tool'] == 'install_packages'
    assert approval['preview'] == {'title': 'Install packages', 'environment': project, 'scope': 'project environment',
                                   'specs': ['missing-mod'], 'explanation': 'Missing module', 'warning': PYPI_WARNING}
    assert h.installer.submitted == []  # Nothing is installed before approval.
    assert await approve_all(h, run['id']) == 'completed'
    install = next(c for c in h.runtime.store.tool_calls(run['id']) if c['name'] == 'install_packages')
    assert install['binding'] == {'env_id': project, 'specs': ['missing-mod']}
    assert h.installer.submitted == [(project, install['operation_id'], ['missing-mod'], 'coding_agent')]
    assert states(h, run) == [('insert_code_cell', 'succeeded', 'ok'), ('execute_cell', 'succeeded', 'error'),
                              ('install_packages', 'succeeded', 'ok'), ('replace_cell_source', 'rejected', 'policy'),
                              ('execute_cell', 'succeeded', 'ok')]
    rejected = next(c for c in h.runtime.store.tool_calls(run['id']) if c['state'] == 'rejected')
    assert 'next action must be execute_cell on cell' in rejected['result']['summary']
    receipts = h.notebooks.executions(nid)
    assert [r['state'] for r in receipts] == ['applied', 'applied'] and receipts[0]['cell_id'] == receipts[1]['cell_id']
    assert task_status(h, roadmap) == 'completed'
    assert h.runtime.store.get_run(run['id'])['usage']['repairs'] == 2  # The error and the install proposal.


async def test_denied_install_is_not_reproposed_and_the_normal_rule_applies(make):
    cell = Cell()
    h = await make(Roles(coder=[insert('import missing_mod'), cell.run_inserted, cell.install(),
                                cell.install(),                   # second proposal for the same failed execution → policy
                                cell.replace('print("no import")'), cell.run, reply('Worked around it.')]),
                   modes=['missing', 'ok'])
    nid, project, conversation, roadmap = setup(h)
    run = (await assign(h, roadmap)).json()
    for _ in range(2):
        await h.settle(run['id']); await h.approve(run['id'])
    await h.settle(run['id'])
    await h.approve(run['id'], 'deny')
    assert await approve_all(h, run['id']) == 'completed'
    assert states(h, run) == [('insert_code_cell', 'succeeded', 'ok'), ('execute_cell', 'succeeded', 'error'),
                              ('install_packages', 'denied', 'denied'), ('install_packages', 'rejected', 'policy'),
                              ('replace_cell_source', 'succeeded', 'ok'), ('execute_cell', 'succeeded', 'ok')]
    assert h.installer.submitted == []
    rejected = next(c for c in h.runtime.store.tool_calls(run['id']) if c['state'] == 'rejected')
    assert 'At most one install_packages proposal' in rejected['result']['summary']


async def test_install_counts_against_the_repair_budget(make):
    cell = Cell()
    h = await make(Roles(coder=[insert('import missing_mod'), cell.run_inserted, cell.install(), cell.run,
                                cell.install('other-mod'),         # repairs 3 > 2 → budget exhausted
                                reply('Stopped.')]), modes=['missing', 'missing'])
    nid, project, conversation, roadmap = setup(h)
    run = (await assign(h, roadmap)).json()
    assert await approve_all(h, run['id']) == 'completed'
    assert states(h, run)[-1] == ('install_packages', 'rejected', 'policy')
    assert 'Repair budget exhausted' in h.runtime.store.tool_calls(run['id'])[-1]['result']['summary']
    assert len(h.installer.submitted) == 1 and task_status(h, roadmap) != 'completed'


async def test_install_only_after_an_import_error(make):
    cell = Cell()
    h = await make(Roles(coder=[cell.install(),                                         # nothing failed yet → policy
                                insert('1 / 0'), cell.run_inserted, cell.install(),     # ZeroDivisionError → policy
                                reply('Stopped.')]), modes=['error'])
    nid, project, conversation, roadmap = setup(h)
    run = (await assign(h, roadmap)).json()
    assert await approve_all(h, run['id']) == 'completed'
    assert [s[:2] for s in states(h, run)] == [('install_packages', 'rejected'), ('insert_code_cell', 'succeeded'),
                                               ('execute_cell', 'succeeded'), ('install_packages', 'rejected')]
    for c in h.runtime.store.tool_calls(run['id']):
        if c['state'] == 'rejected':
            assert 'only after a cell this task ran failed with ModuleNotFoundError or ImportError' in c['result']['summary']
    assert h.installer.submitted == []


async def test_failed_install_falls_back_to_the_normal_repair_rule(make):
    cell = Cell()
    h = await make(Roles(coder=[insert('import missing_mod'), cell.run_inserted, cell.install(),
                                cell.install(), cell.replace('print(1)'), cell.run, reply('Done without it.')]),
                   modes=['missing', 'ok'], outcomes=['failed'])
    nid, project, conversation, roadmap = setup(h)
    run = (await assign(h, roadmap)).json()
    assert await approve_all(h, run['id']) == 'completed'
    assert states(h, run) == [('insert_code_cell', 'succeeded', 'ok'), ('execute_cell', 'succeeded', 'error'),
                              ('install_packages', 'failed', 'error'), ('install_packages', 'rejected', 'policy'),
                              ('replace_cell_source', 'succeeded', 'ok'), ('execute_cell', 'succeeded', 'ok')]
    failed = next(c for c in h.runtime.store.tool_calls(run['id']) if c['state'] == 'failed')
    assert failed['result']['summary'].startswith('Install of missing-mod failed') and len(h.installer.submitted) == 1


async def test_coordinator_install_requires_approval_and_same_install_is_rejected(make):
    h = await make(Roles(coordinator=[call('install_packages', specs=['numpy'], explanation='needed'),
                                      call('install_packages', specs=['numpy'], explanation='again'),
                                      call('install_packages', specs=['pandas'], explanation='other'),
                                      reply('Installed pandas.')]))
    nid, project, conversation = h.project_notebook()
    run = await h.ask(conversation, 'Please install numpy')
    await h.settle(run['id'])
    assert h.pending_approval(run['id'])['tool'] == 'install_packages' and h.installer.submitted == []
    await h.approve(run['id'], 'deny')
    await h.settle(run['id'])
    await h.approve(run['id'])
    assert (await h.settle(run['id']))['state'] == 'completed'
    assert states(h, run) == [('install_packages', 'denied', 'denied'), ('install_packages', 'rejected', 'policy'),
                              ('install_packages', 'succeeded', 'ok')]
    assert 'already proposed in this run' in h.runtime.store.tool_calls(run['id'])[1]['result']['summary']
    (submitted,) = h.installer.submitted
    assert submitted[0] == project and submitted[2] == ['pandas'] and submitted[3] == 'coordinator'


async def test_reconcile_uses_the_journal_by_operation_id(make):
    h = await make()
    nid, project, conversation = h.project_notebook()
    ctx = ToolContext(run={'id': 'r', 'role': 'coding_agent', 'notebook_id': nid}, services=h.runtime.services,
                      call_id='c', operation_id='agent-c')
    assert await reconcile_install(ctx, None, None, None) == ('not_applied', None)
    base = {'id': 'i', 'env_id': project, 'operation_id': 'agent-c', 'specs': ['numpy'], 'output_tail': '', 'error': None}
    for state, outcome in (('running', 'uncertain'), ('uncertain', 'uncertain'), ('failed', 'failed'), ('succeeded', 'succeeded')):
        h.installer.records['agent-c'] = {**base, 'state': state}
        assert (await reconcile_install(ctx, None, None, None))[0] == outcome
    assert h.installer.submitted == []  # Never re-run.


async def test_no_installer_means_the_proposal_is_rejected(make):
    cell = Cell()
    h = await make(Roles(coder=[insert('import missing_mod'), cell.run_inserted, cell.install(), reply('Cannot install.')]),
                   modes=['missing'])
    h.runtime.services.packages = lambda: None
    nid, project, conversation, roadmap = setup(h)
    run = (await assign(h, roadmap)).json()
    assert await approve_all(h, run['id']) == 'completed'
    assert states(h, run)[-1] == ('install_packages', 'rejected', 'policy')


async def test_demo_coding_agent_installs_the_missing_package_and_reruns(make):
    h = await make(provider=DemoProvider(), modes=['missing', 'ok'])
    nid, project, conversation, roadmap = setup(h, title='Import europa_test_pkg')
    run = (await assign(h, roadmap)).json()
    await h.settle(run['id'])
    assert h.pending_approval(run['id'])['preview']['source'] == PACKAGE_CODE
    assert await approve_all(h, run['id']) == 'completed'
    assert [c['name'] for c in h.runtime.store.tool_calls(run['id'])] == ['insert_code_cell', 'execute_cell', 'install_packages', 'execute_cell']
    assert h.installer.submitted[0][2] == ['missing_mod'] and task_status(h, roadmap) == 'completed'


async def test_demo_reports_a_denied_install_and_does_not_loop(make):
    h = await make(provider=DemoProvider(), modes=['missing'])
    nid, project, conversation, roadmap = setup(h, title='Import europa_test_pkg')
    run = (await assign(h, roadmap)).json()
    for _ in range(2):
        await h.settle(run['id']); await h.approve(run['id'])
    await h.settle(run['id'])
    await h.approve(run['id'], 'deny')
    assert (await h.settle(run['id']))['state'] == 'completed'
    assert [c['state'] for c in h.runtime.store.tool_calls(run['id'])][-1] == 'denied'
    assert 'You denied the package install' in h.messages(conversation)[-1]['data']['content']
    assert h.installer.submitted == []
