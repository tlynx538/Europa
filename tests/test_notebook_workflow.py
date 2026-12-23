"""Notebook folder as kernel cwd, questions before a plan, and the approved package list."""
import asyncio

import pytest

from agents.runtime import _forbidden_cell
from application import models as m
from runtime.contracts import RuntimeErrorBase, RuntimeSpec
from runtime.local import LocalRuntimeProvider
from runtime.packages import validate_specs
from runtime.supervisor import RuntimeSupervisor
from workspace.browser import WorkspaceBrowser, WorkspaceError
from agent_support import Harness, call, op, reply
from test_agent_coding import FakeService, Roles, approve_all, assign, coding_runs, execute_inserted, task
from test_agent_packages import FakeInstaller


class _Capture(LocalRuntimeProvider):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.captured = None

    async def start(self, runtime_id):
        self.captured = self._runtimes[runtime_id].spec.working_directory
        raise RuntimeErrorBase('captured')


@pytest.mark.asyncio
async def test_kernel_cwd_is_the_notebook_folder_and_the_temp_dir_is_not_the_project(tmp_path):
    folder = tmp_path / 'boston-house-pricing'
    folder.mkdir()
    (folder / 'boston.txt').write_text('CRIM\n')
    (tmp_path / 'runtimes').mkdir()
    provider = _Capture(root=tmp_path / 'runtimes')
    with pytest.raises(RuntimeErrorBase, match='captured'):
        await provider.provision(RuntimeSpec('nb', working_directory=folder))
    assert provider.captured == folder
    assert (folder / 'boston.txt').read_text() == 'CRIM\n'
    assert list((tmp_path / 'runtimes').glob('europa-runtime-*')) == []


@pytest.mark.asyncio
async def test_symlink_working_directory_is_rejected(tmp_path):
    folder = tmp_path / 'real'
    folder.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(folder, target_is_directory=True)
    provider = LocalRuntimeProvider(root=tmp_path / 'runtimes')
    with pytest.raises(RuntimeErrorBase, match='symlink'):
        await provider.provision(RuntimeSpec('nb', working_directory=link))
    assert folder.is_dir()


def test_directory_walk_does_not_follow_a_symlink(tmp_path):
    root = tmp_path / 'ws'
    (root / 'boston-house-pricing').mkdir(parents=True)
    (root / 'boston-house-pricing' / 'boston.txt').write_text('x')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (root / 'alias').symlink_to(outside, target_is_directory=True)
    browser = WorkspaceBrowser(root)
    try:
        assert browser.directory_path('boston-house-pricing') == str(root / 'boston-house-pricing')
        with pytest.raises(WorkspaceError):
            browser.directory_path('alias')
    finally:
        browser.close()


@pytest.mark.asyncio
async def test_supervisor_uses_the_notebook_directory_and_refuses_a_different_one(tmp_path):
    folder = tmp_path / 'boston-house-pricing'
    folder.mkdir()
    seen = []

    class Provider:
        async def provision(self, spec):
            seen.append(spec.working_directory)
            raise RuntimeErrorBase('stop before launch')

        async def destroy(self, runtime_id):
            return None

    async def resolve(notebook_id):
        if notebook_id == 'missing':
            raise RuntimeErrorBase('Notebook has no verified workspace location; its kernel was not started')
        return folder

    supervisor = RuntimeSupervisor({'local': Provider()}, directory_resolver=resolve)
    with pytest.raises(RuntimeErrorBase, match='stop before launch'):
        await supervisor.client_for('notebook')
    assert seen == [folder]
    with pytest.raises(RuntimeErrorBase, match='no verified workspace location'):
        await supervisor.client_for('missing')
    supervisor.notebooks['notebook'] = 'runtime-1'
    supervisor.directories['notebook'] = folder / 'elsewhere'
    with pytest.raises(RuntimeErrorBase, match='different directory'):
        await supervisor.client_for('notebook')
    seen.clear()
    with pytest.raises(RuntimeErrorBase, match='stop before launch'):
        await supervisor.client_for()  # startup gateway keeps the private work dir
    assert seen == [None]


def test_discovery_and_substitute_datasets_are_forbidden():
    assert _forbidden_cell('insert_code_cell', 'import os\nprint(os.listdir("."))\n')
    assert _forbidden_cell('insert_code_cell', 'from sklearn.datasets import fetch_openml\n')
    assert _forbidden_cell('insert_markdown_cell', 'No txt dataset file found.')
    assert _forbidden_cell('insert_code_cell', 'print(sorted(globals()))\n')
    assert _forbidden_cell('insert_code_cell', 'import importlib.metadata\nprint(list(importlib.metadata.distributions()))\n')
    assert _forbidden_cell('insert_code_cell', 'import pandas as pd\ndf = pd.read_csv("boston.txt")\n') is None
    assert _forbidden_cell('insert_code_cell', 'print(dir(df))\n') is None


@pytest.mark.asyncio
async def test_coding_agent_does_not_insert_a_directory_listing(tmp_path):
    h = Harness(tmp_path, Roles(coder=[
        call('insert_code_cell', source='import os\nprint(os.listdir("."))\n', explanation='find the dataset'),
        reply('I will not search for a dataset.'),
    ]))
    await h.start()
    try:
        nid, _project, _conversation, roadmap = _roadmap(h)
        response = await h.http('post', 'agent/tasks/assign', json={
            'operation_id': op(), 'roadmap_id': roadmap['id'], 'task_id': 't1'})
        assert response.status_code < 300
        (run,) = coding_runs(h)
        assert (await h.settle(run['id']))['state'] == 'completed'
        (attempt,) = h.runtime.store.tool_calls(run['id'])
        assert attempt['name'] == 'insert_code_cell' and attempt['state'] == 'rejected'
        assert 'relative path' in attempt['result']['summary']
        document = h.notebooks.open(nid)
        assert len(document['cells']) == 1
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_approved_package_list_installs_first_and_a_stranger_waits(tmp_path):
    h = Harness(tmp_path, Roles(
        coordinator=[
            call('propose_roadmap', objective='Load the file the owner named', rationale='no assumed dataset',
                 packages=['europa_test_pkg'],
                 tasks=[{'key': 'load', 'title': 'Load the file', 'acceptance_criteria': ['The shape prints'],
                         'depends_on': []}]),
            reply('Saved the plan.'),
        ],
        coder=[
            call('install_packages', specs=['europa_test_pkg'], explanation='named on the approved plan'),
            call('insert_code_cell', source='import europa_test_pkg\nprint(europa_test_pkg.VALUE)\n', explanation='import'),
            call('install_packages', specs=['numpy'], explanation='not on the plan'),
        ],
    ), runtime_options={'auto_continue': True})
    await h.start()
    installer = FakeInstaller()
    h.runtime.services.packages = lambda: installer
    try:
        _nid, project, conversation, _existing = _roadmap(h)
        run = await h.ask(conversation, 'Plan now. No dataset.')
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        await h.approve(run['id'])
        assert (await h.settle(run['id']))['state'] == 'completed'
        (coding,) = [item for item in coding_runs(h) if item['id'] != run['id']]
        assert (await h.settle(coding['id']))['state'] == 'completed'
        calls = h.runtime.store.tool_calls(coding['id'])
        assert [c['name'] for c in calls] == ['install_packages', 'insert_code_cell', 'install_packages']
        assert calls[0]['state'] == 'succeeded' and calls[1]['state'] == 'succeeded'
        # Not on the approved list: no install, and no approval card that would let it proceed.
        assert calls[2]['state'] == 'rejected' and calls[2]['result']['status'] == 'policy'
        assert installer.submitted and installer.submitted[0][2] == validate_specs(['europa_test_pkg'])
        assert all('numpy' not in spec for _env, _op, specs, _who in installer.submitted for spec in specs)
        saved = h.application.listing('roadmap', project=project)['items']
        assert saved
    finally:
        await h.stop()
        h.close()


def _roadmap(h):
    nid, project, conversation = h.project_notebook(cells=['owner_cell = 1'])
    roadmap = h.application.roadmap_create(m.RoadmapCreate(
        operation_id=op(), project_id=project, notebook_id=nid, objective='Existing',
        tasks=[m.Task(id='t1', title='Load the file', acceptance_criteria=['The shape prints'])]))
    return nid, project, conversation, roadmap


# --------------------------------------------------------------------------- live-model stalls (2026-12-12)
# A free live model answered "I'll insert a cell…" without a tool call, the run completed, the task
# reset to pending and auto-continue restarted it more than 15 times.

@pytest.mark.asyncio
async def test_a_coder_that_only_describes_work_is_sent_back_once_to_call_the_tool(tmp_path):
    h = Harness(tmp_path, Roles(coder=[
        reply("I'll insert a data quality cell now."),
        call('insert_code_cell', source='print(2)\n', explanation='data quality'),
    ]))
    await h.start()
    try:
        _nid, _project, _conversation, roadmap = _roadmap(h)
        response = await h.http('post', 'agent/tasks/assign', json={
            'operation_id': op(), 'roadmap_id': roadmap['id'], 'task_id': 't1'})
        assert response.status_code < 300
        (run,) = coding_runs(h)
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        assert [c['name'] for c in h.runtime.store.tool_calls(run['id'])] == ['insert_code_cell']
        events = [e['type'] for e in h.runtime.store.events(run['id'], 0, 200)['items']]
        assert events.count('agent_nudged') == 1
        sent = h.provider.calls[-1]['messages']
        assert sent[-1]['role'] == 'user' and 'without calling a tool' in sent[-1]['content']
        assert sum(1 for message in sent if message['role'] == 'system') == 1
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_an_unrun_import_cell_does_not_block_the_next_task(tmp_path):
    h = Harness(tmp_path, Roles(
        coordinator=[
            call('propose_roadmap', objective='Load then explore', rationale='in order', packages=[], tasks=[
                {'key': 'load', 'title': 'Load the file', 'acceptance_criteria': ['The shape prints'], 'depends_on': []},
                {'key': 'eda', 'title': 'Explore', 'acceptance_criteria': ['A chart is saved'], 'depends_on': []},
            ]),
            reply('Saved the plan.'),
        ],
        coder=[
            call('insert_code_cell', source='import pandas as pd\n', explanation='import'),
            call('insert_code_cell', source='print(1)\n', explanation='the check'),
            execute_inserted,
            reply('Loaded the file.'),
            reply('Starting the next task.'),
        ],
    ), runtime_options={'auto_continue': True})
    await h.start()
    h.app.state.notebook_service = FakeService(h.notebooks)
    try:
        _nid, project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Plan now.')
        await h.settle(run['id'])
        await h.approve(run['id'])
        await h.settle(run['id'])
        await h.runtime.idle()
        roadmap = next(item for item in h.application.listing('roadmap', project=project)['items']
                       if item['data']['objective'] == 'Load then explore')
        by_title = {t['title']: t['status'] for t in roadmap['data']['tasks']}
        assert by_title['Load the file'] == 'completed'
        coding = [item for item in coding_runs(h) if item['id'] != run['id']]
        assert coding[0]['task']['title'] == 'Load the file'
        assert any(item['task']['title'] == 'Explore' for item in coding[1:])
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_a_coordinator_that_only_describes_a_roadmap_is_sent_back_once_to_propose_it(tmp_path):
    h = Harness(tmp_path, Roles(coordinator=[
        reply("I'll now draft the roadmap for your approval."),
        call('propose_roadmap', objective='Analyze Black Friday sales', rationale='the answers are in', packages=[],
             tasks=[{'key': 'load', 'title': 'Load train.csv', 'acceptance_criteria': ['The shape prints'], 'depends_on': []}]),
    ]))
    await h.start()
    try:
        _nid, _project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Use train.csv. Plan now.')
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        (proposed,) = h.runtime.store.tool_calls(run['id'])
        assert proposed['name'] == 'propose_roadmap' and proposed['state'] == 'awaiting_approval'
        events = [e['type'] for e in h.runtime.store.events(run['id'], 0, 200)['items']]
        assert events.count('agent_nudged') == 1
        sent = h.provider.calls[-1]['messages']
        assert 'Call propose_roadmap now' in sent[-1]['content']
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_the_nudge_happens_once_and_a_second_text_reply_ends_the_run(tmp_path):
    h = Harness(tmp_path, Roles(coder=[reply("I'll do it."), reply('I cannot load that file.')]))
    await h.start()
    try:
        _nid, _project, _conversation, roadmap = _roadmap(h)
        await h.http('post', 'agent/tasks/assign', json={'operation_id': op(), 'roadmap_id': roadmap['id'], 'task_id': 't1'})
        (run,) = coding_runs(h)
        assert (await h.settle(run['id']))['state'] == 'completed'
        events = [e['type'] for e in h.runtime.store.events(run['id'], 0, 200)['items']]
        assert events.count('agent_nudged') == 1
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_a_task_is_blocked_after_two_runs_that_changed_no_cell(tmp_path):
    h = Harness(tmp_path, Roles(
        coordinator=[
            call('propose_roadmap', objective='Assess data quality', rationale='owner named the file', packages=[],
                 tasks=[{'key': 'quality', 'title': 'Data quality', 'acceptance_criteria': ['Issues are listed'], 'depends_on': []}]),
            reply('Saved the plan.'),
        ],
        coder=[reply("I'll write a data quality cell.")] * 12,
    ), runtime_options={'auto_continue': True})
    await h.start()
    try:
        _nid, project, conversation, _existing = _roadmap(h)
        run = await h.ask(conversation, 'Plan now. No dataset.')
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        await h.approve(run['id'])
        assert (await h.settle(run['id']))['state'] == 'completed'
        await h.runtime.idle()
        runs = [item for item in coding_runs(h) if item['id'] != run['id']]
        for item in runs:
            await h.settle(item['id'])
        await h.runtime.idle()
        runs = coding_runs(h)
        assert len(runs) == 3 and all(item['state'] == 'completed' for item in runs)
        roadmap = next(r for r in h.application.listing('roadmap', project=project)['items'] if r['data']['objective'] == 'Assess data quality')
        (task,) = roadmap['data']['tasks']
        assert task['status'] == 'blocked'
        assert "I'll write a data quality cell." in task['explanation']
        assert 'Previous failure:' in runs[-1]['task']['instructions']
        assert 'Look at this task once' in runs[-1]['task']['instructions']
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_an_empty_reply_asks_for_a_response_before_the_run_finishes(tmp_path):
    h = Harness(tmp_path, Roles(coder=[
        reply(''),
        reply('Group means differ; a t-test is the next cell.'),
        reply('Group means differ; a t-test is the next cell.'),
    ]))
    await h.start()
    try:
        _nid, _project, _conversation, roadmap = _roadmap(h)
        await h.http('post', 'agent/tasks/assign', json={'operation_id': op(), 'roadmap_id': roadmap['id'], 'task_id': 't1'})
        (run,) = coding_runs(h)
        assert (await h.settle(run['id']))['state'] == 'completed'
        events = [e['type'] for e in h.runtime.store.events(run['id'], 0, 200)['items']]
        assert 'reply_required' in events
        assert 'Group means differ' in h.messages(_conversation)[-1]['data']['content']
        assert task(h, roadmap, 't1')['status'] == 'pending'
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_reading_an_unknown_execution_is_a_tool_error_not_a_failed_run(tmp_path):
    h = Harness(tmp_path, Roles(coordinator=[call('read_execution', execution_id='0' * 32), reply('Nothing has run yet.')]))
    await h.start()
    try:
        _nid, _project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Did anything run?')
        assert (await h.settle(run['id']))['state'] == 'completed'
        (read,) = h.runtime.store.tool_calls(run['id'])
        assert read['name'] == 'read_execution' and read['state'] != 'executing'
        assert read['result']['status'] == 'conflict' and 'No execution receipt' in read['result']['summary']
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_the_context_tells_the_agent_to_load_files_by_bare_name(tmp_path):
    h = Harness(tmp_path, Roles(coordinator=[reply('Noted.')]))
    await h.start()
    try:
        _nid, _project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Hello')
        await h.settle(run['id'])
        context = h.provider.calls[-1]['messages'][1]['content']
        assert 'kernel_working_directory' in context and 'bare name' in context
        assert 'upload box' in h.provider.calls[-1]['messages'][0]['content']
    finally:
        await h.stop()
        h.close()


# --------------------------------------------------------------------------- dataset upload into the notebook folder

def test_upload_creates_a_file_without_replacing_one_or_following_a_symlink(tmp_path):
    root = tmp_path / 'ws'
    (root / 'churn').mkdir(parents=True)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (root / 'alias').symlink_to(outside, target_is_directory=True)
    browser = WorkspaceBrowser(root)
    try:
        result = browser.create_file('churn', 'data.csv', [b'a,b\n', b'1,2\n'])
        assert result == {'path': 'churn/data.csv', 'name': 'data.csv', 'size': 8}
        assert (root / 'churn' / 'data.csv').read_bytes() == b'a,b\n1,2\n'
        with pytest.raises(WorkspaceError) as exists:
            browser.create_file('churn', 'data.csv', [b'other'])
        assert exists.value.status_code == 409 and (root / 'churn' / 'data.csv').read_bytes() == b'a,b\n1,2\n'
        for bad in ('.hidden.csv', '../x.csv', 'sub/x.csv', 'work.ipynb', ''):
            with pytest.raises(WorkspaceError):
                browser.create_file('churn', bad, [b'x'])
        with pytest.raises(WorkspaceError):
            browser.create_file('alias', 'data.csv', [b'x'])
        assert list(outside.iterdir()) == []
        assert sorted(p.name for p in (root / 'churn').iterdir()) == ['data.csv']
    finally:
        browser.close()


@pytest.mark.asyncio
async def test_upload_route_puts_the_file_next_to_the_notebook(tmp_path):
    h = Harness(tmp_path, Roles())
    await h.start()
    try:
        nid, _project, _conversation = h.project_notebook(name='Churn', notebook='churn.ipynb')
        response = await h.http('put', f'workspace/notebooks/{nid}/files/telco.csv', content=b'id,churn\n1,Yes\n')
        assert response.status_code == 201 and response.json()['path'] == 'Churn/telco.csv'
        assert (h.root / 'Churn' / 'telco.csv').read_bytes() == b'id,churn\n1,Yes\n'
        again = await h.http('put', f'workspace/notebooks/{nid}/files/telco.csv', content=b'x')
        assert again.status_code == 409
        cross = await h.http('put', f'workspace/notebooks/{nid}/files/x.csv', content=b'x', headers={'origin': 'http://evil.example'})
        assert cross.status_code == 403 and not (h.root / 'Churn' / 'x.csv').exists()
    finally:
        await h.stop()
        h.close()


# --------------------------------------------------------------------------- handoff: completion, chaining, ids, probes, installs, stop


@pytest.mark.asyncio
async def test_a_plan_with_no_dependencies_chains_each_task_on_the_previous(tmp_path):
    h = Harness(tmp_path, Roles(coordinator=[
        call('propose_roadmap', objective='Analyze churn', rationale='in order', packages=[], tasks=[
            {'key': 'load', 'title': 'Load the file', 'acceptance_criteria': ['The shape prints'], 'depends_on': []},
            {'key': 'models', 'title': 'Build classification models', 'acceptance_criteria': ['Models are fit'], 'depends_on': []},
            {'key': 'shap', 'title': 'SHAP explainability', 'acceptance_criteria': ['A SHAP summary is shown'], 'depends_on': []},
        ]),
        reply('Saved the plan.'),
    ]))
    await h.start()
    try:
        _nid, project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Plan now.')
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        await h.approve(run['id'])
        assert (await h.settle(run['id']))['state'] == 'completed'
        roadmap = next(item for item in h.application.listing('roadmap', project=project)['items']
                       if item['data']['objective'] == 'Analyze churn')
        tasks = roadmap['data']['tasks']
        assert [t['dependencies'] for t in tasks] == [[], [tasks[0]['id']], [tasks[1]['id']]]
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_an_explicit_dependency_is_left_unchanged(tmp_path):
    h = Harness(tmp_path, Roles(coordinator=[
        call('propose_roadmap', objective='Two endings', rationale='both after the load', packages=[], tasks=[
            {'key': 'load', 'title': 'Load the file', 'acceptance_criteria': ['The shape prints'], 'depends_on': []},
            {'key': 'left', 'title': 'Left branch', 'acceptance_criteria': ['Left is shown'], 'depends_on': ['load']},
            {'key': 'right', 'title': 'Right branch', 'acceptance_criteria': ['Right is shown'], 'depends_on': ['load']},
        ]),
        reply('Saved the plan.'),
    ]))
    await h.start()
    try:
        _nid, project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Plan now.')
        await h.settle(run['id'])
        await h.approve(run['id'])
        await h.settle(run['id'])
        roadmap = next(item for item in h.application.listing('roadmap', project=project)['items']
                       if item['data']['objective'] == 'Two endings')
        tasks = roadmap['data']['tasks']
        assert tasks[1]['dependencies'] == [tasks[0]['id']] and tasks[2]['dependencies'] == [tasks[0]['id']]
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_a_probe_cell_that_runs_does_not_complete_the_task(tmp_path, monkeypatch):
    monkeypatch.setattr('agents.runtime._forbidden_cell', lambda tool_name, source: None)
    h = Harness(tmp_path, Roles(coder=[
        call('insert_code_cell', source='print(sorted(globals()))\n', explanation='see variables'),
        execute_inserted,
        reply('Checked the variables.'),
    ]))
    await h.start()
    h.app.state.notebook_service = FakeService(h.notebooks)
    try:
        _nid, _project, _conversation, roadmap = _roadmap(h)
        assert (await assign(h, roadmap)).status_code < 300
        (run,) = coding_runs(h)
        assert await approve_all(h, run['id']) == 'completed'
        current = task(h, roadmap, 't1')
        assert current['status'] == 'in_progress' and current['accepted'] is False
        assert 'diagnostic probe' in current['explanation']
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_execute_and_read_execution_keep_the_full_id_in_data_not_the_summary(tmp_path):
    h = Harness(tmp_path, Roles(coder=[
        call('insert_code_cell', source='print(1)\n', explanation='print one'),
        execute_inserted,
        lambda last: call('read_execution', execution_id=last['data']['execution_id']),
        reply('Printed 1.'),
    ]))
    await h.start()
    h.app.state.notebook_service = FakeService(h.notebooks)
    try:
        _nid, _project, _conversation, roadmap = _roadmap(h)
        assert (await assign(h, roadmap)).status_code < 300
        (run,) = coding_runs(h)
        assert await approve_all(h, run['id']) == 'completed'
        calls = h.runtime.store.tool_calls(run['id'])
        executed, read = calls[1], calls[2]
        full = executed['result']['data']['execution_id']
        assert len(full) == 32 and read['result']['data']['execution_id'] == full
        assert executed['result']['summary'] == 'Ran the cell: ok' and read['result']['summary'] == 'Checked a run of a cell: applied'
        current = task(h, roadmap, 't1')
        assert current['status'] == 'completed'
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_read_notebook_can_return_one_cell(tmp_path):
    roles = Roles()
    h = Harness(tmp_path, roles)
    await h.start()
    try:
        nid, _project, conversation = h.project_notebook(cells=['print(1)', 'print(2)'])
        cell_id = h.notebooks.open(nid)['cells'][1]['id']
        roles.coordinator.extend([
            call('read_notebook', cell_id=cell_id),
            call('read_notebook', cell_id='0' * 32),
            reply('Read the second cell.'),
        ])
        run = await h.ask(conversation, 'Read cell 2.')
        assert (await h.settle(run['id']))['state'] == 'completed'
        found, missing = h.runtime.store.tool_calls(run['id'])
        assert found['state'] == 'succeeded' and found['result']['data']['cells'][0]['cell_id'] == cell_id
        assert found['result']['data']['cell_count'] == 1 and found['result']['summary'] == 'Read cell 2'
        assert missing['result']['status'] == 'conflict' and 'Cell does not exist' in missing['result']['summary']
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_an_already_installed_package_is_not_installed_again(tmp_path):
    h = Harness(tmp_path, Roles(
        coordinator=[
            call('propose_roadmap', objective='Explain the model', rationale='packages named', packages=['xgboost', 'shap'],
                 tasks=[{'key': 'explain', 'title': 'Explain', 'acceptance_criteria': ['A plot is saved'], 'depends_on': []}]),
            reply('Saved the plan.'),
        ],
        coder=[
            call('install_packages', specs=['xgboost'], explanation='named on the plan'),
            call('install_packages', specs=['xgboost', 'shap'], explanation='shap is new'),
            call('insert_code_cell', source='print(1)\n', explanation='keep the run from retrying'),
            reply('Installed what was missing.'),
        ],
    ), runtime_options={'auto_continue': True})
    await h.start()
    installer = FakeInstaller()

    async def installed(_env_id):
        return [{'name': 'xgboost', 'version': '2.0', 'source': 'environment'}]

    installer.installed = installed
    h.runtime.services.packages = lambda: installer
    try:
        _nid, _project, conversation, _existing = _roadmap(h)
        run = await h.ask(conversation, 'Plan now.')
        await h.settle(run['id'])
        await h.approve(run['id'])
        await h.settle(run['id'])
        await h.runtime.idle()
        (coding,) = [item for item in coding_runs(h) if item['id'] != run['id']]
        assert (await h.settle(coding['id']))['state'] == 'completed'
        calls = h.runtime.store.tool_calls(coding['id'])
        assert calls[0]['state'] == 'rejected' and 'already installed' in calls[0]['result']['summary']
        assert calls[1]['state'] == 'succeeded' and calls[1]['binding']['specs'] == validate_specs(['shap'])
        assert installer.submitted and installer.submitted[0][2] == validate_specs(['shap'])
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_stop_does_not_start_the_next_ready_task(tmp_path):
    gate = asyncio.Event()

    async def slow(_last):
        await gate.wait()
        return reply('Stopped.')

    h = Harness(tmp_path, Roles(
        coordinator=[
            call('propose_roadmap', objective='Base then two branches', rationale='both ready after the base', packages=[],
                 tasks=[
                     {'key': 'base', 'title': 'Base', 'acceptance_criteria': ['Base prints'], 'depends_on': []},
                     {'key': 'left', 'title': 'Left', 'acceptance_criteria': ['Left prints'], 'depends_on': ['base']},
                     {'key': 'right', 'title': 'Right', 'acceptance_criteria': ['Right prints'], 'depends_on': ['base']},
                 ]),
            reply('Saved the plan.'),
        ],
        coder=[
            call('insert_code_cell', source='print(1)\n', explanation='base'),
            execute_inserted,
            reply('Base is done.'),
            slow,
            call('insert_code_cell', source='print(2)\n', explanation='should not run'),
        ],
    ), runtime_options={'auto_continue': True})
    await h.start()
    h.app.state.notebook_service = FakeService(h.notebooks)
    try:
        _nid, project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Plan now.')
        await h.settle(run['id'])
        await h.approve(run['id'])
        await h.settle(run['id'])
        deadline = asyncio.get_running_loop().time() + 20
        while True:
            runs = [item for item in coding_runs(h) if item['id'] != run['id']]
            if len(runs) >= 2 and runs[-1]['state'] == 'running':
                break
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError([(item['task']['title'], item['state']) for item in runs])
            await asyncio.sleep(0.02)
        left = runs[-1]
        assert (await h.runtime.cancel(left['id']))['state'] == 'cancelling'
        gate.set()
        assert (await h.settle(left['id']))['state'] == 'cancelled'
        await h.runtime.idle()
        runs = [item for item in coding_runs(h) if item['id'] != run['id']]
        assert [item['task']['title'] for item in runs] == ['Base', 'Left']
        roadmap = next(item for item in h.application.listing('roadmap', project=project)['items']
                       if item['data']['objective'] == 'Base then two branches')
        by_title = {t['title']: t['status'] for t in roadmap['data']['tasks']}
        assert by_title == {'Base': 'completed', 'Left': 'pending', 'Right': 'pending'}
    finally:
        await h.stop()
        h.close()


# --------------------------------------------------------------------------- readable notebook (2026-12-23)
# Evidence notebook online-retail-ii-analysis: the upload box returned under every question, a roadmap
# revision failed twice before it saved, and agent cells landed above the reports that described them.

@pytest.mark.asyncio
async def test_ask_owner_request_upload_reaches_the_run_view_with_its_message(tmp_path):
    h = Harness(tmp_path, Roles(coordinator=[
        call('ask_owner', questions=['Which file holds the sales data?'], request_upload=True), reply('Asked.'),
        call('ask_owner', questions=['Should returns be excluded?']), reply('Asked.')]))
    await h.start()
    try:
        _nid, _project, conversation = h.project_notebook()
        first = await h.ask(conversation, 'Analyse my sales data.')
        assert (await h.settle(first['id']))['state'] == 'completed'
        second = await h.ask(conversation, 'online_retail.csv is uploaded.')
        assert (await h.settle(second['id']))['state'] == 'completed'
        questions = [item['id'] for item in h.messages(conversation) if item['data']['state'] == 'needs_input']
        runs = (await h.http('get', f'agent/runs?conversation_id={conversation}')).json()['items']
        asked = [call_view['data'] for run in runs for call_view in run['tool_calls'] if call_view['name'] == 'ask_owner']
        assert asked == [{'message_id': questions[0], 'request_upload': True}, {'message_id': questions[1], 'request_upload': False}]
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_a_revision_that_omits_completed_tasks_keeps_them_and_may_depend_on_them(tmp_path):
    kept = {'key': 'clean', 'title': 'Clean the data', 'acceptance_criteria': ['No null customer ids'], 'depends_on': ['load']}
    added = {'key': 'rfm', 'title': 'RFM segmentation', 'acceptance_criteria': ['Segments are shown'], 'depends_on': ['load', 'clean']}
    h = Harness(tmp_path, Roles(coordinator=[
        call('propose_roadmap', objective='Retail analysis', tasks=[{**kept, 'status': 'pending'}, {**added, 'status': 'pending'}]),
        call('propose_roadmap', objective='Retail analysis', tasks=[kept, added]),
        reply('Revised.'),
    ]))
    await h.start()
    try:
        nid, project, conversation = h.project_notebook()
        roadmap = h.application.roadmap_create(m.RoadmapCreate(
            operation_id=op(), project_id=project, notebook_id=nid, objective='Retail analysis', tasks=[
                m.Task(id='load', title='Load the file', acceptance_criteria=['The shape prints'], status='completed',
                       accepted=True, evidence=[m.Evidence(summary='Loaded 1,067,371 rows')]),
                m.Task(id='clean', title='Clean the data', acceptance_criteria=['No null customer ids'], dependencies=['load'])]))
        run = await h.ask(conversation, 'Add an RFM segmentation step.')
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        rejected, proposed = h.runtime.store.tool_calls(run['id'])
        assert rejected['state'] == 'rejected' and rejected['result']['summary'] == (
            'Invalid arguments: tasks.0.status: extra field not allowed\ntasks.1.status: extra field not allowed')
        assert proposed['state'] == 'awaiting_approval'
        assert h.pending_approval(run['id'])['preview']['removed_task_ids'] == []
        await h.approve(run['id'])
        assert (await h.settle(run['id']))['state'] == 'completed'
        load, clean, rfm = h.application.get(roadmap['id'], 'roadmap')['data']['tasks']
        assert (load['id'], load['status'], load['accepted']) == ('load', 'completed', True)
        assert [e['summary'] for e in load['evidence']] == ['Loaded 1,067,371 rows']
        assert (clean['id'], clean['dependencies']) == ('clean', ['load'])
        assert rfm['title'] == 'RFM segmentation' and rfm['dependencies'] == ['load', 'clean']
    finally:
        await h.stop()
        h.close()


@pytest.mark.asyncio
async def test_agent_cells_always_append_at_the_end(tmp_path):
    h = Harness(tmp_path, Roles(coder=[
        call('insert_code_cell', source='rfm = 1\n', explanation='middle', after_cell_id='c0'),
        call('insert_code_cell', source='rfm = 1\n', explanation='RFM table'),
        reply('- Added the RFM table.'),
    ]))
    await h.start()
    try:
        nid, project, _conversation = h.project_notebook(cells=['loaded = 1', 'cleaned = 1'])
        roadmap = h.application.roadmap_create(m.RoadmapCreate(
            operation_id=op(), project_id=project, notebook_id=nid, objective='Retail analysis',
            tasks=[m.Task(id='t1', title='RFM', acceptance_criteria=['A table'])]))
        assert (await assign(h, roadmap)).status_code < 300
        (run,) = coding_runs(h)
        await approve_all(h, run['id'])
        rejected, inserted = h.runtime.store.tool_calls(run['id'])[:2]
        assert rejected['state'] == 'rejected' and rejected['result']['summary'] == 'Invalid arguments: after_cell_id: extra field not allowed'
        assert inserted['state'] == 'succeeded'
        sources = [''.join(cell['source']) for cell in h.notebooks.open(nid)['cells']]
        assert sources == ['loaded = 1', 'cleaned = 1', 'rfm = 1\n']
        # A call stored before this change (after_cell_id: null meant append) still validates on approval.
        from agents.tools import InsertCellArgs
        assert InsertCellArgs.model_validate({'source': 'x = 1', 'explanation': 'e', 'after_cell_id': None}).source == 'x = 1'
    finally:
        await h.stop()
        h.close()


async def test_change_note_does_not_save_the_plan_and_an_empty_approve_does(tmp_path):
    proposal = call('propose_roadmap', objective='Summarize', rationale='owner asked', packages=[],
                    tasks=[{'key': 'sum', 'title': 'Summarize', 'acceptance_criteria': ['A summary prints'], 'depends_on': []}])
    revised = call('propose_roadmap', objective='Summarize', rationale='owner asked for a table', packages=[],
                   tasks=[{'key': 'sum', 'title': 'Summarize as a table', 'acceptance_criteria': ['A table prints'], 'depends_on': []}])
    h = Harness(tmp_path, Roles(coordinator=[proposal, revised, reply('Saved the plan.')]))
    await h.start()
    try:
        _nid, project, conversation = h.project_notebook()
        run = await h.ask(conversation, 'Plan now. No dataset.')
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        await h.approve(run['id'], changes='Print it as a table')
        assert (await h.settle(run['id']))['state'] == 'waiting_for_approval'
        assert not [r for r in h.application.listing('roadmap', project=project)['items'] if r['data']['objective'] == 'Summarize']
        await h.approve(run['id'])
        assert (await h.settle(run['id']))['state'] == 'completed'
        assert [r for r in h.application.listing('roadmap', project=project)['items'] if r['data']['objective'] == 'Summarize']
    finally:
        await h.stop()
        h.close()


async def test_a_delegated_fix_shows_the_coding_agent_the_attached_cell(tmp_path):
    h = Harness(tmp_path, Roles(coordinator=[call('delegate_task', task_id='t1', instructions='Use a median in cell 1.'), reply('Delegated.')],
                                coder=[reply('Looked at it.')]))
    await h.start()
    try:
        nid, project, conversation = h.project_notebook(cells=['df.mean()'])
        h.application.roadmap_create(m.RoadmapCreate(operation_id=op(), project_id=project, notebook_id=nid, objective='Stats',
                                                     tasks=[m.Task(id='t1', title='Average', acceptance_criteria=['It prints'])]))
        document = h.notebooks.open(nid)
        cell = document['cells'][-1]['id']
        run = await h.ask(conversation, 'Use a median instead of a mean.', cell_id=cell,
                          document_revision=document['metadata']['europa']['revision'])
        await approve_all(h, run['id'])
        (coding,) = coding_runs(h)
        await h.settle(coding['id'])
        (first,) = [step for step in h.runtime.store.steps(coding['id']) if step['kind'] == 'user'][:1]
        assert "The owner's message: Use a median instead of a mean." in first['content']
        assert f'The owner attached cell {cell}. Fix that cell with replace_cell_source' in first['content']
        assert 'df.mean()' in first['content']
    finally:
        await h.stop()
        h.close()
