"""Local profiles: password sign-in, sessions and per-profile stores through the real app lifespan."""
import secrets
import time

import httpx
import pytest

import runtime.supervisor as supervisor_module
from agents.demo import DemoProvider
from main import create_app
from test_kernel_environments import FakeClient, FakeProvider

PASSWORD = secrets.token_urlsafe(12)
WRONG_PASSWORD = PASSWORD + '-wrong'
OTHER_PASSWORD = secrets.token_urlsafe(12)

WRONG = {'detail': 'That name or password is wrong'}


@pytest.fixture
async def server(tmp_path, monkeypatch):
    monkeypatch.setenv('EUROPA_REQUIRE_IDENTITY', '1')  # Undo the conftest default.
    monkeypatch.setattr(supervisor_module, 'GatewayClient', FakeClient)
    root = tmp_path / 'workspace'
    root.mkdir()
    app = create_app(runtime_provider=FakeProvider(), workspace_root=root, agent_provider=DemoProvider())
    async with app.router.lifespan_context(app):
        yield app


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1')


async def setup(http, name='Ada', password=PASSWORD):
    response = await http.post('/api/auth/setup', json={'display_name': name, 'password': password})
    assert response.status_code == 201, response.text
    return response


async def folder(http, name):
    response = await http.post('/api/workspace/projects', json={'operation_id': f'op-{name}'.replace(' ', '-'), 'path': name})
    assert response.status_code == 201, response.text


async def names(http):
    response = await http.get('/api/workspace')
    assert response.status_code == 200, response.text
    return {item['name'] for item in response.json()['items']}


async def test_api_requires_a_session_but_health_and_status_do_not(server):
    async with client(server) as http:
        assert (await http.get('/api/projects')).status_code == 401
        assert (await http.get('/api/projects')).json() == {'detail': 'Sign in required'}
        assert (await http.get('/health')).status_code == 200
        assert (await http.get('/api/auth/status')).json() == {
            'needs_setup': True, 'authenticated': False, 'display_name': None, 'required': True}


async def test_setup_signs_in_once_and_keeps_first_profile_paths(server, tmp_path):
    async with client(server) as http:
        created = await setup(http)
        assert created.json()['display_name'] == 'Ada' and created.json()['slug'] == 'ada'
        cookie = created.headers['set-cookie']
        assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie and 'Secure' not in cookie and 'Max-Age=1209600' in cookie
        assert (await http.get('/api/projects')).status_code == 200
        assert (await http.get('/api/auth/me')).json() == created.json()
        again = await http.post('/api/auth/setup', json={'display_name': 'Eve', 'password': OTHER_PASSWORD})
        assert again.status_code == 409
    identity = tmp_path / 'application' / 'identity.sqlite3'
    assert identity.is_file() and identity.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / 'application' / 'people').exists()


async def test_wrong_password_and_unknown_name_give_the_same_answer(server):
    async with client(server) as http:
        await setup(http)
    async with client(server) as http:
        bad = await http.post('/api/auth/login', json={'display_name': 'Ada', 'password': WRONG_PASSWORD})
        unknown = await http.post('/api/auth/login', json={'display_name': 'Nobody', 'password': PASSWORD})
        assert (bad.status_code, bad.json()) == (unknown.status_code, unknown.json()) == (401, WRONG)
        assert (await http.post('/api/auth/login', json={'display_name': 'ada', 'password': PASSWORD})).status_code == 204
        assert (await http.get('/api/auth/me')).json()['display_name'] == 'Ada'


async def test_profiles_do_not_see_each_others_projects_or_notebooks(server):
    async with client(server) as http:
        await setup(http)
        await folder(http, 'Ada Work')
        notebook = (await http.post('/api/workspace/notebooks', json={'operation_id': 'ada-nb', 'path': 'Ada Work/a.ipynb'})).json()['notebook_id']
        made = await http.post('/api/auth/profiles', json={'display_name': 'Bea', 'password': PASSWORD, 'operation_id': 'new-bea'})
        assert made.status_code == 201, made.text
        replay = await http.post('/api/auth/profiles', json={'display_name': 'Bea', 'password': PASSWORD, 'operation_id': 'new-bea'})
        assert replay.json() == made.json()
        assert (await http.get('/api/auth/me')).json()['display_name'] == 'Ada'  # Creating does not switch.
        switched = await http.post('/api/auth/switch', json={'display_name': 'Bea', 'password': PASSWORD, 'operation_id': 'to-bea'})
        assert switched.status_code == 204
        assert (await http.get('/api/auth/me')).json()['display_name'] == 'Bea'
        assert 'Ada Work' not in await names(http)
        assert notebook not in {item['notebook_id'] for item in (await http.get('/api/notebooks')).json()}
        assert (await http.get(f'/api/notebooks/{notebook}')).status_code == 404
        assert (await http.get('/api/kernel/info', params={'notebook_id': notebook, 'kernel_id': 'k'})).status_code == 404
        await folder(http, 'Bea Work')
        assert await names(http) == {'Bea Work'}
        assert (await http.get('/api/agent/home/conversation')).status_code == 200  # Bea has her own runtime.
        await http.post('/api/auth/switch', json={'display_name': 'Ada', 'password': PASSWORD, 'operation_id': 'to-ada'})
        assert await names(http) >= {'Ada Work'} and 'Bea Work' not in await names(http)
        assert notebook in {item['notebook_id'] for item in (await http.get('/api/notebooks')).json()}


async def test_logout_ends_the_session(server):
    async with client(server) as http:
        await setup(http)
        assert (await http.post('/api/auth/logout', json={'operation_id': 'bye'})).status_code == 204
        assert (await http.get('/api/auth/me')).status_code == 401
        assert (await http.get('/api/auth/status')).json()['authenticated'] is False


async def test_session_lookup_is_fast(server):
    async with client(server) as http:
        await setup(http)
        started = time.perf_counter()
        for _ in range(100):
            assert (await http.get('/api/auth/me')).status_code == 200
        assert time.perf_counter() - started < 1
