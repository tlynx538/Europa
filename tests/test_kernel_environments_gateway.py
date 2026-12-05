"""Phase 4D-B/4a on the real local Gateway (opt-in --run-local-gateway, offline).

Team-Lead risk 1: kernels run on their project environment, never on Europa's .venv.
Team-Lead risk 2: environment creation is outside the per-notebook lock; failure publishes nothing.
"""
import asyncio
import os
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from main import create_app
from runtime.environments import WORKSPACE_DEFAULT, KernelEnvironmentManager, base_site_packages
from runtime.local import LocalRuntimeProvider, alive

pytestmark = pytest.mark.integration
PROBE = 'import sys, ipykernel\nprint(sys.prefix)\nprint(sys.executable)'


@pytest.fixture
def roots(tmp_path, monkeypatch, request):
    if not request.config.getoption('--run-local-gateway'):
        pytest.skip('requires --run-local-gateway')
    assert Path(sys.prefix).resolve() == (Path(__file__).resolve().parents[1] / '.venv').resolve()
    for name, path in (('EUROPA_NOTEBOOK_ROOT', 'notebooks'), ('EUROPA_APPLICATION_ROOT', 'application'),
                       ('EUROPA_RUNTIME_REGISTRY', 'runtime.sqlite3')):
        monkeypatch.setenv(name, str(tmp_path / path))
    monkeypatch.setenv('EUROPA_GATEWAY_URL', '')
    (tmp_path / 'workspace').mkdir()
    return tmp_path


def venv_listing():
    site = Path(base_site_packages())
    return sorted((p.name, p.stat().st_mtime_ns) for p in site.iterdir()), site.stat().st_mtime_ns


class Session:
    def __init__(self, app, http):
        self.app, self.http = app, http

    async def json(self, method, path, status=None, **kwargs):
        response = await getattr(self.http, method)('/api/' + path, **kwargs)
        if status is not None:
            assert response.status_code == status, response.text
        return response

    async def project_notebook(self, folder, name):
        project = (await self.json('post', 'workspace/projects', 201, json={'path': folder, 'operation_id': uuid.uuid4().hex})).json()
        created = (await self.json('post', 'workspace/notebooks', 201, json={'path': f'{folder}/{name}', 'operation_id': uuid.uuid4().hex})).json()
        assert created['project_id'] == project['id']
        return created['notebook_id'], project['id']

    async def cell(self, notebook, source):
        document = (await self.json('get', f'notebooks/{notebook}', 200)).json()
        revision = document['metadata']['europa']['revision']
        inserted = (await self.json('post', f'notebooks/{notebook}/cells', 201, json={'revision': revision, 'source': source})).json()
        return inserted['cells'][-1]['id'], inserted['metadata']['europa']['revision']

    async def run(self, notebook, source=PROBE, timeout=90):
        cell, revision = await self.cell(notebook, source)
        accepted = (await self.json('post', f'notebooks/{notebook}/cells/{cell}/execute', 202, json={'revision': revision})).json()
        return await self.settle(notebook, accepted['execution_id'], timeout)

    async def settle(self, notebook, execution, timeout=90):
        async with asyncio.timeout(timeout):
            while True:
                receipt = (await self.json('get', f'notebooks/{notebook}/executions/{execution}', 200)).json()
                if receipt['state'] in ('applied', 'conflict', 'uncertain'):
                    return receipt
                await asyncio.sleep(0.1)  # Authoritative receipt state, not a visual signal.


def stdout(receipt):
    assert receipt['state'] == 'applied', receipt
    return ''.join(o.get('text', '') for o in receipt['result']['outputs'] if o['output_type'] == 'stream').splitlines()


async def session(roots, body):
    provider = LocalRuntimeProvider(root=roots)
    app = create_app(runtime_provider=provider, workspace_root=roots / 'workspace')
    processes = []
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://europa', timeout=120) as http:
                try:
                    await body(Session(app, http), provider)
                finally:
                    for runtime_id in provider._runtimes:
                        processes.extend(provider.processes(runtime_id))
    finally:
        assert not any(alive(p) for p in processes)
        assert not any(m.get('unreclaimed_processes') for m in provider.measurements)


async def test_project_and_standalone_kernels_run_on_their_environments(roots):
    before = venv_listing()
    envs = roots / 'application' / 'kernel-envs'

    async def body(s, provider):
        supervisor = s.app.state.supervisor
        # Startup's non-catalog "default" runtime already uses workspace-default.
        default_runtime = supervisor.notebooks['default']
        assert supervisor.environments[default_runtime] == WORKSPACE_DEFAULT
        kernel = (await s.app.state.gateway.create_kernel())['id']
        result = await s.app.state.gateway.execute(kernel, 'import sys\nprint(sys.prefix)', timeout=60)
        printed = ''.join(m['content']['text'] for m in result['messages'] if m['header']['msg_type'] == 'stream')
        assert printed.strip() == str(envs / WORKSPACE_DEFAULT)
        await s.app.state.gateway.terminate_kernel(kernel)

        alpha, alpha_project = await s.project_notebook('Alpha', 'One.ipynb')
        beta, beta_project = await s.project_notebook('Beta', 'Two.ipynb')
        standalone = (await s.json('post', 'notebooks', 201, json={'title': 'Loose'})).json()['metadata']['europa']['notebook_id']
        for notebook, env_id in ((alpha, alpha_project), (beta, beta_project), (standalone, WORKSPACE_DEFAULT)):
            prefix, executable = stdout(await s.run(notebook))
            assert prefix == str(envs / env_id), (notebook, prefix)
            assert executable == str(envs / env_id / 'bin/python')
            assert '.venv' not in prefix and Path(prefix).resolve() != Path(sys.prefix).resolve()
            view = (await s.json('get', f'notebooks/{notebook}/environment', 200)).json()
            assert view['env_id'] == env_id and view['runtime_uses_env'] and view['state'] == 'ready'
            assert view['scope'] == ('workspace' if env_id == WORKSPACE_DEFAULT else 'project')
        assert sorted(os.listdir(envs)) == sorted([alpha_project, beta_project, WORKSPACE_DEFAULT])

        # Reset refuses while the live runtime uses it; stop (DELETE), reset, the next run recreates.
        refused = await s.json('post', f'notebooks/{alpha}/environment/reset', 409)
        assert refused.json()['detail']['notebooks'] == [alpha] and refused.json()['detail']['installs'] == []
        await s.json('delete', 'runtime', 204, params={'notebook_id': alpha})
        reset = (await s.json('post', f'notebooks/{alpha}/environment/reset', 200)).json()
        assert reset == {'env_id': alpha_project, 'removed': True, 'state': 'missing'}
        assert not (envs / alpha_project).exists()
        prefix, _ = stdout(await s.run(alpha))
        assert prefix == str(envs / alpha_project) and (envs / alpha_project / 'share/jupyter/kernels/python3/kernel.json').is_file()
        # Explicit restart (DELETE + provision) keeps using the project environment.
        await s.json('delete', 'runtime', 204, params={'notebook_id': beta})
        await s.json('post', 'runtime/provision', 201, params={'notebook_id': beta})
        assert (await s.json('get', f'notebooks/{beta}/environment', 200)).json()['runtime_uses_env']

    await session(roots, body)
    assert venv_listing() == before


async def test_slow_and_failing_creation_does_not_block_and_publishes_nothing(roots, monkeypatch):
    real_venv = KernelEnvironmentManager._venv
    gate = {'entered': asyncio.Event(), 'release': asyncio.Event(), 'fail': True}

    async def controlled(self, temporary):
        if temporary.name.startswith('.' + WORKSPACE_DEFAULT):
            return await real_venv(self, temporary)  # Startup runtime is unaffected.
        gate['entered'].set()
        await gate['release'].wait()
        if gate['fail']:
            raise OSError('simulated creation failure')
        return await real_venv(self, temporary)
    monkeypatch.setattr(KernelEnvironmentManager, '_venv', controlled)

    async def body(s, provider):
        supervisor = s.app.state.supervisor
        notebook, project = await s.project_notebook('Gamma', 'Slow.ipynb')
        cell, revision = await s.cell(notebook, PROBE)
        started = time.monotonic()
        accepted = (await s.json('post', f'notebooks/{notebook}/cells/{cell}/execute', 202, json={'revision': revision})).json()
        await asyncio.wait_for(gate['entered'].wait(), 30)
        assert not supervisor._lock(notebook).locked()
        session = (await s.json('get', f'notebooks/{notebook}/session', 200)).json()
        assert session == {'state': 'preparing', 'ready': False, 'kernels': 0, 'detail': 'Preparing the project environment…'}
        # Interrupt and destroy answer promptly while creation is pending.
        interrupt = await s.json('post', f"notebooks/{notebook}/executions/{accepted['execution_id']}/interrupt")
        assert interrupt.status_code == 409
        await s.json('delete', 'runtime', 204, params={'notebook_id': notebook})
        assert time.monotonic() - started < 10
        runtimes_before = set(provider._runtimes)
        gate['release'].set()
        receipt = await s.settle(notebook, accepted['execution_id'])
        assert receipt['state'] == 'uncertain' and 'result' not in receipt
        assert receipt['error'] == 'Project environment could not be prepared: OSError'
        assert notebook not in supervisor.notebooks and set(provider._runtimes) == runtimes_before
        assert not any(name.startswith('.') or name == project for name in os.listdir(roots / 'application/kernel-envs')
                       if name != WORKSPACE_DEFAULT)
        failed = (await s.json('get', f'notebooks/{notebook}/session', 200)).json()
        assert failed['state'] == 'failed' and failed['detail'] == receipt['error']
        # Recovery: the next run creates the environment and applies.
        gate['fail'] = False
        prefix, _ = stdout(await s.run(notebook))
        assert prefix == str(roots / 'application/kernel-envs' / project)
        assert (await s.json('get', f'notebooks/{notebook}/session', 200)).json()['state'] == 'connected'

    await session(roots, body)
