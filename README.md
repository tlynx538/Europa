# Europa

Europa is a single-owner notebook workspace built with FastAPI, React, and
Jupyter Kernel Gateway. It combines persistent Jupyter notebooks with projects,
roadmaps, conversations, comments, execution history, and managed Python runtimes.

Europa is intended for trusted local use. It uses local profile passwords and
must remain bound to loopback.

## What Europa provides

- A browser notebook editor with Python syntax support and keyboard shortcuts
- Revision-checked notebook persistence and autosave conflict handling
- Durable execution receipts, reconnect recovery, and verified interruption
- Standard Jupyter outputs, including safely rendered rich output
- Projects, versioned roadmaps, tasks, conversations, and cell comments
- Inline cell comment and reply editors with scoped draft recovery
- Local development runtimes managed through Jupyter Kernel Gateway
- Optional containerd+runc runtimes with resource admission, durable ownership,
  recovery, prewarming, and idle cleanup
- REST APIs for notebooks, runtimes, and application records

- An optional, disabled-by-default Home Coordinator agent that can propose and,
  with explicit approval, create one project folder and notebook (Phase 4B)

Europa does not currently provide multi-user authentication, uploads, MCP
integration, or distributed scheduling. Agent support is limited to the Home
Coordinator described below; it is off unless an agent provider is configured, and
only the deterministic demo provider and mocked adapters have been validated (real
LLM providers have not been exercised).

## How it works

```text
Browser UI
    │ HTTP
    ▼
FastAPI application
    ├── Notebook store (.ipynb + execution receipts)
    ├── Application store (SQLite projects and conversations)
    └── Runtime supervisor
            │ authenticated HTTP/WebSocket
            ▼
       Jupyter Kernel Gateway
            ▼
         ipykernel
```

FastAPI owns the application and persistence APIs. Jupyter Kernel Gateway owns
kernel processes and the standard Jupyter HTTP/WebSocket protocol. Europa does
not replace Gateway with a custom process manager or ZeroMQ client.

Notebook documents and execution receipts are stored independently of runtime
filesystems. Saving a notebook preserves its code and outputs, but does not
checkpoint live Python variables. Runtime deletion therefore does not delete the
notebook, while restarting a runtime loses in-memory interpreter state.

The default local runtime provider launches an authenticated Gateway on loopback
in a disposable environment. The optional containerd provider is for approved
Linux infrastructure and uses private networking, resource limits, durable
ownership records, and explicit cleanup.

## Requirements

- CPython 3.13
- Node.js and npm for the web application
- A POSIX environment for local runtime process management
- Google Chrome only when running the browser test suite
- Optional: approved Linux containerd+runc infrastructure for container tests

Dependencies are pinned in `requirements.lock`. Frontend dependencies are locked
in `web/package-lock.json`.

## Project setup

From the repository root, create the Python environment:

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.lock
.venv/bin/python -m ipykernel install \
  --prefix .venv --name python3 --display-name "Python 3 (Europa)"
```

Alternatively, with `uv`:

```sh
uv venv --python 3.13 .venv
uv pip sync --python .venv/bin/python --require-hashes requirements.lock
```

Build the browser application:

```sh
cd web
npm ci
npm run build
cd ..
```

## Run Europa locally

Start Europa from the repository root:

```sh
.venv/bin/python -m uvicorn main:app \
  --app-dir api/src \
  --host 127.0.0.1 \
  --port 8000
```

Open <http://127.0.0.1:8000/>.

With `EUROPA_GATEWAY_URL` unset, Europa starts and manages an authenticated local
Gateway automatically. Stop the server with **Ctrl+C** so owned kernels and local
runtimes can be cleaned up normally.

Do not bind Europa to a public or LAN address. It uses local profile passwords and
must remain bound to loopback.

Signed-out visitors see a landing page with **Sign in** and **Sign up**. Sign up
asks for a username (3 to 32 characters: letters, digits, dot, dash or
underscore; case does not matter) and a password of at least 8 characters, then
signs you in. The first account keeps the configured notebook, application and
workspace roots. Each later account gets its own files, notebooks, projects and
conversations under `EUROPA_APPLICATION_ROOT/people/<id>/`. The account menu in
the Home and Files headers shows your username, **Switch account…** and **Sign out**.
Accounts made before usernames existed sign in with their old name lowercased,
with spaces and punctuation turned into dashes (`Ada Lovelace` becomes
`ada-lovelace`).

## Try a notebook

1. In **Files**, browse to a directory and select **New → Notebook · Python 3**;
   enter a filename. Existing physical `.ipynb` files open the same notebook editor.
2. In the notebook editor, add a code cell using the notebook toolbar.
3. Enter:

   ```python
   print("Hello, Europa!")
   ```

4. Press **Shift+Enter** or select **Run selected cell**.
5. Confirm that `Hello, Europa!` appears below the cell.
6. Reload the page to verify that the notebook and saved output persist.

Useful editor shortcuts:

| Action | Shortcut |
|---|---|
| Save | Cmd/Ctrl+S |
| Save and run a code cell | Shift+Enter |
| Leave the editor | Escape |
| Focus the selected cell (command mode) | Enter |
| Add a code cell above/below (command mode) | A / B |
| Copy/paste a cell within Europa (command mode) | C / V |
| Change selected cell to Markdown/code (command mode) | M / Y |

After sign-in Europa opens on Home (`/`), a welcome page with **Start** actions
(**New project…**, **New notebook…**, **Open files**, **Browse notebooks**), your
**Recent** projects and notebooks from persisted open history, and a short
**What's new** list. A recent project is the workspace project of a recently opened
notebook; it opens in Files. **New project…** and **New notebook…** use the same
journaled workspace operations as Files, including exact retry of a pending operation.

**Files** (`/browse`, with `?path=` for a directory and `?view=running` for Running)
is the Phase 3H Files dashboard; its breadcrumb starts at **Files**. The Europa
wordmark returns Home through the existing draft/receipt guard; **File → Close Notebook**
returns to the verified source directory. Neither action shuts down a kernel.
**File → Older projects / Older notebooks** retains access to private data
without migration. The Recent menu in Files uses the same open history. Running shows
bounded, read-only observations of managed notebooks and their kernels, including
Stopped, Unknown and Needs attention. Kernel shutdown remains unavailable in the
dashboard. See the [checkpoint validation](docs/phase3h-home-dashboard-validation.md)
and [final validation](docs/phase3h-final-validation.md) for status evidence,
refresh limits, regression results and infrastructure limitations.

Use **File → Open project** or **Open notebook** in the editor to switch workspaces. Project
overviews show their linked notebooks. **View → Plan** toggles the left
planning outline. Each notebook has one automatically restored conversation in
its canvas and a composer above the status footer, including standalone notebooks.
Agent orchestration is not implemented. Saved outputs do not restore live Python
variables after a runtime restart.

## Development workflow

For frontend development, run the API on port 8000 and start Vite separately:

```sh
cd web
npm run dev
```

Vite binds to loopback and proxies `/api` to the local FastAPI process. The
production path is the built frontend served by FastAPI, not the Vite server.

Key directories:

| Path | Purpose |
|---|---|
| `api/src/` | FastAPI application, persistence, Gateway client, runtime providers |
| `web/` | React/TypeScript browser application and browser tests |
| `tests/` | Python unit, contract, and integration tests |
| `containerd-bridge/` | Go bridge for supported containerd SDK operations |
| `gateway/` | Jupyter Kernel Gateway configuration |
| `runtime-image/` | Managed runtime image definition |
| `docs/` | Architecture, contracts, safety reviews, and validation reports |

## Persistence and configuration

Important environment variables include:

| Variable | Purpose |
|---|---|
| `EUROPA_NOTEBOOK_ROOT` | Private notebook and receipt storage |
| `EUROPA_WORKSPACE_ROOT` | Pinned physical file-browser root; defaults to launch directory |
| `EUROPA_APPLICATION_ROOT` | Private SQLite application storage (also `identity.sqlite3` and later profiles' `people/`) |
| `EUROPA_REQUIRE_IDENTITY` | `1` (default) requires a signed-in profile for `/api/`; `0` turns profiles off (tests and browser suites) |
| `EUROPA_RUNTIME_PROVIDER` | Runtime provider (`local` by default, optional `containerd`) |
| `EUROPA_RUNTIME_REGISTRY` | Durable containerd ownership registry |
| `EUROPA_GATEWAY_URL` | Optional externally managed loopback Gateway URL |
| `EUROPA_GATEWAY_TOKEN` | Token for an externally managed Gateway |

Storage roots must be private, owner-controlled locations. Never commit Gateway
tokens, runtime registries, notebooks containing private data, or test evidence.

For the complete runtime configuration, consult:

- [Runtime provider](docs/runtime-provider.md)
- [Containerd provider](docs/containerd-provider.md)
- [Resource admission](docs/resource-admission.md)
- [Runtime recovery](docs/runtime-recovery.md)
- [Runtime prewarming](docs/runtime-prewarming.md)
- [Runtime lifecycle and idle cleanup](docs/runtime-lifecycle.md)

## Home Coordinator (Phase 4B)

On Home and Files, a round **Assistant** button in the bottom-right corner opens a small
chat panel (Escape or the close button hides it; it remembers whether it was open for
each account). The Assistant lists files and running notebooks, offers **Open notebook** for
existing work, stops a notebook's runtime when asked (its kernels shut down and in-memory
variables are lost), and may propose one project folder and one notebook. Nothing is
created without an approval bound to the exact previewed actions; creation uses the
existing journaled workspace APIs and never overwrites. The UI calls every agent role the
Assistant. The button is not shown unless agents are configured:

| Variable | Purpose |
|---|---|
| `EUROPA_AGENT_PROVIDER` | `demo`, `openai` (OpenAI-compatible) or `openrouter`; unset disables agents |
| `EUROPA_AGENT_MODEL` | Model name for `openai`/`openrouter` |
| `EUROPA_AGENT_BASE_URL` | Chat Completions base URL (HTTPS except loopback) |
| `EUROPA_AGENT_API_KEY` | Provider key; falls back to `OPENAI_API_KEY` / `OPENROUTER_API_KEY` |

`EUROPA_AGENT_PROVIDER=demo` uses a deterministic, rule-based demo provider (not an
LLM), for example "I want to understand a simple Markov chain." proposes
`Markov Chain/markov-chain.ipynb`. Keys are read from the environment only and are
never stored. Schema v7 is forward-only: back up `application.sqlite3` before
upgrading existing data. See [Home Coordinator](docs/phase4b-home-coordinator.md) and
[Phase 4B validation](docs/phase4b-validation.md).

## Notebook Coordinator (Phase 4C)

With agents enabled, an "Ask Assistant" toggle appears in the message composer's footer in an
open notebook. Owner messages then also start a Notebook Coordinator run in the notebook's
existing conversation. It reads this notebook, its project and its roadmap, discusses them,
and can propose or revise the notebook's roadmap. Nothing is saved without an approval bound
to the exact plan and roadmap revision, and a roadmap edited meanwhile is a conflict, never
an overwrite. It never edits cells or runs code itself and never reads other notebooks.
See [Notebook Coordinator](docs/phase4c-notebook-coordinator.md) and
[Phase 4C validation](docs/phase4c-validation.md).

## Coding Agent (Phase 4D)

With agents enabled, a notebook created from Home opens on a draft roadmap to approve.
Approving that roadmap is the one approval for the work: a live model then carries out the
remaining tasks without asking for another reply. Cell edits and runs are covered by that
approval. A package install still needs its own approval. Plan and cell cards offer
**Approve**, **Request changes** (the note goes back to the Assistant; nothing is saved) and
**Don't do this**. **Send** stays available beside **Stop** while work runs: the message
interrupts the run and the cell it is executing, and the approved plan pauses. The Assistant
then proposes a revised plan or delegates the correction (with an attached cell, a fix of
that cell); the remaining tasks wait until a revised plan is approved or the next task is
delegated. The deterministic
demo provider keeps the older step-by-step approval journey, including kickoff questions
and **Assign this task**. The Coding Agent runs only cells it wrote, executes through
the normal receipt path with a deterministic execution ID (never re-run after a lost
acknowledgement or restart), repairs within a bounded rule, and reports output quoted only
from the receipt. A task is completed automatically, attributed to `coding_agent`, only when
a receipt (or, for notes, every edit) verifies the work; the owner can reopen it. Coordinator
and Coding Agent replies render as Markdown, and a reply tied to a cell also shows that
cell's figures and, when the cell source defines them, its controls. See
[Coding Agent](docs/phase4d-coding-agent.md) and [Phase 4D validation](docs/phase4d-validation.md).

## Packages (Phase 4D)

Each project has a private kernel environment under the application root
(`kernel-envs/`); standalone notebooks share `workspace-default`. The environment is a
venv without system site-packages, with `europa-base.pth` so the kernel can import
Europa's installed libraries. Packages installed for a project stay in that environment
and do not change Europa's `.venv`. **Kernel → Packages…** installs PEP 508 requirements
(the click is the confirmation) or resets the environment when no live runtime or
install is using it. With agents enabled, `install_packages` is a separate approval.
The Coding Agent may propose it only after a `ModuleNotFoundError` or `ImportError`,
once for that failed run, and then only re-run the same unchanged cell. A restart
while pip is running leaves the install `uncertain`; it is not retried. Containerd and
externally attached Gateways return 501. See
[Project environments](docs/phase4d-project-envs.md).

## API overview

OpenAPI and Swagger documentation are available while Europa is running:

- OpenAPI JSON: <http://127.0.0.1:8000/openapi.json>
- Swagger UI: <http://127.0.0.1:8000/docs>

Major API groups:

- `/api/notebooks` — notebook documents, cells, receipts, and interrupts
- `/api/projects` — projects, notebook membership, and activity
- `/api/roadmaps` — versioned plans and tasks
- `/api/conversations` — conversations and messages
- `/api/comments` — cell comment threads
- `/api/runtime` — runtime status, provisioning, cleanup, and diagnostics
- `/api/kernel` — low-level Gateway-compatible kernel operations
- `/api/agent` — agent status, Home conversation, runs, events, cancellation, approvals
  (approve, deny, or re-propose a stale card) and owner task assignment (`POST /api/agent/tasks/assign`)
  (503 unless an agent provider is configured, except `/api/agent/status`)
- `GET /health` (top level, also `HEAD`) — side-effect-free liveness: 200 with
  `{"status":"ok","api":"ok","gateway":"stopped|starting|running|stopping|failed|unreachable","agents":"running|disabled"}`;
  503 with `"unavailable": [...]` naming the failing application or notebook storage. It never starts or
  attaches a Gateway (unlike `GET /api/health`, which provisions the default runtime).

See [notebook persistence](docs/notebook-persistence.md) and
[conversational notebooks](docs/conversational-notebooks.md) for detailed API
contracts and consistency rules.

## Security model

Europa is a trusted, single-owner localhost application:

- FastAPI and local Gateways bind to loopback.
- Gateway authentication is mandatory.
- Browser mutations are same-origin and Host-validated.
- The production UI uses restrictive CSP, no-referrer, and nosniff headers.
- Rich HTML and SVG outputs are sanitized and isolated in sandboxed iframes.
- Local Python execution is not isolated from the host.
- Runc containers share the host Linux kernel and are not equivalent to a strong
  hostile-code sandbox such as gVisor.

Do not execute untrusted Python with the local provider. Read the
[safety review](docs/phase3b-safety-review.md) before changing storage, output
rendering, or runtime lifecycle behavior.

## Testing

Run the standard checks from the repository root:

```sh
.venv/bin/python -m pytest -q

cd web
npm test
npm run build
```

Real local Gateway tests explicitly opt into executing trusted repository code:

```sh
.venv/bin/python -m pytest --run-local-gateway -q
```

The browser suite builds the UI and starts disposable loopback services:

```sh
cd web
npm run test:browser
```

The Home Coordinator, Notebook Coordinator and Coding Agent journeys use a separate config with the demo provider and a real local Gateway on port 18400:

```sh
cd web
npx playwright test -c playwright.agent.config.ts
```

Containerd tests require approved Linux infrastructure and explicit
`--run-containerd`. Skipped integration tests are not successful validation.

## Documentation

- [Release notes](RELEASE_NOTES.md)
- [Owner notebook UI](docs/phase3e-ui.md)
- [Phase 3F-B navigation validation](docs/phase3f-b-validation.md)
- [Phase 3F-D UI recovery validation](docs/phase3f-d-validation.md)
- [Phase 3G notebook UX validation](docs/phase3g-validation.md)
- [Phase 4B Home Coordinator](docs/phase4b-home-coordinator.md) and
  [validation](docs/phase4b-validation.md)
- [Phase 4C Notebook Coordinator](docs/phase4c-notebook-coordinator.md) and
  [validation](docs/phase4c-validation.md)
- [Phase 4D Coding Agent](docs/phase4d-coding-agent.md),
  [project environments](docs/phase4d-project-envs.md) and
  [validation](docs/phase4d-validation.md)
- [Notebook persistence](docs/notebook-persistence.md)
- [Projects and conversations](docs/conversational-notebooks.md)
- [Runtime architecture](docs/runtime-provider.md)
- [Containerd validation](docs/step2b-runc-validation.md)
- [Safety review](docs/phase3b-safety-review.md)

Historical diagrams and earlier milestone reports may describe superseded
architecture. Current behavior is defined by the implementation, current contracts,
and the latest documentation linked above.
