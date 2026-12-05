"""Supervised, journaled pip installs into project kernel environments (local provider only).

pip runs as `<env>/bin/python -m pip install ...` through `asyncio.create_subprocess_exec`
(argv only, never a shell) with a minimal explicit environment, one install at a time per
environment. Every install is journaled in the application database (schema v8) before
pip starts; a `running` row found at startup or left by shutdown becomes `uncertain` and is
never re-run automatically. Installs can break a project's kernel, never Europa's server:
pip only ever writes into the environment's own site-packages.
"""
import asyncio
import collections
import json
import os
import re
import shutil
import signal
import time
import uuid
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from runtime.environments import PYTHON, KernelEnvironmentError

MAX_SPECS = 10
MAX_SPEC_LENGTH = 200
TAIL_LINES = 200
LINE_LIMIT = 1000
INSTALL_TIMEOUT = 600.0
LIST_TIMEOUT = 60.0
STOP_GRACE = 5.0
# Name, optional extras, optional version specifiers; no spaces, URLs, paths, markers or options.
SPEC = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?([<>=!~][A-Za-z0-9.*+!<>=~,_-]*)?$')
STATES = ('requested', 'running', 'succeeded', 'failed', 'uncertain')
REQUESTERS = ('user', 'coding_agent', 'coordinator')
UNCERTAIN_NOTICE = 'Outcome unknown — check installed packages, then retry'
PYPI_WARNING = 'Packages are downloaded from PyPI and run with your local permissions.'
INDEX_ENV = 'EUROPA_PACKAGE_INDEX_ARGS'

PACKAGE_SCHEMA = [
    f"""CREATE TABLE IF NOT EXISTS package_installs (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, env_id TEXT NOT NULL,
        operation_id TEXT NOT NULL UNIQUE, specs TEXT NOT NULL CHECK(json_valid(specs)),
        state TEXT NOT NULL CHECK(state IN ({','.join(repr(s) for s in STATES)})),
        exit_code INTEGER, output_tail TEXT NOT NULL DEFAULT '', error TEXT,
        requested_by TEXT NOT NULL CHECK(requested_by IN ({','.join(repr(r) for r in REQUESTERS)})),
        created_at REAL NOT NULL, started_at REAL, finished_at REAL)""",
    'CREATE INDEX IF NOT EXISTS package_installs_env ON package_installs(env_id, seq)',
]


class PackageError(Exception):
    def __init__(self, message, status_code=422):
        super().__init__(message)
        self.status_code = status_code


def validate_specs(specs) -> list[str]:
    """Strict PEP 508 requirement names with optional extras and version specifiers."""
    if not isinstance(specs, (list, tuple)) or not 1 <= len(specs) <= MAX_SPECS:
        raise PackageError(f'Provide 1 to {MAX_SPECS} package specifications')
    result, names = [], set()
    for spec in specs:
        if not isinstance(spec, str) or not spec or len(spec) > MAX_SPEC_LENGTH:
            raise PackageError(f'Each package specification must be 1 to {MAX_SPEC_LENGTH} characters')
        if not SPEC.fullmatch(spec):
            raise PackageError(f'Not a plain package requirement: {spec[:80]!r} '
                               '(name, optional [extras] and version specifiers only; no URLs, paths, markers or options)')
        try:
            requirement = Requirement(spec)
        except InvalidRequirement as exc:
            raise PackageError(f'Invalid package requirement {spec[:80]!r}: {str(exc)[:200]}') from None
        if requirement.url or requirement.marker:
            raise PackageError(f'URL and marker requirements are not allowed: {spec[:80]!r}')
        name = canonicalize_name(requirement.name)
        if name in names:
            raise PackageError(f'Duplicate package {requirement.name!r}')
        names.add(name)
        result.append(str(requirement))
    return result


def index_arguments(value=None):
    """Test-only offline index: exactly `--no-index --find-links <absolute dir>`; default PyPI."""
    value = os.environ.get(INDEX_ENV) if value is None else value
    if not value:
        return []
    parts = value.split()
    if (len(parts) != 3 or parts[:2] != ['--no-index', '--find-links'] or not os.path.isabs(parts[2])
            or not os.path.isdir(parts[2])):
        raise PackageError(f'{INDEX_ENV} must be exactly "--no-index --find-links <absolute directory>"', 503)
    return parts


def public(row):
    if row is None:
        return None
    record = {key: row[key] for key in ('id', 'env_id', 'operation_id', 'state', 'exit_code', 'output_tail',
                                        'error', 'requested_by', 'created_at', 'started_at', 'finished_at')}
    record['specs'] = json.loads(row['specs'])
    if record['state'] == 'uncertain':
        record['notice'] = UNCERTAIN_NOTICE
    return record


class PackageInstaller:
    """One journaled install per environment; never re-runs an install automatically."""

    def __init__(self, app_store, environments, *, timeout=INSTALL_TIMEOUT, index=None):
        self.app, self.environments = app_store, environments
        self.timeout = timeout
        self.index = index_arguments(index)
        self._lock = asyncio.Lock()
        self.active: dict[str, str] = {}  # env_id -> install id (requested or running)
        self.tasks: dict[str, asyncio.Task] = {}
        self.processes: dict[str, asyncio.subprocess.Process] = {}
        self.closed = False
        environments.running_installs = self.running

    # ---------------------------------------------------------------- journal
    def _db(self):
        return self.app.bookkeeping()

    def recover(self):
        """Startup: never re-run. `running` → uncertain; `requested` provably never started pip."""
        now = time.time()
        with self._db() as db:
            db.execute("UPDATE package_installs SET state='uncertain', finished_at=?, "
                       "error='Server restarted while pip was running; not re-run' WHERE state='running'", (now,))
            db.execute("UPDATE package_installs SET state='failed', finished_at=?, "
                       "error='Server restarted before pip started; nothing was installed' WHERE state='requested'", (now,))

    def get(self, install_id):
        with self._db() as db:
            return public(db.execute('SELECT * FROM package_installs WHERE id=?', (install_id,)).fetchone())

    def by_operation(self, operation_id):
        with self._db() as db:
            return public(db.execute('SELECT * FROM package_installs WHERE operation_id=?', (operation_id,)).fetchone())

    def history(self, env_id, limit=20):
        with self._db() as db:
            rows = db.execute('SELECT * FROM package_installs WHERE env_id=? ORDER BY seq DESC LIMIT ?',
                              (env_id, limit)).fetchall()
        return [public(r) for r in rows]

    def running(self, env_id):
        install = self.active.get(env_id)
        record = self.get(install) if install else None
        return [{'id': record['id'], 'state': record['state'], 'specs': record['specs']}] if record else []

    def _update(self, install_id, **fields):
        names = ', '.join(f'{key}=?' for key in fields)
        with self._db() as db:
            db.execute(f'UPDATE package_installs SET {names} WHERE id=?', (*fields.values(), install_id))

    # ---------------------------------------------------------------- submission
    async def submit(self, env_id, operation_id, specs, requested_by):
        if requested_by not in REQUESTERS:
            raise PackageError('Unknown requester')
        specs = validate_specs(specs)
        async with self._lock:
            existing = await asyncio.to_thread(self.by_operation, operation_id)
            if existing is not None:
                if (existing['env_id'], existing['specs'], existing['requested_by']) != (env_id, specs, requested_by):
                    raise PackageError('Operation ID reused with different input', 409)
                return existing
            if self.closed:
                raise PackageError('Package installer is closing', 503)
            if env_id in self.active:
                raise PackageError('An install is already running for this environment; wait for it to finish', 409)
            install_id = uuid.uuid4().hex
            now = time.time()

            def insert():
                with self._db() as db:
                    db.execute('INSERT INTO package_installs (id, env_id, operation_id, specs, state, requested_by, created_at) '
                               "VALUES (?, ?, ?, ?, 'requested', ?, ?)",
                               (install_id, env_id, operation_id, json.dumps(specs), requested_by, now))
            await asyncio.to_thread(insert)
            self.active[env_id] = install_id
            task = asyncio.create_task(self._install(install_id, env_id, specs))
            self.tasks[install_id] = task
            task.add_done_callback(lambda done: self._finished(install_id, env_id, done))
        return await asyncio.to_thread(self.get, install_id)

    def _finished(self, install_id, env_id, task):
        self.tasks.pop(install_id, None)
        if self.active.get(env_id) == install_id:
            del self.active[env_id]
        if not task.cancelled():
            task.exception()

    async def wait(self, install_id):
        """Wait for a submitted install to settle, without cancelling it on caller cancellation."""
        task = self.tasks.get(install_id)
        if task is not None:
            await asyncio.wait({task})
        return await asyncio.to_thread(self.get, install_id)

    # ---------------------------------------------------------------- pip
    async def _install(self, install_id, env_id, specs):
        tail = collections.deque(maxlen=TAIL_LINES)
        started = False
        scratch = None
        try:
            try:
                env = await self.environments.ensure(env_id)
            except KernelEnvironmentError as exc:
                await asyncio.to_thread(self._update, install_id, state='failed', error=str(exc), finished_at=time.time())
                return
            scratch = self.environments.root / f'.{env_id}.pip-{install_id}'
            os.mkdir(scratch, 0o700)
            (scratch / 'home').mkdir(mode=0o700)
            (scratch / 'tmp').mkdir(mode=0o700)
            # Durable intent before the side effect: a crash from here on is `uncertain`.
            await asyncio.to_thread(self._update, install_id, state='running', started_at=time.time())
            started = True
            argv = [str(env / 'bin/python'), '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input',
                    *self.index, *specs]
            process = await asyncio.create_subprocess_exec(
                *argv, cwd=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, start_new_session=True, env=self._environment(env, scratch))
            self.processes[install_id] = process
            try:
                async with asyncio.timeout(self.timeout):
                    async for line in process.stdout:
                        tail.append(line.decode(errors='replace').rstrip('\n')[:LINE_LIMIT])
                    code = await process.wait()
            except TimeoutError:
                await self._kill(process)
                await asyncio.to_thread(self._update, install_id, state='uncertain', output_tail='\n'.join(tail),
                                        error=f'pip did not finish within {int(self.timeout)}s and was stopped',
                                        finished_at=time.time())
                return
            await asyncio.to_thread(self._update, install_id, state='succeeded' if code == 0 else 'failed',
                                    exit_code=code, output_tail='\n'.join(tail), finished_at=time.time(),
                                    error=None if code == 0 else f'pip exited with {code}')
        except BaseException as exc:
            process = self.processes.get(install_id)
            if process is not None:
                await self._kill(process)
            state = 'uncertain' if started else 'failed'
            reason = ('Server shut down while pip was running; not re-run' if isinstance(exc, asyncio.CancelledError)
                      else f'Install failed ({type(exc).__name__})')
            await asyncio.shield(asyncio.to_thread(self._update, install_id, state=state, output_tail='\n'.join(tail),
                                                   error=reason, finished_at=time.time()))
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            self.processes.pop(install_id, None)
            if scratch is not None:
                await asyncio.shield(asyncio.to_thread(shutil.rmtree, scratch, True))

    @staticmethod
    def _environment(env: Path, scratch: Path):
        """Explicit minimal environment: no host PIP_*, PYTHON* or proxy inheritance."""
        return {'PATH': f'{env}/bin:/usr/bin:/bin', 'HOME': str(scratch / 'home'), 'TMPDIR': str(scratch / 'tmp'),
                'VIRTUAL_ENV': str(env), 'PYTHONNOUSERSITE': '1', 'PIP_CONFIG_FILE': os.devnull,
                'PIP_NO_CACHE_DIR': '1', 'LANG': 'C.UTF-8'}

    @staticmethod
    async def _kill(process):
        if process.returncode is not None:
            return
        for sig, grace in ((signal.SIGTERM, STOP_GRACE), (signal.SIGKILL, STOP_GRACE)):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                break
            try:
                await asyncio.wait_for(asyncio.shield(process.wait()), grace)
                break
            except TimeoutError:
                continue
        # Reap any group member that outlived pip itself.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    # ---------------------------------------------------------------- listing
    async def installed(self, env_id):
        """`pip list` of the environment, bounded; `source` distinguishes env installs from base."""
        env = self.environments.path(env_id)
        if not os.path.lexists(env):
            return []
        await asyncio.to_thread(self.environments.verify, env_id)
        site = env / 'lib' / PYTHON / 'site-packages'
        listed = await self._pip_list(env, [])
        local = {canonicalize_name(p['name']) for p in await self._pip_list(env, ['--path', str(site)])}
        return [{'name': p['name'], 'version': p['version'],
                 'source': 'environment' if canonicalize_name(p['name']) in local else 'base'}
                for p in listed[:1000]]

    async def _pip_list(self, env, extra):
        scratch = self.environments.root / f'.list-{uuid.uuid4().hex}'
        os.mkdir(scratch, 0o700)
        try:
            process = await asyncio.create_subprocess_exec(
                str(env / 'bin/python'), '-m', 'pip', 'list', '--format=json', '--disable-pip-version-check',
                '--no-input', *extra, cwd=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, start_new_session=True, env=self._environment(env, scratch))
            try:
                async with asyncio.timeout(LIST_TIMEOUT):
                    output = await process.stdout.read(4_000_000)
                    await process.wait()
            except BaseException:
                await self._kill(process)
                raise
            if process.returncode != 0:
                raise PackageError('pip list failed', 503)
            try:
                packages = json.loads(output)
            except ValueError:
                raise PackageError('pip list output was not readable', 503) from None
            return [p for p in packages if isinstance(p, dict) and isinstance(p.get('name'), str)]
        finally:
            await asyncio.to_thread(shutil.rmtree, scratch, True)

    # ---------------------------------------------------------------- shutdown
    async def close(self):
        """Terminate running pip (process group) and mark the rows uncertain; no orphaned pip."""
        self.closed = True
        tasks = tuple(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
