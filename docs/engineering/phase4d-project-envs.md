# Phase 4D PR B — Project kernel environments and package installs

Status: implemented on `feature/phase4d-project-envs` (base `main` `81dd382`). This is
the behavior in the tree. Validation counts belong in
[phase4d-validation.md](phase4d-validation.md) and are not implied by this page.

## Environments

One kernel venv per project, at
`<EUROPA_APPLICATION_ROOT>/kernel-envs/<project_id>/`. Standalone and non-catalog
notebooks share `kernel-envs/workspace-default`. The directory is mode `0700`, owned by
the Europa user, and is not a symlink.

Creation is `python -m venv` **without** `--system-site-packages` (offline, bundled
ensurepip). `lib/pythonX.Y/site-packages/europa-base.pth` contains Europa's own
site-packages path, so the kernel can import libraries Europa already has, and a later
pip install shadows them only inside the project environment. The venv's `bin/python`
symlink must resolve to Europa's base interpreter. Other symlinks are rejected, except
`lib64 -> lib`.

The `python3` kernelspec `argv[0]` is that environment's `bin/python`. Its `env` sets
`VIRTUAL_ENV` to the environment and `PATH` to `<env>/bin:/usr/bin:/bin`.

Creation is lazy, on the first local runtime for a notebook in that environment, and
outside the per-notebook lock. The notebook status line says
`Preparing the project environment…` while that work is in progress. A failed create
publishes no runtime. The build happens in a sibling directory and is renamed into
place, so a partial build is not used.

`POST /api/notebooks/{id}/environment/reset` deletes that environment. It returns 409
while any notebook has a live runtime on it or an install is running, and the body
lists those notebooks and installs. Stopping a runtime is `DELETE`, not restart.

`GET /api/notebooks/{id}/environment` is observation only. It does not create or repair
an environment.

## How the kernel is selected

`LocalRuntimeProvider` still allowlists `LANG` and `LC_ALL`. `JUPYTER_PATH` is the only
added override, and only when `kernel_environments` is configured. It must be
`<kernel-envs>/<id>/share/jupyter`, with no missing or symlinked path component, and the
kernelspec `argv[0]` must be that environment's `bin/python`.

`RuntimeSupervisor` resolves the environment for every new local runtime and sets
`JUPYTER_PATH`. The Gateway process itself still runs on Europa's interpreter.

`gateway/jupyter_kernel_gateway_config.py` sets `kernel_dirs` from an absolute
`JUPYTER_PATH` when that variable is set. When it is unset, `kernel_dirs` stays
`<sys.prefix>/share/jupyter/kernels`, the same value as before this change.

Containerd and an externally attached Gateway do not get project environments. Those
routes return 501.

## Package installs

Schema v8 adds `package_installs`. `packaging==26.3` parses each requirement. A spec
is a name, optional extras, and optional version specifiers (1–10 specs, each at most
200 characters). URLs, paths, VCS, options, and markers are rejected.

pip is `<env>/bin/python -m pip install …` via `asyncio.create_subprocess_exec` (argv
only, never a shell), with an explicit environment and a 600 second timeout. One
install runs per environment. The row is `requested` before the environment is ready
and `running` before pip starts.

On startup, `running` becomes `uncertain` and is not retried. `requested` (pip never
started) becomes `failed`. Shutdown cancels pip and marks a started install
`uncertain`. A timeout is also `uncertain`.

Routes, local provider only:

- `GET /api/notebooks/{id}/packages` — installed distributions (`environment` vs `base`), running install, history, and the PyPI warning.
- `POST /api/notebooks/{id}/packages` — `{operation_id, specs}`. The owner's click is the confirmation. Returns 202. The same operation id returns the same row.
- `GET /api/notebooks/{id}/package-installs`
- `GET /api/package-installs/{id}`

The notebook UI is **Kernel → Packages…**. It works with agents disabled. Reset is in
that dialog.

`install_packages` is an approval-gated tool for `coding_agent` and
`notebook_coordinator` (not `home_coordinator`). Nothing is installed before approval.
The Coding Agent may propose it only after a cell it ran in this task returned an
applied `ModuleNotFoundError` or `ImportError`, once per that failed execution. The
proposal counts against the repair budget (two repairs). After a successful install the
next action must be `execute_cell` on that same cell with an unchanged source hash.
A denied, failed, or uncertain install is not proposed again for that execution; the
normal repair rule applies. The same environment and specs are not proposed twice in
one run. Restart reconciliation reads the journal and does not re-run pip.

Offline tests set `EUROPA_PACKAGE_INDEX_ARGS` to exactly
`--no-index --find-links <absolute directory>`. That variable is for tests. The
default index is PyPI.
