"""One roadmap approval runs the remaining tasks. An owner message interrupts that work."""
import asyncio

import pytest_asyncio

from agent_support import Harness, call, reply
from test_agent_coding import FakeService, Roles, execute_inserted, insert


@pytest_asyncio.fixture
async def make(tmp_path):
    created = []

    async def factory(script, **kwargs):
        harness = Harness(tmp_path, script, **kwargs)
        created.append(harness)
        return await harness.start()
    yield factory
    for harness in created:
        await harness.stop(); harness.close()


def plan():
    return call('propose_roadmap', objective='Show a trig plot', tasks=[
        {'key': 'plot', 'title': 'Plot sine', 'acceptance_criteria': ['A sine plot is saved.']}])


async def test_approved_plan_runs_the_next_task_without_another_approval(make):
    h = await make([plan(), reply('Saved the plan.'),
                    call('insert_code_cell', source='print(1)', explanation='Plot the wave.'),
                    reply('Inserted the cell.')], runtime_options={'auto_continue': True})
    _nid, _project, conversation = h.project_notebook()
    run = await h.ask(conversation, 'Build the demonstration.')
    await h.settle(run['id'])
    await h.approve(run['id'])
    assert (await h.settle(run['id']))['state'] == 'completed'
    await h.runtime.idle()
    coding = next(item for item in h.runtime.store.runs_for_conversation(conversation) if item['role'] == 'coding_agent')
    assert coding['state'] == 'completed' and coding['task']['assigned_by'] == 'plan'
    (edit,) = h.runtime.store.tool_calls(coding['id'])
    assert edit['name'] == 'insert_code_cell' and edit['state'] == 'succeeded'
    assert h.runtime.store.approvals(coding['id']) == []
    assert any(message['data']['content'].startswith('Continuing "Plot sine"') for message in h.messages(conversation))


async def test_owner_message_cancels_the_run_in_flight(make):
    h = await make([plan(), reply('Noted.')], runtime_options={'auto_continue': True})
    _nid, _project, conversation = h.project_notebook()
    waiting = await h.ask(conversation, 'Plan it.')
    await h.settle(waiting['id'])
    assert h.runtime.store.get_run(waiting['id'])['state'] == 'waiting_for_approval'
    follow = await h.ask(conversation, 'Use cosine instead.')
    assert h.runtime.store.get_run(waiting['id'])['state'] == 'cancelled'
    assert (await h.settle(follow['id']))['state'] == 'completed'
    assert h.messages(conversation)[-1]['data']['content'] == 'Noted.'


async def test_live_model_may_ask_before_a_plan_is_approved(make):
    # auto_continue does not skip the question rounds: before any approved roadmap, ask_owner runs.
    h = await make([call('ask_owner', questions=['What should the plot show?']), reply('Asked.')],
                   runtime_options={'auto_continue': True})
    _nid, _project, conversation = h.project_notebook()
    run = await h.ask(conversation, 'Make the plot.')
    await h.settle(run['id'])
    (asked,) = h.runtime.store.tool_calls(run['id'])
    assert asked['name'] == 'ask_owner' and asked['state'] == 'succeeded'
    assert 'needs_input' in [message['data']['state'] for message in h.messages(conversation)]


async def test_live_model_may_ask_once_about_an_ambiguous_message_after_the_plan_is_approved(make):
    h = await make([plan(), reply('Saved the plan.'),
                    call('insert_code_cell', source='print(1)', explanation='Plot the wave.'), reply('Inserted the cell.'),
                    call('ask_owner', questions=['What should the plot show?']), reply('Continuing.')],
                   runtime_options={'auto_continue': True})
    _nid, _project, conversation = h.project_notebook()
    first = await h.ask(conversation, 'Build the demonstration.')
    await h.settle(first['id'])
    await h.approve(first['id'])
    await h.settle(first['id'])
    await h.runtime.idle()
    run = await h.ask(conversation, 'Make the plot.')
    assert (await h.settle(run['id']))['state'] == 'completed'
    (asked,) = h.runtime.store.tool_calls(run['id'])
    assert asked['name'] == 'ask_owner' and asked['state'] == 'succeeded'
    assert 'needs_input' in [message['data']['state'] for message in h.messages(conversation)]


class Interrupting(FakeService):
    """Leaves the first execution running until it is interrupted, like a long cell."""

    def __init__(self, store):
        super().__init__(store, ['running'])
        self.interrupted = []

    async def interrupt(self, notebook, execution):
        self.interrupted.append(execution)
        await asyncio.to_thread(self.store.finish, notebook, execution, {'status': 'error', 'execution_count': 1, 'outputs': [
            {'output_type': 'error', 'ename': 'KeyboardInterrupt', 'evalue': '', 'traceback': []}]})


def coding_runs(h, conversation):
    return [run for run in h.runtime.store.runs_for_conversation(conversation) if run['role'] == 'coding_agent']


async def interrupted(make, coordinator_after):
    """Approve a one-task plan and wait until its coding run is executing a cell.
    Returns (harness, conversation, service, execution id)."""
    script = Roles(coordinator=[plan(), reply('Saved the plan.'), *coordinator_after],
                   coder=[insert('x = 1'), execute_inserted, reply('Ran it.')] * 2)
    h = await make(script, runtime_options={'auto_continue': True})
    h.app.state.notebook_service = service = Interrupting(h.notebooks)
    _nid, _project, conversation = h.project_notebook()
    first = await h.ask(conversation, 'Build the demonstration.')
    await h.settle(first['id'])
    await h.approve(first['id'])
    await h.settle(first['id'])
    for _ in range(500):
        calls = [c for run in coding_runs(h, conversation)
                 for c in h.runtime.store.tool_calls(run['id'], 'executing') if c['name'] == 'execute_cell']
        if calls and (calls[0]['result'] or {}).get('execution_id'):
            return h, conversation, service, calls[0]['result']['execution_id']
        await asyncio.sleep(0.02)
    raise AssertionError('the coding run never started executing its cell')


async def test_owner_message_interrupts_the_cell_a_coding_run_is_executing(make):
    h, conversation, service, execution = await interrupted(make, [reply('Understood.')])
    (coding,) = coding_runs(h, conversation)
    follow = await h.ask(conversation, 'Use a median instead of a mean.')
    assert service.interrupted == [execution]
    assert (await h.settle(coding['id']))['state'] == 'cancelled'
    assert (await h.settle(follow['id']))['state'] == 'completed'


async def test_a_text_reply_to_an_interrupt_leaves_the_plan_paused(make):
    h, conversation, _service, _execution = await interrupted(make, [reply('Understood.')])
    follow = await h.ask(conversation, 'Use a median instead of a mean.')
    assert (await h.settle(follow['id']))['state'] == 'completed'
    await h.runtime.idle()
    assert len(coding_runs(h, conversation)) == 1  # The cancelled run only; the old plan did not restart.


async def test_a_revised_plan_after_an_interrupt_waits_for_approval_then_continues(make):
    revised = call('propose_roadmap', objective='Show a trig plot', tasks=[
        {'key': 'plot', 'title': 'Plot sine', 'acceptance_criteria': ['A sine plot uses the median.']}])
    h, conversation, _service, _execution = await interrupted(make, [revised, reply('Revised the plan.')])
    follow = await h.ask(conversation, 'Use a median instead of a mean.')
    assert (await h.settle(follow['id']))['state'] == 'waiting_for_approval'
    (cancelled,) = coding_runs(h, conversation)
    assert (await h.settle(cancelled['id']))['state'] == 'cancelled'
    await h.runtime.idle()
    assert len(coding_runs(h, conversation)) == 1  # The old grant does not start coding.
    await h.approve(follow['id'])
    assert (await h.settle(follow['id']))['state'] == 'completed'
    await h.runtime.idle()
    assert len(coding_runs(h, conversation)) == 2