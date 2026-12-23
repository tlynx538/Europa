"""Local profiles: username sign-up, sign-in, sessions and per-profile stores through the real app lifespan."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import sqlite3
import secrets
import time

from argon2 import PasswordHasher
import httpx
import pytest

import runtime.supervisor as supervisor_module
from agents.demo import DemoProvider
from main import create_app
from test_kernel_environments import FakeClient, FakeProvider

PASSWORD = secrets.token_urlsafe(12)
WRONG_PASSWORD = PASSWORD + '-wrong'
OTHER_PASSWORD = secrets.token_urlsafe(12)

WRONG = {'detail': 'That username or password is wrong'}
FORMAT = {'detail': 'Usernames are 3 to 32 characters: letters, digits, dot, dash or underscore.'}


@asynccontextmanager
async def running(tmp_path, monkeypatch):
    monkeypatch.setenv('EUROPA_REQUIRE_IDENTITY', '1')  # Undo the conftest default.
    monkeypatch.setattr(supervisor_module, 'GatewayClient', FakeClient)
    root = tmp_path / 'workspace'
    root.mkdir(exist_ok=True)
    app = create_app(runtime_provider=FakeProvider(), workspace_root=root, agent_provider=DemoProvider())
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def server(tmp_path, monkeypatch):
    async with running(tmp_path, monkeypatch) as app:
        yield app


def client(app, **options):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1', **options)


async def signup(http, username='ada', password=PASSWORD):
    response = await http.post('/api/auth/signup', json={'username': username, 'password': password})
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
            'needs_setup': True, 'authenticated': False, 'username': None, 'required': True}


async def test_first_signup_signs_in_and_keeps_the_configured_roots(server, tmp_path):
    async with client(server) as http:
        created = await signup(http, ' Ada.Lovelace ')
        assert set(created.json()) == {'id', 'username'} and created.json()['username'] == 'ada.lovelace'
        cookie = created.headers['set-cookie']
        assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie and 'Secure' not in cookie and 'Max-Age=1209600' in cookie
        assert (await http.get('/api/projects')).status_code == 200
        assert (await http.get('/api/auth/me')).json() == created.json()
        assert (await http.get('/api/auth/status')).json() == {
            'needs_setup': False, 'authenticated': True, 'username': 'ada.lovelace', 'required': True}
        await folder(http, 'Ada Work')
    identity = tmp_path / 'application' / 'identity.sqlite3'
    assert identity.is_file() and identity.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / 'workspace' / 'Ada Work').is_dir()
    assert not (tmp_path / 'application' / 'people').exists()


async def test_usernames_are_validated_and_unique_in_any_case(server):
    async with client(server) as http:
        for bad in ('ab', 'has space', '-dash-first', 'x' * 33, 'émile'):
            response = await http.post('/api/auth/signup', json={'username': bad, 'password': PASSWORD})
            assert (response.status_code, response.json()) == (422, FORMAT), bad
        await signup(http, 'Ada')
    async with client(server) as http:
        taken = await http.post('/api/auth/signup', json={'username': 'ADA', 'password': OTHER_PASSWORD})
        assert (taken.status_code, taken.json()) == (409, {'detail': 'That username is taken'})
        assert (await http.get('/api/auth/me')).status_code == 401  # A failed signup does not sign in.


async def test_wrong_password_and_unknown_user_give_the_same_answer(server):
    async with client(server) as http:
        await signup(http)
    async with client(server) as http:
        bad = await http.post('/api/auth/login', json={'username': 'ada', 'password': WRONG_PASSWORD})
        unknown = await http.post('/api/auth/login', json={'username': 'nobody', 'password': PASSWORD})
        assert (bad.status_code, bad.json()) == (unknown.status_code, unknown.json()) == (401, WRONG)
        assert (await http.post('/api/auth/login', json={'username': ' ADA ', 'password': PASSWORD})).status_code == 204
        assert (await http.get('/api/auth/me')).json()['username'] == 'ada'


async def test_later_signups_get_their_own_roots_and_do_not_see_each_other(server, tmp_path):
    async with client(server) as http:
        await signup(http, 'ada')
        await folder(http, 'Ada Work')
        notebook = (await http.post('/api/workspace/notebooks', json={'operation_id': 'ada-nb', 'path': 'Ada Work/a.ipynb'})).json()['notebook_id']
        bea = (await signup(http, 'bea')).json()  # Signing up signs this browser in as the new account.
        assert (await http.get('/api/auth/me')).json() == bea
        assert 'Ada Work' not in await names(http)
        assert notebook not in {item['notebook_id'] for item in (await http.get('/api/notebooks')).json()}
        assert (await http.get(f'/api/notebooks/{notebook}')).status_code == 404
        assert (await http.get('/api/kernel/info', params={'notebook_id': notebook, 'kernel_id': 'k'})).status_code == 404
        await folder(http, 'Bea Work')
        assert await names(http) == {'Bea Work'}
        people = tmp_path / 'application' / 'people'
        assert (people / bea['id'] / 'workspace' / 'Bea Work').is_dir()
        assert people.stat().st_mode & 0o777 == (people / bea['id']).stat().st_mode & 0o777 == 0o700
        assert not (tmp_path / 'workspace' / 'Bea Work').exists()
        assert (await http.get('/api/agent/home/conversation')).status_code == 200  # Bea has her own runtime.
        switched = await http.post('/api/auth/switch', json={'username': 'ada', 'password': PASSWORD, 'operation_id': 'to-ada'})
        assert switched.status_code == 204
        assert (await http.get('/api/auth/me')).json()['username'] == 'ada'
        assert await names(http) >= {'Ada Work'} and 'Bea Work' not in await names(http)
        assert notebook in {item['notebook_id'] for item in (await http.get('/api/notebooks')).json()}


async def test_concurrent_first_signups_share_out_the_first_roots_once(server, tmp_path):
    async with client(server) as one, client(server) as two:
        await asyncio.gather(signup(one, 'ada'), signup(two, 'bea'))
        await asyncio.gather(folder(one, 'Ada Work'), folder(two, 'Bea Work'))
    assert len({'Ada Work', 'Bea Work'} & {path.name for path in (tmp_path / 'workspace').iterdir()}) == 1


async def test_logout_ends_the_session(server):
    async with client(server) as http:
        await signup(http)
        assert (await http.post('/api/auth/logout', json={'operation_id': 'bye'})).status_code == 204
        assert (await http.get('/api/auth/me')).status_code == 401
        assert (await http.get('/api/auth/status')).json()['authenticated'] is False


async def test_session_lookup_is_fast(server):
    async with client(server) as http:
        await signup(http)
        started = time.perf_counter()
        for _ in range(100):
            assert (await http.get('/api/auth/me')).status_code == 200
        assert time.perf_counter() - started < 1


async def test_a_v1_database_migrates_keeping_sessions_and_sign_in(tmp_path, monkeypatch):
    application = tmp_path / 'application'
    application.mkdir(mode=0o700)
    path = application / 'identity.sqlite3'
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE profiles (id TEXT PRIMARY KEY, slug TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL COLLATE NOCASE UNIQUE, password_hash TEXT NOT NULL,
            created_at REAL NOT NULL, notebook_root TEXT NOT NULL, application_root TEXT NOT NULL,
            workspace_root TEXT NOT NULL);
        CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
            created_at REAL NOT NULL, last_seen REAL NOT NULL, expires_at REAL NOT NULL);
        PRAGMA user_version=1;""")
    hashed, now = PasswordHasher().hash(PASSWORD), time.time()
    people = application / 'people' / ('b' * 32)
    db.executemany('INSERT INTO profiles VALUES (?,?,?,?,?,?,?,?)', [
        ('a' * 32, 'ada', 'Ada', hashed, now, str(tmp_path / 'notebooks'), str(application), str(tmp_path / 'workspace')),
        ('b' * 32, 'al', 'Al', hashed, now, str(people / 'notebooks'), str(people), str(people / 'workspace'))])
    db.execute('INSERT INTO sessions VALUES (?,?,?,?,?)',
               (hashlib.sha256(b'legacy-token').hexdigest(), 'a' * 32, now, now, now + 3600))
    db.commit()
    db.close()
    path.chmod(0o600)
    async with running(tmp_path, monkeypatch) as app:
        async with client(app, cookies={'europa_session': 'legacy-token'}) as http:
            assert (await http.get('/api/auth/me')).json() == {'id': 'a' * 32, 'username': 'ada'}
            assert (await http.get('/api/auth/status')).json()['username'] == 'ada'
        async with client(app) as http:
            assert (await http.post('/api/auth/login', json={'username': 'Ada', 'password': PASSWORD})).status_code == 204
        async with client(app) as http:  # Two-letter v1 slugs still sign in.
            assert (await http.post('/api/auth/login', json={'username': 'al', 'password': PASSWORD})).status_code == 204
            assert (await http.get('/api/auth/me')).json() == {'id': 'b' * 32, 'username': 'al'}
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 2
