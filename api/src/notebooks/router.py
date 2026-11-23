"""Document APIs return standard notebooks; revisions live in metadata.europa."""
import asyncio
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

router = APIRouter(prefix='/notebooks')


class Revision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: StrictInt = Field(ge=1)


class Create(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(default='Untitled', min_length=1, max_length=256)


class Save(Revision):
    document: dict


class Rename(Revision):
    title: str = Field(min_length=1, max_length=256)


class Insert(Revision):
    cell_type: str = 'code'
    source: str = Field(default='', max_length=1_000_000)
    metadata: dict = Field(default_factory=dict)
    index: StrictInt | None = None


class Edit(Revision):
    source: str = Field(max_length=1_000_000)
    metadata: dict | None = None


class Move(Revision):
    index: StrictInt


class Type(Revision):
    cell_type: str


class Execute(Revision):
    kernel_id: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9-]{1,128}$')
    timeout: float = Field(default=30, gt=0, le=300)


def store(request): return request.app.state.notebook_store


@router.post('', status_code=201)
async def create(request: Request, body: Create):
    document = await asyncio.to_thread(store(request).create, body.title)
    notebook_id = document['metadata']['europa']['notebook_id']
    from application.store import ApplicationError
    try:
        await asyncio.to_thread(request.app.state.application_store.ensure_notebook_conversation, notebook_id)
    except ApplicationError as exc:
        if exc.status_code != 503: raise
        raise HTTPException(status_code=503, detail={
            'message': 'Notebook saved; conversation initialization failed',
            'notebook_id': notebook_id, 'recovery': f'/api/notebooks/{notebook_id}/conversation'}) from exc
    return document


@router.get('')
async def listing(request: Request):
    return await asyncio.to_thread(store(request).list)


@router.get('/recent')
async def recent(request: Request, limit: Annotated[int, Query(ge=1, le=20)] = 20):
    return {'items': await asyncio.to_thread(request.app.state.application_store.recent_notebooks, limit=limit)}


@router.get('/{notebook}')
async def opened(notebook: str, request: Request):
    return await asyncio.to_thread(store(request).open, notebook)


@router.post('/{notebook}/opened')
async def record_open(notebook: str, request: Request):
    return await asyncio.to_thread(request.app.state.application_store.record_notebook_open, notebook)


@router.put('/{notebook}')
async def save(notebook: str, request: Request, body: Save):
    return await asyncio.to_thread(store(request).save, notebook, body.revision, body.document)


@router.patch('/{notebook}')
async def rename(notebook: str, request: Request, body: Rename):
    return await asyncio.to_thread(store(request).rename, notebook, body.revision, body.title)


@router.delete('/{notebook}', status_code=204)
async def delete(notebook: str, request: Request, revision: Annotated[int, Query(ge=1)]):
    await asyncio.to_thread(store(request).delete, notebook, revision)
    return Response(status_code=204)


@router.post('/{notebook}/cells', status_code=201)
async def insert(notebook: str, request: Request, body: Insert):
    return await asyncio.to_thread(store(request).edit_cell, notebook, body.revision, 'insert',
        cell_type=body.cell_type, text=body.source, metadata=body.metadata, index=body.index)


@router.get('/{notebook}/cells/{cell}')
async def get_cell(notebook: str, cell: str, request: Request):
    document = await asyncio.to_thread(store(request).open, notebook)
    return {'revision': document['metadata']['europa']['revision'], 'cell': store(request).cell(document, cell)}


@router.patch('/{notebook}/cells/{cell}')
async def edit(notebook: str, cell: str, request: Request, body: Edit):
    return await asyncio.to_thread(store(request).edit_cell, notebook, body.revision, 'edit', cell,
                                   text=body.source, metadata=body.metadata)


@router.delete('/{notebook}/cells/{cell}')
async def delete_cell(notebook: str, cell: str, request: Request, revision: Annotated[int, Query(ge=1)]):
    return await asyncio.to_thread(store(request).edit_cell, notebook, revision, 'delete', cell)


@router.post('/{notebook}/cells/{cell}/move')
async def move(notebook: str, cell: str, request: Request, body: Move):
    return await asyncio.to_thread(store(request).edit_cell, notebook, body.revision, 'move', cell, index=body.index)


@router.post('/{notebook}/cells/{cell}/type')
async def change_type(notebook: str, cell: str, request: Request, body: Type):
    return await asyncio.to_thread(store(request).edit_cell, notebook, body.revision, 'type', cell, cell_type=body.cell_type)


@router.post('/{notebook}/cells/{cell}/clear')
async def clear(notebook: str, cell: str, request: Request, body: Revision):
    return await asyncio.to_thread(store(request).edit_cell, notebook, body.revision, 'clear', cell)


@router.post('/{notebook}/cells/{cell}/execute', status_code=202)
async def execute(notebook: str, cell: str, request: Request, body: Execute):
    return await request.app.state.notebook_service.submit(notebook, cell, body.revision,
                                                         kernel_id=body.kernel_id, timeout=body.timeout)


@router.get('/{notebook}/executions/{execution}')
async def get_execution(notebook: str, execution: str, request: Request):
    receipt = await asyncio.to_thread(store(request).execution, notebook, execution)
    # Runtime bindings, display mappings and protocol sessions are private.
    result = {key: receipt[key] for key in ('notebook_id', 'cell_id', 'execution_id', 'state', 'created_at')}
    result['source_hash'] = receipt['source_hash']
    if receipt.get('error'):
        result['error'] = receipt['error']  # Sanitized preparation failure; nothing was executed.
    if 'result' in receipt:
        result['result'] = {key: receipt['result'][key] for key in ('status', 'outputs', 'execution_count')}
    return result


@router.post('/{notebook}/executions/{execution}/interrupt', status_code=204)
async def interrupt_execution(notebook: str, execution: str, request: Request):
    await request.app.state.notebook_service.interrupt(notebook, execution)
    return Response(status_code=204)


@router.get('/{notebook}/session')
async def session(notebook: str, request: Request):
    await asyncio.to_thread(store(request).open, notebook)
    supervisor = request.app.state.supervisor
    identity = supervisor.notebooks.get(notebook)
    if identity is None:
        from notebooks.environment import session_detail
        # Environment preparation runs before any runtime exists; failure is a clear end state.
        return {'state': 'disconnected', 'ready': False, 'kernels': 0, **(session_detail(supervisor, notebook) or {})}
    status = await supervisor.inspect(identity)
    client = supervisor._clients.get(identity)
    return {'state': 'connected' if status.ready else 'unavailable', 'ready': status.ready,
            'kernels': len(client._owned) if client and status.ready else 0}


@router.get('/{notebook}/executions')
async def list_executions(notebook: str, request: Request,
                          offset: Annotated[int, Query(ge=0)] = 0,
                          limit: Annotated[int, Query(ge=1, le=100)] = 50):
    """Expose recovery identities, not private runtime or protocol metadata."""
    receipts = await asyncio.to_thread(store(request).executions, notebook)
    page = receipts[offset:offset + limit]
    items = [{key: receipt[key] for key in ('execution_id', 'cell_id', 'state', 'created_at')}
             for receipt in page]
    for item, receipt in zip(items, page):
        if 'result' in receipt:
            item['result'] = {'status': receipt['result']['status']}
    return {'items': items, 'next_offset': offset + limit if offset + limit < len(receipts) else None}
