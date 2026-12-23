import asyncio
import os
import sys
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from internal.middleware import debug_middleware
from internal.router import router
from internal.health import router as health_router
from notebooks.router import router as notebook_router
from notebooks.store import NotebookStore, NotebookError
from notebooks.service import NotebookService
from application.store import ApplicationStore
from application.router import router as application_router
from kernel.gateway_client import GatewayError
from runtime.contracts import GatewayEndpoint, RuntimeErrorBase
from runtime.containerd import ContainerdConfig, ContainerdRuntimeProvider
from runtime.containerd_backend import SDKBridgeBackend
from runtime.local import LocalRuntimeProvider
from runtime.environments import KernelEnvironmentManager
from notebooks.environment import environment_resolver, installs_router, router as environment_router
from runtime.packages import PackageInstaller
from runtime.supervisor import RuntimeSupervisor
from runtime.admission_config import configured_admission
from runtime.registry import RuntimeRegistry
from runtime.prewarming import PrewarmingRuntimeSupervisor
from runtime.lifecycle import IdlePolicy
from workspace.browser import WorkspaceBrowser, WorkspaceError
from workspace.router import router as workspace_router
from workspace.mutation import WorkspaceMutation
from workspace.notebooks import WorkspaceNotebookStore
from workspace.dashboard import DashboardObservation, router as dashboard_router
from agents.router import router as agent_router
from agents import settings as assistant
from identity.access import ProfileBundles, default_bundle
from identity.router import COOKIE, router as identity_router
from identity.store import IdentityStore

PUBLIC_API = {'/api/auth/status', '/api/auth/signup', '/api/auth/login', '/api/auth/logout'}


def create_app(*, gateway_url: str | None = None, gateway_token: str | None = None,
               runtime_provider=None, workspace_root: Path | None = None, agent_provider=None, agent_options=None,
               require_identity: bool | None = None):
    require_identity = (require_identity if require_identity is not None
                        else os.environ.get('EUROPA_REQUIRE_IDENTITY', '1') != '0')
    @asynccontextmanager
    async def lifespan(app):
        url = gateway_url or os.environ.get("EUROPA_GATEWAY_URL")
        token = gateway_token or os.environ.get("EUROPA_GATEWAY_TOKEN", "")
        selection = "local" if url else os.environ.get("EUROPA_RUNTIME_PROVIDER", "local")
        resources = None
        admission = guard = None
        registry = None
        notebook_store = notebook_service = application_store = identity = None
        if runtime_provider is not None:
            provider = runtime_provider
            selection = "local"
        elif selection == "local":
            provider = LocalRuntimeProvider()
        elif selection == "containerd":
            if os.environ.get("EUROPA_CONTAINERD_ALLOW_NETWORK") != "1":
                raise RuntimeErrorBase("Containerd networking requires explicit operator opt-in")
            backend = SDKBridgeBackend(Path(os.environ["EUROPA_CONTAINERD_BRIDGE"]),
                socket=os.environ.get("EUROPA_CONTAINERD_SOCKET", "/run/containerd/containerd.sock"),
                cni_config=os.environ["EUROPA_CONTAINERD_CNI_CONFIG"],
                cni_bin=os.environ.get("EUROPA_CONTAINERD_CNI_BIN", "/opt/cni/bin"))
            provider = ContainerdRuntimeProvider(backend, ContainerdConfig(
                os.environ["EUROPA_CONTAINERD_IMAGE"], os.environ.get("EUROPA_CONTAINERD_HANDLER", "runc")))
            admission, guard = configured_admission(backend.socket)
        else:
            raise RuntimeErrorBase("Unknown runtime provider selection")
        supervisor = RuntimeSupervisor({selection: provider}, default_provider=selection,
                                       default_resources=resources, admission=admission)
        app.state.supervisor = supervisor
        try:
            notebook_root = Path(os.environ.get('EUROPA_NOTEBOOK_ROOT',
                str(Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))) / 'europa/notebooks')))
            application_root = Path(os.environ.get('EUROPA_APPLICATION_ROOT', str(notebook_root / 'application')))
            app.state.notebook_root = notebook_root.expanduser().absolute()
            app.state.application_root = application_root.expanduser().absolute()
            app.state.workspace.protect(notebook_root)
            app.state.workspace.protect(application_root)
            registry_path = Path(os.environ.get('EUROPA_RUNTIME_REGISTRY',
                str(Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'europa/runtime.sqlite3')))
            for suffix in ('', '-wal', '-shm', '-journal'):
                app.state.workspace.protect(str(registry_path) + suffix)
            notebook_store = WorkspaceNotebookStore(notebook_root, app.state.workspace)
            app.state.notebook_store = notebook_store
            from runtime.directory import notebook_directory_resolver
            default_directory = notebook_directory_resolver(notebook_store, app.state.workspace)

            async def directory_resolver(notebook_id):
                owner = await asyncio.to_thread(app.state.profiles.for_notebook, notebook_id) if app.state.profiles else None
                if owner is None:
                    return await default_directory(notebook_id)
                return await notebook_directory_resolver(owner.notebooks, owner.workspace)(notebook_id)
            supervisor.directory_resolver = directory_resolver
            application_store = ApplicationStore(os.environ.get('EUROPA_APPLICATION_ROOT',
                str(notebook_root / 'application')), notebook_store)
            app.state.application_store = application_store
            for private_fd in (notebook_store.fd, application_store.boundary.fd):
                info = os.fstat(private_fd)
                app.state.workspace.private_identities.add((info.st_dev, info.st_ino))
            app.state.workspace_mutation = WorkspaceMutation(app.state.workspace, application_store)
            if isinstance(provider, LocalRuntimeProvider) and not guard:
                # No local kernel runs on Europa's own interpreter environment.
                environments = KernelEnvironmentManager(application_root / 'kernel-envs')
                provider.kernel_environments = environments.root
                app.state.local_provider = provider
                supervisor.environment_resolver = environment_resolver(app, environments)
                app.state.kernel_environments = environments
                installer = PackageInstaller(application_store, environments)
                await asyncio.to_thread(installer.recover)  # running -> uncertain; never re-run
                app.state.package_installer = installer
            if guard:
                guard.acquire()
                registry_path = Path(os.environ.get('EUROPA_RUNTIME_REGISTRY',
                    str(Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'europa/runtime.sqlite3')))
                registry = RuntimeRegistry(registry_path, provider.recovery_scope())
                supervisor = PrewarmingRuntimeSupervisor(provider, admission, registry,
                    target=int(os.environ.get('EUROPA_WARM_TARGET', '1')),
                    profile=os.environ.get('EUROPA_WARM_PROFILE'))
                supervisor.directory_resolver = app.state.supervisor.directory_resolver
                app.state.supervisor = supervisor
                await supervisor.reconcile()
                supervisor.enable_lifecycle(IdlePolicy.environment())
            if url:
                if registry:
                    raise RuntimeErrorBase('External Gateway attachment is not supported by the durable containerd deployment')
                await supervisor.attach("default", GatewayEndpoint(url, token))
            if registry and (supervisor.recovery_blockers or 'default' in supervisor.reconciliation_notes):
                app.state.gateway = None  # Serve reconciliation diagnostics while provisioning is denied.
            else:
                if registry:
                    supervisor.startup_gateway_only = True
                try:
                    app.state.gateway = await supervisor.client_for()
                finally:
                    if registry:
                        supervisor.startup_gateway_only = False
            if registry:
                supervisor.pool.schedule()
                supervisor.lifecycle.start()
            notebook_service = NotebookService(notebook_store, supervisor)
            app.state.notebook_service = notebook_service
            app.state.dashboard_observation = DashboardObservation(app)
            app.state.agent_runtime, app.state.agent_disabled_reason = await agent_for(default_bundle(app))
            if require_identity:
                identity = IdentityStore(application_store.boundary, application_root)
                app.state.profiles = ProfileBundles(app, identity, agent_for)
            yield
        finally:
            try:
                try:
                    if app.state.profiles:
                        await app.state.profiles.close()
                    agents = getattr(app.state, 'agent_runtime', None)
                    if agents:
                        await agents.close()
                    installer = getattr(app.state, 'package_installer', None)
                    if installer:
                        await installer.close()  # Terminates running pip; rows become uncertain.
                    observation = getattr(app.state, 'dashboard_observation', None)
                    if observation:
                        await observation.close()
                    if notebook_service:
                        await notebook_service.close(supervisor.lifecycle.policy.grace if getattr(supervisor, 'lifecycle', None) else 30)
                finally:
                    await supervisor.close()
            finally:
                if identity:
                    identity.close()
                if application_store:
                    application_store.close()
                if notebook_store:
                    notebook_store.close()
                if registry:
                    registry.close()
                if guard:
                    guard.close()
                app.state.workspace.close()

    async def agent_for(item, provider=None):
        """(runtime, None) or (None, reason) for one bundle: its saved Assistant settings with the
        environment winning field by field. Each runtime owns its provider (closing one profile's
        runtime never closes another's); an app-injected provider is shared and wins outright."""
        from agents.providers import configured_provider
        from agents.runtime import AgentRuntime, Services
        if provider is None and agent_provider is not None:
            provider = agent_provider
        elif provider is None:
            try:
                saved = await asyncio.to_thread(assistant.read, item.application.boundary.fd)
            except assistant.SettingsError as exc:
                return None, str(exc)
            env = assistant.effective_env(saved, os.environ)
            if not env.get('EUROPA_AGENT_PROVIDER', '').strip():
                return None, assistant.off_reason(saved, os.environ)
            provider, reason = configured_provider(env)
            if provider is None:
                return None, reason
        if item.application is app.state.application_store:
            # Tests and the lifespan may replace these after startup.
            notebook_service = lambda: getattr(app.state, 'notebook_service', None)
            packages = lambda: getattr(app.state, 'package_installer', None)
        else:
            notebook_service, packages = (lambda: item.service), (lambda: item.installer)
        services = Services(app=item.application, notebooks=item.notebooks, workspace=item.workspace,
                            mutation=item.mutation, notebook_service=notebook_service, packages=packages)
        runtime = AgentRuntime(services, provider, **(agent_options or {}))
        try:
            await runtime.start()
        except BaseException:
            if provider is not agent_provider:
                await provider.close()
            raise
        return runtime, None

    async def restart_agent(item, provider=None):
        """Swap one bundle's runtime after its settings were saved; callers hold `agent_lock`.
        In-flight runs stop as on shutdown and restart recovery reconciles them."""
        default = item.application is app.state.application_store
        old = app.state.agent_runtime if default else item.agent
        if default:
            app.state.agent_runtime = None
        else:
            item.agent = None
        if old:
            await old.close()
        runtime, reason = await agent_for(item, provider)
        if default:
            app.state.agent_runtime, app.state.agent_disabled_reason = runtime, reason
        else:
            item.agent, item.agent_reason = runtime, reason
        return runtime, reason

    app = FastAPI(lifespan=lifespan)
    app.state.agent_runtime = None
    app.state.agent_disabled_reason = None
    app.state.agent_injected = agent_provider is not None
    app.state.agent_lock = asyncio.Lock()
    app.state.restart_agent = restart_agent
    app.state.kernel_environments = None
    app.state.package_installer = None
    app.state.profiles = None
    app.state.require_identity = require_identity
    app.state.workspace = WorkspaceBrowser(workspace_root or Path(os.environ.get('EUROPA_WORKSPACE_ROOT', os.getcwd())))

    @app.exception_handler(WorkspaceError)
    async def workspace_error(_: Request, exc: WorkspaceError):
        return JSONResponse(status_code=exc.status_code, content={'detail': str(exc)})

    @app.middleware('http')
    async def identity_boundary(request, call_next):
        # Registered before browser_boundary, so it runs inside the Host/Origin checks.
        path = request.url.path
        profiles = app.state.profiles
        if profiles is None or not path.startswith('/api/'):
            return await call_next(request)
        token = request.cookies.get(COOKIE)
        profile = await asyncio.to_thread(profiles.identity.session, token) if token else None
        if profile is not None:
            request.state.profile = profile
            try:
                request.state.bundle = await profiles.get(profile)
            except (NotebookError, WorkspaceError) as exc:
                return JSONResponse(status_code=exc.status_code, content={'detail': str(exc)})
        elif path not in PUBLIC_API:
            return JSONResponse(status_code=401, content={'detail': 'Sign in required'})
        return await call_next(request)

    @app.middleware('http')
    async def browser_boundary(request, call_next):
        # JSON is not a cross-origin ingress API. Keep existing non-browser API
        # clients working, but reject cross-site browser mutations / DNS rebinding.
        host = request.url.hostname
        origin = request.headers.get('origin')
        if host not in {'127.0.0.1', 'localhost', '::1', 'testserver', 'europa'}:
            return JSONResponse(status_code=403, content={'detail': 'Loopback host required'})
        if request.method not in {'GET', 'HEAD', 'OPTIONS'} and (
                request.headers.get('sec-fetch-site') == 'cross-site' or
                (origin and origin != str(request.base_url).rstrip('/'))):
            return JSONResponse(status_code=403, content={'detail': 'Same-origin request required'})
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; frame-src 'self'; "
            "font-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'")
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(NotebookError)
    async def notebook_error(_: Request, exc: NotebookError):
        return JSONResponse(status_code=exc.status_code, content={'detail': str(exc)})

    @app.exception_handler(GatewayError)
    async def gateway_error(_: Request, exc: GatewayError):
        return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})

    @app.exception_handler(RuntimeErrorBase)
    async def runtime_error(_: Request, exc: RuntimeErrorBase):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.get('/browse')
    @app.get('/text')
    @app.get('/activity')
    @app.get('/notebooks/{notebook_id}')
    @app.get('/notebooks')
    @app.get('/projects/{project_id}')
    @app.get('/projects')
    @app.get("/")
    async def home():
        index = Path(__file__).resolve().parents[2] / 'web' / 'dist' / 'index.html'
        if index.is_file():
            return FileResponse(index, headers={'Cache-Control': 'no-cache'})
        return {"message": "Europa API", "backend": "jupyter-kernel-gateway"}

    app.middleware("http")(debug_middleware)
    app.include_router(health_router)  # top-level GET/HEAD /health; side-effect free
    app.include_router(router, prefix="/api", tags=["kernel"])
    app.include_router(environment_router, prefix="/api", tags=["notebooks"])
    app.include_router(installs_router, prefix="/api", tags=["notebooks"])
    app.include_router(notebook_router, prefix="/api", tags=["notebooks"])
    app.include_router(application_router, prefix="/api", tags=["application"])
    app.include_router(workspace_router, prefix="/api", tags=["workspace"])
    app.include_router(dashboard_router, prefix="/api", tags=["dashboard"])
    app.include_router(agent_router, prefix="/api", tags=["agents"])
    app.include_router(identity_router, prefix="/api", tags=["identity"])
    assets = Path(__file__).resolve().parents[2] / 'web' / 'dist' / 'assets'
    if assets.is_dir():
        app.mount('/assets', StaticFiles(directory=assets), name='web-assets')
    return app


def load_local_env():
    """Apply gitignored api/.env for a local server. Tests and an already-set variable win."""
    if 'pytest' in sys.modules:
        return
    path = Path(__file__).resolve().parents[1] / '.env'
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        if line.startswith('export '):
            line = line[len('export '):].strip()
        key, value = line.split('=', 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ[key] = value


load_local_env()
app = create_app()
