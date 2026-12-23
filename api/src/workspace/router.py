"""Root-confined workspace browsing and journaled mutations."""
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from identity.access import bundle
from workspace.browser import WorkspaceBrowser
from workspace.mutation import WorkspaceMutation

router = APIRouter()


class CreateBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: str = Field(min_length=1, max_length=128)
    path: str = Field(min_length=1, max_length=4096)


class SaveBody(CreateBody):
    revision: str = Field(min_length=64, max_length=64)
    content: str = Field(max_length=1024 * 1024)


def bind_notebook(notebooks, workspace, application, path, operation_id, create=False):
    """Associate a workspace .ipynb with its notebook id and record it in the application catalog."""
    notebook = notebooks.associate(path, operation_id, create=create)
    location = notebooks.location(notebook)
    if location.get('project_id'):
        project = workspace.project(location['project_path'])
        if project['id'] != location['project_id']:
            from workspace.browser import WorkspaceError
            raise WorkspaceError(409, 'Project binding changed')
    application.bind_physical_notebook(notebook, location)
    return {'notebook_id': notebook, **location}


def open_notebook(request, body, create):
    own = bundle(request)
    return bind_notebook(own.notebooks, own.workspace, own.application, body.path, body.operation_id, create)


@router.post('/workspace/notebooks/open')
async def associate_notebook(request: Request, body: CreateBody):
    return await run_in_threadpool(open_notebook, request, body, False)


@router.post('/workspace/notebooks', status_code=201)
async def create_notebook(request: Request, body: CreateBody):
    return await run_in_threadpool(open_notebook, request, body, True)


UPLOAD_LIMIT = 512 * 1024 * 1024


@router.put('/workspace/notebooks/{notebook}/files/{name}', status_code=201)
async def upload_notebook_file(request: Request, notebook: str, name: str):
    """Put a file (such as a dataset) next to a notebook. The body is the raw file."""
    from workspace.browser import WorkspaceError
    declared = request.headers.get('content-length')
    if declared is not None and (not declared.isdigit() or int(declared) > UPLOAD_LIMIT):
        raise WorkspaceError(413, 'File is larger than 512 MiB')
    own = bundle(request)
    location = await run_in_threadpool(own.notebooks.location, notebook)
    if not location or not location.get('path'):
        raise WorkspaceError(404, 'Notebook has no workspace folder')
    directory = location['path'].rpartition('/')[0]
    body, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > UPLOAD_LIMIT:
            raise WorkspaceError(413, 'File is larger than 512 MiB')
        body.append(chunk)
    return await run_in_threadpool(own.workspace.create_file, directory, name, body)


@router.get('/workspace/notebooks/{notebook}/location')
async def notebook_location(request: Request, notebook: str):
    return await run_in_threadpool(bundle(request).notebooks.location, notebook)


def mutation(request: Request) -> WorkspaceMutation:
    value = bundle(request).mutation
    if value is None:
        from workspace.browser import WorkspaceError
        raise WorkspaceError(503, 'Workspace write journal unavailable')
    return value


@router.get('/workspace')
async def list_workspace(request: Request, path: str = '', cursor: str | None = None,
                         limit: int = Query(100, ge=1, le=100)):
    browser: WorkspaceBrowser = bundle(request).workspace
    return await run_in_threadpool(browser.list, path, cursor, limit)


@router.get('/workspace/text')
async def read_workspace_text(request: Request, path: str):
    browser: WorkspaceBrowser = bundle(request).workspace
    return await run_in_threadpool(browser.read_text, path)


@router.get('/workspace/project')
async def inspect_workspace_project(request: Request, path: str):
    browser: WorkspaceBrowser = bundle(request).workspace
    return await run_in_threadpool(browser.project, path)


@router.post('/workspace/projects', status_code=201)
async def create_workspace_project(request: Request, body: CreateBody):
    return await run_in_threadpool(mutation(request).create_project, body.model_dump())


@router.post('/workspace/folders', status_code=201)
async def create_folder(request: Request, body: CreateBody):
    return await run_in_threadpool(mutation(request).create, 'folder', body.model_dump())


@router.post('/workspace/files', status_code=201)
async def create_file(request: Request, body: CreateBody):
    return await run_in_threadpool(mutation(request).create, 'file', body.model_dump())


@router.post('/workspace/text/save')
async def save_text(request: Request, body: SaveBody):
    return await run_in_threadpool(mutation(request).save, body.model_dump())
