"""Kernel cwd is the notebook's folder. The private runtime directory stays private."""
import asyncio
from pathlib import Path

from runtime.contracts import RuntimeErrorBase
from workspace.browser import WorkspaceError


def notebook_directory_resolver(store, browser):
    """Async `notebook_id -> Path` for RuntimeSupervisor. Raises when unverified.

    The startup gateway uses notebook id "default" and never calls this.
    Containerd does not receive the path: host mounts stay rejected.
    """

    async def resolve(notebook_id):
        def work():
            location = store.location(notebook_id)
            if not location or not location.get('path'):
                raise RuntimeErrorBase('Notebook has no verified workspace location; its kernel was not started')
            parent = str(Path(location['path']).parent)
            if parent == '.':
                parent = ''
            try:
                return Path(browser.directory_path(parent))
            except WorkspaceError as exc:
                raise RuntimeErrorBase(f'Notebook directory is not a verified workspace folder: {exc}') from None

        return await asyncio.to_thread(work)

    return resolve
