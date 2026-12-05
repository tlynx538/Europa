"""Private per-project kernel environments for the trusted local provider.

Each project gets `<APPLICATION_ROOT>/kernel-envs/<project_id>/`; standalone and
non-catalog notebooks share `workspace-default`. An environment is a standard
`python -m venv` (bundled ensurepip, offline) whose `europa-base.pth` appends
Europa's own site-packages, so environment installs shadow base packages for
that kernel only and pip never writes into Europa's interpreter environment.
Kernels still start through Gateway: the environment only contributes a
kernelspec selected via `JUPYTER_PATH`.
"""
import asyncio
import json
import os
import re
import shutil
import signal
import stat
import sys
import sysconfig
import uuid
from pathlib import Path

from runtime.contracts import RuntimeErrorBase

WORKSPACE_DEFAULT = 'workspace-default'
ENV_ID = re.compile(r'^(?:[0-9a-f]{32}|workspace-default)$')
PYTHON = f'python{sys.version_info.major}.{sys.version_info.minor}'
CREATE_TIMEOUT = 180
# venv creates only these symlinks; everything else in an environment must be real.
ALLOWED_LINKS = {'bin/python', 'bin/python3', f'bin/{PYTHON}', 'lib64'}


class KernelEnvironmentError(RuntimeErrorBase):
    """The project environment is missing, unsafe or could not be prepared."""


def base_interpreter() -> Path:
    return Path(os.path.realpath(getattr(sys, '_base_executable', sys.executable)))


def base_site_packages() -> str:
    return sysconfig.get_paths()['purelib']


def kernelspec(env: Path) -> dict:
    """`argv[0]` stays absolute and unresolved: `bin/python` is a venv symlink."""
    return {'argv': [str(env / 'bin/python'), '-m', 'ipykernel_launcher', '-f', '{connection_file}'],
            'display_name': 'Python 3', 'language': 'python', 'metadata': {'debugger': True},
            'env': {'VIRTUAL_ENV': str(env), 'PATH': f'{env}/bin:/usr/bin:/bin'}}


def _private_directory(path: Path, what: str):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise KernelEnvironmentError(f'{what} is missing') from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise KernelEnvironmentError(f'{what} must be a real directory')
    if info.st_uid != os.geteuid():
        raise KernelEnvironmentError(f'{what} is not owned by the Europa user')
    if info.st_mode & 0o077:
        raise KernelEnvironmentError(f'{what} must be private (0700)')


def verify_environment(env: Path) -> dict:
    """Check one environment on every use; never follows symlinks.

    Allowed symlinks are exactly the venv-created interpreter links and `lib64 -> lib`;
    `bin/python` must resolve to Europa's base interpreter.
    """
    _private_directory(env.parent, 'Kernel environment root')
    _private_directory(env, 'Kernel environment')
    for top, directories, files in os.walk(env, followlinks=False):
        for name in directories + files:
            path = Path(top) / name
            relative = path.relative_to(env).as_posix()
            if not path.is_symlink():
                continue
            if relative not in ALLOWED_LINKS:
                raise KernelEnvironmentError(f'Kernel environment contains an unexpected symlink: {relative}')
            if relative == 'lib64':
                if os.readlink(path) != 'lib':
                    raise KernelEnvironmentError('Kernel environment lib64 must point to lib')
            elif Path(os.path.realpath(path)) != base_interpreter():
                raise KernelEnvironmentError(f"Kernel environment {relative} is not Europa's base interpreter")
    python = env / 'bin/python'
    if not python.is_symlink() and not python.is_file():
        raise KernelEnvironmentError('Kernel environment interpreter is missing')
    if Path(os.path.realpath(python)) != base_interpreter():
        raise KernelEnvironmentError("Kernel environment interpreter is not Europa's base interpreter")
    site = env / 'lib' / PYTHON / 'site-packages'
    try:
        pth = (site / 'europa-base.pth').read_text()
        spec = json.loads((env / 'share/jupyter/kernels/python3/kernel.json').read_text())
        config = (env / 'pyvenv.cfg').read_text()
    except (OSError, ValueError) as exc:
        raise KernelEnvironmentError(f'Kernel environment is incomplete: {type(exc).__name__}') from None
    if pth != base_site_packages() + '\n':
        raise KernelEnvironmentError('Kernel environment base path is not the Europa site-packages path')
    if spec != kernelspec(env):
        raise KernelEnvironmentError('Kernel environment kernelspec is not the Europa kernelspec')
    version = next((line.split('=', 1)[1].strip() for line in config.splitlines()
                    if line.split('=', 1)[0].strip() == 'version'), None)
    return {'python_version': version}


class KernelEnvironmentManager:
    """Create, verify and reset private environments; one asyncio lock per environment."""

    def __init__(self, root: Path):
        self.root = Path(os.path.abspath(root))
        self._locks: dict[str, asyncio.Lock] = {}
        self.preparing: set[str] = set()
        self.failures: dict[str, str] = {}
        # Phase 4D-B plugs the package installer in here: env_id -> running install records.
        self.running_installs = lambda env_id: []

    @staticmethod
    def env_id(project_id: str | None) -> str:
        env_id = project_id or WORKSPACE_DEFAULT
        if not ENV_ID.fullmatch(env_id):
            raise KernelEnvironmentError('Invalid kernel environment identity')
        return env_id

    def path(self, env_id: str) -> Path:
        return self.root / self.env_id(env_id)

    def jupyter_path(self, env_id: str) -> str:
        return str(self.path(env_id) / 'share/jupyter')

    def verify(self, env_id: str) -> dict:
        return verify_environment(self.path(env_id))

    def _lock(self, env_id):
        return self._locks.setdefault(env_id, asyncio.Lock())

    def _ensure_root(self):
        parent = self.root.parent
        if not parent.is_dir() or parent.is_symlink():
            raise KernelEnvironmentError('Application storage is unavailable')
        try:
            os.mkdir(self.root, 0o700)
        except FileExistsError:
            pass
        _private_directory(self.root, 'Kernel environment root')

    def status(self, env_id: str) -> dict:
        """Observation only: never creates or repairs an environment."""
        env = self.path(env_id)
        if env_id in self.preparing:
            return {'state': 'preparing', 'created': False, 'python_version': None}
        if not os.path.lexists(env):
            failure = self.failures.get(env_id)
            return {'state': 'failed' if failure else 'missing', 'created': False,
                    'python_version': None, **({'error': failure} if failure else {})}
        try:
            info = verify_environment(env)
        except KernelEnvironmentError as exc:
            return {'state': 'invalid', 'created': True, 'python_version': None, 'error': str(exc)}
        return {'state': 'ready', 'created': True, **info}

    async def ensure(self, env_id: str) -> Path:
        """Return a verified environment, creating it on first use."""
        env = self.path(env_id)
        async with self._lock(env_id):
            await asyncio.to_thread(self._ensure_root)
            if os.path.lexists(env):
                await asyncio.to_thread(verify_environment, env)
                self.failures.pop(env_id, None)
                return env
            self.preparing.add(env_id)
            try:
                await asyncio.to_thread(self._discard_stale, env_id)
                await self._create(env_id, env)
                await asyncio.to_thread(verify_environment, env)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                message = str(exc) if isinstance(exc, KernelEnvironmentError) else type(exc).__name__
                self.failures[env_id] = f'Project environment could not be prepared: {message}'
                raise KernelEnvironmentError(self.failures[env_id]) from exc
            finally:
                self.preparing.discard(env_id)
            self.failures.pop(env_id, None)
            return env

    def _discard_stale(self, env_id):
        """Remove this environment's leftover build/reset directories from an interrupted run."""
        for name in os.listdir(self.root):
            if name.startswith((f'.{env_id}.tmp-', f'.{env_id}.reset-')):
                path = self.root / name
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)

    async def _create(self, env_id, env):
        # Build in a private sibling and rename into place; a partial build is never used.
        temporary = self.root / f'.{env_id}.tmp-{uuid.uuid4().hex}'
        os.mkdir(temporary, 0o700)
        try:
            await self._venv(temporary)
            await asyncio.to_thread(self._finish, temporary, env)
            os.rename(temporary, env)  # Fails rather than replacing an existing environment.
        except BaseException:
            await asyncio.to_thread(shutil.rmtree, temporary, True)
            raise

    async def _venv(self, temporary):
        process = await asyncio.create_subprocess_exec(
            sys.executable, '-m', 'venv', str(temporary),
            cwd=self.root, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True,
            env={'PATH': '/usr/bin:/bin', 'HOME': str(temporary), 'PYTHONNOUSERSITE': '1',
                 'PIP_NO_INPUT': '1', 'PIP_DISABLE_PIP_VERSION_CHECK': '1'})
        try:
            async with asyncio.timeout(CREATE_TIMEOUT):
                output, _ = await process.communicate()
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            raise
        if process.returncode != 0:
            tail = output.decode(errors='replace').strip().splitlines()[-1:] or ['no output']
            raise KernelEnvironmentError(f'python -m venv exited with {process.returncode}: {tail[0][:300]}')

    @staticmethod
    def _finish(temporary: Path, env: Path):
        site = temporary / 'lib' / PYTHON / 'site-packages'
        if not site.is_dir() or site.is_symlink():
            raise KernelEnvironmentError('venv did not create the expected site-packages directory')
        (site / 'europa-base.pth').write_text(base_site_packages() + '\n')
        # Scripts and activators embed the build path; point them at the final location.
        for script in (temporary / 'bin').iterdir():
            if script.is_symlink() or not script.is_file():
                continue
            text = script.read_bytes()
            if str(temporary).encode() in text:
                script.write_bytes(text.replace(str(temporary).encode(), str(env).encode()))
        kernels = temporary / 'share/jupyter/kernels/python3'
        kernels.mkdir(parents=True)
        (kernels / 'kernel.json').write_text(json.dumps(kernelspec(env), indent=1) + '\n')

    async def reset(self, env_id: str, users=lambda env_id: ()):
        """Delete one environment; refuse while a runtime or install uses it.

        `users(env_id)` is evaluated under the environment lock, after any creation
        that a pending provision is waiting for has finished.
        """
        env = self.path(env_id)
        async with self._lock(env_id):
            notebooks, installs = sorted(users(env_id)), list(self.running_installs(env_id))
            if notebooks or installs:
                raise EnvironmentInUse(env_id, notebooks, installs)
            if not os.path.lexists(env):
                self.failures.pop(env_id, None)
                return False
            await asyncio.to_thread(_private_directory, self.root, 'Kernel environment root')
            await asyncio.to_thread(_private_directory, env, 'Kernel environment')
            trash = self.root / f'.{env_id}.reset-{uuid.uuid4().hex}'
            os.rename(env, trash)
            await asyncio.to_thread(shutil.rmtree, trash)
            self.failures.pop(env_id, None)
            return True


class EnvironmentInUse(KernelEnvironmentError):
    def __init__(self, env_id, notebooks, installs):
        self.env_id, self.notebooks, self.installs = env_id, list(notebooks), list(installs)
        super().__init__('Kernel environment is in use; stop the listed runtimes (runtime DELETE), '
                         'not restart them, and wait for running installs before resetting')
