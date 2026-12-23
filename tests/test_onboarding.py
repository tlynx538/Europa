import hashlib
import secrets
import sqlite3
import time

from argon2 import PasswordHasher

import runtime.supervisor as supervisor_module
from agents.demo import DemoProvider
from main import create_app
from test_identity import PASSWORD, client, running, signup
from test_kernel_environments import FakeClient, FakeProvider


def onboarded_at(tmp_path, username):
    with sqlite3.connect(tmp_path / 'application' / 'identity.sqlite3') as db:
        return db.execute('SELECT onboarded_at FROM profiles WHERE username=?', (username,)).fetchone()[0]


async def test_a_new_account_is_onboarded_once_and_on_its_own(tmp_path, monkeypatch):
    async with running(tmp_path, monkeypatch) as app:
        async with client(app) as http:
            assert (await signup(http, 'ada')).json()['onboarded'] is False
            assert (await http.get('/api/auth/status')).json()['onboarded'] is False
            assert (await http.post('/api/auth/onboarded')).status_code == 204
            assert (await http.get('/api/auth/me')).json()['onboarded'] is True
            assert (await http.get('/api/auth/status')).json()['onboarded'] is True
            first = onboarded_at(tmp_path, 'ada')
            assert (await http.post('/api/auth/onboarded')).status_code == 204  # Idempotent: keeps the first time.
            assert onboarded_at(tmp_path, 'ada') == first
            assert (await signup(http, 'bea')).json()['onboarded'] is False
            assert (await http.get('/api/auth/status')).json()['onboarded'] is False
        async with client(app) as http:  # Signing in again does not reset it.
            assert (await http.post('/api/auth/login', json={'username': 'ada', 'password': PASSWORD})).status_code == 204
            assert (await http.get('/api/auth/me')).json()['onboarded'] is True
        assert onboarded_at(tmp_path, 'bea') is None


async def test_marking_onboarded_needs_a_session(tmp_path, monkeypatch):
    async with running(tmp_path, monkeypatch) as app:
        async with client(app) as http:
            assert (await http.post('/api/auth/onboarded')).status_code == 401
            assert (await http.get('/api/auth/status')).json()['onboarded'] is True  # Signed out: nothing to show.


async def test_a_v2_database_migrates_to_v3_keeping_sessions(tmp_path, monkeypatch):
    application = tmp_path / 'application'
    application.mkdir(mode=0o700)
    path = application / 'identity.sqlite3'
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE profiles (id TEXT PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            password_hash TEXT NOT NULL, created_at REAL NOT NULL, notebook_root TEXT NOT NULL,
            application_root TEXT NOT NULL, workspace_root TEXT NOT NULL);
        CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
            created_at REAL NOT NULL, last_seen REAL NOT NULL, expires_at REAL NOT NULL);
        PRAGMA user_version=2;""")
    token, now = secrets.token_urlsafe(32), time.time()
    db.execute('INSERT INTO profiles VALUES (?,?,?,?,?,?,?)', ('a' * 32, 'ada', PasswordHasher().hash(PASSWORD), now,
               str(tmp_path / 'notebooks'), str(application), str(tmp_path / 'workspace')))
    db.execute('INSERT INTO sessions VALUES (?,?,?,?,?)', (hashlib.sha256(token.encode()).hexdigest(), 'a' * 32, now, now, now + 3600))
    db.commit()
    db.close()
    path.chmod(0o600)
    async with running(tmp_path, monkeypatch) as app:
        async with client(app, cookies={'europa_session': token}) as http:
            assert (await http.get('/api/auth/me')).json() == {'id': 'a' * 32, 'username': 'ada', 'onboarded': False}
            assert (await http.post('/api/auth/onboarded')).status_code == 204
            assert (await http.get('/api/auth/me')).json()['onboarded'] is True
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 3


async def test_without_profiles_onboarding_counts_as_done(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor_module, 'GatewayClient', FakeClient)
    root = tmp_path / 'workspace'
    root.mkdir()
    app = create_app(runtime_provider=FakeProvider(), workspace_root=root, agent_provider=DemoProvider())
    async with app.router.lifespan_context(app):
        async with client(app) as http:
            assert (await http.get('/api/auth/status')).json()['onboarded'] is True
            assert (await http.post('/api/auth/onboarded')).status_code == 404
