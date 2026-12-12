"""One roadmap approval runs the remaining tasks. An owner message interrupts that work."""
import pytest_asyncio

from agent_support import Harness, call, reply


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


async def test_live_model_does_not_ask_the_owner_again_after_the_plan_is_approved(make):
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
    assert asked['name'] == 'ask_owner' and asked['state'] == 'rejected'
    assert 'needs_input' not in [message['data']['state'] for message in h.messages(conversation)]