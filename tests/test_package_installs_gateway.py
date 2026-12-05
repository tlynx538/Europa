"""Phase 4D-B/4b on the real local Gateway, offline (opt-in --run-local-gateway).

Hand-built wheels in a temporary --find-links directory (test-only EUROPA_PACKAGE_INDEX_ARGS):
`europa_test_pkg` (VALUE = 42) and a `idna==99.0` that shadows Europa's .venv distribution.
"""
import base64
import hashlib
import json
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path

import psutil
import pytest

from test_kernel_environments_gateway import Session, roots, session, stdout, venv_listing  # noqa: F401 - fixture

pytestmark = pytest.mark.integration


def build_wheel(directory, name, version, files):
    """A minimal valid pure-Python wheel; no build backend or network."""
    dist = f'{name}-{version}.dist-info'
    entries = {**files,
               f'{dist}/METADATA': f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n',
               f'{dist}/WHEEL': 'Wheel-Version: 1.0\nGenerator: europa-test\nRoot-Is-Purelib: true\nTag: py3-none-any\n'}
    record = []
    for path, text in entries.items():
        data = text.encode()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
        record.append(f'{path},sha256={digest},{len(data)}')
    record.append(f'{dist}/RECORD,,')
    wheel = directory / f'{name}-{version}-py3-none-any.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        for path, text in entries.items():
            archive.writestr(path, text)
        archive.writestr(f'{dist}/RECORD', '\n'.join(record) + '\n')
    return wheel


def base_pip_list():
    """Distributions visible to Europa's own interpreter (the .venv has no pip: use importlib.metadata)."""
    probe = subprocess.run([sys.executable, '-c', 'import importlib.metadata as m, json; '
                            'print(json.dumps(sorted((d.metadata["Name"].lower(), d.version) for d in m.distributions())))'],
                           capture_output=True, text=True, timeout=60, check=True)
    return [tuple(item) for item in json.loads(probe.stdout)]


def pip_processes():
    return [p for p in psutil.process_iter(['cmdline']) if '-m' in (p.info['cmdline'] or []) and 'pip' in (p.info['cmdline'] or [])
            and any('kernel-envs' in part for part in p.info['cmdline'] or [])]


async def install(s, notebook, specs, timeout=180):
    accepted = (await s.json('post', f'notebooks/{notebook}/packages', 202,
                             json={'operation_id': uuid.uuid4().hex, 'specs': specs})).json()
    import asyncio
    async with asyncio.timeout(timeout):
        while True:
            record = (await s.json('get', f"package-installs/{accepted['id']}", 200)).json()
            if record['state'] not in ('requested', 'running'):
                return record
            await asyncio.sleep(0.2)


async def test_local_wheel_installs_into_its_project_only_and_never_into_venv(roots, monkeypatch, tmp_path):
    wheels = tmp_path / 'wheels'; wheels.mkdir()
    build_wheel(wheels, 'europa_test_pkg', '1.0', {'europa_test_pkg/__init__.py': 'VALUE = 42\n'})
    # idna is in .venv but not loaded by the kernel stack (shadowing six breaks dateutil, hence the kernel).
    build_wheel(wheels, 'idna', '99.0', {'idna/__init__.py': "__version__ = '99.0'\nSHADOW = True\n"})
    monkeypatch.setenv('EUROPA_PACKAGE_INDEX_ARGS', f'--no-index --find-links {wheels}')
    before, base_before = venv_listing(), base_pip_list()
    assert ('idna', '3.20') in base_before and not any(n.replace('_', '-') == 'europa-test-pkg' for n, _ in base_before)
    envs = roots / 'application' / 'kernel-envs'

    async def body(s, provider):
        alpha, alpha_project = await s.project_notebook('Alpha', 'One.ipynb')
        beta, beta_project = await s.project_notebook('Beta', 'Two.ipynb')
        record = await install(s, alpha, ['europa_test_pkg'])
        assert record['state'] == 'succeeded' and record['exit_code'] == 0 and record['requested_by'] == 'user', record
        assert record['env_id'] == alpha_project and 'Successfully installed europa_test_pkg-1.0' in record['output_tail']
        # A fresh runtime for a notebook in that project imports it.
        assert stdout(await s.run(alpha, 'import europa_test_pkg\nprint(europa_test_pkg.VALUE)')) == ['42']
        assert stdout(await s.run(alpha, 'import europa_test_pkg\nprint(europa_test_pkg.__file__)'))[0].startswith(str(envs / alpha_project))
        # A notebook in a different project cannot.
        other = await s.run(beta, 'import europa_test_pkg')
        assert other['state'] == 'applied' and other['result']['status'] == 'error'
        assert other['result']['outputs'][0]['ename'] == 'ModuleNotFoundError'
        listed = (await s.json('get', f'notebooks/{alpha}/packages', 200)).json()
        assert any(p['name'].replace('_', '-') == 'europa-test-pkg' and (p['version'], p['source']) == ('1.0', 'environment')
                   for p in listed['installed'])
        assert any(p['name'].lower() == 'ipykernel' and p['source'] == 'base' for p in listed['installed'])
        assert not any(p['name'].replace('_', '-') == 'europa-test-pkg' for p in (await s.json('get', f'notebooks/{beta}/packages', 200)).json()['installed'])
        # Shadow/upgrade of a .venv distribution installs into the environment only.
        shadow = await install(s, alpha, ['idna==99.0'])
        assert shadow['state'] == 'succeeded', shadow
        await s.json('delete', 'runtime', 204, params={'notebook_id': alpha})
        await s.json('post', 'runtime/provision', 201, params={'notebook_id': alpha})
        assert 'outside environment' in shadow['output_tail']  # pip refused to uninstall the .venv copy.
        version, location = stdout(await s.run(alpha, 'import idna\nprint(idna.__version__)\nprint(idna.__file__)'))
        assert version == '99.0' and location.startswith(str(envs / alpha_project))
        version, location = stdout(await s.run(beta, 'import idna\nprint(idna.__version__)\nprint(idna.__file__)'))
        assert version == '3.20' and not location.startswith(str(envs))
        assert pip_processes() == []

    await session(roots, body)
    assert venv_listing() == before and base_pip_list() == base_before
    assert pip_processes() == []
