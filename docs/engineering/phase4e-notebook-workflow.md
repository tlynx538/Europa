# Phase 4E — notebook workflow and quiet thread

Tracks GitHub issue #13 ("Agentic Flow, Working Directory, Dataset Import Issues and UI
Fixes"). The custom `AgentRuntime` harness stays. LangGraph and LangChain are deferred.

The acceptance story is notebook `202de6ebb300431d9e7e5937d486c803`
(`workspace/boston-house-pricing/`). `boston.txt` sat next to the notebook, but the kernel's
working directory was a temporary `europa-runtime-…/work`. The agent wrote search cells and
a "no dataset" note, then downloaded Boston from the network. The page also filled with a
bordered run panel per task. The cells already saved in that notebook stay as they are. The
fix applies to the next notebook.

## Milestone 1 — behavior

- **Kernel directory.** A local kernel for a workspace notebook starts in that notebook's
  folder (`api/src/runtime/directory.py`, `RuntimeSupervisor.client_for`). The path is walked
  without following symlinks. The private `europa-runtime-…` directory is still created and
  is still the only directory deleted on shutdown. A live runtime with another working
  directory is not reused. The startup gateway (`client_for()` with the default id) and
  containerd are unchanged: containerd still rejects host mounts.
- **Project folder.** The `create_project_notebook` approval records a parent directory
  inside the workspace, and the digest covers it. A different folder is a new proposal.
- **Questions before a plan.** The kickoff run only asks: what the owner wants, whether a
  dataset or extra libraries are needed, and which file already in the notebook folder to use.
  The question lists the files. Each owner reply starts the next coordinator run, which may
  ask again, up to 6 rounds. `propose_roadmap` comes only after the answers, or when the owner
  says to plan now. The coding agent may not write directory probes or "file not found"
  notes, and does not fetch a substitute dataset.
- **Change note.** An approval decision carries an optional change note. Approve with a
  non-empty note on a roadmap does not save it: the note goes back to the coordinator, which
  proposes again. Approve with an empty note saves it. Deny saves nothing. Digests stay on
  the proposal that was shown.
- **Packages.** A roadmap proposal includes a package list. Packages on the approved list
  install under that approval, before analysis cells. A package that was not on the list
  still needs its own approval. Cell order: install cell, then imports, then the loader, then
  analysis.
- **auto_continue.** For live models, `ask_owner` is allowed until a roadmap is approved,
  then refused. Auto-continue starts only after approval with an empty note.

## Milestone 2 — rough UI

- A notebook run no longer renders an open `.agent-run` box. While a run is active, the
  composer shows one faded status line and Stop, which calls `cancelRun`.
- A run's tool calls sit in a closed "Worked on" disclosure.
- A tool result that names a cell scrolls that cell into view.
- The roadmap card has a "Change to the plan" field and the library list. The create card
  shows the proposed folder and accepts another directory inside the workspace.
- Home keeps the previous run panel.

## Milestone 3 — assistant-ui thread

`@assistant-ui/react` provides the notebook thread (`web/src/NotebookThread.tsx`). It uses
the external-store runtime over the polled messages and runs. There is no chat transport,
no new chat route, and no AI SDK runtime. The cell canvas is still Europa's.

- One runtime wraps the open notebook view (`Workspace` around `renderNotebook`). Its
  messages are the conversation messages, one assistant message per run whose tool calls
  are tool-call parts, and, while a run is active, a last running assistant message whose
  text is the working line.
- The canvas places messages next to their cells (Phase 3G), so a single
  `ThreadPrimitive.Messages` list would lose that placement. Each message is rendered where
  it sits with `ThreadPrimitive.Unstable_MessageById`:
  - `ThreadMessageBody` renders a message's text, as Markdown for the Coordinator and the
    Coding Agent and plain text for the owner.
  - `RunWorkLog` renders a run's tool-call parts as the closed "Worked on" disclosure.
  - `WorkingLine` renders the running message as the faded status line.
- The notebook scroll column is `ThreadPrimitive.Viewport` (`NotebookViewport`). Its
  auto-scroll is off, because Europa follows the cell being executed and restores the saved
  scroll position. `ThreadPrimitive.ScrollToBottom` shows a "Latest" button when the view is
  not at the end.
- Approval cards, the change note and the package list are Europa's `ApprovalCard`, rendered
  inside the thread next to the run's work log.
- `convertMessage` must stay. Without it, assistant-ui 0.15 crashes because the message
  metadata is missing.

Not done, by choice: Europa's `ConversationComposer` is still the composer. It carries cell
references, replies, the needs-input flag and draft recovery. Stop is still the composer's
button. The runtime's `onCancel` calls the same handler, so the library's cancel also works.
`onNew` does nothing, because sending still posts the message and starts the run through
the existing API.

## Validation (2026-12-12)

- Python: `.venv/bin/python -m pytest -q`: 484 passed, 112 skipped. The skipped tests are
  the opt-in Gateway and containerd tests.
- Two tests were updated to the intended behavior, without loosening them.
  `tests/test_agent_continue.py` now checks that a live model may ask before a plan is
  approved and is refused after approval. `tests/test_agent_progress.py` checks the exact
  model tool result, which now includes `reason: stale_revision`.
- Frontend (Node 24.19, one worker): `npm test`: 146 passed. `npm run build` passes, with
  the chunk-size warning.

Not validated:

- No live browser pass (`npm run test:browser`) was run.
- No real Gateway check that `Path.cwd()` in the kernel equals the notebook folder
  (`--run-local-gateway`).
- No end-to-end run with a live model on a new notebook beside `boston.txt`.

## Live test and fixes (2026-12-12, afternoon) — handoff

Live test: notebook `578a0b2f9d4e44a98e80af2370169d7a` (`telecom-churn-analysis/`), OpenRouter
`nvidia/nemotron-3.5-super-vl:free`, server started 12:37 without `--reload` (code edited later
did not reach it). The questions-first flow worked. The kernel ran in the notebook folder: the
bare filename loaded, while the agent's first workspace-relative path failed. Then, observed:

1. A Coding Agent turn with text and no tool call ("I'll insert a cell…") or an empty reply
   completed the run. The task reset to pending, and auto-continue restarted it more than 30 times.
2. `read_execution` with an unknown id raised an uncaught `NotebookError`. The run failed with
   "Internal harness error" and the task was blocked. The model copies the 8-character ids shown
   in summaries (`Execution 4ea10bb7 finished`) or invents ids.
3. The proposed plan had no `depends_on`, so after "Build classification models" was blocked, the
   runner went on to evaluation and SHAP with no models.
4. **False completion:** "SHAP explainability" and "Final summary" were marked completed and
   accepted because an agent cell (a diagnostic probe) ran without errors. `TaskProgress.verify`
   accepts any successful agent cell receipt, not the task's acceptance criteria.
5. Stop cancelled the run, but `_stop_if_cancelled` called `_continue_plan`, which started the
   next run at once.
6. Diagnostic probe cells ("check available variables and packages") were written into the
   notebook. `read_notebook` was called with `notebook_id` or `cell_id` (rejected). `xgboost` and
   `shap` were reinstalled in a later run (the same-install check is per run).
7. UI: a box for every narration message; "Latest" floated mid-page; no upload box for the
   dataset (no upload API existed).

### Done (in the working tree, not committed; restart the server to apply)

- **Nudge** (`runtime._needs_nudge`, `NUDGE`): an assigned Coding Agent run that replies with text
  before trying any cell tool is sent back once as a `user` step marked `nudge`
  (event `agent_nudged`). `_messages` omits the system message for such steps.
- **A blank reply is not an attempt.** The harness asks again, up to twice (`reply_required`),
  and does not finish the run on empty content. A blocked task whose dependencies are done is
  retried once: the roadmap returns to in progress, and the instructions include the previous
  failure and tell the agent to look at the task once, then write and run the cell.
- **No-cell cap** (`progress.empty_attempts`, `EMPTY_ATTEMPT_LIMIT = 2`): after 2 consecutive
  runs that returned a reply but changed no cell, the task is blocked with that reply.
- **Stop pauses the plan:** `_stop_if_cancelled` no longer calls `_continue_plan`. A new owner
  message resumes the plan through the existing coordinator path.
- **`read_execution`:** an unknown id is a `conflict` tool error, not a failed run.
- **Bare filenames:** the notebook-directory context has `kernel_working_directory`.
- **Install summary** no longer says "Re-run the failed cell."
- **Upload:** `WorkspaceBrowser.create_file`: O_NOFOLLOW walk, hidden temp file, then
  `os.link`, so it never overwrites (409). Rejects `.ipynb`, hidden names and paths.
  `PUT /api/workspace/notebooks/{id}/files/{name}`: raw body, 512 MiB limit, into the
  notebook's folder; the same-origin middleware applies. The UI shows `DatasetUpload` under an
  open coordinator question. The coordinator and kickoff prompts point the owner to the upload box.
- **Quiet thread:** `Workspace.quietMessage` / `stream`: system/tool notes,
  "(No reply was produced.)", and Coding Agent messages from runs with no successful cell change
  fold into one closed "Agent activity · n" disclosure per stretch. A message whose run awaits
  approval stays visible.
- **"Latest"** is absolutely positioned on the notebook column, just above the composer.

Checks: `pytest -q`: 491 passed, 112 skipped. `npm test`: 146 passed. `npm run build`
passes. New tests are in `tests/test_notebook_workflow.py` (nudge, nudge once, block after 2,
`read_execution`, context hint, upload browser and route). The quiet thread, the upload box,
and Stop are covered in the section below. Not checked in a browser.

### Done after the handoff

Notebook `6c2dc8871c8a4bd3a6697db5b980bfb8` (bank marketing) completed every roadmap task. That run closes the agent-flow work. UI compaction and output-cell refinement are issue 14.

1. **Completion.** `TaskProgress.verify` ignores diagnostic probe cells (`is_probe`: `globals`/`locals`, `dir()`, `importlib.metadata`, `pkg_resources`, `sys.modules`, pip list/freeze/show). A run whose only code cells are probes stays `in_progress` for the owner to accept. A non-probe cell that ran successfully still completes the task.
2. **Default chaining.** `bind_roadmap` chains tasks when every `depends_on` is empty: each task depends on the previous one. A plan that already names a dependency is saved as written.
3. **Full ids.** `execute_cell`, `read_execution`, the uncertain-receipt note, and the coding-agent execution record include the full 32-character `execution_id`.
4. **Probes, one cell, installed packages.** `_forbidden_cell` rejects probe cells. `read_notebook` takes an optional `cell_id` and returns that cell. `install_packages` lists the environment and skips specs that are already installed; a proposal whose packages are all present is rejected.
5. **Tests.** `tests/test_notebook_workflow.py` covers chaining, leaving an explicit dependency alone, a probe that does not complete, full ids, `read_notebook` `cell_id`, skipping an installed package, and Stop not starting the next ready task. Frontend: quiet-thread folding in `CodingAgent.test.tsx`, the upload box in `KickoffWorkspace.test.tsx`.

Checks for this pass: those new tests plus `test_agent_coding.py`, `test_agent_harness.py`, `test_agent_home.py`, `test_agent_notebook.py`, `test_agent_progress.py`, `test_agent_packages.py`, and `test_agent_continue.py`. Frontend file run: 15 passed on Node 24.19. No full `pytest -q` or `npm test` rerun. No browser pass: this session has no browser tool, and the Chrome suite was not started.

Notebook `578a0b2f…` still has probe cells 5–7 and the two false completions. Left as they are.

## Readable notebook (2026-12-23)

Evidence: notebook `732312cccf024103a1e8fc765fd01aa9` (`online-retail-ii-analysis`). The upload box came back under every later question, each Coding Agent report was id-heavy prose plus raw output, a roadmap revision was rejected twice before it saved, and agent cells landed above the reports that described them.

1. **Upload box only when asked.** `ask_owner` takes `request_upload` (default false): true only when the owner must add a file that is not in the notebook folder yet. The call's result data carries `message_id` and `request_upload`, and the run view (`GET /api/agent/runs`) now exposes both. `Workspace` shows `DatasetUpload` only under the open question whose `ask_owner` call set it. After a successful upload only the saved line remains. The prompts say when to set it; the demo provider sets it when the notebook folder holds only notebooks. This replaces "the UI shows `DatasetUpload` under an open coordinator question" above.
2. **Readable reports.** The Coding Agent prompt asks for 2-5 plain bullets: findings and changes, no ids, no "acceptance criteria met", no pasted output. The harness record and its `\n\nExecution record:` separator are unchanged (`TaskProgress.finished` splits on it). The notebook thread renders the record as a status line ("Ran · ok", "Nothing ran · the run was denied") and the observed output in a closed "Output" disclosure as a `<pre>`, never through Markdown.
3. **Roadmap revision.** `bind_roadmap` keeps completed tasks that a revision leaves out, prepended in their existing order. `depends_on` may name a key in the proposal or any task id of the current roadmap. A dependency on a task the revision removes is an `invalid` error that names it. The `propose_roadmap` description says status is not settable. Invalid tool arguments are summarized one line per field (`tasks.0.status: extra field not allowed`), with no pydantic URLs or input echoes.
4. **Notebook order is run order.** `insert_code_cell` and `insert_markdown_cell` no longer take `after_cell_id`; agent cells always append. A stored call from before this change with `after_cell_id: null` still validates. The Coding Agent prompt says cells append in the order they run, installs run before the cell that needs them, and an existing cell is fixed with `replace_cell_source`. Message placement is unchanged (after the last cell at send time), so the thread reads cell, report, next cell. Existing notebooks keep their order.

Tests: `tests/test_notebook_workflow.py` (request_upload in the run view, a revision that omits a completed task and depends on it, the compact error text, append-only inserts). Frontend: `KickoffWorkspace.test.tsx` (box only for a `request_upload` question, collapse after upload), `NotebookThread.test.tsx` (report status line and closed `<pre>` output), `CodingAgent.test.tsx` updated.

Checks: `.venv/bin/python -m pytest -q`: 504 passed, 112 skipped (local Gateway opt-in and containerd only). Node 24.22: `npm test` 150 passed, `npm run build` passes. Not validated: no browser suite and no live model run; whether a live model sets `request_upload` and writes id-free bullets is untested.

## Notebook look and motion (2026-12-23)

The design tokens (warm neutrals, one clay accent, type, radii, motion) live in `web/src/style.css` `:root` and the dark selectors; the other stylesheets use only those variables.

- Messages show a display name (`coordinator` → Coordinator, `coding_agent` → Coding Agent, `system/tool` → Europa, `user` → You; `roleName` in `AgentText.tsx`). Agent replies are unboxed Markdown with GitHub tables (`remark-gfm`); owner messages are right-aligned bubbles. "Reply" appears on hover or keyboard focus. A Coordinator question carries a "Needs your input" marker.
- One "Worked on · n steps" disclosure per turn: runs anchored at the same message, and their child runs, share the first run's log (`NotebookThread` `turns`). A rejection the run recovered from is muted; a multi-line reason stays on one line until opened, then shows its line breaks.
- Cells: the execution count is a muted `[n]` label; the move/actions toolbar appears on hover, selection or focus; expression prompts (`Out [n]:`) are screen-reader only. HTML outputs get hairline tables with a sticky header, sized from the row count, in the page's light or dark scheme.
- The composer holds Attach selected cell (icon), the Ask Coordinator toggle and Options; Send/Stop is a round button. "Latest" is a round arrow button in the band above the composer.
- Roadmap: objective, "x of y tasks", percent and a thin bar; tasks as a timeline with status glyphs. The ⋯ ("Task details") disclosure or a title click opens criteria and Reopen / Edit / Move up / Remove. Assign to Coding Agent shows only when the task can be assigned; the reason it cannot is inside the details.

## Quiet narration, ids out of the thread, and where to reply

This section replaces the "Quiet thread" item and "Full ids" (item 3 of "Done after the handoff") above.

- **Message tone.** `messageTone(message, runs)` in `web/src/messageTone.ts` gives each conversation message one tone. Owner messages are `owner`. A `needs_input` Assistant message is `question`. A `system/tool` note, or an Assistant message that started a run (the Home origin note behind a kickoff), is `system`. "(No reply was produced.)" is `narration`. A task-assistant (`coding_agent`) message is `report` when its run changed a cell, else `narration`. Any other Assistant message is `narration` when its run called `propose_roadmap`, `delegate_task`, `install_packages` or a cell tool, else `answer`. A message whose run is not loaded keeps full prominence.
- **Quiet rendering.** Narration and system notes render muted at 13px with no author heading (the role stays as screen-reader text), clamped to two lines with **Show more**. Answers, reports and questions keep their heading and size. Approval cards and the "Worked on" log are unchanged. The "Agent activity · n" fold is gone.
- **Where to reply.** `Workspace` derives one `awaiting` value: the unanswered newest question, else the newest pending approval in this conversation's runs. The composer gets a soft accent edge and tint (one fade-in, none under reduced motion) and a muted line above the text: "The Assistant is waiting for your answer", or "Review the proposal above to continue", which scrolls to the card. The awaited question gets an accent left edge and the awaited approval card an accent ring.
- **No ids in notebook text.** Tool summaries keep ids in `data` and `links` only: `Ran the cell: ok`, `Checked a run of a cell: applied`, `Read cell 2`, `Assigned "<title>" to the Assistant`, `Installed <specs> into the project environment`. Assignment errors name task titles. The Home origin note reads "Created from your Home conversation. Purpose: …". Task evidence and blocked reasons name cells by position ("verified by a run of cell 2 (status ok)"). Plan cards list removed tasks by title (`removed_tasks` in the preview). The install card shows the environment scope, not its id. Execution history rows show the run time, not the execution id. The coding-agent execution record keeps its receipt id: the model reads it and the thread shows only the status line.
- **Legacy text.** `withoutIds` in `AgentText.tsx` removes "(origin <32 hex>)" from stored Assistant messages and any bare 32-hex or UUID token from tool details. Assistant Markdown and code are otherwise left alone.

Tests: `messageTone.test.ts`, `KickoffWorkspace.test.tsx` (composer hints, legacy origin note), `NotebookThread.test.tsx` (legacy tool details), `CodingAgent.test.tsx` (quiet rendering), `tests/test_notebook_workflow.py` (ids in data, not summaries).
