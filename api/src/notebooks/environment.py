"""Notebook-scoped view of project kernel environments (local provider only)."""
import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from notebooks.store import ID
from runtime.environments import WORKSPACE_DEFAULT, EnvironmentInUse

router = APIRouter(prefix='/notebooks')

PREPARING = 'Preparing the project environment…'
BASE_NOTICE = ("This notebook's kernel uses the shared base environment. "
               'Restart the runtime to use the project environment.')
MOVED_NOTICE = ("This notebook's kernel uses another project's environment. "
                'Restart the runtime to use this project environment.')


def project_for(store, notebook_id):
    """Catalog project of a notebook; standalone and non-catalog ids return None."""
    if not ID.fullmatch(notebook_id):
        return None
    location = store.location(notebook_id) if hasattr(store, 'location') else None
    return (location or {}).get('project_id')


def environment_resolver(app, environments):
    async def resolve(notebook_id):
        project = await asyncio.to_thread(project_for, app.state.notebook_store, notebook_id)
        env_id = environments.env_id(project)
        await environments.ensure(env_id)
        return env_id, environments.jupyter_path(env_id)
    return resolve


def _manager(request, notebook):
    environments = request.app.state.kernel_environments
    supervisor = request.app.state.supervisor
    identity = supervisor.notebooks.get(notebook)
    handle = supervisor.handles.get(identity)
    if handle is not None and handle.provider == 'external':
        raise HTTPException(501, 'Project environments are not supported for externally attached Gateways')
    if environments is None:
        if supervisor.default_provider == 'containerd':
            raise HTTPException(501, 'Project environments are not supported for containerd runtimes yet')
        raise HTTPException(501, "Project environments require Europa's local runtime provider")
    return environments, supervisor


async def _env_id(request, notebook, environments):
    store = request.app.state.notebook_store
    if ID.fullmatch(notebook):
        await asyncio.to_thread(store.open, notebook)  # Unknown notebooks are 404, not workspace-default.
    return environments.env_id(await asyncio.to_thread(project_for, store, notebook))


def session_detail(supervisor, notebook):
    """Environment preparation/failure text for the notebook status line, if any."""
    if any(pending == notebook for pending, _ in getattr(supervisor, 'environment_pending', {})):
        return {'state': 'preparing', 'detail': PREPARING}
    failure = getattr(supervisor, 'environment_failures', {}).get(notebook)
    if failure and notebook not in supervisor.notebooks:
        return {'state': 'failed', 'detail': failure}
    return None


@router.get('/{notebook}/environment')
async def environment(notebook: str, request: Request):
    environments, supervisor = _manager(request, notebook)
    env_id = await _env_id(request, notebook, environments)
    status = await asyncio.to_thread(environments.status, env_id)
    if any(pending == notebook and used in (None, env_id) for pending, used in supervisor.environment_pending):
        status = {**status, 'state': 'preparing'}
    failure = supervisor.environment_failures.get(notebook)
    if failure and status['state'] == 'missing':
        status = {**status, 'state': 'failed', 'error': failure}
    identity = supervisor.notebooks.get(notebook)
    runtime_env = supervisor.environments.get(identity) if identity else None
    result = {'env_id': env_id, 'scope': 'workspace' if env_id == WORKSPACE_DEFAULT else 'project',
              'python_version': status['python_version'], 'created': status['created'],
              'runtime_uses_env': identity is not None and runtime_env == env_id, 'state': status['state'],
              'runtime_active': identity is not None, 'runtime_env_id': runtime_env}
    if 'error' in status:
        result['error'] = status['error']
    if status['state'] == 'preparing':
        result['detail'] = PREPARING
    if identity is not None and runtime_env != env_id:
        result['notice'] = BASE_NOTICE if runtime_env is None else MOVED_NOTICE
    return result


@router.post('/{notebook}/environment/reset')
async def reset_environment(notebook: str, request: Request):
    """Owner-confirmed reset. Refuses while any live runtime or install uses the environment."""
    environments, supervisor = _manager(request, notebook)
    env_id = await _env_id(request, notebook, environments)
    try:
        removed = await environments.reset(env_id, supervisor.environment_users)
    except EnvironmentInUse as exc:
        return JSONResponse(status_code=409, content={'detail': {
            'message': str(exc), 'env_id': env_id, 'notebooks': exc.notebooks, 'installs': exc.installs}})
    return {'env_id': env_id, 'removed': removed, 'state': 'missing'}
