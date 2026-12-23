"""Self-service Assistant settings: per-account assistant.json, environment wins, key never leaves."""
from contextlib import asynccontextmanager
import json
import logging
import secrets

import httpx
import pytest

import runtime.supervisor as supervisor_module
from agents import settings as assistant
from agents.demo import DemoProvider
from main import create_app
from test_kernel_environments import FakeClient, FakeProvider

PASSWORD = secrets.token_urlsafe(12)
OFF = {'provider': 'off', 'model': '', 'base_url': '', 'api_key': None}
LOOPBACK = {'provider': 'openai', 'model': 'local-model', 'base_url': 'http://127.0.0.1:9/v1', 'api_key': None}


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in (*assistant.ENV.values(), *assistant.KEY_ENV):
        monkeypatch.delenv(name, raising=False)


@asynccontextmanager
async def running(tmp_path, monkeypatch, *, identity=False, **options):
    monkeypatch.setenv('EUROPA_REQUIRE_IDENTITY', '1' if identity else '0')
    monkeypatch.setattr(supervisor_module, 'GatewayClient', FakeClient)
    root = tmp_path / 'workspace'
    root.mkdir(exist_ok=True)
    app = create_app(runtime_provider=FakeProvider(), workspace_root=root, agent_options={'poll_interval': 0.02}, **options)
    async with app.router.lifespan_context(app):
        yield app


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1')


async def put(http, status=200, **values):
    response = await http.put('/api/agent/settings', json={**OFF, **values})
    assert response.status_code == status, response.text
    return response


def saved_file(tmp_path):
    return tmp_path / 'application' / 'assistant.json'


async def test_off_by_default_and_practice_mode_turns_home_on(tmp_path, monkeypatch):
    async with running(tmp_path, monkeypatch) as app, client(app) as http:
        assert (await http.get('/api/agent/settings')).json() == {
            'provider': 'off', 'model': '', 'base_url': '', 'has_key': False, 'locked': [],
            'enabled': False, 'reason': 'Not set up yet', 'active': None}
        assert (await http.get('/api/agent/status')).json()['enabled'] is False
        assert (await http.get('/api/agent/home/conversation')).status_code == 503
        body = (await put(http, provider='demo')).json()
        assert body['enabled'] is True and body['reason'] is None
        assert body['active'] == {'provider': 'demo', 'model': 'deterministic-demo'}
        assert (await http.get('/api/agent/status')).json() == {
            'enabled': True, 'provider': 'demo', 'model': 'deterministic-demo', 'reason': None}
        assert (await http.get('/health')).json()['agents'] == 'running'
        conversation = (await http.get('/api/agent/home/conversation')).json()['id']
        message = await http.post(f'/api/conversations/{conversation}/messages',
                                  json={'operation_id': 'm1', 'content': 'How do inflation and housing prices relate?'})
        assert message.status_code == 201, message.text
        run = await http.post('/api/agent/runs', json={'operation_id': 'r1', 'conversation_id': conversation,
                                                        'message_id': message.json()['id']})
        assert run.status_code == 201, run.text
        await app.state.agent_runtime.idle()
        assert (await http.get(f"/api/agent/runs/{run.json()['id']}")).json()['state'] == 'completed'
        off = (await put(http)).json()
        assert off['enabled'] is False and off['reason'] == 'Turned off in Assistant settings'
        assert (await http.get('/api/agent/home/conversation')).status_code == 503


async def test_validation_reuses_the_startup_rules(tmp_path, monkeypatch):
    async with running(tmp_path, monkeypatch) as app, client(app) as http:
        no_key = await put(http, 422, provider='openrouter', model='some/model')
        assert 'OPENROUTER_API_KEY' in no_key.json()['detail']
        plain = await put(http, 422, provider='openai', model='m', base_url='http://example.com/v1')
        assert plain.json()['detail'] == 'Provider base URL must use HTTPS (plain HTTP is allowed only on loopback)'
        assert (await put(http, 422, provider='openai')).json()['detail'] == 'A model name is required'
        assert not saved_file(tmp_path).exists()  # Nothing is saved until validation passes.
        assert (await http.put('/api/agent/settings', json={**OFF, 'provider': 'other'})).status_code == 422
        loopback = (await put(http, **LOOPBACK)).json()
        assert loopback['enabled'] is True and loopback['active'] == {'provider': 'openai-compatible', 'model': 'local-model'}
        assert loopback['base_url'] == 'http://127.0.0.1:9/v1'


async def test_the_key_is_saved_privately_and_never_returned_or_logged(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    key = secrets.token_urlsafe(24)
    async with running(tmp_path, monkeypatch) as app, client(app) as http:
        bodies = [(await put(http, provider='openrouter', model='some/model', api_key=key)).text]
        bodies.append((await http.get('/api/agent/settings')).text)
        bodies.append((await http.get('/api/agent/status')).text)
        bodies.append((await http.get('/health')).text)
        bodies.append((await put(http, 422, provider='openai', model='m', base_url='http://example.com', api_key=key)).text)
        bodies.append((await http.put('/api/agent/settings', json={**OFF, 'api_key': key * 30})).text)
        bodies.append((await http.put('/api/agent/settings', json={**OFF, 'extra': key})).text)
        bodies.append((await http.put('/api/agent/settings', json=key)).text)
        assert json.loads(bodies[1])['has_key'] is True
        assert app.state.agent_runtime.provider.name == 'openrouter'
    assert all(key not in body for body in bodies), bodies
    assert key not in caplog.text
    path = saved_file(tmp_path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text()) == {'provider': 'openrouter', 'model': 'some/model', 'api_key': key}


async def test_a_blank_key_keeps_the_saved_one_and_an_empty_one_removes_it(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(24)
    async with running(tmp_path, monkeypatch) as app, client(app) as http:
        await put(http, provider='openrouter', model='some/model', api_key=key)
        kept = (await put(http, provider='openrouter', model='other/model', api_key=None)).json()
        assert kept['has_key'] is True and kept['enabled'] is True and kept['model'] == 'other/model'
        assert json.loads(saved_file(tmp_path).read_text())['api_key'] == key
        removed = (await put(http, **{**LOOPBACK, 'api_key': ''})).json()
        assert removed['has_key'] is False and removed['enabled'] is True
        assert 'api_key' not in json.loads(saved_file(tmp_path).read_text())
        await put(http, 422, provider='openrouter', model='some/model')  # The key is really gone.


async def test_environment_values_win_and_lock_their_fields(tmp_path, monkeypatch):
    monkeypatch.setenv('EUROPA_AGENT_PROVIDER', 'demo')
    async with running(tmp_path, monkeypatch) as app, client(app) as http:
        before = (await http.get('/api/agent/settings')).json()
        assert before['locked'] == ['provider'] and before['provider'] == 'off' and before['enabled'] is True
        after = (await put(http)).json()  # Saving Off does not turn off what the environment set.
        assert after['enabled'] is True and after['active']['provider'] == 'demo' and after['locked'] == ['provider']
    assert json.loads(saved_file(tmp_path).read_text()) == {'provider': 'off'}


def test_an_environment_key_replaces_the_saved_one():
    saved_key, env_key = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
    saved = {'provider': 'openrouter', 'model': 'saved/model', 'base_url': 'https://saved.example/v1', 'api_key': saved_key}
    env = assistant.effective_env(saved, {'OPENROUTER_API_KEY': env_key, 'EUROPA_AGENT_MODEL': 'env/model', 'HOME': '/x'})
    assert env == {'EUROPA_AGENT_PROVIDER': 'openrouter', 'EUROPA_AGENT_MODEL': 'env/model',
                   'EUROPA_AGENT_BASE_URL': 'https://saved.example/v1', 'OPENROUTER_API_KEY': env_key}
    assert assistant.locked({'OPENAI_API_KEY': '', 'EUROPA_AGENT_BASE_URL': ''}) == ['base_url', 'api_key']
    assert assistant.effective_env({'provider': 'off', 'api_key': saved_key}, {}) == {'EUROPA_AGENT_API_KEY': saved_key}


async def test_saving_restarts_the_runtime(tmp_path, monkeypatch):
    async with running(tmp_path, monkeypatch) as app, client(app) as http:
        await put(http, provider='demo')
        old = app.state.agent_runtime
        await put(http, **LOOPBACK)
        new = app.state.agent_runtime
        assert old.closed and new is not old and not new.closed
        assert new.provider.name == 'openai-compatible'


async def test_an_app_provider_locks_every_field(tmp_path, monkeypatch):
    async with running(tmp_path, monkeypatch, agent_provider=DemoProvider()) as app, client(app) as http:
        assert (await http.get('/api/agent/settings')).json()['locked'] == ['provider', 'model', 'base_url', 'api_key']
        assert (await put(http, 409)).json()['detail'].startswith('This server sets the Assistant itself')


async def test_each_account_has_its_own_settings_and_runtime(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(24)
    async with running(tmp_path, monkeypatch, identity=True) as app, client(app) as http:
        assert (await http.post('/api/auth/signup', json={'username': 'ada', 'password': PASSWORD})).status_code == 201
        await put(http, provider='openrouter', model='some/model', api_key=key)
        ada = app.state.agent_runtime
        bea = await http.post('/api/auth/signup', json={'username': 'bea', 'password': PASSWORD})
        assert bea.status_code == 201
        mine = (await http.get('/api/agent/settings')).json()
        assert mine['provider'] == 'off' and mine['has_key'] is False and mine['enabled'] is False
        assert (await http.get('/api/agent/status')).json()['enabled'] is False
        assert (await put(http, 422, provider='openrouter', model='some/model')).status_code == 422  # Ada's key is not Bea's.
        await put(http, **LOOPBACK)
        bea_runtime = app.state.profiles.bundles[bea.json()['id']].agent
        assert bea_runtime.provider is not ada.provider and app.state.agent_runtime is ada
        assert (tmp_path / 'application' / 'people' / bea.json()['id'] / 'assistant.json').stat().st_mode & 0o777 == 0o600
        switched = await http.post('/api/auth/switch', json={'username': 'ada', 'password': PASSWORD, 'operation_id': 'to-ada'})
        assert switched.status_code == 204
        assert (await http.get('/api/agent/settings')).json()['active'] == {'provider': 'openrouter', 'model': 'some/model'}
        await put(http)  # Ada turns hers off; Bea's runtime and provider keep running.
        assert ada.closed and not bea_runtime.closed and not bea_runtime.provider._client.is_closed
        assert app.state.profiles.bundles[bea.json()['id']].agent is bea_runtime
