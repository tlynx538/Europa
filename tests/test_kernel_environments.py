"""Phase 4D-B/4a: private project kernel environments and local runtime wiring (no Gateway)."""
import asyncio
import json
import os
import runpy
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from traitlets.config import Config

import runtime.environments as environments_module
import runtime.supervisor as supervisor_module
from application.store import ApplicationStore
from main import create_app
from notebooks.environment import BASE_NOTICE, MOVED_NOTICE, PREPARING, environment_resolver
from notebooks.service import NotebookService
from runtime.contracts import GatewayEndpoint, RuntimeErrorBase, RuntimeHandle, RuntimeSpec, RuntimeState, RuntimeStatus
from runtime.environments import (
    PYTHON, WORKSPACE_DEFAULT, KernelEnvironmentError, KernelEnvironmentManager, base_interpreter,
    base_site_packages, kernelspec, verify_environment,
)
from runtime.local import LocalRuntimeProvider
from runtime.supervisor import RuntimeSupervisor
from workspace.dashboard import DashboardObservation
from workspace.mutation import WorkspaceMutation
from workspace.notebooks import WorkspaceNotebookStore

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'gateway/jupyter_kernel_gateway_config.py'
PROJECT = 'a' * 32


def venv_listing():
    site = Path(base_site_packages())
    return sorted((p.name, p.stat().st_mtime_ns) for p in site.iterdir()), site.stat().st_mtime_ns


async def fake_venv(self, temporary):
    """Same layout as `python -m venv` (interpreter symlinks, pyvenv.cfg, site-packages)."""
    def build():
        (temporary / 'bin').mkdir()
        os.symlink(base_interpreter(), temporary / 'bin' / PYTHON)
        os.symlink(PYTHON, temporary / 'bin/python3')
        os.symlink(PYTHON, temporary / 'bin/python')
        (temporary / 'lib' / PYTHON / 'site-packages').mkdir(parents=True)
        (temporary / 'bin/pip').write_text(f'#!{temporary}/bin/python\n')
        (temporary / 'pyvenv.cfg').write_text(f'home = {base_interpreter().parent}\nversion = 3.13.0\n')
    await asyncio.to_thread(build)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', fake_venv)
    (tmp_path / 'application').mkdir(mode=0o700)
    return KernelEnvironmentManager(tmp_path / 'application' / 'kernel-envs')


async def test_real_creation_layout_pth_kernelspec_and_base_untouched(tmp_path):
    """Real offline `python -m venv` (bundled ensurepip); never writes into Europa's .venv."""
    before = venv_listing()
    (tmp_path / 'application').mkdir(mode=0o700)
    manager = KernelEnvironmentManager(tmp_path / 'application' / 'kernel-envs')
    env = await manager.ensure(PROJECT)
    assert env == manager.root / PROJECT and manager.status(PROJECT)['state'] == 'ready'
    assert os.stat(manager.root).st_mode & 0o777 == 0o700 and os.stat(env).st_mode & 0o777 == 0o700
    assert sorted(os.listdir(manager.root)) == [PROJECT]  # No partial/temporary directory remains.
    site = env / 'lib' / PYTHON / 'site-packages'
    assert (site / 'europa-base.pth').read_text() == base_site_packages() + '\n'
    assert json.loads((env / 'share/jupyter/kernels/python3/kernel.json').read_text()) == {
        'argv': [str(env / 'bin/python'), '-m', 'ipykernel_launcher', '-f', '{connection_file}'],
        'display_name': 'Python 3', 'language': 'python', 'metadata': {'debugger': True},
        'env': {'VIRTUAL_ENV': str(env), 'PATH': f'{env}/bin:/usr/bin:/bin'}}
    assert Path(os.path.realpath(env / 'bin/python')) == base_interpreter()
    assert 'include-system-site-packages = false' in (env / 'pyvenv.cfg').read_text()
    assert str(tmp_path) not in (env / 'bin/pip').read_text().replace(str(env), '')  # Shebang names the final path.
    assert (env / 'bin/pip').read_text().startswith(f'#!{env}/bin/python')
    probe = subprocess.run([str(env / 'bin/python'), '-c',
        'import sys, ipykernel, pip; print(sys.prefix); print(ipykernel.__file__); print(pip.__file__)'],
        capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})
    prefix, ipykernel, pip = probe.stdout.splitlines()
    assert prefix == str(env) and ipykernel.startswith(base_site_packages()) and pip.startswith(str(site))
    assert verify_environment(env) == {'python_version': '.'.join(map(str, sys.version_info[:3]))}
    assert await manager.ensure(PROJECT) == env  # Verified reuse, not recreation.
    assert venv_listing() == before


async def test_privacy_owner_symlinks_and_base_interpreter_checks(manager, tmp_path, monkeypatch):
    env = await manager.ensure(WORKSPACE_DEFAULT)
    verify_environment(env)
    os.chmod(env, 0o755)
    with pytest.raises(KernelEnvironmentError, match='private'):
        verify_environment(env)
    os.chmod(env, 0o700)
    os.chmod(manager.root, 0o750)
    with pytest.raises(KernelEnvironmentError, match='root must be private'):
        await manager.ensure(WORKSPACE_DEFAULT)
    os.chmod(manager.root, 0o700)
    real_uid = os.geteuid()
    with monkeypatch.context() as patched:
        patched.setattr(environments_module.os, 'geteuid', lambda: real_uid + 1)
        with pytest.raises(KernelEnvironmentError, match='not owned'):
            verify_environment(env)
    site = env / 'lib' / PYTHON / 'site-packages'
    os.symlink('/etc', site / 'planted')
    with pytest.raises(KernelEnvironmentError, match='unexpected symlink: lib/python3.13/site-packages/planted'):
        verify_environment(env)
    os.unlink(site / 'planted')
    os.symlink('lib', env / 'lib64')  # venv's own lib64 link is allowed...
    verify_environment(env)
    os.unlink(env / 'lib64'); os.symlink('/usr/lib', env / 'lib64')  # ...pointing anywhere else is not.
    with pytest.raises(KernelEnvironmentError, match='lib64'):
        verify_environment(env)
    os.unlink(env / 'lib64')
    os.unlink(env / 'bin/python'); os.symlink('/bin/sh', env / 'bin/python')
    with pytest.raises(KernelEnvironmentError, match="bin/python is not Europa's base interpreter"):
        verify_environment(env)
    os.unlink(env / 'bin/python'); os.symlink(PYTHON, env / 'bin/python')
    (site / 'europa-base.pth').write_text('/tmp/elsewhere\n')
    with pytest.raises(KernelEnvironmentError, match='base path'):
        verify_environment(env)
    (site / 'europa-base.pth').write_text(base_site_packages() + '\n')
    verify_environment(env)
    # A symlinked environment directory is never followed, even to a valid environment.
    os.rename(env, tmp_path / 'elsewhere')
    os.symlink(tmp_path / 'elsewhere', env)
    with pytest.raises(KernelEnvironmentError, match='real directory'):
        await manager.ensure(WORKSPACE_DEFAULT)
    with pytest.raises(KernelEnvironmentError):
        manager.env_id('../escape')
    assert manager.env_id(None) == WORKSPACE_DEFAULT and manager.env_id(PROJECT) == PROJECT


async def test_creation_failure_and_cancellation_leave_no_partial_environment(manager, monkeypatch):
    async def broken(self, temporary):
        (temporary / 'partial').write_text('x')
        raise KernelEnvironmentError('python -m venv exited with 1: simulated')
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', broken)
    with pytest.raises(KernelEnvironmentError, match='^Project environment could not be prepared: python -m venv exited with 1: simulated$'):
        await manager.ensure(PROJECT)
    assert os.listdir(manager.root) == []
    assert manager.status(PROJECT) == {'state': 'failed', 'created': False, 'python_version': None,
        'error': 'Project environment could not be prepared: python -m venv exited with 1: simulated'}
    started = asyncio.Event()
    async def hanging(self, temporary):
        started.set(); await asyncio.Event().wait()
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', hanging)
    task = asyncio.create_task(manager.ensure(PROJECT))
    await started.wait()
    assert manager.status(PROJECT)['state'] == 'preparing'
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert os.listdir(manager.root) == [] and PROJECT not in manager.preparing
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', fake_venv)
    await manager.ensure(PROJECT)
    assert manager.status(PROJECT)['state'] == 'ready' and PROJECT not in manager.failures


async def test_real_venv_subprocess_failure_is_reported(tmp_path, monkeypatch):
    (tmp_path / 'application').mkdir(mode=0o700)
    manager = KernelEnvironmentManager(tmp_path / 'application' / 'kernel-envs')
    monkeypatch.setattr(environments_module.sys, 'executable', '/usr/bin/false')
    with pytest.raises(KernelEnvironmentError, match='^Project environment could not be prepared: python -m venv exited with 1'):
        await manager.ensure(PROJECT)
    assert os.listdir(manager.root) == []


# ---- Local provider JUPYTER_PATH condition -------------------------------------------------

def captured_start(monkeypatch):
    seen = []
    async def refuse(*args, **kwargs):
        seen.append(kwargs['env'])
        raise OSError('test stops before launching Gateway')
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', refuse)
    return seen


async def test_provider_accepts_only_verified_kernel_env_jupyter_path(manager, tmp_path, monkeypatch):
    env = await manager.ensure(PROJECT)
    provider = LocalRuntimeProvider(root=tmp_path)
    good = str(env / 'share/jupyter')
    with pytest.raises(RuntimeErrorBase, match='must name a Europa kernel environment'):
        provider._check_kernel_environment(good)  # Provider without a kernel-envs root rejects all.
    provider.kernel_environments = manager.root
    provider._check_kernel_environment(good)
    outside = tmp_path / 'outside' / PROJECT
    outside.mkdir(parents=True)
    rejected = {
        'relative': 'kernel-envs/x/share/jupyter',
        'multiple': good + os.pathsep + str(tmp_path),
        'outside': str(outside / 'share/jupyter'),
        'dotdot': str(manager.root / PROJECT / '..' / PROJECT / 'share/jupyter'),
        'not share/jupyter': str(env / 'share'),
        'root itself': str(manager.root / 'share/jupyter'),
        'missing env': str(manager.root / ('b' * 32) / 'share/jupyter'),
    }
    for name, value in rejected.items():
        with pytest.raises(RuntimeErrorBase):
            provider._check_kernel_environment(value)
    # Symlinked component inside kernel-envs that resolves to a valid environment.
    os.symlink(env, manager.root / ('c' * 32))
    with pytest.raises(RuntimeErrorBase, match='symlinked'):
        provider._check_kernel_environment(str(manager.root / ('c' * 32) / 'share/jupyter'))
    spec_file = env / 'share/jupyter/kernels/python3/kernel.json'
    original = spec_file.read_text()
    for argv0 in (sys.executable, os.path.realpath(env / 'bin/python'), str(manager.root / ('c' * 32) / 'bin/python')):
        spec_file.write_text(json.dumps({**json.loads(original), 'argv': [argv0, '-m', 'ipykernel_launcher']}))
        with pytest.raises(RuntimeErrorBase, match="must use that environment's bin/python"):
            provider._check_kernel_environment(good)
    spec_file.write_text(original)
    # Through provision: other keys stay rejected; nothing is spawned.
    seen = captured_start(monkeypatch)
    for key in ('PATH', 'PYTHONPATH', 'VIRTUAL_ENV', 'HOME', 'JUPYTER_CONFIG_DIR'):
        with pytest.raises(RuntimeErrorBase, match='accepts only locale overrides'):
            await provider.provision(RuntimeSpec('n', environment={'JUPYTER_PATH': good, key: '/x'}))
    with pytest.raises(RuntimeErrorBase, match='inside the kernel-envs'):
        await provider.provision(RuntimeSpec('n', environment={'JUPYTER_PATH': str(outside / 'share/jupyter')}))
    assert seen == [] and provider._runtimes == {}
    # Accepted override reaches Gateway; default stays the Gateway interpreter's share/jupyter.
    for environment, expected in (({'JUPYTER_PATH': good, 'LANG': 'C.UTF-8'}, good),
                                  ({}, str(Path(sys.prefix) / 'share/jupyter'))):
        with pytest.raises(RuntimeErrorBase, match='Gateway startup failed'):
            await provider.provision(RuntimeSpec('n', environment=environment))
        assert seen[-1]['JUPYTER_PATH'] == expected
        assert seen[-1]['PATH'] == f'{Path(sys.executable).parent}:/usr/bin:/bin'
    assert seen[0]['LANG'] == 'C.UTF-8' and 'VIRTUAL_ENV' not in seen[0]


def load_gateway_config(monkeypatch, value):
    monkeypatch.setenv('KG_AUTH_TOKEN', 'test-token')
    monkeypatch.delenv('KG_PORT', raising=False)
    if value is None:
        monkeypatch.delenv('JUPYTER_PATH', raising=False)
    else:
        monkeypatch.setenv('JUPYTER_PATH', value)
    config = Config()
    runpy.run_path(str(CONFIG), init_globals={'get_config': lambda: config})
    return config


def test_gateway_config_kernel_dirs_unset_is_unchanged_and_set_selects_env(monkeypatch, tmp_path):
    default = load_gateway_config(monkeypatch, None)
    assert default.KernelSpecManager.kernel_dirs == [str(Path(sys.prefix) / 'share/jupyter/kernels')]
    assert default.KernelSpecManager.allowed_kernelspecs == {'python3'}
    assert default.KernelGatewayApp.env_process_whitelist == ['HOME', 'TMPDIR', 'LANG', 'LC_ALL']
    assert (default.KernelGatewayApp.ip, default.KernelGatewayApp.port, default.KernelGatewayApp.auth_token) == ('127.0.0.1', 8888, 'test-token')
    for relative in ('', 'relative/share/jupyter'):
        assert load_gateway_config(monkeypatch, relative) == default
    selected = load_gateway_config(monkeypatch, str(tmp_path / 'env/share/jupyter') + os.pathsep + '/ignored')
    assert selected.KernelSpecManager.kernel_dirs == [str(tmp_path / 'env/share/jupyter/kernels')]
    assert selected.KernelSpecManager.allowed_kernelspecs == {'python3'}
    selected.KernelSpecManager.kernel_dirs = default.KernelSpecManager.kernel_dirs
    assert selected == default  # Nothing else changes.
    # Containerd images use their own config and never read JUPYTER_PATH.
    assert 'JUPYTER_PATH' not in (ROOT / 'runtime-image/gateway_config.py').read_text()


# ---- Supervisor resolver -------------------------------------------------------------------

class FakeClient:
    def __init__(self, url, token): self._owned, self._initial_kernel = set(), None
    async def __aenter__(self): return self
    async def health(self): return {}
    async def close(self): pass


class FakeProvider:
    config = None
    def __init__(self): self.specs, self.destroyed, self.records = [], [], {}
    async def provision(self, spec):
        self.specs.append(spec)
        handle = RuntimeHandle(f'{spec.provider}-{len(self.specs)}', spec.provider, spec.notebook_id,
                               GatewayEndpoint('http://127.0.0.1:1', 't'), 1, RuntimeState.READY, 'now')
        self.records[handle.runtime_id] = handle
        return handle
    async def inspect(self, runtime_id): return RuntimeStatus(self.records[runtime_id], True, True)
    async def destroy(self, runtime_id): self.destroyed.append(runtime_id)
    async def close(self): pass


@pytest.fixture
def fake_clients(monkeypatch):
    monkeypatch.setattr(supervisor_module, 'GatewayClient', FakeClient)


async def test_resolver_runs_only_for_new_local_runtimes_and_records_env(fake_clients):
    calls = []
    async def resolve(notebook):
        calls.append(notebook)
        return PROJECT, f'/k/{PROJECT}/share/jupyter'
    provider, other = FakeProvider(), FakeProvider()
    supervisor = RuntimeSupervisor({'local': provider, 'containerd': other}, environment_resolver=resolve)
    handle = await supervisor.ensure(RuntimeSpec('nb', environment={'LANG': 'C'}))
    assert provider.specs[0].environment == {'LANG': 'C', 'JUPYTER_PATH': f'/k/{PROJECT}/share/jupyter'}
    assert supervisor.environments == {handle.runtime_id: PROJECT} and supervisor.environment_users(PROJECT) == {'nb'}
    assert await supervisor.ensure(RuntimeSpec('nb')) == handle and calls == ['nb']  # Existing handle: no resolution.
    await supervisor.ensure(RuntimeSpec('box', provider='containerd'))
    assert other.specs[0].environment == {} and calls == ['nb']
    await supervisor.destroy_notebook('nb')
    assert supervisor.environments == {} and supervisor.environment_users(PROJECT) == set()
    assert supervisor.environment_pending == {}
    await supervisor.close()


async def test_slow_resolver_does_not_hold_the_notebook_lock_and_publishes_nothing_on_close(fake_clients):
    """Team-Lead risk 2: creation is outside the per-notebook lock."""
    entered, release = asyncio.Event(), asyncio.Event()
    async def slow(notebook):
        entered.set(); await release.wait()
        return PROJECT, '/k'
    provider = FakeProvider()
    supervisor = RuntimeSupervisor({'local': provider}, environment_resolver=slow)
    pending = asyncio.create_task(supervisor.ensure(RuntimeSpec('nb')))
    await entered.wait()
    assert not supervisor._lock('nb').locked()
    assert supervisor.environment_pending == {('nb', None): 1}
    started = time.monotonic()
    await asyncio.wait_for(supervisor.destroy_notebook('nb'), 1)  # Interrupt/destroy are not blocked.
    async with asyncio.timeout(1):
        async with supervisor._lock('nb'):
            pass
    await asyncio.wait_for(supervisor.close(), 1)
    assert time.monotonic() - started < 1
    release.set()
    with pytest.raises(RuntimeErrorBase, match='closing'):
        await pending
    assert provider.specs == [] and supervisor.handles == {} and supervisor.notebooks == {}
    assert supervisor.environments == {} and supervisor.environment_pending == {}


async def test_failing_resolver_publishes_no_handle_and_records_failure(fake_clients):
    async def failing(notebook):
        raise KernelEnvironmentError('Project environment could not be prepared: simulated')
    provider = FakeProvider()
    supervisor = RuntimeSupervisor({'local': provider}, environment_resolver=failing)
    with pytest.raises(KernelEnvironmentError, match='simulated'):
        await supervisor.client_for('nb')
    assert provider.specs == [] and supervisor.handles == {} and supervisor.notebooks == {}
    assert supervisor.environments == {} and supervisor.environment_pending == {}
    assert supervisor.environment_failures == {'nb': 'Project environment could not be prepared: simulated'}
    assert not supervisor._lock('nb').locked()
    await supervisor.close()


# ---- Routes: environment view, failure receipt, reset, 501 ---------------------------------

@pytest.fixture
def physical(tmp_path, manager, fake_clients):
    root = tmp_path / 'workspace'; root.mkdir()
    app = create_app(workspace_root=root)
    store = WorkspaceNotebookStore(tmp_path / 'private', app.state.workspace)
    journal = ApplicationStore(tmp_path / 'application', store)
    app.state.notebook_store, app.state.application_store = store, journal
    app.state.workspace_mutation = WorkspaceMutation(app.state.workspace, journal)
    provider = FakeProvider()
    supervisor = RuntimeSupervisor({'local': provider}, environment_resolver=environment_resolver(app, manager))
    app.state.supervisor, app.state.kernel_environments = supervisor, manager
    app.state.notebook_service = NotebookService(store, supervisor)
    app.state.dashboard_observation = DashboardObservation(app)
    yield app, root, store, provider
    journal.close(); store.close(); app.state.workspace.close()


async def call(app, method, path, **kwargs):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://europa') as http:
        return await getattr(http, method)('/api/' + path, **kwargs)


async def project_notebook(app, folder, name):
    project = await call(app, 'post', 'workspace/projects', json={'path': folder, 'operation_id': 'p-' + folder})
    assert project.status_code == 201, project.text
    created = await call(app, 'post', 'workspace/notebooks', json={'path': f'{folder}/{name}', 'operation_id': 'n-' + name})
    assert created.status_code == 201, created.text
    return created.json()['notebook_id'], project.json()['id']


async def test_environment_view_restart_reset_and_recreate(physical, manager):
    app, root, store, provider = physical
    nid, project = await project_notebook(app, 'Alpha', 'One.ipynb')
    other, _ = await project_notebook(app, 'Alpha', 'Two.ipynb')
    standalone = store.create('Loose')['metadata']['europa']['notebook_id']
    view = (await call(app, 'get', f'notebooks/{nid}/environment')).json()
    assert view == {'env_id': project, 'scope': 'project', 'python_version': None, 'created': False,
                    'runtime_uses_env': False, 'state': 'missing', 'runtime_active': False, 'runtime_env_id': None}
    assert (await call(app, 'get', f'notebooks/{standalone}/environment')).json()['env_id'] == WORKSPACE_DEFAULT
    assert (await call(app, 'get', f'notebooks/{"f" * 32}/environment')).status_code == 404
    # A runtime started before environments existed keeps its kernel and is labelled.
    app.state.supervisor.environment_resolver, resolver = None, app.state.supervisor.environment_resolver
    await call(app, 'post', 'runtime/provision', params={'notebook_id': nid})
    app.state.supervisor.environment_resolver = resolver
    view = (await call(app, 'get', f'notebooks/{nid}/environment')).json()
    assert view['runtime_active'] and not view['runtime_uses_env'] and view['notice'] == BASE_NOTICE
    # Restart = existing DELETE, then an explicit provision.
    assert (await call(app, 'delete', 'runtime', params={'notebook_id': nid})).status_code == 204
    assert (await call(app, 'post', 'runtime/provision', params={'notebook_id': nid})).status_code == 201
    assert provider.specs[-1].environment == {'JUPYTER_PATH': str(manager.root / project / 'share/jupyter')}
    view = (await call(app, 'get', f'notebooks/{nid}/environment')).json()
    assert view['runtime_uses_env'] and view['state'] == 'ready' and view['created'] and 'notice' not in view
    assert view['python_version'] == '3.13.0'
    await call(app, 'post', 'runtime/provision', params={'notebook_id': other})
    # Reset refuses while live runtimes use it, naming every one and any running install.
    manager.running_installs = lambda env_id: [{'id': 'install-1', 'state': 'running'}] if env_id == project else []
    refused = await call(app, 'post', f'notebooks/{nid}/environment/reset')
    assert refused.status_code == 409
    detail = refused.json()['detail']
    assert detail['notebooks'] == sorted([nid, other]) and detail['installs'] == [{'id': 'install-1', 'state': 'running'}]
    assert 'runtime DELETE' in detail['message'] and 'not restart' in detail['message']
    assert (manager.root / project).is_dir()
    await call(app, 'delete', 'runtime', params={'notebook_id': nid})
    await call(app, 'delete', 'runtime', params={'notebook_id': other})
    assert (await call(app, 'post', f'notebooks/{nid}/environment/reset')).json()['detail']['notebooks'] == []
    manager.running_installs = lambda env_id: []
    reset = await call(app, 'post', f'notebooks/{nid}/environment/reset')
    assert reset.status_code == 200 and reset.json() == {'env_id': project, 'removed': True, 'state': 'missing'}
    assert not (manager.root / project).exists() and os.listdir(manager.root) == []
    # The next run recreates it.
    await call(app, 'post', 'runtime/provision', params={'notebook_id': nid})
    assert (await call(app, 'get', f'notebooks/{nid}/environment')).json()['state'] == 'ready'
    # A move to another project makes the live runtime "other environment".
    app.state.supervisor.environments[app.state.supervisor.notebooks[nid]] = 'b' * 32
    assert (await call(app, 'get', f'notebooks/{nid}/environment')).json()['notice'] == MOVED_NOTICE
    cross = await call(app, 'post', f'notebooks/{nid}/environment/reset', headers={'Origin': 'http://evil.example'})
    assert cross.status_code == 403


async def test_creation_failure_ends_in_clear_non_applied_receipt(physical, monkeypatch):
    app, root, store, provider = physical
    async def broken(self, temporary):
        raise KernelEnvironmentError('python -m venv exited with 1: simulated')
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', broken)
    nid, _ = await project_notebook(app, 'Beta', 'Fail.ipynb')
    cell = (await call(app, 'post', f'notebooks/{nid}/cells', json={'revision': 1, 'source': 'print(1)'})).json()['cells'][0]['id']
    accepted = await call(app, 'post', f'notebooks/{nid}/cells/{cell}/execute', json={'revision': 2})
    assert accepted.status_code == 202
    await asyncio.wait_for(asyncio.gather(*app.state.notebook_service.tasks.values(), return_exceptions=True), 5)
    receipt = (await call(app, 'get', f"notebooks/{nid}/executions/{accepted.json()['execution_id']}")).json()
    message = 'Project environment could not be prepared: python -m venv exited with 1: simulated'
    assert receipt['state'] == 'uncertain' and receipt['error'] == message and 'result' not in receipt
    assert provider.specs == [] and app.state.supervisor.handles == {}
    session = (await call(app, 'get', f'notebooks/{nid}/session')).json()
    assert session == {'state': 'failed', 'ready': False, 'kernels': 0, 'detail': message}
    view = (await call(app, 'get', f'notebooks/{nid}/environment')).json()
    assert view['state'] == 'failed' and view['error'] == message
    dashboard = (await call(app, 'get', 'dashboard/sessions')).json()
    assert [i['state'] for i in dashboard['items'] if i['id'] == nid] == ['Needs attention']


async def test_preparing_status_is_visible_while_creating(physical, monkeypatch):
    app, root, store, provider = physical
    entered, release = asyncio.Event(), asyncio.Event()
    async def slow(self, temporary):
        entered.set(); await release.wait(); await fake_venv(self, temporary)
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', slow)
    nid = store.create('Loose')['metadata']['europa']['notebook_id']
    task = asyncio.create_task(app.state.supervisor.client_for(nid))
    await entered.wait()
    assert (await call(app, 'get', f'notebooks/{nid}/session')).json() == {
        'state': 'preparing', 'ready': False, 'kernels': 0, 'detail': PREPARING}
    view = (await call(app, 'get', f'notebooks/{nid}/environment')).json()
    assert view['state'] == 'preparing' and view['detail'] == PREPARING and view['env_id'] == WORKSPACE_DEFAULT
    release.set(); await task
    assert (await call(app, 'get', f'notebooks/{nid}/session')).json() == {'state': 'connected', 'ready': True, 'kernels': 0}


async def test_containerd_and_external_runtimes_return_501(physical):
    app, root, store, provider = physical
    nid = store.create('Loose')['metadata']['europa']['notebook_id']
    supervisor = app.state.supervisor
    supervisor.handles['ext'] = RuntimeHandle('ext', 'external', nid, None, 1, RuntimeState.READY, 'now')
    supervisor.notebooks[nid] = 'ext'
    for path in (f'notebooks/{nid}/environment',):
        response = await call(app, 'get', path)
        assert response.status_code == 501 and 'externally attached' in response.json()['detail']
    assert (await call(app, 'post', f'notebooks/{nid}/environment/reset')).status_code == 501
    del supervisor.notebooks[nid], supervisor.handles['ext']
    app.state.kernel_environments = None
    supervisor.default_provider = 'containerd'
    for method, path in (('get', f'notebooks/{nid}/environment'), ('post', f'notebooks/{nid}/environment/reset')):
        response = await call(app, method, path)
        assert response.status_code == 501 and response.json()['detail'] == 'Project environments are not supported for containerd runtimes yet'
    assert (await call(app, 'post', 'kernel/install-packages')).status_code == 501
