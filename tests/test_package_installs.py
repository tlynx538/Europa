"""Phase 4D-B/4b: spec validation, journaled pip installs, recovery, shutdown and the packages API.

pip is a fake `pip` package written into a fake environment's site-packages, run through the
real installer path (`<env>/bin/python -m pip install ...`), so argv, environment, cwd, process
groups, timeouts and journal transitions are the delivered code's.
"""
import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest

from application.store import SCHEMA_VERSION, ApplicationError, ApplicationStore
from main import create_app
from notebooks.environment import environment_resolver
from notebooks.service import NotebookService
from notebooks.store import NotebookStore
from runtime.environments import PYTHON, WORKSPACE_DEFAULT, EnvironmentInUse, KernelEnvironmentManager
from runtime.packages import (
    PYPI_WARNING, UNCERTAIN_NOTICE, PackageError, PackageInstaller, index_arguments, validate_specs,
)
from runtime.supervisor import RuntimeSupervisor
from workspace.dashboard import DashboardObservation
from workspace.mutation import WorkspaceMutation
from workspace.notebooks import WorkspaceNotebookStore
from test_kernel_environments import FakeProvider, fake_venv

PROJECT, OTHER = 'a' * 32, 'b' * 32

FAKE_PIP = r'''
import json, os, subprocess, sys, time
from pathlib import Path
control = json.loads(Path('fake-pip.json').read_text()) if Path('fake-pip.json').exists() else {}
args = sys.argv[1:]
if args[0] == 'list':
    names = [{'name': 'europa-test-pkg', 'version': '1.0'}]
    if '--path' not in args:
        names.append({'name': 'ipykernel', 'version': '6.30.1'})
    print(json.dumps(names)); sys.exit(0)
with open('fake-pip.log', 'a') as log:
    log.write(json.dumps({'argv': args, 'env': dict(os.environ), 'cwd': os.getcwd(), 'pid': os.getpid(),
                          'pgid': os.getpgid(0)}) + '\n')
mode = control.get('mode', 'ok')
for i in range(250):
    print(f'line {i}')
sys.stdout.flush()
if mode == 'block':
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
    Path('fake-pip.pids').write_text(f'{os.getpid()} {child.pid}')
    time.sleep(600)
sys.exit({'ok': 0, 'fail': 3}[mode])
'''


async def fake_venv_with_pip(self, temporary):
    await fake_venv(self, temporary)
    pip = temporary / 'lib' / PYTHON / 'site-packages' / 'pip'
    pip.mkdir()
    (pip / '__init__.py').write_text('')
    (pip / '__main__.py').write_text(FAKE_PIP)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', fake_venv_with_pip)
    monkeypatch.delenv('EUROPA_PACKAGE_INDEX_ARGS', raising=False)
    (tmp_path / 'application').mkdir(mode=0o700)
    return KernelEnvironmentManager(tmp_path / 'application' / 'kernel-envs')


@pytest.fixture
def journal(tmp_path):
    store = NotebookStore(tmp_path / 'private')
    app = ApplicationStore(tmp_path / 'application', store)
    yield app
    app.close(); store.close()


def control(manager, env_id, **values):
    (manager.path(env_id) / 'fake-pip.json').write_text(json.dumps(values))


def pip_log(manager, env_id):
    path = manager.path(env_id) / 'fake-pip.log'
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def alive(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


# ---- validation ---------------------------------------------------------------------------

def test_spec_validation_accepts_plain_requirements_and_rejects_injection():
    assert validate_specs(['numpy', 'pandas>=2,<3', 'scikit-learn[all]==1.5.2', 'x==1.*']) == [
        'numpy', 'pandas<3,>=2', 'scikit-learn[all]==1.5.2', 'x==1.*']
    rejected = ['numpy; rm -rf /', '--index-url=https://evil.example/simple', 'git+https://github.com/x/y',
                '../pkg', 'numpy @ https://evil.example/numpy.whl', '-r x', 'numpy\nrequests', 'numpy\x00',
                'numpy ; python_version>"3"', ' numpy', 'numpy ', '/tmp/pkg', 'pkg.whl/../x', 'a' * 201,
                'numpy;python_version>"3"', 'https://evil.example/x', 'file:x', '', 'numpy\t', 'numpy==1 ', 'numpy[a b]']
    for spec in rejected:
        with pytest.raises(PackageError):
            validate_specs([spec])
    for specs in ([], ['a'] * 11, 'numpy', ['numpy', 'NumPy'], [3]):
        with pytest.raises(PackageError):
            validate_specs(specs)


def test_index_arguments_accept_only_the_offline_test_form(tmp_path):
    assert index_arguments('') == []
    assert index_arguments(f'--no-index --find-links {tmp_path}') == ['--no-index', '--find-links', str(tmp_path)]
    for value in ('--index-url https://x', f'--find-links {tmp_path}', '--no-index --find-links relative',
                  f'--no-index --find-links {tmp_path / "missing"}', f'--no-index --find-links {tmp_path} --pre'):
        with pytest.raises(PackageError):
            index_arguments(value)


# ---- installer and journal ----------------------------------------------------------------

async def test_install_runs_argv_only_with_minimal_env_tail_and_exact_replay(manager, journal, monkeypatch):
    monkeypatch.setenv('PIP_INDEX_URL', 'https://evil.example/simple')  # Host PIP_* must not leak.
    installer = PackageInstaller(journal, manager)
    record = await installer.submit(PROJECT, 'op-1', ['numpy', 'pandas>=2,<3'], 'user')
    assert record['state'] in ('requested', 'running') and record['specs'] == ['numpy', 'pandas<3,>=2']
    done = await installer.wait(record['id'])
    assert (done['state'], done['exit_code'], done['requested_by'], done['error']) == ('succeeded', 0, 'user', None)
    assert done['output_tail'].splitlines() == [f'line {i}' for i in range(50, 250)]
    env = manager.path(PROJECT)
    (logged,) = pip_log(manager, PROJECT)
    assert logged['argv'] == ['install', '--disable-pip-version-check', '--no-input', 'numpy', 'pandas<3,>=2']
    assert logged['cwd'] == str(env) and logged['pgid'] == logged['pid']  # Own process group.
    environment = {k: v for k, v in logged['env'].items() if k not in ('__CF_USER_TEXT_ENCODING', 'LC_CTYPE')}
    assert set(environment) == {'PATH', 'HOME', 'TMPDIR', 'VIRTUAL_ENV', 'PYTHONNOUSERSITE', 'PIP_CONFIG_FILE',
                                'PIP_NO_CACHE_DIR', 'LANG'}
    assert environment['PATH'] == f'{env}/bin:/usr/bin:/bin' and environment['PIP_CONFIG_FILE'] == os.devnull
    assert Path(environment['HOME']).parent.parent == manager.root and not Path(environment['HOME']).exists()
    assert sorted(os.listdir(manager.root)) == [PROJECT]  # Private pip scratch was removed.
    assert await installer.submit(PROJECT, 'op-1', ['numpy', 'pandas>=2,<3'], 'user') == done  # Exact replay.
    assert len(pip_log(manager, PROJECT)) == 1
    with pytest.raises(PackageError) as reused:
        await installer.submit(PROJECT, 'op-1', ['numpy'], 'user')
    assert reused.value.status_code == 409
    control(manager, PROJECT, mode='fail')
    failed = await installer.wait((await installer.submit(PROJECT, 'op-2', ['x'], 'coding_agent'))['id'])
    assert (failed['state'], failed['exit_code'], failed['error'], failed['requested_by']) == ('failed', 3, 'pip exited with 3', 'coding_agent')
    assert [r['operation_id'] for r in installer.history(PROJECT)] == ['op-2', 'op-1']
    assert installer.get(done['id']) == done and installer.by_operation('op-2')['id'] == failed['id']


async def test_one_install_per_environment_reset_refusal_and_shutdown_kills_pip(manager, journal):
    """Team-Lead risk 3: shutdown terminates pip (and its group) and leaves the row uncertain."""
    await manager.ensure(PROJECT)
    control(manager, PROJECT, mode='block')
    installer = PackageInstaller(journal, manager)
    record = await installer.submit(PROJECT, 'op-block', ['numpy'], 'user')
    pids = manager.path(PROJECT) / 'fake-pip.pids'
    async with asyncio.timeout(20):
        while not pids.exists():
            await asyncio.sleep(0.05)
    pip_pid, child_pid = map(int, pids.read_text().split())
    assert installer.get(record['id'])['state'] == 'running'
    with pytest.raises(PackageError) as busy:
        await installer.submit(PROJECT, 'op-second', ['pandas'], 'user')
    assert busy.value.status_code == 409 and installer.by_operation('op-second') is None
    other = await installer.submit(OTHER, 'op-other', ['six'], 'user')  # Another environment is independent.
    assert (await installer.wait(other['id']))['state'] == 'succeeded'
    with pytest.raises(EnvironmentInUse) as refused:
        await manager.reset(PROJECT)
    assert refused.value.installs == [{'id': record['id'], 'state': 'running', 'specs': ['numpy']}]
    assert refused.value.notebooks == [] and manager.path(PROJECT).is_dir()
    started = time.monotonic()
    await installer.close()
    assert time.monotonic() - started < 15
    assert not alive(pip_pid) and not alive(child_pid)
    final = installer.get(record['id'])
    assert final['state'] == 'uncertain' and final['notice'] == UNCERTAIN_NOTICE
    assert final['error'] == 'Server shut down while pip was running; not re-run' and 'line 249' in final['output_tail']
    with pytest.raises(PackageError):
        await installer.submit(PROJECT, 'op-late', ['numpy'], 'user')
    assert await manager.reset(PROJECT) is True  # Nothing uses it any more.


async def test_timeout_kills_the_process_group_and_is_uncertain(manager, journal):
    await manager.ensure(PROJECT)
    control(manager, PROJECT, mode='block')
    installer = PackageInstaller(journal, manager, timeout=2)
    record = await installer.wait((await installer.submit(PROJECT, 'op-t', ['numpy'], 'user'))['id'])
    pip_pid, child_pid = map(int, (manager.path(PROJECT) / 'fake-pip.pids').read_text().split())
    assert record['state'] == 'uncertain' and 'did not finish within 2s' in record['error']
    assert not alive(pip_pid) and not alive(child_pid)


async def test_restart_marks_running_uncertain_and_requested_failed_never_rerun(manager, journal):
    installer = PackageInstaller(journal, manager)
    with journal.bookkeeping() as db:
        for row_id, state in (('r1', 'running'), ('r2', 'requested'), ('r3', 'succeeded')):
            db.execute("INSERT INTO package_installs (id, env_id, operation_id, specs, state, requested_by, created_at) "
                       "VALUES (?, ?, ?, '[\"numpy\"]', ?, 'user', 1)", (row_id, PROJECT, 'op-' + row_id, state))
    restarted = PackageInstaller(journal, manager)
    restarted.recover()
    assert restarted.get('r1')['state'] == 'uncertain' and restarted.get('r1')['notice'] == UNCERTAIN_NOTICE
    assert restarted.get('r2')['state'] == 'failed' and 'before pip started' in restarted.get('r2')['error']
    assert restarted.get('r3')['state'] == 'succeeded' and 'notice' not in restarted.get('r3')
    assert restarted.tasks == {} and not manager.path(PROJECT).exists()  # Nothing re-ran.
    assert (await restarted.submit(PROJECT, 'op-r1', ['numpy'], 'user'))['state'] == 'uncertain'  # Replay, not re-run.
    del installer


async def test_environment_creation_failure_is_a_failed_install(manager, journal, monkeypatch):
    from runtime.environments import KernelEnvironmentError
    async def broken(self, temporary):
        raise KernelEnvironmentError('python -m venv exited with 1: simulated')
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', broken)
    installer = PackageInstaller(journal, manager)
    record = await installer.wait((await installer.submit(PROJECT, 'op-e', ['numpy'], 'user'))['id'])
    assert record['state'] == 'failed' and record['started_at'] is None
    assert record['error'] == 'Project environment could not be prepared: python -m venv exited with 1: simulated'


def test_pre_4d_version_8_database_gains_the_harness_tables(tmp_path):
    """An older experiment also used user_version 8, with different empty agent tables."""
    root = tmp_path / 'application'
    notebooks = NotebookStore(tmp_path / 'notebooks')
    store = ApplicationStore(root, notebooks)
    store.close()
    db = sqlite3.connect(root / 'application.sqlite3')
    for name in ('package_installs', 'agent_steps', 'agent_tool_calls', 'agent_approvals', 'agent_events', 'agent_runs',
                 'workspace_conversations'):
        db.execute(f'DROP TABLE IF EXISTS {name}')
    db.execute('CREATE TABLE agent_runs (id TEXT PRIMARY KEY, state TEXT)')
    db.execute('CREATE TABLE agent_turns (id TEXT PRIMARY KEY)')
    db.execute('PRAGMA user_version=8')
    db.commit()
    db.close()
    notebooks.close()
    reopened = NotebookStore(tmp_path / 'notebooks')
    migrated = ApplicationStore(root, reopened)
    try:
        with migrated.transaction():
            assert migrated.db.execute('PRAGMA user_version').fetchone()[0] == 8
            assert migrated.db.execute("SELECT 1 FROM sqlite_master WHERE name='package_installs'").fetchone()
            assert migrated.db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_steps'").fetchone()
            assert migrated.db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_turns'").fetchone() is None
        PackageInstaller(migrated, type('E', (), {'running_installs': None})()).recover()
    finally:
        migrated.close()
        reopened.close()


def test_schema_v8_fresh_and_from_v7(tmp_path, journal):
    assert SCHEMA_VERSION == 8
    with journal.transaction():
        assert journal.db.execute('PRAGMA user_version').fetchone()[0] == 8
        assert journal.db.execute("SELECT 1 FROM sqlite_master WHERE name='package_installs'").fetchone()
    journal.close()
    db = sqlite3.connect(tmp_path / 'application' / 'application.sqlite3')
    db.execute('DROP TABLE package_installs'); db.execute('PRAGMA user_version=7'); db.commit(); db.close()
    store = NotebookStore(tmp_path / 'private2')
    migrated = ApplicationStore(tmp_path / 'application', store)
    try:
        with migrated.transaction():
            assert migrated.db.execute('PRAGMA user_version').fetchone()[0] == 8
            columns = [r[1] for r in migrated.db.execute('PRAGMA table_info(package_installs)')]
        assert columns == ['seq', 'id', 'env_id', 'operation_id', 'specs', 'state', 'exit_code', 'output_tail', 'error',
                           'requested_by', 'created_at', 'started_at', 'finished_at']
        with pytest.raises(ApplicationError):  # CHECK constraint (bookkeeping wraps IntegrityError)
            with migrated.bookkeeping() as db:
                db.execute("INSERT INTO package_installs (id, env_id, operation_id, specs, state, requested_by, created_at) "
                           "VALUES ('x', 'e', 'o', '[]', 'bogus', 'user', 1)")
    finally:
        migrated.close(); store.close()


# ---- API ----------------------------------------------------------------------------------

@pytest.fixture
def physical(tmp_path, manager, monkeypatch):
    import runtime.supervisor as supervisor_module
    from test_kernel_environments import FakeClient
    monkeypatch.setattr(supervisor_module, 'GatewayClient', FakeClient)
    root = tmp_path / 'workspace'; root.mkdir()
    app = create_app(workspace_root=root)
    store = WorkspaceNotebookStore(tmp_path / 'private', app.state.workspace)
    journal = ApplicationStore(tmp_path / 'application', store)
    app.state.notebook_store, app.state.application_store = store, journal
    app.state.workspace_mutation = WorkspaceMutation(app.state.workspace, journal)
    supervisor = RuntimeSupervisor({'local': FakeProvider()}, environment_resolver=environment_resolver(app, manager))
    app.state.supervisor, app.state.kernel_environments = supervisor, manager
    app.state.package_installer = PackageInstaller(journal, manager)
    app.state.notebook_service = NotebookService(store, supervisor)
    app.state.dashboard_observation = DashboardObservation(app)
    yield app, store
    journal.close(); store.close(); app.state.workspace.close()


async def call(app, method, path, **kwargs):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://europa') as http:
        return await getattr(http, method)('/api/' + path, **kwargs)


async def test_packages_api_install_replay_history_and_errors(physical, manager):
    app, store = physical
    project = await call(app, 'post', 'workspace/projects', json={'path': 'Alpha', 'operation_id': 'p'})
    nid = (await call(app, 'post', 'workspace/notebooks', json={'path': 'Alpha/One.ipynb', 'operation_id': 'n'})).json()['notebook_id']
    env_id = project.json()['id']
    empty = (await call(app, 'get', f'notebooks/{nid}/packages')).json()
    assert empty == {'env_id': env_id, 'scope': 'project', 'installed': [], 'running': [], 'history': [], 'warning': PYPI_WARNING}
    body = {'operation_id': 'owner-1', 'specs': ['numpy']}
    accepted = await call(app, 'post', f'notebooks/{nid}/packages', json=body)
    assert accepted.status_code == 202 and accepted.json()['requested_by'] == 'user' and accepted.json()['env_id'] == env_id
    record = await app.state.package_installer.wait(accepted.json()['id'])
    assert record['state'] == 'succeeded'
    assert (await call(app, 'get', f"package-installs/{record['id']}")).json() == record
    replay = await call(app, 'post', f'notebooks/{nid}/packages', json=body)
    assert replay.status_code == 202 and replay.json() == record and len(pip_log(manager, env_id)) == 1
    listing = (await call(app, 'get', f'notebooks/{nid}/packages')).json()
    assert listing['installed'] == [{'name': 'europa-test-pkg', 'version': '1.0', 'source': 'environment'},
                                    {'name': 'ipykernel', 'version': '6.30.1', 'source': 'base'}]
    assert [h['id'] for h in listing['history']] == [record['id']]
    assert (await call(app, 'get', f'notebooks/{nid}/package-installs')).json() == {'env_id': env_id, 'items': [record]}
    for bad in (['numpy; rm -rf /'], ['--index-url=https://x'], []):
        assert (await call(app, 'post', f'notebooks/{nid}/packages', json={'operation_id': 'bad', 'specs': bad})).status_code == 422
    assert (await call(app, 'post', f'notebooks/{nid}/packages', json={'operation_id': 'owner-1', 'specs': ['six']})).status_code == 409
    assert (await call(app, 'get', 'package-installs/' + 'f' * 32)).status_code == 404
    cross = await call(app, 'post', f'notebooks/{nid}/packages', json=body, headers={'Origin': 'http://evil.example'})
    assert cross.status_code == 403
    assert (await call(app, 'post', 'kernel/install-packages')).status_code == 501
    # Reset refusal lists a running install (4a route, 4b source).
    control(manager, env_id, mode='block')
    blocked = (await call(app, 'post', f'notebooks/{nid}/packages', json={'operation_id': 'owner-2', 'specs': ['six']})).json()
    async with asyncio.timeout(20):
        while app.state.package_installer.get(blocked['id'])['state'] != 'running':
            await asyncio.sleep(0.05)
    refused = await call(app, 'post', f'notebooks/{nid}/environment/reset')
    assert refused.status_code == 409
    assert refused.json()['detail']['installs'] == [{'id': blocked['id'], 'state': 'running', 'specs': ['six']}]
    busy = await call(app, 'post', f'notebooks/{nid}/packages', json={'operation_id': 'owner-3', 'specs': ['idna']})
    assert busy.status_code == 409
    await app.state.package_installer.close()
    assert app.state.package_installer.get(blocked['id'])['state'] == 'uncertain'
    standalone = store.create('Loose')['metadata']['europa']['notebook_id']
    assert (await call(app, 'get', f'notebooks/{standalone}/packages')).json()['env_id'] == WORKSPACE_DEFAULT


async def test_packages_api_is_501_for_containerd_and_external(physical):
    from runtime.contracts import RuntimeHandle, RuntimeState
    app, store = physical
    nid = store.create('Loose')['metadata']['europa']['notebook_id']
    supervisor = app.state.supervisor
    supervisor.handles['ext'] = RuntimeHandle('ext', 'external', nid, None, 1, RuntimeState.READY, 'now')
    supervisor.notebooks[nid] = 'ext'
    for method, path, kwargs in (('get', f'notebooks/{nid}/packages', {}),
                                 ('post', f'notebooks/{nid}/packages', {'json': {'operation_id': 'x', 'specs': ['numpy']}}),
                                 ('get', f'notebooks/{nid}/package-installs', {})):
        response = await call(app, method, path, **kwargs)
        assert response.status_code == 501 and 'externally attached' in response.json()['detail']
    del supervisor.notebooks[nid], supervisor.handles['ext']
    app.state.kernel_environments = app.state.package_installer = None
    supervisor.default_provider = 'containerd'
    for method, path, kwargs in (('get', f'notebooks/{nid}/packages', {}),
                                 ('post', f'notebooks/{nid}/packages', {'json': {'operation_id': 'x', 'specs': ['numpy']}})):
        response = await call(app, method, path, **kwargs)
        assert response.status_code == 501 and response.json()['detail'] == 'Project environments are not supported for containerd runtimes yet'
    response = await call(app, 'get', 'package-installs/' + 'a' * 32)
    assert response.status_code == 501
