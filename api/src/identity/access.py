"""Per-profile stores. The first profile uses the process-global stores; later profiles
get their own notebook root, application database, workspace and agent runtime.

The supervisor, Gateway and LocalRuntimeProvider stay process-global; notebook ids are
unique, so a runtime resolves its owner with `ProfileBundles.for_notebook`.
"""
import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

from fastapi import Request

from application.store import ApplicationStore
from notebooks.service import NotebookService
from runtime.environments import KernelEnvironmentManager
from runtime.packages import PackageInstaller
from workspace.browser import WorkspaceBrowser
from workspace.mutation import WorkspaceMutation
from workspace.notebooks import WorkspaceNotebookStore


@dataclass
class ProfileBundle:
    profile_id: str
    workspace: WorkspaceBrowser
    notebooks: WorkspaceNotebookStore
    application: ApplicationStore
    mutation: WorkspaceMutation | None
    environments: KernelEnvironmentManager | None
    agent: Any = None
    service: NotebookService | None = None
    installer: PackageInstaller | None = None
    owned: bool = False  # Built for a later profile; closed by ProfileBundles.


def default_bundle(app, profile_id=''):
    state = app.state
    return ProfileBundle(profile_id=profile_id, workspace=state.workspace,
                         notebooks=getattr(state, 'notebook_store', None),
                         application=getattr(state, 'application_store', None),
                         mutation=getattr(state, 'workspace_mutation', None),
                         environments=getattr(state, 'kernel_environments', None),
                         agent=getattr(state, 'agent_runtime', None),
                         service=getattr(state, 'notebook_service', None),
                         installer=getattr(state, 'package_installer', None))


def bundle(request: Request) -> ProfileBundle:
    return getattr(request.state, 'bundle', None) or default_bundle(request.app)


def people_roots(application_root):
    """Later-profile paths: `{application_root}/people/{id}/{notebooks,workspace}`."""
    def roots(profile_id):
        root = Path(application_root) / 'people' / profile_id
        return root / 'notebooks', root, root / 'workspace'
    return roots


class ProfileBundles:
    def __init__(self, app, identity, start_agent):
        self.app, self.identity = app, identity
        self.start_agent = start_agent  # async (bundle) -> AgentRuntime | None
        self.bundles: dict[str, ProfileBundle] = {}
        self.lock = asyncio.Lock()

    def is_default(self, profile):
        return os.path.abspath(profile['application_root']) == os.path.abspath(self.app.state.application_root)

    async def get(self, profile):
        found = self.bundles.get(profile['id'])
        if found:
            return found
        if self.is_default(profile):
            # Recomputed per request: tests and lifespan may replace app.state objects.
            return default_bundle(self.app, profile['id'])
        async with self.lock:
            found = self.bundles.get(profile['id'])
            if found:
                return found
            built = await asyncio.to_thread(self._build, profile)
            try:
                if built.installer:
                    await asyncio.to_thread(built.installer.recover)
                built.agent = await self.start_agent(built)
            except BaseException:
                await self._close(built)
                raise
            self.bundles[profile['id']] = built
            return built

    def _build(self, profile):
        state = self.app.state
        notebook_root, application_root = Path(profile['notebook_root']), Path(profile['application_root'])
        workspace_root = Path(profile['workspace_root'])
        for path in (application_root, notebook_root, workspace_root):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        workspace = WorkspaceBrowser(workspace_root)
        notebooks = application = None
        try:
            workspace.protect(notebook_root)
            workspace.protect(application_root)
            notebooks = WorkspaceNotebookStore(notebook_root, workspace)
            application = ApplicationStore(application_root, notebooks)
            for private_fd in (notebooks.fd, application.boundary.fd):
                info = os.fstat(private_fd)
                workspace.private_identities.add((info.st_dev, info.st_ino))
            mutation = WorkspaceMutation(workspace, application)
            environments = installer = None
            if state.kernel_environments is not None:
                environments = KernelEnvironmentManager(application_root / 'kernel-envs')
                provider = getattr(state, 'local_provider', None)
                if provider is not None:
                    provider.profile_kernel_environments.add(environments.root)
                installer = PackageInstaller(application, environments)
            service = NotebookService(notebooks, state.supervisor)
        except BaseException:
            if application: application.close()
            if notebooks: notebooks.close()
            workspace.close()
            raise
        return ProfileBundle(profile['id'], workspace, notebooks, application, mutation, environments,
                             service=service, installer=installer, owned=True)

    def for_notebook(self, notebook_id):
        """Later-profile bundle that holds this notebook; None means the default stores."""
        for item in tuple(self.bundles.values()):
            if item.notebooks.contains(notebook_id):
                return item
        return None

    async def _close(self, item, grace=30):
        try:
            if item.agent:
                await item.agent.close()
            if item.installer:
                await item.installer.close()
            if item.service:
                await item.service.close(grace)
        finally:
            item.application.close()
            item.notebooks.close()
            item.workspace.close()

    async def close(self, grace=30):
        items, self.bundles = list(self.bundles.values()), {}
        for item in items:
            await self._close(item, grace)
